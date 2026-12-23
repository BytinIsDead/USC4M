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
    # Reconcile the annotated overlays embedded in the PNG with the GDS itself.
    overlay_raw = meta.get("Overlay-Data")
    if overlay_raw:
        try:
            overlay = json.loads(overlay_raw)
        except ValueError:
            fail("PNG Overlay-Data is not valid JSON")
        ov_cls = {}
        ov_pts = []
        for el in parsed["structures"][top]["elements"]:
            if el[0] != "sref":
                continue
            c = el[1].replace("sky130_fd_sc_hd__", "")
            if c.startswith("decap_") or c.startswith("fill_"):
                k = "fill"
            elif c.startswith("tapvpwrvgnd"):
                k = "tap"
            elif c == "diode_2":
                k = "antenna"
            elif c.startswith("df") or c.startswith("sedf") or c.startswith("edf"):
                k = "flipflop"
            else:
                k = "logic"
            ov_cls[k] = ov_cls.get(k, 0) + 1
            ov_pts.append((k, el[2][0] / 1000.0, el[2][1] / 1000.0))
        if overlay.get("classes") != ov_cls:
            fail("PNG Overlay-Data class counts do not match top-level GDS SREFs")
        for z in overlay.get("zones", []):
            x0, x1, y0, y1 = z["rect_um"]
            got = {}
            for k, xu, yu in ov_pts:
                if x0 <= xu < x1 and y0 <= yu < y1:
                    got[k] = got.get(k, 0) + 1
            if got != z["counts"]:
                fail(f"PNG Overlay-Data zone {z.get('name')} counts do not match GDS SREFs")
            std = got.get("logic", 0) + got.get("flipflop", 0) + got.get("antenna", 0)
            if std != z.get("std_cells"):
                fail(f"PNG Overlay-Data zone {z.get('name')} std_cells mismatch")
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
    for required in ("* DRC\nPassed", "* LVS\nPassed", "* Antenna\nPassed"):
        if required not in mfg_text:
            fail(f"manufacturability.rpt missing expected status {required!r}")
    if "Antenna\nFailed" in mfg_text:
        fail("manufacturability.rpt reports an antenna failure")
    fm = json.loads(need_report("final_metrics.json").read_text())
    zero_metrics = (
        "route__drc_errors", "magic__drc_error__count",
        "klayout__drc_error__count", "design__xor_difference__count",
        "magic__illegal_overlap__count",
        "design__lvs_error__count", "design__lvs_device_difference__count",
        "design__lvs_net_difference__count", "design__lvs_unmatched_device__count",
        "design__lvs_unmatched_net__count", "design__lvs_unmatched_pin__count",
        "design__instance__count__macros", "design__instance__count__padcells",
        "design__disconnected_pin__count", "design__critical_disconnected_pin__count",
        "antenna__violating__nets", "antenna__violating__pins",
    )
    for key in zero_metrics:
        if fm.get(key) != 0:
            fail(f"final_metrics.json {key} is not zero")
    # The PDN checker ran in the full flow (metric 0); resumed signoff tails may
    # not carry the metric. If it is present, it must be zero.
    if "design__power_grid_violation__count" in fm and fm["design__power_grid_violation__count"] != 0:
        fail("final_metrics.json design__power_grid_violation__count is not zero")
    if fm.get("flow__errors__count", 0) != 0:
        fail("final_metrics.json flow__errors__count is not zero")
    if (fm.get("antenna__violating__nets") != signoff["antenna"].get("violating_nets") or
            fm.get("antenna__violating__pins") != signoff["antenna"].get("violating_pins")):
        fail("manifest antenna counts do not match final_metrics.json")
    if signoff["antenna"].get("violating_nets") != 0 or signoff["antenna"].get("violating_pins") != 0:
        fail("manifest antenna signoff is not clean")
    if (signoff["drc"].get("magic_drc_errors") != 0 or
            signoff["drc"].get("klayout_drc_errors") != 0 or
            signoff["drc"].get("detailed_route_drc_errors") != 0 or
            signoff["drc"].get("xor_differences") != 0):
        fail("manifest DRC/XOR signoff is not clean")
    if die.get("clock_period_ns") != 80.0 or die.get("clock_frequency_mhz") != 12.5:
        fail("manifest must describe the 80 ns / 12.5 MHz signoff clock")
    if die.get("implementation_target_clock_period_ns") != 50.0:
        fail("manifest must disclose the 50 ns (20 MHz) implementation target")
    if die.get("synth_parameters") != ["NUM_STRANDS=4"]:
        fail("manifest must describe the 4-strand P-core synthesis")
    if fm.get("design__instance__count") != die.get("placed_instances_total"):
        fail("placed instance count does not match final_metrics.json")
    if fm.get("design__instance__count__stdcell") != die.get("stdcell_instances_including_tap_buffer_logic"):
        fail("stdcell instance count does not match final_metrics.json")
    if fm.get("design__instance__count__class:fill_cell") != die.get("fill_decap_cell_instances"):
        fail("fill cell count does not match final_metrics.json")
    if not math.isclose(fm.get("design__instance__utilization__stdcell", -1),
                        die.get("stdcell_utilization", -2), rel_tol=1e-4, abs_tol=1e-6):
        fail("stdcell utilization does not match final_metrics.json")
    if not math.isclose(fm.get("design__die__area", -1), die.get("die_area_um2", -2), rel_tol=1e-6):
        fail("die area does not match final_metrics.json")
    if not math.isclose(fm.get("design__core__area", -1), die.get("core_area_um2", -2), rel_tol=1e-6):
        fail("core area does not match final_metrics.json")
    if (fm.get("route__wirelength") != die.get("routed_wirelength_um") or
            fm.get("route__vias") != die.get("routed_vias")):
        fail("routed wirelength/via count does not match final_metrics.json")
    if "DEF/LEF" not in str(signoff["lvs"].get("extraction", "")):
        fail("manifest must disclose that LVS used DEF/LEF SPICE extraction")
    timing = signoff["timing"]
    if "POST-ROUTE" not in str(timing.get("status", "")).upper():
        fail("manifest timing status must report post-route STA")
    corners = timing.get("postroute_corners") or []
    if len(corners) < 3:
        fail("manifest must list at least three post-route STA corners")
    tm = json.loads(need_report("timing_prepnr_metrics.json").read_text())
    pm = json.loads(need_report("timing_postroute_metrics.json").read_text())
    for label, metrics, prefix in (("pre-PnR", tm, "prepnr"), ("post-route", pm, "postroute")):
        if metrics.get("timing__setup_vio__count") != 0 or metrics.get("timing__hold_vio__count") != 0:
            fail(f"{label} timing metrics contain setup/hold violations")
        if not (metrics.get("timing__setup__ws", -1) > 0 and metrics.get("timing__hold__ws", -1) > 0):
            fail(f"{label} timing slack is not positive")
        setup_map = timing.get(f"{prefix}_setup_worst_slack_ns", {})
        hold_map = timing.get(f"{prefix}_hold_worst_slack_ns", {})
        for corner in corners:
            for kind, mapping in (("setup", setup_map), ("hold", hold_map)):
                vios = metrics.get(f"timing__{kind}_vio__count__corner:{corner}")
                value = metrics.get(f"timing__{kind}__ws__corner:{corner}")
                if vios != 0:
                    fail(f"{label} {kind} violations at {corner}: {vios}")
                if value is None or value <= 0:
                    fail(f"{label} {kind} slack missing or non-positive at {corner}: {value}")
                if corner not in mapping or not math.isclose(mapping[corner], value,
                                                             rel_tol=1e-4, abs_tol=1e-5):
                    fail(f"manifest {label} {kind} slack does not match metrics at {corner}")
    if timing.get("postroute_setup_violations") != 0 or timing.get("postroute_hold_violations") != 0:
        fail("manifest post-route timing violations are not zero")
    if timing.get("prepnr_setup_violations") != 0 or timing.get("prepnr_hold_violations") != 0:
        fail("manifest pre-PnR timing violations are not zero")
    for metric_key in ("design__max_slew_violation__count", "design__max_cap_violation__count"):
        if fm.get(metric_key) != pm.get(metric_key):
            fail(f"{metric_key} in final_metrics.json does not match post-route metrics")
    t50 = json.loads(need_report("timing_50ns_failed_metrics.json").read_text())
    m50 = t50.get("metrics", {})
    if t50.get("clock_period_ns") != 50.0:
        fail("50 ns target report must describe the 50 ns clock")
    ss50 = m50.get("timing__setup__ws__corner:max_ss_100C_1v60")
    vio50 = m50.get("timing__setup_vio__count__corner:max_ss_100C_1v60")
    if ss50 is None or vio50 is None or ss50 >= 0 or vio50 <= 0:
        fail("50 ns target report does not show a failed SS setup check")
    target = timing.get("implementation_target", {})
    if (target.get("clock_period_ns") != 50.0 or
            not math.isclose(target.get("postroute_ss_setup_slack_ns", 0), ss50,
                             rel_tol=1e-6, abs_tol=1e-5) or
            target.get("postroute_ss_setup_violations") != vio50):
        fail("manifest 50 ns target does not match timing_50ns_failed_metrics.json")
    dr = json.loads(need_report("detailed_routing_metrics.json").read_text())
    if dr.get("route__drc_errors") != 0:
        fail("detailed_routing_metrics.json route__drc_errors is not zero")
    dp = json.loads(need_report("disconnected_pins_metrics.json").read_text())
    if (dp.get("design__disconnected_pin__count") != 0 or
            dp.get("design__critical_disconnected_pin__count") != 0):
        fail("disconnected_pins_metrics.json reports disconnected pins")
    if "Total XOR differences: 0" not in need_report("klayout_xor.log").read_text():
        fail("klayout_xor.log does not report zero XOR differences")
    synth = json.loads(need_report("synthesis_metrics.json").read_text())
    if (synth.get("design__instance_unmapped__count") != 0 or
            synth.get("synthesis__check_error__count") != 0 or
            synth.get("design__lint_error__count") != 0 or
            synth.get("design__inferred_latch__count") != 0):
        fail("synthesis_metrics.json reports unmapped cells, check errors, lint errors or latches")
    lines.append(f"PASS  Manifest, inputs and {len(reports)} archived reports match; "
                 f"report contents confirm DRC 0, XOR 0, LVS match, clean antenna "
                 f"and clean 3-corner post-route timing; {len(man['limits'])} documented limits")
    return lines


# LibreLane 3.1 uses dotted/hyphenated report names; archived reports use
# the canonical underscore names checked by the die manifest.
REPORT_ALIASES = {
    "klayout_drc.json": ("drc.klayout.json", "klayout_drc.json"),
    "klayout_drc.lyrdb": ("drc.klayout.lyrdb", "klayout_drc.lyrdb"),
    "magic_drc.lyrdb": ("drc.magic.lyrdb", "magic_drc.lyrdb"),
    "klayout_xor.log": ("klayout-xor.log", "klayout_xor.log"),
}


def _find_report(run_dir: Path, name: str) -> Path:
    for candidate in REPORT_ALIASES.get(name, (name,)):
        matches = sorted(p for p in run_dir.rglob(candidate) if p.is_file())
        if matches:
            return matches[0]
    fail(f"required build report missing: {name}")


def _load_step_metrics(step_dir: Path) -> dict:
    state_path = step_dir / "state_out.json"
    if state_path.is_file():
        data = json.loads(state_path.read_text())
        if isinstance(data, dict) and isinstance(data.get("metrics"), dict):
            return data["metrics"]
    metrics_path = step_dir / "metrics.json"
    if metrics_path.is_file():
        data = json.loads(metrics_path.read_text())
        if isinstance(data, dict):
            return data
    fail(f"no metrics found in {step_dir}")


def check_flowrun(run_dir: Path, manifest_path: Path | None = None) -> list[str]:
    """Validate a fresh LibreLane flow run (used by GitHub Actions CI)."""
    lines = []
    run_dir = run_dir.resolve()
    final_dir = run_dir / "final"
    if not final_dir.is_dir():
        fail(f"missing final output directory {final_dir}")

    gds_path = final_dir / "gds" / "kestrel_t2m_core.gds"
    if not gds_path.is_file():
        fail(f"missing final GDS {gds_path}")
    gds_bytes = gds_path.read_bytes()
    if len(gds_bytes) < 5_000_000:
        fail(f"final GDS is unexpectedly small ({len(gds_bytes)} bytes)")
    parsed = parse_gds(gds_bytes)
    top = "kestrel_t2m_core"
    if parsed["library"] != top:
        fail(f"unexpected library {parsed['library']!r}")
    if top not in parsed["structures"]:
        fail(f"missing top cell {top}")
    if not (math.isclose(parsed["user_unit"], 0.001, rel_tol=1e-12) and
            math.isclose(parsed["unit_m"], 1e-9, rel_tol=1e-12)):
        fail("unexpected GDS units")
    leaf_cells = [n for n in parsed["structures"] if n != top]
    if len(leaf_cells) < 10:
        fail(f"too few standard-cell leaf structures ({len(leaf_cells)})")
    for name in leaf_cells:
        low = name.lower()
        if (not name.startswith("sky130_fd_sc_hd__") or
                any(tok in low for tok in ("sram", "fpga", "macro", "ram_"))):
            fail(f"non-standard-cell structure {name!r}: macros/SRAM/FPGA are not allowed")
    for name, st in parsed["structures"].items():
        for el in st["elements"]:
            if el[0] in ("sref", "aref") and el[1] not in leaf_cells:
                fail(f"{name!r} references non-standard-cell structure {el[1]!r}")
    top_counts = parsed["structures"][top]["counts"]
    if top_counts["srefs"] < 10_000:
        fail(f"top cell has too few placed instances ({top_counts['srefs']})")
    b = geometry_bounds(parsed, top)
    b_um = tuple(round(v * parsed["user_unit"], 4) for v in b)
    width_um = (b[2] - b[0]) * parsed["user_unit"]
    height_um = (b[3] - b[1]) * parsed["user_unit"]
    area_mm2 = width_um * height_um / 1e6
    if not (width_um > 200 and height_um > 200 and 0.1 < area_mm2 < 100):
        fail(f"implausible die bounds {b_um} ({width_um:.2f} x {height_um:.2f} um)")
    all_counts, bound_instances = flattened_layer_counts(parsed, top)
    render_elements = sum(
        v for k, v in all_counts.items()
        if (int(k.split("/")[0]), int(k.split("/")[1])) in RENDER_LAYERS)
    if render_elements == 0:
        fail("fresh GDS has no renderable Sky130 layers")
    gds_sha = hashlib.sha256(gds_bytes).hexdigest()
    lines.append(f"PASS  Fresh GDSII: {parsed['library']} v{parsed['version']}, "
                 f"{len(parsed['structures'])} structures, {len(gds_bytes):,} bytes, "
                 f"{len(all_counts)} layer/datatype pairs, sha256 {gds_sha}")
    lines.append(f"PASS  Fresh GDS hierarchy: {bound_instances:,} boundary instances, "
                 f"top {top_counts['srefs']:,} SREFs, bounds {b_um} um "
                 f"({width_um:.2f} x {height_um:.2f} um, {area_mm2:.3f} mm2)")
    lines.append(f"PASS  No macros/SRAM/FPGA: {len(leaf_cells)} leaf structures, all "
                 f"sky130_fd_sc_hd__ standard cells; all SREF/AREF targets are standard cells")

    metrics_path = final_dir / "metrics.json"
    if not metrics_path.is_file():
        metrics_path = run_dir / "metrics.json"
    if not metrics_path.is_file():
        fail(f"missing final metrics.json under {run_dir}")
    fm = json.loads(metrics_path.read_text())
    zero_metrics = [
        "route__drc_errors",
        "magic__drc_error__count",
        "klayout__drc_error__count",
        "design__xor_difference__count",
        "magic__illegal_overlap__count",
        "design__lvs_error__count",
        "design__lvs_device_difference__count",
        "design__lvs_net_difference__count",
        "design__lvs_unmatched_device__count",
        "design__lvs_unmatched_net__count",
        "design__lvs_unmatched_pin__count",
        "design__instance__count__macros",
        "design__disconnected_pin__count",
        "design__critical_disconnected_pin__count",
        "antenna__violating__nets",
        "antenna__violating__pins",
    ]
    for key in zero_metrics:
        if key not in fm:
            fail(f"final metrics missing {key}")
        if fm[key] != 0:
            fail(f"final metrics {key} = {fm[key]}, expected 0")
    if "design__power_grid_violation__count" in fm and fm["design__power_grid_violation__count"] != 0:
        fail("final metrics design__power_grid_violation__count is not zero")
    if fm.get("flow__errors__count", 0) != 0:
        fail(f"final metrics flow__errors__count = {fm.get('flow__errors__count')}")
    has_pdn = "design__power_grid_violation__count" in fm
    pdn_text = "PDN, " if has_pdn else ""
    pdn_note = "" if has_pdn else " (PDN checker not re-run in this tail)"
    lines.append("PASS  Final metrics: detailed-route DRC, Magic DRC, KLayout DRC, XOR, "
                 "LVS, illegal overlaps, disconnected pins, " + pdn_text +
                 "macros and antenna are all 0" + pdn_note)

    post_dirs = sorted(p for p in run_dir.iterdir()
                       if p.is_dir() and p.name.endswith("-openroad-stapostpnr"))
    if not post_dirs:
        fail("OpenROAD.STAPostPNR step directory not found: post-route STA did not run")
    post_dir = post_dirs[-1]
    pm = _load_step_metrics(post_dir)
    corners = ["nom_tt_025C_1v80", "max_ss_100C_1v60", "min_ff_n40C_1v95"]
    timing_lines = []
    for corner in corners:
        if not (post_dir / corner).is_dir():
            fail(f"post-route STA corner directory missing: {corner}")
        setup_vios = pm.get(f"timing__setup_vio__count__corner:{corner}")
        hold_vios = pm.get(f"timing__hold_vio__count__corner:{corner}")
        setup_ws = pm.get(f"timing__setup__ws__corner:{corner}")
        hold_ws = pm.get(f"timing__hold__ws__corner:{corner}")
        if None in (setup_vios, hold_vios, setup_ws, hold_ws):
            fail(f"post-route STA metrics missing for corner {corner}")
        if setup_vios != 0 or hold_vios != 0:
            fail(f"post-route timing violations at {corner}: setup {setup_vios}, hold {hold_vios}")
        if not (setup_ws > 0 and hold_ws > 0):
            fail(f"post-route negative slack at {corner}: setup {setup_ws}, hold {hold_ws}")
        timing_lines.append(f"{corner} setup WS {setup_ws:.3f} ns / hold WS {hold_ws:.3f} ns")
    slew = pm.get("design__max_slew_violation__count")
    cap = pm.get("design__max_cap_violation__count")
    lines.append("PASS  Post-route STA (OpenROAD.STAPostPNR, 3 corners): 0 setup/hold violations; "
                 + "; ".join(timing_lines))
    lines.append(f"INFO  Post-route DRV counts: max slew violations {slew}, max cap violations {cap}")

    mfg_text = _find_report(run_dir, "manufacturability.rpt").read_text()
    for required in ("* DRC\nPassed", "* LVS\nPassed", "* Antenna\nPassed"):
        if required not in mfg_text:
            fail(f"manufacturability.rpt missing expected status {required!r}")
    lvs_text = _find_report(run_dir, "lvs.netgen.rpt").read_text()
    if ("Final result: Circuits match uniquely." not in lvs_text or
            "Netlists match uniquely." not in lvs_text):
        fail("lvs.netgen.rpt does not report a unique circuit match")
    xor_text = _find_report(run_dir, "klayout_xor.log").read_text()
    if "Total XOR differences: 0" not in xor_text:
        fail("klayout_xor.log does not report zero XOR differences")
    klayout = json.loads(_find_report(run_dir, "klayout_drc.json").read_text())
    if not klayout or len(klayout) < 100 or any(int(v) != 0 for v in klayout.values()):
        fail("klayout_drc.json reports nonzero violations or too few rules")
    magic_root = ET.parse(_find_report(run_dir, "magic_drc.lyrdb")).getroot()
    if magic_root.findall(".//item"):
        fail("magic_drc.lyrdb contains violations")
    lines.append(f"PASS  Signoff reports: manufacturability DRC/LVS/Antenna Passed, "
                 f"LVS unique match, XOR 0, KLayout DRC 0 across {len(klayout)} rules, Magic DRC 0")

    if manifest_path is not None:
        man = json.loads(manifest_path.read_text())
        g = man.get("gds", {})
        if g.get("top_cell") != top or g.get("library") != parsed["library"]:
            fail("fresh GDS top cell/library differs from committed manifest")
        man_bounds = tuple(g.get("bounds_um", []))
        if len(man_bounds) != 4 or any(abs(a - c) > 0.011 for a, c in zip(b_um, man_bounds)):
            fail(f"fresh GDS bounds {b_um} differ from committed manifest {man_bounds}")
        man_structs = g.get("structures")
        if man_structs is not None and len(parsed["structures"]) != man_structs:
            fail(f"fresh GDS structure count {len(parsed['structures'])} differs from "
                 f"committed manifest {man_structs}")
        man_top = g.get("top_counts", {})
        if man_top.get("srefs") is not None and top_counts["srefs"] != man_top["srefs"]:
            fail(f"fresh GDS top SREF count {top_counts['srefs']} differs from committed "
                 f"manifest {man_top['srefs']}")
        if man_top.get("boundaries") is not None and top_counts["boundaries"] != man_top["boundaries"]:
            fail(f"fresh GDS top boundary count {top_counts['boundaries']} differs from "
                 f"committed manifest {man_top['boundaries']}")
        if (g.get("flattened_boundary_instances") is not None and
                bound_instances != g["flattened_boundary_instances"]):
            fail(f"fresh GDS flattened boundary count {bound_instances} differs from "
                 f"committed manifest {g['flattened_boundary_instances']}")
        die = man.get("die", {})
        man_wl = die.get("routed_wirelength_um")
        if man_wl is not None and not math.isclose(fm.get("route__wirelength", -1), man_wl, rel_tol=1e-6):
            fail(f"fresh route wirelength {fm.get('route__wirelength')} differs from "
                 f"committed manifest {man_wl}")
        man_vias = die.get("routed_vias")
        if man_vias is not None and fm.get("route__vias") != man_vias:
            fail(f"fresh via count {fm.get('route__vias')} differs from committed manifest {man_vias}")
        lines.append(f"PASS  Fresh GDS matches committed manifest: top cell, library, die bounds "
                     f"{man_bounds} um, {len(parsed['structures'])} structures, "
                     f"{top_counts['srefs']:,} SREFs, {bound_instances:,} boundary instances, "
                     f"wirelength {fm.get('route__wirelength')}, vias {fm.get('route__vias')}")
    return lines


def main(argv: list[str]) -> int:
    try:
        if len(argv) > 1 and argv[1] == "flowrun":
            if len(argv) < 3:
                fail("usage: asic_check.py flowrun <run_dir> [manifest.json]")
            run_dir = Path(argv[2])
            manifest = Path(argv[3]) if len(argv) > 3 else None
            lines = check_flowrun(run_dir, manifest)
        elif len(argv) > 1 and argv[1] != "die" and not Path(argv[1]).is_dir():
            fail(f"unknown mode {argv[1]!r} (use 'die' or 'flowrun')")
        else:
            artifact_dir = (Path("die") if len(argv) <= 1 or argv[1] == "die"
                            else Path(argv[1]))
            lines = check(artifact_dir)
    except (CheckError, OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        print(f"FAIL  {exc}", file=sys.stderr)
        return 1
    for line in lines:
        print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
