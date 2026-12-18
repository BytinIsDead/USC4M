# XNU-T2M kernel data (linked at 0x00010000, inside the kernel page).

str_banner:
    .asciz "XNU-T2M 1.0 (Thingmabob) #1\n"
str_boot_cpu:
    .asciz "[boot] Kestrel T2M P-core: 4 strands, 64-bit SPARC V9 base + T2M mobile ISA v2.0\n"
str_boot_mmu:
    .asciz "[boot] Micro-MMU online: 4 MiB pages, user/kernel isolation\n"
str_soc_id:
    .asciz "[iokit] Thingmabob SoC 0x"
str_rev:
    .asciz " rev 0x"
str_nl:
    .asciz "\n"
str_drivers:
    .asciz "[iokit] matched uart0@10000000 timer0@10001000 pmu0@10002000 gpio0@10003000\n"
str_bsd_initrd:
    .asciz "[bsd] init: copied /sbin/init (T2X1) from initrd\n"
str_mach_threads:
    .asciz "[mach] created 3 user threads (4 hardware strands available)\n"
str_bsd_launch:
    .asciz "[bsd] launching user space\n"
str_poweroff:
    .asciz "[xnu] all tasks exited; Thingmabob poweroff\n"
str_initrd_error:
    .asciz "[xnu] panic: initrd is not a valid T2X1 image\n"
str_kernel_panic:
    .asciz "[xnu] kernel panic: fault in kernel mode\n"
str_user_fault:
    .asciz "[xnu] user task fault; terminating task\n"

.org 0x12000
.align 8
tcb_table:
    .space NUM_TASKS * TCB_SIZE
cur_slot:
    .dword 0
ticks:
    .dword 0
thread_count:
    .dword 0
