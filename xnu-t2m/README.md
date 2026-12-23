# XNU-T2M 1.0

XNU-T2M is the custom kernel for **Thingmabob / Kestrel T2M**, running on
**T2M ISA v2.0** (full SPARC V9 ISA + T2M mobile extensions); the kernel
itself uses only the base integer subset, traps, ASRs and the Micro-MMU. It
follows XNU's layer split — Mach core, BSD syscall layer, IOKit drivers,
Platform Expert — in a small, self-contained kernel written in SPARC V9-style
assembly.

> **Clean-room notice.** XNU-T2M is a clean-room kernel built on the XNU
> *architecture*. It contains no Apple XNU source code, is not derived from
> Apple's codebase, and is not Darwin-compatible. It is a fork of the design,
> not a source fork. It implements only the small subset described below.

## Layout

| Path | Layer | Role |
| --- | --- | --- |
| `arch/t2m/kernel.s` | top level | Composes the kernel image and places data at `0x10000` |
| `arch/t2m/boot.s` | arch | Reset entry: strand 0 boots, strands 1–3 park in `wfi`; builds the 32 KiB V9 trap table at `0x20000`; clears the root page table at `0x30000`, installs four Micro-MMU entries and enables the MMU; calls Platform Expert |
| `osfmk/t2m/trap.s` | Mach | V9 trap entry: saves TPC/TNPC/TSTATE/TT and all registers into the current TCB, dispatches syscalls (`TT 0x100`), timer (`TT 0x04A`) and faults; restores state and returns with `RETRY` |
| `osfmk/t2m/sched.s` | Mach | Round-robin scheduler across TCBs (`any_runnable`, `schedule_from_trap`) |
| `bsd/kern/bsd_init.s` | BSD | Validates and loads the T2X1 initrd, creates three TCBs, arms the timer, enters user mode via `RETRY`; provides poweroff |
| `bsd/kern/syscall.s` | BSD | Handlers for `exit`, `write`, `yield`, `gettid`, `uptime` |
| `iokit/Drivers/uart.s` | IOKit | Polled UART0 transmit, string output and 32-bit hex output (uses only `%o` registers and `%g0`) |
| `iokit/Drivers/timer.s` | IOKit | Rearms `mtimecmp[0]` for the next 6000-cycle tick; GPIO LED helper |
| `pexpert/thingmabob/platform.s` | Platform Expert | Prints banner, probes SYSINFO ID/revision, initializes PMU DVFS request and GPIO LEDs, hands off to BSD init |
| `platform/thingmabob/data.s` | platform data | Strings, TCB table at `0x12000`, scheduler globals (`cur_slot` `0x123C0`, `ticks` `0x123C8`, `thread_count` `0x123D0`) |
| `include/kernel.inc` | shared | Device and memory map, TCB offsets, trap types, syscall numbers, user TSTATE |
| `../user/init.s` | user space | `/sbin/init`: three roles selected by `SYS_gettid` |

`kernel.s` is assembled as a raw binary loaded at address `0x0` (74,712 bytes
in the current build). Data is placed at `0x10000`, leaving room for kernel
code, the boot stack (top `0x0A0000`), the TCB table, the V9 trap table and the
root page table.

## Memory layout

| Address / range | Size | Contents |
| --- | --- | --- |
| `0x00000000`–`0x0000FFFF` | 64 KiB | Kernel code (reset, trap layer, scheduler, syscalls, drivers, Platform Expert) |
| `0x00010000`–`0x00011FFF` | 8 KiB | Kernel data and strings |
| `0x00012000`–`0x000123BF` | 3 × `0x140` | TCB table (`NUM_TASKS = 3`) |
| `0x000123C0`–`0x000123D7` | 0x18 bytes | Scheduler globals (`cur_slot`, `ticks`, `thread_count`); image ends at 74,712 bytes |
| `0x00020000`–`0x00027FFF` | 32 KiB | V9 trap table: 1024 × 32-byte entries (two 512-entry halves for `TL=0` and `TL>0`) |
| `0x00030000` | 4 KiB | Micro-MMU root page table (1024 × 4-byte little-endian PTEs; 4 used) |
| `0x000A0000` | top | Boot stack (grows down) |
| `0x000B0000`, `0x000C0000`, `0x000D0000` | top | Per-thread kernel stacks (stride `0x10000`) |
| `0x00400000` | 1,064 bytes | `/sbin/init` payload copied from the initrd |
| `0x007F0000`, `0x007E0000`, `0x007D0000` | top | User stacks for threads 1–3 (stride `0x10000`) |
| `0x00800000` | 32-byte header | T2X1 initrd header; payload at `0x00800020` |
| `0x10000000`–`0x1000FFFF` | 64 KiB | Thingmabob MMIO devices |

The root page table entries are `0x0000000F` (VPN 0, kernel RWX),
`0x0040001F` (VPN 1, user RWX + U), `0x00800007` (VPN 2, initrd kernel RW) and
`0x10000007` (VPN 64, devices kernel RW). The MMU is enabled through ASR `%mmu`
(selector 16) with `0x00030001`.

## Boot flow

1. **Reset (`boot.s`).** Every hardware strand starts at `PC = 0`, `nPC = 4`
   with `PSTATE = 0x004` (`PRIV = 1`, data big-endian, interrupts disabled).
   The first instructions read ASR `%tid` (`RD %tid`); strands 1–3 branch to
   `secondary_park` and loop on `wfi`. Strand 0 switches to
   `PSTATE = 0x304` (`PRIV | TLE | CLE`, little-endian data and trap
   endianness) and sets `%sp = 0x0A0000`.
2. **Trap table.** `boot.s` copies a 32-byte 8-word stub 1024 times to
   `0x20000`. Each stub loads the absolute address of `trap_common` into `%g1`
   with `sethi`/`or` and jumps with `jmp %g1` (delay slot `nop`, remaining
   words padding). At trap entry `PSTATE.AG = 1`, so this `%g1` is the
   alternate global register and does not clobber the user's `%g1`. The table
   base is written to `TBA` (selector 5) with `WRPR`.
3. **Micro-MMU.** The 4 KiB root table at `0x30000` is cleared and four PTEs
   are written: kernel `0x0000000F`, user `0x0040001F`, initrd `0x00800007`,
   devices `0x10000007`. `WR %mmu = 0x30001` enables translation, followed by
   `MEMBAR 15`. `%faddr`/`%fstat` record later fault information.
4. **Platform Expert (`platform.s`).** Prints `str_banner`, `str_boot_cpu`
   (the V9-base ISA line) and `str_boot_mmu`, reads `SYSINFO.SOC_ID`
   (`0x54484d42`) and `REVISION` (`0x00010000`), prints the matched-device
   line, writes PMU `DVFS_REQ = 2`, clears GPIO LEDs and jumps to `bsd_init`.
5. **BSD init (`bsd_init.s`).** Checks the T2X1 magic (`0x31583254`) at
   `0x00800000`, validates non-zero payload size, load address ≥ `0x00400000`,
   no load+size overflow, load+size ≤ `0x00800000`, 4-byte aligned entry
   address, entry ≥ load and entry < load+size (failure prints an error and
   writes finisher 1). It copies the payload qwords and tail bytes from
   `0x00800020` to the load address and prints the initrd line.
6. **Thread setup.** For each of the three slots it zeroes a `0x140`-byte TCB
   and fills:

   - `TCB_TPC` = T2X1 entry (`0x400000`), `TCB_TNPC` = entry + 4,
   - `TCB_TSTATE` = `0x88030200` (ASI = `0x88`, NPSTATE = `0x302`
     (`TLE | CLE | IE`), CWP = 0), `TCB_TT` = 0,
   - `TCB_STATE` = `TCB_RUNNABLE` (1), `TCB_TID` = 1, 2, 3,
   - `TCB_USTACK` = `0x7F0000`, `0x7E0000`, `0x7D0000`,
   - `TCB_KSTACK_TOP` = `0x0B0000`, `0x0C0000`, `0x0D0000`,
   - `TCB_O + 48` (user `%sp`/`%o6`) = the user stack top; all other saved
     registers are zero.

7. **Launch.** Sets `thread_count = 3`, `cur_slot = 0`, `ticks = 0`, prints
   the Mach threads and BSD launch lines, arms the first timer tick, sets ASR
   `%tcb` to TCB0, writes `TL = 1` and jumps to `trap_return`. `RETRY` clears
   `TL` to 0 and loads `PSTATE`/`ASI`/`CWP`/`CCR` from `TSTATE`, entering user
   mode at `PC = TPC = 0x400000`, `nPC = TNPC = 0x400004` with
   `PSTATE = 0x302` (`TLE | CLE | IE`, `PRIV = 0`).

## Machine model and scheduling

- **Hardware strands:** 4 exist. The kernel boots and schedules everything on
  **strand 0**; strands 1–3 execute `RD %tid`, `tst`, `bnz`, the branch delay
  slot `nop` and `wfi`, then stay parked. Because their per-strand timer
  compare stays at all ones, the emulator treats them as permanently waiting.
  The generated stats show `strand_insns = [34391, 5, 5, 5]`. The SoC
  specification's 2P + 2E cluster and SMP scheduling across hardware strands
  are not implemented.
- **Register windows:** all kernel and user code keeps `CWP = 0` and never
  executes `SAVE`/`RESTORE`; each thread has a flat 32-register context saved
  in its TCB. No spill/fill handlers are installed.
- **TCB (0x140 bytes, 40 qwords):**

  | Offset | Field | Notes |
  | --- | --- | --- |
  | 0x00 | `TCB_TPC` | Saved `PC` for `RETRY` |
  | 0x08 | `TCB_TNPC` | Saved `nPC` |
  | 0x10 | `TCB_TSTATE` | Saved `TSTATE` (CCR/ASI/PSTATE/CWP) |
  | 0x18 | `TCB_TT` | Saved trap type |
  | 0x20 | `TCB_STATE` | 0 unused, 1 runnable, 3 zombie |
  | 0x28 | `TCB_TID` | 1-based software thread id |
  | 0x30 | `TCB_USTACK` | User stack top |
  | 0x38 | `TCB_KSTACK_TOP` | Kernel stack top |
  | 0x40 | `TCB_G` | Saved `%g1`–`%g7` (7 qwords; `%g0` is not saved) |
  | 0x78 | `TCB_O` | Saved `%o0`–`%o7` (8 qwords) |
  | 0xB8 | `TCB_L` | Saved `%l0`–`%l7` (8 qwords) |
  | 0xF8 | `TCB_I` | Saved `%i0`–`%i7` (8 qwords) |

- **Trap types used:** `TT 0x100` is software trap 0 (`ta 0`, the syscall
  trap); `TT 0x04A` is the level-10 timer interrupt. Spill/fill
  (`0x080`/`0x0C0`) and every other trap go to `trap_fault`.
- **Trap entry:** hardware has already saved `TPC`/`TNPC`/`TSTATE`/`TT`,
  set `TL = 1`, `PSTATE.AG = 1`, `PRIV = 1`, `IE = 0`, `CLE ← TLE = 1` and
  jumped to `TBA + TT*32` (`0x20000 + TT*32` for old `TL = 0`).
  `trap_common` then:
  1. reads the current TCB pointer from ASR `%tcb` into alternate `%g1`
     (`rd %tcb, %g1`) and stores `TPC`, `TNPC`, `TSTATE`, `TT` into the TCB;
  2. stores all `%o`, `%l` and `%i` registers (window registers, unaffected by
     `AG`);
  3. toggles `AG` off (`rdpr %pstate, %g2; wrpr %g2, 1, %pstate` — `WRPR`
     XORs its operand) and reads `%tcb` into normal `%l7`; stores the user's
     `%g1`–`%g7`;
  4. loads `%sp` from `TCB_KSTACK_TOP` and keeps the TCB pointer in `%l7` for
     the handlers;
  5. dispatches on the saved `TT`: `0x100` → `trap_syscall`, `0x04A` →
     `trap_timer`, otherwise → `trap_fault`.

  Kernel helpers called after entry (`uart_puts`, `uart_puthex32`,
  `timer_rearm`, `gpio_set_leds`, `any_runnable`) use only `%o` registers and
  `%g0` and never touch `%g1`–`%g7`, which hold the interrupted thread's
  globals while `AG = 0`.
- **Timer interrupt:** `trap_timer` increments `ticks`, calls
  `gpio_set_leds` with the low 8 bits of `ticks`, calls `timer_rearm`
  (`mtimecmp[0] = mtime + 6000`) and enters `schedule_from_trap`.
- **Syscall return:** `syscall_return` loads the saved TPC (which points at
  the `ta 0` instruction), sets `TPC = TNPC` and `TNPC = TNPC + 4`, then jumps
  to `trap_return`. Handlers write their result into saved `%o0` (`TCB_O + 0`);
  `SYS_yield` advances `TPC`/`TNPC` the same way, writes result 0 and
  schedules.
- **Fault handling:** `trap_fault` tests `TSTATE.PSTATE.PRIV` (bit 10). A
  fault taken in kernel mode prints the kernel panic message, writes finisher
  1 and parks in `wfi`. A user fault prints a termination message, marks the
  current TCB zombie, and either schedules another runnable thread or takes
  the kernel panic path.
- **Trap return (`trap_return`):** reads `%tcb` into `%l0`, writes
  `TPC`/`TNPC`/`TSTATE`/`TT` from the TCB via `WRPR`, toggles `AG` on and
  loads the TCB pointer into alternate `%g1`. It restores `%o`, `%l`, `%i`
  (including `%sp` from `TCB_O + 48`), toggles `AG` off using `%o5` as the TCB
  base, restores `%g1`–`%g7` and `%o4`/`%o5`, and executes `retry`. `RETRY`
  restores `PSTATE`/`ASI`/`CCR`/`CWP` from `TSTATE`, decrements `TL`, and sets
  `PC ← TPC`, `nPC ← TNPC`, resuming at `TPC` in user mode with `IE = 1`.
- **Scheduler (`sched.s`):** state is 0 unused, 1 runnable, 3 zombie.
  `any_runnable` returns 1 if any TCB is runnable. `schedule_from_trap` scans
  starting at `cur_slot`, increments the candidate index first, wraps at
  `thread_count`, computes `TCB = tcb_table + index * 0x140`, and selects the
  first runnable TCB; it stores `cur_slot`, writes the TCB pointer to ASR
  `%tcb` and jumps to `trap_return`. If no runnable TCB exists it enters the
  kernel panic path. The scheduler only runs from traps.

### Syscall ABI

SPARC V9 register conventions: syscall number in **`%g1`**, arguments in
**`%o0`–`%o5`**, result in **`%o0`**, trap via **`ta 0`** (TT 0x100).

| Number | Name | Arguments | Return | Notes |
| --- | --- | --- | --- | --- |
| 0 | `exit` | `%o0` = status (ignored) | does not return | Marks thread zombie; schedules next runnable thread; powers off with finisher 0 when none remain |
| 1 | `write` | `%o0` = fd, `%o1` = buf, `%o2` = len | bytes written or negative error | fd 1 and 2 write to UART0; bad fd returns `-EBADF` (−9); zero length returns 0 without checking the buffer; validates `buf >= 0x400000`, no overflow, `buf + len <= 0x800000`, otherwise `-EFAULT` (−14) |
| 2 | `yield` | — | 0 when resumed | Gives up the rest of the time slice and reschedules |
| 3 | `gettid` | — | 1..3 | 1-based software thread id (current TCB `TID`) |
| 4 | `uptime` | — | timer tick count | Value of the kernel `ticks` variable |
| other | — | — | `-ENOSYS` (−38) | Unknown syscall numbers |

No pointers outside the single 4 MiB user page are accepted. There is one
shared user address space; all three threads execute the same init image with
separate user stacks.

### WFI and idle time

worker-1 executes `wfi` between heartbeats. On strand 0 this waits for the next
timer deadline (`mtimecmp[0]`). The emulator treats the wait as idle cycles and
delivers TT 0x04A on wake. On the current run this produces 13,188 idle cycles
out of 47,629.

## Initrd and `/sbin/init`

The init image is a T2X1 executable assembled from `user/init.s` (`make init`;
1,096 bytes total, 1,064-byte payload, load/entry `0x400000`). The kernel
loads it from the initrd at `0x00800000` into the user page.

- The kernel checks magic `T2X1`, non-zero size, load/size/entry inside
  `[0x400000, 0x800000)`, no overflow, 4-byte aligned entry and entry inside
  the payload. On failure it prints an error and writes finisher 1.
- **The kernel does not verify the header's CRC32C field.** The host test in
  `tests/run_tests.sh` verifies it.

Three threads start on the same entry and branch on `SYS_gettid`:

| TID | Role | What it does |
| --- | --- | --- |
| 1 | `init` | Prints hello, computes CRC32C("123456789") = `0x00000000e3069283` with `lduw`/`crc32.w`/`crc32.b` and a final XOR, computes `vadd.b8(0x0807060504030201, 0x0101010101010101)` = `0x0908070605040302`, yields twice, prints exit, calls `SYS_exit` |
| 2 | `worker-0` | Executes `hint 1` (performance), prints the hint and three heartbeats separated by `SYS_yield`, prints exit, calls `SYS_exit` |
| 3 | `worker-1` | Executes `hint 2` (efficient), prints the hint then three heartbeats separated by `wfi`, prints exit, calls `SYS_exit` |

Observed UART output from `make run-os`:

```text
XNU-T2M 1.0 (Thingmabob) #1
[boot] Kestrel T2M P-core: 4 strands, 64-bit SPARC V9 base + T2M mobile ISA v2.0
[boot] Micro-MMU online: 4 MiB pages, user/kernel isolation
[iokit] Thingmabob SoC 0x54484d42 rev 0x00010000
[iokit] matched uart0@10000000 timer0@10001000 pmu0@10002000 gpio0@10003000
[bsd] init: copied /sbin/init (T2X1) from initrd
[mach] created 3 user threads (4 hardware strands available)
[bsd] launching user space
init: hello from user space on Thingmabob
init: crc32c("123456789") = 0x00000000e3069283
init: vadd.b8 demo = 0x0908070605040302
init: yielding to scheduler
worker-0: hint=perf (P-core)
worker-0: heartbeat
worker-1: hint=efficient (E-core)
init: yielding to scheduler
worker-0: heartbeat
worker-1: heartbeat (wfi)
init: exit 0
worker-0: heartbeat
worker-1: heartbeat (wfi)
worker-0: exit 0
worker-1: heartbeat (wfi)
worker-1: exit 0
[xnu] all tasks exited; Thingmabob poweroff
```

End state: finisher 0, 47,629 cycles, 34,406 retired instructions (IPC 0.722),
34,441 active cycles, 13,188 idle cycles, 35 traps (31 syscalls + 4 timer
IRQs), 4 timer IRQs, 31 syscalls, 6 WFIs, hints auto/perf/efficient = 0/1/1,
LEDs `0x04`, DVFS request 2, per-strand retired `[34391, 5, 5, 5]`. Instruction
classes: ALU 14,776, multiply 14, memory 14,320, SIMD 1, CRC 3, branch 4,633,
atomic 0, system 659. Modeled energy: 8.07 µJ dynamic, 9.50 µJ total,
≈279.3 mW average over 0.0340 ms at 1.4 GHz with a 42 mW static baseline.

## Build and run

From the repository root:

```bash
make kernel init         # build/xnu-t2m.bin and build/init.t2x
make run-os              # boot on build/t2emu with UART log + stats
```

Equivalent manual commands:

```bash
python3 tools/t2asm.py xnu-t2m/arch/t2m/kernel.s -o build/xnu-t2m.bin -l build/xnu-t2m.lst
python3 tools/t2asm.py user/init.s -o build/init.t2x -f t2x -l build/init.lst
build/t2emu --kernel build/xnu-t2m.bin --init build/init.t2x --stats
```

## What XNU-T2M is not

XNU-T2M shares XNU's layer names and broad responsibilities, but it is far
smaller than Apple's XNU:

- No Mach IPC, ports, tasks with separate address spaces, VM objects,
  demand paging or paging to disk.
- No BSD process table, VFS, file descriptors beyond UART stdout/stderr,
  networking or signals.
- No dynamic kernel extensions or device tree; drivers are statically linked
  and selected by the built-in probe.
- No SMP scheduler across hardware strands; one strand runs all user threads
  while three are parked. No asynchronous kernel preemption between strands.
- No per-thread address spaces, `fork`/`exec` or copy-on-write; all threads
  share one user page and one init image.
- No register-window rotation or spill/fill handlers: `CWP` stays 0, threads
  do not use `SAVE`/`RESTORE`, and all registers are saved in the TCB.
- T2X1 CRC32C is not checked by the loader.
- No user/kernel copy primitives beyond the single-page buffer range check in
  `write`; no recovery from user faults beyond terminating the thread; any
  kernel-mode fault or unexpected trap panics and stops with finisher 1.
- No floating-point support (none exists in T2M ISA v2.0) and no V9 memory
  ordering implementation beyond sequential execution and no-op `MEMBAR`.

These limits are intentional for a compact reference kernel that can boot and
exercise the CPU, V9 trap model, Micro-MMU, timer and syscall paths in the
emulator. See [../docs/architecture.md](../docs/architecture.md) for the full
verification story and next steps.
