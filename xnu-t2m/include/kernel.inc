# XNU-T2M shared constants for the Thingmabob platform and T2M ISA v2.0
# (SPARC V9 base integer subset + T2M mobile extensions).

# Thingmabob device map (physical / identity-mapped virtual addresses).
.equ UART0_BASE,        0x10000000
.equ SYSINFO_BASE,      0x10000800
.equ TIMER_BASE,        0x10001000
.equ PMU_BASE,          0x10002000
.equ GPIO_BASE,         0x10003000
.equ FINISHER_BASE,     0x1000FF00

# Memory map (kernel identity maps 0x00000000-0x3FFFFF; user 0x400000-0x7FFFFF).
.equ USER_BASE,         0x00400000
.equ USER_END,          0x00800000
.equ INITRD_ADDR,       0x00800000
.equ INITRD_PAYLOAD,    0x00800020
.equ TRAP_TABLE,        0x00020000
.equ PAGE_TABLE,        0x00030000
.equ TCB_TABLE,         0x00012000
.equ BOOT_STACK_TOP,    0x000A0000
.equ TCB_KSTACK0_TOP,   0x000B0000
.equ KSTACK_STRIDE,     0x00010000
.equ USER_STACK0_TOP,   0x007F0000
.equ USER_STACK_STRIDE, 0x00010000

# Mach thread control block (TCB), size 0x140 bytes.
.equ TCB_TPC,           0x00
.equ TCB_TNPC,          0x08
.equ TCB_TSTATE,        0x10
.equ TCB_TT,            0x18
.equ TCB_STATE,         0x20
.equ TCB_TID,           0x28
.equ TCB_USTACK,        0x30
.equ TCB_KSTACK_TOP,    0x38
.equ TCB_G,             0x40
.equ TCB_O,             0x78
.equ TCB_L,             0xB8
.equ TCB_I,             0xF8
.equ TCB_SIZE,          0x140

.equ TCB_UNUSED,        0
.equ TCB_RUNNABLE,      1
.equ TCB_ZOMBIE,        3

.equ NUM_TASKS,         3
.equ TIMER_QUANTUM,     6000

# Trap types used by the kernel.
.equ TT_TIMER,          0x4A
.equ TT_SYSCALL,        0x100
.equ TT_SPILL,          0x080
.equ TT_FILL,           0x0C0

# Initial user TSTATE: ASI=0x88 (primary little-endian), NPSTATE=0x302
# (TLE=1, CLE=1, IE=1), CWP=0.  TLE=1 makes trap entry (CLE <- TLE) keep the
# little-endian data mode the kernel expects for MMIO and stacks.
.equ USER_TSTATE,       0x88030200

# BSD syscall numbers (number in %g1, args in %o0..%o5, result in %o0).
.equ SYS_exit,          0
.equ SYS_write,         1
.equ SYS_yield,         2
.equ SYS_gettid,        3
.equ SYS_uptime,        4
