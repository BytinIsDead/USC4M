# T2M ISA v2.0

T2M is the instruction set of the **Kestrel T2M** CPU. **T2M ISA v2.0** uses the
openly published SPARC V9 instruction encodings and semantics from *The SPARC
Architecture Manual, Version 9* (SPARC International, 1994) for the complete V9
instruction set (integer, floating-point and privileged), and adds T2M mobile
extensions in the V9 IMPDEP1 opcode and in implementation-dependent ASRs
16–31.

The emulator implements every SPARC V9 instruction in Appendix A of the
manual: the integer unit, the full floating-point unit (single, double and quad
precision; FPop1/FPop2; FSR and FPRS; FP loads/stores/branches; FMOVcc/FMOVr),
and the remaining V9 instructions (BPr, MOVr, MULScc, TADDcc/TSUBcc and TV
variants, tagged add/sub, deprecated LDD/STD and 32-bit multiply/divide,
ILLTRAP and SIR). It is **not** a complete SPARC V9 implementation in the areas
outside the instruction set: VIS is not implemented, IMPDEP2 traps
`illegal_instruction`, the V9 MMU is replaced by the T2M Micro-MMU, RED_state
and error_state are simplified, and only the V9 traps listed in section 5 are
raised. See section 8 for the exact omissions. Section and appendix references
below (for example Appendix A, A.9, A.49, Table 43, Figure 9, §5.2.1, §7.5.2)
point into the SPARC V9 manual.

## 1. What comes from SPARC V9 and what T2M adds

| Area | T2M ISA v2.0 |
| --- | --- |
| Instruction encodings | Standard V9 32-bit formats 1, 2 and 3; instructions are always big-endian |
| Data endianness | Controlled by `PSTATE.CLE` (bit 9) and `PSTATE.TLE` (bit 8); the Thingmabob platform runs with little-endian data (`CLE = 1`) |
| Control flow | Delayed branches and jumps (`PC`/`nPC`), annul bit, `Bicc`/`BPcc`/`BPr`, `FBfcc`/`FBPfcc`, `CALL`, `JMPL`, `RETURN`, `Tcc`, `DONE`/`RETRY`, `SIR` |
| Registers | 32 integer registers per window, `%g0` hard-wired to zero, alternate globals (`PSTATE.AG`), 8 register windows with `CWP`, `CANSAVE`/`CANRESTORE`/`CLEANWIN`/`OTHERWIN`/`WSTATE`, `SAVE`/`RESTORE`/`SAVED`/`RESTORED`, spill/fill/clean_window traps |
| Integer unit | 64-bit `add/sub/and/or/xor/andn/orn/xnor`, shifts (`sll/srl/sra` and `*x`), `mulx`, `udivx`/`sdivx`, deprecated 32-bit multiply/divide, `popc`, `movcc`, `movr`, `mulscc`, `addc/subc`, tagged add/sub (`taddcc`/`tsubcc`/`taddcctv`/`tsubcctv`) |
| Floating point | Full FPU: 64 × 32-bit `f` registers, single/double/quad precision, FPop1/FPop2 (`FADD`/`FSUB`/`FMUL`/`FDIV`/`FSQRT`, `FMOV`/`FNEG`/`FABS`, `FsMULd`/`FdMULq`, `FCMP`/`FCMPE`, conversions, `FMOVcc`/`FMOVr`), FSR and FPRS, `FBfcc`/`FBPfcc`, `fp_disabled` / `fp_exception_ieee_754` / `fp_exception_other` traps (section 3.1) |
| Load/store | Word/halfword/byte signed/unsigned and extended loads/stores, alternate-space (ASI) forms, `SWAP`, `LDSTUB`, `CASA`/`CASXA`, deprecated `LDD`/`STD`, floating-point loads/stores (`LDF`/`LDDF`/`LDQF`, `STF`/`STDF`/`STQF`, `LDFSR`/`LDXFSR`/`STFSR`/`STXFSR`) and their `*A` forms |
| System | `RD`/`WR` state registers (ASR), `RDPR`/`WRPR`, `SAVE`/`RESTORE`, `MEMBAR`/`STBAR`, `ILLTRAP`, `SIR`, trap model with `TT`/`TSTATE`/`TPC`/`TNPC`/`TBA` |
| Mobile extensions (T2M) | Packed integer SIMD and CRC32C in `IMPDEP1` (op=2, op3=0x36); `wfi` and `hint n` in `IMPDEP1` with i=1; ASRs 16–31 for the Micro-MMU and SoC (section 3.2) |
| Memory management | T2M Micro-MMU (section 6) instead of the SPARC V9 MMU; a few V9 MMU ASRs are omitted |
| Memory model | Sequential model; `MEMBAR` and `STBAR` decode and retire without extra ordering logic |

## 2. Programmer's model

All state is per hardware strand; the emulator implements 4 strands and the
RTL prototype implements `NUM_STRANDS` strands.

- **Integer registers:** `%g0`–`%g7` (globals), `%o0`–`%o7` (outs), `%l0`–`%l7`
  (locals), `%i0`–`%i7` (ins). `%sp` is `%o6`, `%fp` is `%i6`. `%g0` always
  reads 0 and ignores writes. The ins of window *w* are the outs of window
  *w*−1.
- **Alternate globals:** when `PSTATE.AG = 1`, `%g1`–`%g7` (and `%g0`, still
  zero) refer to a second set of global registers (SPARC V9 §5.2.1). `%o`,
  `%l` and `%i` registers are not affected.
- **Windows:** `NWINDOWS = 8`. `CWP` selects the active window; arithmetic on
  `CWP` is modulo 8. Reset values: `CWP = 0`, `CANSAVE = 6`, `CANRESTORE = 0`,
  `CLEANWIN = 7`, `OTHERWIN = 0`, `WSTATE = 0`. `SAVE` (A.46) raises a spill
  trap if `CANSAVE = 0`, else a clean_window trap if
  `CLEANWIN − CANRESTORE = 0`, else sets `CWP ← (CWP + 1) mod 8`,
  `CANSAVE ← CANSAVE − 1`, and `CANRESTORE ← CANRESTORE + 1` (or
  `OTHERWIN ← OTHERWIN − 1` when `OTHERWIN ≠ 0`). `RESTORE` (A.46) raises a
  fill trap if `CANRESTORE = 0`, else sets `CWP ← (CWP − 1) mod 8`,
  `CANRESTORE ← CANRESTORE − 1`, `CANSAVE ← CANSAVE + 1`. `RESTORE` does not
  change `CLEANWIN`. `SAVED` (A.47) increments `CANSAVE` and decrements
  `CANRESTORE` (or `OTHERWIN` when nonzero). `RESTORED` (A.47) increments
  `CANRESTORE`, increments `CLEANWIN` if `CLEANWIN < 7`, and decrements
  `CANSAVE` (or `OTHERWIN` when nonzero). `WSTATE` holds two 3-bit fields:
  `NORMAL` in bits 2:0 and `OTHER` in bits 5:3; the `OTHER` field is selected
  for spill/fill vectoring when `OTHERWIN ≠ 0`.
- **Program counters:** `PC` and `nPC`, both 64-bit, reset to `0` and `4`. A
  normal instruction advances `PC ← nPC`, `nPC ← nPC + 4`. A taken branch or
  jump sets `nPC ← target`, so the instruction at the old `nPC` (the delay
  slot) executes next. Annulled branches skip the delay slot.
- **Integer condition codes:** `CCR.icc` in bits 3:0 and `CCR.xcc` in bits 7:4,
  each `N` (bit 3), `Z` (bit 2), `V` (bit 1), `C` (bit 0) (SPARC V9 Figure 9).
  The `*cc` ALU operations and `Tcc`/`Bicc`/`MOVcc` use them.
- **Other state registers:** `Y` (multiply/divide high bits), `ASI`, `CCR`,
  `TICK` (read-only in the reference model: returns the simulated `mtime`),
  `FPRS` (bit 2 `FEF` enables the FPU together with `PSTATE.PEF`; bits 1 `DU`
  and 0 `DL` are sticky dirty bits for `f32`–`f63`/`f0`–`f31`, set when an FP
  register is written and cleared by `WR %fprs`), and `FSR` (floating-point
  status register, section 2.1).
- **Privileged state:** `PSTATE`, `TL` (0..2), `PIL`, `TPC`, `TNPC`, `TSTATE`,
  `TT`, `TBA`, `CWP`, `CANSAVE`, `CANRESTORE`, `CLEANWIN`, `OTHERWIN`, `WSTATE`,
  and `%gl` (read-only model state). Reset enters the reference model with
  `PSTATE = 0x014` (`PRIV = 1`, `PEF = 1` because an FPU is present,
  big-endian data, `AG = 0`, `IE = 0`).

### PSTATE bits

| Bit | Name | Meaning in T2M |
| --- | --- | --- |
| 0 | AG | Use alternate globals when 1 |
| 1 | IE | Interrupt enable |
| 2 | PRIV | Privileged mode when 1 |
| 3 | AM | Address mask (stored; no 32-bit address masking in the model) |
| 4 | PEF | FP enable: with `FPRS.FEF = 1` allows FP instructions; set at reset and on every trap entry (FPU present) |
| 5 | RED | Reduced state: cleared at reset and normal trap entry; set by `SIR` trap entry, which vectors to `RSTVaddr + 0x80` |
| 7:6 | MM | Stored, no effect on address translation |
| 8 | TLE | Trap little-endian: copied into `CLE` on trap entry |
| 9 | CLE | Current data endianness: 1 = little-endian, 0 = big-endian |
| 11:10 | PID | Stored |

### 2.1 Floating-point unit state

- **FP registers:** 64 × 32-bit registers `f0`–`f63`. Single precision uses
  `f[n]`. Double precision uses an aligned pair `f[n]` (most significant word)
  and `f[n+1]` (least significant word), encoded in a 5-bit instruction field
  as `b4 b3 b2 b1 b5` (V9 Table 7). Quad precision uses an aligned quadruple
  `f[n]`–`f[n+3]` (`f[n]` = bits 127:96), encoded as `b4 b3 b2 0 b5`; a quad
  field with bit 1 set is misaligned and traps `fp_exception_other` with
  `ftt = 6` (`invalid_fp_register`).
- **FPRS:** bit 2 `FEF`, bit 1 `DU`, bit 0 `DL`. Reset value 0 (FPU disabled).
  `FEF = 1` and `PSTATE.PEF = 1` are both required to execute any FP
  instruction (FP op, FP load/store, `FBfcc`/`FBPfcc`, `FMOVcc`/`FMOVr`).
  `DU`/`DL` are set when an upper/lower FP register is written; `WR %fprs`
  writes all three bits (software clears the dirty bits).
- **FSR** (64 bits; layout in V9 Figure 11):

  | Bits | Field | Notes |
  | --- | --- | --- |
  | 31:30 | RD | Rounding direction: 0 nearest-even, 1 zero, 2 +∞, 3 −∞ |
  | 27:23 | TEM | Trap enable mask: bit 27 NV, 26 OF, 25 UF, 24 DZ, 23 NX |
  | 19:17 | ver | Read-only, reads 1 (registered FPU implementation) |
  | 16:14 | ftt | Trap type: 0 none, 1 IEEE_754_exception, 3 unimplemented_FPop, 6 invalid_fp_register |
  | 13 | qne | Reads 0 (no floating-point queue) |
  | 11:10 | fcc0 | Compare result: 0 equal, 1 less, 2 greater, 3 unordered |
  | 37:36, 35:34, 33:32 | fcc3, fcc2, fcc1 | Upper 32 bits of the FSR |
  | 9:5 | aexc | Accrued exception flags, same bit order as cexc |
  | 4:0 | cexc | Current exceptions: bit 4 NV, 3 OF, 2 UF, 1 DZ, 0 NX |

  Reset value `0x0000000000020000` (`ver = 1`). Reserved bits (63:38, 29:28,
  21:20, 12) and `NS` (bit 22) read 0 and ignore writes. `LDFSR`/`STFSR`
  access the lower 32 bits; `LDXFSR`/`STXFSR` access all 64 bits. `LDFSR` and
  `LDXFSR` write only the writable fields (cexc, aexc, fcc0–fcc3, TEM, RD) and
  leave `ftt` and `ver` unchanged; `STFSR`/`STXFSR` zero `ftt` after the store
  completes.

## 3. Instructions

The emulator decodes all SPARC V9 instructions in Appendix A (integer,
floating-point and privileged). Unless noted, encodings and architectural
behavior follow the corresponding entry in SPARC V9 Appendix A. Reserved
non-FPop opcodes trap with `illegal_instruction` (0x010); reserved FPop `opf`
encodings trap `fp_exception_other` with `ftt = 3` (`unimplemented_FPop`, V9
§6.3.11); FP instructions with the FPU disabled trap `fp_disabled` (0x020).

### Format 1 and 2

| Instruction | Notes |
| --- | --- |
| `CALL disp30` | A.8. `%o7 ← PC` (address of the CALL itself); target = `PC + 4 × sext(disp30)`; delay-slot branch |
| `SETHI imm22, rd` | `rd ← zero_extend(imm22 << 10)` into 64 bits |
| `Bicc`, `BPcc` | A.6/A.7. All 16 integer conditions, icc or xcc, annul bit. `Bicc`: target = `PC + 4 × sext(disp22)`; `BPcc`: target = `PC + 4 × sext(disp19)` |
| `FBfcc`, `FBPfcc` | A.4/A.5. Floating-point branches on fcc0–fcc3 (2-bit cc field) with all 16 floating-point conditions and annul bit; `FBPfcc` adds prediction and uses disp19 |
| `BPr` | A.3. Branch on integer register contents with prediction: `brz`, `brlez`, `brlz`, `brnz`, `brgz`, `brgez` (rcond in bits 28:25), 16-bit word displacement (d16hi:d16lo); reserved rcond 0 and 4 trap `illegal_instruction` |

Integer condition codes used by `Bicc`, `Tcc`, `MOVcc` (SPARC V9 Figure 9):

| cond | Mnemonic | True when | cond | Mnemonic | True when |
| --- | --- | --- | --- | --- | --- |
| 0x0 | `bn` | never (0) | 0x8 | `ba` | always |
| 0x1 | `be` | Z | 0x9 | `bne` | !Z |
| 0x2 | `ble` | Z or (N xor V) | 0xA | `bg` | !(Z or (N xor V)) |
| 0x3 | `bl` | N xor V | 0xB | `bge` | !(N xor V) |
| 0x4 | `bleu` | C or Z | 0xC | `bgu` | !(C or Z) |
| 0x5 | `bcs` | C | 0xD | `bcc` | !C |
| 0x6 | `bneg` | N | 0xE | `bpos` | !N |
| 0x7 | `bvs` | V | 0xF | `bvc` | !V |

### Format 3, op = 2 (integer ALU, system, extensions)

| Group | Instructions |
| --- | --- |
| Arithmetic/logic | `ADD`, `AND`, `OR`, `XOR`, `SUB`, `ANDN`, `ORN`, `XNOR`, `ADDC`, `SUBC`, and their `ADDCC`, `ANDCC`, `ORCC`, `XORCC`, `SUBCC`, `ANDNCC`, `ORNCC`, `XNORCC`, `ADDC CC`, `SUBC CC` forms; tagged add/sub `TADDcc`, `TSUBcc`, `TADDccTV`, `TSUBccTV` (tag overflow traps `tag_overflow`, TT 0x023) |
| Multiply/divide | `MULX` (64-bit low product), `UDIVX` (64-bit unsigned divide), `SDIVX` (64-bit signed divide), deprecated `UMUL`/`SMUL` (32-bit, high word to `Y`), `UDIV`/`SDIV` (64÷32 with `Y`, overflow sets `icc`/`xcc`), `MULScc` (multiply step), and `*CC` variants |
| Shifts | `SLL`, `SRL`, `SRA` (32-bit, low 32 result zero/sign-extended) and `SLLX`, `SRLX`, `SRAX` (64-bit); register or immediate count (A.49) |
| Misc | `POPC` (A.41), `MOVcc`, `MOVr`, `RD`/`WR` (state registers, op3 0x28/0x30), `RDPR`/`WRPR` (op3 0x2A/0x32), `JMPL` (A.24), `RETURN` (op3 0x39, A.45), `Tcc` (op3 0x3A), `SAVE`/`RESTORE` (A.46), `SAVED`/`RESTORED` (op3 0x31, A.47), `FLUSHW` (no-op), `FLUSH` (no-op, no caches), `MEMBAR`/`STBAR` (sequential model, no-op), `DONE`/`RETRY` (A.11), `ILLTRAP` (traps `illegal_instruction`), `SIR` (A.50) |
| T2M mobile | `IMPDEP1` (op3 0x36), see section 3.2; `IMPDEP2` (op3 0x37) traps `illegal_instruction` |

`WRPR` writes `rs1 xor operand` into the selected privileged register
(including `PSTATE` and `TL`). `RDPR`/`WRPR` of `TPC`/`TNPC`/`TSTATE`/`TT`
requires `TL > 0`; otherwise it traps `illegal_instruction`. `SAVE` and
`RESTORE` are allowed in user mode as in V9; in user mode `RDPR`/`WRPR`,
`SAVED`/`RESTORED` and `DONE`/`RETRY` trap `privileged_opcode` (0x011).
`SDIVX` traps `division_by_zero` (0x028) for a zero divisor; `INT64_MIN / -1`
returns `INT64_MIN` without trapping.

`SIR` (op=2, op3=0x30, rd=15, rs1=0, i=1) executes only in privileged mode:
it raises `software_initiated_reset` (TT 0x004), saves `TSTATE`/`TPC`/`TNPC`,
increments `TL`, sets `TT = 0x004`, `PSTATE = RED|PRIV|AG|PEF` with `IE = 0`,
`AM = 0`, `MM = 00`, `CLE ← TLE`, and transfers control to the RED_state
vector `(TBA & ~0x7FFF) | 0x80`. With `TL = MAXTL` the processor enters
`error_state` (the emulator halts with exit code 5). In user mode
`SIR_enable = 0` (fixed implementation choice), so `SIR` acts as a NOP.

### Format 3, op = 3 (loads, stores, atomics)

| Group | Instructions |
| --- | --- |
| Loads | `LDUW` (0x00), `LDUB` (0x01), `LDUH` (0x02), `LDSW` (0x08), `LDSB` (0x09), `LDSH` (0x0A), `LDX` (0x0B), `LDF` (0x20), `LDQF` (0x22), `LDDF` (0x23), plus every `*A` alternate-space form (op3 + 0x10): `LDUWA`, `LDUBA`, `LDUHA`, `LDSWA`, `LDSBA`, `LDSHA`, `LDXA`, `LDFA`, `LDQFA`, `LDDFA` |
| Stores | `STW` (0x04), `STB` (0x05), `STH` (0x06), `STX` (0x0E), `STF` (0x24), `STQF` (0x26), `STDF` (0x27), plus `STWA`, `STBA`, `STHA`, `STXA`, `STFA`, `STQFA`, `STDFA` |
| FP state | `LDFSR` (0x21, rd=0), `LDXFSR` (0x21, rd=1), `STFSR` (0x25, rd=0), `STXFSR` (0x25, rd=1); `rd = 2..31` traps `illegal_instruction`; alternate-space op3 0x31 and 0x35 are reserved (`illegal_instruction`) |
| Deprecated | `LDD`/`LDDA` (0x03/0x13), `STD`/`STDA` (0x07/0x17): 32-bit register pair, odd `rd` traps `illegal_instruction`, address must be 8-byte aligned (`mem_address_not_aligned` 0x034) |
| Atomics | `SWAP`/`SWAPA` (word: `rd` gets zero-extended old word, memory gets low 32 bits of `rd`), `LDSTUB`/`LDSTUBA` (byte: `rd` gets zero-extended old byte, memory gets `0xFF`), `CASA` (0x3C), `CASXA` (0x3E) |
| Other | `PREFETCH`/`PREFETCHA` decode as no-ops (no caches); `FLUSH` decode as no-op |

Addresses are `rs1 + (i ? sext(imm13) : rs2)`. Alignment is checked: 8 bytes
for `LDX`/`STX`/`CASXA`, 4 for word operations/`CASA`, 2 for halfword,
1 for byte; misalignment traps `mem_address_not_aligned` (0x034). When the
Micro-MMU is enabled (section 6), every access is translated and permission
checked, including instruction fetch and page-table reads. The model does not
interpret ASI values except two bits: bit 3 (0x08) selects little-endian data
for that access, and bit 7 (0x80) marks the access as allowed in user mode.
Conventional ASIs `0x80` and `0x88` are the primary big-endian and
little-endian spaces. Any alternate-space access in user mode with ASI bit 7 =
0 traps `privileged_action` (0x037). Plain `ld`/`st` (no `a`) ignore `ASI` and
use `PSTATE.CLE`.

Floating-point loads and stores require word alignment (`mem_address_not_aligned`,
0x034), except `LDXFSR`/`STXFSR` which require doubleword alignment. `LDDF` and
`STDF` trap `LDDF_mem_address_not_aligned` (0x035) and
`STDF_mem_address_not_aligned` (0x036) when only word-aligned; `LDQF` and
`STQF` trap 0x038/0x039 when not 16-byte aligned (implementation-dependent V9
exceptions; the trap option is implemented). With little-endian data
(`CLE = 1`) the word order of multiword accesses is reversed as required by
V9 §6.3.1.2: multiword values keep their most significant word in the first
register, so `LDDF` loads the word at `ea+4` into the even register, `LDQF`
loads the word at `ea+12` into the first register, `LDD` puts the word at
`ea+4` into the even register, and stores reverse the same way.

**CAS semantics (A.9):** `CASA [rs1] asi, rs2, rd` compares the low 32 bits of
`r[rs2]` with the memory word at `r[rs1]`. If equal, the low 32 bits of
`r[rd]` are swapped with the memory word; if not equal, memory is unchanged.
In both cases the zero-extended old memory word is written to `r[rd]`
(`CASXA` does the same with 64-bit `r[rs2]`, `r[rd]`, and memory). The
instruction behaves like a store, so the location must be writable even when
the compare fails. CAS does not modify condition codes.

### 3.1 Floating-point instructions (FPop1, FPop2)

FP instructions use `f` registers (`%f0`–`%f63`). `FPop1` (op3 0x34) and
`FPop2` (op3 0x35) are format 3 with `opf[8:0]`; format codes 1/2/3 select
single/double/quad precision. All FP instructions require `FPRS.FEF = 1` and
`PSTATE.PEF = 1`, else they trap `fp_disabled` (0x020). A completed FPop
clears `ftt`, writes `cexc`, and ORs `cexc` into `aexc`; `FMOV`, `FNEG`,
`FABS`, `FMOVcc` and `FMOVr` clear `cexc` and leave `aexc` unchanged. If
`cexc & TEM != 0`, the instruction traps `fp_exception_ieee_754` (0x021) with
`ftt = 1`, exactly one `cexc` bit set (implementation order when several
exceptions occur: NV, DZ, OF, UF, NX), and the destination registers/fcc
unchanged.

| Group | Instructions (opf) |
| --- | --- |
| Move / sign / abs | `FMOV` (0x001–0x003), `FNEG` (0x005–0x007), `FABS` (0x009–0x00B) |
| Arithmetic | `FADD` (0x041–0x043), `FSUB` (0x045–0x047), `FMUL` (0x049–0x04B), `FDIV` (0x04D–0x04F), `FSQRT` (0x029–0x02B) |
| Widening multiply | `FsMULd` (0x069), `FdMULq` (0x06E) |
| Compare (FPop2) | `FCMP` (0x051–0x053), `FCMPE` (0x055–0x057); result to fcc0–fcc3; an unordered result sets `NV` for a signalling NaN in `FCMP`, and for any NaN in `FCMPE` |
| Convert | `FsTOx`/`FdTOx`/`FqTOx` (0x081/0x082/0x083), `FxTOs`/`FxTOd`/`FxTOq` (0x084/0x088/0x08C), `FiTOs`/`FiTOd`/`FiTOq` (0x0C4/0x0C8/0x0CC), `FsTOi`/`FdTOi`/`FqTOi` (0x0D1/0x0D2/0x0D3), `FdTOs`/`FqTOs` (0x0C6/0x0C7), `FsTOd`/`FqTOd` (0x0C9/0x0CB), `FsTOq`/`FdTOq` (0x0CD/0x0CE) |
| Move on condition (FPop2) | `FMOVcc` (`opf_cc` in opf[8:6]: fcc0–fcc3, icc, xcc; `cond` in bits 17:14, bit 18 must be 0), `FMOVr` (`rcond` in opf[7:5]: z, lez, lz, nz, gz, gez; integer `rs1`) |

Semantics follow SPARC V9 (A.12–A.19, A.33–A.34, B.1–B.5, Table 8, Table 27):

- Single and double precision use IEEE 754 binary32/binary64; quad precision
  uses the software binary128 implementation in the emulator (`p = 113`, all
  four rounding directions, correct guard/round/sticky, exact conversions, and
  the integer conversion thresholds of V9 B.5).
- `FSR.RD` selects the rounding direction. `FSR.TEM.UFM` (bit 25) selects the
  V9 underflow definition: when set, any tiny result sets `UF`; when clear,
  `UF` is set only when the result is tiny and inexact.
- NaN handling follows V9 B.2: a quiet NaN operand propagates with the NaN
  transformation; a signalling NaN operand sets `NV` and returns the quieted
  NaN (rs2 wins when both are sNaN); the default NaN is sign 0 with an
  all-ones fraction. Integer conversion of a NaN or out-of-range value sets
  `NV` and returns the V9 B.5 saturated value.
- Reserved FPop opf encodings, `FMOVcc` with `opf_cc = 5 or 7`, `FMOVr` with
  `rcond = 0 or 4`, and undefined FMOVcc/FMOVr format opfs trap
  `fp_exception_other` (0x022) with `ftt = 3` (`unimplemented_FPop`). Any quad
  register operand whose 5-bit field has bit 1 set traps `fp_exception_other`
  with `ftt = 6` (`invalid_fp_register`).
- `LDFSR`/`LDXFSR`/`STFSR`/`STXFSR` are described in section 2.1.

### 3.2 T2M mobile extensions (`IMPDEP1`, op=2, op3=0x36)

With `i = 0`, bits 12:5 are the function and bits 4:0 select `rs2`:

| funct | Mnemonic | Operation |
| --- | --- | --- |
| 0x00 | `vadd.b8 rs1, rs2, rd` | 8 lanes: `rd.b[i] = rs1.b[i] + rs2.b[i]` (mod 256) |
| 0x01 | `vsub.b8 rs1, rs2, rd` | 8 lanes: wrapping subtract |
| 0x02 | `vmul.b8 rs1, rs2, rd` | 8 lanes: low 8 bits of unsigned product |
| 0x03 | `vmax.u8 rs1, rs2, rd` | 8 lanes: unsigned maximum |
| 0x04 | `vmin.u8 rs1, rs2, rd` | 8 lanes: unsigned minimum |
| 0x05 | `vadd.h4 rs1, rs2, rd` | 4 lanes of 16-bit wrapping add |
| 0x06 | `vsub.h4 rs1, rs2, rd` | 4 lanes of 16-bit wrapping subtract |
| 0x07 | `vadd.w2 rs1, rs2, rd` | 2 lanes of 32-bit wrapping add |
| 0x08 | `vsub.w2 rs1, rs2, rd` | 2 lanes of 32-bit wrapping subtract |
| 0x09 | `crc32.b rs1, rs2, rd` | `rd = {32'b0, CRC32C_step(rs1[31:0], rs2[7:0])}` |
| 0x0A | `crc32.w rs1, rs2, rd` | Four sequential byte steps over `rs2[31:0]`, least significant byte first; upper 32 bits of `rd` zero |

Lane 0 is the least significant lane. `rd` gets the full 64-bit result
(CRC instructions zero-extend the 32-bit CRC). CRC32C uses the Castagnoli
reflected polynomial `0x82F63B78`; the instructions do not add an initial
value or final XOR. Software sets the initial CRC (normally `0xFFFFFFFF`) and
applies the final XOR. With that convention CRC32C("123456789") =
`0xE3069283`.

With `i = 1`, the 13-bit immediate (bits 12:0) selects a control extension:

| imm13 | Mnemonic | Operation |
| --- | --- | --- |
| 0x100 | `wfi` | Wait for interrupt: strand sleeps until its wake condition (`mtime >= mtimecmp[strand]`); nonprivileged |
| 0x110..0x112 | `hint 0` / `hint 1` / `hint 2` | Energy/affinity hint: auto / performance / efficient; sets ASR `%hint` and is counted in statistics; nonprivileged |

Other `IMPDEP1` encodings trap `illegal_instruction`.

## 4. State and ASR registers

V9 state registers (`RD`/`WR`, op3 0x28/0x30) use the selector in bits 18:14:

| Selector | Name | Access | Notes |
| --- | --- | --- | --- |
| 0 | `%y` | RW | Multiply/divide high word |
| 2 | `%ccr` | RW | `icc` bits 3:0, `xcc` bits 7:4 |
| 3 | `%asi` | RW | Alternate address space identifier |
| 4 | `%tick` | RO | Returns simulated `mtime` |
| 5 | `%pc` | RO | Returns address of the `RD %pc` instruction |
| 6 | `%fprs` | RW | FPU state: `FEF` (bit 2) enables the FPU with `PSTATE.PEF`; `DU`/`DL` (bits 1/0) are sticky dirty bits cleared by `WR %fprs` |
| 16 | `%mmu` | RW privileged | Micro-MMU: bit 0 enable, bits 63:12 root table address (section 6) |
| 17 | `%faddr` | RO privileged | Faulting virtual address recorded by memory access/alignment faults |
| 18 | `%fstat` | RO privileged | Fault status: bit 0 valid, bit 1 write, bit 2 instruction fetch |
| 19 | `%tid` | RO privileged | Hardware strand id (0..3) |
| 20 | `%energy` | RO privileged | Modeled total energy in microjoules |
| 21 | `%hint` | RW privileged | Current hint (0 auto, 1 perf, 2 efficient); user code sets it with the nonprivileged `hint n` instruction |
| 22 | `%ksp` | RW privileged | Kernel stack pointer scratch (used by the kernel ABI) |
| 23 | `%tcb` | RW privileged | Current TCB pointer (used by the kernel ABI) |
| 24–31 | `%asr24`..`%asr31` | RW privileged | Implementation-defined scratch ASRs |

`RD`/`WR` of selectors 16–31 are privileged: in user mode they trap
`privileged_opcode` (0x011). `%tid`, `%energy`, `%faddr` and `%fstat` are
read-only: writes are ignored, and `%faddr`/`%fstat` are updated only by fault
hardware. Unlisted selectors trap `illegal_instruction`. The emulator does not add extra
V9 privilege checks to `RD`/`WR` of `%y`, `%ccr`, `%asi`, `%tick`, `%pc` or
`%fprs`; they are accessible in all modes (`%pc` and `%tick` are read-only).
The FSR is not reached through `RD`/`WR`; it is accessed by `LDFSR`/`LDXFSR`/
`STFSR`/`STXFSR` (section 2.1).

Privileged registers (`RDPR`/`WRPR`, op3 0x2A/0x32) use the selector in bits
29:25 (`RD`'s rd field) for `WRPR` and bits 18:14 for `RDPR`:

| Selector | Name | Notes |
| --- | --- | --- |
| 0–3 | `%tpc`, `%tnpc`, `%tstate`, `%tt` | Access requires `TL > 0`, else `illegal_instruction` |
| 4 | `%tick` | Returns simulated `mtime` |
| 5 | `%tba` | Trap base address |
| 6 | `%pstate` | Masked to 12 bits (0xFFF) |
| 7 | `%tl` | Trap level, 0..`MAXTL` (2); larger writes trap `illegal_instruction` |
| 8 | `%pil` | Processor interrupt level (0..15) |
| 9–14 | `%cwp`, `%cansave`, `%canrestore`, `%cleanwin`, `%otherwin`, `%wstate` | Window state; `%wstate` is masked to 6 bits (bits 2:0 `NORMAL`, bits 5:3 `OTHER`) |
| 16 | `%gl` | Read as 0 in this model |
| 31 | `%ver` | `0x0000000100000207` (V9 Figure 26): `impl = 1`, `MAXTL = 2`, `MAXWIN = 7`, mask 0, manufacturer 0 |

Selectors 15 and 17–30 trap `illegal_instruction` on access. Any `RDPR`/`WRPR`
in user mode traps `privileged_opcode` (0x011).

## 5. Traps and interrupts

Trap types implemented by T2M ISA v2.0:

| TT | Name | Raised when |
| --- | --- | --- |
| 0x004 | `software_initiated_reset` | Privileged `SIR` (section 3); vectors to RED_state `(TBA & ~0x7FFF) | 0x80`, sets `PSTATE.RED = 1`; `TL = MAXTL` halts in error_state (exit code 5) |
| 0x008 | `instruction_access_exception` | Instruction fetch misaligned, unmapped, no execute permission, bad physical address |
| 0x010 | `illegal_instruction` | Unknown/reserved (non-FPop) opcode, bad `IMPDEP1`, `IMPDEP2`, reserved BPr/MOVr rcond, odd `LDD`/`STD` rd, `LDFSR`/`LDXFSR`/`STFSR`/`STXFSR` rd = 2..31, reserved FMOVcc bit 18, `RDPR`/`WRPR` of `TPC`/`TNPC`/`TSTATE`/`TT` with `TL=0`, `TL > MAXTL`, `DONE`/`RETRY` with `TL=0` |
| 0x011 | `privileged_opcode` | Privileged instruction or privileged ASR/priv-reg access in user mode |
| 0x020 | `fp_disabled` | Any FP instruction (FPop, FP load/store, `FBfcc`/`FBPfcc`, `FMOVcc`/`FMOVr`) when `FPRS.FEF = 0` or `PSTATE.PEF = 0` |
| 0x021 | `fp_exception_ieee_754` | An FPop sets `cexc & TEM != 0`; `ftt = 1`, one `cexc` bit set, destination registers and fcc unchanged |
| 0x022 | `fp_exception_other` | Misaligned quad register field (`ftt = 6`, `invalid_fp_register`) or reserved FPop opf / `FMOVcc` `opf_cc` / `FMOVr` `rcond` (`ftt = 3`, `unimplemented_FPop`) |
| 0x023 | `tag_overflow` | `TADDccTV` / `TSUBccTV` tag overflow |
| 0x024–0x027 | `clean_window` | `SAVE` with `CANSAVE ≠ 0` and `CLEANWIN − CANRESTORE = 0`; this model raises base vector 0x024 |
| 0x028 | `division_by_zero` | `UDIVX`, `SDIVX`, `UDIV`, `SDIV` with zero divisor |
| 0x030 | `data_access_exception` | Load/store/atomic/CAS address unmapped, permission failure, bad physical address, or write to a read-only page |
| 0x034 | `mem_address_not_aligned` | Misaligned load/store/atomic/CAS address, FP load/store not word-aligned (not doubleword-aligned for `LDXFSR`/`STXFSR`), or misaligned `JMPL`/`RETURN` target |
| 0x035–0x039 | `LDDF_mem_address_not_aligned` (0x035), `STDF_mem_address_not_aligned` (0x036), `LDQF_mem_address_not_aligned` (0x038), `STQF_mem_address_not_aligned` (0x039) | Word-aligned but not doubleword-aligned `LDDF`/`STDF`; word-aligned but not 16-byte aligned `LDQF`/`STQF` (implementation-dependent V9 traps; the trap option is implemented) |
| 0x037 | `privileged_action` | User alternate-space access with ASI bit 7 = 0 |
| 0x04A | `interrupt_level_10` (timer) | `mtime >= mtimecmp[strand]` while `IE = 1` and `PIL < 10`; taken before fetching the next instruction |
| 0x080–0x0BF | `spill_n_normal` / `spill_n_other` | `SAVE` with `CANSAVE = 0`; `TT = 0x080 + (OTHERWIN ≠ 0 ? 0x20 : 0) + (selected WSTATE field << 2)` |
| 0x0C0–0x0FF | `fill_n_normal` / `fill_n_other` | `RESTORE` with `CANRESTORE = 0`, or `RETURN` needing a fill; `TT = 0x0C0 + same offset` |
| 0x100 + n | `trap_instruction` | `ta n` (n = 0..127) when its condition is true (`ta 0` is the kernel syscall trap) |

The trap table is at `TBA`; the reference model selects the vector as

```text
vector = (TBA & ~0x7FFF) | (old_TL > 0 ? 0x4000 : 0) | (TT << 5)
```

`TBA` defaults to 0. The kernel sets `TBA = 0x20000`, so `ta 0` enters at
`0x20000 + 0x100*32 = 0x22000`, the timer interrupt at `0x20000 + 0x4A*32 =
0x20940`, illegal instruction at `0x20200`, and so on.

On trap entry:

1. `TSTATE ← CCR[39:32] : ASI[31:24] : PSTATE[19:8] : CWP[4:0]` (the V9
   layout), `TPC ← PC`, `TNPC ← nPC`, `TT ← trap type`.
2. `PSTATE.AG ← 1`, `PSTATE.PRIV ← 1`, `PSTATE.IE ← 0`, `AM ← 0`,
   `PSTATE.PEF ← 1` (FPU present), `RED ← 0`; `MM`, `TLE` and `PID` are
   unchanged; `CLE ← old TLE`. A trap taken when `TL = MAXTL` does not use
   this path: the processor enters `error_state` (section 7.2 of the manual);
   the emulator halts with exit code 5.
3. `TL ← TL + 1`; `CWP` is unchanged except for window traps:
   clean_window (`0x024`): `CWP ← CWP + 1`; spill (`0x080–0x0BF`):
   `CWP ← CWP + CANSAVE + 2`; fill (`0x0C0–0x0FF`): `CWP ← CWP − 1`.
4. `PC ← vector`, `nPC ← vector + 4`.

`DONE` returns from a trap (`PC ← TNPC`, `nPC ← TNPC + 4`); `RETRY` re-executes
the trapped instruction (`PC ← TPC`, `nPC ← TNPC`). Both require `TL > 0` and
restore `PSTATE`/`CWP`/`ASI`/`CCR` from `TSTATE`, and decrement `TL`; both
trap `privileged_opcode` in user mode. The kernel uses `RETRY` after advancing `TPC`/`TNPC` past a `Tcc`.

`SIR` takes TT 0x004 and vectors to `(TBA & ~0x7FFF) | 0x80` (RED_state
vector, not the normal `TT << 5` table) with `PSTATE = RED|PRIV|AG|PEF`,
`IE = 0`, `AM = 0`, `MM = 00`, `CLE ← TLE`, `TT = 0x004`, `TL ← TL + 1`, and
the previous `TSTATE`/`TPC`/`TNPC` saved. `SIR` in user mode is a NOP
(`SIR_enable = 0`). `SIR` with `TL = MAXTL` enters `error_state`; the emulator
stops with exit code 5.

Timer interrupts are edge-free level checks: a strand with `IE = 1` takes TT
0x04A whenever `mtime >= mtimecmp[strand]` and `PIL < 10`. `wfi` sleeps the
strand until `mtime >= mtimecmp[strand]`; when it wakes with `IE = 1`, the
interrupt traps before the next instruction. A user-mode `wfi` is legal.

Not implemented: non-timer interrupts (`interrupt_level_1`–`14`,
`interrupt_vector`), `watchdog_reset`, `async_data_error`,
`corrected_ECC_error`, the floating-point deferred-trap queue (`FSR.qne` reads
0; `RDPR %fpq` traps `illegal_instruction`), and the full `RED_state` machine
(normal traps taken while `RED = 1` use the normal vector table; `error_state`
halts the emulator with exit code 5 for SIR or any trap at `TL = MAXTL`),
`FLUSHW` spill traps
(`FLUSHW` decodes as a no-op), and selection among the four clean_window
vectors 0x024–0x027 (the base vector 0x024 is always used). The model implements
the architectural spill/fill vectoring through `OTHERWIN` and `WSTATE`; the
XNU-T2M kernel does not install spill/fill/clean_window handlers.

## 6. T2M Micro-MMU

The V9 MMU is replaced by a small superpage MMU controlled by ASR `%mmu`
(selector 16). When bit 0 of `%mmu` is 0, virtual addresses are physical
addresses and no permission checks occur (bare mode, used by reset code and
bare-metal tests). When enabled:

- Root table: 1024 entries of 4 bytes at physical address `%mmu & ~0xFFF`
  (the kernel uses `0x00030000`, so `%mmu = 0x30001`).
- Virtual page: 4 MiB; `VPN = va[31:22]` (0..1023), offset = `va[21:0]`.
- PTE (little-endian 32-bit word since `CLE = 1`):

| Bit | Name | Meaning |
| --- | --- | --- |
| 0 | V | Valid |
| 1 | R | Read allowed |
| 2 | W | Write allowed |
| 3 | X | Execute allowed |
| 4 | U | User-accessible |
| 5 | — | Reserved, ignored |
| 31:22 | PFN | Physical page number |

Physical address = `{pte[31:22], va[21:0]}`. Translation reads the PTE from
physical RAM only. Virtual addresses with bits above bit 31 set, `V = 0`,
missing R/W/X permission, a user access to a page with `U = 0`, or a physical
address outside the 64 MiB RAM / 64 KiB MMIO window trap (fetch: TT 0x008;
data: TT 0x030; alignment: TT 0x034). User mode requires `U = 1` plus the
needed permission; kernel mode ignores `U`.

The kernel installs four entries:

| VPN | Virtual range | PTE | Mapping |
| --- | --- | --- | --- |
| 0 | `0x00000000`–`0x003FFFFF` | `0x0000000F` | Kernel page, RWX |
| 1 | `0x00400000`–`0x007FFFFF` | `0x0040001F` | User page, RWX + U |
| 2 | `0x00800000`–`0x00BFFFFF` | `0x00800007` | Initrd page, kernel RW |
| 64 | `0x10000000`–`0x103FFFFF` | `0x10000007` | Thingmabob MMIO page, kernel RW |

On a translation, permission, or alignment fault the model records the
virtual address in `%faddr` and the access kind in `%fstat` (bit 0 valid,
bit 1 write, bit 2 fetch); a misaligned `JMPL`/`RETURN` target records only
the valid bit. Both ASRs are read-only to software.

## 7. Writing assembly with `t2asm`

`tools/t2asm.py` is a two-pass SPARC V9-style assembler for T2M. Syntax follows
V9 conventions:

- Destination register last: `add %l0, %l1, %l2`, `add %l0, 5, %l2`,
  `subcc %l0, %l1, %g0`.
- Registers: `%g0`–`%g7`, `%o0`–`%o7`, `%l0`–`%l7`, `%i0`–`%i7`, `%r0`–`%r31`,
  `%sp` (`%o6`), `%fp` (`%i6`).
- Memory operands: `lduw [%o2 + 4], %o3`, `ldx [%o2], %l1`,
  `stx %l1, [%o2]`, `stb %o0, [%l0]`; register offsets `[%l0 + %o1]` are also
  accepted. Store syntax is `st* rs2, [address]`; load syntax is
  `ld* [address], rd`.
- Alternate-space forms take the ASI as a comma operand:
  `ldxa [%o0], 0x88, %o1`, `ldxa [%o0], %asi, %o1`,
  `stxa %o1, [%o0], 0x88`, `casa [%o0], 0x88, %rs2, %rd`.
  Synthetic big/little CAS forms exist: `cas [reg], rs2, rd` (CASA, ASI
  0x80), `casl` (ASI 0x88), `casx` (CASXA, ASI 0x80), `casxl` (ASI 0x88).
  `swap`/`swapa` and `ldstub`/`ldstuba` are synthetic forms taking
  `[address], rd` (plus optional ASI operand for the `a` forms).
- Branches: `be label`, `bl label`, `ba label` and so on, with the V9
  condition names in the table above; legacy aliases `bz`, `bnz`, `blu` (bcs)
  and `bgeu` (bcc) are accepted. Add `,a` for annul: `be,a label`. The two-
  operand form `be %icc, label` (or `%xcc`) encodes `BPcc` and accepts `,a`,
  `,pt` and `,pn` suffixes.
- Synthetic instructions follow V9 Appendix G where implemented: `nop`,
  `clr rd`, `mov src_or_imm13, rd`, `cmp rs1, reg_or_imm13`, `tst rs1`,
  `inc`/`dec rd` (and `inc n, rd`), `neg`, `not`, `retl`, `ret` (operand-less
  V9 returns), `jmp address`, `call label`, `set value32, rd`,
  `setx value64, tmp, rd`, `ta n`, `ta %icc, n`, `save`/`restore` (3
  operands or none), `wfi`, `hint n`, `membar mask`, `stbar`, `rd`/`wr`,
  `rdpr`/`wrpr`.
- `set` always expands to two instructions (`sethi %hi(value), rd` followed by
  `or rd, %lo(value), rd`) and zero-extends the 32-bit value. `setx` always
  expands to six instructions and requires a temporary register different from
  the destination. `mov`/`add`/`cmp` immediates must fit signed 13 bits; use
  `set` or `setx` for larger constants. `%hi(expr)`, `%lo(expr)`,
  `%uhi(expr)`, `%ulo(expr)` selectors are available for manual expansion.
  There is no `li`/`la` pseudo-instruction in v2.0.
- Syntax for `jmpl`: `jmpl address, rd` where `address` is a register or
  `[reg + offset]`; `jmp address` writes `%g0`; `retl` is `jmpl %o7+8, %g0`
  and `ret` is `jmpl %i7+8, %g0`.
- `RDPR`/`WRPR` operands: `rdpr %pstate, %o0`, `wrpr %o0, %g0, %tba`,
  `wrpr %g0, 0x304, %pstate`.
- Floating point: registers `%f0`–`%f63`; double operands must use an even
  register and quad operands a multiple of 4 (the assembler encodes the V9
  Table 7 field and rejects misaligned names; use `.byte` raw bytes to test
  misaligned encodings). Forms: `fmovs %f1, %f2`, `fadds %f0, %f1, %f2`,
  `fsqrtd %f0, %f2`, `fsmuld %f0, %f1, %f2`, `fcmpd %fcc0, %f0, %f2`,
  `fmovsne %fcc0, %f10, %f11`, `fmovrsz %g0, %f10, %f11`,
  `fitos %f0, %f1`, `fstoi %f0, %f1`, `fqtox %f0, %f2`,
  `fbe %fcc0, label`, `fbl label`; loads/stores `ldf [addr], %f0`,
  `lddf [addr], %f0`, `stqf %f0, [addr]`, `ldfsr [addr], %fsr`,
  `ldxfsr [addr], %fsr`, `stfsr %fsr, [addr]`, `stxfsr %fsr, [addr]`.
- Comments start with `#`, `!` or `//`.
- Directives: `.org`, `.align`, `.byte`, `.half`, `.word`, `.dword`, `.ascii`,
  `.asciz`, `.space`/`.zero`, `.equ`/`.set`, `.include`, `.entry`, `.text`,
  `.data`, `.rodata`.

**Byte order:** instruction words are always emitted big-endian, as SPARC V9
requires. Data directives (`.word`, `.dword`, strings) emit bytes in memory
order; `.word`/`.dword` numeric values are written little-endian because the
Thingmabob platform runs with `PSTATE.CLE = 1`. Use `.byte` sequences if
big-endian data is needed.

**Output formats:** raw binary by default; `-f t2x` produces a T2X1 executable
(32-byte little-endian header `T2X1`, load, entry, size, CRC32C, flags,
version `0x00010000`, reserved, followed by the payload). `--hex` writes
big-endian 32-bit words for `$readmemh`; `--hexbytes` writes one hex byte per
line from address 0 for the RTL testbench.

Example checksum sequence:

```asm
    set crc_str, %o2
    mov -1, %l1              # initial CRC 0xFFFFFFFF
    lduw [%o2], %o3          # "1234"
    crc32.w %l1, %o3, %l1
    lduw [%o2 + 4], %o3      # "5678"
    crc32.w %l1, %o3, %l1
    ldub [%o2 + 8], %o3      # "9"
    crc32.b %l1, %o3, %l1
    set 0xFFFFFFFF, %l4
    xor %l1, %l4, %l1        # 0x00000000E3069283
```

## 8. Limits relative to full SPARC V9

- **Instruction set coverage.** All SPARC V9 manual instructions are decoded
  (integer, privileged, FPU, BPr, MOVr, MULScc, TAGGED add/sub, ILLTRAP, SIR,
  LDD/STD and the deprecated 32-bit multiply/divide). VIS is a separate
  extension and is not implemented; `IMPDEP2` traps `illegal_instruction`
  (T2M uses `IMPDEP1` for its mobile extensions). Reserved FPop encodings trap
  `unimplemented_FPop`; there is no floating-point queue (`FSR.qne = 0`, no
  `%fpq`).
- **FPU implementation notes.** Single and double precision use host IEEE 754
  arithmetic with the V9 rounding modes and exception flags; quad precision is
  a software binary128 implementation. `FSR.NS` (nonstandard FP) is not
  implemented and reads 0; `FSR.ver` reads 1; traps are precise (no
  `unfinished_FPop`).
- **V9 MMU, ASIs and memory model are replaced.** The Micro-MMU uses one-level
  4 MiB pages; only primary and a small ASI subset are recognized. There are
  no MMU context/PID translation checks, no TSB/TLB, no `MCDPER`/`MAI`, and
  `MEMBAR`/`STBAR` do not add ordering beyond the sequential reference model.
  V9 MMU ASRs (context, TSB, etc.) are not implemented.
- **RED_state and error_state are simplified.** `SIR` enters RED_state and
  vectors to `RSTVaddr + 0x80`; normal traps taken while `PSTATE.RED = 1` use
  the normal vector table. Any trap when `TL = MAXTL` (including `SIR`) enters
  `error_state`, which the emulator implements as a halt with exit code 5
  instead of a reset; watchdog/XIR resets are not modeled.
- **Traps not raised:** `watchdog_reset`, `async_data_error`,
  `corrected_ECC_error`, `interrupt_vector`, and non-timer interrupt levels
  1–14.
- **Window handling** implements `SAVE`/`RESTORE`, `SAVED`/`RESTORED`, and
  spill/fill/clean_window trap types with `NWINDOWS = 8`; `FLUSHW` is a no-op
  and clean_window uses only its base vector 0x024. The XNU-T2M kernel and RTL
  keep `CWP = 0` and install no window trap handlers.
- **RTL subset:** the RTL core implements a smaller bare-metal subset (no
  traps, privilege, windows/CWP rotation, CAS/SWAP/LDSTUB, FPU or MMU). See
  [architecture.md](architecture.md) for the exact split.
