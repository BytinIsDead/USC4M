# XNU-T2M BSD syscall layer. Entered from trap_syscall with %l7 pointing at
# the current TCB.  Syscall number is saved %g1, arguments are saved
# %o0..%o5, and the result is written back to saved %o0 (TCB_O + 0).

# SYS_write(fd, buf, len): fd 1 or 2 writes to UART0. Returns bytes or -errno.
syscall_write:
    ldx [%l7 + TCB_O + 0], %l0    # fd
    ldx [%l7 + TCB_O + 8], %l1    # buf
    ldx [%l7 + TCB_O + 16], %l2   # len
    cmp %l0, 1
    be write_fd_ok
    nop
    cmp %l0, 2
    be write_fd_ok
    nop
    mov -9, %o0                   # EBADF
    stx %o0, [%l7 + TCB_O + 0]
    ba syscall_return
    nop
write_fd_ok:
    tst %l2
    bnz write_nonzero
    nop
    stx %g0, [%l7 + TCB_O + 0]
    ba syscall_return
    nop
write_nonzero:
    set USER_BASE, %o3
    cmp %l1, %o3
    blu write_efault
    nop
    add %l1, %l2, %o4
    cmp %o4, %l1
    blu write_efault
    nop
    set USER_END, %o3
    cmp %o4, %o3
    bgu write_efault
    nop
    mov %l2, %l3                  # bytes written
    set UART0_BASE, %o4
write_loop:
    ldub [%l1], %o3
    stb %o3, [%o4]
    inc %l1
    dec %l2
    tst %l2
    bnz write_loop
    nop
    stx %l3, [%l7 + TCB_O + 0]
    ba syscall_return
    nop
write_efault:
    mov -14, %o0                  # EFAULT
    stx %o0, [%l7 + TCB_O + 0]
    ba syscall_return
    nop

# SYS_yield(): give up the rest of this time slice. Returns 0 when resumed.
syscall_yield:
    ldx [%l7 + TCB_TNPC], %o0
    add %o0, 4, %o1
    stx %o0, [%l7 + TCB_TPC]
    stx %o1, [%l7 + TCB_TNPC]
    stx %g0, [%l7 + TCB_O + 0]
    ba schedule_from_trap
    nop

# SYS_gettid(): return the 1-based software thread id.
syscall_gettid:
    ldx [%l7 + TCB_TID], %o0
    stx %o0, [%l7 + TCB_O + 0]
    ba syscall_return
    nop

# SYS_uptime(): return the timer tick count.
syscall_uptime:
    set ticks, %o0
    ldx [%o0], %o0
    stx %o0, [%l7 + TCB_O + 0]
    ba syscall_return
    nop

# SYS_exit(status): mark the current task a zombie; schedule another or power off.
syscall_exit:
    mov TCB_ZOMBIE, %o0
    stx %o0, [%l7 + TCB_STATE]
    call any_runnable
    nop
    tst %o0
    be kernel_poweroff
    nop
    ba schedule_from_trap
    nop
