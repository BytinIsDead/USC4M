# XNU-T2M 1.0

XNU-T2M is the custom kernel for **Thingmabob / Kestrel T2M**. It follows XNU's layer split — Mach core, BSD syscall layer, IOKit drivers, Platform Expert — in a small, self-contained kernel written in T2M assembly.

> **Clean-room notice.** XNU-T2M is a clean-room kernel built on the XNU *architecture*. It contains no Apple XNU source code, is not derived from Apple's codebase, and is not Darwin-compatible. It is a fork of the design, not a source fork. It implements only the small subset described below.

## Layout

| Path | Layer | Role |
| --- | --- | --- |
| `arch/t2m/kernel.s` | top level | Composes the kernel image from the included sources and places data at `0x10000` |
| `arch/t2m/boot.s` | arch | Reset entry: strand 0 boots, strands 1–3 park in `wfi`; builds four Micro-MMU entries; enables the MMU; calls Platform Expert |
| `osfmk/t2m/trap.s` | Mach | Trap vector: saves a 288-byte trapframe, dispatches syscalls, timer IRQ and faults, restores frames and returns with `sret` |
| `osfmk/t2m/sched.s` | Mach | Round-robin scheduler across TCBs; called from traps |
| `bsd/kern/bsd_init.s` | BSD | Validates and loads the T2X1 initrd, creates three threads and stacks, arms the timer, enters user mode; provides poweroff |
| `bsd/kern/syscall.s` | BSD | Handlers for `exit`, `write`, `yield`, `gettid`, `uptime` |
| `iokit/Drivers/uart.s` | IOKit | Polled UART0 transmit, string output and 32-bit hex output |
| `iokit/Drivers/timer.s` | IOKit | Rearms `mtimecmp[0]` for the next 6000-cycle tick; GPIO LED helper |
| `pexpert/thingmabob/platform.s` | Platform Expert | Prints banner, probes SYSINFO ID/revision, initializes PMU DVFS request and GPIO LEDs, hands off to BSD init |
| `platform/thingmabob/data.s` | platform data | Strings, TCB table, scheduler globals (`cur_slot`, `thread_count`, `ticks`) |
| `include/kernel.inc` | shared | Device addresses, memory map, trapframe/TCB offsets, syscall numbers, constants |
| `../user/init.s` | user space | `/sbin/init`: three roles selected by `SYS_gettid` |

`kernel.s` is assembled as a raw binary loaded at address `0x0`. Data is placed at `0x10000`, leaving room for the kernel code and the boot stack (top `0x0A0000`).

## Boot flow

1. **Reset (`boot.s`).** Every hardware strand starts at `pc = 0`. Strand 0 reads ASR `threadid` and continues; strands 1–3 loop on `wfi`. Strand 0 sets `sp = 0x0A0000`, sets ASR `tvec` to `trap_entry`, clears the 1024-entry page table at `0x0F0000`, installs four PTEs and enables the Micro-MMU (`mmu = 0x000F0001`), then calls `platform_init`.
2. **Platform Expert (`platform.s`).** Prints the banner and CPU/MMU lines, reads `SYSINFO.SOC_ID` (`0x54484d42`) and `REVISION` (`0x00010000`), prints the matched device line, writes PMU `DVFS_REQ = 2`, clears GPIO LEDs and jumps to `bsd_init`.
3. **BSD init (`bsd_init.s`).** Checks the T2X1 magic at `0x00800000`, validates load/size/entry bounds against `[0x00400000, 0x00800000)`, copies payload qwords plus tail bytes to the load address, and prints the initrd line. It then builds three threads.
4. **Thread setup.** For each of three slots it zeroes a 288-byte trapframe at the top of that thread's kernel stack and fills:
   - trapframe `x30` (user `sp`) = `0x7F0000`, `0x7E0000`, `0x7D0000` for slots 0–2,
   - trapframe `epc` = T2X1 entry (`0x400000`),
   - trapframe `sstatus` = `2` (`PIE = 1`, `PPRIV = 0`; `sret` enters user mode with `IE = 1`),
   - TCB fields: `ksp` = trapframe address, kernel stack top, state = runnable, 1-based TID, entry, user stack.
5. **Launch.** Sets `thread_count = 3`, `cur_slot = 0`, `ticks = 0`, prints the Mach/BSD lines, arms `mtimecmp[0] = mtime + 6000`, loads slot 0's trapframe pointer into `sp` and jumps to `trap_restore`, which executes `sret` to user mode.

## Machine model and scheduling

- **Hardware strands:** 4 exist. The kernel currently boots and schedules everything on **strand 0**; strands 1–3 remain parked in `wfi`. This is why the boot statistics show most retired instructions on T0 and 3 instructions (the park loop) on T1–T3. The SoC specification's 2P + 2E cluster and SMP scheduling across hardware strands are not implemented yet.
- **Trap entry:** hardware switches `r30` to ASR `ksp` and saves user `sp` in `usp` when trapping from user mode. `trap_entry` allocates 288 bytes on the kernel stack and saves `x1`–`x29`, `x30` (from `usp`), `x31` (from `ra`), `epc` and `sstatus`. It dispatches on ASR `cause`.
- **Trap dispatch:**
  - cause `0x00`: syscall (number in saved `x1`),
  - cause `0x10`: timer interrupt — increments `ticks`, writes `ticks` to GPIO LEDs, rearms the timer, then calls `schedule_from_trap`,
  - anything else: user fault handler (prints `str_user_fault`, marks the thread zombie, schedules another thread or exits 1); a fault taken in kernel mode (`saved sstatus.PPRIV = 1`) prints the kernel panic message and exits 1.
- **Syscall return:** each handler writes the return value into the saved `x1` slot (`8(sp)`), then either jumps to `trap_restore` (same thread) or calls `schedule_from_trap`. `SYS_yield` reschedules; `SYS_exit` reschedules or powers off when it was the last runnable thread.
- **Scheduler (`sched.s`):** saves the current `sp` into the current TCB's `ksp` field, scans for the next runnable TCB in round-robin order starting after the current slot, sets `cur_slot`, loads that TCB's saved `sp` and jumps to `trap_restore`. If no runnable TCB exists, it calls the kernel panic path.
- **TCB (48 bytes):** offsets `ksp=0`, `kstack_top=8`, `state=16`, `tid=24`, `entry=32`, `ustack=40`. States: unused 0, runnable 1, zombie 3.
- **Trapframe (288 bytes, 36 qwords):** `x1` at 8, `x30` at 240, `x31` at 248, `epc` at 256, `sstatus` at 264; `x2`–`x29` occupy slots 2–29 (16–232). `x0` is not saved.
- **Timer:** `timer_rearm` sets `mtimecmp[0] = mtime + TIMER_QUANTUM` (6000 cycles). The next timer interrupt preempts whatever is running on strand 0 and reschedules.
- **WFI:** worker-1 executes `wfi` between heartbeats. On strand 0 this waits for the next timer deadline; the emulator treats the interval as idle cycles and delivers the timer interrupt on wake. On the current run this produces 10,249 idle cycles out of 24,831.

## Syscall ABI

Register convention: syscall number in **`t0` (`r1`)**; arguments in **`a0`–`a5` (`r8`–`r13`)**; return value in **`t0` (`r1`)**. User code invokes `syscall` (pseudo for `trap 0`).

| Number | Name | Arguments | Return | Notes |
| --- | --- | --- | --- | --- |
| 0 | `exit` | `a0` = status (ignored) | does not return | Marks thread zombie; schedules next runnable thread; powers off with finisher 0 when none remain |
| 1 | `write` | `a0` = fd, `a1` = buf, `a2` = len | bytes written, or negative error | fd 1 and 2 write to UART0. Validates `len <= 0x400000`, `buf >= 0x400000`, no overflow, `buf + len <= 0x800000`; rejects otherwise with `-EFAULT` (−14); bad fd returns `-EBADF` (−9); zero length returns 0 |
| 2 | `yield` | — | 0 when resumed | Gives up the rest of the time slice and reschedules |
| 3 | `gettid` | — | 1..3 | 1-based software thread id (current slot + 1) |
| 4 | `uptime` | — | timer tick count | Value of the kernel `ticks` variable |
| other | — | — | `-ENOSYS` (−38) | Unknown syscall numbers |

No pointers outside the single 4 MiB user page are accepted. There is one shared user address space; all three threads execute the same init image with separate user stacks.

## Initrd and `/sbin/init`

The init image is a T2X1 executable assembled from `user/init.s` (`make init`; 936 bytes total, 904-byte payload, load/entry `0x400000`). The kernel loads it from the initrd at `0x00800000` into the user page.

- The kernel checks magic `T2X1`, non-zero size, load/size/entry inside `[0x400000, 0x800000)`, no overflow, 4-byte aligned entry and entry inside the payload. On failure it prints an error and writes finisher 1.
- **The kernel does not verify the header's CRC32C field.** The host test in `tests/run_tests.sh` verifies it.

Three threads start on the same entry and branch on `SYS_gettid`:

| TID | Role | What it does |
| --- | --- | --- |
| 1 | `init` | Prints hello, computes CRC32C("123456789") = `0x00000000e3069283` with `crc32.w`/`crc32.b`, computes `vadd.b8(0x0807060504030201, 0x0101010101010101)` = `0x0908070605040302`, yields twice, prints exit, calls `SYS_exit` |
| 2 | `worker-0` | `hint 1` (performance), prints hint and three heartbeats separated by `SYS_yield`, prints exit, calls `SYS_exit` |
| 3 | `worker-1` | `hint 2` (efficient), prints hint then three heartbeats separated by `wfi`, prints exit, calls `SYS_exit` |

Observed UART output from `make run-os`:

```text
XNU-T2M 1.0 (Thingmabob) #1
[boot] Kestrel T2M P-core: 4 strands, 64-bit T2M ISA v1.0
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
worker-1: heartbeat (wfi)
init: yielding to scheduler
worker-0: heartbeat
worker-1: heartbeat (wfi)
init: exit 0
worker-0: heartbeat
worker-1: heartbeat (wfi)
worker-0: exit 0
worker-1: exit 0
[xnu] all tasks exited; Thingmabob poweroff
```

End state: finisher 0, 24,831 cycles, 14,548 retired instructions, 10,249 idle cycles, 34 traps, 3 timer IRQs, 31 syscalls, 6 WFIs, hints auto/perf/efficient = 0/1/1, LEDs `0x03`, DVFS request 2. Modeled energy: 3.27 µJ dynamic, 4.02 µJ total, ≈226.5 mW average at 1.4 GHz with a 42 mW static baseline.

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

XNU-T2M shares XNU's layer names and broad responsibilities, but it is far smaller than Apple's XNU:

- No Mach IPC, ports, tasks with separate address spaces, VM objects or paging to disk.
- No BSD process table, VFS, file descriptors beyond UART stdout/stderr, networking or signals.
- No dynamic kernel extensions or device tree; drivers are statically linked and selected by the built-in probe.
- No SMP scheduler across hardware strands; one strand runs all user threads while three are parked.
- No per-thread address spaces or `fork`/`exec`; all threads share one user page and one init image.
- T2X1 CRC32C is not checked by the loader.
- No user/kernel copy primitives beyond the single-page buffer range check in `write`.
- The scheduler only receives control through traps (syscall/timer/fault); there is no asynchronous kernel preemption between strands.

These limits are intentional for a compact reference kernel that can boot and exercise the CPU, MMU, trap, timer and syscall paths in the emulator. See [../docs/architecture.md](../docs/architecture.md) for the full verification story and next steps.
