# /sbin/init for XNU-T2M. The kernel starts three user threads on the same
# image; each thread picks a role from SYS_gettid.
#   1: init      - banner, CRC32C self-test, SIMD demo, yields, exits
#   2: worker-0  - P-core hint, heartbeats with yield, exits
#   3: worker-1  - E-core hint, heartbeats with WFI, exits

.equ SYS_exit,   0
.equ SYS_write,  1
.equ SYS_yield,  2
.equ SYS_gettid, 3

.org 0x00400000
.entry _start

_start:
    li t0, SYS_gettid
    syscall
    mov s0, t0                   # software thread id
    li t1, 1
    beq s0, t1, thread_init
    li t1, 2
    beq s0, t1, thread_worker0
    li t1, 3
    beq s0, t1, thread_worker1
    li a0, 2                     # unknown thread: exit(2)
    li t0, SYS_exit
    syscall
bad_tid_halt:
    wfi
    j bad_tid_halt

# puts: a0 = NUL-terminated string. Leaf helper (no nested calls).
puts:
    mov t1, a0
    li t2, 0
puts_len:
    lbu t3, 0(t1)
    beqz t3, puts_write
    addi t1, t1, 1
    addi t2, t2, 1
    j puts_len
puts_write:
    mov a2, t2                   # len
    mov a1, a0                   # buf
    li a0, 1                     # stdout
    li t0, SYS_write
    syscall
    ret

# puthex: a0 = 64-bit value; prints "0x" and 16 lowercase hex digits.
puthex:
    addi sp, sp, -48
    sd ra, 40(sp)
    mov t3, a0
    li t6, 0x30                  # '0'
    sb t6, 16(sp)
    li t6, 0x78                  # 'x'
    sb t6, 17(sp)
    addi t4, sp, 18
    li t2, 16
ph_loop:
    srli t1, t3, 60
    li t0, 10
    bltu t1, t0, ph_dec
    addi t1, t1, 0x57            # 'a' - 10
    j ph_store
ph_dec:
    addi t1, t1, 0x30            # '0'
ph_store:
    sb t1, 0(t4)
    addi t4, t4, 1
    slli t3, t3, 4
    addi t2, t2, -1
    bnez t2, ph_loop
    addi a0, sp, 16
    li a1, 18
    call puts
    ld ra, 40(sp)
    addi sp, sp, 48
    ret

# sys_yield: yield the rest of this time slice.
sys_yield:
    li t0, SYS_yield
    syscall
    ret

# ---------------- thread 1: init ----------------
thread_init:
    li a0, msg_init_hello
    call puts

    # CRC32C("123456789") using crc32.w and crc32.b.
    li s1, crc_str
    addi s2, zero, -1            # initial CRC 0xFFFFFFFF
    lw t1, 0(s1)                 # "1234"
    crc32.w s2, s2, t1
    lw t1, 4(s1)                 # "5678"
    crc32.w s2, s2, t1
    lbu t1, 8(s1)                # "9"
    crc32.b s2, s2, t1
    addi t1, zero, -1
    srli t1, t1, 32              # 0x00000000FFFFFFFF
    xor s2, s2, t1               # final XOR -> 0x00000000E3069283

    li a0, msg_crc
    call puts
    mov a0, s2
    call puthex
    li a0, msg_nl
    call puts

    # Packed byte SIMD demo: vadd.b8(0x0807060504030201, 0x0101010101010101).
    li s3, vec_a
    ld t1, 0(s3)
    ld t4, 8(s3)
    vadd.b8 s4, t1, t4
    li a0, msg_simd
    call puts
    mov a0, s4
    call puthex
    li a0, msg_nl
    call puts

    li s5, 2
init_loop:
    li a0, msg_init_yield
    call puts
    call sys_yield
    addi s5, s5, -1
    bnez s5, init_loop

    li a0, msg_init_exit
    call puts
    li a0, 0
    li t0, SYS_exit
    syscall
init_halt:
    wfi
    j init_halt

# ---------------- thread 2: worker-0 (performance hint) ----------------
thread_worker0:
    hint 1
    li a0, msg_w0_hint
    call puts
    li s1, 3
w0_loop:
    li a0, msg_w0_hb
    call puts
    call sys_yield
    addi s1, s1, -1
    bnez s1, w0_loop
    li a0, msg_w0_exit
    call puts
    li a0, 0
    li t0, SYS_exit
    syscall
w0_halt:
    wfi
    j w0_halt

# ---------------- thread 3: worker-1 (efficiency hint, WFI idle) ----------------
thread_worker1:
    hint 2
    li a0, msg_w1_hint
    call puts
    li s1, 3
w1_loop:
    li a0, msg_w1_hb
    call puts
    wfi
    addi s1, s1, -1
    bnez s1, w1_loop
    li a0, msg_w1_exit
    call puts
    li a0, 0
    li t0, SYS_exit
    syscall
w1_halt:
    wfi
    j w1_halt

# ---------------- data ----------------
msg_init_hello:
    .asciz "init: hello from user space on Thingmabob\n"
msg_crc:
    .asciz "init: crc32c(\"123456789\") = "
msg_simd:
    .asciz "init: vadd.b8 demo = "
msg_nl:
    .asciz "\n"
msg_init_yield:
    .asciz "init: yielding to scheduler\n"
msg_init_exit:
    .asciz "init: exit 0\n"
msg_w0_hint:
    .asciz "worker-0: hint=perf (P-core)\n"
msg_w0_hb:
    .asciz "worker-0: heartbeat\n"
msg_w0_exit:
    .asciz "worker-0: exit 0\n"
msg_w1_hint:
    .asciz "worker-1: hint=efficient (E-core)\n"
msg_w1_hb:
    .asciz "worker-1: heartbeat (wfi)\n"
msg_w1_exit:
    .asciz "worker-1: exit 0\n"

.align 8
crc_str:
    .asciz "123456789"
.align 8
vec_a:
    .dword 0x0807060504030201
    .dword 0x0101010101010101
