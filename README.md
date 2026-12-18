# Thingmabob: Kestrel T2M + XNU-T2M

**Kestrel T2M** is an OpenSPARC T2-inspired, 64-bit mobile CPU built on the openly published **SPARC V9** instruction set. **T2M ISA v2.0** uses the SPARC V9 manual's encodings and semantics for a base integer subset, and adds mobile extensions in the V9 `IMPDEP1` opcode and implementation-dependent ASRs: packed integer SIMD, CRC32C, `wfi`, `hint`, and a small Micro-MMU.

**Thingmabob** is the SoC around the CPU. **XNU-T2M** is its custom kernel, built as a clean-room fork of the XNU *architecture* (Mach core, BSD syscall layer, IOKit drivers, Platform Expert). A full-system emulator, an RTL core prototype, an assembler and tests are included.

> **Scope in one line:** an emulator-verified CPU, ISA, SoC and kernel stack, plus a bare-metal RTL prototype. It is **not** a complete SPARC V9 implementation, **not** Apple XNU source, and **not** silicon. All energy numbers come from an analytical model.

## What is in the box

| Part | Name | What it is |
| --- | --- | --- |
| CPU | **Kestrel T2M** | 4-strand P-core RTL prototype; 2-strand E-core via `NUM_STRANDS`; SoC spec is 2 P-cores + 2 E-cores = 12 hardware threads |
| ISA | **T2M ISA v2.0** | SPARC V9 base integer subset (32 × 64-bit registers, 8 register windows, alternate globals, `PC`/`nPC` delay slots, big-endian instructions, little-endian data via `PSTATE.CLE`) + T2M mobile extensions (9 packed SIMD ops, 2 CRC32C ops, `wfi`/`hint`, CAS/SWAP/LDSTUB from V9, 4 MiB Micro-MMU via ASRs 16–31) |
| SoC | **Thingmabob (THMB-1000)** | Core cluster, 64 MiB RAM, MMIO devices: UART0, SYSINFO, TIMER, PMU, GPIO, FINISHER |
| Kernel | **XNU-T2M 1.0** | Clean-room XNU-shaped kernel: Mach trap/scheduler, BSD syscalls, IOKit drivers, Platform Expert; boots a 1,096-byte T2X1 `/sbin/init` with 3 threads |
| Emulator | **t2emu** | Full-system reference model with SPARC V9 register windows, privilege, traps, Micro-MMU, timer IRQs, WFI fast-forward, MMIO, statistics and analytical energy model |
| RTL | **Kestrel T2M core** | Bare-metal 4-strand prototype: big-endian fetch, `PC`/`nPC` delay slots, flat 32-register window (`CWP = 0`), ALU/shifts/`MULX`, loads/stores, `Bicc`/`CALL`/`JMPL`, `RD`/`WR`/`RDPR`/`WRPR` subset, 9 SIMD ops + CRC32C, WFI and `hint`; simulated in Icarus Verilog |
| Die | **Thingmabob THMB-1000 die file** | Illustrative 12 × 12 mm GDSII architectural floorplan of the target 2P + 2E spec (14 blocks, 64 MiB RAM, 72 pads), plus SVG preview and JSON manifest; generated from the spec, not synthesized or routed |
| Tools | **t2asm** | Python two-pass SPARC V9-style assembler (raw, T2X1, `--hex`, `--hexbytes`) |

## Verified results

These are the results observed in this workspace. They are simulated or modeled results, not hardware measurements.

| Check | Observed result | Engine |
| --- | --- | --- |
| ISA conformance (`tests/isa_test.s`) | **115/115 checks pass**, exit 0, 1,771 cycles; 8 traps, SIMD 9 / CRC 2 retired, hints perf 1 / efficient 1 | t2emu |
| XNU-T2M boot (`tests/run_tests.sh`) | **exit 0**; 47,629 cycles; 34,406 retired; 34,441 active; 13,188 idle; 35 traps; 4 timer IRQs; 31 syscalls; 6 WFI; hints perf 1 / efficient 1; LEDs `0x04`; DVFS request 2; strand retired `[34391, 5, 5, 5]` | t2emu |
| Modeled energy for the boot run | **8.07 µJ dynamic, 9.50 µJ total**, ≈279.3 mW average at 1.4 GHz with 42 mW static baseline (0.0340 ms simulated) | t2emu analytical model |
| 64-byte packed-add benchmark | scalar **641 cycles** (`0x281`) vs `vadd.b8` **73 cycles** (`0x49`) (**8.78×** fewer cycles); matching checksum `0x80` | t2emu microbenchmark, strand 0 |
| RTL 4-strand test (`tests/rtl_test.s`) | **PASS at cycle 5262**; sums `13ba, 19a5a, 320fa, 4a79a`; `vadd.b8` = `0908070605040302` on all strands; done flags `1 1 1 1`; CRC32C passes | Icarus Verilog 12.0 |
| 4-strand test on emulator | exit 0, 2,631 cycles, `vadd.b8` retired 4 times, CRC 3 times | t2emu |
| Full test runner (`make test`) | **6 passed, 0 failed, 0 skipped** when Icarus Verilog is available; RTL case is skipped cleanly otherwise | t2emu + Icarus |
| Die file check (`tests/die_check.py`) | **PASS**; valid GDSII stream v600: 9 structures, 14 blocks, 81 subblocks, 72 pads, 32 SRAM banks, 16,804 SREFs; SVG preview and manifest match; SVG rendered in a browser with no text overlap or overflow | independent GDSII parser + browser preview |

The XNU-T2M boot output reports CRC32C("123456789") = `0x00000000e3069283` and `vadd.b8` = `0x0908070605040302`; both match the expected values.

The 8.78× figure is an emulator ISA-level microbenchmark with modeled cycles. It is not a silicon speedup claim.

## Quick start

Requirements:

- `g++` with C++17 and `make` (emulator)
- Python 3 (assembler and test checks)
- Icarus Verilog (`iverilog`, `vvp`) optional for the RTL test

```bash
make test        # 6 checks; simulates RTL if iverilog is on PATH, otherwise skips it
make run-os      # boots XNU-T2M and prints UART log + statistics
make isa-test    # 115-check ISA conformance test
make bench       # scalar vs vadd.b8 microbenchmark
make rtl-test    # compile and simulate the RTL core with Icarus Verilog
make die         # regenerate the illustrative GDSII die file, SVG preview and manifest
make die-check   # validate existing die files (no regeneration)
make clean       # remove build/
```

Every build product goes to `build/` (git-ignored). Useful direct commands:

```bash
# XNU-T2M with live statistics and JSON
build/t2emu --kernel build/xnu-t2m.bin --init build/init.t2x --stats \
  --stats-json build/os_stats.json

# ISA test with instruction trace
build/t2emu --kernel build/isa_test.bin --trace --max-cycles 5000

# Assembler help
python3 tools/t2asm.py --help
```

If Icarus Verilog is installed in a nonstandard place, pass its paths:

```bash
make test IVERILOG=/path/to/iverilog VVP=/path/to/vvp IVERILOG_ARGS="-B /path/to/ivl"
```

## How the pieces fit

- **CPU:** Four strands share one in-order engine and take turns issuing. Each strand has its own register file (globals, alternate globals, 8 windows of outs/locals/ins), `PC`/`nPC`, condition codes, trap state and ASRs. The emulator implements the full T2M ISA v2.0; the RTL prototype implements the bare-metal subset at 2 cycles per instruction. See [docs/architecture.md](docs/architecture.md).
- **ISA:** T2M ISA v2.0 takes its encodings, instruction formats, register-window model, delayed control transfer, trap mechanism and integer semantics from the SPARC V9 manual, then adds packed SIMD, CRC32C, `wfi`/`hint` and the Micro-MMU/SoC ASRs. Full reference: [docs/isa.md](docs/isa.md).
- **SoC:** Thingmabob adds flat RAM, a 4 MiB-superpage Micro-MMU and six MMIO devices. The 2P + 2E cluster is specified; the RTL and boot demo exercise one 4-strand P-core. See [docs/thingmabob.md](docs/thingmabob.md).
- **Kernel:** XNU-T2M boots from reset, builds a 32 KiB V9 trap table and a root page table, enables the Micro-MMU, probes Thingmabob through Platform Expert, loads the T2X1 initrd, creates three Mach threads (each with a 0x140-byte TCB), enters user mode with `RETRY`, takes syscalls on `ta 0` (TT 0x100) and timer preemption on TT 0x04A every 6000 cycles, and powers off after all threads exit. See [xnu-t2m/README.md](xnu-t2m/README.md).
- **Emulator:** `t2emu` is the reference model for everything the RTL does not implement (register windows in use, privilege, traps, timer IRQs, CAS/SWAP/LDSTUB, Micro-MMU). It also emits statistics and the analytical energy model.
- **Die:** [die/thingmabob.gds](die/thingmabob.gds) is an illustrative 12 mm × 12 mm GDSII floorplan of the target THMB-1000 specification: 2 P-cores + 2 E-cores, four 16 MiB RAM slices, cluster fabric, Micro-MMU, peripherals, memory controller, I/O & test, and a 72-pad ring. [die/thingmabob.svg](die/thingmabob.svg) is the preview; [die/README.md](die/README.md) has the block table, layer map and limits. It is an architectural drawing, not placed-and-routed or tapeout data.

## Repository layout

```text
.
├── Makefile                 build + test targets
├── README.md
├── bench/vector_bench.s     64-byte scalar vs packed vadd.b8 microbenchmark
├── die/
│   ├── README.md            die floorplan guide, layer map, block table and limits
│   ├── thingmabob.gds       illustrative GDSII die floorplan (THMB-1000)
│   ├── thingmabob.svg       visual die preview
│   └── thingmabob.die.json  machine-readable floorplan manifest and pad map
├── docs/
│   ├── architecture.md      CPU/emulator design, cycle and energy models, limits
│   ├── isa.md               T2M ISA v2.0 reference (SPARC V9 base + T2M extensions)
│   └── thingmabob.md        SoC, memory map, MMIO devices
├── emu/t2emu.cpp            full-system emulator (C++17, no dependencies)
├── rtl/
│   ├── kestrel_t2m_core.v   bare-metal 4-strand RTL prototype (SPARC V9 subset)
│   └── tb_kestrel.v         64 KiB testbench + finisher
├── tests/
│   ├── die_check.py         independent GDSII/SVG/manifest checker
│   ├── isa_test.s           115-check ISA conformance suite
│   ├── rtl_test.s           4-strand CMT + SIMD + CRC32C test
│   ├── run_tests.sh         end-to-end runner used by `make test`
├── tools/
│   ├── gen_die.py           deterministic GDSII/SVG die generator (stdlib only)
│   └── t2asm.py             two-pass SPARC V9-style T2M assembler (raw, T2X1, hex)
├── user/init.s              T2X1 /sbin/init with three thread roles
└── xnu-t2m/                 clean-room XNU-shaped kernel
    ├── include/kernel.inc
    ├── arch/t2m/            reset, trap table, Micro-MMU setup, image composition
    ├── osfmk/t2m/           trap entry/return, TCB scheduler
    ├── bsd/kern/            BSD init + syscalls
    ├── iokit/Drivers/       UART0, timer, GPIO helpers
    ├── pexpert/thingmabob/  Platform Expert probe
    └── platform/thingmabob/ strings and TCB table
```

## Scope and honest limits

- **Not a complete SPARC V9 implementation.** T2M ISA v2.0 implements a base integer subset with standard V9 encodings and semantics: no floating point or VIS (FP opcodes trap `fp_disabled`), no BPr/MOVr/MULScc/TADDcc/TSUBcc, no V9 MMU (replaced by the T2M Micro-MMU), no RED/error state, and `MEMBAR`/`STBAR` do not add ordering beyond the sequential reference model. The platform runs with little-endian data (`PSTATE.CLE = 1`), unlike typical SPARC V9 systems, and the T2M ASRs/MMU are implementation-specific, so existing SPARC V9/OpenSPARC binaries do not run unmodified.
- **XNU-T2M is clean-room.** It follows XNU's layer split, but it contains no Apple source code and is not Darwin-compatible. It is a fork of the design, not a source fork. It is not a UNIX implementation beyond a small init/syscall environment.
- **RTL is a prototype, not a chip.** The RTL implements a bare-metal V9 subset (flat window with `CWP = 0`, integer ALU/shifts/`MULX`, loads/stores, `Bicc`/`CALL`/`JMPL`, `RD`/`WR`/`RDPR`/`WRPR` subset), SIMD, CRC32C, `wfi` and decode-only `hint`. It has no Micro-MMU, privilege modes, traps, register-window rotation, `SAVE`/`RESTORE`, CAS/SWAP/LDSTUB, caches, FPU, branch prediction or real memory bus. Its testbench has 64 KiB of RAM and a finisher watch only.
- **One P-core is exercised.** The kernel and emulator run four hardware strands, but the kernel scheduler currently multiplexes its three user threads on strand 0 and parks strands 1–3 in `wfi`. The 2P + 2E cluster (12 threads) is the SoC specification; the working prototype instantiates one 4-strand P-core. `hint 1` / `hint 2` are recorded by the PMU model, not dispatched to separate physical E-cores.
- **No floating-point unit.** Mobile SIMD is integer packed 8/16/32-bit arithmetic plus CRC32C.
- **Energy and cycle results are modeled.** `t2emu` uses a per-instruction cost table, 42 mW static power and a 1.4 GHz clock assumption. The constants are illustrative and not calibrated against any silicon. The vector benchmark is an emulator microbenchmark.
- **Kernel gaps.** No Mach IPC, VM objects, VFS, networking, dynamic kext loading or SMP scheduler; one shared 4 MiB user page; the T2X1 CRC32C header field is checked by the host test, not yet by the kernel; no full V9 window spill/fill handlers.
- **Test coverage gaps.** The emulator ISA test covers 115 checks including all 9 SIMD ops and both CRC32C ops, traps (illegal, privileged opcode, divide-by-zero, unaligned, `ta` traps), user mode, CAS/SWAP/LDSTUB, ASRs, windows `SAVE`/`RESTORE` and MMIO. It does not cover Micro-MMU page/permission faults, window spill/fill/clean_window trap entry, `SAVED`/`RESTORED`, kernel panic, or syscall error returns (`EBADF`/`EFAULT`/`ENOSYS`). The RTL test exercises four-strand sums, `vadd.b8`, CRC32C, done flags and WFI parking; RTL `CALL`/`JMPL`, signed/halfword loads and stores, `hint`, branch-annul/`BN` and 32-bit ICC edge cases and unsupported-opcode halts are implemented but not covered by that test.
- **No hardware measurements.** No RTL was synthesized, placed, routed or taped out. Speed and power claims are limited to the simulator and analytical model.
- **Die file is illustrative, not layout signoff.** `die/thingmabob.gds` is generated from the THMB-1000 target specification by `tools/gen_die.py`. It is not synthesized from the RTL, not placed or routed, not DRC/LVS checked, has no foundry process or layer mapping, and is not tapeout-ready. It depicts the 2P + 2E target spec, not the single 4-strand RTL prototype.

## Documentation

- [T2M ISA v2.0 reference](docs/isa.md)
- [Architecture, cycle model, energy model and verification](docs/architecture.md)
- [Thingmabob SoC and device map](docs/thingmabob.md)
- [Thingmabob die file guide and layer map](die/README.md)
- [XNU-T2M kernel guide](xnu-t2m/README.md)
