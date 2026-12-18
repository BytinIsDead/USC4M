#!/usr/bin/env python3
"""Generate the illustrative THMB-1000 GDSII die file, SVG preview and manifest.

The floorplan is built from the Thingmabob THMB-1000 specification
(Kestrel T2M, 2 P-cores x 4 strands, 2 E-cores x 2 strands, 64 MiB RAM and the
documented MMIO blocks).  It is an architectural drawing, not a physical
implementation: nothing here is synthesized, placed, routed, DRC/LVS checked
or tapeout-ready.

Outputs (in --out-dir):
    thingmabob.gds       GDSII stream, library THINGMABOB_THMB1000, top THINGMABOB_DIE
    thingmabob.svg       vector preview of the floorplan
    thingmabob.die.json  machine-readable manifest (blocks, pads, layers, counts)

Only the Python standard library is used.  Output is deterministic.
"""

from __future__ import annotations

import argparse
import html
import json
import struct
import sys
from collections import Counter
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Geometry (micrometres; GDSII uses nanometres, i.e. 1000 database units/um)
# ---------------------------------------------------------------------------

DIE_W = 12000
DIE_H = 12000
BLOCK_FIELD = (700, 700, 10600, 10600)
CORE_BOUNDARY = (640, 640, 10720, 10720)
PAD_PITCH = 600
PAD_SIZE = 160
PAD_CENTER = 300
PADS_PER_SIDE = 18

LIB_NAME = "THINGMABOB_THMB1000"
TOP_CELL = "THINGMABOB_DIE"
GDS_VERSION = 600
DBU_PER_UM = 1000
DATE = (2026, 12, 18, 0, 0, 0)

# Layer map (project-specific, NOT a foundry process layer map).
LAYER_DEFS = [
    (0, 0, "DIE OUTLINE"),
    (10, 0, "CORE BOUNDARY"),
    (20, 0, "BLOCK OUTLINE"),
    (21, 0, "STD-CELL FILL"),
    (22, 0, "SRAM / RF ARRAY"),
    (23, 0, "MACRO DETAIL"),
    (24, 0, "POWER GRID / RING"),
    (25, 0, "INTERCONNECT"),
    (30, 0, "PORT / PIN"),
    (40, 0, "SEAL RING"),
    (41, 0, "PAD OPENING"),
    (42, 0, "PAD METAL"),
    (50, 0, "ALIGNMENT MARK"),
    (60, 0, "TEXT LABEL"),
]
L_DIE = 0
L_CORE = 10
L_BLOCK = 20
L_CELL = 21
L_ARRAY = 22
L_MACRO = 23
L_POWER = 24
L_BUS = 25
L_PORT = 30
L_SEAL = 40
L_PAD_OPEN = 41
L_PAD_METAL = 42
L_ALIGN = 50
L_LABEL = 60

# Fabric nodes are placed at the x-centres of the blocks on both sides of the
# spine: P0, P1, E0, E1, SYS above and MMU, PERIPH, MEMCTRL, IO_DFT below.
FABRIC_NODE_XS = [1500, 2050, 4100, 4950, 7200, 8800, 10000, 10500]
FABRIC_NODE_Y = 6910
FABRIC_NODE_SIZE = 180

# Standard-cell tile leaf: 100 um x 20 um, two 7 um cell rows.
STD_TILE_W = 100
STD_TILE_H = 20
STD_TILE_CELLS = [8, 7, 10, 12, 6, 9, 11, 7, 10, 11]

# Memory / register-file leaf sizes (um).
RF_MACRO_W, RF_MACRO_H = 800, 420
RF_SMALL_W, RF_SMALL_H = 440, 820
SRAM_BANK_W, SRAM_BANK_H = 1200, 800
FABRIC_NODE_W, FABRIC_NODE_H = 180, 180
ALIGN_SIZE = 120

# ---------------------------------------------------------------------------
# Pads
# ---------------------------------------------------------------------------

PAD_NET_LISTS = {
    "bottom": [  # left -> right
        "VSS", "VDD_IO", "UART0_TX", "UART0_RX", "UART0_CTS_N", "UART0_RTS_N",
        "VDD_IO", "VSS", "GPIO0", "GPIO1", "GPIO2", "GPIO3", "GPIO4", "GPIO5",
        "GPIO6", "GPIO7", "VDD_MEM", "VSS",
    ],
    "right": [  # bottom -> top
        "VDD_MEM", "VSS", "VDD_MEM", "VSS", "RAM_BIST0", "RAM_BIST1",
        "RAM_BIST2", "RAM_BIST3", "VDD_CORE", "VSS", "VDD_CORE", "VSS",
        "SCAN_EN", "SCAN_IN", "SCAN_OUT", "SCAN_CLK", "VDD_IO", "VSS",
    ],
    "top": [  # right -> left (clockwise around the die)
        "VSS", "VDD_MEM", "VSS", "VDD_IO", "VSS", "VDD_CORE", "VSS", "VDD_CORE",
        "VSS", "VDD_PLL", "VSS", "VDD_MEM", "VSS", "VDD_IO", "VSS", "VDD_CORE",
        "VSS", "VDD_CORE",
    ],
    "left": [  # top -> bottom (clockwise around the die)
        "VDD_IO", "VSS", "VDD_CORE", "VSS", "JTAG_TRST_N", "JTAG_TDO",
        "JTAG_TDI", "JTAG_TCK", "JTAG_TMS", "TEST_MODE", "RESET_N", "PLL_LOCK",
        "CLK_REF_N", "CLK_REF_P", "VDD_CORE", "VSS", "VDD_CORE", "VSS",
    ],
}


def pad_kind(net: str) -> str:
    if net.startswith("VDD"):
        return "power"
    if net == "VSS":
        return "ground"
    return "signal"


def align_centers() -> list[tuple[int, int]]:
    return [(250, 250), (DIE_W - 250, 250), (250, DIE_H - 250),
            (DIE_W - 250, DIE_H - 250)]


def build_pads() -> list[dict[str, Any]]:
    """Build the 72-pad ring in clockwise order starting at bottom-left."""
    pads: list[dict[str, Any]] = []
    positions = [900 + i * PAD_PITCH for i in range(PADS_PER_SIDE)]  # 900..11100
    pin = 1
    # bottom: left -> right (y = 300)
    for pos, net in zip(positions, PAD_NET_LISTS["bottom"]):
        pads.append({"pin": pin, "side": "bottom", "index": pin, "net": net,
                     "kind": pad_kind(net), "x": pos, "y": PAD_CENTER})
        pin += 1
    # right: bottom -> top (x = 11700)
    for pos, net in zip(positions, PAD_NET_LISTS["right"]):
        pads.append({"pin": pin, "side": "right", "index": pin, "net": net,
                     "kind": pad_kind(net), "x": DIE_W - PAD_CENTER, "y": pos})
        pin += 1
    # top: right -> left (y = 11700)
    for pos, net in zip(reversed(positions), PAD_NET_LISTS["top"]):
        pads.append({"pin": pin, "side": "top", "index": pin, "net": net,
                     "kind": pad_kind(net), "x": pos, "y": DIE_H - PAD_CENTER})
        pin += 1
    # left: top -> bottom (x = 300)
    for pos, net in zip(reversed(positions), PAD_NET_LISTS["left"]):
        pads.append({"pin": pin, "side": "left", "index": pin, "net": net,
                     "kind": pad_kind(net), "x": PAD_CENTER, "y": pos})
        pin += 1
    assert pin == 73
    signal_nets = [p["net"] for p in pads if p["kind"] == "signal"]
    assert len(signal_nets) == len(set(signal_nets)) == 30
    assert sum(1 for p in pads if p["kind"] != "signal") == 42
    return pads


# ---------------------------------------------------------------------------
# Floorplan model
# ---------------------------------------------------------------------------

def make_sub(x: int, y: int, w: int, h: int, label: str, sub: str | None = None,
             fill: str = "logic", **extra: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "label": label, "x": x, "y": y, "w": w, "h": h, "fill": fill,
    }
    if sub is not None:
        data["sub"] = sub
    data.update(extra)
    return data


def build_blocks() -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []

    def add_pcore(idx: int, x: int) -> None:
        y = 7500

        def s(lx: int, ly: int, lw: int, lh: int, label: str,
              sub: str | None = None, fill: str = "logic", **kw: Any) -> dict[str, Any]:
            return make_sub(x + lx, y + ly, lw, lh, label, sub, fill, **kw)

        blocks.append({
            "id": f"pcore{idx}",
            "title": f"P-core {idx} \u00b7 4 strands",
            "gds_label": f"P-CORE {idx} / 4 STRANDS",
            "category": "pcore",
            "x": x, "y": y, "w": 2700, "h": 3600,
            "subblocks": [
                s(40, 2800, 1180, 760, "Fetch / PC"),
                s(1260, 2800, 1400, 760, "Decode / issue"),
                s(40, 880, 860, 1880, "Strand RF", "4 strands", fill="rf",
                  leaf="THMB_RF_MACRO", leaf_w=RF_MACRO_W, leaf_h=RF_MACRO_H,
                  cols=1, rows=4, gap_x=0, gap_y=20),
                s(940, 1840, 840, 920, "INT ALU", "shifts"),
                s(1820, 1840, 840, 920, "MUL / DIV"),
                s(940, 880, 840, 920, "LSU", "load / store"),
                s(1820, 880, 840, 920, "SIMD / CRC32C"),
                s(40, 40, 1280, 800, "Trap / ASR", "MMU I/F"),
                s(1360, 40, 1300, 800, "Clock / power"),
            ],
        })

    def add_ecore(idx: int, x: int) -> None:
        y = 7500

        def s(lx: int, ly: int, lw: int, lh: int, label: str,
              sub: str | None = None, fill: str = "logic", **kw: Any) -> dict[str, Any]:
            return make_sub(x + lx, y + ly, lw, lh, label, sub, fill, **kw)

        blocks.append({
            "id": f"ecore{idx}",
            "title": f"E-core {idx} \u00b7 2 strands",
            "gds_label": f"E-CORE {idx} / 2 STRANDS",
            "category": "ecore",
            "x": x, "y": y, "w": 1400, "h": 3600,
            "subblocks": [
                s(40, 2860, 1320, 700, "Fetch / decode / issue"),
                s(40, 1020, 520, 1800, "Strand RF", "2 strands", fill="rf",
                  leaf="THMB_RF_SMALL", leaf_w=RF_SMALL_W, leaf_h=RF_SMALL_H,
                  cols=1, rows=2, gap_x=0, gap_y=30),
                s(600, 1940, 760, 880, "INT ALU", "MUL / DIV"),
                s(600, 1020, 760, 880, "LSU / SIMD", "CRC32C"),
                s(40, 40, 640, 940, "Trap / ASR", "MMU I/F"),
                s(720, 40, 640, 940, "Clock / power"),
            ],
        })

    add_pcore(0, 700)
    add_pcore(1, 3600)
    add_ecore(0, 6500)
    add_ecore(1, 8100)

    # System: clock, reset, power and PMU.
    sx0, sy0 = 9700, 7500
    sys_items = [
        ("Reset / boot", "PC=0, nPC=4"),
        ("Clock / PLL", "1.4 GHz model"),
        ("Power / DVFS", "DVFS_REQ"),
        ("PMU / energy", "ENERGY_UJ"),
    ]
    sys_subs = [
        make_sub(sx0 + 40, sy0 + 60 + i * 880, 1520, 840, label, sub)
        for i, (label, sub) in enumerate(sys_items)
    ]
    blocks.append({
        "id": "sys", "title": "Clock, reset & PMU", "gds_label": "CLOCK / RESET / PMU",
        "category": "system", "x": sx0, "y": sy0, "w": 1600, "h": 3600,
        "subblocks": sys_subs,
    })

    # Cluster fabric spine.
    blocks.append({
        "id": "fabric", "title": "Cluster fabric / NoC", "gds_label": "CLUSTER FABRIC / NOC",
        "category": "fabric", "x": 700, "y": 6700, "w": 10600, "h": 600,
        "subblocks": [],
    })

    # Micro-MMU.
    mmu_x, mmu_y = 700, 4900
    mmu_items = [
        ("Fault / ASR regs", "faddr / fstat"),
        ("Root PTE walk", "table @ 0x30000"),
        ("4-entry Micro-MMU", "4 MiB pages"),
    ]
    mmu_subs = [
        make_sub(mmu_x + 40, mmu_y + 40 + i * 520, 1520, 480, label, sub)
        for i, (label, sub) in enumerate(mmu_items)
    ]
    blocks.append({
        "id": "mmu", "title": "Micro-MMU", "gds_label": "MICRO-MMU",
        "category": "mmu", "x": mmu_x, "y": mmu_y, "w": 1600, "h": 1600,
        "subblocks": mmu_subs,
    })

    # Peripherals.
    px, py = 2500, 4900
    blocks.append({
        "id": "periph", "title": "Peripherals", "gds_label": "PERIPHERALS",
        "category": "periph", "x": px, "y": py, "w": 3200, "h": 1600,
        "subblocks": [
            make_sub(px + 40, py + 40, 720, 1520, "MMIO bridge"),
            make_sub(px + 800, py + 820, 1140, 740, "UART0", "0x1000_0000"),
            make_sub(px + 1980, py + 820, 1180, 740, "TIMER0", "mtime + 4 cmp"),
            make_sub(px + 800, py + 40, 760, 740, "SYSINFO", "0x1000_0800"),
            make_sub(px + 1600, py + 40, 760, 740, "GPIO", "0x1000_3000"),
            make_sub(px + 2400, py + 40, 760, 740, "FINISHER", "0x1000_FF00"),
        ],
    })

    # Memory controller.
    mcx, mcy = 5900, 4900
    blocks.append({
        "id": "memctrl", "title": "Memory controller", "gds_label": "MEMORY CONTROLLER",
        "category": "memctrl", "x": mcx, "y": mcy, "w": 2600, "h": 1600,
        "subblocks": [
            make_sub(mcx + 40, mcy + 1040, 2520, 520, "Cluster port / arbiter"),
            make_sub(mcx + 40, mcy + 40, 1240, 960, "Address decode"),
            make_sub(mcx + 1320, mcy + 40, 1240, 960, "RAM control"),
        ],
    })

    # I/O and test support (physical-only, not in the emulator model).
    ix, iy = 8700, 4900
    blocks.append({
        "id": "iotest", "title": "I/O & test", "gds_label": "I/O & TEST",
        "category": "iotest", "x": ix, "y": iy, "w": 2600, "h": 1600,
        "subblocks": [
            make_sub(ix + 40, iy + 1040, 2520, 520, "Pad mux / I/O ctrl"),
            make_sub(ix + 40, iy + 40, 1240, 960, "JTAG TAP"),
            make_sub(ix + 1320, iy + 40, 1240, 960, "RAM BIST / scan"),
        ],
    })

    # 4 x 16 MiB RAM = 32 banks x 2 MiB.
    ram_layout = [("ram0", 0, 700, 2800), ("ram1", 1, 6100, 2800),
                  ("ram2", 2, 700, 700), ("ram3", 3, 6100, 700)]
    for rid, idx, rx, ry in ram_layout:
        banks = []
        for row in range(2):
            for col in range(4):
                bank_index = row * 4 + col
                banks.append(make_sub(
                    rx + 125 + col * 1250, ry + 125 + row * 850, 1200, 800,
                    f"Bank {bank_index}", "2 MiB", fill="sram",
                    leaf="THMB_SRAM_BANK", leaf_w=1200, leaf_h=800,
                    cols=1, rows=1, bank_index=bank_index,
                ))
        blocks.append({
            "id": rid, "title": f"RAM {idx} \u00b7 16 MiB",
            "gds_label": f"RAM {idx} / 16 MiB",
            "category": "ram", "x": rx, "y": ry, "w": 5200, "h": 1900,
            "subblocks": banks,
        })

    return blocks


# ---------------------------------------------------------------------------
# GDSII writer
# ---------------------------------------------------------------------------

RT_HEADER = 0x00
RT_BGNLIB = 0x01
RT_LIBNAME = 0x02
RT_UNITS = 0x03
RT_ENDLIB = 0x04
RT_BGNSTR = 0x05
RT_STRNAME = 0x06
RT_ENDSTR = 0x07
RT_BOUNDARY = 0x08
RT_SREF = 0x0A
RT_TEXT = 0x0C
RT_LAYER = 0x0D
RT_DATATYPE = 0x0E
RT_XY = 0x10
RT_ENDEL = 0x11
RT_SNAME = 0x12
RT_TEXTTYPE = 0x16
RT_STRING = 0x19

DT_NONE = 0x00
DT_INT2 = 0x02
DT_INT4 = 0x03
DT_REAL8 = 0x05
DT_ASCII = 0x06


def gds_real8(value: float) -> bytes:
    """Encode a float as a GDSII 8-byte real (base-16, bias-64, 56-bit mantissa)."""
    if value == 0.0:
        return b"\x00" * 8
    sign = 0x80 if value < 0 else 0
    value = abs(value)
    exponent = 0
    while value >= 1.0:
        value /= 16.0
        exponent += 1
    while value < 1.0 / 16.0:
        value *= 16.0
        exponent -= 1
    mantissa = int(round(value * (1 << 56)))
    if mantissa >= (1 << 56):
        mantissa >>= 4
        exponent += 1
    if not -64 <= exponent <= 63:
        raise ValueError(f"value {value} out of GDSII real range")
    return bytes([sign | (exponent + 64)]) + mantissa.to_bytes(7, "big")


def _rec(rt: int, dt: int, payload: bytes = b"") -> bytes:
    if len(payload) % 2:
        payload += b"\x00"
    length = len(payload) + 4
    if length > 0xFFFF:
        raise ValueError("GDSII record too long")
    return struct.pack(">HBB", length, rt, dt) + payload


def _rec_int2(rt: int, *vals: int) -> bytes:
    return _rec(rt, DT_INT2, struct.pack(f">{len(vals)}h", *vals))


def _rec_int4(rt: int, vals: list[int]) -> bytes:
    return _rec(rt, DT_INT4, struct.pack(f">{len(vals)}i", *vals))


def _rec_real8(rt: int, *vals: float) -> bytes:
    return _rec(rt, DT_REAL8, b"".join(gds_real8(v) for v in vals))


def _rec_ascii(rt: int, text: str) -> bytes:
    raw = text.encode("ascii")
    if len(raw) % 2:
        raw += b"\x00"
    return _rec(rt, DT_ASCII, raw)


def dbu(value_um: float) -> int:
    return int(round(value_um * DBU_PER_UM))


def e_boundary(layer: int, x: float, y: float, w: float, h: float,
               dt: int = 0) -> tuple[Any, ...]:
    x0, y0 = dbu(x), dbu(y)
    x1, y1 = x0 + dbu(w), y0 + dbu(h)
    pts = [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]
    return ("boundary", layer, dt, pts)


def e_frame(layer: int, x: float, y: float, w: float, h: float, t: float,
            dt: int = 0) -> list[tuple[Any, ...]]:
    """Return four non-overlapping rectangles that form a rectangular frame."""
    return [
        e_boundary(layer, x, y, w, t, dt),
        e_boundary(layer, x, y + h - t, w, t, dt),
        e_boundary(layer, x, y + t, t, h - 2 * t, dt),
        e_boundary(layer, x + w - t, y + t, t, h - 2 * t, dt),
    ]


def e_text(layer: int, x: float, y: float, text: str, tt: int = 0) -> tuple[Any, ...]:
    text.encode("ascii")  # GDSII strings are ASCII
    return ("text", layer, tt, (dbu(x), dbu(y)), text)


def e_sref(name: str, x: float, y: float) -> tuple[Any, ...]:
    return ("sref", name, (dbu(x), dbu(y)))


def make_leaf_structures() -> dict[str, list[tuple[Any, ...]]]:
    structures: dict[str, list[tuple[Any, ...]]] = {}

    # Standard-cell tile: two cell rows with power rails.
    els: list[tuple[Any, ...]] = []
    for row_y in (1, 12):
        cx = 0
        for width in STD_TILE_CELLS:
            els.append(e_boundary(L_CELL, cx, row_y, width, 7))
            cx += width + 1
    els += [
        e_boundary(L_POWER, 0, 0, STD_TILE_W, 1),
        e_boundary(L_POWER, 0, STD_TILE_H - 1, STD_TILE_W, 1),
    ]
    structures["THMB_STD_TILE"] = els

    # Register-file macro for P-core: 2 x 4 sub-arrays plus decode/control strips.
    els = []
    els.append(e_boundary(L_MACRO, 0, 0, 30, RF_MACRO_H))
    els.append(e_boundary(L_MACRO, RF_MACRO_W - 30, 0, 30, RF_MACRO_H))
    els.append(e_boundary(L_MACRO, 30, 0, RF_MACRO_W - 60, 25))
    els.append(e_boundary(L_MACRO, 30, RF_MACRO_H - 25, RF_MACRO_W - 60, 25))
    inner_x, inner_y = 40, 35
    inner_w, inner_h = RF_MACRO_W - 80, RF_MACRO_H - 70
    gap_x, gap_y = 10, 6
    sa_w = (inner_w - gap_x) // 2
    sa_h = (inner_h - 3 * gap_y) // 4
    for row in range(4):
        for col in range(2):
            ax = inner_x + col * (sa_w + gap_x)
            ay = inner_y + row * (sa_h + gap_y)
            els.append(e_boundary(L_ARRAY, ax, ay, sa_w, sa_h))
            for k in range(4):
                els.append(e_boundary(L_MACRO, ax, ay + 14 + k * 22, sa_w, 3))
    structures["THMB_RF_MACRO"] = els

    # Register-file macro for E-core: 2 x 2 sub-arrays.
    els = []
    els.append(e_boundary(L_MACRO, 0, 0, 25, RF_SMALL_H))
    els.append(e_boundary(L_MACRO, RF_SMALL_W - 25, 0, 25, RF_SMALL_H))
    els.append(e_boundary(L_MACRO, 25, 0, RF_SMALL_W - 50, 25))
    els.append(e_boundary(L_MACRO, 25, RF_SMALL_H - 25, RF_SMALL_W - 50, 25))
    inner_x, inner_y = 35, 35
    inner_w, inner_h = RF_SMALL_W - 70, RF_SMALL_H - 70
    gap = 10
    sa_w = (inner_w - gap) // 2
    sa_h = (inner_h - gap) // 2
    for row in range(2):
        for col in range(2):
            ax = inner_x + col * (sa_w + gap)
            ay = inner_y + row * (sa_h + gap)
            els.append(e_boundary(L_ARRAY, ax, ay, sa_w, sa_h))
            for k in range(6):
                els.append(e_boundary(L_MACRO, ax, ay + 30 + k * 55, sa_w, 4))
    structures["THMB_RF_SMALL"] = els

    # 2 MiB SRAM bank: 2 x 2 bitcell sub-arrays and peripheral strips.
    els = []
    els.append(e_boundary(L_MACRO, 0, 70, 60, 660))                     # row decode
    els.append(e_boundary(L_MACRO, 60, 0, 1080, 70))                    # column mux
    els.append(e_boundary(L_MACRO, 60, 730, 1080, 70))                  # control
    els.append(e_boundary(L_MACRO, 1140, 70, 60, 660))                  # I/O
    arr_x = [70, 610]
    arr_y = [80, 410]
    for ax in arr_x:
        for ay in arr_y:
            els.append(e_boundary(L_ARRAY, ax, ay, 520, 310))
            for k in range(7):
                els.append(e_boundary(L_MACRO, ax, ay + 25 + k * 40, 520, 3))
    structures["THMB_SRAM_BANK"] = els

    # Crossbar / fabric node.
    els = []
    els += e_frame(L_BUS, 0, 0, FABRIC_NODE_W, FABRIC_NODE_H, 10)
    for off in (55, 85, 115):
        els.append(e_boundary(L_BUS, off, 10, 10, FABRIC_NODE_H - 20))
        els.append(e_boundary(L_BUS, 10, off, FABRIC_NODE_W - 20, 10))
    structures["THMB_FABRIC_NODE"] = els

    # Signal and power pads.
    for name, inset in (("THMB_PAD_SIG", 30), ("THMB_PAD_PWR", 20)):
        els = [
            e_boundary(L_PAD_METAL, 0, 0, PAD_SIZE, PAD_SIZE),
            e_boundary(L_PAD_OPEN, inset, inset, PAD_SIZE - 2 * inset,
                       PAD_SIZE - 2 * inset),
        ]
        if name == "THMB_PAD_PWR":
            for off in (4, PAD_SIZE - 8):
                els.append(e_boundary(L_PAD_METAL, inset, off, PAD_SIZE - 2 * inset, 4))
        structures[name] = els

    # Alignment / fiducial mark.
    els = []
    els += e_frame(L_ALIGN, 0, 0, ALIGN_SIZE, ALIGN_SIZE, 14)
    els += [
        e_boundary(L_ALIGN, 10, 50, 100, 20),
        e_boundary(L_ALIGN, 50, 10, 20, 100),
    ]
    structures["THMB_ALIGN"] = els

    return structures


def rf_leaf_origins(sb: dict[str, Any]) -> list[tuple[float, float]]:
    """Origins of RF/SRAM leaf instances inside a subblock, matching the model."""
    lw, lh = sb["leaf_w"], sb["leaf_h"]
    cols, rows = sb.get("cols", 1), sb.get("rows", 1)
    gx, gy = sb.get("gap_x", 0), sb.get("gap_y", 0)
    total_w = cols * lw + (cols - 1) * gx
    total_h = rows * lh + (rows - 1) * gy
    x0 = sb["x"] + (sb["w"] - total_w) // 2
    y0 = sb["y"] + (sb["h"] - total_h) // 2
    return [
        (x0 + c * (lw + gx), y0 + r * (lh + gy))
        for r in range(rows)
        for c in range(cols)
    ]


def build_top_structure(blocks: list[dict[str, Any]], pads: list[dict[str, Any]],
                        node_centers: list[tuple[float, float]]) -> tuple[list[tuple[Any, ...]], dict[str, Any]]:
    els: list[tuple[Any, ...]] = []
    stats: dict[str, Any] = {
        "ports": 0, "bus_segments": 0, "port_rects": [], "layer25_rects": [],
    }

    def add(el: tuple[Any, ...] | list[tuple[Any, ...]]) -> None:
        if isinstance(el, list):
            els.extend(el)
        else:
            els.append(el)

    def add_bus_rect(x: float, y: float, w: float, h: float) -> None:
        add(e_boundary(L_BUS, x, y, w, h))
        stats["layer25_rects"].append((x, y, w, h))

    def add_port_rect(x: float, y: float, w: float, h: float) -> None:
        add(e_boundary(L_PORT, x, y, w, h))
        stats["port_rects"].append((x, y, w, h))

    # Die outline, seal ring, core boundary and power rings.
    add(e_frame(L_DIE, 0, 0, DIE_W, DIE_H, 12))
    add(e_frame(L_SEAL, 20, 20, DIE_W - 40, DIE_H - 40, 40))
    add(e_frame(L_CORE, 640, 640, 10720, 10720, 16))
    for margin in (468, 518, 568):
        add(e_frame(L_POWER, margin, margin, DIE_W - 2 * margin,
                    DIE_H - 2 * margin, 24))

    # Power mesh over the block field.
    for k in range(13):
        pos = 1000 + k * 800
        add(e_boundary(L_POWER, pos - 7, 700, 14, 10600))
        add(e_boundary(L_POWER, 700, pos - 7, 10600, 14))

    # Blocks, subblocks and leaf placements.
    for block in blocks:
        add(e_frame(L_BLOCK, block["x"], block["y"], block["w"], block["h"], 12))
        add(e_text(L_LABEL, block["x"] + 20, block["y"] + block["h"] + 30,
                   block["gds_label"]))
        for sb in block["subblocks"]:
            add(e_frame(L_MACRO, sb["x"], sb["y"], sb["w"], sb["h"], 10))
            if sb["fill"] == "logic":
                margin = 24
                inner_w = sb["w"] - 2 * margin
                inner_h = sb["h"] - 2 * margin
                cols = inner_w // STD_TILE_W
                rows = inner_h // STD_TILE_H
                x0 = sb["x"] + margin + (inner_w - cols * STD_TILE_W) // 2
                y0 = sb["y"] + margin + (inner_h - rows * STD_TILE_H) // 2
                for r in range(rows):
                    for c in range(cols):
                        add(e_sref("THMB_STD_TILE", x0 + c * STD_TILE_W,
                                   y0 + r * STD_TILE_H))
            else:
                for ox, oy in rf_leaf_origins(sb):
                    add(e_sref(sb["leaf"], ox, oy))
            # Text labels for subblocks.
            tx = sb["x"] + max(16, sb["w"] // 2)
            ty = sb["y"] + sb["h"] // 2 - 12
            add(e_text(L_LABEL, tx, ty, sb["label"]))
            if "sub" in sb:
                add(e_text(L_LABEL, tx, ty - 40, sb["sub"]))

    # Fabric spine details (block already has its outline and label above).
    fabric = next(b for b in blocks if b["id"] == "fabric")
    fx, fy, fw, fh = fabric["x"], fabric["y"], fabric["w"], fabric["h"]
    for lane_y in (6780, 6860, 7140, 7220):
        add_bus_rect(fx + 30, lane_y - 6, fw - 60, 12)
    add_bus_rect(fx + 60, 6994, fw - 120, 12)
    for cx, cy_center in node_centers:
        add(e_sref("THMB_FABRIC_NODE", cx - FABRIC_NODE_SIZE // 2,
                   cy_center - FABRIC_NODE_SIZE // 2))

    # Connectors from fabric to the five top blocks and four middle blocks.
    top_connectors = []
    bottom_connectors = []
    for b in blocks:
        cx = b["x"] + b["w"] / 2
        if b["id"] in ("pcore0", "pcore1", "ecore0", "ecore1", "sys"):
            top_connectors.append((cx, 7300, 7500))
        elif b["id"] in ("mmu", "periph", "memctrl", "iotest"):
            bottom_connectors.append((cx, 6500, 6700))

    def add_connector(cx: float, y0: float, y1: float) -> None:
        for off in (-16, 16):
            add_bus_rect(cx + off - 6, min(y0, y1), 12, abs(y1 - y0))
        # Port markers at block end and fabric end (straddle the edges).
        block_edge_y = y1 if y0 < y1 else y0
        fabric_edge_y = y0 if y0 < y1 else y1
        for py in (block_edge_y, fabric_edge_y):
            add_port_rect(cx - 50, py - 15, 100, 30)

    for cx, y0, y1 in top_connectors:
        add_connector(cx, y0, y1)
    for cx, y0, y1 in bottom_connectors:
        add_connector(cx, y0, y1)

    # Memory channels between the memory controller and the four RAM slices.
    bus_rects = [
        (7200 - 9, 4800, 18, 100),        # MEMCTRL down to main channel
        (3300, 4791, 3900, 18),           # main horizontal channel (x 3300..7200)
        (3300 - 9, 4700, 18, 100),        # to RAM0 top
        (7200 - 9, 4700, 18, 100),        # to RAM1 top
        (6000 - 9, 1650, 18, 3150),       # centre spine from lower row to main channel
        (5900, 3741, 200, 18),            # upper row side stubs
        (5900, 1641, 200, 18),            # lower row side stubs
    ]
    for x, y, w, h in bus_rects:
        add_bus_rect(x, y, w, h)

    # Ports on memory blocks (horizontal or vertical rectangles straddling edges).
    mem_ports = [
        ("h", 7200, 4900), ("h", 3300, 4700), ("h", 7200, 4700),
        ("v", 5900, 3750), ("v", 6100, 3750), ("v", 5900, 1650), ("v", 6100, 1650),
    ]
    for orient, x, y in mem_ports:
        if orient == "h":
            add_port_rect(x - 50, y - 15, 100, 30)
        else:
            add_port_rect(x - 15, y - 50, 30, 100)
    stats["ports"] = len(stats["port_rects"])
    stats["bus_segments"] = len(bus_rects)
    stats["memory_bus_rects"] = [tuple(r) for r in bus_rects]

    # Pads and alignment marks.
    for pad in pads:
        leaf = "THMB_PAD_PWR" if pad["kind"] in ("power", "ground") else "THMB_PAD_SIG"
        add(e_sref(leaf, pad["x"] - PAD_SIZE / 2, pad["y"] - PAD_SIZE / 2))
        add(e_text(L_LABEL, pad["x"], pad["y"], pad["net"]))

    for cx, cy in align_centers():
        add(e_sref("THMB_ALIGN", cx - ALIGN_SIZE / 2, cy - ALIGN_SIZE / 2))

    # Die identification text in the top margin.
    add(e_text(L_LABEL, 700, 11520, "THINGMABOB THMB-1000"))
    add(e_text(L_LABEL, 700, 11470, "KESTREL T2M / T2M ISA V2.0 / 2P + 2E / 64 MIB RAM"))
    return els, stats


def serialize_gds(structures: dict[str, list[tuple[Any, ...]]]) -> bytes:
    def emit_element(el: tuple[Any, ...]) -> bytes:
        kind = el[0]
        if kind == "boundary":
            _, layer, dt, pts = el
            flat: list[int] = []
            for px, py in pts:
                flat.extend((px, py))
            return b"".join([
                _rec(RT_BOUNDARY, DT_NONE),
                _rec_int2(RT_LAYER, layer),
                _rec_int2(RT_DATATYPE, dt),
                _rec_int4(RT_XY, flat),
                _rec(RT_ENDEL, DT_NONE),
            ])
        if kind == "text":
            _, layer, tt, (px, py), text = el
            return b"".join([
                _rec(RT_TEXT, DT_NONE),
                _rec_int2(RT_LAYER, layer),
                _rec_int2(RT_TEXTTYPE, tt),
                _rec_int4(RT_XY, [px, py]),
                _rec_ascii(RT_STRING, text),
                _rec(RT_ENDEL, DT_NONE),
            ])
        if kind == "sref":
            _, name, (px, py) = el
            return b"".join([
                _rec(RT_SREF, DT_NONE),
                _rec_ascii(RT_SNAME, name),
                _rec_int4(RT_XY, [px, py]),
                _rec(RT_ENDEL, DT_NONE),
            ])
        raise ValueError(f"unknown element kind {kind!r}")

    out = bytearray()
    out += _rec_int2(RT_HEADER, GDS_VERSION)
    out += _rec_int2(RT_BGNLIB, *(DATE + DATE))
    out += _rec_ascii(RT_LIBNAME, LIB_NAME)
    out += _rec_real8(RT_UNITS, DBU_PER_UM ** -1, 1e-9)  # 0.001 user units, 1 nm
    for name, elements in structures.items():
        out += _rec_int2(RT_BGNSTR, *(DATE + DATE))
        out += _rec_ascii(RT_STRNAME, name)
        for el in elements:
            out += emit_element(el)
        out += _rec(RT_ENDSTR, DT_NONE)
    out += _rec(RT_ENDLIB, DT_NONE)
    return bytes(out)


# ---------------------------------------------------------------------------
# SVG preview
# ---------------------------------------------------------------------------

SVG_W, SVG_H = 1800, 1450
SVG_DX, SVG_DY, SVG_DIE_PX = 90, 160, 1140
SVG_SCALE = SVG_DIE_PX / DIE_W  # 0.095 px per um

CATEGORY_STYLE = {
    "pcore":   {"fill": "#cfe4ec", "stroke": "#1f5b72", "accent": "#2f809d", "ink": "#123a4a"},
    "ecore":   {"fill": "#d8ece8", "stroke": "#276b60", "accent": "#41998a", "ink": "#123f37"},
    "ram":     {"fill": "#f1dcae", "stroke": "#87611b", "accent": "#c39232", "ink": "#4a340b"},
    "fabric":  {"fill": "#e4dbf1", "stroke": "#5b4688", "accent": "#8065b4", "ink": "#312352"},
    "system":  {"fill": "#f1d4c9", "stroke": "#964b2f", "accent": "#c66d4a", "ink": "#512414"},
    "mmu":     {"fill": "#d7dfeb", "stroke": "#394f79", "accent": "#5c79ad", "ink": "#1e2d4c"},
    "periph":  {"fill": "#d9e7cf", "stroke": "#4e743c", "accent": "#79a35f", "ink": "#263d1a"},
    "memctrl": {"fill": "#eedfc9", "stroke": "#855d2c", "accent": "#b9894c", "ink": "#493015"},
    "iotest":  {"fill": "#dfe2e3", "stroke": "#536067", "accent": "#839198", "ink": "#2c373c"},
}


def fnum(value: float) -> str:
    text = f"{value:.2f}".rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def esc(value: Any) -> str:
    return html.escape(str(value), quote=True)


def sx(x_um: float) -> float:
    return SVG_DX + x_um * SVG_SCALE


def sy(y_um: float) -> float:
    return SVG_DY + (DIE_H - y_um) * SVG_SCALE


def rect_px(x_um: float, y_um: float, w_um: float, h_um: float) -> tuple[float, float, float, float]:
    return (sx(x_um), sy(y_um + h_um), w_um * SVG_SCALE, h_um * SVG_SCALE)


def _attrs(attrs: dict[str, Any]) -> str:
    return " ".join(f'{k.replace("_", "-")}="{esc(v)}"' for k, v in attrs.items() if v is not None)


def svg_rect(x_um: float, y_um: float, w_um: float, h_um: float, **attrs: Any) -> str:
    x, y, w, h = rect_px(x_um, y_um, w_um, h_um)
    return (f'<rect x="{fnum(x)}" y="{fnum(y)}" width="{fnum(w)}" '
            f'height="{fnum(h)}" {_attrs(attrs)}/>')


def svg_frame(layer_rects: list[tuple[float, float, float, float]], **attrs: Any) -> list[str]:
    return [svg_rect(x, y, w, h, **attrs) for (x, y, w, h) in layer_rects]


def svg_path_line(x1: float, y1: float, x2: float, y2: float, **attrs: Any) -> str:
    return (f'<line x1="{fnum(sx(x1))}" y1="{fnum(sy(y1))}" '
            f'x2="{fnum(sx(x2))}" y2="{fnum(sy(y2))}" {_attrs(attrs)}/>')


def svg_text(x_px: float, y_px: float, text: str, *, size: float = 10.0,
             fill: str = "#17262c", anchor: str = "start", weight: str = "normal",
             family: str | None = None, spacing: float | None = None,
             opacity: float | None = None, transform: str | None = None,
             halo: bool = False, halo_width: float = 2.8, halo_color: str = "#fbf9f3") -> str:
    attrs: dict[str, Any] = {
        "x": fnum(x_px), "y": fnum(y_px), "font-size": fnum(size), "fill": fill,
        "text-anchor": anchor, "font-weight": weight,
    }
    if family:
        attrs["font-family"] = family
    if spacing is not None:
        attrs["letter-spacing"] = fnum(spacing)
    if opacity is not None:
        attrs["fill-opacity"] = fnum(opacity)
    if transform:
        attrs["transform"] = transform
    if halo:
        attrs["paint-order"] = "stroke"
        attrs["stroke"] = halo_color
        attrs["stroke-width"] = fnum(halo_width)
        attrs["stroke-linejoin"] = "round"
    return f'<text {_attrs(attrs)}>{esc(text)}</text>'


def fit_font(text: str, width_px: float, max_size: float = 10.5,
             min_size: float = 6.4, factor: float = 0.60, pad: float = 9.0) -> float:
    return max(min_size, min(max_size, (width_px - pad) / (factor * max(1, len(text)))))


def frame_rects_um(x: float, y: float, w: float, h: float, t: float) -> list[tuple[float, float, float, float]]:
    return [(x, y, w, t), (x, y + h - t, w, t),
            (x, y + t, t, h - 2 * t), (x + w - t, y + t, t, h - 2 * t)]


def build_svg(blocks: list[dict[str, Any]], pads: list[dict[str, Any]],
              node_centers: list[tuple[float, float]], manifest: dict[str, Any]) -> str:
    parts: list[str] = []
    add = parts.append

    die = manifest["die"]
    gds_info = manifest["gds"]
    pads_info = manifest["pads"]
    cluster = manifest["cluster"]
    field_info = manifest["block_field"]
    areas = manifest["area_summary_mm2"]
    die_mm_w = die["width_um"] / 1000.0
    die_mm_h = die["height_um"] / 1000.0
    die_dbu = int(round(die["width_um"] * gds_info["database_unit_per_user_unit"]))
    die_line = (f"{die_mm_w:.1f} \u00d7 {die_mm_h:.1f} mm  \u00b7  {die['area_mm2']:.1f} mm\u00b2")
    gds_line = (f"GDSII stream  \u00b7  {gds_info['database_unit_nm']} nm database unit  "
                f"\u00b7  {pads_info['count']} pads")

    add(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {SVG_W} {SVG_H}" '
        f'width="{SVG_W}" height="{SVG_H}" role="img" aria-labelledby="die-title die-desc">')
    add('<title id="die-title">Thingmabob THMB-1000 architectural die floorplan</title>')
    add(f'<desc id="die-desc">Illustrative {die_mm_w:g} mm by {die_mm_h:g} mm GDSII die floorplan '
        f'for the THMB-1000 SoC: {cluster["p_cores"]} x {cluster["p_strands_per_core"]}-strand P-cores, '
        f'{cluster["e_cores"]} x {cluster["e_strands_per_core"]}-strand E-cores, '
        f'{cluster["ram_total_mib"]} MiB shared RAM, cluster fabric, Micro-MMU, peripherals, '
        f'memory controller, I/O and test, and a {pads_info["count"]}-pad ring. '
        'Not synthesized, placed, routed, DRC/LVS checked or tapeout-ready.</desc>')
    add("<defs>")
    add("""
<pattern id="patCells" width="9" height="4.2" patternUnits="userSpaceOnUse">
  <path d="M0 3.9H9" stroke="#102f3a" stroke-opacity="0.16" stroke-width="0.65"/>
  <path d="M3.2 0V3.9M6.8 0V3.9" stroke="#102f3a" stroke-opacity="0.09" stroke-width="0.5"/>
</pattern>
<pattern id="patBits" width="4.5" height="4.5" patternUnits="userSpaceOnUse">
  <path d="M0 4.25H4.5M0 0V4.5" stroke="#4d3409" stroke-opacity="0.24" stroke-width="0.55"/>
  <rect x="1.2" y="1.2" width="1.1" height="1.1" fill="#4d3409" fill-opacity="0.10"/>
</pattern>
<pattern id="patRf" width="6" height="5" patternUnits="userSpaceOnUse">
  <path d="M0 4.2H6" stroke="#1b3c43" stroke-opacity="0.34" stroke-width="0.8"/>
  <path d="M3 0V4.2" stroke="#1b3c43" stroke-opacity="0.22" stroke-width="0.6"/>
</pattern>
<pattern id="patFabric" width="8" height="8" patternUnits="userSpaceOnUse">
  <path d="M0 8L8 0M-2 2L2 -2M6 10L10 6" stroke="#5b4688" stroke-opacity="0.10" stroke-width="0.7"/>
</pattern>
""")
    add("</defs>")
    add(f'<rect width="{SVG_W}" height="{SVG_H}" fill="#f3efe5"/>')

    # ---- Header ----
    add(svg_text(SVG_DX, 42, "THMB-1000  \u00b7  SILICON FLOORPLAN", size=10.5,
                 fill="#7a7466", weight="700", spacing=1.4,
                 family="DejaVu Sans, Segoe UI, Arial, sans-serif"))
    add(svg_text(SVG_DX, 84, "Thingmabob die", size=35, fill="#17262c", weight="700"))
    add(svg_text(SVG_DX + 318, 84, "/ THMB-1000", size=26, fill="#8b6f45", weight="400"))
    add(svg_text(SVG_DX, 112,
                 "Kestrel T2M  \u00b7  T2M ISA v2.0  \u00b7  illustrative architectural GDSII floorplan",
                 size=13, fill="#4a5559"))
    add(svg_text(1720, 64, die_line, size=13.5,
                 fill="#17262c", anchor="end", weight="700"))
    add(svg_text(1720, 88, gds_line, size=10.5,
                 fill="#6b675d", anchor="end"))

    # ---- Dimension lines ----
    dim_color = "#76807b"
    add(f'<path d="M90 141 H634 M686 141 H1230 M90 136 V146 M1230 136 V146" '
        f'fill="none" stroke="{dim_color}" stroke-width="1"/>')
    add(svg_text(660, 145, "12.0 mm", size=9.8, fill="#5a655f", anchor="middle", weight="600"))
    add(f'<path d="M68 160 V698 M68 762 V1300 M63 160 H73 M63 1300 H73" '
        f'fill="none" stroke="{dim_color}" stroke-width="1"/>')
    add(svg_text(64, 730, "12.0 mm", size=9.8, fill="#5a655f", anchor="middle",
                 weight="600", transform="rotate(-90 64 730)"))

    # ---- Die backdrop ----
    add(f'<rect x="{SVG_DX + 5}" y="{SVG_DY + 7}" width="{SVG_DIE_PX}" height="{SVG_DIE_PX}" '
        f'rx="3" fill="#cfc8b8" fill-opacity="0.65"/>')
    add(svg_rect(0, 0, DIE_W, DIE_H, fill="#fbf9f3", stroke="#182b33",
                 stroke_width=2.2, rx=2))
    # Pad-ring band (0..500 um on each side).
    ring_fill = "#eee7d7"
    add(svg_rect(0, 0, DIE_W, 500, fill=ring_fill))
    add(svg_rect(0, DIE_H - 500, DIE_W, 500, fill=ring_fill))
    add(svg_rect(0, 500, 500, DIE_H - 1000, fill=ring_fill))
    add(svg_rect(DIE_W - 500, 500, 500, DIE_H - 1000, fill=ring_fill))
    # Seal ring.
    for rect in frame_rects_um(20, 20, DIE_W - 40, DIE_H - 40, 40):
        add(svg_rect(*rect, fill="#9a9384", fill_opacity=0.9))
    # Core boundary fill and outline.
    cx0, cy0, cw, ch = CORE_BOUNDARY
    add(svg_rect(cx0, cy0, cw, ch, fill="#f5f1e7", stroke="#44565c", stroke_width=1.4))
    # Power rings around the core.
    for margin in (468, 518, 568):
        for rect in frame_rects_um(margin, margin, DIE_W - 2 * margin,
                                   DIE_H - 2 * margin, 24):
            add(svg_rect(*rect, fill="#d5a84b", fill_opacity=0.50))

    # ---- Block shapes ----
    shape_parts: list[str] = []
    s_add = shape_parts.append

    for block in blocks:
        st = CATEGORY_STYLE[block["category"]]
        bx, by, bw, bh = block["x"], block["y"], block["w"], block["h"]
        s_add(svg_rect(bx, by, bw, bh, fill=st["fill"], stroke=st["stroke"],
                       stroke_width=2.0, rx=2.5))

        if block["category"] == "ram":
            for sb in block["subblocks"]:
                x, y, w, h = sb["x"], sb["y"], sb["w"], sb["h"]
                s_add(svg_rect(x, y, w, h, fill="#e8c97c", stroke="#7a591d",
                               stroke_width=1.0, rx=1.0))
                # Bit-cell area and four peripheral strips (match THMB_SRAM_BANK).
                s_add(svg_rect(x + 70, y + 80, 1060, 640, fill="#f2dda9"))
                s_add(svg_rect(x + 70, y + 80, 1060, 640, fill="url(#patBits)"))
                strip = "#be9040"
                s_add(svg_rect(x + 0, y + 70, 60, 660, fill=strip, fill_opacity=0.72))
                s_add(svg_rect(x + 60, y + 0, 1080, 70, fill=strip, fill_opacity=0.72))
                s_add(svg_rect(x + 60, y + 730, 1080, 70, fill=strip, fill_opacity=0.72))
                s_add(svg_rect(x + 1140, y + 70, 60, 660, fill=strip, fill_opacity=0.72))
                s_add(svg_rect(x, y, w, h, fill="none", stroke="#7a591d", stroke_width=1.0))
            continue

        if block["category"] == "fabric":
            s_add(svg_rect(bx, by, bw, bh, fill="url(#patFabric)"))
            for lane_y in (6780, 6860, 7140, 7220):
                s_add(svg_path_line(bx + 30, lane_y, bx + bw - 30, lane_y,
                                    stroke=st["accent"], stroke_width=1.3,
                                    stroke_opacity=0.62))
            s_add(svg_path_line(bx + 60, 7000, bx + bw - 60, 7000,
                                stroke=st["accent"], stroke_width=2.0,
                                stroke_opacity=0.72))
            for ncx, ncy in node_centers:
                half = FABRIC_NODE_SIZE / 2
                s_add(svg_rect(ncx - half, ncy - half, FABRIC_NODE_SIZE, FABRIC_NODE_SIZE,
                               fill="#f9f6ff", stroke=st["stroke"], stroke_width=1.5, rx=1.8))
                for t in (0.235, 0.5, 0.765):
                    s_add(svg_path_line(ncx - half + 16, ncy - half + FABRIC_NODE_SIZE * t,
                                        ncx + half - 16, ncy - half + FABRIC_NODE_SIZE * t,
                                        stroke=st["accent"], stroke_width=1.0, stroke_opacity=0.7))
                    s_add(svg_path_line(ncx - half + FABRIC_NODE_SIZE * t,
                                        ncy - half + 16,
                                        ncx - half + FABRIC_NODE_SIZE * t,
                                        ncy + half - 16,
                                        stroke=st["accent"], stroke_width=1.0, stroke_opacity=0.7))
            continue

        # Logic block: standard-cell pattern across the base, then subblocks.
        s_add(svg_rect(bx, by, bw, bh, fill="url(#patCells)"))
        for sb in block["subblocks"]:
            x, y, w, h = sb["x"], sb["y"], sb["w"], sb["h"]
            if sb["fill"] == "rf":
                st_rf = st
                s_add(svg_rect(x, y, w, h, fill=st_rf["fill"], fill_opacity=0.55))
                for ox, oy in rf_leaf_origins(sb):
                    lw, lh = sb["leaf_w"], sb["leaf_h"]
                    s_add(svg_rect(ox, oy, lw, lh, fill="#c6dde3" if block["category"] == "pcore" else "#cfe6df",
                                   stroke=st["stroke"], stroke_width=0.95, rx=1.0))
                    s_add(svg_rect(ox, oy, lw, lh, fill="url(#patRf)"))
                s_add(svg_rect(x, y, w, h, fill="none", stroke=st["stroke"],
                               stroke_width=1.2, rx=1.0))
            else:
                s_add(svg_rect(x, y, w, h, fill="#ffffff", fill_opacity=0.27,
                               stroke=st["stroke"], stroke_width=1.05,
                               stroke_opacity=0.68, rx=1.0))

    # ---- Power mesh (over blocks, subtle) ----
    for k in range(13):
        pos = 1000 + k * 800
        s_add(svg_rect(pos - 7, 700, 14, 10600, fill="#bf8c32", fill_opacity=0.20))
        s_add(svg_rect(700, pos - 7, 10600, 14, fill="#bf8c32", fill_opacity=0.20))

    # ---- Connectors, fabric nodes, memory bus, ports ----
    for b in blocks:
        cx = b["x"] + b["w"] / 2
        if b["id"] in ("pcore0", "pcore1", "ecore0", "ecore1", "sys"):
            y0, y1 = 7300, 7500
        elif b["id"] in ("mmu", "periph", "memctrl", "iotest"):
            y0, y1 = 6500, 6700
        else:
            continue
        for off in (-16, 16):
            s_add(svg_path_line(cx + off, y0, cx + off, y1, stroke="#6b55a0",
                                stroke_width=1.6, stroke_opacity=0.75))
        for py in (y0, y1):
            s_add(svg_rect(cx - 50, py - 15, 100, 30, fill="#3f4f56", fill_opacity=0.88, rx=1))

    # Memory channel lines.
    bus_lines = [
        (7200, 4900, 7200, 4800), (3300, 4800, 7200, 4800),
        (3300, 4800, 3300, 4700), (7200, 4800, 7200, 4700),
        (6000, 4800, 6000, 1650), (5900, 3750, 6100, 3750),
        (5900, 1650, 6100, 1650),
    ]
    for x1, y1, x2, y2 in bus_lines:
        s_add(svg_path_line(x1, y1, x2, y2, stroke="#96691f", stroke_width=2.1,
                            stroke_opacity=0.78, stroke_linecap="square"))
    for orient, px_, py_ in [("h", 7200, 4900), ("h", 3300, 4700), ("h", 7200, 4700),
                             ("v", 5900, 3750), ("v", 6100, 3750),
                             ("v", 5900, 1650), ("v", 6100, 1650)]:
        if orient == "h":
            s_add(svg_rect(px_ - 50, py_ - 15, 100, 30, fill="#6f501d", rx=1))
        else:
            s_add(svg_rect(px_ - 15, py_ - 50, 30, 100, fill="#6f501d", rx=1))

    # ---- Pads and alignment marks ----
    for pad in pads:
        kind = pad["kind"]
        if kind == "power":
            fill, stroke = "#e0b058", "#6e4d12"
        elif kind == "ground":
            fill, stroke = "#b9bab3", "#4f5655"
        else:
            fill, stroke = "#b8c8cd", "#344c56"
        s_add(svg_rect(pad["x"] - PAD_SIZE / 2, pad["y"] - PAD_SIZE / 2,
                       PAD_SIZE, PAD_SIZE, fill=fill, stroke=stroke,
                       stroke_width=1.0, rx=1.7))

    for ccx, ccy in align_centers():
        ax, ay = ccx - ALIGN_SIZE / 2, ccy - ALIGN_SIZE / 2
        for rect in frame_rects_um(ax, ay, ALIGN_SIZE, ALIGN_SIZE, 14):
            s_add(svg_rect(*rect, fill="#3d4b51", fill_opacity=0.85))
        s_add(svg_rect(ax + 10, ay + 50, 100, 20, fill="#3d4b51", fill_opacity=0.85))
        s_add(svg_rect(ax + 50, ay + 10, 20, 100, fill="#3d4b51", fill_opacity=0.85))

    parts.extend(shape_parts)

    # ---- Text labels ----
    # Block titles (above each top edge, in the 200 um channel).
    for block in blocks:
        if block["category"] == "fabric":
            continue
        st = CATEGORY_STYLE[block["category"]]
        title = block["title"]
        max_w = block["w"] * SVG_SCALE - 2
        fs = fit_font(title, max_w, max_size=8.8, min_size=6.6, factor=0.60, pad=0.0)
        tx = sx(block["x"]) + 1.5
        ty = sy(block["y"] + block["h"]) - 4.6
        add(svg_text(tx, ty, title, size=fs, fill=st["ink"], weight="700", halo=True,
                     halo_width=2.4, halo_color="#f5f1e7" if block["category"] != "ram" else "#f3efe5"))

    # Fabric title centered in the gap between the P1 and E0 nodes.
    fst = CATEGORY_STYLE["fabric"]
    add(svg_text(sx(6075), sy(7000) + 3.3, "Cluster fabric / NoC", size=9.4,
                 fill=fst["ink"], anchor="middle", weight="700", halo=True, halo_width=3.0))

    # Subblock labels.
    for block in blocks:
        st = CATEGORY_STYLE[block["category"]]
        for sb in block["subblocks"]:
            wpx = sb["w"] * SVG_SCALE
            hpx = sb["h"] * SVG_SCALE
            cx_px = sx(sb["x"] + sb["w"] / 2)
            cy_px = sy(sb["y"] + sb["h"] / 2)
            label = sb["label"]
            sub = sb.get("sub")
            if block["category"] == "ram":
                fill, ink = "#4a340b", "#3d2b08"
                halo_color = "#f2dda9"
            elif sb["fill"] == "rf":
                fill, ink = st["ink"], st["ink"]
                halo_color = "#e9f1f2"
            else:
                fill, ink = st["ink"], st["ink"]
                halo_color = "#fbf9f3"
            fs_l = fit_font(label, wpx, max_size=10.4, min_size=6.5, factor=0.60, pad=8.0)
            if sub:
                fs_s = fit_font(sub, wpx, max_size=min(8.1, fs_l * 0.84), min_size=6.0,
                                factor=0.57, pad=8.0)
                add(svg_text(cx_px, cy_px - 1.0, label, size=fs_l, fill=fill,
                             anchor="middle", weight="700", halo=True, halo_width=2.8,
                             halo_color=halo_color))
                add(svg_text(cx_px, cy_px + 9.4, sub, size=fs_s, fill=ink,
                             anchor="middle", weight="500", halo=True, halo_width=2.6,
                             halo_color=halo_color, opacity=0.88))
            else:
                add(svg_text(cx_px, cy_px + 3.2, label, size=fs_l, fill=fill,
                             anchor="middle", weight="600", halo=True, halo_width=2.8,
                             halo_color=halo_color))

    # Pad labels: top/bottom rotated -90, left/right horizontal.
    for pad in pads:
        cx_px, cy_px = sx(pad["x"]), sy(pad["y"])
        name = pad["net"]
        if pad["side"] in ("bottom", "top"):
            fs = min(5.8, fit_font(name, 44, max_size=5.8, min_size=4.8, factor=0.60, pad=2.0))
            add(svg_text(cx_px, cy_px, name, size=fs, fill="#1d2c32", anchor="middle",
                         weight="600", halo=True, halo_width=1.7, halo_color="#f5efe2",
                         transform=f"rotate(-90 {fnum(cx_px)} {fnum(cy_px)})"))
        else:
            fs = min(5.8, fit_font(name, 86, max_size=5.8, min_size=4.8, factor=0.60, pad=2.0))
            add(svg_text(cx_px, cy_px + 2.0, name, size=fs, fill="#1d2c32", anchor="middle",
                         weight="600", halo=True, halo_width=1.7, halo_color="#f5efe2"))

    # ---- Right-hand panel ----
    panel_x, panel_y, panel_w, panel_h = 1275, 160, 445, 1140
    add(f'<rect x="{panel_x}" y="{panel_y}" width="{panel_w}" height="{panel_h}" '
        f'rx="10" fill="#fffdf8" stroke="#d6cfbf" stroke-width="1.2"/>')
    lx, rx = 1297, 1698
    M = "DejaVu Sans Mono, SFMono-Regular, Consolas, monospace"
    section_fill = "#7a7466"

    def section(y: float, title: str, divider_y: float | None = None) -> None:
        add(svg_text(lx, y, title, size=9.8, fill=section_fill, weight="700", spacing=1.15))
        if divider_y is not None:
            add(f'<line x1="{lx}" y1="{fnum(divider_y)}" x2="{rx}" y2="{fnum(divider_y)}" '
                f'stroke="#e2dccf" stroke-width="1"/>')

    section(195, "DIE SUMMARY", 377)
    summary = [
        ("Die", die_line.replace("  \u00b7  ", " \u00b7 ")),
        ("Block field", f"{field_info['width_um'] / 1000:.1f} \u00d7 "
                        f"{field_info['height_um'] / 1000:.1f} mm \u00b7 "
                        f"{field_info['area_mm2']:.2f} mm\u00b2"),
        ("Placed blocks", f"{areas['blocks']:.2f} mm\u00b2 \u00b7 {len(blocks)} blocks"),
        ("CPU cluster", f"{cluster['p_cores']}\u00d7 P-core {cluster['p_strands_per_core']}-strand + "
                        f"{cluster['e_cores']}\u00d7 E-core {cluster['e_strands_per_core']}-strand = "
                        f"{cluster['total_hardware_threads']} threads"),
        ("Shared RAM", f"{cluster['ram_slices']} \u00d7 {cluster['ram_slice_mib']} MiB = "
                       f"{cluster['ram_total_mib']} MiB"),
        ("Pad ring", f"{pads_info['count']} pads \u00b7 {pads_info['pitch_um']} \u00b5m pitch"),
        ("GDSII units", f"{gds_info['database_unit_nm']} nm DBU \u00b7 {die_dbu:,} DBU square"),
    ]
    y = 222
    for label, value in summary:
        add(svg_text(lx, y, label, size=10.2, fill="#6e685d"))
        add(svg_text(rx, y, value, size=10.1, fill="#1c2b31", anchor="end", weight="700"))
        y += 23

    section(401, "AREA ALLOCATION", 482)
    block_field = areas["block_field"]
    segments = [
        ("Shared RAM", areas["ram"], "#d9a441"),
        ("CPU cores", areas["cpu_cores"], "#4a97a8"),
        ("Other logic", areas["other_logic"], "#8e7cbc"),
        ("Channels / halo", areas["channels_and_halo"], "#ddd6c7"),
    ]
    bar_x, bar_y, bar_w, bar_h = lx, 411, rx - lx, 16
    x_cur = bar_x
    gap = 1.2
    for i, (_, value, color) in enumerate(segments):
        seg_w = bar_w * (value / block_field) - (gap if i < len(segments) - 1 else 0)
        add(f'<rect x="{fnum(x_cur)}" y="{bar_y}" width="{fnum(seg_w)}" height="{bar_h}" '
            f'fill="{color}" rx="1.5"/>')
        x_cur += seg_w + gap
    for i, (name, value, color) in enumerate(segments):
        col = i % 2
        row = i // 2
        sx_ = lx if col == 0 else 1505
        yy = 448 + row * 18
        add(f'<rect x="{sx_}" y="{fnum(yy - 8.5)}" width="9" height="9" rx="2" fill="{color}"/>')
        add(svg_text(sx_ + 14, yy, name, size=9.4, fill="#3d494d", weight="600"))
        add(svg_text(sx_ + 184, yy, f"{value:.2f} mm\u00b2 ({100 * value / block_field:.1f}%)",
                     size=9.2, fill="#5e665f", anchor="end"))

    section(506, "MAP LEGEND", 618)
    legend_items = [
        ("pcore", "P-core (Kestrel T2M)"), ("ram", "Shared RAM macro"),
        ("ecore", "E-core (2-strand)"), ("fabric", "Cluster fabric / NoC"),
        ("system", "Clock, reset & PMU"), ("mmu", "Micro-MMU"),
        ("periph", "Peripherals"), ("memctrl", "Memory controller"),
        ("iotest", "I/O & test"), ("pattern", "RF / SRAM array pattern"),
    ]
    for i, (cat, name) in enumerate(legend_items):
        col = i % 2
        row = i // 2
        x_ = lx if col == 0 else 1505
        yy = 530 + row * 18
        if cat == "pattern":
            add(f'<rect x="{x_}" y="{fnum(yy - 8.5)}" width="11" height="11" rx="2" '
                f'fill="#e8c97c" stroke="#7a591d" stroke-width="0.9"/>')
            add(f'<rect x="{x_}" y="{fnum(yy - 8.5)}" width="11" height="11" rx="2" fill="url(#patBits)"/>')
        else:
            st = CATEGORY_STYLE[cat]
            add(f'<rect x="{x_}" y="{fnum(yy - 8.5)}" width="11" height="11" rx="2" '
                f'fill="{st["fill"]}" stroke="{st["stroke"]}" stroke-width="1.1"/>')
        add(svg_text(x_ + 16, yy, name, size=9.4, fill="#3b474b"))

    section(642, "GDSII LAYER MAP", 790)
    layer_items = LAYER_DEFS
    for i, (num, dt, name) in enumerate(layer_items):
        col = i // 7
        row = i % 7
        x_ = lx if col == 0 else 1505
        yy = 666 + row * 18
        add(svg_text(x_, yy, f"{num:>2}", size=9.2, fill="#8a5f1c", weight="700", family=M))
        add(svg_text(x_ + 22, yy, name, size=9.0, fill="#455156"))

    section(814, "FILES", 922)
    file_rows = [
        ("die/thingmabob.gds", "GDSII stream"),
        ("die/thingmabob.svg", "SVG preview"),
        ("die/thingmabob.die.json", "JSON manifest"),
        ("tools/gen_die.py", "generator"),
        ("tests/die_check.py", "independent check"),
    ]
    for i, (fname, desc) in enumerate(file_rows):
        yy = 838 + i * 17
        add(svg_text(lx, yy, fname, size=8.6, fill="#24343a", family=M, weight="600"))
        add(svg_text(1505, yy, desc, size=9.1, fill="#72746c"))

    # Status box.
    box_x, box_y, box_w, box_h = 1287, 940, 421, 334
    add(f'<rect x="{box_x}" y="{box_y}" width="{box_w}" height="{box_h}" rx="8" '
        f'fill="#fbf2dc" stroke="#d5ad63" stroke-width="1.1"/>')
    tx = 1304
    add(svg_text(tx, 972, "ILLUSTRATIVE FLOORPLAN", size=10.0, fill="#8a5f1c",
                 weight="700", spacing=0.9))
    body = [
        "Generated from the THMB-1000 target specification.",
        "Not synthesized, placed, routed, DRC/LVS checked,",
        "or tapeout-ready. No foundry PDK was used.",
        "Macro sizes, pad ring and layer map are illustrative.",
        "RTL prototype instantiates one 4-strand P-core;",
        "this map shows the 2P + 2E target cluster.",
    ]
    for i, line in enumerate(body):
        add(svg_text(tx, 998 + i * 19, line, size=9.7, fill="#4f4a3d"))
    add(f'<line x1="{tx}" y1="1118" x2="1691" y2="1118" stroke="#e2cf9f" stroke-width="1"/>')
    facts = [
        ("Top cell", gds_info["top_cell"], True),
        ("Structures", f"{gds_info['structure_count']} (1 top + "
                       f"{gds_info['structure_count'] - 1} leaf cells)", False),
        ("Pads / RAM", f"{pads_info['count']} pads \u00b7 "
                       f"{gds_info['counts']['sram_bank_refs']} SRAM banks", False),
        ("Rebuild", "make die", True),
        ("Verify", "make die-check", True),
    ]
    for i, (label, value, mono) in enumerate(facts):
        yy = 1142 + i * 21
        add(svg_text(tx, yy, label, size=9.3, fill="#7a6a4c"))
        add(svg_text(1425, yy, value, size=9.2, fill="#3e382b", weight="600",
                     family=M if mono else None))
    add(svg_text(tx, 1254, "See die/README.md for the layer map and block table.",
                 size=9.0, fill="#7a6a4c"))

    # ---- Footer ----
    add(f'<line x1="{SVG_DX}" y1="1322" x2="1720" y2="1322" stroke="#cfc7b7" stroke-width="1"/>')
    add(svg_text(SVG_DX, 1343, "SCALE", size=8.6, fill="#7a7466", weight="700", spacing=1.2))
    for i in range(2):
        add(f'<rect x="{SVG_DX + i * 95}" y="1352" width="95" height="6" '
            f'fill="{"#17262c" if i == 0 else "#fbf9f3"}" stroke="#17262c" stroke-width="0.8"/>')
    add(svg_text(SVG_DX, 1376, "0", size=8.5, fill="#5a655f", anchor="middle"))
    add(svg_text(SVG_DX + 95, 1376, "1 mm", size=8.5, fill="#5a655f", anchor="middle"))
    add(svg_text(SVG_DX + 190, 1376, "2 mm", size=8.5, fill="#5a655f", anchor="middle"))

    fx_text = 350
    add(svg_text(fx_text, 1350,
                 "Illustrative architectural floorplan for Thingmabob THMB-1000 (Kestrel T2M, T2M ISA v2.0).",
                 size=11.4, fill="#2f3d42", weight="600"))
    add(svg_text(fx_text, 1372,
                 "Not synthesized, placed, routed, DRC/LVS checked, or tapeout-ready. No foundry PDK was used.",
                 size=10.2, fill="#5b6564"))
    add(svg_text(fx_text, 1394,
                 f"GDSII: die/thingmabob.gds \u00b7 {die_dbu:,} \u00d7 {die_dbu:,} DBU at "
                 f"{gds_info['database_unit_nm']} nm \u00b7 top cell {gds_info['top_cell']} \u00b7 "
                 f"generated by {manifest['generator']}.",
                 size=9.0, fill="#6e6a60", family="DejaVu Sans Mono, SFMono-Regular, Consolas, monospace"))
    add(svg_text(1720, 1350, "THMB-1000  \u00b7  rev 1.0", size=10.0, fill="#7a7466",
                 anchor="end", weight="600"))

    # Pad color key in the free right-hand side of the footer.
    pad_key = [
        ("VDD", "#e0b058", "#6e4d12"),
        ("VSS", "#b9bab3", "#4f5655"),
        ("signal", "#b8c8cd", "#344c56"),
    ]
    key_x = 1580.0
    for name, fill, stroke in pad_key:
        add(f'<rect x="{fnum(key_x)}" y="1367" width="9" height="9" rx="2" '
            f'fill="{fill}" stroke="{stroke}" stroke-width="0.9"/>')
        add(svg_text(key_x + 13, 1376, name, size=8.8, fill="#5b6564", weight="600"))
        key_x += 9 + 4 + max(18.0, len(name) * 5.2) + 12
    add("</svg>")
    return "\n".join(parts) + "\n"


# ---------------------------------------------------------------------------
# Manifest
# ---------------------------------------------------------------------------

def area_mm2(w: float, h: float) -> float:
    return round(w * h / 1_000_000, 6)


def build_manifest(blocks: list[dict[str, Any]], pads: list[dict[str, Any]],
                   structures: dict[str, list[tuple[Any, ...]]],
                   stats: dict[str, Any]) -> dict[str, Any]:
    block_entries = []
    for b in blocks:
        sub_entries = []
        for sb in b["subblocks"]:
            entry = {
                "label": sb["label"], "x_um": sb["x"], "y_um": sb["y"],
                "width_um": sb["w"], "height_um": sb["h"],
                "area_mm2": area_mm2(sb["w"], sb["h"]), "fill": sb["fill"],
            }
            if "sub" in sb:
                entry["sub"] = sb["sub"]
            if "leaf" in sb:
                entry["leaf"] = sb["leaf"]
                entry["leaf_count"] = sb.get("cols", 1) * sb.get("rows", 1)
                entry["leaf_width_um"] = sb["leaf_w"]
                entry["leaf_height_um"] = sb["leaf_h"]
                entry["leaf_cols"] = sb.get("cols", 1)
                entry["leaf_rows"] = sb.get("rows", 1)
                entry["leaf_gap_x_um"] = sb.get("gap_x", 0)
                entry["leaf_gap_y_um"] = sb.get("gap_y", 0)
            sub_entries.append(entry)
        block_entries.append({
            "id": b["id"], "title": b["title"], "gds_label": b["gds_label"],
            "category": b["category"], "x_um": b["x"], "y_um": b["y"],
            "width_um": b["w"], "height_um": b["h"],
            "area_mm2": area_mm2(b["w"], b["h"]),
            "subblocks": sub_entries,
        })

    top = structures[TOP_CELL]
    ref_counts = Counter(el[1] for el in top if el[0] == "sref")
    top_texts = [el[4] for el in top if el[0] == "text"]
    top_boundaries = [el for el in top if el[0] == "boundary"]

    total_block_area = round(sum(b["area_mm2"] for b in block_entries), 4)
    ram_area = round(sum(b["area_mm2"] for b in block_entries if b["category"] == "ram"), 4)
    cpu_area = round(sum(b["area_mm2"] for b in block_entries
                         if b["category"] in ("pcore", "ecore")), 4)
    other_area = round(total_block_area - ram_area - cpu_area, 4)
    field_area = area_mm2(BLOCK_FIELD[2], BLOCK_FIELD[3])
    core_area = area_mm2(CORE_BOUNDARY[2], CORE_BOUNDARY[3])

    pad_entries = [
        {"pin": p["pin"], "side": p["side"], "net": p["net"], "kind": p["kind"],
         "x_um": p["x"], "y_um": p["y"]}
        for p in pads
    ]
    rf_macro_refs = ref_counts.get("THMB_RF_MACRO", 0)
    rf_small_refs = ref_counts.get("THMB_RF_SMALL", 0)
    sram_refs = ref_counts.get("THMB_SRAM_BANK", 0)
    std_refs = ref_counts.get("THMB_STD_TILE", 0)

    return {
        "name": "Thingmabob THMB-1000",
        "cpu": "Kestrel T2M",
        "isa": "T2M ISA v2.0 (SPARC V9 base integer subset + T2M mobile extensions)",
        "generator": "tools/gen_die.py",
        "status": "illustrative architectural floorplan; not synthesized, placed, routed, DRC/LVS checked, or tapeout-ready",
        "units": {"user_unit": "um", "database_unit": "nm", "database_unit_m": 1e-9},
        "svg": {"viewBox": [0, 0, SVG_W, SVG_H], "width_px": SVG_W, "height_px": SVG_H},
        "die": {"width_um": DIE_W, "height_um": DIE_H, "area_mm2": area_mm2(DIE_W, DIE_H)},
        "core_boundary": {"x_um": CORE_BOUNDARY[0], "y_um": CORE_BOUNDARY[1],
                          "width_um": CORE_BOUNDARY[2], "height_um": CORE_BOUNDARY[3],
                          "area_mm2": core_area},
        "block_field": {"x_um": BLOCK_FIELD[0], "y_um": BLOCK_FIELD[1],
                        "width_um": BLOCK_FIELD[2], "height_um": BLOCK_FIELD[3],
                        "area_mm2": field_area},
        "cluster": {
            "p_cores": 2, "p_strands_per_core": 4,
            "e_cores": 2, "e_strands_per_core": 2,
            "total_hardware_threads": 12,
            "ram_slices": 4, "ram_slice_mib": 16,
            "ram_banks": 32, "ram_bank_mib": 2, "ram_total_mib": 64,
        },
        "blocks": block_entries,
        "fabric": {
            "x_um": 700, "y_um": 6700, "width_um": 10600, "height_um": 600,
            "node_centers_um": [[x, FABRIC_NODE_Y + FABRIC_NODE_SIZE // 2]
                                for x in FABRIC_NODE_XS],
            "node_size_um": FABRIC_NODE_SIZE,
        },
        "align_marks_um": [[cx, cy] for cx, cy in align_centers()],
        "align_size_um": ALIGN_SIZE,
        "area_summary_mm2": {
            "die": area_mm2(DIE_W, DIE_H),
            "core_boundary": core_area,
            "block_field": field_area,
            "blocks": total_block_area,
            "channels_and_halo": round(field_area - total_block_area, 4),
            "ram": ram_area,
            "cpu_cores": cpu_area,
            "other_logic": other_area,
        },
        "pads": {
            "count": len(pads), "per_side": PADS_PER_SIDE, "pitch_um": PAD_PITCH,
            "size_um": PAD_SIZE, "center_offset_um": PAD_CENTER,
            "power": sum(1 for p in pads if p["kind"] == "power"),
            "ground": sum(1 for p in pads if p["kind"] == "ground"),
            "signal": sum(1 for p in pads if p["kind"] == "signal"),
            "nets": pad_entries,
        },
        "layers": [{"layer": n, "datatype": d, "name": name} for n, d, name in LAYER_DEFS],
        "gds": {
            "library": LIB_NAME, "top_cell": TOP_CELL, "version": GDS_VERSION,
            "user_unit_um": 1.0, "database_unit_nm": 1,
            "database_unit_per_user_unit": DBU_PER_UM,
            "database_unit_in_m": 1e-9,
            "structures": list(structures.keys()),
            "structure_count": len(structures),
            "counts": {
                "std_tile_refs": std_refs,
                "rf_macro_refs": rf_macro_refs,
                "rf_small_refs": rf_small_refs,
                "sram_bank_refs": sram_refs,
                "fabric_node_refs": ref_counts.get("THMB_FABRIC_NODE", 0),
                "signal_pad_refs": ref_counts.get("THMB_PAD_SIG", 0),
                "power_pad_refs": ref_counts.get("THMB_PAD_PWR", 0),
                "align_refs": ref_counts.get("THMB_ALIGN", 0),
                "total_srefs": sum(ref_counts.values()),
            },
            "top_boundaries": len(top_boundaries),
            "top_texts": len(top_texts),
            "ports": stats["ports"],
            "bus_segments": stats["bus_segments"],
            "port_rects_um": [list(r) for r in stats["port_rects"]],
            "layer25_rects_um": [list(r) for r in stats["layer25_rects"]],
            "memory_bus_rects_um": [list(r) for r in stats["memory_bus_rects"]],
            "layer20_blocks": sum(1 for el in top_boundaries
                                  if el[1] == L_BLOCK),
        },
        "files": {
            "gds": "thingmabob.gds", "svg": "thingmabob.svg",
            "manifest": "thingmabob.die.json", "generator": "tools/gen_die.py",
            "checker": "tests/die_check.py",
        },
    }


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def generate(out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    pads = build_pads()
    blocks = build_blocks()
    node_centers = [(x, FABRIC_NODE_Y + FABRIC_NODE_SIZE // 2) for x in FABRIC_NODE_XS]

    structures = make_leaf_structures()
    top, stats = build_top_structure(blocks, pads, node_centers)
    structures[TOP_CELL] = top

    gds = serialize_gds(structures)
    manifest = build_manifest(blocks, pads, structures, stats)
    svg = build_svg(blocks, pads, node_centers, manifest)

    (out_dir / "thingmabob.gds").write_bytes(gds)
    (out_dir / "thingmabob.svg").write_text(svg, encoding="utf-8", newline="\n")
    (out_dir / "thingmabob.die.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8", newline="\n")

    print(f"Wrote {out_dir / 'thingmabob.gds'} ({len(gds):,} bytes)")
    print(f"Wrote {out_dir / 'thingmabob.svg'} ({len(svg):,} bytes)")
    print(f"Wrote {out_dir / 'thingmabob.die.json'}")
    print(f"Die: {DIE_W} x {DIE_H} um; {len(blocks)} blocks; "
          f"{len(pads)} pads; {manifest['gds']['counts']['sram_bank_refs']} SRAM banks; "
          f"{manifest['gds']['counts']['std_tile_refs']} tile refs; "
          f"{manifest['gds']['counts']['total_srefs']} total SREFs")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate the THMB-1000 GDSII die file and preview.")
    parser.add_argument("--out-dir", default="die", type=Path,
                        help="output directory (default: die)")
    args = parser.parse_args(argv)
    generate(args.out_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
