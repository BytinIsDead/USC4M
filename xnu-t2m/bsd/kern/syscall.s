# XNU-T2M BSD syscall layer. These handlers are entered from trap_syscall with
# sp pointing at the current thread's trapframe and never return with ret:
# they either jump to trap_restore (same thread) or schedule_from_trap.

# SYS_write(fd, buf, len): fd 1 or 2 writes to UART0.
# Returns bytes written, or a negative errno in saved x1.
syscall_write:
    ld t0, 64(sp)                # fd
    li t1, 1
    beq t0, t1, write_fd_ok
    li t1, 2
    beq t0, t1, write_fd_ok
    li t0, -9                    # EBADF
    sd t0, 8(sp)
    j trap_restore

write_fd_ok:
    ld t1, 80(sp)                # len
    ld t2, 72(sp)                # buf
    beqz t1, write_zero
    li t0, 0x00400000
    bgtu t1, t0, write_efault    # len > user region size
    li t0, USER_BASE
    bltu t2, t0, write_efault    # buf below user region
    li t0, USER_END
    add t3, t2, t1
    bltu t3, t2, write_efault    # overflow
    bgtu t3, t0, write_efault    # buf + len above user region
    mov t4, t1                   # original length (return value)
    li t5, UART0_BASE
write_loop:
    lbu t6, 0(t2)
    sb t6, 0(t5)
    addi t2, t2, 1
    addi t1, t1, -1
    bnez t1, write_loop
    sd t4, 8(sp)
    j trap_restore

write_zero:
    sd zero, 8(sp)
    j trap_restore

write_efault:
    li t0, -14                   # EFAULT
    sd t0, 8(sp)
    j trap_restore

# SYS_yield(): give up the rest of this time slice. Returns 0 when resumed.
syscall_yield:
    sd zero, 8(sp)
    j schedule_from_trap

# SYS_gettid(): return the 1-based software thread id.
syscall_gettid:
    li t0, cur_slot
    ld t1, 0(t0)
    addi t1, t1, 1
    sd t1, 8(sp)
    j trap_restore

# SYS_uptime(): return the timer tick count.
syscall_uptime:
    li t0, ticks
    ld t1, 0(t0)
    sd t1, 8(sp)
    j trap_restore

# SYS_exit(status): mark the current task a zombie; schedule another or power off.
syscall_exit:
    li t0, cur_slot
    ld t1, 0(t0)
    li t2, TCB_SIZE
    mul t3, t1, t2
    li t4, tcb_table
    add t4, t4, t3
    li t2, TCB_ZOMBIE
    sd t2, [t4 + TCB_STATE]

    li t0, tcb_table
    li t1, NUM_TASKS
exit_scan:
    ld t2, [t0 + TCB_STATE]
    li t3, TCB_RUNNABLE
    beq t2, t3, exit_has_runnable
    li t3, TCB_SIZE
    add t0, t0, t3
    addi t1, t1, -1
    bnez t1, exit_scan
    j kernel_poweroff
exit_has_runnable:
    j schedule_from_trap
