# XNU-T2M top-level kernel image for Kestrel T2M / Thingmabob.
# A compact, clean-room kernel that follows XNU's layer split:
#   arch/t2m/boot.s                 architectural reset, trap table, MMU setup
#   osfmk/t2m/trap.s, sched.s       trap entry/return, threads, round-robin scheduler
#   bsd/kern/bsd_init.s, syscall.s  BSD init and system call table
#   iokit/Drivers/                  UART and timer drivers
#   pexpert/thingmabob/             Platform Expert and device probe
#   platform/thingmabob/data.s      kernel data and TCB table

.include "../../include/kernel.inc"

.org 0
.entry _start

.include "boot.s"
.include "../../osfmk/t2m/trap.s"
.include "../../osfmk/t2m/sched.s"
.include "../../bsd/kern/syscall.s"
.include "../../bsd/kern/bsd_init.s"
.include "../../iokit/Drivers/uart.s"
.include "../../iokit/Drivers/timer.s"
.include "../../pexpert/thingmabob/platform.s"

.org 0x00010000
.include "../../platform/thingmabob/data.s"
