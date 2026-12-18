# Thingmabob SoC

**Thingmabob (THMB-1000)** is the SoC around the Kestrel T2M CPU. It combines the threaded P-core / E-core cluster model, flat RAM, a Micro-MMU, an interrupt timer, a small set of MMIO devices and a PMU model. The full-system emulator implements all of it; the RTL prototype covers the CPU core and a finisher watch in its testbench.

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
| Micro-MMU | 4 MiB superpages | Implemented (4 kernel page-table entries) | Not implemented |
| Privilege and traps | User + kernel | Implemented | Not implemented |
| Interrupt timer | `mtime` + 4 `mtimecmp` registers | Implemented; 6000-cycle kernel tick on strand 0 | Not implemented |
| UART0, SYSINFO, PMU, GPIO, FINISHER | MMIO devices | Implemented | Finisher watched at `0x1000FF00` in `tb_kestrel.v` |
| Cache hierarchy | None specified | Flat memory, no caches modeled | No caches |
| FPU | Not in T2M ISA v1.0 | None | None |

The 2P + 2E cluster is the SoC target. The working prototype (emulator boot demo and RTL test) instantiates **one 4-strand P-core**.

## 2. Memory map

The emulator has 64 MiB of byte-addressable RAM and a 64 KiB MMIO decode window at `0x10000000`. XNU-T2M builds a one-level Micro-MMU with 4 MiB pages and installs these four entries:

| Virtual / physical range | Size | Permissions | Contents |
| --- | --- | --- | --- |
| `0x00000000`–`0x003FFFFF` | 4 MiB | Kernel RWX | Kernel image (loaded at `0x0`), boot stack at `0x0A0000`, TCB stack tops at `0x0B0000`, `0x0C0000`, `0x0D0000`, kernel data/strings at `0x10000`, page table at `0x0F0000` |
| `0x00400000`–`0x007FFFFF` | 4 MiB | Kernel RWX, user RWX + U | `/sbin/init` payload copied to `0x400000`; user stacks at `0x7F0000`, `0x7E0000`, `0x7D0000` |
| `0x00800000`–`0x00BFFFFF` | 4 MiB | Kernel RW | Initrd: 32-byte T2X1 header at `0x800000`, payload at `0x800020` |
| `0x10000000`–`0x103FFFFF` | 4 MiB | Kernel RW | Thingmabob devices (only the low 64 KiB is decoded) |

Physical RAM from `0x00C00000` to `0x03FFFFFF` exists in the emulator but has no entry in the kernel's page table. User code cannot read kernel, initrd or device pages (`U` bit is clear on them).

### T2X1 executable container

The 32-byte header is eight little-endian 32-bit words (`<4s7I`):

| Offset | Field | Meaning |
| --- | --- | --- |
| 0 | magic | ASCII `T2X1` (little-endian word `0x31583254`) |
| 4 | load | Load address (XNU-T2M requires it inside the user page) |
| 8 | entry | Entry address (must be 4-byte aligned and inside the loaded payload) |
| 12 | size | Payload size in bytes |
| 16 | crc32c | CRC32C of the payload (Castagnoli) |
| 20 | flags | 0 |
| 24 | version | `0x00010000` (1.0) |
| 28 | reserved | 0 |

`t2asm -f t2x` writes this header. The host test suite recomputes and checks the CRC32C. **The kernel currently checks magic, bounds, overflow, entry alignment and entry range, but not the CRC field.**

## 3. MMIO devices

All addresses are physical and identity-mapped in the device page. The emulator decodes `0x10000000`–`0x1000FFFF`. Registers are little-endian; byte, halfword, word and doubleword accesses are supported unless noted.

| Device | Base | Offset | Register | Access | Behavior |
| --- | --- | --- | --- | --- | --- |
| **UART0** | `0x10000000` | `+0x00` | `TX` | Write | Low 8 bits are emitted as a character to stdout and the captured UART log. Reading returns 0. |
| | | `+0x04` | `STATUS` | Read | Always `1` (TX ready). Writes are ignored. |
| **SYSINFO** | `0x10000800` | `+0x00` | `SOC_ID` | Read | `0x54484D42` = ASCII `THMB` (bytes `42 4D 48 54`); writes are ignored |
| | | `+0x04` | `REVISION` | Read | `0x00010000` (revision 1.0); writes are ignored |
| **TIMER0** | `0x10001000` | `+0x00` | `MTIME` | Read/write | 64-bit simulated cycle counter; increments once per model cycle. The kernel reads it in `timer_rearm`. |
| | | `+0x08 + 8*n` | `MTIMECMP[n]` | Read/write | 64-bit compare value for strand `n` (`n = 0..3`). Reset value is all ones. A timer interrupt is pending for strand `n` when `mtime >= mtimecmp[n]`. |
| **PMU** | `0x10002000` | `+0x00` | `DVFS_REQ` | Read/write | Software power-state request (low byte). Platform Expert writes `2` (nominal) at boot. The value is stored and reported; it does not change the model clock. |
| | | `+0x08` | `ENERGY_UJ` | Read | 64-bit read-only total modeled energy in µJ (dynamic + static so far). Writes are ignored. |
| **GPIO** | `0x10003000` | `+0x00` | `LEDS` | Read/write | Low 8 bits represent LEDs. The timer IRQ handler writes the tick count; after three ticks `leds = 0x03`. |
| | | `+0x04` | `INPUTS` | Read | Value `0x5A` (0101_1010b), standing in for board input straps; writes are ignored. |
| **FINISHER** | `0x1000FF00` | `+0x00` | `EXIT` | Write | Any store stops the emulator/testbench and uses the stored low byte as the exit code. Used for test exit and kernel poweroff (`0`). |
| **Other** | window | — | — | R/W | Backed by generic zero-initialized MMIO bytes; no behavior is attached. |

### Timer behavior

- `t2emu` advances `mtime` by 1 for every simulated cycle (executed instruction or stalled/faulting step). A `wfi`-waiting strand is eligible to wake once `mtime >= mtimecmp[strand]`.
- A pending timer interrupt is taken at an instruction boundary when `sstatus.IE = 1`: cause becomes `0x10`, `epc` is the interrupted instruction, `IE` is cleared, and control jumps to the kernel trap vector.
- XNU-T2M arms only `mtimecmp[0]` with `mtime + 6000`. When all strands are waiting and no timer is armed, the emulator reports a deadlock and stops with code 3.
- When all strands sleep, the emulator fast-forwards to the earliest wake deadline, counting the skipped cycles as idle. On the current boot run this accounts for 10,249 of 24,831 cycles.

### Power management model

- `hint 0/1/2` sets the per-strand hint ASR and is counted by the statistics (auto / performance / efficient). It does not move a thread to a different physical core in this prototype.
- `DVFS_REQ = 2` is written by the kernel's Platform Expert at boot.
- The modeled clock is fixed at 1.4 GHz. See [architecture.md](architecture.md) for the analytical energy table.
- `ENERGY_UJ` exposes the same running total in the MMIO map so guest software can read it.

## 4. Boot and power-off sequence

```text
reset
  ├─ strand 0: _start → set boot SP → trap vector → clear page table → install 4 PTEs
  │            → enable Micro-MMU → Platform Expert
  │              ├─ print banner, CPU and MMU lines
  │              ├─ read SYSINFO SOC_ID / REVISION
  │              ├─ print matched uart0/timer0/pmu0/gpio0
  │              ├─ PMU DVFS request = 2; GPIO LEDs = 0
  │              └─ BSD init
  │                   ├─ validate T2X1 header at 0x800000, copy payload to 0x400000
  │                   ├─ create 3 TCBs + 288-byte trapframes + kernel/user stacks
  │                   ├─ print "[mach] created 3 user threads"
  │                   ├─ arm timer (mtime + 6000)
  │                   └─ trap_restore → sret to user mode at 0x400000
  ├─ strands 1–3: wfi forever (parked)
  └─ user threads run; syscalls and timer preemption multiplex on strand 0
       └─ all three exit → kernel_poweroff → FINISHER = 0
```

On the emulator the whole boot takes 24,831 model cycles and ends with exit code 0 and stop reason `finisher`.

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

Exit codes: finisher value when the program writes `FINISHER` (`0` for the kernel); `2` for bad arguments, unreadable files or a malformed T2X kernel; `124` when `--max-cycles` is reached; `3` on deadlock.

Statistics include cycle and retirement counts, IPC, idle/active cycles, traps, timer IRQs, syscalls, WFI count, instruction classes, hints, modeled energy, per-strand retired instruction counts, LEDs, DVFS request and the UART log (`--stats-json`).

## 6. Limits

- Only one 4-strand P-core is instantiated. The 2P + 2E cluster diagram is the target specification.
- No cache hierarchy, coherent fabric or memory controller is modeled.
- `DVFS_REQ` and `hint` are recorded/read back but do not alter clock frequency or route to separate cores.
- The GPIO input register is a simple standing value; there are no interrupt lines from GPIO or UART.
- RTL contains only the CPU core subset plus a testbench finisher; all MMIO devices exist only in `t2emu`.
- No real-time clock or wall-clock behavior: `mtime` is simulation cycles.
