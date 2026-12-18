# Platform Expert for Thingmabob: probe the SoC, start IOKit drivers, and
# hand control to BSD init. This routine does not return.

platform_init:
    addi sp, sp, -16
    sd ra, 8(sp)

    li a0, str_banner
    call uart_puts
    li a0, str_boot_cpu
    call uart_puts
    li a0, str_boot_mmu
    call uart_puts

    # IOKit probe: read SoC ID and revision from the sysinfo device.
    li a0, str_soc_id
    call uart_puts
    li t0, SYSINFO_BASE
    lw a0, 0(t0)
    call uart_puthex32
    li a0, str_rev
    call uart_puts
    li t0, SYSINFO_BASE
    lw a0, 4(t0)
    call uart_puthex32
    li a0, str_nl
    call uart_puts

    li a0, str_drivers
    call uart_puts

    # PMU driver: request nominal DVFS state (2).
    li t0, PMU_BASE
    li t1, 2
    sb t1, 0(t0)

    # GPIO driver: clear LEDs at boot.
    li t0, GPIO_BASE
    sb zero, 0(t0)

    # BSD init creates the first tasks and launches user space.
    j bsd_init
