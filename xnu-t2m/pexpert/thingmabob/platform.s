# Platform Expert for Thingmabob: probe the SoC, start IOKit drivers, and
# hand control to BSD init. This routine does not return.

platform_init:
    set str_banner, %o0
    call uart_puts
    nop
    set str_boot_cpu, %o0
    call uart_puts
    nop
    set str_boot_mmu, %o0
    call uart_puts
    nop

    # IOKit probe: read SoC ID and revision from the sysinfo device.
    set str_soc_id, %o0
    call uart_puts
    nop
    set SYSINFO_BASE, %l0
    lduw [%l0], %o0
    call uart_puthex32
    nop
    set str_rev, %o0
    call uart_puts
    nop
    lduw [%l0 + 4], %o0
    call uart_puthex32
    nop
    set str_nl, %o0
    call uart_puts
    nop
    set str_drivers, %o0
    call uart_puts
    nop

    # PMU driver: request nominal DVFS state (2).
    set PMU_BASE, %l0
    mov 2, %o0
    stb %o0, [%l0]

    # GPIO driver: clear LEDs at boot.
    set GPIO_BASE, %l0
    stb %g0, [%l0]

    # BSD init creates the first tasks and launches user space.
    ba bsd_init
    nop
