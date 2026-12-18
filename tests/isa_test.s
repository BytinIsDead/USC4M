# T2M ISA v1.0 conformance test (emulator).
# Runs on strand 0; other strands park in WFI.
# On success the emulator exits with code 0. On failure it exits with the
# failing test number (s1) in the low byte, and check writes it to the finisher.
# Test numbers are listed next to each "addi s1, s1, 1" in comments.

.org 0
_start:
    rdasr t0, threadid
    beqz t0, strand0
park_loop:
    wfi
    j park_loop

strand0:
    li s1, 1                 # current test number
    li s2, 0x4000            # scratch data area

    # 1: add
    li t0, 0x1234
    li t1, 0x0F0F
    add t1, t0, t1
    li t0, 0x2143
    call check
    addi s1, s1, 1

    # 2: sub
    li t0, 100
    li t1, 37
    sub t1, t0, t1
    li t0, 63
    call check
    addi s1, s1, 1

    # 3: and
    li t0, 0xF0F0
    li t1, 0x0FF0
    and t1, t0, t1
    li t0, 0x00F0
    call check
    addi s1, s1, 1

    # 4: or
    li t0, 0xF000
    li t1, 0x00F0
    or t1, t0, t1
    li t0, 0xF0F0
    call check
    addi s1, s1, 1

    # 5: xor
    li t0, 0xFF00
    li t1, 0x0FF0
    xor t1, t0, t1
    li t0, 0xF0F0
    call check
    addi s1, s1, 1

    # 6: sll / shift-count masking
    li t0, 1
    li t1, 65                # 65 & 63 = 1
    sll t1, t0, t1
    li t0, 2
    call check
    addi s1, s1, 1

    # 7: srl / srai
    li t0, -16               # 0xFFFF...FFF0
    srai t1, t0, 2
    li t0, -4
    call check
    addi s1, s1, 1

    # 8: srl
    li t0, -16
    li t1, 60
    srl t1, t0, t1
    li t0, 15
    call check
    addi s1, s1, 1

    # 9: slt signed
    li t0, -1
    li t1, 0
    slt t1, t0, t1
    li t0, 1
    call check
    addi s1, s1, 1

    # 10: sltu unsigned
    li t0, -1
    li t1, 0
    sltu t1, t0, t1
    li t0, 0
    call check
    addi s1, s1, 1

    # 11: mul low 64 (64-bit constant built from two instructions)
    li t0, 1
    slli t0, t0, 32
    ori t0, t0, 1            # 0x0000000100000001
    li t1, 3
    mul t1, t0, t1
    li t0, 3
    slli t0, t0, 32
    ori t0, t0, 3            # 0x0000000300000003
    call check
    addi s1, s1, 1

    # 12: ori zero-extends imm14
    ori t1, zero, 0x3FFF
    li t0, 0x3FFF
    call check
    addi s1, s1, 1

    # 13: addi sign-extends imm14
    addi t1, zero, -1
    li t0, -1
    call check
    addi s1, s1, 1

    # 14: sethi sign-extends a 32-bit value
    sethi t1, 0x40000        # 0x80000000 sign-extended -> -2147483648
    li t0, -2147483648
    call check
    addi s1, s1, 1

    # 15: sd / ld
    li t0, 0x1122334455667788
    sd t0, 0(s2)
    ld t1, 0(s2)
    call check
    addi s1, s1, 1

    # 16: lbu
    lbu t1, 0(s2)
    li t0, 0x88
    call check
    addi s1, s1, 1

    # 17: lb sign-extends
    lb t1, 0(s2)
    li t0, -120
    call check
    addi s1, s1, 1

    # 18: lhu
    lhu t1, 2(s2)
    li t0, 0x5566
    call check
    addi s1, s1, 1

    # 19: lh sign-extends
    li t0, 0x8001
    sh t0, 16(s2)
    lh t1, 16(s2)
    li t0, -32767
    call check
    addi s1, s1, 1

    # 20: lw sign-extends
    li t0, -2147483648
    sw t0, 24(s2)
    lw t1, 24(s2)
    li t0, -2147483648
    call check
    addi s1, s1, 1

    # 21: lwu zero-extends
    lwu t1, 24(s2)
    li t0, -2147483648
    slli t0, t0, 32
    srli t0, t0, 32          # 0x0000000080000000
    call check
    addi s1, s1, 1

    # 22: sb / lbu
    li t0, 0xAB
    sb t0, 32(s2)
    lbu t1, 32(s2)
    call check
    addi s1, s1, 1

    # 23: sw / lwu (negative addi immediate offset)
    li t0, 0xCAFEBABE
    sw t0, 40(s2)
    lwu t1, 40(s2)
    call check
    addi s1, s1, 1

    # 24: ld from offset
    ld t1, 40(s2)            # upper 4 bytes at 44(s2) are zero
    call check
    addi s1, s1, 1

    # 25: signed/unsigned branch conditions
    li t2, 0
    li t3, -5
    li t4, 3
    blt t3, t4, br_a
    j br_a_done
br_a:
    ori t2, t2, 1
br_a_done:
    bgt t4, t3, br_b
    j br_b_done
br_b:
    ori t2, t2, 2
br_b_done:
    ble t3, t4, br_c
    j br_c_done
br_c:
    ori t2, t2, 4
br_c_done:
    bgtu t4, t3, br_d    # 3 > 0xFFFF...FFFB is false
    j br_d_done
br_d:
    ori t2, t2, 8
br_d_done:
    bleu t3, t4, br_e    # unsigned -5 <= 3 is false
    j br_e_done
br_e:
    ori t2, t2, 16
br_e_done:
    bltu t4, t3, br_f    # 3 < 0xFFFF...FFFB is true
    j br_f_done
br_f:
    ori t2, t2, 32
br_f_done:
    bgeu t3, t4, br_g    # true
    j br_g_done
br_g:
    ori t2, t2, 64
br_g_done:
    bge t4, t3, br_h     # true
    j br_h_done
br_h:
    ori t2, t2, 128
br_h_done:
    li t0, 231
    mov t1, t2
    call check
    addi s1, s1, 1

    # 26: call/ret and link register value
    li t0, link_ret
    call link_func
link_ret:
    call check              # link_func put ra into t1
    addi s1, s1, 1

    # 27: neg / not
    li t0, 5
    neg t1, t0
    li t0, -5
    call check
    addi s1, s1, 1

    # 28: not (pseudo, two instructions)
    li t0, 5
    not t1, t0
    li t0, -6
    call check
    addi s1, s1, 1

    # 29: slti / sltiu (sltiu sign-extends immediate)
    li t0, 10
    slti t1, t0, -1          # 10 < -1 is false
    li t4, 0
    sltiu t5, t0, -1         # 10 < 0xFFFFFFFFFFFFFFFF is true
    or t1, t1, t5
    li t0, 1
    call check
    addi s1, s1, 1

    # 30: move zero register ignores writes
    addi zero, zero, 123
    mov t1, zero
    li t0, 0
    call check
    addi s1, s1, 1

    # SIMD + CRC tests. Data table is at vbase (0x8000).
    li s3, vbase

    # 31: vadd.b8
    ld t3, 0(s3)
    ld t4, 8(s3)
    vadd.b8 t1, t3, t4
    ld t0, 16(s3)
    call check
    addi s1, s1, 1

    # 32: vsub.b8
    vsub.b8 t1, t3, t4
    ld t0, 24(s3)
    call check
    addi s1, s1, 1

    # 33: vmul.b8 (multiply by 1)
    vmul.b8 t1, t3, t4
    ld t0, 0(s3)
    call check
    addi s1, s1, 1

    # 34: vmax.u8
    ld t5, 32(s3)
    vmax.u8 t1, t3, t5
    ld t0, 32(s3)
    call check
    addi s1, s1, 1

    # 35: vmin.u8
    ld t5, 128(s3)
    vmin.u8 t1, t3, t5
    ld t0, 40(s3)
    call check
    addi s1, s1, 1

    # 36: vadd.h4
    ld t3, 64(s3)
    ld t4, 72(s3)
    vadd.h4 t1, t3, t4
    ld t0, 80(s3)
    call check
    addi s1, s1, 1

    # 37: vsub.h4 (wraps lanes)
    vsub.h4 t1, t3, t4
    ld t0, 88(s3)
    call check
    addi s1, s1, 1

    # 38: vadd.w2
    ld t3, 96(s3)
    ld t4, 104(s3)
    vadd.w2 t1, t3, t4
    ld t0, 112(s3)
    call check
    addi s1, s1, 1

    # 39: vsub.w2 (wraps lanes)
    vsub.w2 t1, t3, t4
    ld t0, 120(s3)
    call check
    addi s1, s1, 1

    # 40: vmul.b8 (low 8 bits of product)
    ld t3, 48(s3)
    vmul.b8 t1, t3, t3
    ld t0, 56(s3)
    call check
    addi s1, s1, 1

    # 41: CRC32C("123456789") = 0xE3069283 (zlib init/final convention)
    li s3, crc_str
    addi t0, zero, -1
    lw t2, 0(s3)             # "1234"
    crc32.w t1, t0, t2
    lw t2, 4(s3)             # "5678"
    crc32.w t1, t1, t2
    lbu t2, 8(s3)            # "9"
    crc32.b t1, t1, t2
    addi t4, zero, -1
    srli t4, t4, 32          # 0x00000000FFFFFFFF
    xor t1, t1, t4
    li t0, -0x1CF96D7D       # 0xFFFFFFFFE3069283
    slli t0, t0, 32
    srli t0, t0, 32          # 0x00000000E3069283
    call check
    addi s1, s1, 1

    # 42: LR.D / SC.D success
    li s2, 0x4000
    addi s5, s2, 48
    li t0, 0x1122334455667788
    sd zero, 0(s5)
    lr.d t3, [s5]
    sc.d t4, t0, [s5]
    mov t1, t4
    li t0, 1
    call check
    addi s1, s1, 1

    # 43: SC.D after success fails and leaves memory unchanged
    li t0, 0x9999999999999999
    sc.d t4, t0, [s5]
    mov t1, t4
    li t0, 0
    call check
    addi s1, s1, 1

    # 44: LR.D value and memory preserved after failed SC
    ld t1, 48(s2)
    li t0, 0x1122334455667788
    call check
    addi s1, s1, 1

    # 45: hint + ASR round trip (threadid was 0 at boot)
    hint 2
    rdasr t1, hint
    rdasr t5, threadid
    add t1, t1, t5
    li t0, 2
    call check
    addi s1, s1, 1

    # 46: wrasr hint
    li t0, 1
    wrasr t0, hint
    rdasr t1, hint
    li t0, 1
    call check
    addi s1, s1, 1

    # 47: rdcycle returns a nonzero cycle count at this point
    rdcycle t1
    li t0, 0
    bltu t0, t1, cyc_ok
    li t1, 0
    li t0, 1                 # actual 0 vs expected 1: fails with code 47
    call check
cyc_ok:
    li t1, 1
    li t0, 1
    call check
    addi s1, s1, 1

    # 48: SYSINFO SOC_ID ignores writes (read-only)
    li s6, 0x10000800
    li t0, 0xDEADBEEF
    sw t0, 0(s6)
    lw t1, 0(s6)
    li t0, 0x54484D42
    call check
    addi s1, s1, 1

    # 49: SYSINFO revision ignores writes (read-only)
    li t0, 0xDEADBEEF
    sw t0, 4(s6)
    lw t1, 4(s6)
    li t0, 0x00010000
    call check
    addi s1, s1, 1

    # 50: GPIO input straps ignore writes (read-only)
    li s7, 0x10003000
    li t0, 0xDEADBEEF
    sw t0, 4(s7)
    lw t1, 4(s7)
    li t0, 0x5A
    call check
    addi s1, s1, 1

    # Pass: exit code 0 in the finisher.
isa_pass:
    li t0, 0x1000FF00
    sw zero, 0(t0)
pass_hang:
    wfi
    j pass_hang

# check: compare t0 (expected) and t1 (actual). On mismatch, write s1 to the
# finisher (exit code) and stop. Preserves no registers except ra/sp.
check:
    beq t0, t1, check_ok
    li t2, 0x1000FF00
    sw s1, 0(t2)
check_fail_hang:
    wfi
    j check_fail_hang
check_ok:
    ret

link_func:
    mov t1, ra
    ret

.org 0x8000
crc_str:
    .asciz "123456789"
.align 8
vbase:
    .dword 0x0807060504030201   # +0   a8
    .dword 0x0101010101010101   # +8   b8
    .dword 0x0908070605040302   # +16  a8 + b8
    .dword 0x0706050403020100   # +24  a8 - b8
    .dword 0x0808080808080808   # +32  b8 = 8
    .dword 0x0505050504030201   # +40  min(a8, 5)
    .dword 0x1414141414141414   # +48  v20
    .dword 0x9090909090909090   # +56  v20 * v20 low bytes
    .dword 0x0004000300020001   # +64  ah
    .dword 0x0040003000200010   # +72  bh
    .dword 0x0044003300220011   # +80  ah + bh
    .dword 0xFFC4FFD3FFE2FFF1   # +88  ah - bh
    .dword 0x0000000100000002   # +96  aw
    .dword 0x0000000200000003   # +104 bw
    .dword 0x0000000300000005   # +112 aw + bw
    .dword 0xFFFFFFFFFFFFFFFF   # +120 aw - bw
    .dword 0x0505050505050505   # +128 b5
