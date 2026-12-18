# XNU-T2M Mach scheduler: round-robin across runnable TCBs on the hardware strand.
# schedule_from_trap saves the current frame pointer (sp) into the current TCB,
# chooses the next runnable TCB, switches sp to its frame, and jumps to trap_restore.

schedule_from_trap:
    # Save current thread's trapframe pointer.
    li t0, cur_slot
    ld t1, 0(t0)                 # candidate index starts at current slot
    li t2, TCB_SIZE
    mul t3, t1, t2
    li t4, tcb_table
    add t4, t4, t3
    sd sp, [t4 + TCB_KSP]

    li t2, thread_count
    ld t2, 0(t2)                 # task count
    li t5, 0                     # candidates checked
sched_loop:
    addi t1, t1, 1
    bltu t1, t2, sched_nowrap
    li t1, 0
sched_nowrap:
    li t3, TCB_SIZE
    mul t3, t1, t3
    li t4, tcb_table
    add t4, t4, t3
    ld t6, [t4 + TCB_STATE]
    li t3, TCB_RUNNABLE
    beq t6, t3, sched_found
    addi t5, t5, 1
    bltu t5, t2, sched_loop
    j kernel_panic_fault
sched_found:
    li t0, cur_slot
    sd t1, 0(t0)
    ld sp, [t4 + TCB_KSP]
    j trap_restore
