# Thingmabob SoC

**Thingmabob (THMB-1000)** is the SoC around the Kestrel T2M CPU. It combines
the threaded P-core / E-core cluster model, flat RAM, a Micro-MMU, an interrupt
timer, a small set of MMIO devices and a PMU model. Kestrel T2M implements
**T2M ISA v2.0**: the full openly published SPARC V9 instruction set
(integer, floating point and privileged) plus T2M mobile extensions. The full-system emulator implements
all of it; the RTL prototype covers a bare-metal CPU subset and a finisher
watch in its testbench.

## 1. Block diagram

```text
                              Thingmabob SoC (specification)
 ┌────────────────────────────────────────────────────────────────────────────┐
 │                                                                            │
 │   P-core 0 (4 strands)     P-core 1 (4 strands)                            │
 │   Kestrel T2M              Kestrel T2M                                     │
 │         │                        │                                         │
 │   E-core 0 (2 strands)     E-core 1 (2 strands)                            │
 │   Kestrel T2M              Kestrel T2M                                     │
 │         └────────────── NoC / fabric (spec) ─────────────┐                 │
 │                                                          │                 │
 │   64 MiB RAM                         Thingmabob devices (MMIO)             │
 │   0x0000_0000–0x03FF_FFFF            UART0    0x1000_0000                  │
 │   + Micro-MMU (4 MiB pages)          SYSINFO  0x1000_0800                  │
 │                                      TIMER    0x1000_1000                  │
 │                                      PMU      0x1000_2000                  │
 │                                      GPIO     0x1000_3000                  │
 │                                      FINISHER 0x1000_FF00                  │
 │                                      (decoded window 0x1000_0000–0x1000_FFFF) │
 └────────────────────────────────────────────────────────────────────────────┘
```

### Implemented right now

| Block | Specification | Emulator + kernel | RTL prototype |
| --- | --- | --- | --- |
| P-core (4 strands) | 2 instances | One active 4-strand P-core | One 4-strand core (`NUM_STRANDS=4`) |
| E-core (2 strands) | 2 instances | Hints recorded by PMU model; no separate E-core instance | Same module supports `NUM_STRANDS=2`; not instantiated in the testbench |
| Hardware strands used by boot demo | 12 total in spec | 4 present; kernel runs 3 user threads on strand 0 and parks strands 1–3 in `wfi` | 4 concurrent strands in `tests/rtl_test.s` |
| RAM | 64 MiB | 64 MiB | 64 KiB testbench RAM |
| Micro-MMU | 4 MiB superpages | Implemented (4 root-table entries, ASR `%mmu`) | Not implemented |
| Privilege and traps | User + kernel, V9 trap model | Implemented (TT 0x004/0x008/0x010/0x011/0x020/0x021/0x022/0x023/0x024/0x028/0x030/0x034/0x035/0x036/0x037/0x038/0x039/0x04A/0x080/0x0C0/0x100+n) | Not implemented |
| Interrupt timer | `mtime` + 4 `mtimecmp` registers | Implemented; 6000-cycle kernel tick on strand 0 | Not implemented |
| UART0, SYSINFO, PMU, GPIO, FINISHER | MMIO devices | Implemented | Finisher watched at `0x1000FF00` in `tb_kestrel.v` |
| Cache hierarchy | None specified | Flat memory, no caches modeled | No caches |
| FPU | Full V9 FPU (single/double/quad, FPop1/FPop2, FSR/FPRS, FP loads/stores/branches) | Implemented in `t2emu` (FPU disabled until `FPRS.FEF` and `PSTATE.PEF` are set; else `fp_disabled`) | None |

The 2P + 2E cluster is the SoC target. The working prototype (emulator boot
demo and RTL test) instantiates **one 4-strand P-core**.

## 2. Memory map

The emulator has 64 MiB of byte-addressable RAM and a 64 KiB MMIO decode
window at `0x10000000`. XNU-T2M builds a one-level Micro-MMU with 4 MiB pages
(root table at `0x00030000`, enabled with `%mmu = 0x30001`) and installs these
four entries:

| Virtual / physical range | Size | Permissions | Contents |
| --- | --- | --- | --- |
| `0x00000000`–`0x003FFFFF` | 4 MiB | Kernel RWX | Kernel image loaded at `0x0`; kernel data/strings at `0x10000`; TCB table at `0x12000` (3 × 0x140 bytes); V9 trap table at `0x20000`–`0x27FFF` (32 KiB, 1024 × 32-byte stubs); root page table at `0x30000` (4 KiB); boot stack top at `0x0A0000`; thread kernel stack tops at `0x0B0000`, `0x0C0000`, `0x0D0000` |
| `0x00400000`–`0x007FFFFF` | 4 MiB | Kernel RWX, user RWX + U | `/sbin/init` payload copied to `0x400000`; user stack tops at `0x7F0000`, `0x7E0000`, `0x7D0000` |
| `0x00800000`–`0x00BFFFFF` | 4 MiB | Kernel RW | Initrd: 32-byte T2X1 header at `0x800000`, payload at `0x800020` |
| `0x10000000`–`0x103FFFFF` | 4 MiB | Kernel RW | Thingmabob devices (only the low 64 KiB is decoded) |

Physical RAM from `0x00C00000` to `0x03FFFFFF` exists in the emulator but has
no entry in the kernel's page table. User code cannot read kernel, initrd or
device pages (`U` bit is clear on them).

Root-table PTE values (little-endian words): VPN 0 = `0x0000000F`, VPN 1 =
`0x0040001F`, VPN 2 = `0x00800007`, VPN 64 = `0x10000007` (V=1, R=2, W=4,
X=8, U=0x10, PFN in bits 31:22).

### T2X1 executable container

The 32-byte header is eight little-endian 32-bit words (`<4s7I`):

| Offset | Field | Meaning |
| --- | --- | --- |
| 0 | magic | ASCII `T2X1` (little-endian word `0x31583254`) |
| 4 | load | Load address (XNU-T2M requires it inside the user page) |
| 8 | entry | Entry address (must be 4-byte aligned and inside the loaded payload) |
| 12 | size | Payload size in bytes |
| 16 | crc32c | CRC32C of the payload (Castagnoli, init/final `0xFFFFFFFF`) |
| 20 | flags | 0 |
| 24 | version | `0x00010000` (1.0) |
| 28 | reserved | 0 |

`t2asm -f t2x` writes this header. The current `/sbin/init` image is 1,096
bytes (32-byte header + 1,064-byte payload) at load/entry `0x400000`. The
host test suite recomputes and checks the payload CRC32C. **The kernel checks
magic, size bounds, load/entry range and entry alignment, but not the CRC
field.**

## 3. MMIO devices

All addresses are physical and identity-mapped in the device page. The
emulator decodes `0x10000000`–`0x1000FFFF`. Registers are little-endian
because the platform runs with `PSTATE.CLE = 1`; byte, halfword, word and
doubleword accesses are supported unless noted.

| Device | Base | Offset | Register | Access | Behavior |
| --- | --- | --- | --- | --- | --- |
| **UART0** | `0x10000000` | `+0x00` | `TX` | Write | Low 8 bits are emitted as a character to stdout and the captured UART log. Reading returns 0. |
| | | `+0x04` | `STATUS` | Read | Always `1` (TX ready). Writes are ignored. |
| **SYSINFO** | `0x10000800` | `+0x00` | `SOC_ID` | Read | `0x54484D42` = ASCII `THMB`; writes are ignored |
| | | `+0x04` | `REVISION` | Read | `0x00010000` (revision 1.0); writes are ignored |
| **TIMER0** | `0x10001000` | `+0x00` | `MTIME` | Read/write | 64-bit simulated cycle counter; increments once per model cycle. The kernel reads it in `timer_rearm`. |
| | | `+0x08 + 8*n` | `MTIMECMP[n]` | Read/write | 64-bit compare value for strand `n` (`n = 0..3`). Reset value is all ones. A timer interrupt is pending for strand `n` when `mtime >= mtimecmp[n]`. |
| **PMU** | `0x10002000` | `+0x00` | `DVFS_REQ` | Read/write | Software power-state request (low byte). Platform Expert writes `2` (nominal) at boot. The value is stored and reported; it does not change the model clock. |
| | | `+0x08` | `ENERGY_UJ` | Read | 64-bit read-only total modeled energy in µJ (dynamic + static so far). Writes are ignored. |
| **GPIO** | `0x10003000` | `+0x00` | `LEDS` | Read/write | Low 8 bits represent LEDs. Each timer tick writes the tick count; after four ticks `leds = 0x04`. |
| | | `+0x04` | `INPUTS` | Read | Value `0x5A` (0101_1010b), standing in for board input straps; writes are ignored. |
| **FINISHER** | `0x1000FF00` | `+0x00` | `EXIT` | Write | Any store stops the emulator/testbench and uses the stored low byte as the exit code. Used for test exit and kernel poweroff (`0`). |
| **Other** | window | — | — | R/W | Backed by generic zero-initialized MMIO bytes; no behavior is attached. |

### Timer behavior

- `t2emu` advances `mtime` by 1 for every simulated step (instruction or trap).
  A `wfi`-waiting strand sleeps until `mtime >= mtimecmp[strand]`.
- A pending timer interrupt is taken before fetching the next instruction when
  `PSTATE.IE = 1`, `mtime >= mtimecmp[strand]` and `PIL < 10`: trap type is
  0x04A (`interrupt_level_10`), `TPC`/`TNPC` point at the interrupted
  instruction, `PSTATE.IE` is cleared by trap entry, and control jumps through
  the V9 trap vector at `TBA` (the kernel sets `TBA = 0x20000`, so TT 0x04A
  enters at `0x20940`).
- XNU-T2M arms only `mtimecmp[0]` with `mtime + 6000`. When all strands are
  waiting and no timer is armed, the emulator reports a deadlock and stops
  with code 3.
- When all strands sleep, the emulator fast-forwards to the earliest wake
  deadline, counting the skipped cycles as idle. On the current boot run this
  accounts for 13,188 of 47,629 cycles.

### Power management model

- `hint 0/1/2` (IMPDEP1, imm13 0x110..0x112) sets the per-strand `%hint` ASR
  and is counted by the statistics (auto / performance / efficient). It does
  not move a thread to a different physical core in this prototype. The
  privileged `%hint` ASR (selector 21) can also be read/written with `RD`/`WR`.
- `DVFS_REQ = 2` is written by the kernel's Platform Expert at boot.
- The modeled clock is fixed at 1.4 GHz. See
  [architecture.md](architecture.md) for the analytical energy table.
- `ENERGY_UJ` exposes the same running total in the MMIO map so guest software
  can read it; `RD %energy` returns the same value.

## 4. Boot and power-off sequence

```text
reset: every strand starts at PC=0, nPC=4, PSTATE=0x004 (PRIV, data big-endian)
  ├─ strand 0 (RD %tid == 0):
  │    ├─ WRPR PSTATE = 0x304 (PRIV | TLE | CLE) -> little-endian data
  │    ├─ SP = 0x0A0000
  │    ├─ copy 1024 x 32-byte trap stubs to 0x20000; WRPR TBA = 0x20000
  │    ├─ clear root page table at 0x30000 (4 KiB)
  │    ├─ write 4 PTEs (kernel, user, initrd, devices)
  │    ├─ WR %mmu = 0x30001 (root 0x30000 | enable); MEMBAR 15
  │    └─ call platform_init
  │         ├─ print banner, V9-base CPU line and Micro-MMU line
  │         ├─ read SYSINFO SOC_ID / REVISION
  │         ├─ print matched uart0/timer0/pmu0/gpio0
  │         ├─ PMU DVFS request = 2; GPIO LEDs = 0
  │         └─ BSD init
  │              ├─ validate T2X1 header at 0x800000, copy payload to 0x400000
  │              ├─ build 3 TCBs (0x140 bytes each) at 0x12000 with
  │              │  TSTATE=0x88030200 (ASI=0x88, TLE|CLE|IE), TPC=0x400000,
  │              │  kernel stack tops 0xB0000/0xC0000/0xD0000 and
  │              │  user stack tops 0x7F0000/0x7E0000/0x7D0000
  │              ├─ print "[mach] created 3 user threads"
  │              ├─ arm timer: mtimecmp[0] = mtime + 6000
  │              └─ %tcb = TCB0; WRPR TL = 1; jump to trap_return (RETRY)
  ├─ strands 1–3: WFI park loop
  └─ user threads run on strand 0 in window 0 (CWP=0):
       ta 0 -> TT 0x100 syscall; timer -> TT 0x04A; wfi -> wait for timer
       all three threads exit -> kernel_poweroff -> FINISHER = 0
```

On the emulator the whole boot takes 47,629 model cycles (34,406 retired
instructions, 13,188 idle) and ends with exit code 0 and stop reason
`finisher`. The UART log ends with `[xnu] all tasks exited; Thingmabob
poweroff`.

## 5. Emulator command line

```text
build/t2emu [options]

  --kernel FILE        raw binary loaded at 0x0, or T2X1 image payload at its load address
  --bin FILE           alias for --kernel
  --init FILE          initrd file bytes copied to 0x00800000
  --strands N          hardware strands to start (1..4, default 4)
  --max-cycles N       cycle limit (default 20000000)
  --trace              trace executed instructions to stderr
  --stats              print run statistics to stderr
  --stats-json FILE    write statistics and captured UART log as JSON
  --uart-file FILE     write captured UART output to a file
  --quiet              do not echo UART output to stdout
  -h, --help           show help
```

Exit codes: finisher value when the program writes `FINISHER` (`0` for the
kernel); `2` for bad arguments, unreadable files or a malformed T2X kernel;
`124` when `--max-cycles` is reached; `3` on deadlock.

Statistics include the ISA string (`T2M ISA v2.0 (full SPARC V9 ISA + T2M
mobile extensions)`), cycle and retirement counts, IPC, idle/active
cycles, traps, timer IRQs, syscalls, WFI count, instruction classes, hints,
modeled energy, per-strand retired instruction counts, LEDs, DVFS request and
the UART log (`--stats-json`).

## 6. ASIC core die (real GDSII from RTL)

The real ASIC layout is [`die/thingmabob.gds`](../die/thingmabob.gds): a
placed-and-routed Sky130A standard-cell core built from
`rtl/kestrel_t2m_core.v` with LibreLane 3.1.0rc1 (OpenROAD Classic flow). It
uses the **full 4-strand P-core** configuration (`NUM_STRANDS=4`), with die
size 2205.335 × 2216.055 µm (4.887 mm²) and 562,889 placed instances (169,929
standard-cell/tap/buffer/logic/antenna-diode cells, including 7,689 antenna
diodes, plus 392,960 fill/decap cells). It contains **no SRAM macros** and no
FPGA fabric; the RTL register files synthesize into standard-cell flip-flops.
There is no padframe, MMIO, MMU or 64 MiB memory in this core-only layout.

Physical implementation started at a 50 ns (20 MHz) target, but post-route SS
setup at 50 ns failed by 21.36 ns (8,082 violations); the signed-off clock is
**80 ns (12.5 MHz)** with 16 ns IO delays. Post-route setup/hold pass all three
STA corners (SS +2.814 ns setup, +0.898 ns hold). Magic DRC 0, KLayout DRC 0,
XOR 0, Netgen LVS unique match and antenna 0/0 pass; post-route max slew/cap
DRV violations remain and are listed in [`die/README.md`](../die/README.md).

A manifest with hashes, metrics and signoff results is in
[`die/thingmabob.die.json`](../die/thingmabob.die.json), and
[`die/thingmabob_dieshot.png`](../die/thingmabob_dieshot.png) is an annotated
die diagram rendered directly from the flattened GDSII geometry by
[`tools/render_asic_dieshot.py`](../tools/render_asic_dieshot.py): a dark
optical-style base raster (area-coverage dithering, cool bloom, fine grain)
with translucent boxes, bold labels, edge-pin ticks, a power-grid callout and
a title band. Overlay data is derived from the same GDS stream, using a fixed
bay-index selection on the computed 15 x 15 power-bay grid: green boxes mark
the densest standard-cell zones (about 507-582 standard cells per bay versus
~450 for the die-wide bay mean, roughly +13% to +29%), which are still about
80% fill/tap cells, so each box prints both counts; the blue box is the
fill/tap-dominated central zone; pin ticks, layer tags and group captions come
from top-cell TEXT records; and the power-grid callout comes from the 30 met4
+ 30 met5 long strap rectangles, anchored to the computed zone edges and bay
pitch. The boxes are measured placement-density zones, **not hard macros or
functional blocks**.
The flow
configuration and notes are in [`flow/`](../flow/README.md);
[`tests/asic_check.py`](../tests/asic_check.py) independently checks the GDSII,
manifest, PNG and archived reports. See [`die/README.md`](../die/README.md) for
full signoff results, provenance and limits.

The layout is a pre-tapeout core result, not foundry-qualified signoff and not
silicon. The 2P + 2E SoC cluster with cache, fabric and MMIO remains a
specification/emulator target rather than this die. The die-diagram palette,
lighting and overlays are illustrative and stylized, not a micrograph. Render
and check with `make dieshot` and `make die-check`.

## 7. Limits

- Only one Kestrel T2M core is instantiated in the RTL. The 2P + 2E cluster
  diagram and the 64 MiB RAM in `t2emu` show the target specification, not the
  working RTL or the ASIC core layout. The ASIC die is the 4-strand P-core
  configuration and contains no SRAM macros.
- No cache hierarchy, coherent fabric or memory controller is modeled.
- `DVFS_REQ` and `hint` are recorded/read back but do not alter clock
  frequency or route to separate cores.
- The GPIO input register is a simple standing value; there are no interrupt
  lines from GPIO or UART.
- RTL contains only a bare-metal CPU subset plus a testbench finisher; all
  MMIO devices exist only in `t2emu`.
- No real-time clock or wall-clock behavior: `mtime` is simulation cycles.
- T2M ISA v2.0 has no VIS and no V9 MMU (the emulator has the full V9 FPU;
  the RTL has none); see [isa.md](isa.md) section 8 for the complete list of
  V9 omissions.
