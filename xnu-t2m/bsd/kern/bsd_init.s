# XNU-T2M BSD init: validate the T2X1 initrd, load /sbin/init into the user
# page, build three Mach threads (each with its own kernel and user stack),
# arm the timer, and drop to user mode through trap_restore.

bsd_init:
    addi sp, sp, -16
    sd ra, 8(sp)

    # Validate the T2X1 header at INITRD_ADDR.
    li s0, INITRD_ADDR
    lw t0, 0(s0)
    li t1, 0x31583254            # "T2X1" little-endian
    beq t0, t1, initrd_magic_ok
    j initrd_error

initrd_magic_ok:
    lw s1, 4(s0)                 # load address
    lw s4, 8(s0)                 # entry point
    lw s2, 12(s0)                # payload size

    beqz s2, initrd_error
    li t0, USER_BASE
    bltu s1, t0, initrd_error
    li t0, USER_END
    add t2, s1, s2
    bltu t2, s1, initrd_error    # overflow
    bgtu t2, t0, initrd_error
    andi t0, s4, 3
    bnez t0, initrd_error
    bltu s4, s1, initrd_error
    bgeu s4, t2, initrd_error

    # Copy payload from INITRD_PAYLOAD to load address (qwords, then tail bytes).
    li s0, INITRD_PAYLOAD
    mov s3, s1
    srli t0, s2, 3
    beqz t0, copy_tail
copy_qword:
    ld t1, 0(s0)
    sd t1, 0(s3)
    addi s0, s0, 8
    addi s3, s3, 8
    addi t0, t0, -1
    bnez t0, copy_qword
copy_tail:
    andi t0, s2, 7
    beqz t0, copy_done
copy_byte:
    lbu t1, 0(s0)
    sb t1, 0(s3)
    addi s0, s0, 1
    addi s3, s3, 1
    addi t0, t0, -1
    bnez t0, copy_byte
copy_done:

    li a0, str_bsd_initrd
    call uart_puts

    # Create NUM_TASKS user threads sharing the init image.
    li s0, 0                     # slot index
    li s2, TCB_KSTACK0_TOP
    li s3, USER_STACK0_TOP
    li s5, tcb_table
task_setup_loop:
    li t0, TCB_SIZE
    mul t1, s0, t0
    add s1, s5, t1               # TCB pointer
    addi t2, s2, -TRAPFRAME_SIZE # trapframe base = kstack top - 288

    # Zero the 288-byte trapframe (36 qwords).
    mov t3, t2
    li t4, 36
zero_frame:
    sd zero, 0(t3)
    addi t3, t3, 8
    addi t4, t4, -1
    bnez t4, zero_frame

    # Initial user context: sp, entry, sstatus = PIE (returns with IE=1, user mode).
    sd s3, 240(t2)
    sd s4, 256(t2)
    li t0, 2
    sd t0, 264(t2)

    # Fill the TCB.
    sd t2, [s1 + TCB_KSP]
    sd s2, [s1 + TCB_KSTACK_TOP]
    li t0, TCB_RUNNABLE
    sd t0, [s1 + TCB_STATE]
    addi t0, s0, 1
    sd t0, [s1 + TCB_TID]
    sd s4, [s1 + TCB_ENTRY]
    sd s3, [s1 + TCB_USTACK]

    li t0, KSTACK_STRIDE
    add s2, s2, t0
    li t0, USER_STACK_STRIDE
    sub s3, s3, t0
    addi s0, s0, 1
    li t0, NUM_TASKS
    bltu s0, t0, task_setup_loop

    # Global scheduler state.
    li t0, thread_count
    li t1, NUM_TASKS
    sd t1, 0(t0)
    li t0, cur_slot
    sd zero, 0(t0)
    li t0, ticks
    sd zero, 0(t0)

    li a0, str_mach_threads
    call uart_puts
    li a0, str_bsd_launch
    call uart_puts

    # Arm the first timer tick before entering user mode.
    call timer_rearm

    # Launch thread 0 through the normal restore path.
    li t0, tcb_table
    ld sp, [t0 + TCB_KSP]
    j trap_restore

initrd_error:
    li a0, str_initrd_error
    call uart_puts
    li t0, FINISHER_BASE
    li t1, 1
    sw t1, 0(t0)
initrd_error_loop:
    wfi
    j initrd_error_loop

# Called by syscall_exit when no runnable task remains.
kernel_poweroff:
    li a0, str_poweroff
    call uart_puts
    li t0, FINISHER_BASE
    sw zero, 0(t0)
poweroff_loop:
    wfi
    j poweroff_loop
