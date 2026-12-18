# Kestrel T2M Architecture

This document covers the CPU and ISA design, the emulator's timing and energy models, the RTL prototype, and what was verified.

## 1. Design goals

OpenSPARC T2 (UltraSPARC T2) is a throughput-first server processor: 8 cores × 8 strands (64 hardware threads), two integer execution pipelines per core, floating-point and crypto units, 16 KiB I-cache and 8 KiB D-cache per core, a shared 4 MiB L2, and a large server I/O and power envelope.

Kestrel T2M keeps the core idea — **in-order multithreading hides latency without an out-of-order engine** — and re-cuts it for a phone-class budget:

1. **Fewer strands, smaller cores.** 4 strands per P-core and 2 per E-core. Spec cluster: 2 P-cores + 2 E-cores = 12 hardware threads.
2. **Less per-thread state and decode.** No register windows, no branch delay slots, a flat 32 × 64-bit register file per strand, one 8-bit primary opcode, little-endian memory.
3. **Mobile work in the ISA.** Packed integer SIMD, a CRC32C step instruction, LR/SC atomics, `wfi` and `hint`.
4. **Small translation tables.** A one-level Micro-MMU with 4 MiB superpages: four entries cover the entire Thingmabob platform.
5. **Power-aware hooks.** P/E affinity hints, wait-for-interrupt, a PMU DVFS request register and an energy counter.

The result is deliberately **not** SPARC V9 binary-compatible. See [isa.md](isa.md) for the complete instruction reference.

## 2. CPU model

```text
        Kestrel T2M P-core (spec: 2 P-cores + 2 E-cores; prototype: 1 P-core)
 ┌──────────────────────────────────────────────────────────────────────┐
 │  Strand 0      Strand 1      Strand 2      Strand 3                  │
 │  RF, PC        RF, PC        RF, PC        RF, PC                    │
 │  ASRs          ASRs          ASRs          ASRs                     │
 │  LR/SC resv.   LR/SC resv.   LR/SC resv.   LR/SC resv.               │
 └────────┬───────────┬───────────┬───────────┬─────────────────────────┘
          └───────────┴─────┬─────┴───────────┘
                    round-robin issue (one instruction at a time)
                            │
        fetch ──► decode ──► execute ──► writeback / memory
                            │
   ┌────────────┬───────────┼───────────┬────────────┬─────────────┐
   │ INT ALU    │ Branch    │ LSU       │ SIMD      │ CRC32C      │
   │ add/sub…   │ compare&  │ load/store│ 8B/4H/2W  │ crc32.b/.w  │
   │ mul        │ jump      │ LR/SC     │ packed +  │             │
   │            │           │ fence     │ min/max   │             │
   └────────────┴───────────┴───────────┴───────────┴─────────────┘
       system/power: rdasr, wrasr, trap, sret, wfi, hint
```

### Fine-grained multithreading

- Each strand owns its full architectural state: 32 × 64-bit registers, PC, privilege, trap registers, reservation address, wait state and timer compare value.
- One P-core has 4 strands; an E-core uses the same design with `NUM_STRANDS = 2`.
- The issue stage is in-order and round-robin: if the selected strand is waiting (for example, after `wfi` until its timer compare expires), the core tries the next strand. No out-of-order structures or branch predictor are modeled.
- The emulator runs one instruction per simulated cycle across the strand ring. The RTL prototype uses a two-phase FETCH/EXEC state machine and retires one instruction per two cycles. **Cycle counts are therefore model-specific**; the same test takes 1,778 cycles in the emulator and 3,556 cycles in the RTL testbench.

### Pipeline and implementation coverage

| Feature | Emulator `t2emu` | RTL `rtl/kestrel_t2m_core.v` |
| --- | --- | --- |
| Base integer ISA, branches, jumps | Yes | Yes |
| Loads/stores | Yes | Yes (64-bit aligned data port + byte strobes) |
| Packed SIMD (9 ops) | Yes | Yes |
| CRC32C (`crc32.b`, `crc32.w`) | Yes | Yes |
| LR/SC atomics, `fence` | Yes | Yes |
| `wfi` | Yes | Yes |
| `hint` | Yes: sets hint ASR and records stats | Decoded as no-op (no hint state or PMU counters) |
| ASRs | Full set (threadid, tvec, epc, cause, tval, ksp, hint, cycle, sstatus, mmu, usp) | `rdasr` for threadid and cycle; no writable ASR state |
| Privilege levels | User + kernel | No (bare metal only) |
| Traps, `trap`, `sret`, timer IRQ | Yes | No |
| T2M Micro-MMU | Yes | No |
| Timer / UART / GPIO / finisher | Yes | Finisher watch in testbench only |
| Caches, FPU, branch prediction | Not modeled | Not implemented |
| Hardware threads | 4 strands | 4 strands, parameterized `NUM_STRANDS`, `CORE_ID` |

### RTL prototype details

- Top module: `kestrel_t2m_core #(NUM_STRANDS=4, CORE_ID=0)` in `rtl/kestrel_t2m_core.v`.
- Ports: clock/reset; combinational instruction memory (`imem_addr`, `imem_rdata`); data memory (`dmem_we`, `dmem_addr`, `dmem_wdata`, `dmem_wstrb`, `dmem_rdata`); `cycle_count`; `halt_code`; `all_idle`.
- State: per-strand register file (flattened `NUM_STRANDS * 32` words), PC, waiting mask, and LR/SC reservation word/valid bit. A global round-robin pointer selects the next strand; a 2-state FETCH/EXEC FSM gives one instruction every 2 cycles.
- `cycle_count` is 32 bits. Unsupported system operations halt the strand and set `halt_code`.
- Testbench `rtl/tb_kestrel.v` provides 64 KiB of RAM, loads a byte-per-line hex image made by `t2asm --hexbytes`, watches the finisher address `0x1000FF00`, and prints the final memory results and a `PASS` line.
- Simulation is run with Icarus Verilog (`-g2005`). The RTL has no caches, no MMU, no trap logic and no privilege checks. The full-system behavior lives in `t2emu` and XNU-T2M.

## 3. T2M Micro-MMU

The Micro-MMU is optional; when ASR `mmu` bit 0 is clear, addresses pass through untranslated (bare mode, used by reset code and bare-metal tests). When enabled:

- Virtual address: VPN = `va[31:22]` (10 bits, 0..1023), page offset = `va[21:0]` (4 MiB pages).
- Root table: 1024 × 4-byte PTEs at physical `mmu & ~0xFFF`; the kernel puts it at `0x000F0000`.
- Translation: read PTE at `root + VPN*4`; physical address = `(pte[31:22] << 22) | offset`.
- Virtual addresses with bits above bit 31 set fault.
- PTE bits: `V`=0x1, `R`=0x2, `W`=0x4, `X`=0x8, `U`=0x10.
- User accesses require `U`; kernel accesses ignore `U`. Missing permission or `V=0` raises cause `0x04` (page fault) with `tval = va`. An access outside RAM/device space raises cause `0x03`.

The kernel installs four entries:

| VPN | Virtual range | PTE | Mapping |
| --- | --- | --- | --- |
| 0 | `0x00000000`–`0x003FFFFF` | `0x0000000F` | Kernel page, RWX; contains code, TCBs, stacks, page table |
| 1 | `0x00400000`–`0x007FFFFF` | `0x0040001F` | User page, RWX + U; `/sbin/init` and user stacks |
| 2 | `0x00800000`–`0x00BFFFFF` | `0x00800007` | Initrd page, kernel RW; T2X1 executable |
| 64 | `0x10000000`–`0x103FFFFF` | `0x10000007` | Thingmabob device page, kernel RW |

The page table is 4 KiB. Because 4 MiB superpages cover the entire platform, a translation is one table read with no second-level walk. Physical RAM is 64 MiB in `t2emu`, but XNU-T2M maps only the four pages above.

Faults raised while already in kernel mode (saved `sstatus.PPRIV = 1`) jump to the kernel panic path; user faults print a message, mark the thread a zombie, and schedule another thread or exit with code 1.

## 4. Traps and privilege (emulator + kernel)

- Trap causes: `0` syscall, `1` breakpoint, `2` illegal instruction, `3` access fault, `4` page fault, `5` privilege violation, `0x10` timer interrupt, `0x11` reserved wakeup, `0x20+n` for `trap n` (n ≥ 2).
- On a trap: `epc` is saved (`pc+4` for `trap` instructions, the current `pc` for interrupts/faults); `cause` and `tval` are updated; a user→kernel trap saves user `r30` in ASR `usp` and loads `r30` from ASR `ksp`; `sstatus.PIE` copies `IE`, `sstatus.PPRIV` copies old privilege, `IE` is cleared; privilege becomes kernel; `pc = tvec`; any LR/SC reservation is cleared.
- `sret` restores `pc = epc`, privilege from `PPRIV`, `IE` from `PIE`, clears `PPRIV`/`PIE`, and restores user `r30` from `usp` when returning to user mode.
- Timer interrupts are taken at instruction boundaries when `sstatus.IE = 1` and `mtime >= mtimecmp[strand]`. `wfi` wakes when the timer deadline is reached; with `IE = 1`, the interrupt traps before the next instruction.

See [xnu-t2m/README.md](../xnu-t2m/README.md) for the kernel's trapframe and scheduler conventions, and [isa.md](isa.md) for the precise instruction rules.

## 5. Emulator (`t2emu`)

`emu/t2emu.cpp` is a single-file C++17 reference model.

- **Memory:** 64 MiB RAM at `0x0`; 64 KiB decoded MMIO window at `0x10000000` (byte-granular register backing); finisher at `0x1000FF00`.
- **Devices:** UART0 transmit, SYSINFO ID/revision, timer `mtime`/`mtimecmp[0..3]`, PMU DVFS request + modeled energy readback, GPIO LEDs/inputs, finisher. See [thingmabob.md](thingmabob.md).
- **Execution:** 4 strands (or `--strands N` where supported by the machine; defaults to 4), round-robin. Each executed instruction advances `mtime` by 1 cycle; a `wfi`-blocked strand sleeps until its timer compare. When every strand is waiting, the emulator fast-forwards `mtime` to the earliest wake deadline and counts those cycles as idle.
- **Inputs:** `--kernel FILE` loads a raw binary at `0x0` or a T2X1 image payload at its header load address (entry goes into `pc`/`epc`); `--init FILE` copies the initrd file bytes to `0x800000` (XNU-T2M expects a T2X1 header there); `--strands N` starts 1–4 hardware strands (default 4); `--max-cycles N` (default 20,000,000); `--quiet` suppresses UART echo.
- **Outputs:** UART to stdout; `--stats` summary to stderr; `--stats-json FILE` for structured stats (including captured UART log); `--uart-file FILE`; `--trace` instruction trace. The process exit code equals the finisher value; emulator-side codes are 2 for bad arguments/files, 124 for the cycle limit and 3 for deadlock. A T2X1 initrd rejected by the kernel exits through the finisher with code 1.
- **No hidden magic:** the emulator executes the same assembled instructions and trap/MMU rules described in the ISA document. The kernel is not special-cased.

### Analytical energy model

`t2emu` adds an energy estimate per retired instruction. It is an **illustrative analytical model**, not a measured or calibrated power model.

| Component | Value |
| --- | --- |
| Modeled clock | 1.4 GHz |
| Static SoC power | 42 mW (active whenever simulated time passes) |
| Base cost per retired instruction | 0.10 nJ |
| Extra per ALU instruction | 0.08 nJ |
| Extra per multiply | 0.30 nJ |
| Extra per load/store | 0.22 nJ |
| Extra per SIMD instruction | 0.12 nJ |
| Extra per CRC32C instruction | 0.28 nJ |
| Extra per atomic instruction | 0.24 nJ |
| Extra per system instruction | 0.35 nJ |
| Trap entry cost (per trap taken; the trapping instruction does not retire) | 0.30 nJ |
| Dynamic cost per WFI idle cycle | 0.004 nJ |

Branches and jumps pay only the base cost. ASR/system instructions, `fence`, `sret`, `wfi` and `hint` pay base + system surcharge; traps pay the separate trap term.

Formulas:

```text
dynamic_energy = Σ retired instruction costs + traps + WFI idle cycle costs
total_energy   = dynamic_energy + 42 mW × (cycles / 1.4 GHz)
avg_power      = total_energy / (cycles / 1.4 GHz)
```

For the current XNU-T2M boot: 14,548 retired instructions, 24,831 model cycles, 4.02 µJ total (3.27 µJ dynamic), average ≈226.5 mW over 0.0177 ms of simulated time. The static term dominates this very short run. Treat all values as relative model outputs only.

## 6. Verification

`make test` runs `tests/run_tests.sh`, which builds required artifacts and checks:

1. **ISA conformance** — `tests/isa_test.s` exits 0 after 50 checks covering base operations, branches, jumps, loads/stores, SIMD, CRC32C, LR/SC, ASR, hint behavior and read-only MMIO registers. (Exit code 0 = pass; a failing check reports its test number as the finisher code.)
2. **T2X container** — the host test unpacks `build/init.t2x` and recomputes its CRC32C, size, load address, entry and version.
3. **XNU-T2M boot** — runs the kernel with `--init build/init.t2x --stats --stats-json ...`, checks required UART lines (banner, SoC ID, Micro-MMU, initrd load, CRC/SIMD demo results, three clean thread exits, poweroff) and checks stats thresholds (retired > 5,000; traps ≥ 10; syscalls ≥ 10; timer IRQs ≥ 1; WFI count ≥ 1; idle cycles > 0; SIMD/CRC retired; perf/efficient hints; positive modeled energy).
4. **4-strand test on emulator** — runs the same assembled program as the RTL test.
5. **Vector microbenchmark** — checks that scalar and `vadd.b8` checksums match, and that `vadd.b8` uses less than one quarter of the scalar cycles.
6. **RTL simulation** — compiles `rtl/kestrel_t2m_core.v` + `rtl/tb_kestrel.v` with Icarus Verilog and checks for `PASS` and all four done flags. If `iverilog`/`vvp` are not found, this case is skipped with a clear message and does not fail the suite.

Observed run in this workspace (6 passed, 0 failed, 0 skipped):

```text
PASS  ISA v1.0 conformance (50 checks: base, SIMD, CRC32C, LR/SC, ASR, read-only MMIO)
PASS  T2X executable container and CRC32C header (936 bytes)
PASS  XNU-T2M boot, 3 user threads, syscalls, timer preemption, WFI idle, clean poweroff
PASS  4-strand sum + vadd.b8 + CRC32C test on the emulator
      emulator cycles for 64 byte adds: scalar=577, vadd.b8=65 (8.88x)
PASS  mobile ISA microbenchmark (vadd.b8 checksum matches scalar; cycles reduced)
PASS  Kestrel T2M RTL prototype in Icarus Verilog (4 strands, 3556 cycles)
```

The RTL script honors `IVERILOG`, `VVP` and `IVERILOG_ARGS` environment variables (or the same names as `make` variables) for nonstandard installs.

**Coverage gaps:** the RTL test exercises four-strand sums, `vadd.b8`, CRC32C, done flags and WFI parking; RTL LR/SC and halfword/word store-lane paths are implemented but not exercised by that test. Emulator tests do not cover page faults, privilege violations, illegal instructions, kernel panic, or syscall error returns (`EBADF`/`EFAULT`/`ENOSYS`).

## 7. Limits and next steps

**Not built yet**

- Caches and a real memory hierarchy; the model is flat memory with a one-level MMU.
- Privilege, traps, interrupts and the Micro-MMU in RTL; the RTL prototype is bare-metal.
- A physical 2P + 2E cluster, coherent interconnect, power/clock/thermal domains and P/E task placement. Hints are recorded, not enforced.
- Floating-point and wider crypto beyond CRC32C.
- Synthesis, timing closure, area/power characterization or any silicon measurement.

**Natural next steps**

1. Add privilege, trap entry/return and an MMU to RTL, then boot a minimal kernel image in simulation.
2. Add a shared cluster bus and instantiate multiple cores with per-core `NUM_STRANDS` (2 or 4) so the 2P + 2E specification is exercised in simulation.
3. Model instruction/data caches and a small branch predictor so cache-stall hiding by strands can be studied.
4. Replace the illustrative energy table with data from synthesis and gate-level or RTL power estimation.
5. Broaden XNU-T2M with per-thread address spaces, IPC and SMP scheduling across hardware strands.
