# T2M mobile ISA microbenchmark: 64-byte packed byte addition.
# Compares a scalar byte loop with vadd.b8 using the cycle counter (ASR cycle).
# Runs bare-metal on strand 0 of the emulator; other strands park in WFI.
# Finisher exit code: 0 if both checksums match, 1 otherwise.

.equ UART0, 0x10000000
.equ FINISH, 0x1000FF00

.org 0
_start:
    rdasr t0, threadid
    beqz t0, bench_main
park:
    wfi
    j park

bench_main:
    li sp, 0x00008000

    # Fill A[i] = i+1 and B[i] = i+65 for i = 0..63 at 0x5000 and 0x5040.
    li t0, 0x5000
    li t1, 0x5040
    li t2, 0
    li t3, 64
    li t4, 1
    li t5, 65
fill_loop:
    add t6, t4, t2
    sb t6, 0(t0)
    add t6, t5, t2
    sb t6, 0(t1)
    addi t0, t0, 1
    addi t1, t1, 1
    addi t2, t2, 1
    bltu t2, t3, fill_loop

    # ---------------- scalar: 64 byte adds ----------------
    li s0, 0                     # scalar checksum
    li s1, 0x5000
    li s2, 0x5040
    li s3, 64
    rdcycle s4                   # start scalar timing
scalar_loop:
    lbu t0, 0(s1)
    lbu t1, 0(s2)
    add t0, t0, t1
    andi t0, t0, 255
    xor s0, s0, t0
    addi s1, s1, 1
    addi s2, s2, 1
    addi s3, s3, -1
    bnez s3, scalar_loop
    rdcycle s5
    sub s5, s5, s4               # scalar loop cycles

    # ---------------- packed: 8 x vadd.b8 = 64 byte adds ----------------
    li s6, 0                     # vector checksum
    li s1, 0x5000
    li s2, 0x5040
    li s3, 8
    rdcycle s7                   # start vector timing
vector_loop:
    ld t0, 0(s1)
    ld t1, 0(s2)
    vadd.b8 t0, t0, t1
    xor s6, s6, t0
    addi s1, s1, 8
    addi s2, s2, 8
    addi s3, s3, -1
    bnez s3, vector_loop
    rdcycle s8
    sub s8, s8, s7               # vector loop cycles

    # Fold the 8 lane checksums into one byte (same reduction as the scalar loop).
    srli t0, s6, 32
    xor s6, s6, t0
    srli t0, s6, 16
    xor s6, s6, t0
    srli t0, s6, 8
    xor s6, s6, t0
    andi s6, s6, 255

    # ---------------- report ----------------
    li a0, str_title
    call uart_puts
    li a0, str_scalar
    call uart_puts
    mov a0, s5
    call uart_puthex32
    li a0, str_checksum
    call uart_puts
    mov a0, s0
    call uart_puthex32
    li a0, str_nl
    call uart_puts

    li a0, str_vector
    call uart_puts
    mov a0, s8
    call uart_puthex32
    li a0, str_checksum
    call uart_puts
    mov a0, s6
    call uart_puthex32
    li a0, str_nl
    call uart_puts

    li a0, str_match
    call uart_puts
    beq s0, s6, checksums_ok
    li a0, str_no
    call uart_puts
    li t0, FINISH
    li t1, 1
    sw t1, 0(t0)
    j bench_halt
checksums_ok:
    li a0, str_yes
    call uart_puts
    li t0, FINISH
    sw zero, 0(t0)
bench_halt:
    wfi
    j bench_halt

# ---------------- minimal UART helpers (bare-metal) ----------------
uart_puts:
    li t1, UART0
up_loop:
    lbu t2, 0(a0)
    beqz t2, up_done
    sb t2, 0(t1)
    addi a0, a0, 1
    j up_loop
up_done:
    ret

uart_puthex32:
    li t1, UART0
    mov t0, a0
    li t2, 8
uh_loop:
    srli t3, t0, 28
    andi t3, t3, 15
    li t4, 10
    bltu t3, t4, uh_dec
    addi t3, t3, 0x57
    j uh_emit
uh_dec:
    addi t3, t3, 0x30
uh_emit:
    sb t3, 0(t1)
    slli t0, t0, 4
    addi t2, t2, -1
    bnez t2, uh_loop
    ret

str_title:
    .asciz "T2M mobile ISA microbench: 64-byte packed add (strand 0, bare metal)\n"
str_scalar:
    .asciz "scalar byte loop : cycles=0x"
str_vector:
    .asciz "vadd.b8 (8-lane) : cycles=0x"
str_checksum:
    .asciz " checksum=0x"
str_nl:
    .asciz "\n"
str_match:
    .asciz "checksum match   : "
str_yes:
    .asciz "yes\n"
str_no:
    .asciz "no\n"
