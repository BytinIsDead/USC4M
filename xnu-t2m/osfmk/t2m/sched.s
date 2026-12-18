# XNU-T2M Mach scheduler: round-robin across runnable TCBs.
# All user state is already saved in the current thread's TCB by trap entry,
# so scheduling only selects the next runnable TCB, stores its pointer in
# ASR %tcb, and jumps to trap_return.

# any_runnable: returns %o0 = 1 if any TCB is RUNNABLE, else 0.
any_runnable:
    set tcb_table, %o1
    mov NUM_TASKS, %o2
ar_loop:
    ldx [%o1 + TCB_STATE], %o3
    cmp %o3, TCB_RUNNABLE
    be ar_yes
    nop
    add %o1, TCB_SIZE, %o1
    dec %o2
    tst %o2
    bnz ar_loop
    nop
    mov 0, %o0
    retl
    nop
ar_yes:
    mov 1, %o0
    retl
    nop

schedule_from_trap:
    set cur_slot, %o0
    ldx [%o0], %o1                # candidate index starts at current slot
    set thread_count, %o0
    ldx [%o0], %o2                # task count
    mov 0, %l0                    # candidates checked
sched_loop:
    inc %o1
    cmp %o1, %o2
    blu sched_nowrap
    nop
    mov 0, %o1
sched_nowrap:
    mulx %o1, TCB_SIZE, %o3
    set tcb_table, %o4
    add %o4, %o3, %o4
    ldx [%o4 + TCB_STATE], %o5
    cmp %o5, TCB_RUNNABLE
    be sched_found
    nop
    inc %l0
    cmp %l0, %o2
    blu sched_loop
    nop
    ba kernel_panic_fault
    nop
sched_found:
    set cur_slot, %o0
    stx %o1, [%o0]
    wr %o4, %g0, %tcb             # ASR %tcb = next thread's TCB
    ba trap_return
    nop
