# T2M mobile ISA microbenchmark: 64-byte packed byte addition.
# T2M ISA v2.0 (SPARC V9 base + IMPDEP1 mobile extensions).
# Compares a scalar byte loop with vadd.b8 using the %tick counter.
# Runs bare-metal on strand 0 of the emulator; other strands park in WFI.
# Finisher exit code: 0 if both checksums match, 1 otherwise.

.equ UART0,  0x10000000
.equ FINISH, 0x1000FF00

.org 0
_start:
    wrpr %g0, 0x304, %pstate       # PRIV | TLE | CLE
    rd %tid, %g1
    cmp %g1, 0
    be bench_main
    nop
park:
    wfi
    ba park
    nop

bench_main:
    set 0x8000, %sp

    # Fill A[i] = i+1 and B[i] = i+65 for i = 0..63 at 0x5000 and 0x5040.
    set 0x5000, %l0
    set 0x5040, %l1
    mov 0, %l2
    mov 64, %l3
    mov 1, %l4
    mov 65, %l5
fill_loop:
    add %l4, %l2, %o0
    stb %o0, [%l0]
    add %l5, %l2, %o0
    stb %o0, [%l1]
    inc %l0
    inc %l1
    inc %l2
    cmp %l2, %l3
    bl fill_loop
    nop

    # ---------------- scalar: 64 byte adds ----------------
    mov 0, %l3                     # scalar checksum
    set 0x5000, %l0
    set 0x5040, %l1
    mov 64, %l2
    rd %tick, %l6                  # start scalar timing
scalar_loop:
    ldub [%l0], %o0
    ldub [%l1], %o1
    add %o0, %o1, %o0
    and %o0, 255, %o0
    xor %l3, %o0, %l3
    inc %l1
    dec %l2
    cmp %l2, 0
    bne scalar_loop
    inc %l0                        # delay slot
    rd %tick, %o2
    sub %o2, %l6, %l6              # l6 = scalar loop cycles

    # ---------------- packed: 8 x vadd.b8 = 64 byte adds ----------------
    mov 0, %l5                     # vector checksum
    set 0x5000, %l0
    set 0x5040, %l1
    mov 8, %l2
    rd %tick, %o3                  # start vector timing
vector_loop:
    ldx [%l0], %o0
    ldx [%l1], %o1
    vadd.b8 %o0, %o1, %o0
    xor %l5, %o0, %l5
    add %l1, 8, %l1
    dec %l2
    cmp %l2, 0
    bne vector_loop
    add %l0, 8, %l0                # delay slot
    rd %tick, %o4
    sub %o4, %o3, %l7              # l7 = vector loop cycles

    # Fold the 8 lane checksums into one byte (same reduction as the scalar loop).
    srlx %l5, 32, %o0
    xor %l5, %o0, %l5
    srlx %l5, 16, %o0
    xor %l5, %o0, %l5
    srlx %l5, 8, %o0
    xor %l5, %o0, %l5
    and %l5, 255, %l5

    # ---------------- report ----------------
    set str_title, %o0
    call uart_puts
    nop
    set str_scalar, %o0
    call uart_puts
    nop
    mov %l6, %o0
    call uart_puthex32
    nop
    set str_checksum, %o0
    call uart_puts
    nop
    mov %l3, %o0
    call uart_puthex32
    nop
    set str_nl, %o0
    call uart_puts
    nop

    set str_vector, %o0
    call uart_puts
    nop
    mov %l7, %o0
    call uart_puthex32
    nop
    set str_checksum, %o0
    call uart_puts
    nop
    mov %l5, %o0
    call uart_puthex32
    nop
    set str_nl, %o0
    call uart_puts
    nop

    set str_match, %o0
    call uart_puts
    nop
    cmp %l3, %l5
    be checksums_ok
    nop
    set str_no, %o0
    call uart_puts
    nop
    set FINISH, %o0
    mov 1, %o1
    stw %o1, [%o0]
    ba bench_halt
    nop
checksums_ok:
    set str_yes, %o0
    call uart_puts
    nop
    set FINISH, %o0
    stw %g0, [%o0]
bench_halt:
    wfi
    ba bench_halt
    nop

# ---------------- minimal UART helpers (bare-metal) ----------------
# %o0 = NUL-terminated string
uart_puts:
    set UART0, %o1
up_loop:
    ldub [%o0], %o2
    cmp %o2, 0
    be up_done
    nop
    stb %o2, [%o1]
    inc %o0
    ba up_loop
    nop
up_done:
    retl
    nop

# %o0 = value; prints 8 lowercase hex digits
uart_puthex32:
    set UART0, %o1
    mov %o0, %o2
    mov 8, %o3
uh_loop:
    srl %o2, 28, %o4
    and %o4, 15, %o4
    cmp %o4, 10
    bl uh_dec
    nop
    add %o4, 0x57, %o4
    ba uh_emit
    nop
uh_dec:
    add %o4, 0x30, %o4
uh_emit:
    stb %o4, [%o1]
    sll %o2, 4, %o2
    dec %o3
    cmp %o3, 0
    bne uh_loop
    nop
    retl
    nop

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
