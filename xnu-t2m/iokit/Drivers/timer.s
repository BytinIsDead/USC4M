# Thingmabob timer0 driver (mtime / mtimecmp[0] at 0x10001000).
# The operating system runs on hardware strand 0; mtimecmp[0] drives the
# level-10 timer interrupt that preempts user threads.

# Arm the next periodic tick for strand 0.
timer_rearm:
    set TIMER_BASE, %o1
    ldx [%o1], %o2               # mtime
    set TIMER_QUANTUM, %o3
    add %o2, %o3, %o2
    stx %o2, [%o1 + 8]           # mtimecmp[0]
    retl
    nop

# Set the GPIO LED register (heartbeat / activity indicator).
# gpio_set_leds: %o0 = value; low 8 bits drive the LEDs.
gpio_set_leds:
    set GPIO_BASE, %o1
    stb %o0, [%o1]
    retl
    nop
