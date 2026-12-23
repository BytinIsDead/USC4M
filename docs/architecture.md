# Kestrel T2M Architecture

This document covers the CPU and ISA design, the emulator's timing and energy
models, the RTL prototype, and what was verified.

## 1. Design goals

OpenSPARC T2 (UltraSPARC T2) is a throughput-first server processor: 8 cores × 8
strands (64 hardware threads), two integer execution pipelines per core,
floating-point and crypto units, 16 KiB I-cache and 8 KiB D-cache per core, a
shared 4 MiB L2, and a large server I/O and power envelope.

Kestrel T2M keeps the core idea — **in-order multithreading hides latency
without an out-of-order engine** — and re-cuts it for a phone-class budget on
top of the open SPARC V9 architecture:

1. **Fewer strands, smaller cores.** 4 strands per P-core and 2 per E-core.
   Spec cluster: 2 P-cores + 2 E-cores = 12 hardware threads.
2. **Open SPARC V9 base.** T2M ISA v2.0 uses the published SPARC V9 encodings
   and semantics for the full instruction set — integer, floating point
   (single, double and quad precision) and privileged: 32 × 64-bit registers,
   alternate globals, 8 register windows, `PC`/`nPC` delayed control transfer,
   V9 trap entry and integer condition codes, big-endian instruction fetch. No
   new base opcode map is invented.
3. **Mobile work in the ISA.** Packed integer SIMD and CRC32C in the V9
   `IMPDEP1` opcode, plus `wfi` and `hint` in `IMPDEP1` with i=1.
4. **Small translation tables.** A one-level Micro-MMU with 4 MiB superpages
   controlled by ASR `%mmu`; four entries cover the whole platform.
5. **Power-aware hooks.** P/E affinity hints, wait-for-interrupt, a PMU DVFS
   request register and an energy counter.
6. **Little-endian platform data.** The platform runs with `PSTATE.CLE = 1`
   and `TLE = 1`, while instruction words stay big-endian as SPARC V9 requires.

The result is the **full SPARC V9 instruction set** (integer, FPU and
privileged instructions of the 1994 manual) with T2M-specific MMU/ASR/mobile
extensions on top. Outside the instruction set it is not a complete V9
implementation: VIS, the V9 MMU and the full RED/error-state machine are
absent or simplified. See [isa.md](isa.md) for the complete reference and the
exact omissions.

## 2. CPU model

```text
        Kestrel T2M P-core (spec: 2 P-cores + 2 E-cores; prototype: 1 P-core)
 ┌──────────────────────────────────────────────────────────────────────┐
 │  Strand 0      Strand 1      Strand 2      Strand 3                  │
 │  RF, PC/nPC    RF, PC/nPC    RF, PC/nPC    RF, PC/nPC               │
 │  ICC, PSTATE   ICC, PSTATE   ICC, PSTATE   ICC, PSTATE               │
 │  ASRs, traps   ASRs, traps   ASRs, traps   ASRs, traps               │
 │  timer cmp     timer cmp     timer cmp     timer cmp                 │
 └────────┬───────────┬───────────┬───────────┬─────────────────────────┘
          └───────────┴─────┬─────┴───────────┘
                    round-robin issue (one instruction at a time)
                            │
        fetch ──► decode ──► execute ──► writeback / memory
                            │
   ┌────────────┬───────────┼───────────┬────────────┬─────────────┐
   │ INT ALU    │ Bicc/CALL │ LSU       │ SIMD/CRC  │ FPU         │
   │ add/sub…   │ JMPL/Tcc  │ load/store│ 8B/4H/2W  │ single/     │
   │ mul/div    │ BPr/BPcc  │ SWAP/CAS  │ packed +  │ double/quad │
   │ shifts     │ delay slot│ LDSTUB    │ crc32.b/w │ FPop1/2     │
   └────────────┴───────────┴───────────┴────────────┴─────────────┘
       system: RD/WR, RDPR/WRPR, SAVE/RESTORE, MEMBAR, ta, done/retry,
               wfi, hint, IMPDEP1 mobile extensions, Micro-MMU (emulator)
```

### Strand state

- **Registers:** `%g0`–`%g7` (normal and alternate sets selected by
  `PSTATE.AG`), `%o0`–`%o7`, `%l0`–`%l7`, `%i0`–`%i7` per window; 8 windows
  selected by `CWP`, where window *w*'s ins are window *w*−1's outs
  (`NWINDOWS = 8`).
- **Control:** `PC` and `nPC` (reset `0` and `4`); a taken branch/jump puts the
  target in `nPC` and executes the delay-slot instruction at the old `nPC`.
- **Integer unit:** `Y`, `CCR` (icc bits 3:0, xcc bits 7:4), `ASI`, `TICK`
  (reads simulated `mtime`).
- **Floating-point unit:** 64 × 32-bit `f` registers `f0`–`f63` (single,
  aligned double pairs and aligned quads; reset 0), `FPRS` (`FEF` enables the
  FPU together with `PSTATE.PEF`; `DU`/`DL` dirty bits), and the 64-bit `FSR`
  (`RD`, `TEM`, `ftt`, `fcc0`–`fcc3`, `cexc`, `aexc`, `ver = 1`).
- **Privileged/trap state:** `PSTATE`, `TL` (`MAXTL = 2`), `PIL`, `TPC`,
  `TNPC`, `TSTATE`, `TT`, `TBA`, `CWP`, `CANSAVE`, `CANRESTORE`, `CLEANWIN`,
  `OTHERWIN`, `WSTATE`, and `%gl`.
- **T2M ASRs 16–31:** `%mmu`, `%faddr`, `%fstat`, `%tid`, `%energy`, `%hint`,
  `%ksp`, `%tcb`, and eight privileged scratch ASRs.
- **Scheduling state:** per-strand `mtimecmp`, wait flag, retired counter.

`VER` (`RDPR %ver`) reports `0x0000000100000207` (V9 Figure 26 layout:
manufacturer 0, implementation 1, mask 0, `MAXTL = 2`, `MAXWIN = NWINDOWS − 1 = 7`).

### Fine-grained multithreading

- Each strand owns its full architectural state as listed above.
- One P-core has 4 strands; an E-core uses the same design with
  `NUM_STRANDS = 2` (the RTL is parameterized; the emulator defaults to 4 and
  supports 1–4 via `--strands`).
- The issue stage is in-order and round-robin: if the selected strand is
  waiting (after `wfi` until its timer compare expires), the core tries the
  next strand. No out-of-order structures or branch predictor are modeled.
- The emulator executes one instruction per simulated step across the strand
  ring (traps replace the trapping instruction's step; WFI idle time is
  fast-forwarded in bulk). The RTL prototype uses a two-phase FETCH/EXEC state
  machine and retires one instruction per two cycles. **Cycle counts are
  therefore model-specific**: the same 4-strand test takes 2,631 cycles in the
  emulator and 5,262 cycles in the RTL testbench (exactly 2×).

### Implementation coverage

| Feature | Emulator `t2emu` | RTL `rtl/kestrel_t2m_core.v` |
| --- | --- | --- |
| SPARC V9 integer ALU, shifts, `MULX`, `UDIVX`/`SDIVX` | Yes, full V9 (plus deprecated `UMUL`/`SMUL`/`UDIV`/`SDIV`, `ADDC`/`SUBC`, `POPC`, `MOVcc`, `MOVr`, `MULScc`, tagged `TADDcc`/`TSUBcc` and TV variants) | ALU `add/sub/and/or/xor/andn/orn/xnor` (+cc), `addcc`/`subcc`, shifts `sll/srl/sra` + `*x`, `MULX`; no divide/`popc`/`movcc`/`movr`/tagged ops |
| Delayed control transfer | `Bicc`, `BPcc`, `BPr`, `FBfcc`, `FBPfcc`, `CALL`, `JMPL`, `RETURN`, `Tcc`, DONE/RETRY, `SIR`, annul | `Bicc` (all 16 cond + annul), `CALL`, `JMPL`; no `BPr`/`RETURN`/`Tcc`/DONE/RETRY |
| Loads/stores | All V9 integer and floating-point loads & stores, alternate-space `*A` forms, deprecated `LDD`/`STD`, `LDFSR`/`LDXFSR`/`STFSR`/`STXFSR` | `ldub/lduh/lduw/ldsb/ldsh/ldsw/ldx`, `stb/sth/stw/stx`; no alternate space, FP or `LDD`/`STD` |
| Floating-point unit | Full FPU: 64 × 32-bit `f` registers, FPop1/FPop2 (`FADD`/`FSUB`/`FMUL`/`FDIV`/`FSQRT`, `FMOV`/`FNEG`/`FABS`, `FsMULd`/`FdMULq`, `FCMP`/`FCMPE`, conversions, `FMOVcc`/`FMOVr`), FSR/FPRS, `FBfcc`/`FBPfcc`, `fp_disabled` / `fp_exception_ieee_754` / `fp_exception_other` traps; single/double via IEEE 754 host arithmetic, quad in software binary128 | Not implemented (FP opcodes halt as unsupported) |
| Atomics (`SWAP`, `LDSTUB`, `CASA`/`CASXA` + ASI forms) | Yes (per V9 A.9; CASA requires write permission even on mismatch) | Not implemented (unsupported opcode halts) |
| Register windows / alt globals | 8 windows, `SAVE`/`RESTORE`/`SAVED`/`RESTORED`, spill/fill/clean_window traps, `PSTATE.AG` | Flat 32 registers per strand (`CWP = 0`); no alt globals, no `SAVE`/`RESTORE` |
| Packed SIMD (9 ops) | Yes | Yes |
| CRC32C (`crc32.b`, `crc32.w`) | Yes | Yes |
| `wfi` | Yes: waits for `mtime >= mtimecmp[strand]`, idle fast-forward | Yes: parks the strand |
| `hint 0/1/2` | Yes: sets `%hint` ASR, counts stats | Decoded as no-op (no hint state) |
| State/ASR access | `RD`/`WR` implemented selectors 0, 2, 3, 4, 5, 6 and 16–31 (`%tid`, `%energy`, `%faddr`, `%fstat` read-only); `RDPR`/`WRPR` all listed privileged registers | `RD %tid`, `RD %tick`; `RDPR %pstate/%cansave/%ver`; `WR`/`WRPR` accepted as no-op |
| Privilege levels | User + kernel (`PSTATE.PRIV`) | No (bare metal only) |
| Traps, `ta`, `DONE`/`RETRY`, timer IRQ | Yes | No |
| T2M Micro-MMU | Yes | No |
| Timer / UART / GPIO / finisher | Yes | Finisher watch in testbench only |
| Caches, branch prediction | Not modeled | Not implemented |
| Hardware threads | 4 strands (1–4 via `--strands`) | 4 strands, parameterized `NUM_STRANDS`, `CORE_ID` |

### RTL prototype details

- Top module: `kestrel_t2m_core #(NUM_STRANDS=4, CORE_ID=0)` in
  `rtl/kestrel_t2m_core.v`.
- Ports: clock/reset; combinational instruction memory (`imem_addr`,
  `imem_rdata`, fetched big-endian); data memory (`dmem_we`, `dmem_addr`,
  `dmem_wdata`, `dmem_wstrb`, `dmem_rdata`, 64-bit little-endian aligned
  word); `cycle_count`; `halt_code`; `all_idle`.
- State: per-strand register file (flattened `NUM_STRANDS * 32` words), `PC`
  and `nPC`, icc (`N/Z/V/C`), waiting mask, and per-strand retired state. A
  global round-robin pointer selects the next strand; a 2-state FETCH/EXEC
  FSM retires one instruction every 2 cycles.
- Decode: V9 instruction fields (big-endian word) — Format 2 (`SETHI`, `Bicc`),
  Format 1 (`CALL`), Format 3 op=2 (ALU/system/IMPDEP1) and op=3
  (loads/stores). `halt_code` records the first faulting strand's error:
  `1` = unsupported/illegal opcode, `2` = misaligned access. Unsupported
  system/trap instructions and CAS/SWAP/LDSTUB halt the strand.
- `cycle_count` is 32 bits. Note the RTL does not implement `SAVE`/`RESTORE`,
  window rotation, alternate globals, traps/privilege, or the Micro-MMU.
- Testbench `rtl/tb_kestrel.v` provides 64 KiB of RAM (instructions read
  big-endian, data little-endian), loads a byte-per-line hex image made by
  `t2asm --hexbytes`, watches the finisher address `0x1000FF00`, and prints
  the final memory results and a `PASS` line.
- Simulation is run with Icarus Verilog (`-g2005`).

## 3. T2M Micro-MMU

The Micro-MMU replaces the SPARC V9 MMU and is controlled by ASR `%mmu`
(selector 16). When bit 0 is clear, addresses pass through untranslated and no
permission checks occur (bare mode, used by reset code and bare-metal tests).
When enabled:

- Virtual address: VPN = `va[31:22]` (10 bits, 0..1023), page offset =
  `va[21:0]` (4 MiB pages).
- Root table: 1024 × 4-byte little-endian PTEs at physical
  `%mmu & ~0xFFF`; the kernel puts it at `0x00030000` and sets
  `%mmu = 0x00030001`.
- Translation: read PTE at `root + VPN*4` from physical RAM; physical address
  = `(pte[31:22] << 22) | offset`.
- Virtual addresses with bits above bit 31 set fault.
- PTE bits: `V`=0x1, `R`=0x2, `W`=0x4, `X`=0x8, `U`=0x10.
- User accesses require `U`; kernel accesses ignore `U`. Missing permission or
  `V=0` raises `instruction_access_exception` (TT 0x008) for fetch or
  `data_access_exception` (TT 0x030) for data; misalignment raises TT 0x034.
  An access outside RAM/device space raises TT 0x030/0x008.
- On a translation, permission, or alignment fault the model writes the virtual
  address to `%faddr` and the access kind to `%fstat` (bit 0 valid, bit 1 write,
  bit 2 fetch); `JMPL`/`RETURN` target misalignment reports only the valid bit.

The kernel installs four entries:

| VPN | Virtual range | PTE | Mapping |
| --- | --- | --- | --- |
| 0 | `0x00000000`–`0x003FFFFF` | `0x0000000F` | Kernel page, RWX; code, data, TCBs, trap table, stacks, root page table |
| 1 | `0x00400000`–`0x007FFFFF` | `0x0040001F` | User page, RWX + U; `/sbin/init` and user stacks |
| 2 | `0x00800000`–`0x00BFFFFF` | `0x00800007` | Initrd page, kernel RW; T2X1 executable |
| 64 | `0x10000000`–`0x103FFFFF` | `0x10000007` | Thingmabob device page, kernel RW |

The root table is 4 KiB. Because 4 MiB superpages cover the entire platform,
a translation is one table read with no second-level walk. Physical RAM is
64 MiB in `t2emu`, but XNU-T2M maps only the four pages above.

Faults dispatched by the kernel's trap layer check `TSTATE.PSTATE.PRIV`
(bit 10 of TSTATE): a fault taken in user mode prints a message, marks the
thread zombie, and schedules another thread or exits 1; a fault taken in kernel
mode prints the kernel panic message and writes finisher 1.

## 4. Traps and privilege (emulator + kernel)

T2M uses the SPARC V9 trap model (`docs/isa.md` section 5 has the full TT
table):

- On a trap: `TSTATE ← CCR[39:32] : ASI[31:24] : PSTATE[19:8] : CWP[4:0]`,
  `TPC ← PC`, `TNPC ← nPC`, `TT ← trap type`, `TL++`; `PSTATE.AG = 1`,
  `PRIV = 1`, `IE = 0`, `AM = PEF = RED = 0`, `CLE ← old TLE`; `MM`, `TLE`,
  `PID` unchanged; vector = `(TBA & ~0x7FFF) | (old_TL > 0 ? 0x4000 : 0) |
  (TT << 5)`.
- `DONE` sets `PC ← TNPC`, `nPC ← TNPC + 4` (skip); `RETRY` sets `PC ← TPC`,
  `nPC ← TNPC` (re-execute). Both restore `PSTATE`/`CWP`/`ASI`/`CCR` from
  `TSTATE` and decrement `TL`.
- `SAVE`/`RESTORE` move `CWP` and update window counters; `SAVED`/`RESTORED`
  update them from trap handlers. Spill trap types are 0x080..0x0BF and fill
  types 0x0C0..0x0FF (other-window bit 0x20 and the selected `WSTATE` field in
  bits 4:2); `SAVE` raises clean_window (TT 0x024 in this model) when
  `CLEANWIN − CANRESTORE = 0`. Window traps adjust `CWP` as in V9 §6.4.2.4
  (spill: `CWP + CANSAVE + 2`; fill: `CWP − 1`; clean_window: `CWP + 1`).
  The kernel and RTL tests keep `CWP = 0`.
- Implemented trap types: 0x008 instruction access, 0x010 illegal instruction,
  0x011 privileged opcode, 0x020 fp_disabled, 0x024–0x027 clean_window (base
  vector 0x024), 0x028 division by zero, 0x030 data access, 0x034 unaligned
  address, 0x037 privileged action, 0x04A timer interrupt, 0x080..0x0FF window
  spill/fill, and 0x100+n for `ta n`.
- Timer interrupts: the emulator takes TT 0x04A for a strand before fetching
  when `PSTATE.IE = 1`, `mtime >= mtimecmp[strand]` and `PIL < 10`. `wfi`
  wakes when `mtime >= mtimecmp[strand]`; with `IE = 1` the timer trap is
  taken before the next instruction. The kernel arms only `mtimecmp[0]` with
  `mtime + 6000` and runs all user threads on strand 0.

See [xnu-t2m/README.md](../xnu-t2m/README.md) for the kernel's trapframe/TCB
conventions and scheduler, and [isa.md](isa.md) for precise instruction rules.

## 5. Emulator (`t2emu`)

`emu/t2emu.cpp` is a single-file C++17 reference model.

- **Memory:** 64 MiB RAM at `0x0`; 64 KiB decoded MMIO window at `0x10000000`
  (byte-granular register backing); finisher at `0x1000FF00`.
- **Devices:** UART0 transmit, SYSINFO ID/revision, timer `mtime` and
  `mtimecmp[0..3]`, PMU DVFS request + modeled energy readback, GPIO
  LEDs/inputs, finisher. See [thingmabob.md](thingmabob.md).
- **Execution:** 4 strands by default (1–4 via `--strands`), round-robin. Each
  executed step advances `mtime` by 1 cycle; a `wfi`-blocked strand sleeps
  until its timer compare. When every strand is waiting, the emulator
  fast-forwards `mtime` to the earliest wake deadline and counts those cycles
  as idle. Instructions are fetched big-endian; data uses `PSTATE.CLE` (and
  ASI bit 3 for explicit alternate space).
- **Inputs:** `--kernel FILE` loads a raw binary at `0x0` or a T2X1 image
  payload at its header load address (entry goes into `PC`/`nPC`);
  `--init FILE` copies the initrd file bytes to `0x800000` (XNU-T2M expects a
  T2X1 header there); `--strands N`; `--max-cycles N` (default 20,000,000);
  `--quiet` suppresses UART echo.
- **Outputs:** UART to stdout; `--stats` summary to stderr; `--stats-json FILE`
  for structured stats (including the captured UART log and `"isa"` string);
  `--uart-file FILE`; `--trace` instruction trace. The process exit code
  equals the finisher value; emulator-side codes are 2 for bad arguments/files,
  124 for the cycle limit and 3 for deadlock. A T2X1 initrd rejected by the
  kernel exits through the finisher with code 1.
- **No hidden magic:** the emulator executes the same assembled instructions
  and trap/MMU rules described in the ISA document. The kernel is not
  special-cased.

### Analytical energy model

`t2emu` adds an energy estimate per retired instruction. It is an
**illustrative analytical model**, not a measured or calibrated power model.

| Component | Value |
| --- | --- |
| Modeled clock | 1.4 GHz |
| Static SoC power | 42 mW (active whenever simulated time passes) |
| Base cost per retired instruction | 0.10 nJ |
| Extra per ALU instruction | 0.08 nJ |
| Extra per multiply/divide | 0.30 nJ |
| Extra per load/store | 0.22 nJ |
| Extra per SIMD instruction | 0.12 nJ |
| Extra per CRC32C instruction | 0.28 nJ |
| Extra per atomic instruction | 0.24 nJ |
| Extra per FP instruction | 0.20 nJ |
| Extra per system instruction | 0.35 nJ |
| Trap entry cost (per trap taken; the trapping instruction does not retire) | 0.30 nJ |
| Dynamic cost per WFI idle cycle | 0.004 nJ |

Branches and jumps pay only the base cost. Floating-point instructions pay
base + FP surcharge; ASR/system instructions, `MEMBAR`, `wfi` and `hint` pay
base + system surcharge; traps pay the separate trap term.
Note that a syscall (`ta 0`) is a trap, so it pays the trap term rather than a
system-instruction surcharge.

Formulas:

```text
dynamic_energy = Σ retired instruction costs + traps + WFI idle cycle costs
total_energy   = dynamic_energy + 42 mW × (cycles / 1.4 GHz)
avg_power      = total_energy / (cycles / 1.4 GHz)
```

For the current XNU-T2M boot: 34,406 retired instructions, 47,629 model cycles
(34,441 active, 13,188 idle), 8.07 µJ dynamic energy and 9.50 µJ total,
average ≈279.3 mW over 0.0340 ms of simulated time. The static term
(42 mW × 0.0340 ms ≈ 1.43 µJ) dominates this very short run. Treat all values
as relative model outputs only.

## 6. Verification

`make test` runs `tests/run_tests.sh`, which builds required artifacts and
checks:

1. **ISA conformance** — `tests/isa_test.s` exits 0 after 152 numbered tests
   (193 `%o0 == %o1` comparisons; the runner prints "checks")
   covering the full SPARC V9 instruction set: integer ALU, shifts,
   multiply/divide, `MULScc`, tagged add/sub, `BPr`/`MOVcc`/`MOVr`, loads and
   stores (including deprecated `LDD`/`STD` and little-endian word order),
   branches and annul, `CALL`/`JMPL`, `CCR`; the FPU (single/double/quad
   arithmetic, `FSQRT`, conversions, `FCMP`/`FCMPE`, NaN rules, FSR/FPRS,
   `FBfcc`/`FBPfcc`/`FMOVcc`/`FMOVr`, FP loads/stores incl. `LDFSR`/`LDXFSR`,
   `fp_disabled` / `fp_exception_ieee_754` / `fp_exception_other` traps with
   `ftt = 1/3/6`, quad register alignment); `ILLTRAP`; `SIR` (TT 0x004 via the
   RED_state vector); the T2M extensions (all 9 SIMD ops, both CRC32C ops,
   `wfi`, `hint`); CAS/SWAP/LDSTUB atomics; state/ASR access; window
   `SAVE`/`RESTORE` behavior; illegal/privileged/divide-by-zero/unaligned/
   tag-overflow/software traps with `DONE`/`RETRY`; a user-mode phase entered
   via `RETRY` with privileged-opcode and `ta` traps; and read-only MMIO
   behavior. (Exit code 0 = pass; a failing comparison reports its test
   number as the finisher code.) Observed: exit 0, 3,295 cycles, 18 traps,
   retired classes `fp=129`, `simd=9`, `crc=2`. The software quad-precision routines
   were also checked during development against an exact rational reference
   (3,710/3,710 cases for add/sub/mul/div/sqrt and conversions in all four
   rounding modes); that harness is not part of the repository.
2. **T2X container** — the host test unpacks `build/init.t2x` (1,096 bytes)
   and recomputes its CRC32C, size, load address, entry and version.
3. **XNU-T2M boot** — runs the kernel with `--init build/init.t2x --stats
   --stats-json ...`, checks required UART lines (banner, V9-base CPU line,
   Micro-MMU, SoC ID, initrd load, CRC/SIMD demo results, three clean thread
   exits, poweroff), checks the `"isa"` field starts with `"T2M ISA v2.0"`, and
   checks stats thresholds (retired > 5,000; traps ≥ 10; syscalls ≥ 10; timer
   IRQs ≥ 1; WFI count ≥ 1; idle cycles > 0; SIMD ≥ 1 and CRC ≥ 3 retired;
   `classes.fp == 0` (the kernel path executes no FP); perf/efficient hints;
   positive modeled energy; strand 0 retired > 0).
4. **4-strand test on emulator** — runs the same assembled program as the RTL
   test (sums, `vadd.b8`, CRC32C, done flags, WFI parking); observed exit 0 in
   2,631 cycles.
5. **Vector microbenchmark** — checks that scalar and `vadd.b8` checksums match
   (`0x80`) and that `vadd.b8` uses less than one quarter of the scalar cycles;
   observed scalar 641 cycles vs `vadd.b8` 73 cycles (8.78×).
6. **RTL simulation** — compiles `rtl/kestrel_t2m_core.v` + `rtl/tb_kestrel.v`
   with Icarus Verilog and checks for `PASS` and all four done flags. If
   `iverilog`/`vvp` are not found, this case is skipped with a clear message
   and does not fail the suite.

Observed run in this workspace (5 passed, 0 failed, 1 skipped; Icarus
Verilog is not on PATH here, so the RTL case is skipped):

```text
PASS  ISA v2.0 conformance (152 checks: full SPARC V9 integer/FPU/privileged ISA, SIMD, CRC32C, CAS/SWAP/LDSTUB, ASR, windows, traps, user mode, MMIO)
PASS  T2X executable container and CRC32C header (1096 bytes)
PASS  XNU-T2M boot, 3 user threads, syscalls, timer preemption, WFI idle, clean poweroff
PASS  4-strand T2M base-ISA sum + vadd.b8 + CRC32C test on the emulator
      emulator cycles for 64 byte adds: scalar=641, vadd.b8=73 (8.78x)
PASS  mobile ISA microbenchmark (vadd.b8 checksum matches scalar; cycles reduced)
SKIP  Kestrel T2M RTL prototype: Icarus Verilog not on PATH (set IVERILOG/VVP or install iverilog)
```

The RTL testbench is unchanged and still passes in an earlier run with Icarus
Verilog 12.0 (`PASS` at cycle 5,262, done flags `1 1 1 1`).

The RTL script honors `IVERILOG`, `VVP` and `IVERILOG_ARGS` environment
variables (or the same names as `make` variables) for nonstandard installs.

Separate from `make test`, `make die-check` validates the real ASIC die
artifacts in `die/` (`thingmabob.gds`, `thingmabob.die.json` and
`thingmabob_dieshot.png`) and the archived reports in `flow/reports/` with the
independent GDSII/manifest/PNG parser in `tests/asic_check.py`; it does not
regenerate them. `make dieshot` rasterizes the annotated die diagram directly
from the existing GDSII geometry with `tools/render_asic_dieshot.py` (optical-style
base plus translucent measured placement-density zones in fixed bay-index ranges,
edge-pin labels, a power-strap callout and a title band; overlay counts, pin
ticks and strap numbers are derived from the same GDS). Observed
`make die-check`:
**PASS** — GDSII v3 `kestrel_t2m_core`, 148 structures, 223,367,576 bytes, 34
layer/datatype pairs, 562,889 top-level SREFs, 26,716,052 flattened boundary
instances, bounds 2205.335 × 2216.055 µm; decoded 1600 × 1806 annotated PNG
metadata and pixel hash match with 177 sampled colour bins; manifest, input hashes and
17 archived reports match. Open-source signoff results (Magic/KLayout DRC 0,
XOR 0, Netgen LVS unique match, antenna 0/0, clean 3-corner post-route timing
at 80 ns with remaining max slew/cap DRVs, and the missed 50 ns target) are
recorded in [die/README.md](../die/README.md); `.github/workflows/asic.yml`
re-runs the LibreLane signoff tail from the archived routed checkpoint.

**Coverage gaps:** the ISA conformance test covers illegal, privileged,
divide-by-zero, unaligned, tag-overflow, `fp_disabled` (both `FEF = 0` and
`PEF = 0`), `fp_exception_ieee_754` and `fp_exception_other` traps, `SIR`
(TT 0x004; user-mode `SIR` as NOP), plus a user-mode trap/`RETRY` phase, but
not Micro-MMU page/permission faults, window spill/fill/clean_window trap
entry, `SAVED`/`RESTORED`, the `TL = MAXTL` error_state halt, kernel panic, or
syscall error returns (`EBADF`/`EFAULT`/`ENOSYS`). Soft-quad and FP edge cases beyond the ISA test
(reserved FPop encodings, `FMOVcc`/`FMOVr` opf checks, quad alignment on
loads/stores) were exercised in scratch tests during development only. The RTL test exercises four-strand sums,
`vadd.b8`, CRC32C, done flags and WFI parking; RTL `CALL`/`JMPL`, signed and
halfword loads/stores, `hint`, misaligned-access halt and unsupported-opcode
halt paths are implemented but not exercised by that test. Emulator tests do
not compare against a third-party SPARC V9 simulator.

## 7. Limits and next steps

**Not built yet**

- VIS, a V9 MMU/ASI context model, a full RED_state machine (normal traps in
  RED_state use the normal table; error_state is a halt) and non-timer
  interrupts (the V9 instruction set itself, including the FPU, is implemented
  in the emulator).
- Privilege, traps, interrupts, FPU and the Micro-MMU in RTL; the RTL
  prototype is bare-metal with a flat register window.
- A physical 2P + 2E cluster, coherent interconnect, power/clock/thermal
  domains and P/E task placement. Hints are recorded, not enforced.
- Caches and a real memory hierarchy; the model is flat memory with a
  one-level Micro-MMU.
- Floating point, privilege and wider crypto in RTL; the emulator FPU is a
  reference model, not a hardware unit.
- Silicon measurement or foundry signoff. The layout in `die/` is a real
  Sky130A standard-cell core built from the RTL with LibreLane 3.1.0rc1,
  using the 4-strand P-core configuration. It has no SRAM macros, no padframe
  and no SoC peripherals. Physical implementation started at a 50 ns
  (20 MHz) target, which failed post-route SS setup by 21.36 ns; the signed-off
  clock is 80 ns (12.5 MHz). Magic/KLayout DRC, XOR, Netgen LVS and antenna pass
  (LVS extracts SPICE from routed DEF/LEF), but post-route max slew/cap DRV
  violations remain and the flow is not foundry-qualified. See
  `die/README.md` for exact numbers and skipped steps.
- A physical implementation of the full 2P + 2E SoC. The die is core-only; the
  64 MiB RAM exists only in `t2emu`. The annotated die PNG in `die/` is a
  stylized optical-style render of the real GDSII geometry with overlays
  computed from the same GDS; the boxes are measured placement-density zones,
  not hard macros, and it is not a silicon micrograph or fabrication result.

**Natural next steps**

1. Add privilege, trap entry/return, register-window rotation and an MMU to
   RTL, then boot a minimal kernel image in simulation.
2. Add a shared cluster bus and instantiate multiple cores with per-core
   `NUM_STRANDS` (2 or 4) so the 2P + 2E specification is exercised in
   simulation.
3. Model instruction/data caches and a small branch predictor so cache-stall
   hiding by strands can be studied.
4. Replace the illustrative energy table with data from synthesis and
   gate-level or RTL power estimation.
5. Broaden XNU-T2M with per-thread address spaces, IPC and SMP scheduling
   across hardware strands.
