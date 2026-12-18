# Thingmabob UART0 driver (polled transmit).  Kernel calls these with %sp on a
# kernel stack; helpers use only %o registers and %g0 (never %g1..%g7, which
# hold the interrupted thread's globals while PSTATE.AG=0).

# uart_putc: %o0 = character (low 8 bits).
uart_putc:
    set UART0_BASE, %o1
    stb %o0, [%o1]
    retl
    nop

# uart_puts: %o0 = NUL-terminated string.
uart_puts:
    set UART0_BASE, %o1
puts_loop:
    ldub [%o0], %o2
    tst %o2
    be puts_done
    nop
    stb %o2, [%o1]
    inc %o0
    ba puts_loop
    nop
puts_done:
    retl
    nop

# uart_puthex32: %o0 = value; prints eight lowercase hex digits (no prefix).
uart_puthex32:
    set UART0_BASE, %o1
    mov %o0, %o5
    mov 8, %o2
hex_loop:
    srl %o5, 28, %o3
    and %o3, 15, %o3
    cmp %o3, 10
    blu hex_dec
    nop
    add %o3, 0x57, %o3           # 'a' - 10
    ba hex_emit
    nop
hex_dec:
    add %o3, 0x30, %o3           # '0'
hex_emit:
    stb %o3, [%o1]
    sll %o5, 4, %o5
    dec %o2
    tst %o2
    bnz hex_loop
    nop
    retl
    nop
