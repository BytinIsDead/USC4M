#!/usr/bin/env python3
"""Independent checker for the THMB-1000 die file, SVG preview and manifest.

Usage: python3 tests/die_check.py [die_dir]

It parses the binary GDSII stream without importing the generator, validates
record framing, units, structures, references, bounds, layers and labels,
then checks the manifest and SVG preview against the parsed GDS data.
"""

from __future__ import annotations

import json
import math
import re
import struct
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

EXPECTED_DIE_DBU = 12_000_000
TOP_CELL = "THINGMABOB_DIE"
LIB_NAME = "THINGMABOB_THMB1000"
LEAF_CELLS = [
    "THMB_STD_TILE", "THMB_RF_MACRO", "THMB_RF_SMALL", "THMB_SRAM_BANK",
    "THMB_FABRIC_NODE", "THMB_PAD_SIG", "THMB_PAD_PWR", "THMB_ALIGN",
]
ALL_STRUCTURES = LEAF_CELLS + [TOP_CELL]

# Record type -> (expected data type, name, allowed payload lengths in bytes or None)
RECORD_SPECS = {
    0x00: (0x02, "HEADER", (2,)),
    0x01: (0x02, "BGNLIB", (24,)),
    0x02: (0x06, "LIBNAME", None),
    0x03: (0x05, "UNITS", (16,)),
    0x04: (0x00, "ENDLIB", (0,)),
    0x05: (0x02, "BGNSTR", (24,)),
    0x06: (0x06, "STRNAME", None),
    0x07: (0x00, "ENDSTR", (0,)),
    0x08: (0x00, "BOUNDARY", (0,)),
    0x0A: (0x00, "SREF", (0,)),
    0x0C: (0x00, "TEXT", (0,)),
    0x0D: (0x02, "LAYER", (2,)),
    0x0E: (0x02, "DATATYPE", (2,)),
    0x10: (0x03, "XY", None),
    0x11: (0x00, "ENDEL", (0,)),
    0x12: (0x06, "SNAME", None),
    0x16: (0x02, "TEXTTYPE", (2,)),
    0x19: (0x06, "STRING", None),
}

# Layers required by the manifest layer map (datatypes are all 0).
EXPECTED_LAYERS = {0, 10, 20, 21, 22, 23, 24, 25, 30, 40, 41, 42, 50, 60}


class CheckError(Exception):
    pass


def need(condition: bool, message: str) -> None:
    if not condition:
        raise CheckError(message)


def parse_real8(raw: bytes) -> float:
    need(len(raw) == 8, "GDSII real8 must be 8 bytes")
    sign = -1.0 if raw[0] & 0x80 else 1.0
    exponent = (raw[0] & 0x7F) - 64
    mantissa = int.from_bytes(raw[1:], "big") / float(1 << 56)
    return sign * mantissa * (16.0 ** exponent)


def decode_ascii(raw: bytes) -> str:
    need(len(raw) % 2 == 0, "ASCII payload must have even length")
    if raw.endswith(b"\x00"):
        raw = raw[:-1]
    need(b"\x00" not in raw, "unexpected NUL inside ASCII payload")
    try:
        text = raw.decode("ascii")
    except UnicodeDecodeError as exc:
        raise CheckError(f"non-ASCII GDSII string: {exc}") from exc
    need(all(32 <= ord(ch) <= 126 for ch in text), "non-printable character in GDSII string")
    return text


def read_records(data: bytes) -> list[tuple[int, int, bytes, int]]:
    records: list[tuple[int, int, bytes, int]] = []
    pos = 0
    n = len(data)
    need(n > 0, "GDSII file is empty")
    while pos < n:
        need(n - pos >= 4, f"truncated GDSII record header at offset {pos}")
        reclen, rt, dt = struct.unpack_from(">HBB", data, pos)
        need(reclen >= 4, f"record length {reclen} < 4 at offset {pos}")
        need(reclen % 2 == 0, f"odd record length {reclen} at offset {pos}")
        need(pos + reclen <= n, f"record at offset {pos} runs past end of file")
        payload = data[pos + 4: pos + reclen]
        need(rt in RECORD_SPECS, f"unknown/unexpected record type 0x{rt:02x} at offset {pos}")
        exp_dt, name, lengths = RECORD_SPECS[rt]
        need(dt == exp_dt, f"{name} record has data type 0x{dt:02x}, expected 0x{exp_dt:02x}")
        if lengths is not None:
            need(len(payload) in lengths,
                 f"{name} payload length {len(payload)} not in {lengths}")
        if dt == 0x02:
            need(len(payload) % 2 == 0, f"{name} int2 payload not aligned")
        elif dt == 0x03:
            need(len(payload) % 4 == 0, f"{name} int4 payload not aligned")
        elif dt == 0x05:
            need(len(payload) % 8 == 0, f"{name} real8 payload not aligned")
        elif dt == 0x06:
            decode_ascii(payload)  # validates encoding and padding
        records.append((rt, dt, payload, pos))
        pos += reclen
    need(records and records[-1][0] == 0x04, "GDSII file does not end with ENDLIB")
    return records


def rec_name(rt: int) -> str:
    return RECORD_SPECS[rt][1]


def parse_gds(data: bytes) -> dict:
    records = read_records(data)
    i = 0

    def expect(rt: int) -> bytes:
        nonlocal i
        need(i < len(records), f"unexpected end of GDSII records, expected {rec_name(rt)}")
        got_rt, _, payload, off = records[i]
        need(got_rt == rt, f"at offset {off}: expected {rec_name(rt)}, got {rec_name(got_rt)}")
        i += 1
        return payload

    header = expect(0x00)
    version = struct.unpack(">h", header)[0]
    need(version == 600, f"GDSII version {version}, expected 600")
    bgnlib = expect(0x01)
    need(len(struct.unpack(">12h", bgnlib)) == 12, "BGNLIB must hold 12 int2 values")
    libname = decode_ascii(expect(0x02))
    need(libname == LIB_NAME, f"library name {libname!r}, expected {LIB_NAME!r}")
    units_raw = expect(0x03)
    unit_user = parse_real8(units_raw[:8])
    unit_m = parse_real8(units_raw[8:])
    need(math.isclose(unit_user, 0.001, rel_tol=1e-12, abs_tol=1e-15),
         f"first UNITS value {unit_user!r}, expected 0.001")
    need(math.isclose(unit_m, 1e-9, rel_tol=1e-12, abs_tol=1e-18),
         f"second UNITS value {unit_m!r}, expected 1e-9")
    need(math.isclose(unit_m / unit_user, 1e-6, rel_tol=1e-12),
         "UNITS do not describe 1 nm database unit with 1 um user unit")

    structures: dict[str, dict] = {}
    while True:
        need(i < len(records), "missing ENDLIB")
        rt, _, payload, off = records[i]
        if rt == 0x04:
            need(payload == b"", "ENDLIB must have no payload")
            i += 1
            break
        need(rt == 0x05, f"at offset {off}: expected BGNSTR or ENDLIB, got {rec_name(rt)}")
        i += 1
        need(len(payload) == 24, "BGNSTR payload must be 24 bytes")
        sname = decode_ascii(expect(0x06))
        need(sname not in structures, f"duplicate structure {sname!r}")
        need(len(sname) <= 32 and re.fullmatch(r"[A-Za-z0-9_?$]+", sname),
             f"invalid GDSII structure name {sname!r}")
        boundaries: list[tuple[int, int, list[tuple[int, int]]]] = []
        srefs: list[tuple[str, tuple[int, int]]] = []
        texts: list[tuple[int, int, tuple[int, int], str]] = []
        while True:
            need(i < len(records), f"structure {sname}: missing ENDSTR")
            rt, _, payload, off = records[i]
            if rt == 0x07:
                need(payload == b"", "ENDSTR must have no payload")
                i += 1
                break
            if rt == 0x08:  # BOUNDARY
                i += 1
                layer = struct.unpack(">h", expect(0x0D))[0]
                dtype = struct.unpack(">h", expect(0x0E))[0]
                xy_raw = expect(0x10)
                need(len(xy_raw) % 8 == 0 and len(xy_raw) >= 32,
                     "BOUNDARY XY must contain at least 4 points")
                coords = struct.unpack(f">{len(xy_raw) // 4}i", xy_raw)
                pts = [(coords[k], coords[k + 1]) for k in range(0, len(coords), 2)]
                need(pts[0] == pts[-1], f"{sname}: boundary polygon is not closed")
                need(len(set(pts)) >= 4, f"{sname}: degenerate boundary polygon")
                expect(0x11)
                boundaries.append((layer, dtype, pts))
            elif rt == 0x0A:  # SREF
                i += 1
                target = decode_ascii(expect(0x12))
                xy_raw = expect(0x10)
                need(len(xy_raw) == 8, "SREF XY must hold exactly one point")
                px, py = struct.unpack(">2i", xy_raw)
                expect(0x11)
                srefs.append((target, (px, py)))
            elif rt == 0x0C:  # TEXT
                i += 1
                layer = struct.unpack(">h", expect(0x0D))[0]
                ttype = struct.unpack(">h", expect(0x16))[0]
                xy_raw = expect(0x10)
                need(len(xy_raw) == 8, "TEXT XY must hold exactly one point")
                px, py = struct.unpack(">2i", xy_raw)
                string = decode_ascii(expect(0x19))
                expect(0x11)
                texts.append((layer, ttype, (px, py), string))
            else:
                raise CheckError(f"unexpected record {rec_name(rt)} inside structure {sname} at offset {off}")
        structures[sname] = {"boundaries": boundaries, "srefs": srefs, "texts": texts}

    need(i == len(records), "trailing records after ENDLIB")
    need(list(structures.keys()) == ALL_STRUCTURES,
         f"structures are {list(structures.keys())}, expected {ALL_STRUCTURES}")
    return {
        "version": version, "library": libname,
        "unit_user": unit_user, "unit_m": unit_m,
        "structures": structures, "record_count": len(records),
    }


def dbu(um: float) -> int:
    return int(round(um * 1000.0))


def rect_dbu(x_um: float, y_um: float, w_um: float, h_um: float) -> tuple[int, int, int, int]:
    x, y = dbu(x_um), dbu(y_um)
    return (x, y, x + dbu(w_um), y + dbu(h_um))


def frame_rects_dbu(x_um: float, y_um: float, w_um: float, h_um: float,
                    t_um: float) -> Counter:
    x, y = dbu(x_um), dbu(y_um)
    w, h, t = dbu(w_um), dbu(h_um), dbu(t_um)
    return Counter([
        (x, y, x + w, y + t),
        (x, y + h - t, x + w, y + h),
        (x, y + t, x + t, y + h - t),
        (x + w - t, y + t, x + w, y + h - t),
    ])


def as_rect(pts: list[tuple[int, int]], context: str) -> tuple[int, int, int, int]:
    xs = sorted({p[0] for p in pts})
    ys = sorted({p[1] for p in pts})
    need(len(xs) == 2 and len(ys) == 2 and len(pts) == 5,
         f"{context}: expected an axis-aligned rectangle boundary")
    return (xs[0], ys[0], xs[1], ys[1])


def manifest_leaf_origins(sb: dict) -> list[tuple[int, int]]:
    lw, lh = sb["leaf_width_um"], sb["leaf_height_um"]
    cols, rows = sb["leaf_cols"], sb["leaf_rows"]
    gx, gy = sb["leaf_gap_x_um"], sb["leaf_gap_y_um"]
    total_w = cols * lw + (cols - 1) * gx
    total_h = rows * lh + (rows - 1) * gy
    x0 = sb["x_um"] + (sb["width_um"] - total_w) // 2
    y0 = sb["y_um"] + (sb["height_um"] - total_h) // 2
    return [(x0 + c * (lw + gx), y0 + r * (lh + gy))
            for r in range(rows) for c in range(cols)]


def check_gds(gds: dict, manifest: dict) -> dict:
    structures = gds["structures"]
    top = structures[TOP_CELL]

    # Every SREF resolves and every structure has geometry.
    for sname, st in structures.items():
        for target, _ in st["srefs"]:
            need(target in structures, f"{sname}: unresolved SREF target {target!r}")
        need(st["boundaries"] or st["srefs"], f"{sname}: empty structure")

    # Layer use and coordinate bounds.
    used_boundary_layers = set()
    used_text_layers = set()
    for sname, st in structures.items():
        for layer, dtype, pts in st["boundaries"]:
            need(dtype == 0, f"{sname}: unexpected datatype {dtype} on layer {layer}")
            need(layer in EXPECTED_LAYERS, f"{sname}: layer {layer} not in layer map")
            used_boundary_layers.add(layer)
            for px, py in pts:
                need(0 <= px <= EXPECTED_DIE_DBU and 0 <= py <= EXPECTED_DIE_DBU,
                     f"{sname}: boundary point ({px}, {py}) outside die")
        for layer, ttype, (px, py), text in st["texts"]:
            need(ttype == 0, f"{sname}: unexpected text type {ttype} on layer {layer}")
            need(layer in EXPECTED_LAYERS, f"{sname}: text layer {layer} not in layer map")
            need(0 <= px <= EXPECTED_DIE_DBU and 0 <= py <= EXPECTED_DIE_DBU,
                 f"{sname}: text point ({px}, {py}) outside die")
            need(len(text) > 0, f"{sname}: empty text string")
            used_text_layers.add(layer)
        for target, (px, py) in st["srefs"]:
            need(0 <= px <= EXPECTED_DIE_DBU and 0 <= py <= EXPECTED_DIE_DBU,
                 f"{sname}: SREF origin ({px}, {py}) outside die")
    need(used_boundary_layers | used_text_layers == EXPECTED_LAYERS,
         f"used layers {sorted(used_boundary_layers | used_text_layers)} != "
         f"expected {sorted(EXPECTED_LAYERS)}")

    # Recursive bounding boxes and placement containment.
    cache: dict[str, tuple[int, int, int, int]] = {}

    def bbox(name: str, stack: tuple[str, ...] = ()) -> tuple[int, int, int, int]:
        if name in cache:
            return cache[name]
        need(name not in stack, f"recursive SREF cycle: {stack + (name,)}")
        st = structures[name]
        xs: list[int] = []
        ys: list[int] = []
        for _, _, pts in st["boundaries"]:
            xs.extend(p[0] for p in pts)
            ys.extend(p[1] for p in pts)
        for target, (px, py) in st["srefs"]:
            bx0, by0, bx1, by1 = bbox(target, stack + (name,))
            xs.extend((bx0 + px, bx1 + px))
            ys.extend((by0 + py, by1 + py))
        need(xs and ys, f"{name}: no geometry")
        box = (min(xs), min(ys), max(xs), max(ys))
        cache[name] = box
        return box

    top_box = bbox(TOP_CELL)
    need(top_box == (0, 0, EXPECTED_DIE_DBU, EXPECTED_DIE_DBU),
         f"top bounding box {top_box}, expected (0, 0, 12000000, 12000000)")
    for target, (px, py) in top["srefs"]:
        bx0, by0, bx1, by1 = bbox(target)
        need(0 <= bx0 + px and bx1 + px <= EXPECTED_DIE_DBU and
             0 <= by0 + py and by1 + py <= EXPECTED_DIE_DBU,
             f"placed {target} at ({px}, {py}) extends outside die")

    # Reference counts.
    ref_counts = Counter(target for target, _ in top["srefs"])
    manifest_counts = manifest["gds"]["counts"]
    expected_map = {
        "std_tile_refs": "THMB_STD_TILE", "rf_macro_refs": "THMB_RF_MACRO",
        "rf_small_refs": "THMB_RF_SMALL", "sram_bank_refs": "THMB_SRAM_BANK",
        "fabric_node_refs": "THMB_FABRIC_NODE", "signal_pad_refs": "THMB_PAD_SIG",
        "power_pad_refs": "THMB_PAD_PWR", "align_refs": "THMB_ALIGN",
    }
    for key, cell in expected_map.items():
        need(manifest_counts[key] == ref_counts[cell],
             f"manifest {key}={manifest_counts[key]} but GDS has {ref_counts[cell]} {cell} refs")
    need(manifest_counts["total_srefs"] == sum(ref_counts.values()),
         "manifest total_srefs does not match GDS")
    need(ref_counts["THMB_PAD_SIG"] + ref_counts["THMB_PAD_PWR"] == 72,
         "expected 72 pad SREFs")
    need(ref_counts["THMB_SRAM_BANK"] == 32, "expected 32 SRAM bank SREFs")
    need(ref_counts["THMB_ALIGN"] == 4, "expected 4 alignment mark SREFs")
    need(ref_counts["THMB_FABRIC_NODE"] == 8, "expected 8 fabric node SREFs")
    need(manifest["gds"]["structure_count"] == len(structures) == 9,
         "expected 9 GDS structures")
    need(manifest["gds"]["structures"] == ALL_STRUCTURES,
         "manifest structure list mismatch")
    need(len(top["texts"]) == manifest["gds"]["top_texts"], "top text count mismatch")

    # Layer 20 block outlines: 14 blocks x 4 frame rectangles.
    layer20 = [b for b in top["boundaries"] if b[0] == 20]
    need(len(layer20) == 56 and manifest["gds"]["layer20_blocks"] == 56,
         f"expected 56 layer-20 block outline rectangles, found {len(layer20)}")
    ports = [b for b in top["boundaries"] if b[0] == 30]
    need(len(ports) == manifest["gds"]["ports"] and len(ports) == 25,
         f"expected 25 port markers, found {len(ports)}")

    # Required top-level texts: all block labels, all subblock labels, all pad nets.
    top_texts = {text for _, _, _, text in top["texts"]}
    for block in manifest["blocks"]:
        need(block["gds_label"] in top_texts,
             f"missing block label {block['gds_label']!r} in GDS top cell")
        for sb in block["subblocks"]:
            need(sb["label"] in top_texts,
                 f"missing subblock label {sb['label']!r} in GDS top cell")
            if "sub" in sb:
                need(sb["sub"] in top_texts,
                     f"missing subblock sublabel {sb['sub']!r} in GDS top cell")
    for pad in manifest["pads"]["nets"]:
        need(pad["net"] in top_texts, f"missing pad label {pad['net']!r} in GDS top cell")
    for required in ("THINGMABOB THMB-1000", "UART0", "TIMER0", "SYSINFO", "GPIO",
                     "FINISHER", "4-entry Micro-MMU", "Clock / PLL"):
        need(required in top_texts, f"missing required GDS text {required!r}")

    # Geometry: rebuild every expected top-level rectangle from the manifest.
    actual_rects: dict[int, Counter] = {}
    for layer, dtype, pts in top["boundaries"]:
        rect = as_rect(pts, f"top layer {layer}")
        actual_rects.setdefault(layer, Counter())[rect] += 1

    expected20: Counter = Counter()
    for block in manifest["blocks"]:
        expected20 += frame_rects_dbu(block["x_um"], block["y_um"],
                                      block["width_um"], block["height_um"], 12)
    need(sum(expected20.values()) == 56, "manifest should describe 56 block frame rectangles")
    need(actual_rects.get(20, Counter()) == expected20,
         "layer-20 block frames do not match manifest block rectangles")
    need(manifest["gds"]["layer20_blocks"] == sum(actual_rects[20].values()) == 56,
         "layer-20 block outline count mismatch")

    expected23: Counter = Counter()
    for block in manifest["blocks"]:
        for sb in block["subblocks"]:
            expected23 += frame_rects_dbu(sb["x_um"], sb["y_um"],
                                          sb["width_um"], sb["height_um"], 10)
    need(sum(expected23.values()) == 324, "manifest should describe 324 subblock frame rectangles")
    need(actual_rects.get(23, Counter()) == expected23,
         "layer-23 subblock frames do not match manifest subblocks")

    expected25: Counter = Counter()
    for x, y, w, h in manifest["gds"]["layer25_rects_um"]:
        expected25[rect_dbu(x, y, w, h)] += 1
    need(actual_rects.get(25, Counter()) == expected25,
         "layer-25 fabric/connector/bus rectangles do not match manifest")
    mem_bus: Counter = Counter()
    for x, y, w, h in manifest["gds"]["memory_bus_rects_um"]:
        mem_bus[rect_dbu(x, y, w, h)] += 1
    need(len(manifest["gds"]["memory_bus_rects_um"]) == manifest["gds"]["bus_segments"] == 7,
         "manifest memory bus segment count mismatch")
    need(all(expected25.get(rect, 0) >= count for rect, count in mem_bus.items()),
         "memory bus rectangles are not present in layer 25")

    expected30: Counter = Counter()
    for x, y, w, h in manifest["gds"]["port_rects_um"]:
        expected30[rect_dbu(x, y, w, h)] += 1
    need(actual_rects.get(30, Counter()) == expected30,
         "layer-30 port rectangles do not match manifest")
    need(len(manifest["gds"]["port_rects_um"]) == manifest["gds"]["ports"] == 25,
         "manifest port marker count mismatch")
    need(manifest["gds"]["top_boundaries"] == len(top["boundaries"]),
         "manifest top_boundaries count mismatch")

    # Exact SREF verification: every leaf type and origin must match the manifest.
    expected_srefs: Counter = Counter()
    pad_size = manifest["pads"]["size_um"]
    for pad in manifest["pads"]["nets"]:
        leaf = "THMB_PAD_SIG" if pad["kind"] == "signal" else "THMB_PAD_PWR"
        origin = (dbu(pad["x_um"] - pad_size / 2), dbu(pad["y_um"] - pad_size / 2))
        expected_srefs[(leaf, origin)] += 1
    for block in manifest["blocks"]:
        for sb in block["subblocks"]:
            if "leaf" not in sb:
                continue
            for key in ("leaf_width_um", "leaf_height_um", "leaf_cols", "leaf_rows",
                        "leaf_gap_x_um", "leaf_gap_y_um"):
                need(key in sb, f"subblock {sb['label']!r} missing {key}")
            origins = manifest_leaf_origins(sb)
            need(len(origins) == sb["leaf_count"],
                 f"subblock {sb['label']!r}: leaf_count does not match grid metadata")
            for ox, oy in origins:
                expected_srefs[(sb["leaf"], (dbu(ox), dbu(oy)))] += 1
    fabric = manifest["fabric"]
    fsize = fabric["node_size_um"]
    for cx, cy in fabric["node_centers_um"]:
        expected_srefs[("THMB_FABRIC_NODE",
                         (dbu(cx - fsize // 2), dbu(cy - fsize // 2)))] += 1
    asize = manifest["align_size_um"]
    for cx, cy in manifest["align_marks_um"]:
        expected_srefs[("THMB_ALIGN", (dbu(cx - asize / 2), dbu(cy - asize / 2)))] += 1

    actual_non_tile = Counter((target, xy) for target, xy in top["srefs"]
                              if target != "THMB_STD_TILE")
    need(actual_non_tile == expected_srefs,
         "leaf SREF types/origins do not match manifest pads, macros, nodes and marks")
    need(set(ref_counts) <= set(LEAF_CELLS), "top cell references unknown leaf structure")

    # Every standard-cell tile must sit on the grid derived from logic subblocks.
    expected_tiles: Counter = Counter()
    for block in manifest["blocks"]:
        for sb in block["subblocks"]:
            if sb["fill"] != "logic":
                continue
            inner_w = sb["width_um"] - 48
            inner_h = sb["height_um"] - 48
            cols = inner_w // 100
            rows = inner_h // 20
            need(cols > 0 and rows > 0, f"logic subblock {sb['label']!r} too small for tiles")
            x0 = sb["x_um"] + 24 + (inner_w - cols * 100) // 2
            y0 = sb["y_um"] + 24 + (inner_h - rows * 20) // 2
            for r in range(rows):
                for c in range(cols):
                    expected_tiles[(dbu(x0 + c * 100), dbu(y0 + r * 20))] += 1
    actual_tiles = Counter(xy for target, xy in top["srefs"] if target == "THMB_STD_TILE")
    need(sum(expected_tiles.values()) == 16676,
         f"expected 16,676 standard-cell tiles, derived {sum(expected_tiles.values())}")
    need(actual_tiles == expected_tiles,
         "standard-cell tile SREF origins do not match manifest logic subblocks")
    need(manifest_counts["std_tile_refs"] == sum(expected_tiles.values()),
         "manifest std_tile_refs mismatch")

    return {"top_text_count": len(top["texts"])}


def rects_overlap(a: dict, b: dict) -> bool:
    return (a["x_um"] < b["x_um"] + b["width_um"] and
            b["x_um"] < a["x_um"] + a["width_um"] and
            a["y_um"] < b["y_um"] + b["height_um"] and
            b["y_um"] < a["y_um"] + a["height_um"])


def check_manifest(manifest: dict) -> dict:
    need(manifest["name"] == "Thingmabob THMB-1000", "manifest name mismatch")
    need(manifest["cpu"] == "Kestrel T2M", "manifest CPU mismatch")
    need(manifest["status"].startswith("illustrative architectural floorplan"),
         "manifest status must state that the floorplan is illustrative")
    need(manifest["units"] == {"user_unit": "um", "database_unit": "nm",
                               "database_unit_m": 1e-9}, "manifest units mismatch")
    need(manifest["die"] == {"width_um": 12000, "height_um": 12000, "area_mm2": 144.0},
         "manifest die size mismatch")
    core = manifest["core_boundary"]
    need((core["x_um"], core["y_um"], core["width_um"], core["height_um"]) ==
         (640, 640, 10720, 10720), "core boundary geometry mismatch")
    need(math.isclose(core["area_mm2"], 10720 * 10720 / 1e6, rel_tol=0, abs_tol=1e-9),
         "core boundary area mismatch")
    field = manifest["block_field"]
    need((field["x_um"], field["y_um"], field["width_um"], field["height_um"]) ==
         (700, 700, 10600, 10600), "block field geometry mismatch")
    need(math.isclose(field["area_mm2"], 10600 * 10600 / 1e6, rel_tol=0, abs_tol=1e-9),
         "block field area mismatch")

    blocks = manifest["blocks"]
    need(len(blocks) == 14, f"expected 14 blocks, found {len(blocks)}")
    fx, fy, fw, fh = (field["x_um"], field["y_um"], field["width_um"], field["height_um"])
    for block in blocks:
        need(block["x_um"] >= fx and block["y_um"] >= fy and
             block["x_um"] + block["width_um"] <= fx + fw and
             block["y_um"] + block["height_um"] <= fy + fh,
             f"block {block['id']} outside block field")
        need(math.isclose(block["area_mm2"],
                          block["width_um"] * block["height_um"] / 1e6,
                          abs_tol=1e-9), f"block {block['id']} area mismatch")
        for sb in block["subblocks"]:
            need(sb["x_um"] >= block["x_um"] and sb["y_um"] >= block["y_um"] and
                 sb["x_um"] + sb["width_um"] <= block["x_um"] + block["width_um"] and
                 sb["y_um"] + sb["height_um"] <= block["y_um"] + block["height_um"],
                 f"subblock {sb['label']!r} outside {block['id']}")
            need(math.isclose(sb["area_mm2"],
                              sb["width_um"] * sb["height_um"] / 1e6,
                              abs_tol=1e-9),
                 f"subblock {sb['label']!r} area mismatch")
        for i, a in enumerate(block["subblocks"]):
            for b in block["subblocks"][i + 1:]:
                need(not rects_overlap(a, b),
                     f"subblocks {a['label']!r} and {b['label']!r} overlap in {block['id']}")
    for i, a in enumerate(blocks):
        for b in blocks[i + 1:]:
            need(not rects_overlap(a, b),
                 f"blocks {a['id']} and {b['id']} overlap")

    categories = Counter(b["category"] for b in blocks)
    need(categories == {"pcore": 2, "ecore": 2, "ram": 4, "system": 1, "fabric": 1,
                        "mmu": 1, "periph": 1, "memctrl": 1, "iotest": 1},
         f"unexpected block categories {dict(categories)}")
    ids = [b["id"] for b in blocks]
    need(len(set(ids)) == 14, "duplicate block ids")
    for b in blocks:
        need(len(b["subblocks"]) > 0 or b["id"] == "fabric",
             f"block {b['id']} has no subblocks")
        for sb in b["subblocks"]:
            need(sb["fill"] in ("logic", "rf", "sram"),
                 f"unknown subblock fill {sb['fill']!r}")
            if "leaf" in sb:
                for key in ("leaf_width_um", "leaf_height_um", "leaf_cols", "leaf_rows",
                            "leaf_gap_x_um", "leaf_gap_y_um", "leaf_count"):
                    need(key in sb, f"subblock {sb['label']!r} missing {key}")

    # Cluster and memory expectations.
    cluster = manifest["cluster"]
    need(cluster["p_cores"] == 2 and cluster["p_strands_per_core"] == 4 and
         cluster["e_cores"] == 2 and cluster["e_strands_per_core"] == 2 and
         cluster["total_hardware_threads"] == 12, "cluster thread counts mismatch")
    need(cluster["ram_slices"] == 4 and cluster["ram_slice_mib"] == 16 and
         cluster["ram_total_mib"] == 64 and cluster["ram_bank_mib"] == 2,
         "cluster RAM totals mismatch")

    ram_slices = [b for b in blocks if b["category"] == "ram"]
    for slice_ in ram_slices:
        banks = [sb for sb in slice_["subblocks"] if sb["fill"] == "sram"]
        need(len(banks) == 8, f"{slice_['id']} does not have 8 SRAM banks")
        for bank in banks:
            need(bank.get("leaf") == "THMB_SRAM_BANK" and bank.get("leaf_count") == 1,
                 "RAM bank leaf metadata mismatch")
            need((bank["width_um"], bank["height_um"]) == (1200, 800),
                 "RAM bank dimensions mismatch")
    need(sum(len([sb for sb in b["subblocks"] if sb["fill"] == "sram"]) for b in ram_slices) == 32,
         "expected 32 banks across four RAM slices")

    rf_macro = sum(sb.get("leaf_count", 0)
                   for b in blocks if b["category"] == "pcore"
                   for sb in b["subblocks"] if sb["fill"] == "rf")
    rf_small = sum(sb.get("leaf_count", 0)
                   for b in blocks if b["category"] == "ecore"
                   for sb in b["subblocks"] if sb["fill"] == "rf")
    need(rf_macro == 8, f"expected 8 THMB_RF_MACRO instances, manifest says {rf_macro}")
    need(rf_small == 4, f"expected 4 THMB_RF_SMALL instances, manifest says {rf_small}")
    need(manifest["gds"]["counts"]["rf_macro_refs"] == 8 and
         manifest["gds"]["counts"]["rf_small_refs"] == 4, "RF reference counts mismatch")

    # Areas.
    areas = manifest["area_summary_mm2"]
    total_blocks = round(sum(b["area_mm2"] for b in blocks), 4)
    ram_area = round(sum(b["area_mm2"] for b in ram_slices), 4)
    cpu_area = round(sum(b["area_mm2"] for b in blocks
                         if b["category"] in ("pcore", "ecore")), 4)
    other_area = round(total_blocks - ram_area - cpu_area, 4)
    need(areas["die"] == 144.0 and areas["core_boundary"] == 114.9184, "die/core area mismatch")
    need(areas["block_field"] == 112.36, "block field area mismatch")
    need(math.isclose(areas["blocks"], total_blocks, abs_tol=1e-9) and
         math.isclose(areas["blocks"], 97.16, abs_tol=1e-9), "block area sum mismatch")
    need(math.isclose(areas["channels_and_halo"], 112.36 - total_blocks, abs_tol=1e-9),
         "channel/halo area mismatch")
    need(math.isclose(areas["ram"], ram_area, abs_tol=1e-9) and
         math.isclose(areas["ram"], 39.52, abs_tol=1e-9), "RAM area mismatch")
    need(math.isclose(areas["cpu_cores"], cpu_area, abs_tol=1e-9) and
         math.isclose(areas["cpu_cores"], 29.52, abs_tol=1e-9), "CPU area mismatch")
    need(math.isclose(areas["other_logic"], other_area, abs_tol=1e-9) and
         math.isclose(areas["other_logic"], 28.12, abs_tol=1e-9), "other logic area mismatch")

    # Pads.
    pads = manifest["pads"]
    nets = pads["nets"]
    need(pads["count"] == len(nets) == 72, "pad count mismatch")
    need(pads["per_side"] == 18 and pads["pitch_um"] == 600, "pad ring pitch mismatch")
    signal_nets = [p["net"] for p in nets if p["kind"] == "signal"]
    need(len(signal_nets) == len(set(signal_nets)) == 30,
         "expected 30 unique signal pad nets")
    need([p["pin"] for p in nets] == list(range(1, 73)), "pad pins are not 1..72")
    positions = [900 + i * 600 for i in range(18)]
    for pad in nets:
        idx = (pad["pin"] - 1) % 18
        if pad["side"] == "bottom":
            expect_xy = (positions[idx], 300)
        elif pad["side"] == "right":
            expect_xy = (11700, positions[idx])
        elif pad["side"] == "top":
            expect_xy = (positions[17 - idx], 11700)
        elif pad["side"] == "left":
            expect_xy = (300, positions[17 - idx])
        else:
            raise CheckError(f"unknown pad side {pad['side']!r}")
        need((pad["x_um"], pad["y_um"]) == expect_xy,
             f"pad {pad['pin']} {pad['net']} at wrong coordinates")
        kind = "power" if pad["net"].startswith("VDD") else (
            "ground" if pad["net"] == "VSS" else "signal")
        need(pad["kind"] == kind, f"pad {pad['net']} kind mismatch")
    need(pads["power"] == sum(1 for p in nets if p["kind"] == "power"), "power pad count mismatch")
    need(pads["ground"] == sum(1 for p in nets if p["kind"] == "ground"), "ground pad count mismatch")
    need(pads["signal"] == sum(1 for p in nets if p["kind"] == "signal"), "signal pad count mismatch")
    need(pads["power"] + pads["ground"] + pads["signal"] == 72, "pad kind totals mismatch")
    need(pads["power"] + pads["ground"] == 42 and pads["signal"] == 30,
         "expected 42 power/ground pads and 30 signal pads")

    # Fabric nodes, alignment marks and GDS metadata.
    fabric = manifest["fabric"]
    need(fabric["node_size_um"] == 180, "fabric node size mismatch")
    need(len(fabric["node_centers_um"]) == 8, "expected 8 fabric nodes")
    need([c[0] for c in fabric["node_centers_um"]] ==
         [1500, 2050, 4100, 4950, 7200, 8800, 10000, 10500],
         "fabric node x positions mismatch")
    need(manifest["align_size_um"] == 120 and len(manifest["align_marks_um"]) == 4,
         "alignment mark manifest mismatch")
    gds_meta = manifest["gds"]
    need(gds_meta["ports"] == len(gds_meta["port_rects_um"]) == 25,
         "port marker manifest mismatch")
    need(gds_meta["bus_segments"] == len(gds_meta["memory_bus_rects_um"]) == 7,
         "memory bus manifest mismatch")
    need(len(gds_meta["layer25_rects_um"]) == 30, "layer-25 manifest rectangle count mismatch")
    need(gds_meta["top_boundaries"] == 485 and gds_meta["top_texts"] == 229,
         "top-level GDS element count manifest mismatch")

    # Layer map.
    need(len(manifest["layers"]) == 14, "expected 14 layer definitions")
    need({entry["layer"] for entry in manifest["layers"]} == EXPECTED_LAYERS,
         "manifest layer map mismatch")
    need(all(entry["datatype"] == 0 for entry in manifest["layers"]),
         "all layer datatypes must be 0")

    return {"blocks": len(blocks), "subblocks": sum(len(b["subblocks"]) for b in blocks),
            "pads": len(nets), "area_blocks": total_blocks,
            "area_channels": areas["channels_and_halo"]}


def check_svg(svg_path: Path, manifest: dict) -> dict:
    need(svg_path.exists(), f"missing {svg_path}")
    try:
        tree = ET.parse(svg_path)
    except ET.ParseError as exc:
        raise CheckError(f"SVG XML parse error: {exc}") from exc
    root = tree.getroot()
    ns = "{http://www.w3.org/2000/svg}"
    need(root.tag == ns + "svg", "SVG root element is not <svg>")
    need(root.attrib.get("viewBox") == "0 0 1800 1450", f"unexpected SVG viewBox {root.attrib.get('viewBox')!r}")
    need(root.attrib.get("width") == "1800" and root.attrib.get("height") == "1450",
         "SVG pixel size mismatch")
    tags = [el.tag.split("}")[-1] for el in root.iter()]
    need("script" not in tags, "SVG must not contain script elements")
    for el in root.iter():
        for key, value in el.attrib.items():
            if key.endswith("href"):
                need(not value.startswith(("http://", "https://", "//")),
                     f"SVG contains external reference {value!r}")
    ids = [el.attrib["id"] for el in root.iter() if "id" in el.attrib]
    need(len(ids) == len(set(ids)), "SVG contains duplicate ids")
    for pattern_id in ("patCells", "patBits", "patRf"):
        need(pattern_id in ids, f"SVG missing pattern {pattern_id}")

    texts = []
    for el in root.iter():
        if el.tag == ns + "text":
            value = " ".join("".join(el.itertext()).split())
            texts.append(value)
    text_set = set(texts)
    combined = "\n".join(texts)

    for pad in manifest["pads"]["nets"]:
        need(pad["net"] in text_set, f"SVG missing pad label {pad['net']!r}")
    for block in manifest["blocks"]:
        need(block["title"] in text_set, f"SVG missing block title {block['title']!r}")
    required_exact = ["ILLUSTRATIVE FLOORPLAN", "make die", "make die-check",
                      "tools/gen_die.py", "tests/die_check.py",
                      "die/thingmabob.gds", "die/thingmabob.die.json"]
    for item in required_exact:
        need(item in text_set, f"SVG missing required text {item!r}")
    for item in ("Not synthesized", "tapeout-ready", "No foundry PDK",
                 "97.16 mm\u00b2", "64 MiB", "12 threads", "72 pads",
                 "THMB-1000", "Kestrel T2M", "T2M ISA v2.0"):
        need(item in combined, f"SVG text missing {item!r}")
    need("&amp;" not in combined and "&lt;" not in combined,
         "SVG text contains literal entity markup")
    return {"texts": len(texts), "elements": sum(1 for _ in root.iter())}


def main(argv: list[str]) -> int:
    die_dir = Path(argv[1]) if len(argv) > 1 else Path("die")
    gds_path = die_dir / "thingmabob.gds"
    svg_path = die_dir / "thingmabob.svg"
    man_path = die_dir / "thingmabob.die.json"
    try:
        for path in (gds_path, svg_path, man_path):
            need(path.exists(), f"missing {path}")
        gds_bytes = gds_path.read_bytes()
        manifest = json.loads(man_path.read_text(encoding="utf-8"))
        gds = parse_gds(gds_bytes)
        man_info = check_manifest(manifest)
        gds_info = check_gds(gds, manifest)
        svg_info = check_svg(svg_path, manifest)
    except (CheckError, json.JSONDecodeError, OSError, KeyError, TypeError, ValueError) as exc:
        print(f"FAIL  die check: {exc}", file=sys.stderr)
        return 1

    print(f"PASS  GDSII stream: {gds['library']} v{gds['version']}, "
          f"{len(gds['structures'])} structures, {gds['record_count']:,} records, "
          f"{len(gds_bytes):,} bytes, units 0.001 um / 1 nm")
    print(f"PASS  Floorplan: {man_info['blocks']} blocks, {man_info['subblocks']} subblocks, "
          f"{man_info['pads']} pads, {man_info['area_blocks']:.2f} mm2 placed, "
          f"{man_info['area_channels']:.2f} mm2 channels, no overlaps")
    print(f"PASS  GDS hierarchy: {manifest['gds']['counts']['total_srefs']:,} SREFs "
          f"({manifest['gds']['counts']['std_tile_refs']:,} tiles, "
          f"{manifest['gds']['counts']['sram_bank_refs']} SRAM banks, "
          f"{manifest['gds']['counts']['rf_macro_refs'] + manifest['gds']['counts']['rf_small_refs']} RF macros, "
          f"{manifest['gds']['counts']['signal_pad_refs'] + manifest['gds']['counts']['power_pad_refs']} pads, "
          f"{manifest['gds']['counts']['fabric_node_refs']} fabric nodes, "
          f"{manifest['gds']['counts']['align_refs']} align marks)")
    print(f"PASS  SVG preview and manifest match: {svg_info['texts']} text elements, "
          f"{svg_info['elements']} SVG elements, {gds_info['top_text_count']} GDS labels")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
