# Thingmabob UART0 driver (polled transmit).
# These helpers only use t-registers and a0, so callers can keep state in s-registers.

# uart_putc: a0 = character (low 8 bits).
uart_putc:
    li t1, UART0_BASE
    sb a0, 0(t1)
    ret

# uart_puts: a0 = NUL-terminated string.
uart_puts:
    li t1, UART0_BASE
puts_loop:
    lbu t2, 0(a0)
    beqz t2, puts_done
    sb t2, 0(t1)
    addi a0, a0, 1
    j puts_loop
puts_done:
    ret

# uart_puthex32: a0 = value; prints eight lowercase hex digits (no prefix).
uart_puthex32:
    li t1, UART0_BASE
    mov t0, a0
    li t2, 8
hex_loop:
    srli t3, t0, 28
    andi t3, t3, 15
    li t4, 10
    bltu t3, t4, hex_dec
    addi t3, t3, 0x57            # 'a' - 10
    j hex_emit
hex_dec:
    addi t3, t3, 0x30            # '0'
hex_emit:
    sb t3, 0(t1)
    slli t0, t0, 4
    addi t2, t2, -1
    bnez t2, hex_loop
    ret
