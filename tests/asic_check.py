#!/usr/bin/env python3
"""Validate the real LibreLane/OpenROAD ASIC GDSII die artifacts.

Checks the GDSII stream independently of the flow tools, the manifest hashes
and geometry, the rendered dieshot PNG, and the archived signoff reports.
"""

from __future__ import annotations

import hashlib
import json
import math
import struct
import sys
import xml.etree.ElementTree as ET
import zlib
from pathlib import Path

RT_HEADER = 0x00
RT_BGNLIB = 0x01
RT_LIBNAME = 0x02
RT_UNITS = 0x03
RT_ENDLIB = 0x04
RT_BGNSTR = 0x05
RT_STRNAME = 0x06
RT_ENDSTR = 0x07
RT_BOUNDARY = 0x08
RT_PATH = 0x09
RT_SREF = 0x0A
RT_AREF = 0x0B
RT_TEXT = 0x0C
RT_LAYER = 0x0D
RT_DATATYPE = 0x0E
RT_WIDTH = 0x0F
RT_XY = 0x10
RT_ENDEL = 0x11
RT_SNAME = 0x12
RT_COLROW = 0x13
RT_NODE = 0x15
RT_STRANS = 0x1A
RT_MAG = 0x1B
RT_ANGLE = 0x1C
RT_BOX = 0x2D
RT_BOXTYPE = 0x2E

# Sky130 layers drawn by tools/render_asic_dieshot.py.
RENDER_LAYERS = {
    (64, 20), (64, 44), (65, 20), (65, 44), (66, 20), (66, 44),
    (67, 20), (67, 44), (68, 20), (68, 44), (69, 20), (69, 44),
    (70, 20), (70, 44), (71, 20), (71, 44), (72, 20), (75, 20),
}


class CheckError(Exception):
    pass


def fail(msg: str) -> None:
    raise CheckError(msg)


def parse_real8(raw: bytes) -> float:
    if len(raw) != 8:
        fail("bad REAL8 length")
    sign = -1.0 if raw[0] & 0x80 else 1.0
    exp = (raw[0] & 0x7F) - 64
    mant = int.from_bytes(raw[1:], "big")
    return sign * mant * (16.0 ** (exp - 14))


def read_records(data: bytes):
    pos = 0
    n = len(data)
    while pos < n:
        if n - pos < 4:
            fail(f"truncated GDS record at {pos}")
        reclen, rt, dt = struct.unpack_from(">HBB", data, pos)
        if reclen < 4 or reclen % 2 or pos + reclen > n:
            fail(f"bad GDS record at {pos}: length {reclen}")
        yield rt, dt, data[pos + 4:pos + reclen], pos
        pos += reclen


def parse_xy(payload: bytes):
    if len(payload) % 8:
        fail("XY payload size is not a multiple of 8")
    v = struct.unpack(f">{len(payload) // 4}i", payload)
    return [(v[i], v[i + 1]) for i in range(0, len(v), 2)]


def ascii_name(payload: bytes) -> str:
    return payload.rstrip(b"\x00").decode("ascii")


def parse_gds(data: bytes) -> dict:
    recs = read_records(data)
    try:
        rt, dt, p, off = next(recs)
    except StopIteration:
        fail("empty GDS file")
    if rt != RT_HEADER or len(p) != 2:
        fail("missing HEADER")
    version = struct.unpack(">h", p)[0]
    rt, dt, p, off = next(recs)
    if rt != RT_BGNLIB or len(p) != 24:
        fail("missing BGNLIB")
    rt, dt, p, off = next(recs)
    if rt != RT_LIBNAME:
        fail("missing LIBNAME")
    library = ascii_name(p)
    rt, dt, p, off = next(recs)
    if rt != RT_UNITS or len(p) != 16:
        fail("missing UNITS")
    user_unit = parse_real8(p[:8])
    unit_m = parse_real8(p[8:])
    structures = {}
    while True:
        try:
            rt, dt, p, off = next(recs)
        except StopIteration:
            fail("missing ENDLIB")
        if rt == RT_ENDLIB:
            if off + 4 != len(data):
                fail("trailing bytes after ENDLIB")
            break
        if rt != RT_BGNSTR:
            fail(f"expected BGNSTR at {off}")
        rt, dt, p, off = next(recs)
        if rt != RT_STRNAME:
            fail("BGNSTR without STRNAME")
        sname = ascii_name(p)
        if sname in structures:
            fail(f"duplicate structure {sname}")
        el = []
        counts = {"boundaries": 0, "paths": 0, "boxes": 0, "srefs": 0,
                  "arefs": 0, "texts": 0, "nodes": 0}
        while True:
            try:
                rt, dt, p, off = next(recs)
            except StopIteration:
                fail(f"structure {sname} missing ENDSTR")
            if rt == RT_ENDSTR:
                break
            if rt in (RT_BOUNDARY, RT_PATH, RT_SREF, RT_AREF, RT_TEXT, RT_NODE, RT_BOX):
                kind = rt
                layer = None
                dtype = 0
                width = 0
                xy = None
                target = None
                colrow = None
                strans = 0
                mag = 1.0
                angle = 0.0
                while True:
                    try:
                        ert, edt, ep, eo = next(recs)
                    except StopIteration:
                        fail(f"{sname}: unterminated element")
                    if ert == RT_ENDEL:
                        break
                    if ert == RT_LAYER:
                        layer = struct.unpack(">h", ep)[0]
                    elif ert in (RT_DATATYPE, RT_BOXTYPE):
                        dtype = struct.unpack(">h", ep)[0]
                    elif ert == RT_XY:
                        xy = parse_xy(ep)
                    elif ert == RT_WIDTH:
                        width = struct.unpack(">i", ep)[0]
                    elif ert == RT_SNAME:
                        target = ascii_name(ep)
                    elif ert == RT_COLROW:
                        colrow = struct.unpack(">2h", ep)
                    elif ert == RT_STRANS:
                        strans = struct.unpack(">H", ep)[0]
                    elif ert == RT_MAG:
                        mag = parse_real8(ep)
                    elif ert == RT_ANGLE:
                        angle = parse_real8(ep)
                if kind == RT_BOUNDARY:
                    el.append(("boundary", layer, dtype, xy))
                    counts["boundaries"] += 1
                elif kind == RT_BOX:
                    el.append(("boundary", layer, dtype, xy))
                    counts["boxes"] += 1
                elif kind == RT_PATH:
                    el.append(("path", layer, dtype, xy, width))
                    counts["paths"] += 1
                elif kind == RT_SREF:
                    el.append(("sref", target, xy[0], bool(strans & 0x8000), mag, angle))
                    counts["srefs"] += 1
                elif kind == RT_AREF:
                    el.append(("aref", target, xy[:3], colrow, bool(strans & 0x8000), mag, angle))
                    counts["arefs"] += 1
                elif kind == RT_TEXT:
                    counts["texts"] += 1
                else:
                    counts["nodes"] += 1
        structures[sname] = {"elements": el, "counts": counts}
    return {"version": version, "library": library, "user_unit": user_unit,
            "unit_m": unit_m, "structures": structures}


def mat_mul(a, b):
    a0, a1, a2, a3, atx, aty = a
    b0, b1, b2, b3, btx, bty = b
    return (a0 * b0 + a2 * b1, a1 * b0 + a3 * b1,
            a0 * b2 + a2 * b3, a1 * b2 + a3 * b3,
            a0 * btx + a2 * bty + atx, a1 * btx + a3 * bty + aty)


def local_matrix(reflect, mag, angle, tx, ty):
    rad = math.radians(angle)
    ca, sa = math.cos(rad), math.sin(rad)
    sy = -1.0 if reflect else 1.0
    return (ca * mag, sa * mag, -sa * mag * sy, ca * mag * sy, tx, ty)


def transform_point(m, x, y):
    return m[0] * x + m[2] * y, m[1] * x + m[3] * y


def merge_bounds(a, b):
    if a is None:
        return b
    if b is None:
        return a
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


def geometry_bounds(parsed: dict, top: str) -> tuple[float, float, float, float]:
    structs = parsed["structures"]
    cache = {}
    active = set()

    def lin_mul(a, b):
        return (a[0] * b[0] + a[2] * b[1],
                a[1] * b[0] + a[3] * b[1],
                a[0] * b[2] + a[2] * b[3],
                a[1] * b[2] + a[3] * b[3])

    def local_bounds(cell: str, lin):
        key = (cell, tuple(round(x, 9) for x in lin))
        if key in cache:
            return cache[key]
        if cell in active:
            fail(f"recursive SREF cycle at {cell}")
        if cell not in structs:
            fail(f"missing referenced cell {cell}")
        active.add(cell)
        result = None
        for el in structs[cell]["elements"]:
            kind = el[0]
            if kind == "boundary":
                xy = el[3]
                if xy:
                    xs = [lin[0] * x + lin[2] * y for x, y in xy]
                    ys = [lin[1] * x + lin[3] * y for x, y in xy]
                    result = merge_bounds(result, (min(xs), min(ys), max(xs), max(ys)))
            elif kind == "path":
                xy, width = el[3], el[4]
                if xy:
                    xs = [lin[0] * x + lin[2] * y for x, y in xy]
                    ys = [lin[1] * x + lin[3] * y for x, y in xy]
                    scale = math.hypot(lin[0], lin[1])
                    half = abs(width) * scale / 2.0
                    result = merge_bounds(result, (min(xs) - half, min(ys) - half,
                                                   max(xs) + half, max(ys) + half))
            elif kind == "sref":
                target, pos, reflect, mag, angle = el[1], el[2], el[3], el[4], el[5]
                tx, ty = transform_point(lin, pos[0], pos[1])
                child_m = local_matrix(reflect, mag, angle, 0.0, 0.0)
                child_lin = lin_mul(lin, child_m)
                cb = local_bounds(target, child_lin)
                if cb is not None:
                    result = merge_bounds(result, (cb[0] + tx, cb[1] + ty,
                                                   cb[2] + tx, cb[3] + ty))
            elif kind == "aref":
                target, xy, colrow, reflect, mag, angle = el[1], el[2], el[3], el[4], el[5], el[6]
                cols, rows = colrow
                if cols > 0 and rows > 0 and len(xy) >= 3:
                    p0, p1, p2 = xy[:3]
                    dcx, dcy = (p1[0] - p0[0]) / cols, (p1[1] - p0[1]) / cols
                    drx, dry = (p2[0] - p0[0]) / rows, (p2[1] - p0[1]) / rows
                    child_lin = lin_mul(lin, local_matrix(reflect, mag, angle, 0.0, 0.0))
                    cb = local_bounds(target, child_lin)
                    if cb is not None:
                        for r in range(rows):
                            for c in range(cols):
                                px = p0[0] + c * dcx + r * drx
                                py = p0[1] + c * dcy + r * dry
                                tx, ty = transform_point(lin, px, py)
                                result = merge_bounds(result, (cb[0] + tx, cb[1] + ty,
                                                               cb[2] + tx, cb[3] + ty))
        active.remove(cell)
        cache[key] = result
        return result

    b = local_bounds(top, (1.0, 0.0, 0.0, 1.0))
    if b is None:
        fail("top cell has no geometry")
    return b


def flattened_layer_counts(parsed: dict, top: str) -> tuple[dict[str, int], int]:
    structs = parsed["structures"]
    cache = {}

    def cell_data(cell: str):
        if cell in cache:
            return cache[cell]
        if cell not in structs:
            fail(f"missing referenced cell {cell}")
        local: dict[tuple[int, int], int] = {}
        total_bound = 0
        refs: list[tuple[str, int]] = []
        for el in structs[cell]["elements"]:
            if el[0] in ("boundary", "path"):
                key = (el[1], el[2])
                local[key] = local.get(key, 0) + 1
                if el[0] == "boundary":
                    total_bound += 1
            elif el[0] == "sref":
                refs.append((el[1], 1))
            elif el[0] == "aref":
                cols, rows = el[3]
                refs.append((el[1], max(0, cols) * max(0, rows)))
        counts = dict(local)
        boundaries = total_bound
        for target, times in refs:
            cc, cb = cell_data(target)
            for k, v in cc.items():
                counts[k] = counts.get(k, 0) + v * times
            boundaries += cb * times
        for k in local:
            counts[k] = counts.get(k, 0)
        cache[cell] = (counts, boundaries)
        return cache[cell]

    counts, boundaries = cell_data(top)
    return {f"{l}/{d}": v for (l, d), v in sorted(counts.items())}, boundaries


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def read_png(path: Path):
    data = path.read_bytes()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        fail("dieshot is not a PNG")
    pos = 8
    idat = bytearray()
    meta = {}
    width = height = depth = ctype = None
    seen_end = False
    while pos < len(data):
        if pos + 12 > len(data):
            fail("truncated PNG chunk")
        length = struct.unpack_from(">I", data, pos)[0]
        typ = data[pos + 4:pos + 8]
        payload = data[pos + 8:pos + 8 + length]
        crc = struct.unpack_from(">I", data, pos + 8 + length)[0]
        if zlib.crc32(typ + payload) & 0xFFFFFFFF != crc:
            fail(f"bad PNG CRC in {typ!r}")
        pos += 12 + length
        if typ == b"IHDR":
            width, height, depth, ctype, comp, filt, inter = struct.unpack(">IIBBBBB", payload)
            if (depth, ctype, comp, filt, inter) != (8, 2, 0, 0, 0):
                fail("dieshot PNG must be 8-bit RGB without interlace")
        elif typ == b"tEXt":
            k, _, v = payload.partition(b"\x00")
            meta[k.decode("latin-1")] = v.decode("latin-1")
        elif typ == b"IDAT":
            idat += payload
        elif typ == b"IEND":
            seen_end = True
            break
    if not seen_end:
        fail("PNG missing IEND")
    if pos != len(data):
        fail("trailing bytes after PNG IEND")
    if width is None or height is None:
        fail("PNG missing IHDR")
    raw = zlib.decompress(bytes(idat))
    stride = width * 3
    if len(raw) != (stride + 1) * height:
        fail("PNG decompressed size mismatch")
    out = bytearray(width * height * 3)
    prev = bytearray(stride)
    for y in range(height):
        f = raw[y * (stride + 1)]
        row = bytearray(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
        if f == 0:
            pass
        elif f == 1:
            for i in range(stride):
                a = row[i - 3] if i >= 3 else 0
                row[i] = (row[i] + a) & 255
        elif f == 2:
            for i in range(stride):
                row[i] = (row[i] + prev[i]) & 255
        elif f == 3:
            for i in range(stride):
                a = row[i - 3] if i >= 3 else 0
                row[i] = (row[i] + ((a + prev[i]) >> 1)) & 255
        elif f == 4:
            for i in range(stride):
                a = row[i - 3] if i >= 3 else 0
                b = prev[i]
                c = prev[i - 3] if i >= 3 else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pr = a if pa <= pb and pa <= pc else b if pb <= pc else c
                row[i] = (row[i] + pr) & 255
        else:
            fail(f"unknown PNG filter {f}")
        out[y * stride:(y + 1) * stride] = row
        prev = row
    return width, height, out, meta


def check(artifact_dir: Path) -> list[str]:
    lines = []
    root = artifact_dir.resolve().parent
    manifest_path = artifact_dir / "thingmabob.die.json"
    if not manifest_path.is_file():
        fail(f"missing manifest {manifest_path}")
    man = json.loads(manifest_path.read_text())
    if man.get("schema") != "thingmabob-asic-die-1":
        fail("unexpected manifest schema")

    inputs = man.get("inputs", {})
    for key in ("rtl", "flow_config", "constraints_sdc"):
        entry = inputs.get(key)
        if not entry:
            fail(f"manifest missing inputs.{key}")
        p = root / entry["path"]
        if not p.is_file():
            fail(f"missing input {entry['path']}")
        if sha256_file(p) != entry["sha256"]:
            fail(f"input hash mismatch: {entry['path']}")

    gds_rel = man["gds"]["file"]
    gds_path = artifact_dir / gds_rel
    if not gds_path.is_file():
        fail(f"missing GDS {gds_path}")
    gds_bytes = gds_path.read_bytes()
    gds_sha = hashlib.sha256(gds_bytes).hexdigest()
    if gds_sha != man["gds"]["sha256"]:
        fail("GDS SHA-256 mismatch")
    if len(gds_bytes) != man["gds"]["bytes"]:
        fail("GDS byte count mismatch")
    parsed = parse_gds(gds_bytes)
    g = man["gds"]
    top_name = g["top_cell"]
    if top_name not in parsed["structures"]:
        fail(f"missing top cell {top_name}")
    if not top_name or any(tok in top_name.lower() for tok in ("sram", "fpga")):
        fail(f"top cell name {top_name!r} is not allowed")
    leaf_cells = [n for n in parsed["structures"] if n != top_name]
    if not leaf_cells:
        fail("GDS has no standard-cell leaf structures")
    for name in leaf_cells:
        low = name.lower()
        if (not name.startswith("sky130_fd_sc_hd__") or
                any(tok in low for tok in ("sram", "fpga", "macro", "ram_"))):
            fail(f"non-standard-cell structure {name!r}: macros/SRAM/FPGA cells are not allowed")
    for name, st in parsed["structures"].items():
        for el in st["elements"]:
            if el[0] in ("sref", "aref"):
                target = el[1]
                if target not in leaf_cells:
                    fail(f"{name!r} references non-standard-cell structure {target!r}; macros/SRAM/FPGA are not allowed")
    if parsed["library"] != g["library"]:
        fail(f"library mismatch: {parsed['library']}")
    if parsed["version"] != g["version"]:
        fail("GDS version mismatch")
    if not (math.isclose(parsed["user_unit"], 0.001, rel_tol=1e-12) and
            math.isclose(parsed["unit_m"], 1e-9, rel_tol=1e-12)):
        fail("unexpected GDS units")
    if len(parsed["structures"]) != g["structures"]:
        fail("structure count mismatch")
    top = g["top_cell"]
    if top not in parsed["structures"]:
        fail(f"missing top cell {top}")
    top_counts = parsed["structures"][top]["counts"]
    for k in ("srefs", "boundaries", "paths", "texts", "arefs", "nodes"):
        if top_counts.get(k, 0) != g["top_counts"].get(k):
            fail(f"top cell {k} count mismatch")
    b = geometry_bounds(parsed, top)
    b_um = tuple(round(v * parsed["user_unit"], 4) for v in b)
    if tuple(g["bounds_um"]) != b_um:
        fail(f"GDS bounds mismatch: parsed {b_um}, manifest {g['bounds_um']}")
    all_counts, bound_instances = flattened_layer_counts(parsed, top)
    if all_counts != g["layer_shape_counts"]:
        fail("flattened layer/datatype counts mismatch")
    if bound_instances != g["flattened_boundary_instances"]:
        fail("flattened boundary instance count mismatch")
    if g.get("flattened_boundary_and_path_elements") != sum(all_counts.values()):
        fail("flattened boundary/path element count mismatch")
    render_elements = sum(
        v for k, v in all_counts.items()
        if (int(k.split("/")[0]), int(k.split("/")[1])) in RENDER_LAYERS)
    if g.get("flattened_render_layer_elements") != render_elements:
        fail("flattened render-layer element count mismatch")
    layers = set()
    for k in all_counts:
        ls, _, ds = k.partition("/")
        layers.add((int(ls), int(ds)))
    if not any(k in RENDER_LAYERS for k in layers):
        fail("no Sky130 render layers found in GDS")
    lines.append(f"PASS  GDSII: {parsed['library']} v{parsed['version']}, "
                 f"{len(parsed['structures'])} structures, {len(gds_bytes):,} bytes, "
                 f"{len(all_counts)} layer/datatype pairs, top {top}, bounds {b_um} um")
    lines.append(f"PASS  GDS hierarchy: {bound_instances:,} boundary instances, "
                 f"top cell {top_counts['srefs']:,} SREFs, "
                 f"{g['flattened_boundary_instances']:,} flattened boundaries")
    lines.append(f"PASS  No macros/SRAM/FPGA: {len(leaf_cells)} leaf structures, all "
                 f"sky130_fd_sc_hd__ standard cells; all {top_counts['srefs']:,} SREFs "
                 f"target standard cells")

    die = man["die"]
    if die["top_cell"] != top:
        fail("die top cell mismatch")
    if die.get("macros", 0) != 0 or die.get("sram_macros", 0) != 0:
        fail("manifest must declare zero macros and zero SRAM macros")
    if die.get("stdcell_library") != "sky130_fd_sc_hd":
        fail("manifest must declare the sky130_fd_sc_hd standard-cell library")
    width = (b[2] - b[0]) * parsed["user_unit"]
    height = (b[3] - b[1]) * parsed["user_unit"]
    if not (math.isclose(width, die["width_um"], abs_tol=0.01) and
            math.isclose(height, die["height_um"], abs_tol=0.01)):
        fail(f"die width/height mismatch: GDS {width:.3f} x {height:.3f} um")

    png_path = artifact_dir / man["dieshot"]["file"]
    if not png_path.is_file():
        fail(f"missing dieshot {png_path}")
    if sha256_file(png_path) != man["dieshot"]["sha256"]:
        fail("PNG file SHA-256 mismatch")
    w, h, pixels, meta = read_png(png_path)
    if (w, h) != (man["dieshot"]["width"], man["dieshot"]["height"]):
        fail("PNG dimensions mismatch")
    if meta.get("Source-SHA256") != gds_sha:
        fail("PNG Source-SHA256 does not match GDS")
    if meta.get("Top-Cell") != top:
        fail("PNG Top-Cell metadata mismatch")
    px_sha = hashlib.sha256(pixels).hexdigest()
    if meta.get("Pixels-SHA256") != px_sha:
        fail("PNG Pixels-SHA256 metadata mismatch")
    if px_sha != man["dieshot"]["pixels_sha256"]:
        fail("PNG decoded pixel SHA-256 mismatch")
    # Basic decoded-image sanity: package surround is dark, die has rich detail.
    def avg_box(x0, y0, x1, y1):
        s = n = 0
        for y in range(y0, y1, 4):
            for x in range(x0, x1, 4):
                off = (y * w + x) * 3
                s += pixels[off] + pixels[off + 1] + pixels[off + 2]
                n += 3
        return s / max(1, n)
    corner_avg = avg_box(0, 0, 12, 12)
    centre_avg = avg_box(w // 2 - 100, h // 2 - 100, w // 2 + 100, h // 2 + 100)
    colours = set()
    for y in range(h // 2 - 80, h // 2 + 80, 3):
        for x in range(w // 2 - 80, w // 2 + 80, 3):
            off = (y * w + x) * 3
            colours.add((pixels[off] >> 3, pixels[off + 1] >> 3, pixels[off + 2] >> 3))
    if len(colours) < 150:
        fail(f"dieshot centre looks empty/uniform ({len(colours)} color bins)")
    if centre_avg <= corner_avg + 4.0:
        fail(f"dieshot die/package contrast too low ({centre_avg:.1f} vs {corner_avg:.1f})")
    lines.append(f"PASS  Dieshot: {w} x {h} RGB PNG, source SHA-256 and pixel SHA-256 match, "
                 f"{len(colours)} sampled colour bins, centre/package luma {centre_avg:.1f}/{corner_avg:.1f}")

    reports = man.get("reports", [])
    if not reports:
        fail("manifest has no archived reports")
    reports_by_name = {}
    for rep in reports:
        rp = root / rep["path"]
        if not rp.is_file():
            fail(f"missing report {rep['path']}")
        if sha256_file(rp) != rep["sha256"]:
            fail(f"report hash mismatch: {rep['path']}")
        reports_by_name[rp.name] = rp
    signoff = man.get("signoff", {})
    for key in ("timing", "drc", "lvs", "antenna"):
        if key not in signoff:
            fail(f"manifest signoff missing {key}")
    if not man.get("limits"):
        fail("manifest missing limits")

    def need_report(name: str) -> Path:
        if name not in reports_by_name:
            fail(f"required report missing from manifest: {name}")
        return reports_by_name[name]

    klayout = json.loads(need_report("klayout_drc.json").read_text())
    if not klayout or any(int(v) != 0 for v in klayout.values()):
        fail("klayout_drc.json reports nonzero violations")
    if len(klayout) != signoff["drc"].get("klayout_rules_checked"):
        fail("KLayout rule count does not match manifest")
    magic_root = ET.parse(need_report("magic_drc.lyrdb")).getroot()
    if magic_root.findall(".//item"):
        fail("magic_drc.lyrdb contains violations")
    lvs_text = need_report("lvs.netgen.rpt").read_text()
    if ("Final result: Circuits match uniquely." not in lvs_text or
            "Netlists match uniquely." not in lvs_text):
        fail("lvs.netgen.rpt does not report a unique circuit match")
    mfg_text = need_report("manufacturability.rpt").read_text()
    for required in ("DRC\nPassed", "LVS\nPassed", "Antenna\nFailed",
                     "Pin violations: 2844", "Net violations: 1158"):
        if required not in mfg_text:
            fail(f"manufacturability.rpt missing expected status {required!r}")
    fm = json.loads(need_report("final_metrics.json").read_text())
    zero_metrics = (
        "route__drc_errors", "magic__drc_error__count",
        "klayout__drc_error__count", "design__xor_difference__count",
        "design__lvs_error__count", "design__lvs_device_difference__count",
        "design__lvs_net_difference__count", "design__lvs_unmatched_device__count",
        "design__lvs_unmatched_net__count", "design__lvs_unmatched_pin__count",
        "design__instance__count__macros",
    )
    for key in zero_metrics:
        if fm.get(key) != 0:
            fail(f"final_metrics.json {key} is not zero")
    if (fm.get("antenna__violating__nets") != signoff["antenna"].get("violating_nets") or
            fm.get("antenna__violating__pins") != signoff["antenna"].get("violating_pins")):
        fail("manifest antenna counts do not match final_metrics.json")
    if (signoff["drc"].get("magic_drc_errors") != 0 or
            signoff["drc"].get("klayout_drc_errors") != 0 or
            signoff["drc"].get("detailed_route_drc_errors") != 0 or
            signoff["drc"].get("xor_differences") != 0):
        fail("manifest DRC/XOR signoff is not clean")
    if "DEF/LEF" not in str(signoff["lvs"].get("extraction", "")):
        fail("manifest must disclose that LVS used DEF/LEF SPICE extraction")
    timing_status = str(signoff["timing"].get("status", "")).upper()
    timing_post = str(signoff["timing"].get("postroute", "")).upper()
    if "PRE-PNR" not in timing_status or "NOT RUN" not in timing_post:
        fail("manifest must disclose that post-route timing was not run")
    tm = json.loads(need_report("timing_prepnr_metrics.json").read_text())
    if tm.get("timing__setup_vio__count") != 0 or tm.get("timing__hold_vio__count") != 0:
        fail("pre-PnR timing metrics contain setup/hold violations")
    if not (tm.get("timing__setup__ws", -1) > 0 and tm.get("timing__hold__ws", -1) > 0):
        fail("pre-PnR timing slack is not positive")
    dr = json.loads(need_report("detailed_routing_metrics.json").read_text())
    if dr.get("route__drc_errors") != 0:
        fail("detailed_routing_metrics.json route__drc_errors is not zero")
    dp = json.loads(need_report("disconnected_pins_metrics.json").read_text())
    if (dp.get("design__disconnected_pin__count") != 0 or
            dp.get("design__critical_disconnected_pin__count") != 0):
        fail("disconnected_pins_metrics.json reports disconnected pins")
    if "Total XOR differences: 0" not in need_report("klayout_xor.log").read_text():
        fail("klayout_xor.log does not report zero XOR differences")
    lines.append(f"PASS  Manifest, inputs and {len(reports)} archived reports match; "
                 f"report contents confirm DRC 0, XOR 0, LVS match, antenna failure "
                 f"and pre-PnR-only timing; {len(man['limits'])} documented limits")
    return lines


def main(argv: list[str]) -> int:
    artifact_dir = Path(argv[1]) if len(argv) > 1 else Path("die")
    try:
        lines = check(artifact_dir)
    except (CheckError, OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        print(f"FAIL  {exc}", file=sys.stderr)
        return 1
    for line in lines:
        print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
