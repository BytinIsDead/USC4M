# Kestrel T2M RTL test (also runs on the emulator with 4 strands).
# All four hardware strands run concurrently:
#   - each computes sum(k + tid*1000, k=1..100) = 5050 + tid*100000
#   - each computes vadd.b8 on a fixed vector and compares it to the expected value
#   - each stores its results and sets its done flag
#   - strand 0 waits for all flags, checks CRC32C("123456789"), writes finisher 0
# Finisher codes: 0x10+tid sum mismatch, 0x20+tid vector mismatch, 0x30 CRC mismatch.

.org 0
_start:
    rdasr s0, threadid
    li t0, 100000
    mul s1, s0, t0
    addi s1, s1, 5050            # expected sum

    li s3, 0                     # sum
    li s4, 1                     # k
    li s5, 1000
    mul s5, s0, s5               # tid * 1000
    li s6, 101
sum_loop:
    add t0, s4, s5
    add s3, s3, t0
    addi s4, s4, 1
    bltu s4, s6, sum_loop
    beq s3, s1, sum_ok
    li t0, 0x1000FF00
    addi t1, s0, 0x10
    sw t1, 0(t0)
sum_fail_halt:
    wfi
    j sum_fail_halt
sum_ok:
    li t0, results_base
    slli t1, s0, 3
    add t0, t0, t1
    sd s3, 0(t0)

    # Packed byte SIMD check.
    li t0, vec_a
    ld t1, 0(t0)
    ld t2, 8(t0)
    vadd.b8 t3, t1, t2
    ld t4, 16(t0)
    beq t3, t4, vec_ok
    li t0, 0x1000FF00
    addi t1, s0, 0x20
    sw t1, 0(t0)
vec_fail_halt:
    wfi
    j vec_fail_halt
vec_ok:
    li t0, vec_results
    slli t1, s0, 3
    add t0, t0, t1
    sd t3, 0(t0)

    # Publish completion.
    li t0, done_flags
    slli t1, s0, 3
    add t0, t0, t1
    li t2, 1
    sd t2, 0(t0)

    beqz s0, strand0_finish
park_halt:
    wfi
    j park_halt

strand0_finish:
    li t0, done_flags
wait_all:
    ld t1, 0(t0)
    ld t2, 8(t0)
    and t1, t1, t2
    ld t2, 16(t0)
    and t1, t1, t2
    ld t2, 24(t0)
    and t1, t1, t2
    beqz t1, wait_all

    # CRC32C("123456789") = 0xE3069283 (zlib init/final convention).
    li t0, crc_str
    addi s1, zero, -1
    lw t1, 0(t0)
    crc32.w s1, s1, t1
    lw t1, 4(t0)
    crc32.w s1, s1, t1
    lbu t1, 8(t0)
    crc32.b s1, s1, t1
    addi t1, zero, -1
    srli t1, t1, 32
    xor s1, s1, t1
    li t2, 0x00000000E3069283
    beq s1, t2, crc_ok
    li t0, 0x1000FF00
    li t1, 0x30
    sw t1, 0(t0)
crc_fail_halt:
    wfi
    j crc_fail_halt
crc_ok:
    li t0, 0x1000FF00
    sw zero, 0(t0)
pass_halt:
    wfi
    j pass_halt

.org 0x4000
.align 8
vec_a:
    .dword 0x0807060504030201
vec_b:
    .dword 0x0101010101010101
vec_exp:
    .dword 0x0908070605040302
crc_str:
    .asciz "123456789"

.org 0x4100
results_base:
    .space 32
.org 0x4120
vec_results:
    .space 32
.org 0x4140
done_flags:
    .space 32
