# Kestrel T2M RTL test (T2M ISA v2.0, SPARC V9 base encodings).
# Runs on the 4-strand emulator and on the RTL prototype in rtl/.
#   - each strand computes sum(k + tid*1000, k=1..100) = 5050 + tid*100000
#   - each strand computes vadd.b8 on a fixed vector and compares to expected
#   - each strand stores its results at 0x4100 / 0x4120 and sets a done flag at 0x4140
#   - strand 0 waits for all flags, checks CRC32C("123456789"), writes finisher 0
# Finisher codes: 0x10+tid sum mismatch, 0x20+tid vector mismatch, 0x30 CRC mismatch.

.equ RESULTS_BASE, 0x4100
.equ VEC_RESULTS,  0x4120
.equ DONE_FLAGS,   0x4140
.equ VEC_A,        0x4000
.equ CRC_STR,      0x4060
.equ FINISH,       0x1000FF00

.org 0
_start:
    wrpr %g0, 0x304, %pstate       # PRIV | TLE | CLE (little-endian data)
    rd %tid, %l0                   # hardware strand id
    set 0x8000, %sp
    sll %l0, 10, %o0
    add %sp, %o0, %sp              # per-strand stack: 0x8000 + tid*1024

    # expected sum = 5050 + tid*100000
    set 100000, %l1
    mulx %l0, %l1, %l1
    set 5050, %l2
    add %l1, %l2, %l1

    mov 0, %l2                     # running sum
    mov 1, %l3                     # k
    set 1000, %l4
    mulx %l0, %l4, %l4             # tid * 1000
    mov 101, %l5                   # loop limit
sum_loop:
    add %l3, %l4, %l6
    add %l2, %l6, %l2
    inc %l3
    cmp %l3, %l5
    bl sum_loop
    nop
    cmp %l2, %l1
    be sum_ok
    nop
    set FINISH, %o2
    add %l0, 0x10, %o1
    stw %o1, [%o2]
sum_fail_halt:
    wfi
    ba sum_fail_halt
    nop
sum_ok:
    set RESULTS_BASE, %o2
    sll %l0, 3, %o1
    add %o2, %o1, %o2
    stx %l2, [%o2]

    # Packed byte SIMD check.
    set VEC_A, %o2
    ldx [%o2], %l1
    ldx [%o2 + 8], %l2
    vadd.b8 %l1, %l2, %l3
    ldx [%o2 + 16], %l4
    cmp %l3, %l4
    be vec_ok
    nop
    set FINISH, %o2
    add %l0, 0x20, %o1
    stw %o1, [%o2]
vec_fail_halt:
    wfi
    ba vec_fail_halt
    nop
vec_ok:
    set VEC_RESULTS, %o2
    sll %l0, 3, %o1
    add %o2, %o1, %o2
    stx %l3, [%o2]

    # Publish completion flag.
    set DONE_FLAGS, %o2
    sll %l0, 3, %o1
    add %o2, %o1, %o2
    mov 1, %l1
    stx %l1, [%o2]

    cmp %l0, 0
    be strand0_finish
    nop
park_halt:
    wfi
    ba park_halt
    nop

strand0_finish:
    set DONE_FLAGS, %o2
wait_all:
    ldx [%o2], %l1
    ldx [%o2 + 8], %l2
    and %l1, %l2, %l1
    ldx [%o2 + 16], %l2
    and %l1, %l2, %l1
    ldx [%o2 + 24], %l2
    and %l1, %l2, %l1
    cmp %l1, 0
    be wait_all
    nop

    # CRC32C("123456789") = 0x00000000E3069283 (zlib init/final convention).
    set CRC_STR, %o2
    mov -1, %l1                    # 0xFFFFFFFF initial value
    lduw [%o2], %o3
    crc32.w %l1, %o3, %l1
    lduw [%o2 + 4], %o3
    crc32.w %l1, %o3, %l1
    ldub [%o2 + 8], %o3
    crc32.b %l1, %o3, %l1
    mov -1, %o4
    srl %o4, 0, %o4                # 0x00000000FFFFFFFF (SRL zero-extends low 32)
    xor %l1, %o4, %l1
    set 0xE3069283, %l5
    cmp %l1, %l5
    be crc_ok
    nop
    set FINISH, %o2
    mov 0x30, %o1
    stw %o1, [%o2]
crc_fail_halt:
    wfi
    ba crc_fail_halt
    nop
crc_ok:
    set FINISH, %o2
    stw %g0, [%o2]
pass_halt:
    wfi
    ba pass_halt
    nop

.org 0x4000
vec_a:
    .dword 0x0807060504030201
vec_b:
    .dword 0x0101010101010101
vec_exp:
    .dword 0x0908070605040302

.org 0x4060
crc_str:
    .asciz "123456789"
