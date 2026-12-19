#!/usr/bin/env python3
"""Render a die-shot-style PNG directly from the LibreLane/OpenROAD GDSII.

The parser accepts GDSII streams with BOUNDARY, PATH, BOX, SREF and AREF
elements and handles rotations/reflections/magnification.  It supports the
delivered two-level hierarchy (top cell plus leaf standard cells); deeper
nesting raises an error.  Path segments are drawn with square ends (path
end-cap types are not modeled).  Only per-cell geometry is kept in compact
typed arrays and placements are walked directly onto the raster canvas, so a
filled Sky130 core with hundreds of thousands of standard cells fits in
memory.  Colors and photographic shading are illustrative; this is not a
micrograph or foundry process visualization.  Only the Python standard
library is used; PNG/optics helpers are shared with render_dieshot.py.
"""

from __future__ import annotations

import argparse
import gc
import hashlib
import math
import struct
import sys
from array import array
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from render_dieshot import (  # noqa: E402
    GdsError, downsample, finish_image, parse_real8, write_png,
)

RENDERER_VERSION = "thmb-asic-dieshot-3"
DEFAULT_SIZE = 1600
DEFAULT_MARGIN = 32
SUPERSAMPLE = 2
SEED = 1000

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
RT_PATHTYPE = 0x21
RT_BOX = 0x2D
RT_BOXTYPE = 0x2E

PACKAGE = (5, 7, 10)
SILICON = (12, 24, 34)

# Sky130A drawing layer/datatype -> (RGB, draw order).  Lower order draws first.
# This is an artistic optical mapping, not a process stack.
PALETTE: dict[tuple[int, int], tuple[tuple[int, int, int], int]] = {
    (64, 20): ((25, 48, 59), 10),      # nwell
    (64, 44): ((17, 36, 45), 11),      # pwell
    (65, 20): ((41, 92, 84), 20),      # diff / active
    (65, 44): ((28, 59, 58), 21),      # tap
    (66, 20): ((158, 68, 47), 30),     # poly
    (66, 44): ((237, 222, 190), 35),   # licon1
    (67, 20): ((47, 99, 163), 40),     # li1
    (67, 44): ((248, 238, 211), 45),   # mcon
    (68, 20): ((172, 114, 58), 50),    # met1
    (68, 44): ((252, 242, 214), 55),   # via
    (69, 20): ((199, 144, 73), 60),    # met2
    (69, 44): ((252, 242, 214), 65),   # via2
    (70, 20): ((108, 154, 194), 70),   # met3
    (70, 44): ((252, 242, 214), 75),   # via3
    (71, 20): ((211, 172, 106), 80),   # met4
    (71, 44): ((252, 242, 214), 85),   # via4
    (72, 20): ((233, 199, 135), 90),   # met5
    (75, 20): ((185, 160, 95), 92),    # capm
}


def read_stream(data: bytes):
    pos = 0
    n = len(data)
    while pos < n:
        if n - pos < 4:
            raise GdsError(f"truncated GDSII record header at offset {pos}")
        reclen, rt, dt = struct.unpack_from(">HBB", data, pos)
        if reclen < 4 or reclen % 2 or pos + reclen > n:
            raise GdsError(f"bad GDSII record at offset {pos}: length {reclen}")
        yield rt, dt, data[pos + 4:pos + reclen], pos
        pos += reclen


def parse_xy(payload: bytes):
    if len(payload) % 8:
        raise GdsError("XY payload is not a sequence of int4 pairs")
    vals = struct.unpack(f">{len(payload) // 4}i", payload)
    return [(vals[k], vals[k + 1]) for k in range(0, len(vals), 2)]


def decode_ascii(payload: bytes) -> str:
    if payload.endswith(b"\x00"):
        payload = payload[:-1]
    return payload.decode("ascii")


def compact_poly(layer: int, dtype: int, pts):
    if len(pts) >= 4 and pts[0] == pts[-1] and len(pts) == 5:
        pts = pts[:-1]
    if len(pts) == 4:
        xs = sorted({p[0] for p in pts})
        ys = sorted({p[1] for p in pts})
        if len(xs) == 2 and len(ys) == 2:
            corners = {(p[0], p[1]) for p in pts}
            want = {(xs[0], ys[0]), (xs[1], ys[0]),
                    (xs[1], ys[1]), (xs[0], ys[1])}
            if corners == want:
                return ("rect", layer, dtype, xs[0], ys[0], xs[1], ys[1])
    return ("poly", layer, dtype, tuple(pts))


def path_to_shapes(xy, width: int):
    if not xy or width <= 0:
        return []
    half = width / 2.0
    shapes = []
    for i in range(len(xy) - 1):
        x0, y0 = xy[i]
        x1, y1 = xy[i + 1]
        dx, dy = x1 - x0, y1 - y0
        if dx == 0 and dy == 0:
            continue
        if dy == 0:
            lo, hi = sorted((x0, x1))
            shapes.append(("rect", lo - half, y0 - half, hi + half, y0 + half))
        elif dx == 0:
            lo, hi = sorted((y0, y1))
            shapes.append(("rect", x0 - half, lo - half, x0 + half, hi + half))
        else:
            length = math.hypot(dx, dy)
            nx, ny = -dy / length * half, dx / length * half
            shapes.append(("poly", (
                (x0 + nx, y0 + ny), (x1 + nx, y1 + ny),
                (x1 - nx, y1 - ny), (x0 - nx, y0 - ny))))
    return shapes


def parse_gds(data: bytes) -> dict:
    recs = read_stream(data)
    try:
        rt, dt, payload, off = next(recs)
    except StopIteration as exc:
        raise GdsError("GDSII file is empty") from exc
    if rt != RT_HEADER or len(payload) != 2:
        raise GdsError("missing GDSII HEADER")
    version = struct.unpack(">h", payload)[0]
    if not (3 <= version <= 600):
        raise GdsError(f"unsupported GDSII version {version}")
    rt, dt, payload, off = next(recs)
    if rt != RT_BGNLIB or len(payload) != 24:
        raise GdsError("missing GDSII BGNLIB")
    rt, dt, payload, off = next(recs)
    if rt != RT_LIBNAME:
        raise GdsError("missing GDSII LIBNAME")
    libname = decode_ascii(payload)
    rt, dt, payload, off = next(recs)
    if rt != RT_UNITS or len(payload) != 16:
        raise GdsError("missing GDSII UNITS")
    unit_user = parse_real8(payload[:8])
    unit_m = parse_real8(payload[8:])
    if not (math.isclose(unit_user, 0.001, rel_tol=1e-12, abs_tol=1e-15) and
            math.isclose(unit_m, 1e-9, rel_tol=1e-12, abs_tol=1e-18)):
        raise GdsError("UNITS must describe 1 um user unit and 1 nm database unit")

    pool: dict[str, str] = {}

    def intern(raw: bytes) -> str:
        s = decode_ascii(raw)
        return pool.setdefault(s, s)

    structures: dict[str, dict] = {}
    while True:
        try:
            rt, dt, payload, off = next(recs)
        except StopIteration as exc:
            raise GdsError("missing ENDLIB record") from exc
        if rt == RT_ENDLIB:
            if off + 4 != len(data):
                raise GdsError("trailing bytes after ENDLIB")
            break
        if rt != RT_BGNSTR:
            raise GdsError(f"at offset {off}: expected BGNSTR, got 0x{rt:02x}")
        rt, dt, payload, off = next(recs)
        if rt != RT_STRNAME:
            raise GdsError("BGNSTR without STRNAME")
        sname = intern(payload)
        if sname in structures:
            raise GdsError(f"duplicate structure {sname!r}")
        elements = []
        counts = Counter()
        while True:
            try:
                rt, dt, payload, off = next(recs)
            except StopIteration as exc:
                raise GdsError(f"structure {sname}: missing ENDSTR") from exc
            if rt == RT_ENDSTR:
                break
            if rt not in (RT_BOUNDARY, RT_PATH, RT_SREF, RT_AREF, RT_TEXT, RT_NODE, RT_BOX):
                continue
            kind = rt
            layer = 0
            dtype = 0
            xy = None
            width = 0
            pathtype = 0
            target = None
            colrow = None
            strans = 0
            mag = 1.0
            angle = 0.0
            while True:
                try:
                    ert, edt, ep, eo = next(recs)
                except StopIteration as exc:
                    raise GdsError(f"{sname}: unterminated element") from exc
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
                elif ert == RT_PATHTYPE:
                    pathtype = struct.unpack(">h", ep)[0]
                elif ert == RT_SNAME:
                    target = intern(ep)
                elif ert == RT_COLROW:
                    colrow = struct.unpack(">2h", ep)
                elif ert == RT_STRANS:
                    strans = struct.unpack(">H", ep)[0]
                elif ert == RT_MAG:
                    mag = parse_real8(ep)
                elif ert == RT_ANGLE:
                    angle = parse_real8(ep)
            if kind in (RT_BOUNDARY, RT_BOX):
                if xy and len(xy) >= 3:
                    elements.append(compact_poly(layer, dtype, xy))
                    counts["boundaries"] += 1
            elif kind == RT_PATH:
                if xy:
                    elements.append(("path", layer, dtype, width, pathtype, tuple(xy)))
                    counts["paths"] += 1
            elif kind == RT_SREF:
                if target is not None and xy:
                    elements.append(("sref", target, xy[0],
                                     bool(strans & 0x8000), mag, angle))
                    counts["srefs"] += 1
            elif kind == RT_AREF:
                if target is not None and xy and len(xy) >= 3 and colrow:
                    elements.append(("aref", target, colrow[0], colrow[1],
                                     tuple(xy[:3]), bool(strans & 0x8000), mag, angle))
                    counts["arefs"] += 1
            elif kind == RT_TEXT:
                counts["texts"] += 1
            else:
                counts["nodes"] += 1
        structures[sname] = {"elements": elements, "counts": counts}

    if not structures:
        raise GdsError("no structures in GDSII stream")
    return {"version": version, "library": libname, "unit_user": unit_user,
            "unit_m": unit_m, "structures": structures}


def mat_mul4(a, b):
    a0, a1, a2, a3 = a[:4]
    b0, b1, b2, b3 = b[:4]
    return (a0 * b0 + a2 * b1, a1 * b0 + a3 * b1,
            a0 * b2 + a2 * b3, a1 * b2 + a3 * b3)


def local_linear(reflect: bool, mag: float, angle: float):
    rad = math.radians(angle)
    ca, sa = math.cos(rad), math.sin(rad)
    if abs(ca) < 1e-12:
        ca = 0.0
    if abs(sa) < 1e-12:
        sa = 0.0
    if abs(ca - 1.0) < 1e-12:
        ca = 1.0
    if abs(ca + 1.0) < 1e-12:
        ca = -1.0
    if abs(sa - 1.0) < 1e-12:
        sa = 1.0
    if abs(sa + 1.0) < 1e-12:
        sa = -1.0
    sy = -1.0 if reflect else 1.0
    return (ca * mag, sa * mag, -sa * mag * sy, ca * mag * sy)


def lin_key(m):
    return tuple(round(v, 9) for v in m[:4])


def apply_lin(m, x, y):
    return m[0] * x + m[2] * y, m[1] * x + m[3] * y


def to_rect_if_axis_aligned(pts):
    xs = sorted({round(p[0], 6) for p in pts})
    ys = sorted({round(p[1], 6) for p in pts})
    if len(xs) == 2 and len(ys) == 2 and len(pts) == 4:
        corners = {(round(x, 6), round(y, 6)) for x, y in pts}
        if corners == {(xs[0], ys[0]), (xs[1], ys[0]),
                       (xs[1], ys[1]), (xs[0], ys[1])}:
            return (xs[0], ys[0], xs[1], ys[1])
    return None


def add_rect(geom, layer_key, x0, y0, x1, y1):
    entry = geom.get(layer_key)
    if entry is None:
        entry = (array("d"), [])
        geom[layer_key] = entry
    entry[0].extend((x0, y0, x1, y1))


def add_shape_transformed(geom, layer_key, shape, lin):
    if shape[0] == "rect":
        x0, y0, x1, y1 = shape[1], shape[2], shape[3], shape[4]
        pts = [apply_lin(lin, x0, y0), apply_lin(lin, x1, y0),
               apply_lin(lin, x1, y1), apply_lin(lin, x0, y1)]
    else:
        pts = [apply_lin(lin, x, y) for x, y in shape[1]]
    rect = to_rect_if_axis_aligned(pts) if len(pts) == 4 else None
    if rect is not None:
        add_rect(geom, layer_key, rect[0], rect[1], rect[2], rect[3])
    else:
        entry = geom.get(layer_key)
        if entry is None:
            entry = (array("d"), [])
            geom[layer_key] = entry
        entry[1].append(tuple(pts))


def build_leaf_geom(structures, cell, lk, lin, cache):
    if (cell, lk) in cache:
        return cache[(cell, lk)]
    if cell not in structures:
        raise GdsError(f"SREF references missing structure {cell!r}")
    geom = {}
    for el in structures[cell]["elements"]:
        kind = el[0]
        if kind == "rect":
            layer_key = (el[1], el[2])
            if layer_key in PALETTE:
                add_shape_transformed(geom, layer_key,
                                      ("rect", el[3], el[4], el[5], el[6]), lin)
        elif kind == "poly":
            layer_key = (el[1], el[2])
            if layer_key in PALETTE:
                add_shape_transformed(geom, layer_key, ("poly", el[3]), lin)
        elif kind == "path":
            layer_key = (el[1], el[2])
            if layer_key in PALETTE:
                for sh in path_to_shapes(el[5], el[3]):
                    add_shape_transformed(geom, layer_key, sh, lin)
        elif kind in ("sref", "aref"):
            raise GdsError("nested hierarchy below leaf cells is not supported")
    cache[(cell, lk)] = geom
    return geom


def find_top(parsed: dict, requested: str | None) -> str:
    if requested:
        if requested not in parsed["structures"]:
            raise GdsError(f"top cell {requested!r} not found")
        return requested
    referenced = set()
    for st in parsed["structures"].values():
        for el in st["elements"]:
            if el[0] in ("sref", "aref"):
                referenced.add(el[1])
    tops = [name for name in parsed["structures"] if name not in referenced]
    if len(tops) == 1:
        return tops[0]
    if not tops:
        raise GdsError("could not determine top cell; pass --top")
    return max(tops, key=lambda n: len(parsed["structures"][n]["elements"]))


def prepare(parsed: dict, top: str):
    structures = parsed["structures"]
    top_shapes = {}
    placements = []  # (target_cell, lin_key, gx, gy)
    leaf_cache = {}
    top_elements = structures[top]["elements"]
    for el in top_elements:
        kind = el[0]
        if kind == "rect":
            layer_key = (el[1], el[2])
            if layer_key in PALETTE:
                add_rect(top_shapes, layer_key, el[3], el[4], el[5], el[6])
        elif kind == "poly":
            layer_key = (el[1], el[2])
            if layer_key in PALETTE:
                add_shape_transformed(top_shapes, layer_key, ("poly", el[3]),
                                      (1.0, 0.0, 0.0, 1.0))
        elif kind == "path":
            layer_key = (el[1], el[2])
            if layer_key in PALETTE:
                for sh in path_to_shapes(el[5], el[3]):
                    add_shape_transformed(top_shapes, layer_key, sh,
                                          (1.0, 0.0, 0.0, 1.0))
        elif kind == "sref":
            target, pos, reflect, mag, angle = el[1], el[2], el[3], el[4], el[5]
            lin = local_linear(reflect, mag, angle)
            lk = lin_key(lin)
            placements.append((target, lk, pos[0], pos[1]))
            if (target, lk) not in leaf_cache:
                build_leaf_geom(structures, target, lk, lin, leaf_cache)
        elif kind == "aref":
            target, cols, rows, xy, reflect, mag, angle = (
                el[1], el[2], el[3], el[4], el[5], el[6], el[7])
            cols, rows = max(1, cols), max(1, rows)
            p0, p1, p2 = xy
            dcx, dcy = (p1[0] - p0[0]) / cols, (p1[1] - p0[1]) / cols
            drx, dry = (p2[0] - p0[0]) / rows, (p2[1] - p0[1]) / rows
            lin = local_linear(reflect, mag, angle)
            lk = lin_key(lin)
            if (target, lk) not in leaf_cache:
                build_leaf_geom(structures, target, lk, lin, leaf_cache)
            for r in range(rows):
                for c in range(cols):
                    placements.append((target, lk,
                                       p0[0] + c * dcx + r * drx,
                                       p0[1] + c * dcy + r * dry))

    # Flattened counts and bounds without building a flattened shape list.
    layer_counts = Counter()
    die_bounds = None

    def merge_bounds(b):
        nonlocal die_bounds
        if die_bounds is None:
            die_bounds = b
        else:
            die_bounds = (min(die_bounds[0], b[0]), min(die_bounds[1], b[1]),
                          max(die_bounds[2], b[2]), max(die_bounds[3], b[3]))

    for layer_key, (arr, polys) in top_shapes.items():
        layer_counts[layer_key] += len(arr) // 4 + len(polys)
        for i in range(0, len(arr), 4):
            merge_bounds((min(arr[i], arr[i + 2]), min(arr[i + 1], arr[i + 3]),
                          max(arr[i], arr[i + 2]), max(arr[i + 1], arr[i + 3])))
        for pts in polys:
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            merge_bounds((min(xs), min(ys), max(xs), max(ys)))

    leaf_counts = {}
    leaf_bboxes = {}
    for key, geom in leaf_cache.items():
        bb = None
        counts = {}
        for layer_key, (arr, polys) in geom.items():
            counts[layer_key] = len(arr) // 4 + len(polys)
            for i in range(0, len(arr), 4):
                b = (min(arr[i], arr[i + 2]), min(arr[i + 1], arr[i + 3]),
                     max(arr[i], arr[i + 2]), max(arr[i + 1], arr[i + 3]))
                bb = b if bb is None else (min(bb[0], b[0]), min(bb[1], b[1]),
                                           max(bb[2], b[2]), max(bb[3], b[3]))
            for pts in polys:
                xs = [p[0] for p in pts]
                ys = [p[1] for p in pts]
                b = (min(xs), min(ys), max(xs), max(ys))
                bb = b if bb is None else (min(bb[0], b[0]), min(bb[1], b[1]),
                                           max(bb[2], b[2]), max(bb[3], b[3]))
        leaf_counts[key] = counts
        leaf_bboxes[key] = bb

    key_counts = Counter((target, lk) for target, lk, _, _ in placements)
    for key, mult in key_counts.items():
        for layer_key, n in leaf_counts[key].items():
            layer_counts[layer_key] += n * mult
    for target, lk, gx, gy in placements:
        bb = leaf_bboxes[(target, lk)]
        if bb is not None:
            merge_bounds((bb[0] + gx, bb[1] + gy, bb[2] + gx, bb[3] + gy))

    if die_bounds is None:
        raise GdsError("no renderable geometry found on known Sky130 layers")
    total_counts = Counter()
    for st in structures.values():
        total_counts.update(st["counts"])
    info = {
        "structures": len(structures),
        "srefs": total_counts["srefs"],
        "arefs": total_counts["arefs"],
        "boundaries": total_counts["boundaries"],
        "paths": total_counts["paths"],
        "texts": total_counts["texts"],
        "nodes": total_counts["nodes"],
        "die_bounds_dbu": tuple(round(v, 6) for v in die_bounds),
        "layer_shape_counts": {f"{k[0]}/{k[1]}": v
                               for k, v in sorted(layer_counts.items()) if v},
    }
    return top_shapes, leaf_cache, placements, info


def fill_rect(buf: bytearray, w: int, h: int, x0: int, y0: int, x1: int, y1: int,
              rgb: tuple[int, int, int]) -> None:
    if x0 < 0:
        x0 = 0
    if y0 < 0:
        y0 = 0
    if x1 > w:
        x1 = w
    if y1 > h:
        y1 = h
    if x1 <= x0 or y1 <= y0:
        return
    span = (x1 - x0) * 3
    row = bytes(rgb) * (x1 - x0)
    for y in range(y0, y1):
        off = (y * w + x0) * 3
        buf[off:off + span] = row


def fill_polygon(buf: bytearray, w: int, h: int, pts, rgb) -> None:
    if len(pts) < 3:
        return
    ys = [p[1] for p in pts]
    ymin = max(0, int(math.floor(min(ys))))
    ymax = min(h - 1, int(math.ceil(max(ys))))
    n = len(pts)
    row_rgb = bytes(rgb)
    for y in range(ymin, ymax + 1):
        yc = y + 0.5
        xs = []
        for i in range(n):
            x1, y1 = pts[i]
            x2, y2 = pts[(i + 1) % n]
            if (y1 <= yc < y2) or (y2 <= yc < y1):
                t = (yc - y1) / (y2 - y1)
                xs.append(x1 + t * (x2 - x1))
        if len(xs) < 2:
            continue
        xs.sort()
        for j in range(0, len(xs) - 1, 2):
            xa = max(0, int(math.floor(xs[j] + 0.5)))
            xb = min(w, int(math.floor(xs[j + 1] + 0.5)))
            if xb > xa:
                off = (y * w + xa) * 3
                buf[off:off + (xb - xa) * 3] = row_rgb * (xb - xa)


def render_geometry(top_shapes, leaf_cache, placements, layer_keys, die_bounds,
                    size, margin, ss):
    w = size * ss
    h = size * ss
    m = margin * ss
    dx0, dy0, dx1, dy1 = die_bounds
    dw = max(1e-9, dx1 - dx0)
    dh = max(1e-9, dy1 - dy0)
    avail_w = w - 2 * m
    avail_h = h - 2 * m
    scale = min(avail_w / dw, avail_h / dh)
    draw_w = dw * scale
    draw_h = dh * scale
    off_x = m + (avail_w - draw_w) / 2.0
    off_y = m + (avail_h - draw_h) / 2.0
    py1 = off_y + dy1 * scale
    kx = scale
    ky = -scale

    def draw_entry(entry, tx, ty, rgb):
        arr, polys = entry
        n = len(arr)
        for i in range(0, n, 4):
            x0 = arr[i] + tx
            x1 = arr[i + 2] + tx
            y0 = arr[i + 1] + ty
            y1 = arr[i + 3] + ty
            ix0 = int(round(off_x + (x0 - dx0) * kx))
            ix1 = int(round(off_x + (x1 - dx0) * kx))
            iy0 = int(round(py1 + y1 * ky))
            iy1 = int(round(py1 + y0 * ky))
            if ix1 <= ix0:
                ix1 = ix0 + 1
            if iy1 <= iy0:
                iy1 = iy0 + 1
            fill_rect(buf, w, h, ix0, iy0, ix1, iy1, rgb)
        for pts in polys:
            p2 = [(off_x + (x + tx - dx0) * kx, py1 + (y + ty) * ky)
                  for x, y in pts]
            fill_polygon(buf, w, h, p2, rgb)

    buf = bytearray(bytes(PACKAGE) * (w * h))
    die_box = (int(math.floor(off_x)), int(math.floor(off_y)),
               int(math.ceil(off_x + draw_w)), int(math.ceil(off_y + draw_h)))
    fill_rect(buf, w, h, die_box[0], die_box[1], die_box[2], die_box[3], SILICON)

    ordered = sorted(layer_keys, key=lambda lk: PALETTE[lk][1])
    for layer_key in ordered:
        rgb = PALETTE[layer_key][0]
        entry = top_shapes.get(layer_key)
        if entry is not None:
            draw_entry(entry, 0.0, 0.0, rgb)
        for target, lk, gx, gy in placements:
            layer_geom = leaf_cache[(target, lk)]
            entry = layer_geom.get(layer_key)
            if entry is not None:
                draw_entry(entry, gx, gy, rgb)
    return buf, die_box


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--input", default="die/thingmabob.gds", help="input GDSII file")
    ap.add_argument("--output", default="die/thingmabob_dieshot.png", help="output PNG")
    ap.add_argument("--top", default=None, help="top cell name (auto-detect if omitted)")
    ap.add_argument("--size", type=int, default=DEFAULT_SIZE, help="output PNG edge in pixels")
    args = ap.parse_args(argv)

    in_path = Path(args.input)
    out_path = Path(args.output)
    try:
        gds_bytes = in_path.read_bytes()
    except OSError as exc:
        ap.error(f"cannot read {in_path}: {exc}")
    try:
        parsed = parse_gds(gds_bytes)
        top = find_top(parsed, args.top)
        top_shapes, leaf_cache, placements, info = prepare(parsed, top)
        del parsed
        gc.collect()
        layer_keys = list(top_shapes.keys())
        for geom in leaf_cache.values():
            for k in geom:
                if k not in top_shapes and k not in layer_keys:
                    layer_keys.append(k)
        internal, die_box = render_geometry(
            top_shapes, leaf_cache, placements, layer_keys,
            info["die_bounds_dbu"], args.size, DEFAULT_MARGIN, SUPERSAMPLE)
    except (GdsError, OSError, struct.error, UnicodeDecodeError, IndexError, ValueError) as exc:
        print(f"ERROR  asic dieshot render: {exc}", file=sys.stderr)
        return 1

    final = downsample(internal, args.size * SUPERSAMPLE, SUPERSAMPLE)
    die_box_final = tuple(int(round(v / SUPERSAMPLE)) for v in die_box)
    final = finish_image(final, args.size, DEFAULT_MARGIN, SEED, die_box=die_box_final)

    counts = ",".join(f"{k}:{v}" for k, v in info["layer_shape_counts"].items())
    meta = {
        "Software": f"Thingmabob {RENDERER_VERSION}",
        "Title": "Thingmabob Kestrel T2M core die-shot-style GDSII render",
        "Description": ("Rasterized directly from the flattened LibreLane/OpenROAD "
                        "GDSII geometry; illustrative optical palette, not a "
                        "photograph of fabricated silicon."),
        "Source": in_path.name,
        "Source-SHA256": hashlib.sha256(gds_bytes).hexdigest(),
        "Top-Cell": top,
        "Geometry": (f"structures={info['structures']}; srefs={info['srefs']}; "
                     f"arefs={info['arefs']}; boundaries={info['boundaries']}; "
                     f"paths={info['paths']}; texts={info['texts']}; "
                     f"layers={counts}"),
        "Pixels-SHA256": hashlib.sha256(final).hexdigest(),
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    write_png(out_path, final, args.size, meta)
    print(f"Wrote {out_path} ({args.size} x {args.size} px, {out_path.stat().st_size:,} bytes)")
    print(f"Source {in_path}: top={top}, {info['structures']} structures, "
          f"{info['srefs']:,} SREFs, {info['arefs']:,} AREFs, "
          f"{info['boundaries']:,} boundaries, {info['paths']:,} paths, "
          f"{len(info['layer_shape_counts'])} rendered layers")
    print("Layer shapes: " + ", ".join(
        f"{k}:{v:,}" for k, v in info["layer_shape_counts"].items()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
