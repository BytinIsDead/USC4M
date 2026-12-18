# /sbin/init for XNU-T2M (T2M ISA v2.0, SPARC V9 user ABI conventions).
# The kernel starts three user threads on the same image; each thread picks a
# role from SYS_gettid (%g1 = syscall number, args in %o0..%o5, result in %o0,
# trap via "ta 0").
#   1: init      - banner, CRC32C self-test, SIMD demo, yields, exits
#   2: worker-0  - P-core hint, heartbeats with yield, exits
#   3: worker-1  - E-core hint, heartbeats with WFI, exits
#
# Threads run in register window 0 and use manual stack adjust (no SAVE).

.equ SYS_exit,   0
.equ SYS_write,  1
.equ SYS_yield,  2
.equ SYS_gettid, 3

.org 0x00400000
.entry _start

_start:
    mov SYS_gettid, %g1
    ta 0
    mov %o0, %l0                  # software thread id
    cmp %l0, 1
    be thread_init
    nop
    cmp %l0, 2
    be thread_worker0
    nop
    cmp %l0, 3
    be thread_worker1
    nop
    mov 2, %o0                    # unknown thread: exit(2)
    mov SYS_exit, %g1
    ta 0
bad_tid_halt:
    wfi
    ba bad_tid_halt
    nop

# puts: %o0 = NUL-terminated string. Leaf helper (uses %o regs only).
puts:
    mov %o0, %o1                  # buf
    mov 0, %o2                    # len
puts_len:
    ldub [%o1 + %o2], %o3
    tst %o3
    be puts_write
    nop
    inc %o2
    ba puts_len
    nop
puts_write:
    mov 1, %o0                    # stdout
    mov SYS_write, %g1
    ta 0
    retl
    nop

# puthex: %o0 = 64-bit value; prints "0x" and 16 lowercase hex digits.
# Uses %l0..%l4 as scratch; preserves %l5+ and %o7.
puthex:
    sub %sp, 48, %sp
    stx %o7, [%sp + 40]
    mov %o0, %l0
    mov 0x30, %o1                 # '0'
    stb %o1, [%sp + 16]
    mov 0x78, %o1                 # 'x'
    stb %o1, [%sp + 17]
    add %sp, 16, %l2              # buffer start
    add %l2, 2, %l3               # write pointer
    mov 16, %l4                   # digit count
ph_loop:
    srlx %l0, 60, %o1
    and %o1, 15, %o1
    cmp %o1, 10
    blu ph_dec
    nop
    add %o1, 0x57, %o1            # 'a' - 10
    ba ph_store
    nop
ph_dec:
    add %o1, 0x30, %o1            # '0'
ph_store:
    stb %o1, [%l3]
    inc %l3
    sllx %l0, 4, %l0
    dec %l4
    tst %l4
    bnz ph_loop
    nop
    stb %g0, [%l3]                # NUL terminate for puts
    mov %l2, %o0
    call puts
    nop
    ldx [%sp + 40], %o7
    add %sp, 48, %sp
    retl
    nop

# sys_yield: yield the rest of this time slice.
sys_yield:
    mov SYS_yield, %g1
    ta 0
    retl
    nop

# ---------------- thread 1: init ----------------
thread_init:
    set msg_init_hello, %o0
    call puts
    nop

    # CRC32C("123456789") using crc32.w and crc32.b.
    set crc_str, %o0
    mov -1, %l1                   # initial CRC 0xFFFFFFFF
    lduw [%o0], %o1               # "1234"
    crc32.w %l1, %o1, %l1
    lduw [%o0 + 4], %o1           # "5678"
    crc32.w %l1, %o1, %l1
    ldub [%o0 + 8], %o1           # "9"
    crc32.b %l1, %o1, %l1
    set 0xFFFFFFFF, %l2
    xor %l1, %l2, %l1             # final XOR -> 0x00000000E3069283

    set msg_crc, %o0
    call puts
    nop
    mov %l1, %o0
    call puthex
    nop
    set msg_nl, %o0
    call puts
    nop

    # Packed byte SIMD demo: vadd.b8(0x0807060504030201, 0x0101010101010101).
    set vec_a, %o0
    ldx [%o0], %l1
    ldx [%o0 + 8], %l2
    vadd.b8 %l1, %l2, %l3
    set msg_simd, %o0
    call puts
    nop
    mov %l3, %o0
    call puthex
    nop
    set msg_nl, %o0
    call puts
    nop

    mov 2, %l5
init_loop:
    set msg_init_yield, %o0
    call puts
    nop
    call sys_yield
    nop
    dec %l5
    tst %l5
    bnz init_loop
    nop

    set msg_init_exit, %o0
    call puts
    nop
    mov 0, %o0
    mov SYS_exit, %g1
    ta 0
init_halt:
    wfi
    ba init_halt
    nop

# ---------------- thread 2: worker-0 (performance hint) ----------------
thread_worker0:
    hint 1
    set msg_w0_hint, %o0
    call puts
    nop
    mov 3, %l5
w0_loop:
    set msg_w0_hb, %o0
    call puts
    nop
    call sys_yield
    nop
    dec %l5
    tst %l5
    bnz w0_loop
    nop
    set msg_w0_exit, %o0
    call puts
    nop
    mov 0, %o0
    mov SYS_exit, %g1
    ta 0
w0_halt:
    wfi
    ba w0_halt
    nop

# ---------------- thread 3: worker-1 (efficiency hint, WFI idle) ----------------
thread_worker1:
    hint 2
    set msg_w1_hint, %o0
    call puts
    nop
    mov 3, %l5
w1_loop:
    set msg_w1_hb, %o0
    call puts
    nop
    wfi
    dec %l5
    tst %l5
    bnz w1_loop
    nop
    set msg_w1_exit, %o0
    call puts
    nop
    mov 0, %o0
    mov SYS_exit, %g1
    ta 0
w1_halt:
    wfi
    ba w1_halt
    nop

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
