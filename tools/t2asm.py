#!/usr/bin/env python3
"""T2M assembler for the Kestrel T2M CPU (T2M ISA v2.0).

The base instruction set and encodings follow "The SPARC Architecture Manual,
Version 9" (SPARC International, 1994), the openly published SPARC V9 manual.
The T2M mobile extensions (packed SIMD, CRC32C, wfi, hint) use the SPARC V9
IMPDEP1 opcode and implementation-dependent ASRs 16..31.

Instructions are emitted big-endian (SPARC instruction fetch is always
big-endian). Data directives (.word, .dword) emit little-endian bytes because
the T2M platform runs with PSTATE.CLE = 1 (little-endian data).
"""
from __future__ import annotations

import argparse
import ast
import operator
import os
import re
import struct
import sys
from dataclasses import dataclass

# ----------------------------------------------------------------------------
# Registers and constants
# ----------------------------------------------------------------------------

REG_NUM: dict[str, int] = {}
for _i in range(8):
    REG_NUM[f"%g{_i}"] = _i
    REG_NUM[f"%o{_i}"] = 8 + _i
    REG_NUM[f"%l{_i}"] = 16 + _i
    REG_NUM[f"%i{_i}"] = 24 + _i
for _i in range(32):
    REG_NUM[f"%r{_i}"] = _i
REG_NUM["%sp"] = 14  # %o6
REG_NUM["%fp"] = 30  # %i6

# State registers for RD (selector in rs1) / WR (selector in rd).
STATE_REGS = {
    "%y": 0, "%ccr": 2, "%asi": 3, "%tick": 4, "%pc": 5, "%fprs": 6,
    "%mmu": 16, "%faddr": 17, "%fstat": 18, "%tid": 19, "%energy": 20,
    "%hint": 21, "%ksp": 22, "%tcb": 23,
}
WRITE_STATE_REGS = {k: v for k, v in STATE_REGS.items() if k not in ("%pc", "%tid", "%energy")}
for _n in range(16, 32):
    STATE_REGS.setdefault(f"%asr{_n}", _n)
    WRITE_STATE_REGS.setdefault(f"%asr{_n}", _n)

# Privileged registers for RDPR / WRPR.
PRIV_REGS = {
    "%tpc": 0, "%tnpc": 1, "%tstate": 2, "%tt": 3, "%tick": 4, "%tba": 5,
    "%pstate": 6, "%tl": 7, "%pil": 8, "%cwp": 9, "%cansave": 10,
    "%canrestore": 11, "%cleanwin": 12, "%otherwin": 13, "%wstate": 14,
    "%gl": 16, "%ver": 31,
}

CC_REGS = {"%icc": 0, "%xcc": 1}

# Condition codes (SPARC V9 Table 36).
COND = {
    "n": 0x0, "e": 0x1, "le": 0x2, "l": 0x3, "leu": 0x4, "cs": 0x5,
    "neg": 0x6, "vs": 0x7, "a": 0x8, "ne": 0x9, "g": 0xA, "ge": 0xB,
    "gu": 0xC, "cc": 0xD, "pos": 0xE, "vc": 0xF,
}
BRANCHES = {
    "bn": 0x0, "bne": 0x9, "bnz": 0x9, "be": 0x1, "bz": 0x1, "ble": 0x2,
    "bl": 0x3, "bleu": 0x4, "bcs": 0x5, "blu": 0x5, "bneg": 0x6, "bvs": 0x7,
    "ba": 0x8, "bg": 0xA, "bge": 0xB, "bgu": 0xC, "bcc": 0xD, "bgeu": 0xD,
    "bpos": 0xE, "bvc": 0xF,
}
MOVCC = {
    "mova": 0x8, "movn": 0x0, "movne": 0x9, "move": 0x1, "movg": 0xA,
    "movle": 0x2, "movge": 0xB, "movl": 0x3, "movgu": 0xC, "movleu": 0x4,
    "movcc": 0xD, "movcs": 0x5, "movpos": 0xE, "movneg": 0x6, "movvc": 0xF,
    "movvs": 0x7,
}

# Format 3 (op = 2) integer ALU op3 bases. "cc" forms add 0x10.
ALU_BASE = {
    "add": 0x00, "and": 0x01, "or": 0x02, "xor": 0x03, "sub": 0x04,
    "andn": 0x05, "orn": 0x06, "xnor": 0x07, "addc": 0x08, "subc": 0x0C,
    "umul": 0x0A, "smul": 0x0B,
}
ALU_FIXED = {"mulx": 0x09, "udivx": 0x0D, "sdivx": 0x2D, "udiv": 0x0E, "sdiv": 0x0F}
ALU_FIXED_CC = {"udivcc": 0x1E, "sdivcc": 0x1F, "umulcc": 0x1A, "smulcc": 0x1B}
SHIFTS = {
    "sll": (0x25, 0), "sllx": (0x25, 1), "srl": (0x26, 0), "srlx": (0x26, 1),
    "sra": (0x27, 0), "srax": (0x27, 1),
}

# Load/store op3 values (op = 3), base and alternate-space forms.
LOADS = {
    "lduw": 0x00, "ldub": 0x01, "lduh": 0x02, "ldsw": 0x08, "ldsb": 0x09,
    "ldsh": 0x0A, "ldx": 0x0B,
    "lduwa": 0x10, "lduba": 0x11, "lduha": 0x12, "ldswa": 0x18, "ldsba": 0x19,
    "ldsha": 0x1A, "ldxa": 0x1B,
}
STORES = {
    "stw": 0x04, "stb": 0x05, "sth": 0x06, "stx": 0x0E,
    "stwa": 0x14, "stba": 0x15, "stha": 0x16, "stxa": 0x1E,
}
CASES = {"casa": 0x3C, "casxa": 0x3E}

# T2M mobile extensions in IMPDEP1 (op = 2, op3 = 0x36).
SIMD = {
    "vadd.b8": 0x00, "vsub.b8": 0x01, "vmul.b8": 0x02, "vmax.u8": 0x03,
    "vmin.u8": 0x04, "vadd.h4": 0x05, "vsub.h4": 0x06, "vadd.w2": 0x07,
    "vsub.w2": 0x08, "crc32.b": 0x09, "crc32.w": 0x0A,
}

IGNORED_DIRECTIVES = {".text", ".data", ".rodata", ".section", ".global", ".globl"}
DATA_SIZES = {".byte": 1, ".half": 2, ".word": 4, ".dword": 8}


class AsmError(Exception):
    pass


class Unresolved(Exception):
    pass


@dataclass
class Line:
    file: str
    lineno: int
    text: str
    raw: str


@dataclass
class InstrItem:
    addr: int
    mnemonic: str
    operands: list[str]
    size: int
    words: list[int]
    file: str
    lineno: int


@dataclass
class PatchItem:
    addr: int
    size: int
    expr: str
    file: str
    lineno: int


# ----------------------------------------------------------------------------
# Text helpers and expressions
# ----------------------------------------------------------------------------

def strip_comment(text: str) -> str:
    out: list[str] = []
    in_str = False
    esc = False
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if in_str:
            out.append(ch)
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
            i += 1
            continue
        if ch in "!#":
            break
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            break
        out.append(ch)
        i += 1
    return "".join(out)


def split_operands(text: str) -> list[str]:
    text = text.strip()
    if not text:
        return []
    out: list[str] = []
    cur: list[str] = []
    depth = 0
    in_str = False
    esc = False
    for ch in text:
        if in_str:
            cur.append(ch)
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
            cur.append(ch)
            continue
        if ch in "([":
            depth += 1
            cur.append(ch)
            continue
        if ch in ")]":
            depth -= 1
            if depth < 0:
                raise AsmError("unbalanced brackets")
            cur.append(ch)
            continue
        if ch == "," and depth == 0:
            out.append("".join(cur).strip())
            cur = []
            continue
        cur.append(ch)
    if depth != 0 or in_str:
        raise AsmError("unterminated string or bracket")
    last = "".join(cur).strip()
    if last:
        out.append(last)
    elif out:
        raise AsmError("empty operand after comma")
    return out


_BINOPS = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
    ast.LShift: operator.lshift, ast.RShift: operator.rshift,
    ast.BitAnd: operator.and_, ast.BitOr: operator.or_, ast.BitXor: operator.xor,
    ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod,
}
_UNARY = {ast.UAdd: operator.pos, ast.USub: operator.neg, ast.Invert: operator.invert}


def symkey(name: str) -> str:
    if name.startswith(".") and len(name) > 1:
        return "__local_" + name[1:]
    return name


def eval_expr(expr: str, symbols: dict[str, int], dot: int = 0, dry: bool = False) -> int:
    src = expr.strip()
    if not src:
        raise AsmError("empty expression")
    src = re.sub(r"(?<![\w.$])\.([A-Za-z_][A-Za-z0-9_]*)", r"__local_\1", src)
    src = re.sub(r"(?<![\w.$])\.(?![\w.$])", "__dot__", src)

    def ev(node: ast.AST) -> int:
        if isinstance(node, ast.Expression):
            return ev(node.body)
        if isinstance(node, ast.Constant):
            if isinstance(node.value, bool) or not isinstance(node.value, int):
                raise AsmError(f"bad constant in expression: {expr!r}")
            return int(node.value)
        if isinstance(node, ast.Name):
            if node.id == "__dot__":
                return dot
            if node.id in symbols:
                return int(symbols[node.id])
            if dry:
                return 0
            raise AsmError(f"undefined symbol '{node.id}'")
        if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY:
            return _UNARY[type(node.op)](ev(node.operand))
        if isinstance(node, ast.BinOp) and type(node.op) in _BINOPS:
            return _BINOPS[type(node.op)](ev(node.left), ev(node.right))
        raise AsmError(f"unsupported expression: {expr!r}")

    try:
        tree = ast.parse(src, mode="eval")
    except SyntaxError as exc:
        raise AsmError(f"bad expression {expr!r}: {exc.msg}") from None
    return ev(tree)


def eval_operand(expr: str, symbols: dict[str, int], dot: int, dry: bool) -> int:
    """Evaluate an operand, including %hi/%lo/%uhi/%ulo constant selectors."""
    s = expr.strip()
    m = re.fullmatch(r"%(hi|lo|uhi|ulo)\((.*)\)", s, flags=re.IGNORECASE)
    if m:
        kind = m.group(1).lower()
        val = eval_expr(m.group(2), symbols, dot, dry)
        u = val & 0xFFFFFFFFFFFFFFFF
        if kind == "hi":
            return ((u & 0xFFFFFFFF) >> 10) & 0x3FFFFF
        if kind == "lo":
            return (u & 0x3FF) | (0xFFFFFC00 if False else 0)
        if kind == "uhi":
            return (u >> 42) & 0x3FFFFF
        return (u >> 32) & 0x3FF
    return eval_expr(s, symbols, dot, dry)


# ----------------------------------------------------------------------------
# Operand parsing and instruction encoding
# ----------------------------------------------------------------------------

def parse_reg(tok: str) -> int:
    t = tok.strip().lower()
    if t in REG_NUM:
        return REG_NUM[t]
    raise AsmError(f"bad register '{tok}'")


def is_reg(tok: str) -> bool:
    return tok.strip().lower() in REG_NUM


def parse_state(tok: str, table: dict[str, int], what: str) -> int:
    t = tok.strip().lower()
    if t in table:
        return table[t]
    m = re.fullmatch(r"%asr(\d+)", t)
    if m and 16 <= int(m.group(1)) <= 31:
        return int(m.group(1))
    raise AsmError(f"bad {what} register '{tok}'")


def parse_priv(tok: str) -> int:
    t = tok.strip().lower()
    if t in PRIV_REGS:
        return PRIV_REGS[t]
    raise AsmError(f"bad privileged register '{tok}'")


def parse_cc(tok: str) -> int:
    t = tok.strip().lower()
    if t in CC_REGS:
        return CC_REGS[t]
    raise AsmError(f"bad condition-code register '{tok}' (use %icc or %xcc)")


def eval_addr(addr_tok: str, symbols: dict[str, int], dot: int, dry: bool) -> tuple[int, str, int]:
    """Parse an address operand. Returns (rs1, kind, value).

    kind == 'reg': value is rs2; kind == 'imm': value is the signed byte offset.
    Accepted forms (with or without square brackets):
      reg | reg + imm | reg - imm | imm + reg | reg + reg
    """
    t = addr_tok.strip()
    m = re.fullmatch(r"\[(.*)\]", t)
    if m:
        t = m.group(1).strip()
    if not t:
        raise AsmError(f"bad address operand '{addr_tok}'")
    # Split on top-level + or - (not inside parentheses).
    depth = 0
    split_at = None
    op_ch = None
    for i, ch in enumerate(t):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif depth == 0 and ch in "+-" and i > 0:
            # Skip unary sign after '(' or start, and allow '%reg-4' or 'sym+4'.
            prev = t[:i].rstrip()
            if prev.endswith("(") or prev.endswith("+") or prev.endswith("-"):
                continue
            split_at = i
            op_ch = ch
            break
    if split_at is None:
        if is_reg(t):
            return parse_reg(t), "imm", 0
        raise AsmError(f"bad memory operand '{addr_tok}' (use a register plus offset)")
    left = t[:split_at].strip()
    right = t[split_at + 1:].strip()
    if is_reg(left):
        rs1 = parse_reg(left)
        if is_reg(right):
            if op_ch == "-":
                raise AsmError(f"cannot subtract registers in address '{addr_tok}'")
            return rs1, "reg", parse_reg(right)
        off = eval_operand(right, symbols, dot, dry)
        if op_ch == "-":
            off = -off
        return rs1, "imm", off
    if is_reg(right) and op_ch == "+":
        rs1 = parse_reg(right)
        off = eval_operand(left, symbols, dot, dry)
        return rs1, "imm", off
    raise AsmError(f"bad memory operand '{addr_tok}' (use [%reg + offset] or [%reg + %reg])")


def imm13(tok: str, symbols: dict[str, int], dot: int, dry: bool, what: str = "operand") -> int:
    v = eval_operand(tok, symbols, dot, dry)
    if dry and not (-4096 <= v <= 4095):
        return v & 0x1FFF
    if not -4096 <= v <= 4095:
        raise AsmError(f"{what} does not fit in a signed 13-bit immediate: {v}")
    return v & 0x1FFF


def fmt3(op: int, rd: int, op3: int, rs1: int, i: int, low13: int) -> int:
    return ((op & 3) << 30) | ((rd & 31) << 25) | ((op3 & 63) << 19) | \
           ((rs1 & 31) << 14) | ((i & 1) << 13) | (low13 & 0x1FFF)


def alu_word(op3: int, rs1: int, op2: str, rd: int, symbols: dict[str, int], dot: int, dry: bool) -> int:
    if is_reg(op2):
        return fmt3(2, rd, op3, rs1, 0, parse_reg(op2))
    return fmt3(2, rd, op3, rs1, 1, imm13(op2, symbols, dot, dry))


def branch_disp(target_tok: str, addr: int, bits: int, symbols: dict[str, int], dry: bool) -> int:
    target = eval_operand(target_tok, symbols, addr, dry)
    diff = target - addr
    if dry:
        return 0
    if diff % 4 != 0:
        raise AsmError(f"branch target 0x{target & 0xFFFFFFFFFFFFFFFF:x} is not word-aligned")
    words = diff // 4
    lo = -(1 << (bits - 1))
    hi = (1 << (bits - 1)) - 1
    if not lo <= words <= hi:
        raise AsmError(f"branch/call target out of range ({words} words; allowed {lo}..{hi})")
    return words & ((1 << bits) - 1)


def parse_alt_asi(tok: str, symbols: dict[str, int], dot: int, dry: bool) -> tuple[bool, int]:
    """Returns (is_asi_reg, imm_asi)."""
    if tok.strip().lower() == "%asi":
        return True, 0
    v = eval_operand(tok, symbols, dot, dry)
    if not 0 <= v <= 0xFF:
        raise AsmError(f"ASI out of range 0..255: {v}")
    return False, v


def encode_insn(mnem_raw: str, ops: list[str], addr: int, symbols: dict[str, int], dry: bool) -> list[int]:
    dot = addr
    mnem = mnem_raw.strip().lower()
    annul = False
    pred_taken = True
    if "," in mnem:
        parts = [p.strip() for p in mnem.split(",")]
        mnem = parts[0]
        for p in parts[1:]:
            if p == "a":
                annul = True
            elif p == "pt":
                pred_taken = True
            elif p == "pn":
                pred_taken = False
            else:
                raise AsmError(f"bad suffix ',{p}' on '{mnem_raw}'")

    def need(n: int, form: str) -> None:
        if len(ops) != n:
            raise AsmError(f"'{mnem_raw}' expects {n} operand(s) ({form}), got {len(ops)}")

    # ---------------- Branches ----------------
    if mnem in BRANCHES:
        cond = BRANCHES[mnem]
        if len(ops) == 2 and ops[0].strip().lower() in CC_REGS:
            cc = parse_cc(ops[0])
            disp = branch_disp(ops[1], addr, 19, symbols, dry)
            word = ((annul & 1) << 29) | (cond << 25) | (0b001 << 22) | (cc << 21) | \
                   ((1 if pred_taken else 0) << 19) | (disp & 0x7FFFF)
            return [word]
        need(1, "label  or  %icc|%xcc, label")
        disp = branch_disp(ops[0], addr, 22, symbols, dry)
        word = ((annul & 1) << 29) | (cond << 25) | (0b010 << 22) | (disp & 0x3FFFFF)
        return [word]

    # ---------------- CALL ----------------
    if mnem == "call":
        need(1, "label")
        return [(1 << 30) | branch_disp(ops[0], addr, 30, symbols, dry)]

    # ---------------- SETHI ----------------
    if mnem == "sethi":
        need(2, "%hi(value), rd")
        rd = parse_reg(ops[1])
        v = eval_operand(ops[0], symbols, dot, dry)
        if not dry and not 0 <= v <= 0x3FFFFF:
            raise AsmError(f"sethi immediate out of range 0..0x3FFFFF: {v}")
        return [((rd & 31) << 25) | (0b100 << 22) | (v & 0x3FFFFF)]

    # ---------------- ALU ----------------
    if mnem in ALU_BASE or (mnem.endswith("cc") and mnem[:-2] in ALU_BASE):
        setcc = mnem.endswith("cc") and mnem[:-2] in ALU_BASE
        base_name = mnem[:-2] if setcc else mnem
        op3 = ALU_BASE[base_name] | (0x10 if setcc else 0)
        need(3, "rs1, reg_or_imm13, rd")
        return [alu_word(op3, parse_reg(ops[0]), ops[1], parse_reg(ops[2]), symbols, dot, dry)]

    if mnem in ALU_FIXED or mnem in ALU_FIXED_CC:
        op3 = ALU_FIXED.get(mnem, ALU_FIXED_CC.get(mnem, 0))
        need(3, "rs1, reg_or_imm13, rd")
        return [alu_word(op3, parse_reg(ops[0]), ops[1], parse_reg(ops[2]), symbols, dot, dry)]

    if mnem == "popc":
        need(2, "reg_or_imm13, rd")
        rd = parse_reg(ops[1])
        if is_reg(ops[0]):
            return [fmt3(2, rd, 0x2E, 0, 0, parse_reg(ops[0]))]
        return [fmt3(2, rd, 0x2E, 0, 1, imm13(ops[0], symbols, dot, dry))]

    if mnem in SHIFTS:
        op3, x = SHIFTS[mnem]
        need(3, "rs1, count_or_reg, rd")
        rs1 = parse_reg(ops[0])
        rd = parse_reg(ops[2])
        if is_reg(ops[1]):
            rs2 = parse_reg(ops[1])
            word = ((2) << 30) | (rd << 25) | (op3 << 19) | (rs1 << 14) | (0 << 13) | (x << 12) | rs2
            return [word]
        cnt = eval_operand(ops[1], symbols, dot, dry)
        limit = 63 if x else 31
        if not dry and not 0 <= cnt <= limit:
            raise AsmError(f"shift count out of range 0..{limit}: {cnt}")
        word = ((2) << 30) | (rd << 25) | (op3 << 19) | (rs1 << 14) | (1 << 13) | (x << 12) | (cnt & 0x3F)
        return [word]

    # ---------------- MOVcc ----------------
    if mnem in MOVCC:
        need(3, "%icc|%xcc, reg_or_imm11, rd")
        cc = parse_cc(ops[0])
        cond = MOVCC[mnem]
        rd = parse_reg(ops[2])
        base = (2 << 30) | (rd << 25) | (0x2C << 19) | (1 << 18) | (cond << 14) | (cc << 12)
        if is_reg(ops[1]):
            return [base | parse_reg(ops[1])]
        v = eval_operand(ops[1], symbols, dot, dry)
        if not dry and not -1024 <= v <= 1023:
            raise AsmError(f"MOVcc immediate does not fit in signed 11 bits: {v}")
        return [base | (1 << 13) | (v & 0x7FF)]

    # ---------------- Memory: loads and stores ----------------
    if mnem in LOADS:
        alt = mnem.endswith("a") and mnem[:-1] in LOADS
        op3 = LOADS[mnem]
        if not alt:
            need(2, "[address], rd")
            rd = parse_reg(ops[1])
            rs1, kind, val = eval_addr(ops[0], symbols, dot, dry)
            if kind == "reg":
                return [fmt3(3, rd, op3, rs1, 0, val)]
            if not dry and not -4096 <= val <= 4095:
                raise AsmError(f"load offset out of range [-4096, 4095]: {val}")
            return [fmt3(3, rd, op3, rs1, 1, val & 0x1FFF)]
        need(3, "[address], %asi|imm_asi, rd")
        rd = parse_reg(ops[2])
        rs1, kind, val = eval_addr(ops[0], symbols, dot, dry)
        asi_is_reg, asi = parse_alt_asi(ops[1], symbols, dot, dry)
        if asi_is_reg:
            if kind == "reg":
                raise AsmError("alternate load with %asi needs an immediate displacement")
            if not dry and not -4096 <= val <= 4095:
                raise AsmError(f"load offset out of range [-4096, 4095]: {val}")
            return [fmt3(3, rd, op3, rs1, 1, val & 0x1FFF)]
        rs2 = val if kind == "reg" else 0
        if kind == "imm" and not dry and val != 0:
            raise AsmError("alternate load with an immediate ASI needs [reg] or [reg + reg] address")
        return [fmt3(3, rd, op3, rs1, 0, (asi << 5) | rs2)]

    if mnem in STORES:
        alt = mnem.endswith("a") and mnem[:-1] in STORES
        op3 = STORES[mnem]
        if not alt:
            need(2, "rs2, [address]")
            rd = parse_reg(ops[0])
            rs1, kind, val = eval_addr(ops[1], symbols, dot, dry)
            if kind == "reg":
                return [fmt3(3, rd, op3, rs1, 0, val)]
            if not dry and not -4096 <= val <= 4095:
                raise AsmError(f"store offset out of range [-4096, 4095]: {val}")
            return [fmt3(3, rd, op3, rs1, 1, val & 0x1FFF)]
        need(3, "rs2, [address], %asi|imm_asi")
        rd = parse_reg(ops[0])
        rs1, kind, val = eval_addr(ops[1], symbols, dot, dry)
        asi_is_reg, asi = parse_alt_asi(ops[2], symbols, dot, dry)
        if asi_is_reg:
            if kind == "reg":
                raise AsmError("alternate store with %asi needs an immediate displacement")
            if not dry and not -4096 <= val <= 4095:
                raise AsmError(f"store offset out of range [-4096, 4095]: {val}")
            return [fmt3(3, rd, op3, rs1, 1, val & 0x1FFF)]
        rs2 = val if kind == "reg" else 0
        if kind == "imm" and not dry and val != 0:
            raise AsmError("alternate store with an immediate ASI needs [reg] or [reg + reg] address")
        return [fmt3(3, rd, op3, rs1, 0, (asi << 5) | rs2)]

    # ---------------- CAS / LDSTUB / SWAP ----------------
    if mnem in CASES:
        op3 = CASES[mnem]
        need(4, "[reg], %asi|imm_asi, rs2, rd")
        rs1, kind, val = eval_addr(ops[0], symbols, dot, dry)
        if kind != "imm" or (not dry and val != 0):
            raise AsmError("CAS address must be a plain register [%reg]")
        asi_is_reg, asi = parse_alt_asi(ops[1], symbols, dot, dry)
        rs2 = parse_reg(ops[2])
        rd = parse_reg(ops[3])
        if asi_is_reg:
            return [fmt3(3, rd, op3, rs1, 1, rs2)]
        return [fmt3(3, rd, op3, rs1, 0, (asi << 5) | rs2)]

    if mnem in ("cas", "casl", "casx", "casxl"):
        need(3, "[reg], rs2, rd")
        big = mnem in ("cas", "casx")
        extended = mnem in ("casx", "casxl")
        op3 = 0x3E if extended else 0x3C
        asi = 0x80 if big else 0x88
        rs1, kind, val = eval_addr(ops[0], symbols, dot, dry)
        if kind != "imm" or (not dry and val != 0):
            raise AsmError("CAS address must be a plain register [%reg]")
        rs2 = parse_reg(ops[1])
        rd = parse_reg(ops[2])
        return [fmt3(3, rd, op3, rs1, 0, (asi << 5) | rs2)]

    if mnem in ("ldstub", "ldstuba", "swap", "swapa"):
        alt = mnem.endswith("a")
        base = mnem[:-1] if alt else mnem
        op3 = {"ldstub": 0x0D, "swap": 0x0F}[base] | (0x10 if alt else 0)
        if not alt:
            need(2, "[address], rd")
            rd = parse_reg(ops[1])
            rs1, kind, val = eval_addr(ops[0], symbols, dot, dry)
            if kind == "reg":
                return [fmt3(3, rd, op3, rs1, 0, val)]
            if not dry and not -4096 <= val <= 4095:
                raise AsmError("atomic offset out of range [-4096, 4095]")
            return [fmt3(3, rd, op3, rs1, 1, val & 0x1FFF)]
        need(3, "[address], %asi|imm_asi, rd")
        rd = parse_reg(ops[2])
        rs1, kind, val = eval_addr(ops[0], symbols, dot, dry)
        asi_is_reg, asi = parse_alt_asi(ops[1], symbols, dot, dry)
        if asi_is_reg:
            if kind == "reg":
                raise AsmError("alternate atomic with %asi needs an immediate displacement")
            if not dry and not -4096 <= val <= 4095:
                raise AsmError("atomic offset out of range [-4096, 4095]")
            return [fmt3(3, rd, op3, rs1, 1, val & 0x1FFF)]
        rs2 = val if kind == "reg" else 0
        return [fmt3(3, rd, op3, rs1, 0, (asi << 5) | rs2)]

    # ---------------- Jumps, save/restore, system ----------------
    if mnem in ("jmpl", "jmp", "retl", "ret"):
        if mnem == "retl":
            need(0, "no operands")
            return [fmt3(2, 0, 0x38, 15, 1, 8)]
        if mnem == "ret":
            need(0, "no operands")
            return [fmt3(2, 0, 0x38, 31, 1, 8)]
        if mnem == "jmp":
            need(1, "address")
            rd = 0
            addr_tok = ops[0]
        else:
            need(2, "address, rd")
            rd = parse_reg(ops[1])
            addr_tok = ops[0]
        rs1, kind, val = eval_addr(addr_tok, symbols, dot, dry)
        if kind == "reg":
            return [fmt3(2, rd, 0x38, rs1, 0, val)]
        if not dry and not -4096 <= val <= 4095:
            raise AsmError("jmpl offset out of range [-4096, 4095]")
        return [fmt3(2, rd, 0x38, rs1, 1, val & 0x1FFF)]

    if mnem == "return":
        need(1, "address")
        return [fmt3(2, 0, 0x39, *eval_jmpl_addr(ops[0], symbols, dot, dry))]

    if mnem in ("save", "restore"):
        op3 = 0x3C if mnem == "save" else 0x3D
        if not ops:
            return [fmt3(2, 0, op3, 0, 0, 0)]
        need(3, "rs1, reg_or_imm13, rd")
        return [alu_word(op3, parse_reg(ops[0]), ops[1], parse_reg(ops[2]), symbols, dot, dry)]

    if mnem == "nop":
        need(0, "no operands")
        return [0x01000000]

    if mnem == "rd":
        need(2, "%state_reg, rd")
        sel = parse_state(ops[0], STATE_REGS, "state")
        rd = parse_reg(ops[1])
        return [fmt3(2, rd, 0x28, sel, 0, 0)]

    if mnem == "wr":
        need(3, "rs1, reg_or_imm13, %state_reg")
        sel = parse_state(ops[2], WRITE_STATE_REGS, "state")
        rs1 = parse_reg(ops[0])
        if is_reg(ops[1]):
            word = (2 << 30) | (sel << 25) | (0x30 << 19) | (rs1 << 14) | parse_reg(ops[1])
        else:
            word = (2 << 30) | (sel << 25) | (0x30 << 19) | (rs1 << 14) | (1 << 13) | \
                   imm13(ops[1], symbols, dot, dry)
        return [word]

    if mnem == "rdpr":
        need(2, "%priv_reg, rd")
        sel = parse_priv(ops[0])
        rd = parse_reg(ops[1])
        return [fmt3(2, rd, 0x2A, sel, 0, 0)]

    if mnem == "wrpr":
        need(3, "rs1, reg_or_imm13, %priv_reg")
        sel = parse_priv(ops[2])
        rs1 = parse_reg(ops[0])
        if is_reg(ops[1]):
            word = (2 << 30) | (sel << 25) | (0x32 << 19) | (rs1 << 14) | parse_reg(ops[1])
        else:
            word = (2 << 30) | (sel << 25) | (0x32 << 19) | (rs1 << 14) | (1 << 13) | \
                   imm13(ops[1], symbols, dot, dry)
        return [word]

    if mnem == "ta":
        # ta  n   |   ta %icc|%xcc, n
        if len(ops) == 1:
            cc = 0
            n_tok = ops[0]
        else:
            need(2, "%icc|%xcc, trap_number")
            cc = parse_cc(ops[0])
            n_tok = ops[1]
        n = eval_operand(n_tok, symbols, dot, dry)
        if not dry and not 0 <= n <= 127:
            raise AsmError(f"trap number out of range 0..127: {n}")
        word = (2 << 30) | (0x8 << 25) | (0x3A << 19) | (1 << 13) | (cc << 12) | (n & 0x7F)
        return [word]

    if mnem == "done":
        need(0, "no operands")
        return [0x81F00000]
    if mnem == "retry":
        need(0, "no operands")
        return [0x83F00000]
    if mnem in ("saved", "restored"):
        need(0, "no operands")
        fcn = 0 if mnem == "saved" else 1
        return [(2 << 30) | (fcn << 25) | (0x31 << 19)]
    if mnem == "flushw":
        need(0, "no operands")
        return [(2 << 30) | (0x2B << 19)]
    if mnem == "flush":
        need(1, "[address] or address")
        rs1, kind, val = eval_addr(ops[0], symbols, dot, dry)
        if kind == "reg":
            return [fmt3(2, 0, 0x3B, rs1, 0, val)]
        if not dry and not -4096 <= val <= 4095:
            raise AsmError("flush offset out of range [-4096, 4095]")
        return [fmt3(2, 0, 0x3B, rs1, 1, val & 0x1FFF)]
    if mnem == "membar":
        need(1, "mask7")
        mask = eval_operand(ops[0], symbols, dot, dry)
        if not dry and not 0 <= mask <= 0x7F:
            raise AsmError("membar mask must fit in 7 bits")
        return [(2 << 30) | (0x28 << 19) | (15 << 14) | (1 << 13) | (mask & 0x7F)]
    if mnem == "stbar":
        need(0, "no operands")
        return [(2 << 30) | (0x28 << 19) | (15 << 14)]

    # ---------------- T2M mobile extensions ----------------
    if mnem in SIMD:
        need(3, "rs1, rs2, rd")
        rd = parse_reg(ops[2])
        rs1 = parse_reg(ops[0])
        rs2 = parse_reg(ops[1])
        return [fmt3(2, rd, 0x36, rs1, 0, (SIMD[mnem] << 5) | rs2)]

    if mnem == "wfi":
        need(0, "no operands")
        return [fmt3(2, 0, 0x36, 0, 1, 0x100)]

    if mnem == "hint":
        need(1, "0..2")
        n = eval_operand(ops[0], symbols, dot, dry)
        if not dry and not 0 <= n <= 2:
            raise AsmError("hint number must be 0, 1 or 2")
        return [fmt3(2, 0, 0x36, 0, 1, 0x110 + (n & 3))]

    # ---------------- Synthetic instructions ----------------
    if mnem == "mov":
        need(2, "reg_or_imm13, rd")
        rd = parse_reg(ops[1])
        if is_reg(ops[0]):
            return [fmt3(2, rd, 0x02, 0, 0, parse_reg(ops[0]))]
        return [fmt3(2, rd, 0x02, 0, 1, imm13(ops[0], symbols, dot, dry))]

    if mnem == "clr":
        need(1, "rd")
        return [fmt3(2, parse_reg(ops[0]), 0x02, 0, 0, 0)]

    if mnem == "set":
        need(2, "value32, rd")
        rd = parse_reg(ops[1])
        v = eval_operand(ops[0], symbols, dot, dry) & 0xFFFFFFFF
        if dry:
            v = 0
        hi = (v >> 10) & 0x3FFFFF
        lo = v & 0x3FF
        w1 = ((rd & 31) << 25) | (0b100 << 22) | hi
        w2 = fmt3(2, rd, 0x02, rd, 1, lo)
        return [w1, w2]

    if mnem == "setx":
        need(3, "value64, temp_reg, rd")
        tmp = parse_reg(ops[1])
        rd = parse_reg(ops[2])
        if tmp == rd:
            raise AsmError("setx needs a temporary register different from the destination")
        v = eval_operand(ops[0], symbols, dot, dry) & 0xFFFFFFFFFFFFFFFF
        if dry:
            v = 0
        uhi = (v >> 42) & 0x3FFFFF
        ulo = (v >> 32) & 0x3FF
        hi = (v >> 10) & 0x3FFFFF
        lo = v & 0x3FF
        w1 = ((tmp & 31) << 25) | (0b100 << 22) | uhi
        w2 = fmt3(2, tmp, 0x02, tmp, 1, ulo)
        w3 = fmt3(2, tmp, 0x25, tmp, 1, (1 << 12) | 32)
        w4 = ((rd & 31) << 25) | (0b100 << 22) | hi
        w5 = fmt3(2, rd, 0x02, rd, 0, tmp)
        w6 = fmt3(2, rd, 0x02, rd, 1, lo)
        return [w1, w2, w3, w4, w5, w6]

    if mnem == "neg":
        if len(ops) == 1:
            rd = parse_reg(ops[0])
            return [fmt3(2, rd, 0x04, 0, 0, rd)]
        need(2, "rs, rd")
        return [fmt3(2, parse_reg(ops[1]), 0x04, 0, 0, parse_reg(ops[0]))]

    if mnem == "not":
        if len(ops) == 1:
            rd = parse_reg(ops[0])
            return [fmt3(2, rd, 0x07, rd, 0, 0)]
        need(2, "rs, rd")
        return [fmt3(2, parse_reg(ops[1]), 0x07, parse_reg(ops[0]), 0, 0)]

    if mnem == "cmp":
        need(2, "rs1, reg_or_imm13")
        return [alu_word(0x14, parse_reg(ops[0]), ops[1], 0, symbols, dot, dry)]

    if mnem == "tst":
        need(1, "rs1")
        return [fmt3(2, 0, 0x12, parse_reg(ops[0]), 0, 0)]

    if mnem in ("inc", "dec"):
        is_inc = mnem == "inc"
        if len(ops) == 1:
            rd = parse_reg(ops[0])
            rs = imm = None
        else:
            need(2, "imm13, rd")
            rd = parse_reg(ops[1])
            rs = None
        delta = None if len(ops) == 1 else eval_operand(ops[0], symbols, dot, dry)
        if len(ops) == 1:
            delta = 1
        elif not is_inc:
            delta = -delta
        if -4096 <= delta <= 4095:
            return [fmt3(2, rd, 0x00 if is_inc else 0x04, rd, 1, delta & 0x1FFF)]
        raise AsmError(f"{mnem} immediate does not fit in 13 bits")

    raise AsmError(f"unknown mnemonic '{mnem_raw}'")


def eval_jmpl_addr(tok: str, symbols: dict[str, int], dot: int, dry: bool) -> tuple[int, int, int]:
    rs1, kind, val = eval_addr(tok, symbols, dot, dry)
    if kind == "reg":
        return rs1, 0, val
    return rs1, 1, val & 0x1FFF


def crc32c(data: bytes) -> int:
    crc = 0xFFFFFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ (0x82F63B78 if crc & 1 else 0)
    return crc ^ 0xFFFFFFFF


# ----------------------------------------------------------------------------
# Source loading / assembler passes
# ----------------------------------------------------------------------------

def expand_includes(path: str, include_dirs: list[str], stack: list[str] | None = None) -> list[Line]:
    stack = stack or []
    real = os.path.realpath(path)
    if real in stack:
        raise AsmError(f"recursive .include of {path}")
    if len(stack) > 32:
        raise AsmError(".include nesting too deep")
    if not os.path.isfile(path):
        raise AsmError(f"cannot open source file '{path}'")
    base_dir = os.path.dirname(os.path.abspath(path))
    out: list[Line] = []
    with open(path, "r", encoding="utf-8") as f:
        raw_lines = f.readlines()
    for lineno, raw in enumerate(raw_lines, 1):
        raw = raw.rstrip("\n").rstrip("\r")
        stripped = strip_comment(raw)
        m = re.fullmatch(r'\s*\.include\s+"([^"]+)"\s*', stripped, flags=re.IGNORECASE)
        if m:
            inc = m.group(1)
            cand = []
            if os.path.isabs(inc):
                cand.append(inc)
            else:
                cand.append(os.path.join(base_dir, inc))
                cand.extend(os.path.join(d, inc) for d in include_dirs)
                cand.append(inc)
            found = next((c for c in cand if os.path.isfile(c)), None)
            if not found:
                raise AsmError(f"{path}:{lineno}: include file not found: {inc}")
            out.extend(expand_includes(found, include_dirs, stack + [real]))
        else:
            out.append(Line(path, lineno, stripped, raw))
    return out


class Assembler:
    def __init__(self, include_dirs: list[str] | None = None) -> None:
        self.include_dirs = include_dirs or []
        self.symbols: dict[str, int] = {}
        self.mem: dict[int, int] = {}
        self.owner: dict[int, str] = {}
        self.instrs: list[InstrItem] = []
        self.patches: list[PatchItem] = []
        self.entry: str | None = None
        self.loc = 0
        self.max_addr = 0
        self.min_addr: int | None = None
        self._label_re = re.compile(r"^\s*([A-Za-z_.][A-Za-z0-9_.]*)\s*:\s*(.*)$")
        self._word_re = re.compile(r"^([A-Za-z][A-Za-z0-9_.,]*)\s*(.*)$")

    def err(self, line: Line, msg: str) -> AsmError:
        return AsmError(f"{line.file}:{line.lineno}: {msg}")

    def mark(self, addr: int, n: int, line: Line) -> None:
        for a in range(addr, addr + n):
            if a < 0 or a >= (1 << 32):
                raise self.err(line, f"address out of 32-bit range: 0x{a:x}")
            if a in self.owner:
                raise self.err(line, f"address 0x{a:x} already used by {self.owner[a]}")
            self.owner[a] = f"{line.file}:{line.lineno}"
            self.mem[a] = 0
        if n > 0:
            self.max_addr = max(self.max_addr, addr + n)
            self.min_addr = addr if self.min_addr is None else min(self.min_addr, addr)

    def emit_bytes(self, data: bytes, line: Line) -> None:
        self.mark(self.loc, len(data), line)
        for i, b in enumerate(data):
            self.mem[self.loc + i] = b
        self.loc += len(data)

    def define_symbol(self, name: str, value: int, line: Line) -> None:
        key = symkey(name)
        if key in self.symbols:
            raise self.err(line, f"symbol '{name}' is already defined")
        self.symbols[key] = value

    def pass1(self, lines: list[Line]) -> None:
        for line in lines:
            try:
                self._pass1_line(line)
            except AsmError as exc:
                if str(exc).startswith(line.file + ":"):
                    raise
                raise self.err(line, str(exc)) from None

    def _pass1_line(self, line: Line) -> None:
        stmt = line.text.strip()
        while True:
            m = self._label_re.match(stmt)
            if not m:
                break
            label = m.group(1)
            self.define_symbol(label, self.loc, line)
            stmt = m.group(2).strip()
        if not stmt:
            return
        if stmt.startswith("."):
            self._directive(stmt, line)
            return
        m = self._word_re.match(stmt)
        if not m:
            raise self.err(line, f"cannot parse '{stmt}'")
        mnem = m.group(1)
        ops = split_operands(m.group(2))
        words = encode_insn(mnem, ops, self.loc, self.symbols, dry=True)
        size = 4 * len(words)
        addr = self.loc
        self.mark(addr, size, line)
        self.instrs.append(InstrItem(addr, mnem, ops, size, words, line.file, line.lineno))
        self.loc += size

    def _directive(self, stmt: str, line: Line) -> None:
        m = re.match(r"^(\.[A-Za-z][A-Za-z0-9_.]*)\s*(.*)$", stmt)
        if not m:
            raise self.err(line, f"bad directive '{stmt}'")
        d = m.group(1).lower()
        rest = m.group(2).strip()
        if d == ".include":
            raise self.err(line, ".include must be on its own line")
        if d in IGNORED_DIRECTIVES:
            return
        if d == ".org":
            ops = split_operands(rest)
            if len(ops) != 1:
                raise self.err(line, ".org expects one expression")
            val = eval_expr(ops[0], self.symbols, self.loc)
            if val < 0 or val >= (1 << 32):
                raise self.err(line, f".org address out of range: {val}")
            self.loc = val
            return
        if d == ".align":
            ops = split_operands(rest)
            if len(ops) != 1:
                raise self.err(line, ".align expects a power of two")
            n = eval_expr(ops[0], self.symbols, self.loc)
            if n <= 0 or n & (n - 1):
                raise self.err(line, ".align needs a positive power of two")
            pad = (-self.loc) % n
            if pad:
                self.emit_bytes(b"\x00" * pad, line)
            return
        if d in (".space", ".zero", ".skip"):
            ops = split_operands(rest)
            if len(ops) != 1:
                raise self.err(line, f"{d} expects a byte count")
            n = eval_expr(ops[0], self.symbols, self.loc)
            if n < 0 or n > 64 * 1024 * 1024:
                raise self.err(line, f"{d} size out of range: {n}")
            if n:
                self.emit_bytes(b"\x00" * n, line)
            return
        if d in DATA_SIZES:
            size = DATA_SIZES[d]
            ops = split_operands(rest)
            if not ops:
                raise self.err(line, f"{d} expects values")
            for op in ops:
                addr = self.loc
                self.mark(addr, size, line)
                self.patches.append(PatchItem(addr, size, op, line.file, line.lineno))
                self.loc += size
            return
        if d in (".ascii", ".asciz"):
            ops = split_operands(rest)
            if not ops:
                raise self.err(line, f"{d} expects quoted strings")
            data = bytearray()
            for op in ops:
                if len(op) < 2 or op[0] != '"' or op[-1] != '"':
                    raise self.err(line, f"{d} expects quoted strings, got {op!r}")
                try:
                    val = ast.literal_eval(op)
                except Exception:
                    raise self.err(line, f"bad string literal {op}") from None
                if not isinstance(val, str):
                    raise self.err(line, f"bad string literal {op}")
                data.extend(val.encode("utf-8"))
                if d == ".asciz":
                    data.append(0)
            self.emit_bytes(bytes(data), line)
            return
        if d in (".equ", ".set"):
            ops = split_operands(rest)
            if len(ops) != 2:
                parts = rest.split(None, 1)
                if len(parts) == 2:
                    ops = [parts[0], parts[1]]
                else:
                    raise self.err(line, f"{d} expects NAME, expression")
            name = ops[0].strip()
            if not re.fullmatch(r"[A-Za-z_.][A-Za-z0-9_.]*", name):
                raise self.err(line, f"bad constant name '{name}'")
            val = eval_expr(ops[1], self.symbols, self.loc)
            self.define_symbol(name, val, line)
            return
        if d == ".entry":
            ops = split_operands(rest)
            if len(ops) != 1 or not re.fullmatch(r"[A-Za-z_.][A-Za-z0-9_.]*", ops[0]):
                raise self.err(line, ".entry expects one label")
            self.entry = ops[0]
            return
        if d in (".nop", ".p2align"):
            return
        raise self.err(line, f"unknown directive '{d}'")

    def pass2(self) -> None:
        for item in self.instrs:
            line = Line(item.file, item.lineno, "", "")
            try:
                words = encode_insn(item.mnemonic, item.operands, item.addr, self.symbols, dry=False)
            except AsmError as exc:
                msg = str(exc)
                if msg.startswith(item.file + ":"):
                    raise
                raise self.err(line, msg) from None
            if len(words) != len(item.words):
                raise self.err(line, f"internal size change for '{item.mnemonic}'")
            data = b"".join(struct.pack(">I", w & 0xFFFFFFFF) for w in words)
            for i, b in enumerate(data):
                self.mem[item.addr + i] = b
        for patch in self.patches:
            line = Line(patch.file, patch.lineno, "", "")
            try:
                val = eval_expr(patch.expr, self.symbols, patch.addr)
            except AsmError as exc:
                msg = str(exc)
                if msg.startswith(patch.file + ":"):
                    raise
                raise self.err(line, msg) from None
            bits = patch.size * 8
            lo = -(1 << (bits - 1))
            hi = (1 << bits) - 1
            if not lo <= val <= hi:
                raise self.err(line, f"data value out of range for {patch.size}-byte field: {val}")
            raw = (val & ((1 << bits) - 1)).to_bytes(patch.size, "little")
            for i, b in enumerate(raw):
                self.mem[patch.addr + i] = b

    def image_bytes(self, start: int, end: int) -> bytes:
        return bytes(self.mem.get(a, 0) for a in range(start, end))

    def resolve_entry(self, cli_entry: str | None) -> int:
        name = cli_entry or self.entry
        if not name:
            raise AsmError("T2X output needs .entry label or --entry")
        if symkey(name) in self.symbols:
            return self.symbols[symkey(name)]
        try:
            return eval_expr(name, self.symbols, 0)
        except AsmError:
            raise AsmError(f"entry symbol '{name}' is not defined") from None

    def listing(self) -> str:
        out: list[str] = []
        for it in self.instrs:
            raw = self.image_bytes(it.addr, it.addr + it.size)
            words = [struct.unpack_from(">I", raw, i)[0] for i in range(0, len(raw), 4)]
            wh = " ".join(f"{w:08x}" for w in words)
            ops = " ".join(it.operands)
            out.append(f"{it.addr:08x}: {wh:<19} {it.mnemonic:<10} {ops:<28} ! {it.file}:{it.lineno}")
        return "\n".join(out) + ("\n" if out else "")

    def build(self, src: str, fmt: str, cli_entry: str | None, hex_path: str | None) -> tuple[bytes, int]:
        lines = expand_includes(src, self.include_dirs)
        self.pass1(lines)
        if self.min_addr is None:
            raise AsmError("source emits no bytes")
        self.pass2()
        lo, hi = self.min_addr, self.max_addr
        if fmt == "raw":
            image = self.image_bytes(0, hi)
            if hex_path:
                self._write_hex(hex_path, 0, hi)
            return image, 0
        if fmt == "t2x":
            payload = self.image_bytes(lo, hi)
            entry = self.resolve_entry(cli_entry)
            header = struct.pack("<4s7I", b"T2X1", lo, entry, len(payload), crc32c(payload), 0, 0x00010000, 0)
            if hex_path:
                self._write_hex(hex_path, lo, hi)
            return header + payload, entry
        raise AsmError(f"unknown format '{fmt}'")

    def _write_hex(self, path: str, start: int, end: int) -> None:
        """Write big-endian 32-bit words for $readmemh, with @ word addresses."""
        lines: list[str] = []
        a = 0
        word_end = (end + 3) & ~3
        first = True
        while a < word_end:
            if not any((a + k) in self.owner for k in range(4)):
                nxt = a + 4
                while nxt < word_end and not any((nxt + k) in self.owner for k in range(4)):
                    nxt += 4
                a = nxt
                first = True
                continue
            if first:
                lines.append(f"@{a // 4:08x}")
                first = False
            w = int.from_bytes(self.image_bytes(a, a + 4), "big")
            lines.append(f"{w:08x}")
            a += 4
        with open(path, "w", encoding="ascii") as f:
            f.write("\n".join(lines) + ("\n" if lines else ""))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="T2M assembler (Kestrel T2M, T2M ISA v2.0, SPARC V9 base)")
    ap.add_argument("source", help="assembly source file")
    ap.add_argument("-o", "--output", default="a.bin", help="output file (default a.bin)")
    ap.add_argument("-f", "--format", choices=["raw", "t2x"], default="raw", help="output format")
    ap.add_argument("--entry", help="entry symbol for T2X (overrides .entry)")
    ap.add_argument("-I", "--include", action="append", default=[], dest="includes", help="include search directory")
    ap.add_argument("-l", "--list", dest="listing", help="write listing file")
    ap.add_argument("--hex", dest="hex_path", help="write 32-bit readmemh file")
    ap.add_argument("--hexbytes", dest="hexbytes_path", help="write byte-per-line hex from address 0")
    args = ap.parse_args(argv)

    asm = Assembler(args.includes)
    try:
        data, entry = asm.build(args.source, args.format, args.entry, args.hex_path)
    except AsmError as exc:
        print(f"t2asm: error: {exc}", file=sys.stderr)
        return 1
    if args.hexbytes_path:
        os.makedirs(os.path.dirname(os.path.abspath(args.hexbytes_path)), exist_ok=True)
        hi = asm.max_addr
        with open(args.hexbytes_path, "w", encoding="ascii") as f:
            for a in range(hi):
                f.write(f"{asm.mem.get(a, 0):02x}\n")
    os.makedirs(os.path.dirname(os.path.abspath(args.output)), exist_ok=True)
    with open(args.output, "wb") as f:
        f.write(data)
    if args.listing:
        os.makedirs(os.path.dirname(os.path.abspath(args.listing)), exist_ok=True)
        with open(args.listing, "w", encoding="utf-8") as f:
            f.write(asm.listing())
    extra = f", entry=0x{entry:x}" if args.format == "t2x" else ""
    print(f"t2asm: wrote {args.output} ({len(data)} bytes{extra})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
