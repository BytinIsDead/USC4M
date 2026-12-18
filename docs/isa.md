# T2M ISA v1.0

T2M is the instruction set of the **Kestrel T2M** CPU. It is inspired by SPARC V9 and
OpenSPARC T2, but it is **not binary-compatible** with SPARC V9. The encoding, trap
model, and mobile extensions are new.

T2M keeps these SPARC / OpenSPARC T2 ideas:

- 64-bit integer registers and a 32-register general register file with `r0` hard-wired to zero.
- A link register for procedure calls.
- `sethi` for loading upper address bits.
- Trap instruction (`trap`) and architectural state registers (ASRs).
- In-order cores that hide latency with many hardware strands (OpenSPARC T2 has 8 strands
  per core; Kestrel T2M uses 4 strands per P-core and 2 per E-core).

T2M changes these things for mobile use:

| SPARC V9 / OpenSPARC T2 | T2M | Why |
| --- | --- | --- |
| Big-endian memory | Little-endian memory | Matches mobile SoCs, DMA, and device data |
| Branch delay slots | No delay slots | Saves instructions, power, and compiler complexity |
| Register windows | Flat 32-register file, hardware strands instead | Removes window fill traps and large save/restore code |
| 32-bit base instructions with SPARC encodings | New 32-bit fixed encoding, 8-bit primary opcode | Small decoder, no microcode |
| 8 cores x 8 strands on a server chip | 2 P-cores (4 strands) + 2 E-cores (2 strands) on a phone-class SoC | Energy-proportional throughput |
| Server crypto and networking focus | Packed byte/half/word SIMD, CRC32C, LR/SC atomics, `wfi`, `hint` | Camera/audio/UI work, checksums, lock-free code, idle power |

## 1. State

- 32 general registers `r0`..`r31`, each 64 bits. `r0` always reads 0. Writes to `r0` are ignored.
- `pc`, 64 bits, points to the current instruction (byte address, 4-byte aligned).
- Privilege level: 0 = user, 1 = kernel. Reset starts in kernel mode on every strand.
- Condition flags do not exist. Branches compare two registers directly.
- Each hardware strand has its own registers, `pc`, privilege state, trap registers,
  and reservation register for LR/SC.

### Register names

| Register | Alias | Role |
| --- | --- | --- |
| r0 | zero | Constant zero |
| r1 | t0 | Syscall number and return value; temporary |
| r2-r7 | t1-t6 | Temporaries |
| r8-r15 | a0-a7 | Arguments and return values |
| r16-r23 | s0-s7 | Saved registers |
| r24-r29 | s8-s13 | Saved registers |
| r30 | sp | Stack pointer |
| r31 | ra | Link register |

Kernel convention: syscall number is in `r1`; arguments are in `a0`..`a5`; `r1` receives
the return value or a negative error code.

## 2. Instruction formats

All instructions are 32 bits and aligned to 4 bytes. Memory is little-endian.

```
R-type  [31:24] op [23:19] rd [18:14] rs1 [13:9] rs2 [8:0] reserved (0)
I-type  [31:24] op [23:19] rd [18:14] rs1 [13:0] imm14
S-type  [31:24] op [23:19] rs2 [18:14] rs1 [13:0] imm14
B-type  [31:24] 0x40 [23:20] cond [19:15] rs1 [14:10] rs2 [9:0] simm10
U-type  [31:24] 0x00 [23:19] rd [18:0] imm19
J-type  [31:24] 0x41 [23:19] rd [18:0] simm19
```

- `simm10` and `simm19` are signed word offsets. The target is `pc + (offset << 2)`.
- `imm14` is sign-extended for arithmetic, load/store, and JALR offsets.
- `imm14` is zero-extended for `andi`, `ori`, `xori`, ASR indices, trap, and hint numbers.
- Immediate shifts use `imm14[5:0]`, so shift counts are 0..63.
- R-type `rs2` and destination rules are listed per opcode.

## 3. Opcodes

### Upper address

| Op | Mnemonic | Format | Operation |
| --- | --- | --- | --- |
| 0x00 | `sethi rd, imm19` | U | `rd = sign_extend_64(sign_extend_32(imm19 << 13))` |

### Integer register-register (R-type)

| Op | Mnemonic | Operation |
| --- | --- | --- |
| 0x01 | `add rd, rs1, rs2` | `rd = rs1 + rs2` |
| 0x02 | `sub rd, rs1, rs2` | `rd = rs1 - rs2` |
| 0x03 | `and rd, rs1, rs2` | `rd = rs1 & rs2` |
| 0x04 | `or rd, rs1, rs2` | `rd = rs1 | rs2` |
| 0x05 | `xor rd, rs1, rs2` | `rd = rs1 ^ rs2` |
| 0x06 | `sll rd, rs1, rs2` | `rd = rs1 << rs2[5:0]` |
| 0x07 | `srl rd, rs1, rs2` | `rd = (unsigned)rs1 >> rs2[5:0]` |
| 0x08 | `sra rd, rs1, rs2` | `rd = (signed)rs1 >> rs2[5:0]` |
| 0x09 | `slt rd, rs1, rs2` | `rd = (signed)rs1 < (signed)rs2` |
| 0x0A | `sltu rd, rs1, rs2` | `rd = (unsigned)rs1 < (unsigned)rs2` |
| 0x0B | `mul rd, rs1, rs2` | `rd = low 64 bits of rs1 * rs2` |

### Integer register-immediate (I-type)

| Op | Mnemonic | Operation |
| --- | --- | --- |
| 0x10 | `addi rd, rs1, imm14` | `rd = rs1 + sign_extend(imm14)` |
| 0x11 | `andi rd, rs1, imm14` | `rd = rs1 & zero_extend(imm14)` |
| 0x12 | `ori rd, rs1, imm14` | `rd = rs1 | zero_extend(imm14)` |
| 0x13 | `xori rd, rs1, imm14` | `rd = rs1 ^ zero_extend(imm14)` |
| 0x14 | `slti rd, rs1, imm14` | `rd = (signed)rs1 < sign_extend(imm14)` |
| 0x15 | `sltiu rd, rs1, imm14` | `rd = (unsigned)rs1 < (unsigned)sign_extend(imm14)` |
| 0x16 | `slli rd, rs1, shamt` | `rd = rs1 << (imm14 & 63)` |
| 0x17 | `srli rd, rs1, shamt` | `rd = (unsigned)rs1 >> (imm14 & 63)` |
| 0x18 | `srai rd, rs1, shamt` | `rd = (signed)rs1 >> (imm14 & 63)` |

### Loads (I-type)

Effective address: `ea = rs1 + sign_extend(imm14)`. Alignment is required (2, 4, 8 bytes).

| Op | Mnemonic | Operation |
| --- | --- | --- |
| 0x20 | `lb rd, [rs1 + imm]` | `rd = sign_extend(mem8[ea])` |
| 0x21 | `lbu rd, [rs1 + imm]` | `rd = zero_extend(mem8[ea])` |
| 0x22 | `lh rd, [rs1 + imm]` | `rd = sign_extend(mem16[ea])` |
| 0x23 | `lhu rd, [rs1 + imm]` | `rd = zero_extend(mem16[ea])` |
| 0x24 | `lw rd, [rs1 + imm]` | `rd = sign_extend(mem32[ea])` |
| 0x25 | `lwu rd, [rs1 + imm]` | `rd = zero_extend(mem32[ea])` |
| 0x26 | `ld rd, [rs1 + imm]` | `rd = mem64[ea]` |

### Stores (S-type)

Effective address: `ea = rs1 + sign_extend(imm14)`. Alignment is required.

| Op | Mnemonic | Operation |
| --- | --- | --- |
| 0x30 | `sb rs2, [rs1 + imm]` | `mem8[ea] = rs2[7:0]` |
| 0x31 | `sh rs2, [rs1 + imm]` | `mem16[ea] = rs2[15:0]` |
| 0x32 | `sw rs2, [rs1 + imm]` | `mem32[ea] = rs2[31:0]` |
| 0x33 | `sd rs2, [rs1 + imm]` | `mem64[ea] = rs2` |

### Atomics and ordering (R-type, no offset)

| Op | Mnemonic | Operation |
| --- | --- | --- |
| 0x27 | `lr.d rd, [rs1]` | Load 64 bits and set this strand's reservation to the physical address |
| 0x28 | `sc.d rd, rs2, [rs1]` | If reservation matches, store `rs2` and set `rd = 1`; else set `rd = 0`. Reservation is always cleared |
| 0x29 | `fence` | Ordering barrier; no operation in the sequential model |

### Branches and jumps

B-type opcode is 0x40. Conditions compare `rs1` and `rs2` without modifying flags.

| cond | Mnemonic | Taken when |
| --- | --- | --- |
| 0x0 | `beq rs1, rs2, target` | `rs1 == rs2` |
| 0x1 | `bne rs1, rs2, target` | `rs1 != rs2` |
| 0x2 | `blt rs1, rs2, target` | signed `rs1 < rs2` |
| 0x3 | `bge rs1, rs2, target` | signed `rs1 >= rs2` |
| 0x4 | `bltu rs1, rs2, target` | unsigned `rs1 < rs2` |
| 0x5 | `bgeu rs1, rs2, target` | unsigned `rs1 >= rs2` |
| 0x6 | `bgt rs1, rs2, target` | signed `rs1 > rs2` |
| 0x7 | `ble rs1, rs2, target` | signed `rs1 <= rs2` |
| 0x8 | `bgtu rs1, rs2, target` | unsigned `rs1 > rs2` |
| 0x9 | `bleu rs1, rs2, target` | unsigned `rs1 <= rs2` |
| 0xA | `b target` | always |

Branch range is `pc + (sign_extend_10(imm10) << 2)`: -2048 to +2044 bytes.
The branch base is the branch instruction address. There is no delay slot.

| Op | Mnemonic | Format | Operation |
| --- | --- | --- | --- |
| 0x41 | `jal rd, target` | J | `rd = pc + 4; pc = pc + (sign_extend_19(imm19) << 2)` |
| 0x42 | `jalr rd, rs1, imm14` | I | `tmp = (rs1 + sign_extend(imm14)) & ~1; rd = pc + 4; pc = tmp` |

JAL range is -1 MiB to +1 MiB - 4.

### System and power (I-type unless noted)

| Op | Mnemonic | Format | Operation |
| --- | --- | --- | --- |
| 0x50 | `rdasr rd, asr` | I | `rd = ASR[imm14]` |
| 0x51 | `wrasr rs1, asr` | I | `ASR[imm14] = rs1` (`rs1` is the value field `[18:14]`) |
| 0x52 | `trap imm14` | I | Request a synchronous trap (see section 5) |
| 0x53 | `sret` | R | Return from trap (kernel only) |
| 0x54 | `wfi` | R | Wait for interrupt; clock-gates the strand until an interrupt or wake event |
| 0x55 | `hint imm14` | I | Energy/affinity hint: 0 = auto, 1 = performance (P-core), 2 = efficient (E-core) |

For `wrasr`, the source value is encoded in the `rs1` field `[18:14]`; bits `[23:19]` are 0.

### Mobile SIMD and CRC32C (R-type)

Packed lanes wrap on overflow unless stated. Lane 0 is the least significant lane.

| Op | Mnemonic | Operation |
| --- | --- | --- |
| 0x60 | `vadd.b8 rd, rs1, rs2` | 8 lanes: `rd.b[i] = rs1.b[i] + rs2.b[i]` (mod 256) |
| 0x61 | `vsub.b8 rd, rs1, rs2` | 8 lanes: `rd.b[i] = rs1.b[i] - rs2.b[i]` (mod 256) |
| 0x62 | `vmul.b8 rd, rs1, rs2` | 8 lanes: low 8 bits of unsigned product |
| 0x63 | `vmax.u8 rd, rs1, rs2` | 8 lanes: unsigned maximum |
| 0x64 | `vmin.u8 rd, rs1, rs2` | 8 lanes: unsigned minimum |
| 0x65 | `vadd.h4 rd, rs1, rs2` | 4 lanes of 16-bit wrapping add |
| 0x66 | `vsub.h4 rd, rs1, rs2` | 4 lanes of 16-bit wrapping subtract |
| 0x67 | `vadd.w2 rd, rs1, rs2` | 2 lanes of 32-bit wrapping add |
| 0x68 | `vsub.w2 rd, rs1, rs2` | 2 lanes of 32-bit wrapping subtract |
| 0x69 | `crc32.b rd, rs1, rs2` | `rd = raw CRC32C step(rs1[31:0], byte rs2[7:0])`, upper 32 bits zero |
| 0x6A | `crc32.w rd, rs1, rs2` | Four sequential CRC32C byte steps over `rs2[31:0]`, least significant byte first |

CRC32C uses the Castagnoli reflected polynomial `0x82F63B78`. The instructions do **not**
add an initial value or a final XOR. Software sets the initial CRC (normally `0xFFFFFFFF`)
and applies the final XOR (normally `0xFFFFFFFF`). With that convention,
CRC32C("123456789") = `0xE3069283`.

## 4. ASRs (architectural state registers)

| Index | Name | Allowed in user mode | Description |
| --- | --- | --- | --- |
| 0 | `threadid` | read | `(core_id << 8) | strand_id`; read-only |
| 1 | `tvec` | kernel only | Trap vector base address; reset 0 |
| 2 | `epc` | kernel only | Saved exception program counter |
| 3 | `cause` | kernel only | Cause of the last trap (read-only) |
| 4 | `tval` | kernel only | Fault address or extra trap value (read-only) |
| 5 | `ksp` | kernel only | Kernel stack pointer loaded when a trap enters from user mode |
| 6 | `hint` | read/write | Current strand affinity hint (0 auto, 1 P-core, 2 E-core) |
| 7 | `cycle` | read | Core cycle counter, low 64 bits; read-only |
| 8 | `sstatus` | kernel only | bit 0 IE, bit 1 PIE, bit 2 PPRIV |
| 9 | `mmu` | kernel only | bit 0 enable; bits [63:12] = physical root table address |
| 10 | `usp` | kernel only | Saved user `r30` (stack pointer) |

Unlisted ASRs read as zero and ignore writes.

User-mode `rdasr` is allowed only for `threadid`, `hint`, and `cycle`.
User-mode `wrasr` is allowed only for `hint`. Other ASR accesses trap with cause 0x05.

## 5. Traps, interrupts, and privilege

Trap causes in `cause`:

| Cause | Meaning |
| --- | --- |
| 0x00 | System call (`trap 0`) |
| 0x01 | Breakpoint (`trap 1`) |
| 0x02 | Illegal instruction |
| 0x03 | Access fault: misaligned address, unmapped physical address, or bad access |
| 0x04 | Page fault: MMU translation or permission failure |
| 0x05 | Privilege violation |
| 0x10 | Timer interrupt |
| 0x11 | Inter-strand wakeup (reserved) |
| 0x20 + n | `trap n` for n >= 2 |

When a trap is taken:

1. `epc` is set to the current `pc`, except for `trap` instructions (cause 0x00, 0x01,
   0x20+n), where `epc = pc + 4`. Interrupts use the address of the interrupted instruction.
2. `cause` and `tval` are set. `tval` is the faulting virtual address for faults and
   0 for other traps.
3. If the trap came from user mode, `usp = r30` and `r30 = ksp`.
4. `sstatus.PIE = sstatus.IE`, `sstatus.PPRIV = old privilege`, `sstatus.IE = 0`.
5. Privilege becomes kernel (1), and `pc = tvec`.
6. The strand's LR/SC reservation is cleared.

`sret` does the reverse: `pc = epc`; privilege = `sstatus.PPRIV`; `IE = sstatus.PIE`;
`PPRIV = 0`; `PIE = 0`; and if the new privilege is user, `r30 = usp`.
`sret` is legal only in kernel mode.

Timer interrupts are taken at instruction boundaries when `sstatus.IE = 1` and the
strand's timer compare register has expired. An interrupt sets cause 0x10 and clears
IE. `wfi` wakes when an interrupt is pending; if IE = 1 the interrupt traps before the
next instruction executes, otherwise execution continues at the next instruction.

A user-mode `wfi` executes normally. This lets an idle user task sleep in hardware
instead of spinning.

## 6. T2M Micro-MMU

The MMU is optional and controlled by ASR `mmu`. When bit 0 is 0, virtual addresses are
physical addresses and no permission checks occur (bare mode, used by boot code and
bare-metal tests).

When enabled, virtual memory uses one-level 4 MiB "superpages":

- 32-bit virtual address: VPN = `va[31:22]` (0..1023), offset = `va[21:0]`.
- Root table: 1024 entries of 4 bytes, at physical address `mmu & ~0xFFF`.
- Physical address: `{pte[31:22], va[21:0]}`.
- Virtual addresses with bits above bit 31 set fault. Entry fetch from physical RAM only.

PTE bits:

| Bit | Name | Meaning |
| --- | --- | --- |
| 0 | V | Valid |
| 1 | R | Read allowed |
| 2 | W | Write allowed |
| 3 | X | Execute allowed |
| 4 | U | User-accessible |

Bits [31:22] hold the physical page number. Other bits are reserved and must be zero.

Rules:

- If `V = 0`, accessing the page causes a page fault (cause 0x04), with `tval = va`.
- User mode requires `U = 1` plus the needed R/W/X permission.
- Kernel mode requires the needed R/W/X permission and ignores `U`.
- The physical page must be a valid RAM page or a valid device page, else access fault (0x03).
- Bypassing the MMU for instruction/table reads is never allowed; all fetches and data
  accesses are translated when enabled.

The kernel maps:
- `0x00000000`-`0x003FFFFF` (4 MiB): kernel, RWX.
- `0x00400000`-`0x007FFFFF` (4 MiB): user, RWX + U.
- `0x00800000`-`0x00BFFFFF` (4 MiB): initrd, kernel RW.
- `0x10000000`-`0x103FFFFF` (4 MiB): Thingmabob devices, kernel RW.

## 7. Writing assembly

`tools/t2asm.py` assembles T2M assembly. The syntax is `mnemonic dst, src1, src2`,
`label:` and `[base + imm]` memory operands. Comments start with `#` or `//`.

Pseudo-instructions:

| Pseudo | Expansion |
| --- | --- |
| `li rd, value` / `la rd, symbol` | 4 bytes (`addi rd, zero, value`) if it fits signed 14 bits; 8 bytes (`sethi` + `ori`) if it fits signed 32 bits; otherwise 36 bytes (9 instructions): `ori` for the low 12 bits, then four × (`slli rd, rd, 13`; `ori rd, rd, 13-bit chunk`) |
| `mov rd, rs` | `addi rd, rs, 0` |
| `nop` | `addi r0, r0, 0` |
| `neg rd, rs` | `sub rd, r0, rs` |
| `not rd, rs` | `sub rd, r0, rs; addi rd, rd, -1` |
| `ret` | `jalr r0, ra, 0` |
| `jr rs` | `jalr r0, rs, 0` |
| `call target` | `jal ra, target` |
| `j target` | `jal r0, target` |
| `beqz rs, target` | `beq rs, zero, target` |
| `bnez rs, target` | `bne rs, zero, target` |
| `blez rs, target` | `ble rs, zero, target` |
| `bgez rs, target` | `bge rs, zero, target` |
| `syscall` | `trap 0` |
| `break` | `trap 1` |
| `rdcycle rd` | `rdasr rd, cycle` |

Directives: `.org`, `.align`, `.byte`, `.half`, `.word`, `.dword`, `.ascii`, `.asciz`,
`.space` / `.zero`, `.equ` / `.set`, `.include`, `.entry`, `.text`, `.data`, `.rodata`.

`li` and `la` accept values from `-2^63` through `2^64 - 1`. The assembler picks the
shortest of three expansions:

- **4 bytes:** `addi rd, zero, value` when the value fits signed 14 bits.
- **8 bytes:** `sethi` + `ori` when the value fits signed 32 bits.
- **36 bytes (9 instructions):** for any other 64-bit value. The destination register
  holds the low 12 bits with `ori rd, zero, bits[11:0]`, then four times
  `slli rd, rd, 13` followed by `ori rd, rd, next 13-bit chunk`. Only `rd` is used as
  scratch; no temporary register is needed. Negative values are encoded in two's
  complement across the 64-bit result.

Example: `li a0, 0x123456789ABCDEF0` expands to the 36-byte form, while
`li t0, SYS_write` uses a single 4-byte instruction. If a symbol value is not known
in the first pass (a forward reference), `li`/`la` reserve the 8-byte form; define
constants with `.equ` before use or place the label before the instruction when a
larger address range is expected.

The assembler emits raw binaries by default. With `-f t2x` it wraps the image in a T2X
executable: a 32-byte header (magic `T2X1`, load address, entry, size, CRC32C checksum,
flags, version, reserved), followed by the payload from the lowest emitted address.
