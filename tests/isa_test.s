# T2M ISA v2.0 conformance test (emulator).
# Base integer encodings/semantics follow the SPARC V9 manual; mobile
# extensions (SIMD, CRC32C, WFI/hint, ASRs) are T2M additions.
# Runs on strand 0; other strands park in WFI.
# On success the emulator exits with code 0. On failure it exits with the
# failing test number (s1 -> %l1) in the low byte via the finisher device.
#
# Test numbers are listed next to each "inc %l1".

.org 0
_start:
    wrpr %g0, 0x304, %pstate      # supervisor + TLE + CLE (little-endian data)
    rd %tid, %g1
    tst %g1
    be strand0
    nop
park_loop:
    wfi
    ba park_loop
    nop

strand0:
    set 0x60000, %sp              # test stack
    mov 1, %l1                    # current test number

    # 1: add
    set 0x12345678, %l2
    mov 0x234, %l3
    add %l2, %l3, %o0
    set 0x123458AC, %o1
    call check
    nop
    inc %l1

    # 2: add immediate (sign-extended simm13)
    mov 10, %l2
    add %l2, -3, %o0
    mov 7, %o1
    call check
    nop
    inc %l1

    # 3: sub
    mov 100, %l2
    mov 37, %l3
    sub %l2, %l3, %o0
    mov 63, %o1
    call check
    nop
    inc %l1

    # 4: and
    set 0xF0F0, %l2
    and %l2, 0x0FF0, %o0
    mov 0x00F0, %o1
    call check
    nop
    inc %l1

    # 5: or
    set 0xF000, %l2
    or %l2, 0x00F0, %o0
    set 0xF0F0, %o1
    call check
    nop
    inc %l1

    # 6: xor
    set 0xFF00, %l2
    xor %l2, 0x0FF0, %o0
    set 0xF0F0, %o1
    call check
    nop
    inc %l1

    # 7: andn
    set 0xFF00, %l2
    andn %l2, 0x0F00, %o0
    set 0xF000, %o1
    call check
    nop
    inc %l1

    # 8: orn with two zero registers (~0 = -1)
    orn %g0, %g0, %o0
    mov -1, %o1
    call check
    nop
    inc %l1

    # 9: xnor (a == a -> all ones)
    set 0x1234, %l2
    xnor %l2, %l2, %o0
    mov -1, %o1
    call check
    nop
    inc %l1

    # 10: addcc zero result (capture CCR before check clobbers it)
    addcc %g0, %g0, %l2
    rd %ccr, %l3
    mov %l2, %o0
    mov 0, %o1
    call check
    nop
    inc %l1

    # 11: addcc zero flags (icc.Z and xcc.Z)
    mov %l3, %o0
    mov 0x44, %o1
    call check
    nop
    inc %l1

    # 12: addcc 32-bit carry result
    set 0xFFFFFFFF, %l2
    addcc %l2, 1, %l2
    rd %ccr, %l3
    mov %l2, %o0
    setx 0x100000000, %l6, %o1
    call check
    nop
    inc %l1

    # 13: addcc 32-bit carry flags: icc.C + icc.Z = 0x05, xcc clear
    mov %l3, %o0
    mov 0x05, %o1
    call check
    nop
    inc %l1

    # 14: subcc negative result
    mov 5, %l2
    subcc %l2, 7, %l2
    rd %ccr, %l3
    mov %l2, %o0
    mov -2, %o1
    call check
    nop
    inc %l1

    # 15: subcc flags: N + C (borrow) in both icc and xcc (0x99)
    mov %l3, %o0
    mov 0x99, %o1
    call check
    nop
    inc %l1

    # 16: addc (uses icc.C set by subcc 0-1)
    mov 0, %l2
    subcc %l2, 1, %l2            # %l2 = -1, icc.C = 1
    addc %l2, 1, %o0             # -1 + 1 + 1 = 1
    mov 1, %o1
    call check
    nop
    inc %l1

    # 17: subc (uses icc.C set by subcc 0-1)
    mov 0, %l2
    subcc %l2, 1, %l2            # %l2 = -1, icc.C = 1
    subc %l2, 1, %o0             # -1 - 1 - 1 = -3
    mov -3, %o1
    call check
    nop
    inc %l1

    # 18: andcc zero flags
    andcc %g0, %g0, %o0
    rd %ccr, %o0
    mov 0x44, %o1
    call check
    nop
    inc %l1

    # 19: addcc 32-bit signed overflow result (0x7FFFFFFF + 1 = 0x80000000)
    set 0x7FFFFFFF, %l2
    addcc %l2, 1, %l2
    rd %ccr, %l3
    mov %l2, %o0
    set 0x80000000, %o1
    call check
    nop
    inc %l1

    # 20: addcc overflow flags: only icc.N + icc.V = 0x0A
    mov %l3, %o0
    mov 0x0A, %o1
    call check
    nop
    inc %l1

    # 21: sll (32-bit, zero-extends result)
    set 0x80000001, %l2
    sll %l2, 4, %o0
    mov 16, %o1
    call check
    nop
    inc %l1

    # 22: srl (32-bit logical)
    set 0xFFFFFFFF, %l2
    srl %l2, 4, %o0
    set 0x0FFFFFFF, %o1
    call check
    nop
    inc %l1

    # 23: sra (32-bit arithmetic, sign-extends to 64 bits)
    set 0x80000000, %l2
    sra %l2, 4, %o0
    setx 0xFFFFFFFFF8000000, %l6, %o1
    call check
    nop
    inc %l1

    # 24: sllx (64-bit)
    set 0x0000000100000001, %l2
    sllx %l2, 4, %o0
    setx 0x0000001000000010, %l6, %o1
    call check
    nop
    inc %l1

    # 25: srlx (64-bit)
    setx 0x8000000000000000, %l6, %l2
    srlx %l2, 60, %o0
    mov 8, %o1
    call check
    nop
    inc %l1

    # 26: srax (64-bit arithmetic)
    setx 0x8000000000000000, %l6, %l2
    srax %l2, 60, %o0
    mov -8, %o1
    call check
    nop
    inc %l1

    # 27: sll register count masked to 5 bits (65 & 31 = 1)
    mov 1, %l2
    mov 65, %l3
    sll %l2, %l3, %o0
    mov 2, %o1
    call check
    nop
    inc %l1

    # 28: sllx register count masked to 6 bits (65 & 63 = 1)
    mov 1, %l2
    mov 65, %l3
    sllx %l2, %l3, %o0
    mov 2, %o1
    call check
    nop
    inc %l1

    # 29: mulx 64-bit
    set 0x100000000, %l2
    mov 3, %l3
    mulx %l2, %l3, %o0
    setx 0x300000000, %l6, %o1
    call check
    nop
    inc %l1

    # 30: mulx immediate (negative)
    mov 7, %l2
    mulx %l2, -3, %o0
    mov -21, %o1
    call check
    nop
    inc %l1

    # 31: umul 32x32 -> 64 result (0xFFFFFFFF * 2)
    set 0xFFFFFFFF, %l2
    mov 2, %l3
    umul %l2, %l3, %o0
    setx 0x1FFFFFFFE, %l6, %o1
    call check
    nop
    inc %l1

    # 32: umul writes high product word to Y
    rd %y, %o0
    mov 1, %o1
    call check
    nop
    inc %l1

    # 33: smul with negative operand
    mov -2, %l2
    mov 3, %l3
    smul %l2, %l3, %o0
    mov -6, %o1
    call check
    nop
    inc %l1

    # 34: umulcc zero sets icc.Z and xcc.Z (V=C=0)
    umulcc %g0, %g0, %o0
    rd %ccr, %o0
    mov 0x44, %o1
    call check
    nop
    inc %l1

    # 35: udivx
    setx 0x123456789ABCDEF0, %l6, %l2
    mov 0x100, %l3
    udivx %l2, %l3, %o0
    setx 0x00123456789ABCDE, %l6, %o1
    call check
    nop
    inc %l1

    # 36: sdivx toward zero
    mov -100, %l2
    mov 7, %l3
    sdivx %l2, %l3, %o0
    mov -14, %o1
    call check
    nop
    inc %l1

    # 37: sdivx overflow (INT64_MIN / -1 = INT64_MIN)
    setx 0x8000000000000000, %l6, %l2
    mov -1, %l3
    sdivx %l2, %l3, %o0
    setx 0x8000000000000000, %l6, %o1
    call check
    nop
    inc %l1

    # 38: popc 64-bit (-1 has 64 one bits)
    mov -1, %l2
    popc %l2, %o0
    mov 64, %o1
    call check
    nop
    inc %l1

    # 39: popc immediate (sign_extended(0x0F) = 0x0F)
    popc 0x0F, %o0
    mov 4, %o1
    call check
    nop
    inc %l1

    # 40: sethi %hi (zero-extends the 32-bit result)
    sethi %hi(0xDEADBEEF), %o0
    set 0xDEADBC00, %o1
    call check
    nop
    inc %l1

    # 41: set positive 32-bit constant
    set 0x12345678, %o0
    set 0x12345678, %o1
    call check
    nop
    inc %l1

    # 42: set negative 32-bit constant (zero-extended 32-bit value)
    set -123, %o0
    set 0xFFFFFF85, %o1
    call check
    nop
    inc %l1

    # 43: setx 64-bit constant
    setx 0x0123456789ABCDEF, %l6, %o0
    setx 0x0123456789ABCDEF, %l6, %o1
    call check
    nop
    inc %l1

    # 44: move (MOVcc taken)
    mov 5, %l2
    cmp %l2, 5
    mov 0, %o0
    move %icc, 99, %o0
    mov 99, %o1
    call check
    nop
    inc %l1

    # 45: movne not taken
    mov 7, %o0
    movne %icc, 99, %o0
    mov 7, %o1
    call check
    nop
    inc %l1

    # 46: movg %icc
    mov 5, %l2
    mov 3, %l3
    cmp %l2, %l3
    mov 0, %o0
    movg %icc, 42, %o0
    mov 42, %o1
    call check
    nop
    inc %l1

    # 47: movg %xcc
    mov 5, %l2
    mov 3, %l3
    cmp %l2, %l3
    mov 0, %o0
    movg %xcc, 42, %o0
    mov 42, %o1
    call check
    nop
    inc %l1

    # 48: taken branch executes delay slot
    mov 0, %o0
    ba br_delay_taken
    inc %o0
    mov 99, %o0
br_delay_taken:
    mov 1, %o1
    call check
    nop
    inc %l1

    # 49: ba,a annuls the delay slot and jumps to the target (skipping the
    # instruction after the delay slot, which a wrong fall-through would run)
    mov 0, %o0
    ba,a br_annul
    mov 55, %o0
    mov 66, %o0
br_annul:
    mov 0, %o1
    call check
    nop
    inc %l1

    # 50: conditional branch not taken with annul skips delay slot
    mov 0, %o0
    mov 1, %l2
    cmp %l2, 2
    be,a br_cond_annul
    inc %o0
    ba br_cond_after
    nop
br_cond_annul:
    inc %o0
br_cond_after:
    mov 0, %o1
    call check
    nop
    inc %l1

    # 51: conditional branch taken with annul still executes delay slot
    mov 0, %o0
    mov 1, %l2
    cmp %l2, 1
    be,a br_cond_taken
    inc %o0
    mov 9, %o0
br_cond_taken:
    mov 1, %o1
    call check
    nop
    inc %l1

    # 52: bn,a (branch never, annul) skips delay slot
    mov 0, %o0
    bn,a br_never
    inc %o0
br_never:
    mov 0, %o1
    call check
    nop
    inc %l1

    # 53: call / retl
    mov 10, %o0
    call subr
    nop
    mov 15, %o1
    call check
    nop
    inc %l1

    # 54: jmpl writes address of JMPL into rd and transfers after delay
    set jmpl_target, %l2
    mov 0, %o0
jmpl_here:
    jmpl %l2, %l3
    inc %o0
    mov 77, %o0
jmpl_target:
    mov %l3, %o0
    set jmpl_here, %o1
    call check
    nop
    inc %l1

    # 55: rd %pc returns address of the RD instruction
pc_here:
    rd %pc, %o0
    set pc_here, %o1
    call check
    nop
    inc %l1

    # 56: stx / ldx roundtrip (little-endian data)
    set scratch, %l2
    setx 0x1122334455667788, %l6, %l3
    stx %l3, [%l2]
    ldx [%l2], %o0
    setx 0x1122334455667788, %l6, %o1
    call check
    nop
    inc %l1

    # 57: stw + ldub low byte (little-endian)
    set scratch, %l2
    set 0xA1B2C3D4, %l3
    stw %l3, [%l2]
    ldub [%l2], %o0
    mov 0xD4, %o1
    call check
    nop
    inc %l1

    # 58: ldub byte 1
    ldub [%l2 + 1], %o0
    mov 0xC3, %o1
    call check
    nop
    inc %l1

    # 59: lduh low halfword
    lduh [%l2], %o0
    set 0xC3D4, %o1
    call check
    nop
    inc %l1

    # 60: ldsh sign extension
    set 0x8001, %l3
    stw %l3, [%l2]
    ldsh [%l2], %o0
    setx 0xFFFFFFFFFFFF8001, %l6, %o1
    call check
    nop
    inc %l1

    # 61: ldsb sign extension
    mov 0x80, %l3
    stb %l3, [%l2]
    ldsb [%l2], %o0
    setx 0xFFFFFFFFFFFFFF80, %l6, %o1
    call check
    nop
    inc %l1

    # 62: ldsw sign extension
    set 0x80000000, %l3
    stw %l3, [%l2]
    ldsw [%l2], %o0
    setx 0xFFFFFFFF80000000, %l6, %o1
    call check
    nop
    inc %l1

    # 63: register-offset store/load [reg + reg]
    mov 16, %l4
    setx 0x0F1E2D3C4B5A6978, %l6, %l3
    stx %l3, [%l2 + %l4]
    ldx [%l2 + %l4], %o0
    setx 0x0F1E2D3C4B5A6978, %l6, %o1
    call check
    nop
    inc %l1

    # 64: ldxa with ASI 0x80 (PRIMARY, big-endian)
    set scratch, %l2
    setx 0x1122334455667788, %l6, %l3
    stx %l3, [%l2]
    ldxa [%l2], 0x80, %o0
    setx 0x8877665544332211, %l6, %o1
    call check
    nop
    inc %l1

    # 65: stxa with ASI 0x80 (big-endian store) then ldx (little-endian data)
    setx 0x0102030405060708, %l6, %l3
    stxa %l3, [%l2], 0x80
    ldx [%l2], %o0
    setx 0x0807060504030201, %l6, %o1
    call check
    nop
    inc %l1

    # 66: wr %asi / rd %asi
    mov 0x88, %l4
    wr %l4, %g0, %asi
    rd %asi, %o0
    mov 0x88, %o1
    call check
    nop
    inc %l1

    # 67: ldxa with %asi = 0x80 (big-endian load of the big-endian store)
    mov 0x80, %l4
    wr %l4, %g0, %asi
    ldxa [%l2], %asi, %o0
    setx 0x0102030405060708, %l6, %o1
    call check
    nop
    inc %l1
    mov 0x88, %l4
    wr %l4, %g0, %asi

    # 68: ldstub returns old byte
    mov 0x42, %l3
    stb %l3, [%l2]
    ldstub [%l2], %o0
    mov 0x42, %o1
    call check
    nop
    inc %l1

    # 69: ldstub writes 0xFF
    ldub [%l2], %o0
    mov 0xFF, %o1
    call check
    nop
    inc %l1

    # 70: swap: rd gets old word (upper 32 bits zeroed), memory gets new word
    set 0xAABBCCDD, %l3
    stw %l3, [%l2]
    set 0x11223344, %l4
    swap [%l2], %l4
    mov %l4, %o0
    set 0xAABBCCDD, %o1
    call check
    nop
    inc %l1

    # 71: swap memory updated
    lduw [%l2], %o0
    set 0x11223344, %o1
    call check
    nop
    inc %l1

    # 72: cas (CASA) success swaps rd with memory (rs2 = compare, rd = new value)
    set 0x11111111, %l3
    stw %l3, [%l2]
    set 0x22222222, %l3
    set 0x11111111, %l4
    cas [%l2], %l4, %l3
    lduw [%l2], %o0
    set 0x22222222, %o1
    call check
    nop
    inc %l1

    # 73: casl failure loads old word zero-extended into rd
    set 0x33333333, %l3
    stw %l3, [%l2]
    set 0x44444444, %l3
    set 0x11111111, %l4
    casl [%l2], %l4, %l3
    mov %l3, %o0
    set 0x33333333, %o1
    call check
    nop
    inc %l1

    # 74: casl failure leaves memory unchanged
    lduw [%l2], %o0
    set 0x33333333, %o1
    call check
    nop
    inc %l1

    # 75: casxl (64-bit little-endian) success
    setx 0x0102030405060708, %l6, %l3
    stx %l3, [%l2]
    setx 0x1112131415161718, %l6, %l4
    mov %l3, %l5
    casxl [%l2], %l5, %l4
    ldx [%l2], %o0
    setx 0x1112131415161718, %l6, %o1
    call check
    nop
    inc %l1

    # 76: casa with explicit imm_asi 0x88 failure loads old word into rd
    set 0x55555555, %l3
    stw %l3, [%l2]
    set 0x77777777, %l3
    set 0x66666666, %l4
    casa [%l2], 0x88, %l4, %l3
    mov %l3, %o0
    set 0x55555555, %o1
    call check
    nop
    inc %l1

    # ---- Register windows (V9 SAVE/RESTORE, NWINDOWS=8) ----
    # 77: initial CWP = 0
    rdpr %cwp, %o0
    mov 0, %o1
    call check
    nop
    inc %l1

    # 78: initial CANSAVE = NWINDOWS-2 = 6
    rdpr %cansave, %o0
    mov 6, %o1
    call check
    nop
    inc %l1

    # 79: initial CANRESTORE = 0
    rdpr %canrestore, %o0
    mov 0, %o1
    call check
    nop
    inc %l1

    # Prepare window 0 values and carry the test number into window 1 (%i1).
    mov 0x11, %o0
    mov %o0, %l4
    mov 0x22, %l0
    mov %l1, %o1
    save %sp, -96, %sp
    mov %i1, %l1

    # 80: save increments CWP
    rdpr %cwp, %o0
    mov 1, %o1
    call check
    nop
    inc %l1

    # 81: save decrements CANSAVE
    rdpr %cansave, %o0
    mov 5, %o1
    call check
    nop
    inc %l1

    # 82: save increments CANRESTORE
    rdpr %canrestore, %o0
    mov 1, %o1
    call check
    nop
    inc %l1

    # 83: new window %i0 aliases old window %o0
    mov %i0, %o0
    mov 0x11, %o1
    call check
    nop
    inc %l1

    # 84: new window locals are distinct; write window 1 %o0/%l0
    mov 0x33, %o0
    mov 0x44, %l0
    mov %l0, %o0
    mov 0x44, %o1
    call check
    nop
    inc %l1
    mov 0x33, %o0                 # restore window-1 %o0 used by test 88

    restore %l1, %g0, %l1         # carry the test number back to window 0

    # 85: restore returns to CWP 0
    rdpr %cwp, %o0
    mov 0, %o1
    call check
    nop
    inc %l1

    # 86: window 0 %o0 preserved (test 85 used %o0 for its own check)
    mov %l4, %o0
    mov 0x11, %o1
    call check
    nop
    inc %l1

    # 87: window 0 %l0 preserved
    mov %l0, %o0
    mov 0x22, %o1
    call check
    nop
    inc %l1

    # Save again: window 1 values from test 84 must persist.
    mov %l1, %o1
    save %sp, -96, %sp
    mov %i1, %l1

    # 88: window 1 %o0 still 0x33
    mov %o0, %o0
    mov 0x33, %o1
    call check
    nop
    inc %l1

    # 89: window 1 %l0 still 0x44
    mov %l0, %o0
    mov 0x44, %o1
    call check
    nop
    inc %l1

    restore %l1, %g0, %l1

    # 90: back in window 0
    rdpr %cwp, %o0
    mov 0, %o1
    call check
    nop
    inc %l1

    # ---- Trap handling (V9 trap table, tstate restore, DONE) ----
    set 0x20000, %l2
    wrpr %l2, %g0, %tba

    # 91: illegal instruction trap (TT 0x010), DONE skips the instruction
    set ill_tt, %l2
    stx %g0, [%l2]
    .word 0x81F80000       # reserved op3=0x3F -> illegal_instruction
    ldx [%l2], %o0
    mov 0x010, %o1
    call check
    nop
    inc %l1

    # 92: DONE restores CCR from TSTATE
    cmp %g0, 1                   # borrow: N+C set in both icc and xcc -> 0x99
    .word 0x81F80000       # reserved op3=0x3F -> illegal_instruction
    rd %ccr, %l4
    mov %l4, %o0
    mov 0x99, %o1
    call check
    nop
    inc %l1

    # 93: division by zero trap (TT 0x028), DONE skips the udivx
    set divzero_tt, %l2
    stx %g0, [%l2]
    mov 100, %l3
    mov 0, %l4
    udivx %l3, %l4, %o0
    ldx [%l2], %o0
    mov 0x028, %o1
    call check
    nop
    inc %l1

    # 94: unaligned access trap (TT 0x034), DONE skips the ldx
    set scratch, %l2
    set unaligned_tt, %l3
    stx %g0, [%l3]
    ldx [%l2 + 1], %l4
    ldx [%l3], %o0
    mov 0x034, %o1
    call check
    nop
    inc %l1

    # 95: software trap TA 0 (TT 0x100); DONE skips the Tcc
    ta 0
    set ta0_tt, %l2
    ldx [%l2], %o0
    mov 0x100, %o1
    call check
    nop
    inc %l1

    # 96: handler saw TL = 1 during the trap
    set ta0_tl, %l2
    ldx [%l2], %o0
    mov 1, %o1
    call check
    nop
    inc %l1

    # 97: rdpr %pstate (supervisor + TLE + CLE = 0x304)
    rdpr %pstate, %o0
    mov 0x304, %o1
    call check
    nop
    inc %l1

    # 98: rdpr %tl back at 0 after DONE
    rdpr %tl, %o0
    mov 0, %o1
    call check
    nop
    inc %l1

    # 99: rd %tid = 0 on strand 0
    rd %tid, %o0
    mov 0, %o1
    call check
    nop
    inc %l1

    # 100: wr %hint (ASR 21) via WRASR, read back via RDASR
    mov 2, %l2
    wr %l2, %g0, %hint
    rd %hint, %o0
    mov 2, %o1
    call check
    nop
    inc %l1

    # 101: T2M hint instruction updates ASR %hint
    hint 1
    rd %hint, %o0
    mov 1, %o1
    call check
    nop
    inc %l1

    # 102: rd %mmu reads 0 while the MMU is disabled
    rd %mmu, %o0
    mov 0, %o1
    call check
    nop
    inc %l1

    # 103: rd %tick advances between instructions
    rd %tick, %l2
    nop
    nop
    rd %tick, %l3
    sub %l3, %l2, %l3
    mov 0, %o0
    tst %l3
    movne %xcc, 1, %o0
    mov 1, %o1
    call check
    nop
    inc %l1

    # 104: rdpr %ver = T2M implementation identity (impl=1, maxtl=2, maxwin=7)
    rdpr %ver, %o0
    setx 0x0000000100000207, %l6, %o1
    call check
    nop
    inc %l1

    # 105: vadd.b8 (per-byte wrapping add)
    setx 0x2010F00A0501FF80, %l6, %l2
    setx 0x11012008030120F0, %l6, %l3
    vadd.b8 %l2, %l3, %o0
    setx 0x3111101208021F70, %l6, %o1
    call check
    nop
    inc %l1

    # 106: vsub.b8 (per-byte wrapping subtract)
    vsub.b8 %l2, %l3, %o0
    setx 0x0F0FD0020200DF90, %l6, %o1
    call check
    nop
    inc %l1

    # 107: vmul.b8 (low byte of each unsigned lane product)
    vmul.b8 %l2, %l3, %o0
    setx 0x201000500F01E000, %l6, %o1
    call check
    nop
    inc %l1

    # 108: vmax.u8
    vmax.u8 %l2, %l3, %o0
    setx 0x2010F00A0501FFF0, %l6, %o1
    call check
    nop
    inc %l1

    # 109: vmin.u8
    vmin.u8 %l2, %l3, %o0
    setx 0x1101200803012080, %l6, %o1
    call check
    nop
    inc %l1

    # 110: vadd.h4 (per-halfword wrapping add)
    setx 0x7FFF8000FFFF0001, %l6, %l2
    setx 0x0001FFFF00010002, %l6, %l3
    vadd.h4 %l2, %l3, %o0
    setx 0x80007FFF00000003, %l6, %o1
    call check
    nop
    inc %l1

    # 111: vsub.h4 (per-halfword wrapping subtract)
    vsub.h4 %l2, %l3, %o0
    setx 0x7FFE8001FFFEFFFF, %l6, %o1
    call check
    nop
    inc %l1

    # 112: vadd.w2 (per-word wrapping add)
    setx 0xFFFFFFFF00000001, %l6, %l2
    setx 0x0000000180000001, %l6, %l3
    vadd.w2 %l2, %l3, %o0
    setx 0x0000000080000002, %l6, %o1
    call check
    nop
    inc %l1

    # 113: vsub.w2 (per-word wrapping subtract)
    vsub.w2 %l2, %l3, %o0
    setx 0xFFFFFFFE80000000, %l6, %o1
    call check
    nop
    inc %l1

    # 114: crc32.b (one CRC32C byte step over 0x31)
    set 0xFFFFFFFF, %l2
    mov 0x31, %l3
    crc32.b %l2, %l3, %o0
    set 0x6F0A661C, %o1
    call check
    nop
    inc %l1

    # 115: crc32.w (four little-endian byte steps over 0x34333231)
    set 0xFFFFFFFF, %l2
    set 0x34333231, %l3
    crc32.w %l2, %l3, %o0
    set 0x09C50B11, %o1
    call check
    nop
    inc %l1

    # ---- User-mode trap test: RETRY into user mode (PSTATE=0x302), then
    # privileged_opcode, TA 0 and TA 1 are handled with DONE and the final
    # TA 1 handler verifies all flags and writes finisher 0. ----
    set priv_tt, %l2
    stx %g0, [%l2]
    set priv_flag, %l2
    stx %g0, [%l2]
    set trap_tl, %l2
    stx %g0, [%l2]
    set ta1_tt, %l2
    stx %g0, [%l2]
    wrpr %g0, 1, %tl
    set 0x88030200, %l2           # TSTATE: ASI=0x88, PSTATE=0x302, CWP=0
    wrpr %l2, %g0, %tstate
    set user_probe, %l2
    wrpr %l2, %g0, %tpc
    add %l2, 4, %l3
    wrpr %l3, %g0, %tnpc
    wrpr %g0, 0, %tt
    retry
user_probe:
    rdpr %pstate, %o0             # privileged_opcode -> 0x011 handler, DONE skips
    ta 0                          # software trap 0x100
    ta 8                          # software trap 0x108 -> final check + finisher
user_probe_halt:
    wfi
    ba user_probe_halt
    nop

# check: %o0 must equal %o1; on failure write %l1 to the finisher and halt.
check:
    cmp %o0, %o1
    be check_ok
    nop
    set 0x1000FF00, %o2
    stw %l1, [%o2]
check_fail_halt:
    wfi
    ba check_fail_halt
    nop
check_ok:
    retl
    nop

# subr: adds 5 to %o0 and returns.
subr:
    add %o0, 5, %o0
    retl
    nop

# ---------------- scratch data ----------------
.org 0x8000
.align 8
scratch:
    .space 128
ill_tt:
    .dword 0
divzero_tt:
    .dword 0
unaligned_tt:
    .dword 0
ta0_tt:
    .dword 0
ta0_tl:
    .dword 0
priv_tt:
    .dword 0
priv_flag:
    .dword 0
trap_tl:
    .dword 0
ta1_tt:
    .dword 0

# ---------------- trap handlers at V9 vector addresses (TBA = 0x20000) ----------------
.org 0x20200                        # TT 0x010 illegal_instruction
    rdpr %tt, %g2
    set ill_tt, %g3
    stx %g2, [%g3]
    done

.org 0x20220                        # TT 0x011 privileged_opcode
    rdpr %tt, %g2
    set priv_tt, %g3
    stx %g2, [%g3]
    rdpr %tl, %g2
    set trap_tl, %g3
    stx %g2, [%g3]
    set priv_flag, %g3
    mov 1, %g2
    stx %g2, [%g3]
    done

.org 0x20500                        # TT 0x028 division_by_zero
    rdpr %tt, %g2
    set divzero_tt, %g3
    stx %g2, [%g3]
    done

.org 0x20680                        # TT 0x034 mem_address_not_aligned
    rdpr %tt, %g2
    set unaligned_tt, %g3
    stx %g2, [%g3]
    done

.org 0x22000                        # TT 0x100 software trap 0 (TA 0)
    rdpr %tt, %g2
    set ta0_tt, %g3
    stx %g2, [%g3]
    rdpr %tl, %g2
    set ta0_tl, %g3
    stx %g2, [%g3]
    done

.org 0x22100                        # TT 0x108 software trap 8 (final user check)
    rdpr %tt, %g2
    set ta1_tt, %g3
    stx %g2, [%g3]
    set priv_flag, %g3
    ldx [%g3], %g4
    cmp %g4, 1
    bne ta1_fail
    nop
    set priv_tt, %g3
    ldx [%g3], %g4
    cmp %g4, 0x011
    bne ta1_fail
    nop
    set ta0_tt, %g3
    ldx [%g3], %g4
    cmp %g4, 0x100
    bne ta1_fail
    nop
    set ta1_tt, %g3
    ldx [%g3], %g4
    cmp %g4, 0x108
    bne ta1_fail
    nop
    set trap_tl, %g3
    ldx [%g3], %g4
    cmp %g4, 1
    bne ta1_fail
    nop
    set ta0_tl, %g3
    ldx [%g3], %g4
    cmp %g4, 1
    bne ta1_fail
    nop
    set 0x1000FF00, %g3
    stw %g0, [%g3]
    ba ta1_done
    nop
ta1_fail:
    set 0x1000FF00, %g3
    mov 0xFE, %g4
    stw %g4, [%g3]
ta1_done:
    wfi
    ba ta1_done
    nop
