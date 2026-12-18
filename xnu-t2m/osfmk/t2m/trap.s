# XNU-T2M Mach trap layer for Kestrel T2M.
# trap_entry is installed in ASR tvec. Hardware switches r30 to ASR ksp when a
# trap enters from user mode; the handler builds a 288-byte trapframe.
# trap_restore resumes the thread whose frame is pointed to by sp.

trap_entry:
    addi sp, sp, -TRAPFRAME_SIZE

    sd t0, 8(sp)
    sd t1, 16(sp)
    sd t2, 24(sp)
    sd t3, 32(sp)
    sd t4, 40(sp)
    sd t5, 48(sp)
    sd t6, 56(sp)
    sd a0, 64(sp)
    sd a1, 72(sp)
    sd a2, 80(sp)
    sd a3, 88(sp)
    sd a4, 96(sp)
    sd a5, 104(sp)
    sd a6, 112(sp)
    sd a7, 120(sp)
    sd s0, 128(sp)
    sd s1, 136(sp)
    sd s2, 144(sp)
    sd s3, 152(sp)
    sd s4, 160(sp)
    sd s5, 168(sp)
    sd s6, 176(sp)
    sd s7, 184(sp)
    sd s8, 192(sp)
    sd s9, 200(sp)
    sd s10, 208(sp)
    sd s11, 216(sp)
    sd s12, 224(sp)
    sd s13, 232(sp)

    rdasr t0, usp
    sd t0, 240(sp)               # saved user sp (x30)
    sd ra, 248(sp)               # saved user ra (x31)

    rdasr t0, epc
    sd t0, 256(sp)
    rdasr t0, sstatus
    sd t0, 264(sp)

    # Dispatch on trap cause.
    rdasr t0, cause
    li t1, 0
    beq t0, t1, trap_syscall     # cause 0x00: syscall
    li t1, 0x10
    beq t0, t1, trap_timer       # cause 0x10: timer interrupt
    j trap_fault                 # other causes terminate the user task / panic

trap_timer:
    li t0, ticks
    ld t1, 0(t0)
    addi t1, t1, 1
    sd t1, 0(t0)
    li t0, GPIO_BASE
    sb t1, 0(t0)                 # heartbeat LED
    call timer_rearm
    j schedule_from_trap

trap_syscall:
    ld t0, 8(sp)                 # syscall number is saved x1 (t0/sysno)
    li t1, SYS_exit
    beq t0, t1, syscall_exit
    li t1, SYS_write
    beq t0, t1, syscall_write
    li t1, SYS_yield
    beq t0, t1, syscall_yield
    li t1, SYS_gettid
    beq t0, t1, syscall_gettid
    li t1, SYS_uptime
    beq t0, t1, syscall_uptime
    # ENOSYS
    li t0, -38
    sd t0, 8(sp)
    j trap_restore

trap_fault:
    # A fault taken while already in kernel mode has saved PPRIV = 1 (bit 2).
    ld t0, 264(sp)
    andi t0, t0, 4
    bnez t0, kernel_panic_fault

    li a0, str_user_fault
    call uart_puts

    # Mark the current task as a zombie.
    li t0, cur_slot
    ld t1, 0(t0)
    li t2, TCB_SIZE
    mul t3, t1, t2
    li t4, tcb_table
    add t4, t4, t3
    li t2, TCB_ZOMBIE
    sd t2, [t4 + TCB_STATE]

    # If another task is runnable, schedule it. Otherwise stop with failure.
    li t0, tcb_table
    li t1, NUM_TASKS
fault_scan:
    ld t2, [t0 + TCB_STATE]
    li t3, TCB_RUNNABLE
    beq t2, t3, fault_has_runnable
    li t3, TCB_SIZE
    add t0, t0, t3
    addi t1, t1, -1
    bnez t1, fault_scan
    j kernel_panic_fault
fault_has_runnable:
    j schedule_from_trap

kernel_panic_fault:
    li a0, str_kernel_panic
    call uart_puts
    li t0, FINISHER_BASE
    li t1, 1
    sw t1, 0(t0)
panic_loop:
    wfi
    j panic_loop

# Resume the thread whose trapframe is at sp.
trap_restore:
    addi t0, sp, TRAPFRAME_SIZE
    wrasr t0, ksp                # next kernel trap lands at this thread's stack top
    ld t0, 256(sp)               # epc
    wrasr t0, epc
    ld t0, 264(sp)               # sstatus (PIE=1, PPRIV=0, IE=0)
    wrasr t0, sstatus
    ld t0, 240(sp)               # user sp -> usp
    wrasr t0, usp

    ld a0, 64(sp)
    ld a1, 72(sp)
    ld a2, 80(sp)
    ld a3, 88(sp)
    ld a4, 96(sp)
    ld a5, 104(sp)
    ld a6, 112(sp)
    ld a7, 120(sp)
    ld s0, 128(sp)
    ld s1, 136(sp)
    ld s2, 144(sp)
    ld s3, 152(sp)
    ld s4, 160(sp)
    ld s5, 168(sp)
    ld s6, 176(sp)
    ld s7, 184(sp)
    ld s8, 192(sp)
    ld s9, 200(sp)
    ld s10, 208(sp)
    ld s11, 216(sp)
    ld s12, 224(sp)
    ld s13, 232(sp)
    ld ra, 248(sp)
    ld t1, 16(sp)
    ld t2, 24(sp)
    ld t3, 32(sp)
    ld t4, 40(sp)
    ld t5, 48(sp)
    ld t6, 56(sp)
    ld t0, 8(sp)                 # restore x1 last

    addi sp, sp, TRAPFRAME_SIZE  # r30 becomes kstack top; sret loads user sp from usp
    sret
