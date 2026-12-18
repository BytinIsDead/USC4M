# XNU-T2M BSD init: validate the T2X1 initrd, load /sbin/init into the user
# page, build three Mach threads (each with its own kernel and user stack and
# TCB), arm the timer, and drop to user mode via RETRY.

bsd_init:
    # Validate the T2X1 header at INITRD_ADDR.
    set INITRD_ADDR, %l0
    lduw [%l0], %o0
    set 0x31583254, %o1           # "T2X1" little-endian
    cmp %o0, %o1
    be initrd_magic_ok
    nop
    ba initrd_error
    nop

initrd_magic_ok:
    lduw [%l0 + 4], %l1           # load address
    lduw [%l0 + 8], %l4           # entry point
    lduw [%l0 + 12], %l2          # payload size
    tst %l2
    be initrd_error
    nop
    set USER_BASE, %o0
    cmp %l1, %o0
    blu initrd_error
    nop
    set USER_END, %o0
    add %l1, %l2, %o1
    cmp %o1, %l1
    blu initrd_error
    nop
    cmp %o1, %o0
    bgu initrd_error
    nop
    and %l4, 3, %o0
    tst %o0
    bnz initrd_error
    nop
    cmp %l4, %l1
    blu initrd_error
    nop
    cmp %l4, %o1
    bgeu initrd_error
    nop

    # Copy payload from INITRD_PAYLOAD to load address (qwords, then tail bytes).
    set INITRD_PAYLOAD, %l0
    mov %l1, %l3
    srlx %l2, 3, %o0
    tst %o0
    be initrd_copy_tail
    nop
initrd_copy_qword:
    ldx [%l0], %o1
    stx %o1, [%l3]
    add %l0, 8, %l0
    add %l3, 8, %l3
    dec %o0
    tst %o0
    bnz initrd_copy_qword
    nop
initrd_copy_tail:
    and %l2, 7, %o0
    tst %o0
    be initrd_copy_done
    nop
initrd_copy_byte:
    ldub [%l0], %o1
    stb %o1, [%l3]
    inc %l0
    inc %l3
    dec %o0
    tst %o0
    bnz initrd_copy_byte
    nop
initrd_copy_done:

    set str_bsd_initrd, %o0
    call uart_puts
    nop

    # Create NUM_TASKS user threads sharing the init image.
    set tcb_table, %l0            # current TCB pointer
    mov NUM_TASKS, %l1            # remaining TCBs
    mov 1, %l5                    # TID (1-based)
    set TCB_KSTACK0_TOP, %l2
    set USER_STACK0_TOP, %l3
task_setup_loop:
    # Zero the 0x140-byte TCB (40 qwords).
    mov %l0, %o0
    mov 40, %o1
zero_tcb:
    stx %g0, [%o0]
    add %o0, 8, %o0
    dec %o1
    tst %o1
    bnz zero_tcb
    nop

    # Initial user context.
    stx %l4, [%l0 + TCB_TPC]
    add %l4, 4, %o0
    stx %o0, [%l0 + TCB_TNPC]
    set USER_TSTATE, %o0
    stx %o0, [%l0 + TCB_TSTATE]
    stx %g0, [%l0 + TCB_TT]
    mov TCB_RUNNABLE, %o0
    stx %o0, [%l0 + TCB_STATE]
    stx %l5, [%l0 + TCB_TID]
    stx %l3, [%l0 + TCB_USTACK]
    stx %l2, [%l0 + TCB_KSTACK_TOP]
    stx %l3, [%l0 + TCB_O + 48]   # initial user %sp (%o6)

    add %l0, TCB_SIZE, %l0
    inc %l5
    set KSTACK_STRIDE, %o2
    add %l2, %o2, %l2
    set USER_STACK_STRIDE, %o2
    sub %l3, %o2, %l3
    dec %l1
    tst %l1
    bnz task_setup_loop
    nop

    # Global scheduler state.
    set thread_count, %o0
    mov NUM_TASKS, %o1
    stx %o1, [%o0]
    set cur_slot, %o0
    stx %g0, [%o0]
    set ticks, %o0
    stx %g0, [%o0]

    set str_mach_threads, %o0
    call uart_puts
    nop
    set str_bsd_launch, %o0
    call uart_puts
    nop

    # Arm the first timer tick before entering user mode.
    call timer_rearm
    nop

    # Launch thread 0: ASR %tcb = TCB0, TL=1, then RETRY restores TSTATE.
    set tcb_table, %o0
    wr %o0, %g0, %tcb
    wrpr %g0, 1, %tl
    ba trap_return
    nop

initrd_error:
    set str_initrd_error, %o0
    call uart_puts
    nop
    set FINISHER_BASE, %o0
    mov 1, %o1
    stw %o1, [%o0]
initrd_error_loop:
    wfi
    ba initrd_error_loop
    nop

# Called by syscall_exit when no runnable task remains.
kernel_poweroff:
    set str_poweroff, %o0
    call uart_puts
    nop
    set FINISHER_BASE, %o0
    stw %g0, [%o0]
poweroff_loop:
    wfi
    ba poweroff_loop
    nop
