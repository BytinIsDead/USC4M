#!/usr/bin/env python3
"""T2M assembler for the Kestrel T2M ISA (v1.0).

Assembles T2M assembly into raw binaries, T2X executables, listings and hex files.
The ISA is documented in docs/isa.md.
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
from typing import Any

REG_ALIASES = {
    "zero": 0, "ra": 31, "sp": 30,
    "t0": 1, "t1": 2, "t2": 3, "t3": 4, "t4": 5, "t5": 6, "t6": 7,
    "a0": 8, "a1": 9, "a2": 10, "a3": 11, "a4": 12, "a5": 13, "a6": 14, "a7": 15,
    "s0": 16, "s1": 17, "s2": 18, "s3": 19, "s4": 20, "s5": 21, "s6": 22, "s7": 23,
    "s8": 24, "s9": 25, "s10": 26, "s11": 27, "s12": 28, "s13": 29,
}
for _i in range(32):
    REG_ALIASES[f"r{_i}"] = _i

ASR_ALIASES = {
    "threadid": 0, "tvec": 1, "epc": 2, "cause": 3, "tval": 4, "ksp": 5,
    "hint": 6, "cycle": 7, "sstatus": 8, "mmu": 9, "usp": 10,
}

R_OPS = {
    "add": 0x01, "sub": 0x02, "and": 0x03, "or": 0x04, "xor": 0x05,
    "sll": 0x06, "srl": 0x07, "sra": 0x08, "slt": 0x09, "sltu": 0x0A, "mul": 0x0B,
}
I_OPS = {
    "addi": 0x10, "andi": 0x11, "ori": 0x12, "xori": 0x13,
    "slti": 0x14, "sltiu": 0x15, "slli": 0x16, "srli": 0x17, "srai": 0x18,
}
LOAD_OPS = {"lb": 0x20, "lbu": 0x21, "lh": 0x22, "lhu": 0x23, "lw": 0x24, "lwu": 0x25, "ld": 0x26}
STORE_OPS = {"sb": 0x30, "sh": 0x31, "sw": 0x32, "sd": 0x33}
SIMD_OPS = {
    "vadd.b8": 0x60, "vsub.b8": 0x61, "vmul.b8": 0x62, "vmax.u8": 0x63, "vmin.u8": 0x64,
    "vadd.h4": 0x65, "vsub.h4": 0x66, "vadd.w2": 0x67, "vsub.w2": 0x68,
    "crc32.b": 0x69, "crc32.w": 0x6A,
}
BRANCH_OPS = {
    "beq": 0x0, "bne": 0x1, "blt": 0x2, "bge": 0x3, "bltu": 0x4, "bgeu": 0x5,
    "bgt": 0x6, "ble": 0x7, "bgtu": 0x8, "bleu": 0x9,
}
ZERO_OPS = {"fence": 0x29, "sret": 0x53, "wfi": 0x54}
PSEUDO_FIXED = {
    "mov", "nop", "neg", "not", "ret", "jr", "call", "j", "beqz", "bnez", "blez", "bgez",
    "syscall", "break", "rdcycle",
}
ALL_MNEMONICS = (
    set(R_OPS) | set(I_OPS) | set(LOAD_OPS) | set(STORE_OPS) | set(SIMD_OPS)
    | set(BRANCH_OPS) | set(PSEUDO_FIXED)
    | {"sethi", "b", "jal", "jalr", "rdasr", "wrasr", "trap", "hint", "sret", "wfi",
       "fence", "lr.d", "sc.d", "li", "la"}
)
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
    file: str
    lineno: int
    raw: str


@dataclass
class PatchItem:
    addr: int
    size: int
    expr: str
    file: str
    lineno: int


def strip_comment(text: str) -> str:
    out: list[str] = []
    in_str = False
    esc = False
    i = 0
    while i < len(text):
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
        if ch == "#":
            break
        if ch == "/" and i + 1 < len(text) and text[i + 1] == "/":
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
}
_UNARY = {ast.UAdd: operator.pos, ast.USub: operator.neg, ast.Invert: operator.invert}


def symkey(name: str) -> str:
    """Map dot-prefixed local symbols such as .Lloop to Python-safe names."""
    if name.startswith(".") and len(name) > 1:
        return "__local_" + name[1:]
    return name


def eval_expr(expr: str, symbols: dict[str, int], dot: int = 0, allow_missing: bool = False) -> int:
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
            if allow_missing:
                raise Unresolved(node.id)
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


def try_eval(expr: str, symbols: dict[str, int], dot: int) -> int | None:
    try:
        return eval_expr(expr, symbols, dot, allow_missing=True)
    except Unresolved:
        return None
    except AsmError:
        return None


def parse_reg(tok: str) -> int:
    t = tok.strip().lower()
    if t in REG_ALIASES:
        return REG_ALIASES[t]
    raise AsmError(f"bad register '{tok}'")


def parse_asr(tok: str, symbols: dict[str, int], dot: int) -> int:
    t = tok.strip()
    if t.lower() in ASR_ALIASES:
        return ASR_ALIASES[t.lower()]
    val = eval_expr(t, symbols, dot)
    if not 0 <= val <= 0x3FFF:
        raise AsmError(f"ASR index out of range: {val}")
    return val


def parse_mem(tok: str, symbols: dict[str, int], dot: int) -> tuple[int, int]:
    t = tok.strip()
    m = re.fullmatch(r"\[(.*)\]", t)
    if m:
        inner = m.group(1).strip()
        # [rs1] | [rs1 + expr] | [rs1 - expr]
        mm = re.fullmatch(r"([A-Za-z0-9_]+)\s*(?:([+-])\s*(.+))?", inner)
        if not mm:
            raise AsmError(f"bad memory operand '{tok}' (use [rs1 + imm])")
        base = parse_reg(mm.group(1))
        if mm.group(3) is None:
            return base, 0
        val = eval_expr(mm.group(3), symbols, dot)
        if mm.group(2) == "-":
            val = -val
        return base, val
    # imm(rs1)
    mm = re.fullmatch(r"(.*?)\(([A-Za-z0-9_]+)\)", t)
    if mm:
        base = parse_reg(mm.group(2))
        imm_s = mm.group(1).strip()
        val = eval_expr(imm_s, symbols, dot) if imm_s else 0
        return base, val
    raise AsmError(f"bad memory operand '{tok}' (use [rs1 + imm])")


def enc_r(op: int, rd: int, rs1: int, rs2: int) -> int:
    return (op << 24) | ((rd & 31) << 19) | ((rs1 & 31) << 14) | ((rs2 & 31) << 9)


def enc_i(op: int, rd: int, rs1: int, imm: int) -> int:
    return (op << 24) | ((rd & 31) << 19) | ((rs1 & 31) << 14) | (imm & 0x3FFF)


def enc_s(op: int, rs2: int, rs1: int, imm: int) -> int:
    return (op << 24) | ((rs2 & 31) << 19) | ((rs1 & 31) << 14) | (imm & 0x3FFF)


def enc_b(cond: int, rs1: int, rs2: int, off_words: int) -> int:
    return (0x40 << 24) | ((cond & 15) << 20) | ((rs1 & 31) << 15) | ((rs2 & 31) << 10) | (off_words & 0x3FF)


def enc_j(op: int, rd: int, off_words: int) -> int:
    return (op << 24) | ((rd & 31) << 19) | (off_words & 0x7FFFF)


def li_size(operands: list[str], symbols: dict[str, int], loc: int) -> int:
    if len(operands) != 2:
        raise AsmError("li/la expects 2 operands: rd, value")
    parse_reg(operands[0])
    val = try_eval(operands[1], symbols, loc)
    if val is not None:
        if -8192 <= val <= 8191:
            return 4
        if -(1 << 31) <= val <= (1 << 31) - 1:
            return 8
        return 36
    return 8


def plan_size(mnem: str, operands: list[str], symbols: dict[str, int], loc: int) -> int:
    if mnem in ("li", "la"):
        return li_size(operands, symbols, loc)
    if mnem == "not":
        return 8
    return 4


def encode_instruction(mnem: str, ops: list[str], addr: int, symbols: dict[str, int], item_size: int) -> bytes:
    dot = addr

    def need(n: int, form: str) -> None:
        if len(ops) != n:
            raise AsmError(f"'{mnem}' expects {n} operand(s) ({form}), got {len(ops)}")

    def imm_signed(tok: str, lo: int, hi: int, what: str = "immediate") -> int:
        v = eval_expr(tok, symbols, dot)
        if not lo <= v <= hi:
            raise AsmError(f"{what} out of range [{lo}, {hi}]: {v}")
        return v

    def branch_target(tok: str, bits: int) -> int:
        target = eval_expr(tok, symbols, dot)
        diff = target - addr
        if diff % 4 != 0:
            raise AsmError(f"branch target 0x{target & 0xFFFFFFFFFFFFFFFF:x} is not word-aligned")
        words = diff // 4
        lo = -(1 << (bits - 1))
        hi = (1 << (bits - 1)) - 1
        if not lo <= words <= hi:
            raise AsmError(f"branch target out of range ({words} words; allowed {lo}..{hi})")
        return words

    words: list[int] = []
    if mnem in R_OPS:
        need(3, "rd, rs1, rs2")
        words.append(enc_r(R_OPS[mnem], parse_reg(ops[0]), parse_reg(ops[1]), parse_reg(ops[2])))
    elif mnem in SIMD_OPS:
        need(3, "rd, rs1, rs2")
        words.append(enc_r(SIMD_OPS[mnem], parse_reg(ops[0]), parse_reg(ops[1]), parse_reg(ops[2])))
    elif mnem in I_OPS:
        need(3, "rd, rs1, imm")
        rd = parse_reg(ops[0])
        rs1 = parse_reg(ops[1])
        if mnem in ("slli", "srli", "srai"):
            imm = imm_signed(ops[2], 0, 63, "shift count")
        elif mnem in ("andi", "ori", "xori"):
            imm = imm_signed(ops[2], 0, 0x3FFF, "logical immediate")
        else:
            imm = imm_signed(ops[2], -8192, 8191)
        words.append(enc_i(I_OPS[mnem], rd, rs1, imm))
    elif mnem in LOAD_OPS:
        need(2, "rd, [rs1 + imm]")
        base, imm = parse_mem(ops[1], symbols, dot)
        if not -8192 <= imm <= 8191:
            raise AsmError(f"load offset out of range [-8192, 8191]: {imm}")
        words.append(enc_i(LOAD_OPS[mnem], parse_reg(ops[0]), base, imm))
    elif mnem in STORE_OPS:
        need(2, "rs2, [rs1 + imm]")
        base, imm = parse_mem(ops[1], symbols, dot)
        if not -8192 <= imm <= 8191:
            raise AsmError(f"store offset out of range [-8192, 8191]: {imm}")
        words.append(enc_s(STORE_OPS[mnem], parse_reg(ops[0]), base, imm))
    elif mnem == "lr.d":
        need(2, "rd, [rs1]")
        base, imm = parse_mem(ops[1], symbols, dot)
        if imm != 0:
            raise AsmError("lr.d does not take an offset")
        words.append(enc_r(0x27, parse_reg(ops[0]), base, 0))
    elif mnem == "sc.d":
        need(3, "rd, rs2, [rs1]")
        base, imm = parse_mem(ops[2], symbols, dot)
        if imm != 0:
            raise AsmError("sc.d does not take an offset")
        words.append(enc_r(0x28, parse_reg(ops[0]), base, parse_reg(ops[1])))
    elif mnem in BRANCH_OPS:
        need(3, "rs1, rs2, target")
        words.append(enc_b(BRANCH_OPS[mnem], parse_reg(ops[0]), parse_reg(ops[1]), branch_target(ops[2], 10)))
    elif mnem == "b":
        need(1, "target")
        words.append(enc_b(0xA, 0, 0, branch_target(ops[0], 10)))
    elif mnem == "jal":
        need(2, "rd, target")
        words.append(enc_j(0x41, parse_reg(ops[0]), branch_target(ops[1], 19)))
    elif mnem == "jalr":
        need(3, "rd, rs1, imm")
        imm = imm_signed(ops[2], -8192, 8191)
        words.append(enc_i(0x42, parse_reg(ops[0]), parse_reg(ops[1]), imm))
    elif mnem == "sethi":
        need(2, "rd, imm19")
        imm = imm_signed(ops[1], 0, 0x7FFFF, "sethi immediate")
        words.append((0x00 << 24) | (parse_reg(ops[0]) << 19) | imm)
    elif mnem == "rdasr":
        need(2, "rd, asr")
        words.append(enc_i(0x50, parse_reg(ops[0]), 0, parse_asr(ops[1], symbols, dot)))
    elif mnem == "wrasr":
        need(2, "rs1, asr")
        asr = parse_asr(ops[1], symbols, dot)
        words.append((0x51 << 24) | (parse_reg(ops[0]) << 14) | asr)
    elif mnem == "trap":
        need(1, "imm14")
        words.append(enc_i(0x52, 0, 0, imm_signed(ops[0], 0, 0x3FFF, "trap number")))
    elif mnem == "hint":
        need(1, "imm14")
        words.append(enc_i(0x55, 0, 0, imm_signed(ops[0], 0, 0x3FFF, "hint number")))
    elif mnem in ZERO_OPS:
        need(0, "no operands")
        words.append(ZERO_OPS[mnem] << 24)
    elif mnem in ("li", "la"):
        need(2, "rd, value")
        rd = parse_reg(ops[0])
        val = eval_expr(ops[1], symbols, dot)
        if not -(1 << 63) <= val <= (1 << 64) - 1:
            raise AsmError(f"li value out of 64-bit range: {val}")
        if item_size == 4:
            if not -8192 <= val <= 8191:
                raise AsmError("internal: li size/value mismatch")
            words.append(enc_i(0x10, rd, 0, val & 0x3FFF))
        elif item_size == 8:
            if not -(1 << 31) <= val <= (1 << 31) - 1:
                raise AsmError(f"li value out of signed 32-bit range for this operand: {val}")
            hi = (val >> 13) & 0x7FFFF
            lo = val & 0x1FFF
            words.append((0x00 << 24) | (rd << 19) | hi)
            words.append(enc_i(0x12, rd, rd, lo))
        elif item_size == 36:
            # Full 64-bit constant: five 13-bit chunks (top chunk is 12 bits),
            # built with ori and slli so no temporary register is needed.
            u = val & 0xFFFFFFFFFFFFFFFF
            chunks = [(u >> 52) & 0xFFF, (u >> 39) & 0x1FFF, (u >> 26) & 0x1FFF,
                      (u >> 13) & 0x1FFF, u & 0x1FFF]
            words.append(enc_i(0x12, rd, 0, chunks[0]))
            for ch in chunks[1:]:
                words.append(enc_i(0x16, rd, rd, 13))  # slli rd, rd, 13
                words.append(enc_i(0x12, rd, rd, ch))  # ori rd, rd, chunk
        else:
            raise AsmError("internal: bad li size")
    elif mnem == "mov":
        need(2, "rd, rs")
        words.append(enc_i(0x10, parse_reg(ops[0]), parse_reg(ops[1]), 0))
    elif mnem == "nop":
        need(0, "no operands")
        words.append(enc_i(0x10, 0, 0, 0))
    elif mnem == "neg":
        need(2, "rd, rs")
        words.append(enc_r(0x02, parse_reg(ops[0]), 0, parse_reg(ops[1])))
    elif mnem == "not":
        need(2, "rd, rs")
        rd = parse_reg(ops[0])
        words.append(enc_r(0x02, rd, 0, parse_reg(ops[1])))
        words.append(enc_i(0x10, rd, rd, 0x3FFF))  # addi rd, rd, -1
    elif mnem == "ret":
        need(0, "no operands")
        words.append(enc_i(0x42, 0, 31, 0))
    elif mnem == "jr":
        need(1, "rs")
        words.append(enc_i(0x42, 0, parse_reg(ops[0]), 0))
    elif mnem == "call":
        need(1, "target")
        words.append(enc_j(0x41, 31, branch_target(ops[0], 19)))
    elif mnem == "j":
        need(1, "target")
        words.append(enc_j(0x41, 0, branch_target(ops[0], 19)))
    elif mnem == "beqz":
        need(2, "rs, target")
        words.append(enc_b(0x0, parse_reg(ops[0]), 0, branch_target(ops[1], 10)))
    elif mnem == "bnez":
        need(2, "rs, target")
        words.append(enc_b(0x1, parse_reg(ops[0]), 0, branch_target(ops[1], 10)))
    elif mnem == "blez":
        need(2, "rs, target")
        words.append(enc_b(0x7, parse_reg(ops[0]), 0, branch_target(ops[1], 10)))
    elif mnem == "bgez":
        need(2, "rs, target")
        words.append(enc_b(0x3, parse_reg(ops[0]), 0, branch_target(ops[1], 10)))
    elif mnem == "syscall":
        need(0, "no operands")
        words.append(enc_i(0x52, 0, 0, 0))
    elif mnem == "break":
        need(0, "no operands")
        words.append(enc_i(0x52, 0, 0, 1))
    elif mnem == "rdcycle":
        need(1, "rd")
        words.append(enc_i(0x50, parse_reg(ops[0]), 0, ASR_ALIASES["cycle"]))
    else:
        raise AsmError(f"unknown mnemonic '{mnem}'")

    out = b"".join(struct.pack("<I", w & 0xFFFFFFFF) for w in words)
    if len(out) != item_size:
        raise AsmError(f"internal size mismatch for '{mnem}': planned {item_size}, encoded {len(out)}")
    return out


def crc32c(data: bytes) -> int:
    crc = 0xFFFFFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ (0x82F63B78 if crc & 1 else 0)
    return crc ^ 0xFFFFFFFF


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
        m = re.fullmatch(r"\s*\.include\s+\"([^\"]+)\"\s*", stripped, flags=re.IGNORECASE)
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
            out.append(Line(path, lineno, stripped, raw.rstrip()))
    return out


class Assembler:
    def __init__(self, include_dirs: list[str] | None = None) -> None:
        self.include_dirs = include_dirs or []
        self.symbols: dict[str, int] = {}
        self.mem: dict[int, int] = {}
        self.owner: dict[int, str] = {}
        self.instrs: list[InstrItem] = []
        self.patches: list[PatchItem] = []
        self.lines: list[Line] = []
        self.entry: str | None = None
        self.entry_from_cli: str | None = None
        self.loc = 0
        self.max_addr = 0
        self.min_addr: int | None = None
        self._label_re = re.compile(r"^\s*([A-Za-z_.][A-Za-z0-9_.]*)\s*:\s*(.*)$")
        self._word_re = re.compile(r"^([A-Za-z][A-Za-z0-9_.]*)\s*(.*)$")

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

    def eval_now(self, expr: str, line: Line) -> int:
        return eval_expr(expr, self.symbols, self.loc)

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
        mnem = m.group(1).lower()
        if mnem not in ALL_MNEMONICS:
            raise self.err(line, f"unknown mnemonic '{mnem}'")
        ops = split_operands(m.group(2))
        size = plan_size(mnem, ops, self.symbols, self.loc)
        if size % 4 != 0:
            raise self.err(line, "internal: bad instruction size")
        addr = self.loc
        self.mark(addr, size, line)
        self.instrs.append(InstrItem(addr, mnem, ops, size, line.file, line.lineno, line.raw))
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
        if d in (".space", ".zero"):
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
        raise self.err(line, f"unknown directive '{d}'")

    def pass2(self) -> None:
        for item in self.instrs:
            line = Line(item.file, item.lineno, "", item.raw)
            try:
                data = encode_instruction(item.mnemonic, item.operands, item.addr, self.symbols, item.size)
            except AsmError as exc:
                msg = str(exc)
                if msg.startswith(item.file + ":"):
                    raise
                raise self.err(line, msg) from None
            for i, b in enumerate(data):
                self.mem[item.addr + i] = b
        for patch in self.patches:
            line = Line(patch.file, patch.lineno, "", "")
            try:
                val = eval_expr(patch.expr, self.symbols, patch.addr)
            except AsmError as exc:
                raise self.err(line, str(exc)) from None
            lo = -(1 << (patch.size * 8 - 1))
            hi = (1 << (patch.size * 8)) - 1
            if not lo <= val <= hi:
                raise self.err(line, f"data value out of range for {patch.size}-byte field: {val}")
            raw = (val & ((1 << (patch.size * 8)) - 1)).to_bytes(patch.size, "little")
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
        by_addr = {it.addr: it for it in self.instrs}
        for it in self.instrs:
            raw = self.image_bytes(it.addr, it.addr + it.size)
            words = [struct.unpack_from("<I", raw, i)[0] for i in range(0, len(raw), 4)]
            wh = " ".join(f"{w:08x}" for w in words)
            out.append(f"{it.addr:08x}: {wh:<19} {it.mnemonic:<9} {' '.join(it.operands):<24} # {it.file}:{it.lineno}")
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
        # 32-bit little-endian words starting at word 0, with @ address records when needed.
        lines: list[str] = []
        a = 0
        # Emit only up to the aligned end; leading gaps use @ records.
        word_end = (end + 3) & ~3
        first = True
        while a < word_end:
            if a not in self.owner and (a + 1 not in self.owner) and (a + 2 not in self.owner) and (a + 3 not in self.owner):
                # skip zero gap with an @ record
                nxt = a + 4
                while nxt < word_end and all((nxt + k) not in self.owner for k in range(4)):
                    nxt += 4
                a = nxt
                first = True
                continue
            if first:
                lines.append(f"@{a // 4:08x}")
                first = False
            w = int.from_bytes(self.image_bytes(a, a + 4), "little")
            lines.append(f"{w:08x}")
            a += 4
        with open(path, "w", encoding="ascii") as f:
            f.write("\n".join(lines) + ("\n" if lines else ""))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="T2M assembler (Kestrel T2M ISA v1.0)")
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
