#!/usr/bin/env python3
"""Render a clean, annotated die diagram directly from the LibreLane/OpenROAD GDSII.

The parser accepts GDSII streams with BOUNDARY, PATH, BOX, SREF, AREF and
TEXT elements and handles rotations/reflections/magnification.  It supports
the delivered two-level hierarchy (top cell plus leaf standard cells); deeper
nesting raises an error.  Path segments are drawn with square ends (path
end-cap types are not modeled).

The base image is a raster of the real flattened GDS geometry using exact
area coverage per pixel (a deterministic dither table turns fractional pixel
coverage into stochastic coverage, so narrow lower metals do not vanish or
paint over the whole die).  A light optical finish adds bloom, relief, a
slow thin-film hue drift and fine grain.  On top of that, the annotation
stage draws translucent boxes, white labels, edge-pin ticks, callouts and a
title band.  Overlay data is derived from the same GDS stream, with a fixed
rectangular selection policy on the computed 15 x 15 power-bay grid:

  * green boxes: fixed bay-index rectangles that form the densest standard-cell
    (logic + flip-flop + antenna diode) zones of the die (about 507-582 standard
    cells per bay versus ~450 for the die-wide bay mean).  These zones are still
    mostly fill/tap cells, so each box states both its standard-cell count and
    its fill + tap count;
  * blue box: the central bay-aligned zone with the lowest standard-cell count,
    dominated by decap/fill and tap cells;
  * pin ticks and edge captions: signal-pin TEXT record positions, layers, names
    and counts near the die edge;
  * power-grid callout: long top-level met4 (vertical) and met5 (horizontal)
    rectangles, anchored to the computed bay edges.

The boxes are measured placement-density zones, NOT hard macros or functional
blocks; the flattened layout has none.  Colors and lighting are illustrative
and this is not a micrograph or foundry process visualization.
Only the Python standard library is used; PNG/optics helpers are shared with
render_dieshot.py.
"""

from __future__ import annotations

import argparse
import gc
import hashlib
import json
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

RENDERER_VERSION = "thmb-asic-dieshot-5"
DEFAULT_SIZE = 1600
DEFAULT_MARGIN = 18
SUPERSAMPLE = 2
SEED = 1000
TITLE_BAND = 206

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
RT_TEXTTYPE = 0x16
RT_STRING = 0x19
RT_STRANS = 0x1A
RT_MAG = 0x1B
RT_ANGLE = 0x1C
RT_PATHTYPE = 0x21
RT_BOX = 0x2D
RT_BOXTYPE = 0x2E

PACKAGE = (2, 3, 5)
SILICON = (7, 13, 34)

# Sky130A drawing layer/datatype -> (RGB, draw order).  Lower order draws first.
# This is an artistic optical mapping, not a process stack.
PALETTE: dict[tuple[int, int], tuple[tuple[int, int, int], int]] = {
    (64, 20): ((12, 24, 60), 10),      # nwell
    (64, 44): ((9, 18, 46), 11),       # pwell
    (65, 20): ((14, 44, 82), 20),      # diff / active
    (65, 44): ((12, 62, 76), 21),      # tap
    (66, 20): ((52, 40, 92), 30),      # poly
    (66, 44): ((96, 96, 96), 35),      # licon1
    (67, 20): ((32, 68, 122), 40),     # li1
    (67, 44): ((104, 102, 98), 45),    # mcon
    (68, 20): ((72, 92, 116), 50),     # met1
    (68, 44): ((128, 128, 124), 55),   # via
    (69, 20): ((88, 102, 96), 60),     # met2
    (69, 44): ((136, 136, 130), 65),   # via2
    (70, 20): ((150, 152, 106), 70),   # met3
    (70, 44): ((170, 168, 144), 75),   # via3
    (71, 20): ((232, 220, 122), 80),   # met4
    (71, 44): ((236, 232, 196), 85),   # via4
    (72, 20): ((252, 240, 152), 90),   # met5
    (75, 20): ((190, 166, 96), 92),    # capm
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
            texttype = 0
            xy = None
            width = 0
            pathtype = 0
            target = None
            text = None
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
                elif ert == RT_TEXTTYPE:
                    texttype = struct.unpack(">h", ep)[0]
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
                elif ert == RT_STRING:
                    text = ep.rstrip(b"\x00").decode("latin1")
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
                if xy and text is not None:
                    elements.append(("text", layer, texttype, xy[0], text,
                                     bool(strans & 0x8000), mag, angle))
            else:
                counts["nodes"] += 1
        structures[sname] = {"elements": elements, "counts": counts}

    if not structures:
        raise GdsError("no structures in GDSII stream")
    return {"version": version, "library": libname, "unit_user": unit_user,
            "unit_m": unit_m, "structures": structures}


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


# ---------------------------------------------------------------------------
# Annotation data derived from the same GDS stream
# ---------------------------------------------------------------------------

def classify_cell(cell: str) -> str:
    c = cell.replace("sky130_fd_sc_hd__", "")
    if c.startswith("decap_") or c.startswith("fill_"):
        return "fill"
    if c.startswith("tapvpwrvgnd"):
        return "tap"
    if c == "diode_2":
        return "antenna"
    if c.startswith("df") or c.startswith("sedf") or c.startswith("edf"):
        return "flipflop"
    return "logic"


def _strap_clusters(top_shapes, layer: int, vertical: bool):
    entry = top_shapes.get((layer, 20))
    centers = []
    if entry is not None:
        arr = entry[0]
        for i in range(0, len(arr), 4):
            x0, x1 = arr[i], arr[i + 2]
            y0, y1 = arr[i + 1], arr[i + 3]
            w = abs(x1 - x0)
            h = abs(y1 - y0)
            if vertical:
                if h > 2_000_000 and w < 5000:
                    centers.append((min(x0, x1) + w * 0.5) / 1000.0)
            else:
                if w > 2_000_000 and h < 5000:
                    centers.append((min(y0, y1) + h * 0.5) / 1000.0)
    centers.sort()
    groups = []
    for c in centers:
        if groups and c - groups[-1][-1] <= 10.0:
            groups[-1].append(c)
        else:
            groups.append([c])
    return [sum(g) / len(g) for g in groups], len(centers)


def _bay_edges(centers, lo: float, hi: float, name: str, notes: list[str]):
    if len(centers) == 15 and all(centers[i] < centers[i + 1] for i in range(14)):
        edges = [round(lo, 3)]
        for i in range(14):
            edges.append(round((centers[i] + centers[i + 1]) * 0.5, 3))
        edges.append(round(hi, 3))
        notes.append(f"{name}: 15 strap pairs, pitch {((centers[-1] - centers[0]) / 14.0):.2f} um")
        return edges
    notes.append(f"{name}: strap detection returned {len(centers)} clusters; using 15 equal bays")
    return [round(lo + (hi - lo) * i / 15.0, 3) for i in range(16)]


def plan_annotations(parsed: dict, top: str, info: dict, top_shapes) -> dict:
    structures = parsed["structures"]
    top_elements = structures[top]["elements"]
    srefs = []
    texts = []
    for el in top_elements:
        if el[0] == "sref":
            srefs.append((el[1], el[2][0], el[2][1]))
        elif el[0] == "text":
            texts.append((el[1], el[4], el[3][0], el[3][1]))

    dx0, dy0, dx1, dy1 = info["die_bounds_dbu"]
    x_lo, x_hi = dx0 / 1000.0, dx1 / 1000.0
    y_lo, y_hi = dy0 / 1000.0, dy1 / 1000.0
    notes: list[str] = []
    vx, n_vlines = _strap_clusters(top_shapes, 71, True)
    hy, n_hlines = _strap_clusters(top_shapes, 72, False)
    ex = _bay_edges(vx, x_lo, x_hi, "met4 vertical straps", notes)
    ey = _bay_edges(hy, y_lo, y_hi, "met5 horizontal straps", notes)

    # Bay-aligned density zones (bay column/row ranges, end-exclusive).
    spec = [
        ("logic_left", "logic", 1, 4, 1, 14),
        ("logic_top", "logic", 4, 11, 11, 14),
        ("logic_right", "logic", 12, 14, 1, 14),
        ("logic_bottom", "logic", 4, 11, 1, 3),
        ("fill_center", "fill", 6, 11, 5, 8),
    ]
    zone_rect = {}
    zone_counts = {}
    for name, kind, c0, c1, r0, r1 in spec:
        zone_rect[name] = (ex[c0], ex[c1], ey[r0], ey[r1])
        zone_counts[name] = Counter()

    class_counts = Counter()
    for target, x, y in srefs:
        cls = classify_cell(target)
        class_counts[cls] += 1
        xu = x / 1000.0
        yu = y / 1000.0
        for name, (x0, x1, y0, y1) in zone_rect.items():
            if x0 <= xu < x1 and y0 <= yu < y1:
                zone_counts[name][cls] += 1

    pins = []
    pin_counts = Counter()
    pin_groups: dict[str, Counter] = {}
    pin_layers: dict[str, int] = {}
    for layer, name, x, y in texts:
        if name in ("VGND", "VPWR"):
            continue
        xu = x / 1000.0
        yu = y / 1000.0
        if yu > y_hi - 5.0:
            side = "top"
        elif yu < y_lo + 5.0:
            side = "bottom"
        elif xu < x_lo + 5.0:
            side = "left"
        elif xu > x_hi - 5.0:
            side = "right"
        else:
            side = "inner"
        pin_counts[side] += 1
        if side != "inner":
            pins.append((xu, yu, side))
            base_name = name.split("[")[0]
            grp = pin_groups.get(side)
            if grp is None:
                grp = pin_groups[side] = Counter()
            grp[base_name] += 1
            pin_layers[side] = layer

    zones = []
    for name, kind, c0, c1, r0, r1 in spec:
        zc = zone_counts[name]
        std = zc["logic"] + zc["flipflop"] + zc["antenna"]
        zones.append({"name": name, "kind": kind, "rect": zone_rect[name],
                      "counts": dict(zc), "std": std})

    return {
        "classes": dict(class_counts), "zones": zones, "pins": pins,
        "pin_counts": dict(pin_counts),
        "pin_groups": {s: dict(c) for s, c in pin_groups.items()},
        "pin_layers": pin_layers, "bays": {"x": ex, "y": ey},
        "strap_centers_x": vx, "strap_centers_y": hy,
        "strap_lines": [n_vlines, n_hlines], "strap_pairs": [len(vx), len(hy)],
        "notes": notes, "die_w_um": x_hi - x_lo, "die_h_um": y_hi - y_lo,
    }


# ---------------------------------------------------------------------------
# Rasterizer
# ---------------------------------------------------------------------------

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


DITHER_W = 512
DITHER_MASK = 511


def _make_dither():
    tab = bytearray(DITHER_W * DITHER_W)
    h = 0x13579BDF
    for i in range(len(tab)):
        h = (h * 1664525 + 1013904223) & 0xFFFFFFFF
        tab[i] = (h >> 24) & 0xFF
    return bytes(tab)


DITHER = _make_dither()


def render_geometry(top_shapes, leaf_cache, placements, layer_keys, die_bounds,
                    size, margin, ss):
    """Rasterize real GDS geometry with area-proportional pixel coverage."""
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
    dither = DITHER

    buf = bytearray(bytes(PACKAGE) * (w * h))
    die_box = (int(math.floor(off_x)), int(math.floor(off_y)),
               int(math.ceil(off_x + draw_w)), int(math.ceil(off_y + draw_h)))
    fill_rect(buf, w, h, die_box[0], die_box[1], die_box[2], die_box[3], SILICON)

    def draw_entry(entry, tx, ty, rgb):
        arr, polys = entry
        n = len(arr)
        for i in range(0, n, 4):
            fx0 = off_x + (arr[i] + tx - dx0) * scale
            fx1 = off_x + (arr[i + 2] + tx - dx0) * scale
            fy1 = off_y + (dy1 - (arr[i + 3] + ty)) * scale
            fy0 = off_y + (dy1 - (arr[i + 1] + ty)) * scale
            if fx1 <= 0.0 or fy0 <= 0.0 or fx0 >= w or fy1 >= h:
                continue
            ix_lo = int(math.floor(fx0))
            ix_hi = int(math.ceil(fx1))
            iy_lo = int(math.floor(fy1))
            iy_hi = int(math.ceil(fy0))
            if ix_lo < 0:
                ix_lo = 0
            if iy_lo < 0:
                iy_lo = 0
            if ix_hi > w:
                ix_hi = w
            if iy_hi > h:
                iy_hi = h
            if ix_hi <= ix_lo or iy_hi <= iy_lo:
                continue
            fxfl = int(math.ceil(fx0))
            if fxfl < ix_lo:
                fxfl = ix_lo
            elif fxfl > ix_hi:
                fxfl = ix_hi
            fxfh = int(math.floor(fx1))
            if fxfh < ix_lo:
                fxfh = ix_lo
            elif fxfh > ix_hi:
                fxfh = ix_hi
            yfl = int(math.ceil(fy1))
            if yfl < iy_lo:
                yfl = iy_lo
            elif yfl > iy_hi:
                yfl = iy_hi
            yfh = int(math.floor(fy0))
            if yfh < iy_lo:
                yfh = iy_lo
            elif yfh > iy_hi:
                yfh = iy_hi
            if fxfh > fxfl and yfh > yfl:
                fill_rect(buf, w, h, fxfl, yfl, fxfh, yfh, rgb)
            r, g, b = rgb
            edge_cols = []
            if fxfh > fxfl:
                for ix in range(ix_lo, fxfl):
                    cx = (ix + 1) - fx0
                    if cx > 0.0:
                        cxi = int(cx * 256.0 + 0.5)
                        if cxi > 0:
                            edge_cols.append((ix, cxi))
                for ix in range(fxfh, ix_hi):
                    cx = fx1 - ix
                    if cx > 0.0:
                        cxi = int(cx * 256.0 + 0.5)
                        if cxi > 0:
                            edge_cols.append((ix, cxi))
            else:
                for ix in range(ix_lo, ix_hi):
                    cx = min(ix + 1, fx1) - max(ix, fx0)
                    if cx > 0.0:
                        cxi = int(cx * 256.0 + 0.5)
                        if cxi > 0:
                            edge_cols.append((ix, cxi))
            for iy in range(iy_lo, iy_hi):
                cy = min(iy + 1, fy0) - max(iy, fy1)
                if cy <= 0.0:
                    continue
                base = iy * w
                dbase = (iy & DITHER_MASK) << 9
                if yfl <= iy < yfh:
                    for ix, cxi in edge_cols:
                        if dither[dbase | (ix & DITHER_MASK)] < cxi:
                            o = (base + ix) * 3
                            buf[o] = r
                            buf[o + 1] = g
                            buf[o + 2] = b
                elif cy >= 0.999 and fxfh > fxfl:
                    thr = 255 if cy >= 0.9999 else int(cy * 256.0 + 0.5)
                    for ix in range(fxfl, fxfh):
                        if dither[dbase | (ix & DITHER_MASK)] < thr:
                            o = (base + ix) * 3
                            buf[o] = r
                            buf[o + 1] = g
                            buf[o + 2] = b
                    for ix, cxi in edge_cols:
                        t = cxi * cy
                        if t > 255.0:
                            t = 255.0
                        if dither[dbase | (ix & DITHER_MASK)] < int(t + 0.5):
                            o = (base + ix) * 3
                            buf[o] = r
                            buf[o + 1] = g
                            buf[o + 2] = b
                else:
                    for ix, cxi in edge_cols:
                        t = cxi * cy
                        if t > 255.0:
                            t = 255.0
                        if dither[dbase | (ix & DITHER_MASK)] < int(t + 0.5):
                            o = (base + ix) * 3
                            buf[o] = r
                            buf[o + 1] = g
                            buf[o + 2] = b
        for pts in polys:
            p2 = [(off_x + (x + tx - dx0) * scale, off_y + (dy1 - (y + ty)) * scale)
                  for x, y in pts]
            fill_polygon(buf, w, h, p2, rgb)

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


# ---------------------------------------------------------------------------
# Annotation drawing: 5x7 bitmap font, alpha blending, overlay composition
# ---------------------------------------------------------------------------

def _glyph(*rows: str) -> tuple[str, ...]:
    return rows


FONT_GLYPHS: dict[str, tuple[str, ...]] = {
    "A": _glyph("01110", "10001", "10001", "11111", "10001", "10001", "10001"),
    "B": _glyph("11110", "10001", "10001", "11110", "10001", "10001", "11110"),
    "C": _glyph("01110", "10001", "10000", "10000", "10000", "10001", "01110"),
    "D": _glyph("11110", "10001", "10001", "10001", "10001", "10001", "11110"),
    "E": _glyph("11111", "10000", "10000", "11110", "10000", "10000", "11111"),
    "F": _glyph("11111", "10000", "10000", "11110", "10000", "10000", "10000"),
    "G": _glyph("01110", "10001", "10000", "10111", "10001", "10001", "01111"),
    "H": _glyph("10001", "10001", "10001", "11111", "10001", "10001", "10001"),
    "I": _glyph("11111", "00100", "00100", "00100", "00100", "00100", "11111"),
    "J": _glyph("00111", "00010", "00010", "00010", "00010", "10010", "01100"),
    "K": _glyph("10001", "10010", "10100", "11000", "10100", "10010", "10001"),
    "L": _glyph("10000", "10000", "10000", "10000", "10000", "10000", "11111"),
    "M": _glyph("10001", "11011", "10101", "10101", "10001", "10001", "10001"),
    "N": _glyph("10001", "11001", "10101", "10011", "10001", "10001", "10001"),
    "O": _glyph("01110", "10001", "10001", "10001", "10001", "10001", "01110"),
    "P": _glyph("11110", "10001", "10001", "11110", "10000", "10000", "10000"),
    "Q": _glyph("01110", "10001", "10001", "10001", "10101", "10010", "01101"),
    "R": _glyph("11110", "10001", "10001", "11110", "10100", "10010", "10001"),
    "S": _glyph("01111", "10000", "10000", "01110", "00001", "00001", "11110"),
    "T": _glyph("11111", "00100", "00100", "00100", "00100", "00100", "00100"),
    "U": _glyph("10001", "10001", "10001", "10001", "10001", "10001", "01110"),
    "V": _glyph("10001", "10001", "10001", "10001", "10001", "01010", "00100"),
    "W": _glyph("10001", "10001", "10001", "10101", "10101", "11011", "10001"),
    "X": _glyph("10001", "10001", "01010", "00100", "01010", "10001", "10001"),
    "Y": _glyph("10001", "10001", "01010", "00100", "00100", "00100", "00100"),
    "Z": _glyph("11111", "00001", "00010", "00100", "01000", "10000", "11111"),
    "0": _glyph("01110", "10001", "10011", "10101", "11001", "10001", "01110"),
    "1": _glyph("00100", "01100", "00100", "00100", "00100", "00100", "01110"),
    "2": _glyph("01110", "10001", "00001", "00010", "00100", "01000", "11111"),
    "3": _glyph("11110", "00001", "00001", "01110", "00001", "00001", "11110"),
    "4": _glyph("00010", "00110", "01010", "10010", "11111", "00010", "00010"),
    "5": _glyph("11111", "10000", "11110", "00001", "00001", "10001", "01110"),
    "6": _glyph("00110", "01000", "10000", "11110", "10001", "10001", "01110"),
    "7": _glyph("11111", "00001", "00010", "00100", "01000", "01000", "01000"),
    "8": _glyph("01110", "10001", "10001", "01110", "10001", "10001", "01110"),
    "9": _glyph("01110", "10001", "10001", "01111", "00001", "00010", "01100"),
    " ": _glyph("00000", "00000", "00000", "00000", "00000", "00000", "00000"),
    "-": _glyph("00000", "00000", "00000", "11111", "00000", "00000", "00000"),
    ".": _glyph("00000", "00000", "00000", "00000", "00000", "01100", "01100"),
    ",": _glyph("00000", "00000", "00000", "00000", "00110", "00100", "01000"),
    ":": _glyph("00000", "00110", "00110", "00000", "00110", "00110", "00000"),
    ";": _glyph("00000", "00110", "00110", "00000", "00110", "00100", "01000"),
    "/": _glyph("00001", "00010", "00010", "00100", "01000", "01000", "10000"),
    "(": _glyph("00010", "00100", "01000", "01000", "01000", "00100", "00010"),
    ")": _glyph("01000", "00100", "00010", "00010", "00010", "00100", "01000"),
    "[": _glyph("01110", "01000", "01000", "01000", "01000", "01000", "01110"),
    "]": _glyph("01110", "00010", "00010", "00010", "00010", "00010", "01110"),
    "_": _glyph("00000", "00000", "00000", "00000", "00000", "00000", "11111"),
    "+": _glyph("00000", "00100", "00100", "11111", "00100", "00100", "00000"),
    "=": _glyph("00000", "00000", "11111", "00000", "11111", "00000", "00000"),
    "|": _glyph("00100", "00100", "00100", "00100", "00100", "00100", "00100"),
    "%": _glyph("11000", "11001", "00010", "00100", "01000", "10011", "00011"),
    "#": _glyph("01010", "01010", "11111", "01010", "11111", "01010", "01010"),
    "!": _glyph("00100", "00100", "00100", "00100", "00100", "00000", "00100"),
    "?": _glyph("01110", "10001", "00001", "00010", "00100", "00000", "00100"),
    ">": _glyph("10000", "01000", "00100", "00010", "00100", "01000", "10000"),
    "<": _glyph("00001", "00010", "00100", "01000", "00100", "00010", "00001"),
    "&": _glyph("01100", "10010", "10100", "01000", "10101", "10010", "01101"),
    "'": _glyph("00100", "00100", "01000", "00000", "00000", "00000", "00000"),
    "*": _glyph("00000", "00100", "10101", "01110", "10101", "00100", "00000"),
    "@": _glyph("01110", "10001", "10111", "10101", "10111", "10000", "01110"),
}


def text_width(text: str, s: int, spacing: int = 1) -> int:
    if not text:
        return 0
    return (len(text) * 5 + (len(text) - 1) * spacing) * s


def alpha_rect(buf: bytearray, w: int, h: int, x0: int, y0: int, x1: int, y1: int,
               rgb: tuple[int, int, int], alpha: int) -> None:
    """Alpha-blend a solid rectangle over the RGB buffer."""
    if x0 < 0:
        x0 = 0
    if y0 < 0:
        y0 = 0
    if x1 > w:
        x1 = w
    if y1 > h:
        y1 = h
    if x1 <= x0 or y1 <= y0 or alpha <= 0:
        return
    if alpha >= 255:
        fill_rect(buf, w, h, x0, y0, x1, y1, rgb)
        return
    ia = 255 - alpha
    tables = [bytes((v * ia + c * alpha + 127) // 255 for v in range(256)) for c in rgb]
    for y in range(y0, y1):
        base = y * w * 3
        for k in range(3):
            start = base + x0 * 3 + k
            end = base + x1 * 3
            buf[start:end:3] = buf[start:end:3].translate(tables[k])


def edge_rect(buf: bytearray, w: int, h: int, x0: int, y0: int, x1: int, y1: int,
              rgb: tuple[int, int, int], alpha: int, thick: int) -> None:
    alpha_rect(buf, w, h, x0, y0, x1, y0 + thick, rgb, alpha)
    alpha_rect(buf, w, h, x0, y1 - thick, x1, y1, rgb, alpha)
    alpha_rect(buf, w, h, x0, y0 + thick, x0 + thick, y1 - thick, rgb, alpha)
    alpha_rect(buf, w, h, x1 - thick, y0 + thick, x1, y1 - thick, rgb, alpha)


def draw_text(buf: bytearray, w: int, h: int, x: int, y: int, text: str, s: int,
              color: tuple[int, int, int], spacing: int = 1, align: str = "left",
              rotate: int = 0, shadow: bool = False, bold: int = 0) -> None:
    """Draw uppercase 5x7 bitmap text; rotate=90 reads top-to-bottom."""
    text = text.upper()
    tw = text_width(text, s, spacing)
    if align == "center":
        if rotate == 0:
            x -= tw // 2
        else:
            y -= tw // 2

    def stamp(col, ox=0, oy=0, extra=0):
        for idx, ch in enumerate(text):
            glyph = FONT_GLYPHS.get(ch, FONT_GLYPHS["?"])
            if rotate == 0:
                gx = x + ox + idx * (5 + spacing) * s
                gy = y + oy
                for r_i, row in enumerate(glyph):
                    y0 = gy + r_i * s
                    for c_i, bit in enumerate(row):
                        if bit == "1":
                            x0 = gx + c_i * s
                            fill_rect(buf, w, h, x0, y0, x0 + s + extra, y0 + s, col)
            else:
                gx = x + ox
                gy = y + oy + idx * (5 + spacing) * s
                for r_i, row in enumerate(glyph):
                    x0 = gx + (6 - r_i) * s
                    for c_i, bit in enumerate(row):
                        if bit == "1":
                            y0 = gy + c_i * s
                            fill_rect(buf, w, h, x0, y0, x0 + s + extra, y0 + s, col)

    if shadow:
        dark = (5, 8, 14)
        stamp(dark, 2, 2)
        for ox, oy in ((1, 0), (-1, 0), (0, 1), (0, -1),
                       (1, 1), (-1, -1), (1, -1), (-1, 1)):
            stamp(dark, ox, oy)
    stamp(color, 0, 0, extra=bold)


def draw_label_block(buf: bytearray, w: int, h: int, cx: int, cy: int, lines,
                     shadow: bool = True, gap: int = 6) -> None:
    total = 0
    for text, s, _col in lines:
        total += (7 * s) if s else 8
    total += gap * (len(lines) - 1)
    y = cy - total // 2
    for text, s, col in lines:
        if not text:
            y += 8 + gap
            continue
        draw_text(buf, w, h, cx, y, text, s, col, align="center", shadow=shadow)
        y += 7 * s + gap


def compose_annotated(base: bytearray, size: int, margin: int, info: dict,
                      plan: dict, version: str):
    """Paste the rendered die on a canvas and draw GDS-derived annotations."""
    dx0, dy0, dx1, dy1 = info["die_bounds_dbu"]
    scale = min((size - 2 * margin) / (dx1 - dx0),
                (size - 2 * margin) / (dy1 - dy0))
    draw_w = (dx1 - dx0) * scale
    draw_h = (dy1 - dy0) * scale
    off_x = margin + ((size - 2 * margin) - draw_w) / 2.0
    off_y = margin + ((size - 2 * margin) - draw_h) / 2.0

    def PX(um: float) -> int:
        return int(round(off_x + (um * 1000.0 - dx0) * scale))

    def PY(um: float) -> int:
        return int(round(off_y + (dy1 - um * 1000.0) * scale))

    W = size
    H = size + TITLE_BAND
    buf = bytearray(bytes((4, 6, 10)) * (W * H))
    buf[0:size * W * 3] = base[0:size * W * 3]

    x_hi = dx1 / 1000.0
    y_hi = dy1 / 1000.0
    x_lo = dx0 / 1000.0
    y_lo = dy0 / 1000.0
    die_left, die_right = PX(x_lo), PX(x_hi)
    die_top, die_bottom = PY(y_hi), PY(y_lo)

    zone_style = {
        "logic": {"fill": (80, 220, 130), "alpha": 48, "edge": (150, 250, 186),
                  "sub": (212, 246, 228)},
        "fill": {"fill": (66, 148, 255), "alpha": 46, "edge": (134, 206, 255),
                 "sub": (212, 228, 255)},
    }
    white = (246, 248, 250)

    # Translucent measured-density zones with bright outlines.
    for z in plan["zones"]:
        x0, x1, y0, y1 = z["rect"]
        px0, px1 = PX(x0), PX(x1)
        py0, py1 = PY(y1), PY(y0)
        st = zone_style[z["kind"]]
        alpha_rect(buf, W, H, px0, py0, px1, py1, st["fill"], st["alpha"])
        edge_rect(buf, W, H, px0 - 2, py0 - 2, px1 + 2, py1 + 2, (3, 6, 12), 150, 2)
        edge_rect(buf, W, H, px0, py0, px1, py1, st["edge"], 242, 2)
        cx = (px0 + px1) // 2
        cy = (py0 + py1) // 2
        zc = z["counts"]
        if z["kind"] == "logic":
            ft = zc.get("fill", 0) + zc.get("tap", 0)
            lines = [
                ("STD-CELL", 3, white),
                ("DENSE ZONE", 3, white),
                ("", 0, None),
                (f"{z['std']:,} STD CELLS", 2, st["sub"]),
                (f"{ft:,} FILL + TAP", 2, st["sub"]),
            ]
        else:
            fill_n = zc.get("fill", 0)
            tap_n = zc.get("tap", 0)
            lines = [
                ("DECAP + FILL", 3, white),
                ("FIELD", 3, white),
                ("", 0, None),
                (f"{z['std']:,} STD CELLS", 2, st["sub"]),
                (f"{fill_n:,} FILL + {tap_n:,} TAP", 2, st["sub"]),
            ]
        draw_label_block(buf, W, H, cx, cy, lines)

    # Real signal-pin ticks on the die edge (TEXT records on the top cell).
    tick = (255, 208, 112)
    for xu, yu, side in plan["pins"]:
        px = PX(xu)
        py = PY(yu)
        if side == "top":
            alpha_rect(buf, W, H, px - 2, die_top + 2, px + 2, die_top + 6, tick, 240)
        elif side == "bottom":
            alpha_rect(buf, W, H, px - 2, die_bottom - 6, px + 2, die_bottom - 2, tick, 240)
        elif side == "left":
            alpha_rect(buf, W, H, die_left + 2, py - 2, die_left + 6, py + 2, tick, 240)
        else:
            alpha_rect(buf, W, H, die_right - 6, py - 2, die_right - 2, py + 2, tick, 240)

    pin_ink = (255, 220, 136)
    plate = (6, 10, 18)
    pc = plan["pin_counts"]
    n_top = pc.get("top", 0)
    n_bottom = pc.get("bottom", 0)
    n_left = pc.get("left", 0)
    n_right = pc.get("right", 0)

    def caption_plate(cx, cy, text, tx=None, ty=None, vertical=False, alpha=175):
        tw = text_width(text.upper(), 2)
        if vertical:
            x0 = (tx if tx is not None else cx) - 7
            y0 = cy - tw // 2 - 10
            alpha_rect(buf, W, H, x0, y0, x0 + 30, cy + tw // 2 + 10, plate, alpha)
            draw_text(buf, W, H, x0 + 8, cy, text, 2, pin_ink, align="center",
                      rotate=90)
        else:
            x0 = cx - tw // 2 - 12
            y0 = cy
            alpha_rect(buf, W, H, x0, y0, x0 + tw + 24, y0 + 24, plate, alpha)
            draw_text(buf, W, H, cx, y0 + 5, text, 2, pin_ink, align="center")

    layer_names = {69: "MET2", 70: "MET3"}

    def pin_caption(side: str, n: int) -> str:
        groups = plan["pin_groups"].get(side, {})
        names = sorted(groups)
        if side == "top":
            parts = []
            if any(nm.startswith("imem_") for nm in names):
                parts.append("IMEM BUS")
            if any(nm.startswith("dmem_") for nm in names):
                parts.append("DMEM BUS")
            parts.extend(nm.upper() for nm in names
                         if not nm.startswith(("imem_", "dmem_")))
            text = ", ".join(parts)
        else:
            text = ", ".join(nm.upper() for nm in names)
        layer = layer_names.get(plan["pin_layers"].get(side, -1), "PIN")
        return f"{side.upper()} EDGE: {n} SIGNAL PINS ({layer}) - {text}"

    caption_plate(W // 2, die_top + 10, pin_caption("top", n_top))
    caption_plate(W // 2, die_bottom - 34, pin_caption("bottom", n_bottom))
    caption_plate(die_left + 12, (die_top + die_bottom) // 2,
                  pin_caption("left", n_left),
                  tx=die_left + 12, vertical=True)
    caption_plate(die_right - 26, (die_top + die_bottom) // 2,
                  pin_caption("right", n_right),
                  tx=die_right - 26, vertical=True)

    # Power-grid callout in the open band above the central fill field,
    # anchored to the computed bay edges of the top, right and centre zones.
    zn = {z["name"]: z for z in plan["zones"]}
    if all(k in zn for k in ("logic_top", "logic_right", "fill_center")):
        cx = (PX(zn["logic_top"]["rect"][0]) + PX(zn["logic_right"]["rect"][0])) // 2
        cy = (PY(zn["logic_top"]["rect"][2]) + PY(zn["fill_center"]["rect"][3])) // 2
    else:
        cx, cy = W // 2, size // 2
    vxs = plan["strap_centers_x"]
    hys = plan["strap_centers_y"]
    if len(vxs) == 15 and len(hys) == 15:
        pitch = ((vxs[-1] - vxs[0]) / 14.0 + (hys[-1] - hys[0]) / 14.0) * 0.5
    else:
        pitch = 0.0
    callout = [
        ("MET4 / MET5 POWER GRID", 3, (255, 232, 150)),
        (f"15 x 15 STRAP PAIRS - 1.6 UM WIDE - {pitch:.1f} UM PITCH", 2, (216, 224, 236)),
        (f"{plan['strap_lines'][0]} MET4 + {plan['strap_lines'][1]} MET5 LONG STRAPS (VGND / VPWR)", 2, (158, 220, 255)),
    ]
    cw = max(text_width(t, s) for t, s, _ in callout) + 44
    ch = (7 * 3 + 6 + 7 * 2 + 6 + 7 * 2) + 30
    edge_rect(buf, W, H, cx - cw // 2 - 1, cy - ch // 2 - 1,
              cx + cw // 2 + 1, cy + ch // 2 + 1, (232, 190, 96), 190, 1)
    alpha_rect(buf, W, H, cx - cw // 2, cy - ch // 2,
               cx + cw // 2, cy + ch // 2, (6, 10, 18), 185)
    draw_label_block(buf, W, H, cx, cy, callout, shadow=False, gap=6)
    alpha_rect(buf, W, H, cx - 45, cy - ch // 2 + 8, cx + 45, cy - ch // 2 + 11,
               (244, 220, 128), 235)

    # ---- Title band -------------------------------------------------------
    by = size
    alpha_rect(buf, W, H, 0, by, W, H, (4, 6, 10), 255)
    alpha_rect(buf, W, H, 0, by, W, by + 2, (232, 190, 96), 255)
    alpha_rect(buf, W, H, 0, by + 5, W, by + 6, (32, 48, 76), 255)
    alpha_rect(buf, W, H, 1052, by + 22, 1053, H - 22, (28, 40, 62), 255)

    cls = plan["classes"]
    n_logic = cls.get("logic", 0)
    n_ff = cls.get("flipflop", 0)
    n_ant = cls.get("antenna", 0)
    n_tap = cls.get("tap", 0)
    n_fill = cls.get("fill", 0)
    n_total = n_logic + n_ff + n_ant + n_tap + n_fill
    n_std = n_logic + n_ff + n_ant + n_tap
    n_pins = sum(pc.get(s, 0) for s in ("top", "bottom", "left", "right"))
    n_pairs_x, n_pairs_y = plan["strap_pairs"]

    draw_text(buf, W, H, 34, 1624, "KESTREL T2M CORE", 5, (247, 241, 216), bold=1)
    draw_text(buf, W, H, 34, 1674,
              "4-STRAND P-CORE - SKY130A - 4.887 MM2 - 12.5 MHZ SIGN-OFF AT 80 NS",
              2, (142, 202, 242))
    draw_text(buf, W, H, 34, 1700,
              f"{n_total:,} INSTANCES: {n_std:,} STD/TAP/DIODE + {n_fill:,} DECAP/FILL",
              2, (206, 212, 222))
    draw_text(buf, W, H, 34, 1726,
              f"{n_logic:,} LOGIC - {n_ff:,} FLIP-FLOPS - {n_ant:,} DIODES - {n_tap:,} TAP CELLS",
              2, (206, 212, 222))
    draw_text(buf, W, H, 34, 1752,
              "RTL: 4 STRANDS - 128 x 64-BIT RF - ALU / SHIFT / MULX - SIMD + CRC32C - LDST",
              2, (206, 212, 222))
    draw_text(buf, W, H, 34, 1778,
              "MEASURED PLACEMENT ZONES, NOT MACROS - OPTICAL-STYLE RENDER, NOT A MICROGRAPH",
              2, (236, 196, 120))

    lx = 1064
    draw_text(buf, W, H, lx, 1626, "OVERLAYS: MEASURED FROM GDS", 2, (232, 190, 96))
    legend = [
        ((132, 236, 168), f"STD-CELL DENSE ZONES ({sum(z['std'] for z in plan['zones'] if z['kind'] == 'logic'):,} STD CELLS)"),
        ((104, 180, 255), "DECAP + FILL FIELD ZONE"),
        ((244, 220, 128), f"MET4 / MET5 POWER STRAPS - {n_pairs_x} x {n_pairs_y}"),
        ((255, 208, 112), f"{n_pins} SIGNAL PINS ON DIE EDGE"),
        ((255, 146, 72), f"ANTENNA DIODES - {n_ant:,} IN CORE"),
    ]
    ly = 1658
    for rgb, label in legend:
        alpha_rect(buf, W, H, lx, ly + 1, lx + 13, ly + 14, rgb, 245)
        draw_text(buf, W, H, lx + 24, ly, label, 2, (216, 224, 234))
        ly += 29

    summary = {
        "renderer": version,
        "classes": dict(cls),
        "zones": [{"name": z["name"], "kind": z["kind"],
                   "rect_um": [round(v, 3) for v in z["rect"]],
                   "counts": z["counts"], "std_cells": z["std"]}
                  for z in plan["zones"]],
        "pins": dict(pc),
        "strap_pairs": plan["strap_pairs"],
        "strap_long_lines": plan["strap_lines"],
        "notes": plan["notes"],
    }
    return buf, W, H, summary


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--input", default="die/thingmabob.gds", help="input GDSII file")
    ap.add_argument("--output", default="die/thingmabob_dieshot.png", help="output PNG")
    ap.add_argument("--top", default=None, help="top cell name (auto-detect if omitted)")
    ap.add_argument("--size", type=int, default=DEFAULT_SIZE,
                    help="die image edge in pixels (annotated layout requires 1600)")
    ap.add_argument("--no-annotate", action="store_true",
                    help="write only the plain rendered die (no overlay or title band)")
    args = ap.parse_args(argv)
    if not args.no_annotate and args.size != DEFAULT_SIZE:
        ap.error(f"the annotated layout requires --size {DEFAULT_SIZE}; "
                 "use --no-annotate for other sizes")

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
        plan = plan_annotations(parsed, top, info, top_shapes)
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
    summary = None
    if args.no_annotate:
        W, H = args.size, args.size
    else:
        final, W, H, summary = compose_annotated(
            final, args.size, DEFAULT_MARGIN, info, plan, RENDERER_VERSION)
    meta = {
        "Software": f"Thingmabob {RENDERER_VERSION}",
        "Title": "Thingmabob Kestrel T2M core - annotated die diagram (GDSII render)",
        "Description": ("Rasterized directly from the flattened LibreLane/OpenROAD "
                        "GDSII geometry with translucent measured placement-density "
                        "zones, edge-pin ticks, callouts and a title band, all computed "
                        "from the same GDS stream. Illustrative optical palette; not a "
                        "micrograph or fabricated-silicon image."),
        "Source": in_path.name,
        "Source-SHA256": hashlib.sha256(gds_bytes).hexdigest(),
        "Top-Cell": top,
        "Geometry": (f"structures={info['structures']}; srefs={info['srefs']}; "
                     f"arefs={info['arefs']}; boundaries={info['boundaries']}; "
                     f"paths={info['paths']}; texts={info['texts']}; "
                     f"layers={counts}"),
        "Pixels-SHA256": hashlib.sha256(final).hexdigest(),
    }
    if summary is not None:
        meta["Annotation"] = (
            "Green and blue boxes are measured placement-density zones from top-cell "
            "SREF targets (standard-cell logic/flip-flop/antenna count per computed "
            "15x15 power bay); the rectangles are a fixed bay-index selection, not hard "
            "macros or functional blocks. Pin ticks, layer tags and group captions come "
            "from top-cell TEXT records. Strap numbers come from long top-level met4/met5 "
            "rectangles; the callout is anchored to the computed zone edges and bay pitch.")
        meta["Overlay-Data"] = json.dumps(summary, separators=(",", ":"), sort_keys=True)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    write_png(out_path, final, W, H, meta)
    print(f"Wrote {out_path} ({W} x {H} px, {out_path.stat().st_size:,} bytes)")
    print(f"Source {in_path}: top={top}, {info['structures']} structures, "
          f"{info['srefs']:,} SREFs, {info['arefs']:,} AREFs, "
          f"{info['boundaries']:,} boundaries, {info['paths']:,} paths, "
          f"{len(info['layer_shape_counts'])} rendered layers")
    print("Layer shapes: " + ", ".join(
        f"{k}:{v:,}" for k, v in info["layer_shape_counts"].items()))
    if summary is not None:
        print("Annotation classes: " + ", ".join(
            f"{k}={v:,}" for k, v in sorted(summary["classes"].items())))
        print("Annotation zones: " + "; ".join(
            f"{z['name']} {z['std_cells']:,} std cells {z['counts']}"
            for z in summary["zones"]))
        print(f"Annotation pins: {summary['pins']}; strap pairs: {summary['strap_pairs']}; "
              + "; ".join(summary["notes"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
