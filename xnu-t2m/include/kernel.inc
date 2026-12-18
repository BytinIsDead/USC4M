# XNU-T2M shared constants for the Thingmabob platform and T2M ISA.

# Thingmabob device map (physical / identity-mapped virtual addresses).
.equ UART0_BASE,        0x10000000
.equ SYSINFO_BASE,      0x10000800
.equ TIMER_BASE,        0x10001000
.equ PMU_BASE,          0x10002000
.equ GPIO_BASE,         0x10003000
.equ FINISHER_BASE,     0x1000FF00

# Memory map.
.equ USER_BASE,         0x00400000
.equ USER_END,          0x00800000
.equ INITRD_ADDR,       0x00800000
.equ INITRD_PAYLOAD,    0x00800020
.equ PAGE_TABLE,        0x000F0000
.equ BOOT_STACK_TOP,    0x000A0000
.equ TCB_KSTACK0_TOP,   0x000B0000
.equ KSTACK_STRIDE,     0x00010000
.equ USER_STACK0_TOP,   0x007F0000
.equ USER_STACK_STRIDE, 0x00010000

# Trap frame layout (36 x 8-byte slots, sp points at slot 0).
.equ TRAPFRAME_SIZE,    288
.equ TF_X1,             8
.equ TF_X30,            240
.equ TF_X31,            248
.equ TF_EPC,            256
.equ TF_SSTATUS,        264

# Mach thread control block (TCB).
.equ TCB_KSP,           0
.equ TCB_KSTACK_TOP,    8
.equ TCB_STATE,         16
.equ TCB_TID,           24
.equ TCB_ENTRY,         32
.equ TCB_USTACK,        40
.equ TCB_SIZE,          48
.equ TCB_UNUSED,        0
.equ TCB_RUNNABLE,      1
.equ TCB_ZOMBIE,        3

.equ NUM_TASKS,         3
.equ TIMER_QUANTUM,     6000

# BSD syscall numbers (r1 = number, a0..a5 = args, r1 = return value).
.equ SYS_exit,          0
.equ SYS_write,         1
.equ SYS_yield,         2
.equ SYS_gettid,        3
.equ SYS_uptime,        4
