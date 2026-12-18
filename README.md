# Thingmabob: Kestrel T2M + XNU-T2M

**Kestrel T2M** is an OpenSPARC T2-inspired, 64-bit mobile CPU and instruction set (**T2M ISA v1.0**). It keeps the threaded, in-order philosophy of OpenSPARC T2 and trades server width for packed SIMD, CRC32C, atomics, superpage memory protection and power hints.

**Thingmabob** is the SoC around the CPU. **XNU-T2M** is its custom kernel, built as a clean-room fork of the XNU *architecture* (Mach core, BSD syscall layer, IOKit drivers, Platform Expert). A full-system emulator, an RTL core prototype, an assembler and tests are included.

> **Scope in one line:** an emulator-verified CPU, ISA, SoC and kernel stack, plus a bare-metal RTL prototype. It is **not** SPARC V9 binary-compatible, **not** Apple XNU source, and **not** silicon. All energy numbers come from an analytical model.

## What is in the box

| Part | Name | What it is |
| --- | --- | --- |
| CPU | **Kestrel T2M** | 4-strand P-core RTL prototype; 2-strand E-core via `NUM_STRANDS`; SoC spec is 2 P-cores + 2 E-cores = 12 hardware threads |
| ISA | **T2M ISA v1.0** | 32-bit fixed encoding, 32 × 64-bit registers, little-endian, no delay slots, no register windows; packed SIMD, CRC32C, LR/SC, `wfi`, `hint`, 4 MiB Micro-MMU |
| SoC | **Thingmabob (THMB-1000)** | Core cluster, 64 MiB RAM, MMIO devices: UART0, SYSINFO, TIMER, PMU, GPIO, FINISHER |
| Kernel | **XNU-T2M 1.0** | Clean-room XNU-shaped kernel: Mach trap/scheduler, BSD syscalls, IOKit drivers, Platform Expert; boots a 936-byte T2X1 `/sbin/init` with 3 threads |
| Emulator | **t2emu** | Full-system reference model with privilege, traps, Micro-MMU, timer IRQs, WFI fast-forward, MMIO, statistics and analytical energy model |
| RTL | **Kestrel T2M core** | Bare-metal 4-strand prototype: base ISA, SIMD, CRC32C, LR/SC, WFI, `rdasr`, decode-only `hint`; simulated in Icarus Verilog (the RTL test covers 4-strand sums, SIMD, CRC32C and WFI parking; LR/SC is implemented but not yet covered by the RTL test) |
| Tools | **t2asm** | Python two-pass assembler with T2X1 container output |

## Verified results

These are the results observed in this workspace. They are simulated or modeled results, not hardware measurements.

| Check | Observed result | Engine |
| --- | --- | --- |
| ISA conformance (`tests/isa_test.s`) | **50/50 checks pass**, exit 0, 512 cycles | t2emu |
| XNU-T2M boot (`tests/run_tests.sh`) | **exit 0**; 24,831 cycles; 14,548 retired; 10,249 idle; 34 traps; 3 timer IRQs; 31 syscalls; 6 WFI; hints perf 1 / efficient 1; LEDs `0x03` | t2emu |
| Modeled energy for the boot run | **3.27 µJ dynamic, 4.02 µJ total**, ≈226.5 mW average at 1.4 GHz with 42 mW static baseline | t2emu analytical model |
| 64-byte packed-add benchmark | scalar **577 cycles** vs `vadd.b8` **65 cycles** (**8.88×** fewer cycles); matching checksum `0x80` | t2emu microbenchmark, strand 0 |
| RTL 4-strand test (`tests/rtl_test.s`) | **PASS at cycle 3556**; sums `13ba, 19a5a, 320fa, 4a79a`; `vadd.b8` = `0908070605040302` on all strands; done flags `1 1 1 1`; CRC32C passes | Icarus Verilog 12.0 |
| Full test runner (`make test`) | **6 passed, 0 failed, 0 skipped** when Icarus Verilog is available; RTL case is skipped cleanly otherwise | t2emu + Icarus |

The XNU-T2M boot output reports CRC32C("123456789") = `0x00000000e3069283` and `vadd.b8` = `0x0908070605040302`; both match the expected values.

The 8.88× figure is an emulator ISA-level microbenchmark with modeled cycles. It is not a silicon speedup claim.

## Quick start

Requirements:

- `g++` with C++17 and `make` (emulator)
- Python 3 (assembler and test checks)
- Icarus Verilog (`iverilog`, `vvp`) optional for the RTL test

```bash
make test        # 6 checks; simulates RTL if iverilog is on PATH, otherwise skips it
make run-os      # boots XNU-T2M and prints UART log + statistics
make isa-test    # 50-check ISA conformance test
make bench       # scalar vs vadd.b8 microbenchmark
make rtl-test    # compile and simulate the RTL core with Icarus Verilog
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

- **CPU:** Four strands share one in-order engine and take turns issuing. Each strand has its own 32 × 64-bit register file, PC and LR/SC reservation. The working RTL prototype implements this core at 2 cycles per instruction; the emulator retires up to one instruction per cycle across strands. See [docs/architecture.md](docs/architecture.md).
- **ISA:** T2M keeps 64-bit registers, `r0 = 0`, `sethi`, traps and ASRs from SPARC V9, then removes delay slots and register windows and adds mobile extensions. Full reference: [docs/isa.md](docs/isa.md).
- **SoC:** Thingmabob adds flat RAM, a 4 MiB-superpage Micro-MMU and six MMIO devices. The 2P + 2E cluster is specified; the RTL and boot demo exercise one 4-strand P-core. See [docs/thingmabob.md](docs/thingmabob.md).
- **Kernel:** XNU-T2M boots from reset, builds a four-entry page table, probes Thingmabob through Platform Expert, loads the T2X1 initrd, creates three Mach threads, enters user mode with `sret`, preempts with a 6000-cycle timer quantum and powers off after all threads exit. See [xnu-t2m/README.md](xnu-t2m/README.md).
- **Emulator:** `t2emu` is the reference model for everything the RTL does not implement yet (Micro-MMU, privilege, traps, timer IRQs). It also emits statistics and the analytical energy model.

## Repository layout

```text
.
├── Makefile                 build + test targets
├── README.md
├── bench/vector_bench.s     64-byte scalar vs packed vadd.b8 microbenchmark
├── docs/
│   ├── architecture.md      CPU/emulator design, cycle and energy models, limits
│   ├── isa.md               T2M ISA v1.0 reference
│   └── thingmabob.md        SoC, memory map, MMIO devices
├── emu/t2emu.cpp            full-system emulator (C++17, no dependencies)
├── rtl/
│   ├── kestrel_t2m_core.v   bare-metal 4-strand RTL prototype
│   └── tb_kestrel.v         64 KiB testbench + finisher
├── tests/
│   ├── isa_test.s           50-check ISA conformance suite (adds read-only MMIO checks)
│   ├── rtl_test.s           4-strand CMT + SIMD + CRC32C test
│   ├── run_tests.sh         end-to-end runner used by `make test`
├── tools/t2asm.py           two-pass T2M assembler (raw + T2X1 output)
├── user/init.s              T2X1 /sbin/init with three thread roles
└── xnu-t2m/                 clean-room XNU-shaped kernel
    ├── include/kernel.inc
    ├── arch/t2m/            reset, Micro-MMU setup, image composition
    ├── osfmk/t2m/           trap layer, TCB scheduler
    ├── bsd/kern/            BSD init + syscalls
    ├── iokit/Drivers/       UART0, timer, GPIO helpers
    ├── pexpert/thingmabob/  Platform Expert probe
    └── platform/thingmabob/ strings and TCB table
```

## Scope and honest limits

- **Not SPARC V9 compatible.** T2M is SPARC V9 / OpenSPARC T2 *inspired*. It has a new opcode map, 8-bit primary opcode, little-endian memory, no register windows and no delay slots. Existing SPARC binaries do not run.
- **XNU-T2M is clean-room.** It follows XNU's layer split, but it contains no Apple source code and is not Darwin-compatible. It is a fork of the design, not a source fork. It is not a UNIX implementation beyond a small init/syscall environment.
- **RTL is a prototype, not a chip.** The RTL implements the base ISA, SIMD, CRC32C, LR/SC, `wfi` and `rdasr`; `hint` decodes as a no-op. It has no Micro-MMU, privilege modes or traps (the emulator and kernel implement those), no caches, no FPU, no branch prediction and no real memory bus. Its testbench has 64 KiB of RAM and a finisher watch only.
- **One P-core is exercised.** The kernel and emulator run four hardware strands, but the kernel scheduler currently multiplexes its three user threads on strand 0 and parks strands 1–3 in `wfi`. The 2P + 2E cluster (12 threads) is the SoC specification; the working prototype instantiates one 4-strand P-core. `hint 1` / `hint 2` are recorded by the PMU model, not dispatched to separate physical E-cores.
- **No floating-point unit.** Mobile SIMD is integer packed 8/16/32-bit arithmetic plus CRC32C.
- **Energy and cycle results are modeled.** `t2emu` uses a per-instruction cost table, 42 mW static power and a 1.4 GHz clock assumption. The constants are illustrative and not calibrated against any silicon. The vector benchmark is an emulator microbenchmark.
- **Kernel gaps.** No Mach IPC, VM objects, VFS, networking, dynamic kext loading or SMP scheduler; one shared 4 MiB user page; the T2X1 CRC32C header field is checked by the host test, not yet by the kernel.
- **Test coverage gaps.** The RTL test exercises four-strand sums, `vadd.b8`, CRC32C, done flags and WFI parking; RTL LR/SC and some store-lane paths are implemented but not covered by that test. Emulator tests do not yet cover page faults, privilege violations, illegal instructions, kernel panic, or syscall error returns (`EBADF`/`EFAULT`/`ENOSYS`).
- **No hardware measurements.** Nothing here was synthesized, placed, routed or taped out. Speed and power claims are limited to the simulator and analytical model.

## Documentation

- [T2M ISA v1.0 reference](docs/isa.md)
- [Architecture, cycle model, energy model and verification](docs/architecture.md)
- [Thingmabob SoC and device map](docs/thingmabob.md)
- [XNU-T2M kernel guide](xnu-t2m/README.md)
