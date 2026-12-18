# T2M ISA v2.0

T2M is the instruction set of the **Kestrel T2M** CPU. **T2M ISA v2.0** uses the
openly published SPARC V9 instruction encodings and semantics from *The SPARC
Architecture Manual, Version 9* (SPARC International, 1994) for its base integer
subset, and adds T2M mobile extensions in the V9 IMPDEP1 opcode and in
implementation-dependent ASRs 16–31.

It is **not** a complete SPARC V9 implementation: there is no floating point,
no VIS, no BPr/MOVr or tagged arithmetic, no V9 MMU, and no RED/error-state
machine. See section 8 for the exact omissions. Section and appendix references
below (for example Appendix A, A.9, A.49, Table 43, Figure 9, §5.2.1, §7.5.2)
point into the SPARC V9 manual.

## 1. What comes from SPARC V9 and what T2M adds

| Area | T2M ISA v2.0 |
| --- | --- |
| Instruction encodings | Standard V9 32-bit formats 1, 2 and 3; instructions are always big-endian |
| Data endianness | Controlled by `PSTATE.CLE` (bit 9) and `PSTATE.TLE` (bit 8); the Thingmabob platform runs with little-endian data (`CLE = 1`) |
| Control flow | Delayed branches and jumps (`PC`/`nPC`), annul bit, `Bicc`/`BPcc`, `CALL`, `JMPL`, `RETURN`, `Tcc`, `DONE`/`RETRY` |
| Registers | 32 integer registers per window, `%g0` hard-wired to zero, alternate globals (`PSTATE.AG`), 8 register windows with `CWP`, `CANSAVE`/`CANRESTORE`/`CLEANWIN`/`OTHERWIN`/`WSTATE`, `SAVE`/`RESTORE`/`SAVED`/`RESTORED`, spill/fill/clean_window traps |
| Integer unit | 64-bit `add/sub/and/or/xor/andn/orn/xnor`, shifts (`sll/srl/sra` and `*x`), `mulx`, `udivx`/`sdivx`, deprecated 32-bit multiply/divide, `popc`, `movcc`, `addc/subc` |
| Load/store | Word/halfword/byte signed/unsigned and extended loads/stores, alternate-space (ASI) forms, `SWAP`, `LDSTUB`, `CASA`/`CASXA` |
| System | `RD`/`WR` state registers (ASR), `RDPR`/`WRPR`, `SAVE`/`RESTORE`, `MEMBAR`/`STBAR`, trap model with `TT`/`TSTATE`/`TPC`/`TNPC`/`TBA` |
| Mobile extensions (T2M) | Packed integer SIMD and CRC32C in `IMPDEP1` (op=2, op3=0x36); `wfi` and `hint n` in `IMPDEP1` with i=1; ASRs 16–31 for the Micro-MMU and SoC (section 4) |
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
  `FPRS` (stored, no FPU).
- **Privileged state:** `PSTATE`, `TL` (0..2), `PIL`, `TPC`, `TNPC`, `TSTATE`,
  `TT`, `TBA`, `CWP`, `CANSAVE`, `CANRESTORE`, `CLEANWIN`, `OTHERWIN`, `WSTATE`,
  and `%gl` (read-only model state). Reset enters the reference model with
  `PSTATE = 0x004` (`PRIV = 1`, big-endian data, `AG = 0`, `IE = 0`).

### PSTATE bits

| Bit | Name | Meaning in T2M |
| --- | --- | --- |
| 0 | AG | Use alternate globals when 1 |
| 1 | IE | Interrupt enable |
| 2 | PRIV | Privileged mode when 1 |
| 3 | AM | Address mask (stored; no 32-bit address masking in the model) |
| 4 | PEF | FP enable (stored; any FP opcode still traps `fp_disabled`) |
| 5 | RED | Stored as 0; reduced mode is not implemented |
| 7:6 | MM | Stored, no effect on address translation |
| 8 | TLE | Trap little-endian: copied into `CLE` on trap entry |
| 9 | CLE | Current data endianness: 1 = little-endian, 0 = big-endian |
| 11:10 | PID | Stored |

## 3. Instructions

The emulator decodes the following V9 instructions. Unless noted, encodings
and architectural behavior follow the corresponding entry in SPARC V9
Appendix A. Unlisted opcodes trap with `illegal_instruction` (0x010); FP
opcodes trap with `fp_disabled` (0x020).

### Format 1 and 2

| Instruction | Notes |
| --- | --- |
| `CALL disp30` | A.8. `%o7 ← PC` (address of the CALL itself); target = `PC + 4 × sext(disp30)`; delay-slot branch |
| `SETHI imm22, rd` | `rd ← zero_extend(imm22 << 10)` into 64 bits |
| `Bicc`, `BPcc` | A.6/A.7. All 16 integer conditions, icc or xcc, annul bit. `Bicc`: target = `PC + 4 × sext(disp22)`; `BPcc`: target = `PC + 4 × sext(disp19)` |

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
| Arithmetic/logic | `ADD`, `AND`, `OR`, `XOR`, `SUB`, `ANDN`, `ORN`, `XNOR`, `ADDC`, `SUBC`, and their `ADDCC`, `ANDCC`, `ORCC`, `XORCC`, `SUBCC`, `ANDNCC`, `ORNCC`, `XNORCC`, `ADDC CC`, `SUBC CC` forms |
| Multiply/divide | `MULX` (64-bit low product), `UDIVX` (64-bit unsigned divide), `SDIVX` (64-bit signed divide), deprecated `UMUL`/`SMUL` (32-bit, high word to `Y`), `UDIV`/`SDIV` (64÷32 with `Y`, overflow sets `icc`/`xcc`), and `*CC` variants |
| Shifts | `SLL`, `SRL`, `SRA` (32-bit, low 32 result zero/sign-extended) and `SLLX`, `SRLX`, `SRAX` (64-bit); register or immediate count (A.49) |
| Misc | `POPC` (A.41), `MOVcc`, `RD`/`WR` (state registers, op3 0x28/0x30), `RDPR`/`WRPR` (op3 0x2A/0x32), `JMPL` (A.24), `RETURN` (op3 0x39, A.45), `Tcc` (op3 0x3A), `SAVE`/`RESTORE` (A.46), `SAVED`/`RESTORED` (op3 0x31, A.47), `FLUSHW` (no-op), `FLUSH` (no-op, no caches), `MEMBAR`/`STBAR` (sequential model, no-op), `DONE`/`RETRY` (A.11) |
| T2M mobile | `IMPDEP1` (op3 0x36), see section 3.1 |

`WRPR` writes `rs1 xor operand` into the selected privileged register
(including `PSTATE` and `TL`). `RDPR`/`WRPR` of `TPC`/`TNPC`/`TSTATE`/`TT`
requires `TL > 0`; otherwise it traps `illegal_instruction`. `SAVE` and
`RESTORE` are allowed in user mode as in V9; in user mode `RDPR`/`WRPR`,
`SAVED`/`RESTORED` and `DONE`/`RETRY` trap `privileged_opcode` (0x011).
`SDIVX` traps `division_by_zero` (0x028) for a zero divisor; `INT64_MIN / -1`
returns `INT64_MIN` without trapping.

### Format 3, op = 3 (loads, stores, atomics)

| Group | Instructions |
| --- | --- |
| Loads | `LDUW` (0x00), `LDUB` (0x01), `LDUH` (0x02), `LDSW` (0x08), `LDSB` (0x09), `LDSH` (0x0A), `LDX` (0x0B), plus every `*A` alternate-space form (op3 + 0x10): `LDUWA`, `LDUBA`, `LDUHA`, `LDSWA`, `LDSBA`, `LDSHA`, `LDXA` |
| Stores | `STW` (0x04), `STB` (0x05), `STH` (0x06), `STX` (0x0E), plus `STWA`, `STBA`, `STHA`, `STXA` |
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

**CAS semantics (A.9):** `CASA [rs1] asi, rs2, rd` compares the low 32 bits of
`r[rs2]` with the memory word at `r[rs1]`. If equal, the low 32 bits of
`r[rd]` are swapped with the memory word; if not equal, memory is unchanged.
In both cases the zero-extended old memory word is written to `r[rd]`
(`CASXA` does the same with 64-bit `r[rs2]`, `r[rd]`, and memory). The
instruction behaves like a store, so the location must be writable even when
the compare fails. CAS does not modify condition codes.

### 3.1 T2M mobile extensions (`IMPDEP1`, op=2, op3=0x36)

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
| 6 | `%fprs` | RW | Stored, no FPU |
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
hardware. Unlisted selectors trap `illegal_instruction`. The emulator does not add extra V9 privilege checks to
`RD`/`WR` of `%y`, `%ccr`, `%asi`, `%tick`, `%pc` or `%fprs`; they are
accessible in all modes (`%pc` and `%tick` are read-only).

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
| 0x008 | `instruction_access_exception` | Instruction fetch misaligned, unmapped, no execute permission, bad physical address |
| 0x010 | `illegal_instruction` | Unknown/reserved opcode, bad `IMPDEP1`, `RDPR`/`WRPR` of `TPC`/`TNPC`/`TSTATE`/`TT` with `TL=0`, `TL > MAXTL`, `DONE`/`RETRY` with `TL=0` |
| 0x011 | `privileged_opcode` | Privileged instruction or privileged ASR/priv-reg access in user mode |
| 0x020 | `fp_disabled` | Any floating-point opcode (no FPU exists) |
| 0x024–0x027 | `clean_window` | `SAVE` with `CANSAVE ≠ 0` and `CLEANWIN − CANRESTORE = 0`; this model raises base vector 0x024 |
| 0x028 | `division_by_zero` | `UDIVX`, `SDIVX`, `UDIV`, `SDIV` with zero divisor |
| 0x030 | `data_access_exception` | Load/store/atomic/CAS address unmapped, permission failure, bad physical address, or write to a read-only page |
| 0x034 | `mem_address_not_aligned` | Misaligned load/store/atomic/CAS address, or misaligned `JMPL`/`RETURN` target |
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
2. `PSTATE.AG ← 1`, `PSTATE.PRIV ← 1`, `PSTATE.IE ← 0`, `AM ← 0`, `PEF ← 0`,
   `RED ← 0`; `MM`, `TLE` and `PID` are unchanged; `CLE ← old TLE`.
3. `TL ← TL + 1`; `CWP` is unchanged except for window traps:
   clean_window (`0x024`): `CWP ← CWP + 1`; spill (`0x080–0x0BF`):
   `CWP ← CWP + CANSAVE + 2`; fill (`0x0C0–0x0FF`): `CWP ← CWP − 1`.
4. `PC ← vector`, `nPC ← vector + 4`.

`DONE` returns from a trap (`PC ← TNPC`, `nPC ← TNPC + 4`); `RETRY` re-executes
the trapped instruction (`PC ← TPC`, `nPC ← TNPC`). Both require `TL > 0` and
restore `PSTATE`/`CWP`/`ASI`/`CCR` from `TSTATE`, and decrement `TL`; both
trap `privileged_opcode` in user mode. The kernel uses `RETRY` after advancing `TPC`/`TNPC` past a `Tcc`.

Timer interrupts are edge-free level checks: a strand with `IE = 1` takes TT
0x04A whenever `mtime >= mtimecmp[strand]` and `PIL < 10`. `wfi` sleeps the
strand until `mtime >= mtimecmp[strand]`; when it wakes with `IE = 1`, the
interrupt traps before the next instruction. A user-mode `wfi` is legal.

Not implemented: non-timer interrupts, `watchdog_reset`, `async_data_error`,
`corrected_ECC_error`, `RED_state` and `error_state`, `FLUSHW` spill traps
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

- **No floating point or VIS.** FP registers/instructions are absent; FP
  opcodes raise `fp_disabled` (0x020). No `FPRS` floating-point state.
- **No BPr, MOVr, MULScc, TADDcc/TSUBcc, array/queue instructions, or
  `ldf`/`stf`.** These trap as illegal/fp_disabled.
- **V9 MMU, ASIs and memory model are replaced.** The Micro-MMU uses one-level
  4 MiB pages; only primary and a small ASI subset are recognized. There are
  no MMU context/PID translation checks, no TSB/TLB, no `MCDPER`/`MAI`, and
  `MEMBAR`/`STBAR` do not add ordering beyond the sequential reference model.
- **RED_state and error_state** are simplified to `PSTATE.PRIV` reset; `RED`
  always reads 0.
- **Window handling** implements `SAVE`/`RESTORE`, `SAVED`/`RESTORED`, and
  spill/fill/clean_window trap types with `NWINDOWS = 8`; `FLUSHW` is a no-op
  and clean_window uses only its base vector 0x024. The XNU-T2M kernel and RTL
  keep `CWP = 0` and install no window trap handlers.
- **RTL subset:** the RTL core implements a smaller bare-metal subset (no
  traps, privilege, windows/CWP rotation, CAS/SWAP/LDSTUB, or MMU). See
  [architecture.md](architecture.md) for the exact split.
