# Thingmabob: Kestrel T2M + XNU-T2M

**Kestrel T2M** is an OpenSPARC T2-inspired, 64-bit mobile CPU built on the openly published **SPARC V9** instruction set. **T2M ISA v2.0** uses the SPARC V9 manual's encodings and semantics for the full V9 instruction set (integer, floating point and privileged), and adds mobile extensions in the V9 `IMPDEP1` opcode and implementation-dependent ASRs: packed integer SIMD, CRC32C, `wfi`, `hint`, and a small Micro-MMU.

**Thingmabob** is the SoC around the CPU. **XNU-T2M** is its custom kernel, built as a clean-room fork of the XNU *architecture* (Mach core, BSD syscall layer, IOKit drivers, Platform Expert). A full-system emulator, an RTL core prototype, an assembler and tests are included.

> **Scope in one line:** an emulator-verified CPU, ISA, SoC and kernel stack, plus a bare-metal RTL prototype. It is **not** a complete SPARC V9 implementation outside the instruction set (no VIS, no V9 MMU, simplified RED/error state), **not** Apple XNU source, and **not** silicon. All energy numbers come from an analytical model.

## What is in the box

| Part | Name | What it is |
| --- | --- | --- |
| CPU | **Kestrel T2M** | 4-strand P-core RTL prototype; 2-strand E-core via `NUM_STRANDS`; SoC spec is 2 P-cores + 2 E-cores = 12 hardware threads |
| ISA | **T2M ISA v2.0** | Full SPARC V9 instruction set in the emulator (integer incl. tagged ops/MULScc/MOVr/BPr, FPU with single/double/quad precision, FPop1/FPop2, FSR/FPRS, FP loads/stores/branches, privileged ops incl. `SIR`/`ILLTRAP`; 32 × 64-bit registers, 8 register windows, alternate globals, `PC`/`nPC` delay slots, big-endian instructions, little-endian data via `PSTATE.CLE`) + T2M mobile extensions (9 packed SIMD ops, 2 CRC32C ops, `wfi`/`hint`, 4 MiB Micro-MMU via ASRs 16–31). Not implemented: VIS, V9 MMU, V9 deferred-trap queue, full RED/error state, non-timer interrupts |
| SoC | **Thingmabob (THMB-1000)** | Core cluster, 64 MiB RAM, MMIO devices: UART0, SYSINFO, TIMER, PMU, GPIO, FINISHER |
| Kernel | **XNU-T2M 1.0** | Clean-room XNU-shaped kernel: Mach trap/scheduler, BSD syscalls, IOKit drivers, Platform Expert; boots a 1,096-byte T2X1 `/sbin/init` with 3 threads |
| Emulator | **t2emu** | Full-system reference model with the full SPARC V9 ISA (including the FPU), register windows, privilege, traps, Micro-MMU, timer IRQs, WFI fast-forward, MMIO, statistics and analytical energy model |
| RTL | **Kestrel T2M core** | Bare-metal 4-strand prototype: big-endian fetch, `PC`/`nPC` delay slots, flat 32-register window (`CWP = 0`), ALU/shifts/`MULX`, loads/stores, `Bicc`/`CALL`/`JMPL`, `RD`/`WR`/`RDPR`/`WRPR` subset, 9 SIMD ops + CRC32C, WFI and `hint`; simulated in Icarus Verilog |
| Die | **Kestrel T2M core ASIC GDSII** | Real placed-and-routed Sky130 standard-cell core synthesized from the RTL with LibreLane 3.1.0rc1 (OpenROAD), using the full 4-strand P-core configuration at an 80 ns (12.5 MHz) signoff clock after a 50 ns (20 MHz) implementation target missed post-route SS setup: 2205.335 × 2216.055 µm (4.887 mm²), 562,889 placed instances (169,929 standard-cell/tap/buffer/logic/antenna-diode plus 392,960 fill/decap cells, including 7,689 antenna diodes), **no SRAM macros** and no FPGA fabric; includes a JSON manifest and an annotated die-diagram PNG rendered from the actual GDSII geometry. Open-source checks: Magic/KLayout DRC 0, XOR 0, Netgen LVS unique match, antenna 0/0, 3-corner post-route setup/hold met at 80 ns (max slew/cap DRVs documented). Core-only pre-tapeout result, not foundry signoff |
| Tools | **t2asm** | Python two-pass SPARC V9-style assembler (raw, T2X1, `--hex`, `--hexbytes`) |

## Verified results

These are the results observed in this workspace. They are simulated or modeled results, not hardware measurements.

| Check | Observed result | Engine |
| --- | --- | --- |
| ISA conformance (`tests/isa_test.s`) | **152/152 numbered checks pass** (193 comparisons), exit 0, 3,295 cycles; 18 traps, FP 129 / SIMD 9 / CRC 2 retired, hints perf 1 / efficient 1 | t2emu |
| XNU-T2M boot (`tests/run_tests.sh`) | **exit 0**; 47,629 cycles; 34,406 retired; 34,441 active; 13,188 idle; 35 traps; 4 timer IRQs; 31 syscalls; 6 WFI; hints perf 1 / efficient 1; LEDs `0x04`; DVFS request 2; strand retired `[34391, 5, 5, 5]` | t2emu |
| Modeled energy for the boot run | **8.07 µJ dynamic, 9.50 µJ total**, ≈279.3 mW average at 1.4 GHz with 42 mW static baseline (0.0340 ms simulated) | t2emu analytical model |
| 64-byte packed-add benchmark | scalar **641 cycles** (`0x281`) vs `vadd.b8` **73 cycles** (`0x49`) (**8.78×** fewer cycles); matching checksum `0x80` | t2emu microbenchmark, strand 0 |
| RTL 4-strand test (`tests/rtl_test.s`) | **PASS at cycle 5262**; sums `13ba, 19a5a, 320fa, 4a79a`; `vadd.b8` = `0908070605040302` on all strands; done flags `1 1 1 1`; CRC32C passes | Icarus Verilog 12.0 |
| 4-strand test on emulator | exit 0, 2,631 cycles, `vadd.b8` retired 4 times, CRC 3 times | t2emu |
| Full test runner (`make test`) | **6 passed, 0 failed, 0 skipped** when Icarus Verilog is available; RTL case is skipped cleanly otherwise | t2emu + Icarus |
| Die file check (`tests/asic_check.py`) | **PASS**; GDSII v3 library `kestrel_t2m_core`: 148 structures, 223,367,576 bytes, 34 layer/datatype pairs, top 562,889 SREFs, 26,716,052 flattened boundary instances, bounds 2205.335 × 2216.055 µm; 1600 × 1806 annotated PNG source/pixel SHA-256 match with 177 sampled colour bins; manifest, inputs and 17 archived reports match. Signoff: Magic DRC 0, KLayout DRC 0/257 rules, XOR 0, Netgen LVS unique match (DEF/LEF extraction), antenna 0/0, clean 3-corner post-route timing at 80 ns (12.5 MHz) with max slew/cap DRVs reported; 50 ns target missed | independent GDSII/manifest/PNG checker |

The XNU-T2M boot output reports CRC32C("123456789") = `0x00000000e3069283` and `vadd.b8` = `0x0908070605040302`; both match the expected values.

The 8.78× figure is an emulator ISA-level microbenchmark with modeled cycles. It is not a silicon speedup claim.

## Quick start

Requirements:

- `g++` with C++17 and `make` (emulator)
- Python 3 (assembler and test checks)
- Git LFS (`git-lfs`) for `die/thingmabob.gds` and `flow/checkpoint/routed.odb`; run `git lfs install` and `git lfs pull` after cloning
- Icarus Verilog (`iverilog`, `vvp`) optional for the RTL test

```bash
make test        # 6 checks; simulates RTL if iverilog is on PATH, otherwise skips it
make run-os      # boots XNU-T2M and prints UART log + statistics
make isa-test    # 152-check ISA conformance test
make bench       # scalar vs vadd.b8 microbenchmark
make rtl-test    # compile and simulate the RTL core with Icarus Verilog
make die-check   # validate the real GDSII die, manifest, annotated die-diagram PNG and reports
make dieshot     # render die/thingmabob_dieshot.png from the existing GDSII file
make die         # alias for die-check (the GDS comes from the LibreLane flow in flow/)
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
- **ISA:** T2M ISA v2.0 takes its encodings, instruction formats, register-window model, delayed control transfer, trap mechanism and integer/FPU semantics from the SPARC V9 manual, then adds packed SIMD, CRC32C, `wfi`/`hint` and the Micro-MMU/SoC ASRs. Full reference: [docs/isa.md](docs/isa.md).
- **SoC:** Thingmabob adds flat RAM, a 4 MiB-superpage Micro-MMU and six MMIO devices. The 2P + 2E cluster is specified; the RTL and boot demo exercise one 4-strand P-core. See [docs/thingmabob.md](docs/thingmabob.md).
- **Kernel:** XNU-T2M boots from reset, builds a 32 KiB V9 trap table and a root page table, enables the Micro-MMU, probes Thingmabob through Platform Expert, loads the T2X1 initrd, creates three Mach threads (each with a 0x140-byte TCB), enters user mode with `RETRY`, takes syscalls on `ta 0` (TT 0x100) and timer preemption on TT 0x04A every 6000 cycles, and powers off after all threads exit. See [xnu-t2m/README.md](xnu-t2m/README.md).
- **Emulator:** `t2emu` is the reference model for everything the RTL does not implement (register windows in use, privilege, traps, timer IRQs, CAS/SWAP/LDSTUB, Micro-MMU). It also emits statistics and the analytical energy model.
- **Die:** [die/thingmabob.gds](die/thingmabob.gds) is a real Sky130A standard-cell GDSII layout of the `kestrel_t2m_core` RTL, produced by the LibreLane 3.1.0rc1 Classic flow (OpenROAD place-and-route, Magic/Netgen/KLayout signoff tools) in [flow/](flow/README.md). The 223.4 MB file is stored with Git LFS, so run `git lfs install` and `git lfs pull` after cloning. It uses the **full 4-strand P-core** configuration (`NUM_STRANDS=4`): 2205.335 × 2216.055 µm (4.887 mm²), 562,889 placed instances (169,929 standard-cell/tap/buffer/logic/antenna-diode plus 392,960 fill/decap cells, including 7,689 antenna diodes), with **no SRAM macros** (the RTL register files become standard-cell flip-flops). Physical implementation started at a 50 ns (20 MHz) target, but post-route SS setup at 50 ns failed by 21.36 ns (8,082 violations); the signed-off clock is **80 ns (12.5 MHz)** with 16 ns IO delays, where post-route setup/hold pass all three corners. It is a core-only layout without a padframe, SRAM, FPGA fabric or SoC peripherals. [die/thingmabob_dieshot.png](die/thingmabob_dieshot.png) is an annotated die diagram rasterized directly from the flattened GDSII geometry by `tools/render_asic_dieshot.py`: a dark optical-style base with translucent green/blue measured placement-density zones, bold labels, edge-pin ticks, a power-grid callout and a title band. Overlay measurements (class and zone counts, pin ticks, strap pairs) are derived from the same GDS stream; the zone rectangles are fixed bay-index ranges on the computed 15 x 15 power-bay grid, mostly fill/tap cells, and are not hard macros. Its colors and optics are stylized, not a micrograph. [die/README.md](die/README.md) has the flow summary, signoff results and limits, including remaining max slew/cap DRV and open-source-only caveats.

## Repository layout

```text
.
├── .github/workflows/asic.yml  CI: tests + die check; LibreLane 3.1.0rc1 signoff tail from routed checkpoint
├── Makefile                 build + test targets
├── README.md
├── bench/vector_bench.s     64-byte scalar vs packed vadd.b8 microbenchmark
├── die/
│   ├── README.md            real ASIC die guide, flow summary, signoff results and limits
│   ├── thingmabob.gds       placed-and-routed Sky130 standard-cell GDSII (Git LFS; no SRAM macros)
│   ├── thingmabob.die.json  machine-readable manifest, hashes, metrics and signoff summary
│   └── thingmabob_dieshot.png  annotated die diagram rendered from the flattened GDSII geometry
├── docs/
│   ├── architecture.md      CPU/emulator design, cycle and energy models, limits
│   ├── isa.md               T2M ISA v2.0 reference (full SPARC V9 ISA + T2M extensions)
│   └── thingmabob.md        SoC, memory map, MMIO devices
├── emu/t2emu.cpp            full-system emulator (C++17, no dependencies)
├── flow/
│   ├── README.md            LibreLane 3.1.0rc1 Sky130A flow notes and limits
│   ├── config.json          Classic flow configuration (4 strands, 80 ns signoff clock, no SRAM macros)
│   ├── constraints.sdc      timing constraints and reset false path
│   ├── checkpoint/          routed ODB (Git LFS), signoff80.sdc, netlist headers, baseline metrics
│   └── reports/             archived signoff reports and final metrics
├── rtl/
│   ├── kestrel_t2m_core.v   bare-metal 4-strand RTL prototype (SPARC V9 subset)
│   └── tb_kestrel.v         64 KiB testbench + finisher
├── tests/
│   ├── asic_check.py        independent GDSII/manifest/PNG/report checker
│   ├── isa_test.s           152-check ISA conformance suite
│   ├── rtl_test.s           4-strand CMT + SIMD + CRC32C test
│   ├── run_tests.sh         end-to-end runner used by `make test`
├── tools/
│   ├── render_asic_dieshot.py  general GDSII parser and annotated ASIC die diagram renderer
│   ├── render_dieshot.py       PNG/optics helpers shared with the ASIC renderer
│   └── t2asm.py                two-pass SPARC V9-style T2M assembler (raw, T2X1, hex)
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

- **Full V9 instruction set, but not a complete SPARC V9 system.** The emulator implements every SPARC V9 manual instruction, including the FPU (single/double via host IEEE 754 arithmetic, quad in software binary128), tagged add/sub, BPr/MOVr/MULScc, `ILLTRAP` and `SIR`. Not implemented: VIS, `IMPDEP2` (traps illegal), the V9 MMU (replaced by the T2M Micro-MMU), V9 MMU ASRs, the floating-point deferred-trap queue (`FSR.qne = 0`), the full RED_state machine (normal traps in RED_state use the normal table; any trap at `TL = MAXTL` halts in error_state with exit code 5), non-timer interrupts, and `MEMBAR`/`STBAR` ordering beyond the sequential reference model. The platform runs with little-endian data (`PSTATE.CLE = 1`), unlike typical SPARC V9 systems, and the T2M ASRs/MMU are implementation-specific, so existing SPARC V9/OpenSPARC binaries do not run unmodified.
- **XNU-T2M is clean-room.** It follows XNU's layer split, but it contains no Apple source code and is not Darwin-compatible. It is a fork of the design, not a source fork. It is not a UNIX implementation beyond a small init/syscall environment.
- **RTL is a prototype, not a chip.** The RTL implements a bare-metal V9 subset (flat window with `CWP = 0`, integer ALU/shifts/`MULX`, loads/stores, `Bicc`/`CALL`/`JMPL`, `RD`/`WR`/`RDPR`/`WRPR` subset), SIMD, CRC32C, `wfi` and decode-only `hint`. It has no Micro-MMU, privilege modes, traps, register-window rotation, `SAVE`/`RESTORE`, CAS/SWAP/LDSTUB, caches, FPU, branch prediction or real memory bus. Its testbench has 64 KiB of RAM and a finisher watch only.
- **One P-core is exercised.** The kernel and emulator run four hardware strands, but the kernel scheduler currently multiplexes its three user threads on strand 0 and parks strands 1–3 in `wfi`. The 2P + 2E cluster (12 threads) is the SoC specification; the working prototype instantiates one 4-strand P-core. `hint 1` / `hint 2` are recorded by the PMU model, not dispatched to separate physical E-cores.
- **FPU is emulator-only.** The RTL core has no FPU; mobile SIMD is integer packed 8/16/32-bit arithmetic plus CRC32C.
- **Energy and cycle results are modeled.** `t2emu` uses a per-instruction cost table, 42 mW static power and a 1.4 GHz clock assumption. The constants are illustrative and not calibrated against any silicon. The vector benchmark is an emulator microbenchmark.
- **Kernel gaps.** No Mach IPC, VM objects, VFS, networking, dynamic kext loading or SMP scheduler; one shared 4 MiB user page; the T2X1 CRC32C header field is checked by the host test, not yet by the kernel; no full V9 window spill/fill handlers.
- **Test coverage gaps.** The emulator ISA test covers 152 checks: the V9 integer/privileged instructions (incl. BPr, MOVr, MULScc, tagged ops, LDD/STD, ILLTRAP, SIR), the FPU (single/double/quad arithmetic, conversions, FCMP/FCMPE, NaN rules, FSR/FPRS, FBfcc/FBPfcc/FMOVcc/FMOVr, FP loads/stores, fp traps with ftt 1/3/6, quad register alignment), all 9 SIMD ops and both CRC32C ops, traps (illegal, privileged opcode, divide-by-zero, unaligned, tag overflow, `ta`), user mode, CAS/SWAP/LDSTUB, ASRs, windows `SAVE`/`RESTORE` and MMIO. It does not cover Micro-MMU page/permission faults, window spill/fill/clean_window trap entry, `SAVED`/`RESTORED`, kernel panic, or syscall error returns (`EBADF`/`EFAULT`/`ENOSYS`). The RTL test exercises four-strand sums, `vadd.b8`, CRC32C, done flags and WFI parking; RTL `CALL`/`JMPL`, signed/halfword loads and stores, `hint`, branch-annul/`BN` and 32-bit ICC edge cases and unsupported-opcode halts are implemented but not covered by that test.
- **The ASIC die is a core-only pre-tapeout result, not silicon and not foundry signoff.** `die/thingmabob.gds` was synthesized, placed and routed from `rtl/kestrel_t2m_core.v` with LibreLane 3.1.0rc1 (OpenROAD) on Sky130A `sky130_fd_sc_hd`, using the **full 4-strand P-core** configuration (`NUM_STRANDS=4`). Physical implementation started at a **50 ns (20 MHz)** target, but post-route SS setup at 50 ns failed by 21.36 ns (8,082 violations), so the signed-off clock is **80 ns (12.5 MHz)** with 16 ns IO delays (post-route setup slack SS +2.814 / TT +33.900 / FF +45.603 ns, hold slack +0.898 / +0.329 / +0.114 ns, zero setup/hold violations). Magic DRC 0, KLayout DRC 0, KLayout-vs-Magic XOR 0, Netgen LVS unique match and antenna 0/0 pass, but post-route max slew/cap DRV violations remain, Magic.WriteLEF and `Odb.CheckDesignAntennaProperties` were skipped/disabled, no IR-drop/EM analysis ran, and LVS uses DEF/LEF-extracted SPICE. It is a standard-cell core with **no SRAM macros, no padframe, no analog blocks, no SoC peripherals and no FPGA fabric**. The annotated die PNG is a stylized optical-style render of the real GDSII geometry with overlays derived from the same GDS (measured placement-density zones chosen by fixed bay-index ranges, pin labels, power-strap callout); the boxes are mostly fill/tap and are not hard macros, and it is not a micrograph. See [die/README.md](die/README.md) for exact numbers, provenance and limits.

## Documentation

- [T2M ISA v2.0 reference](docs/isa.md)
- [Architecture, cycle model, energy model and verification](docs/architecture.md)
- [Thingmabob SoC and device map](docs/thingmabob.md)
- [Thingmabob die file guide and layer map](die/README.md)
- [XNU-T2M kernel guide](xnu-t2m/README.md)
