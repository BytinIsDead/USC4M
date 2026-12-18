# XNU-T2M Mach trap layer for Kestrel T2M (T2M ISA v2.0, SPARC V9 traps).
#
# Trap entry arrives with:
#   PSTATE.AG=1, PRIV=1, IE=0, CLE <- TLE (=1), TL=1, CWP unchanged (0)
#   TPC/TNPC/TSTATE/TT saved by hardware; %tt holds the trap type.
#
# The kernel keeps the current thread's TCB pointer in ASR %tcb (ASR 23).
# Entry saves all 31 user registers plus TPC/TNPC/TSTATE/TT into the TCB,
# turns AG off to save the normal globals, switches %sp to the thread's kernel
# stack, and dispatches on %tt.  Threads never use SAVE/RESTORE, so CWP stays 0.

trap_common:
    rd %tcb, %g1                  # AG=1: alternate %g1 = current TCB
    rdpr %tpc, %g2
    stx %g2, [%g1 + TCB_TPC]
    rdpr %tnpc, %g2
    stx %g2, [%g1 + TCB_TNPC]
    rdpr %tstate, %g2
    stx %g2, [%g1 + TCB_TSTATE]
    rdpr %tt, %g2
    stx %g2, [%g1 + TCB_TT]

    # Save user out, local and in registers (window registers, AG-independent).
    stx %o0, [%g1 + TCB_O + 0]
    stx %o1, [%g1 + TCB_O + 8]
    stx %o2, [%g1 + TCB_O + 16]
    stx %o3, [%g1 + TCB_O + 24]
    stx %o4, [%g1 + TCB_O + 32]
    stx %o5, [%g1 + TCB_O + 40]
    stx %o6, [%g1 + TCB_O + 48]
    stx %o7, [%g1 + TCB_O + 56]
    stx %l0, [%g1 + TCB_L + 0]
    stx %l1, [%g1 + TCB_L + 8]
    stx %l2, [%g1 + TCB_L + 16]
    stx %l3, [%g1 + TCB_L + 24]
    stx %l4, [%g1 + TCB_L + 32]
    stx %l5, [%g1 + TCB_L + 40]
    stx %l6, [%g1 + TCB_L + 48]
    stx %l7, [%g1 + TCB_L + 56]
    stx %i0, [%g1 + TCB_I + 0]
    stx %i1, [%g1 + TCB_I + 8]
    stx %i2, [%g1 + TCB_I + 16]
    stx %i3, [%g1 + TCB_I + 24]
    stx %i4, [%g1 + TCB_I + 32]
    stx %i5, [%g1 + TCB_I + 40]
    stx %i6, [%g1 + TCB_I + 48]
    stx %i7, [%g1 + TCB_I + 56]

    # Turn off alternate globals, then save the user's normal %g1..%g7.
    rdpr %pstate, %g2
    wrpr %g2, 1, %pstate
    rd %tcb, %l7
    stx %g1, [%l7 + TCB_G + 0]
    stx %g2, [%l7 + TCB_G + 8]
    stx %g3, [%l7 + TCB_G + 16]
    stx %g4, [%l7 + TCB_G + 24]
    stx %g5, [%l7 + TCB_G + 32]
    stx %g6, [%l7 + TCB_G + 40]
    stx %g7, [%l7 + TCB_G + 48]

    # Kernel stack for this thread; %l7 remains the TCB pointer for handlers
    # and helpers (helpers use only %o registers and %g0).
    ldx [%l7 + TCB_KSTACK_TOP], %sp

    # Dispatch on trap type.
    ldx [%l7 + TCB_TT], %o0
    cmp %o0, TT_SYSCALL
    be trap_syscall
    nop
    cmp %o0, TT_TIMER
    be trap_timer
    nop
    cmp %o0, TT_SPILL
    be trap_fault
    nop
    cmp %o0, TT_FILL
    be trap_fault
    nop
    ba trap_fault
    nop

trap_timer:
    set ticks, %l0
    ldx [%l0], %o0
    inc %o0
    stx %o0, [%l0]
    call gpio_set_leds
    nop
    call timer_rearm
    nop
    ba schedule_from_trap
    nop

trap_syscall:
    ldx [%l7 + TCB_G + 0], %o0    # syscall number in %g1
    cmp %o0, SYS_exit
    be syscall_exit
    nop
    cmp %o0, SYS_write
    be syscall_write
    nop
    cmp %o0, SYS_yield
    be syscall_yield
    nop
    cmp %o0, SYS_gettid
    be syscall_gettid
    nop
    cmp %o0, SYS_uptime
    be syscall_uptime
    nop
    mov -38, %o0                  # ENOSYS
    stx %o0, [%l7 + TCB_O + 0]
    ba syscall_return
    nop

# Advance TPC/TNPC past the trapping Tcc instruction (TA 0) and resume.
syscall_return:
    ldx [%l7 + TCB_TNPC], %o0
    add %o0, 4, %o1
    stx %o0, [%l7 + TCB_TPC]
    stx %o1, [%l7 + TCB_TNPC]
    ba trap_return
    nop

# A fault taken in kernel mode is fatal; a user fault terminates the task.
trap_fault:
    ldx [%l7 + TCB_TSTATE], %o0
    srlx %o0, 10, %o0             # TSTATE.PSTATE.PRIV (PSTATE bit 2 -> TSTATE bit 10)
    and %o0, 1, %o0
    tst %o0
    bnz kernel_panic_fault
    nop
    set str_user_fault, %o0
    call uart_puts
    nop
    mov TCB_ZOMBIE, %o0
    stx %o0, [%l7 + TCB_STATE]
    call any_runnable
    nop
    tst %o0
    be kernel_panic_fault
    nop
    ba schedule_from_trap
    nop

kernel_panic_fault:
    set str_kernel_panic, %o0
    call uart_puts
    nop
    set FINISHER_BASE, %o0
    mov 1, %o1
    stw %o1, [%o0]
panic_loop:
    wfi
    ba panic_loop
    nop

# Resume the thread whose TCB pointer is in ASR %tcb (ASR 23).
# Writes TPC/TNPC/TSTATE/TT, restores all registers by briefly toggling AG,
# and returns with RETRY (restores PSTATE/CWP/ASI/CCR and decrements TL).
trap_return:
    rd %tcb, %l0
    ldx [%l0 + TCB_TPC], %o0
    wrpr %o0, %g0, %tpc
    ldx [%l0 + TCB_TNPC], %o0
    wrpr %o0, %g0, %tnpc
    ldx [%l0 + TCB_TSTATE], %o0
    wrpr %o0, %g0, %tstate
    ldx [%l0 + TCB_TT], %o0
    wrpr %o0, %g0, %tt

    # Switch to alternate globals; alt %g1 becomes the restore base pointer.
    rdpr %pstate, %o4
    wrpr %o4, 1, %pstate
    mov %l0, %g1
    ldx [%g1 + TCB_O + 0], %o0
    ldx [%g1 + TCB_O + 8], %o1
    ldx [%g1 + TCB_O + 16], %o2
    ldx [%g1 + TCB_O + 24], %o3
    ldx [%g1 + TCB_O + 32], %o4
    ldx [%g1 + TCB_O + 40], %o5
    ldx [%g1 + TCB_O + 48], %sp
    ldx [%g1 + TCB_O + 56], %o7
    ldx [%g1 + TCB_L + 0], %l0
    ldx [%g1 + TCB_L + 8], %l1
    ldx [%g1 + TCB_L + 16], %l2
    ldx [%g1 + TCB_L + 24], %l3
    ldx [%g1 + TCB_L + 32], %l4
    ldx [%g1 + TCB_L + 40], %l5
    ldx [%g1 + TCB_L + 48], %l6
    ldx [%g1 + TCB_L + 56], %l7
    ldx [%g1 + TCB_I + 0], %i0
    ldx [%g1 + TCB_I + 8], %i1
    ldx [%g1 + TCB_I + 16], %i2
    ldx [%g1 + TCB_I + 24], %i3
    ldx [%g1 + TCB_I + 32], %i4
    ldx [%g1 + TCB_I + 40], %i5
    ldx [%g1 + TCB_I + 48], %i6
    ldx [%g1 + TCB_I + 56], %i7

    # Switch back to normal globals and load the user's %g1..%g7 using %o5.
    mov %g1, %o5
    rdpr %pstate, %o4
    wrpr %o4, 1, %pstate
    ldx [%o5 + TCB_G + 0], %g1
    ldx [%o5 + TCB_G + 8], %g2
    ldx [%o5 + TCB_G + 16], %g3
    ldx [%o5 + TCB_G + 24], %g4
    ldx [%o5 + TCB_G + 32], %g5
    ldx [%o5 + TCB_G + 40], %g6
    ldx [%o5 + TCB_G + 48], %g7
    ldx [%o5 + TCB_O + 32], %o4
    ldx [%o5 + TCB_O + 40], %o5
    retry
