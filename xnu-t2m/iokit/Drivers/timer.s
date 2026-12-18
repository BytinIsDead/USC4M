# Thingmabob timer0 driver (mtime / mtimecmp[0] at 0x10001000).

# Arm the next periodic tick for strand 0.
timer_rearm:
    li t0, TIMER_BASE
    ld t1, 0(t0)                 # mtime
    li t2, TIMER_QUANTUM
    add t1, t1, t2
    sd t1, 8(t0)                 # mtimecmp[0]
    ret

# Set the GPIO LED register (heartbeat / activity indicator).
# gpio_set_leds: a0 = value; low 8 bits drive the LEDs.
gpio_set_leds:
    li t0, GPIO_BASE
    sb a0, 0(t0)
    ret
