#!/usr/bin/env python3
"""PNG and optical post-processing helpers shared by the ASIC die renderer.

`tools/render_asic_dieshot.py` imports these helpers.  Only the Python
standard library is used, and output is deterministic for a given input.
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path


class GdsError(Exception):
    pass


def parse_real8(raw: bytes) -> float:
    sign = -1.0 if raw[0] & 0x80 else 1.0
    exponent = (raw[0] & 0x7F) - 64
    mantissa = int.from_bytes(raw[1:], "big") / float(1 << 56)
    return sign * mantissa * (16.0 ** exponent)


def downsample(buf: bytearray, w: int, ss: int) -> bytearray:
    out_w = w // ss
    out = bytearray(out_w * out_w * 3)
    stride = w * 3
    for y in range(out_w):
        row0 = (y * ss) * stride
        row1 = row0 + stride
        out_off = y * out_w * 3
        for x in range(out_w):
            a = row0 + x * ss * 3
            b = row1 + x * ss * 3
            r = (buf[a] + buf[a + 3] + buf[b] + buf[b + 3] + 2) >> 2
            g = (buf[a + 1] + buf[a + 4] + buf[b + 1] + buf[b + 4] + 2) >> 2
            bl = (buf[a + 2] + buf[a + 5] + buf[b + 2] + buf[b + 5] + 2) >> 2
            out[out_off] = r
            out[out_off + 1] = g
            out[out_off + 2] = bl
            out_off += 3
    return out


def finish_image(buf: bytearray, size: int, margin: int, seed: int,
                 die_box: tuple[int, int, int, int] | None = None) -> bytearray:
    """Apply restrained edge relief and lighting so the GDS geometry stays crisp.

    The layout layers already carry the visual information.  This pass only
    adds subtle directional relief from real GDS edges, gentle illumination,
    a soft vignette and deterministic fine grain.  It intentionally avoids
    bloom, specular sweeps and heavy thin-film tinting that wash out detail.
    """
    n = size
    if die_box is None:
        die_box = (margin, margin, n - margin, n - margin)
    bx0, by0, bx1, by1 = die_box
    lum = [0.0] * (n * n)
    for p in range(n * n):
        off = p * 3
        lum[p] = 0.2126 * buf[off] + 0.7152 * buf[off + 1] + 0.0722 * buf[off + 2]
    out = bytearray(n * n * 3)
    margin_f = float(max(1, margin))
    for y in range(n):
        ny = (y + 0.5) / n
        in_y = by0 <= y < by1
        row = y * n
        for x in range(n):
            off = (row + x) * 3
            r = float(buf[off])
            g = float(buf[off + 1])
            b = float(buf[off + 2])
            h = (x * 374761393 + y * 668265263 + seed * 2246822519) & 0xFFFFFFFF
            h = ((h ^ (h >> 13)) * 1274126177) & 0xFFFFFFFF
            noise = ((h >> 16) & 255) / 255.0 - 0.5
            if in_y and bx0 <= x < bx1:
                if 0 < x < n - 1 and 0 < y < n - 1:
                    relief = ((lum[row + x + 1] + lum[row + n + x]) -
                              (lum[row + x - 1] + lum[row - n + x])) * 0.05
                    if relief > 12.0:
                        relief = 12.0
                    elif relief < -12.0:
                        relief = -12.0
                else:
                    relief = 0.0
                nx = (x + 0.5) / n
                lit = 1.035 - 0.07 * (0.5 * nx + 0.5 * ny)
                vx = nx - 0.5
                vy = ny - 0.5
                lit *= 1.0 - 0.09 * (vx * vx + vy * vy) * 2.0
                r = r * lit + relief + noise * 1.3
                g = g * lit + relief + noise * 1.3
                b = b * lit + relief + noise * 1.3
            else:
                dx = max(bx0 - x, x - (bx1 - 1), 0)
                dy = max(by0 - y, y - (by1 - 1), 0)
                d = (dx * dx + dy * dy) ** 0.5
                k = 0.55 + 0.45 * min(1.0, d / margin_f)
                r = r * k + noise * 0.8
                g = g * k + noise * 0.8
                b = b * k + noise * 0.8
            out[off] = 0 if r < 0 else 255 if r > 255 else int(r)
            out[off + 1] = 0 if g < 0 else 255 if g > 255 else int(g)
            out[off + 2] = 0 if b < 0 else 255 if b > 255 else int(b)
    return out


def png_chunk(typ: bytes, data: bytes) -> bytes:
    return (struct.pack(">I", len(data)) + typ + data +
            struct.pack(">I", zlib.crc32(typ + data) & 0xFFFFFFFF))


def write_png(path: Path, pixels: bytearray, n: int,
              text_chunks: dict[str, str]) -> None:
    raw = bytearray()
    stride = n * 3
    for y in range(n):
        raw.append(0)
        raw += pixels[y * stride:(y + 1) * stride]
    out = bytearray(b"\x89PNG\r\n\x1a\n")
    out += png_chunk(b"IHDR", struct.pack(">IIBBBBB", n, n, 8, 2, 0, 0, 0))
    for key, value in text_chunks.items():
        out += png_chunk(b"tEXt", key.encode("latin-1") + b"\x00" + value.encode("latin-1"))
    out += png_chunk(b"IDAT", zlib.compress(bytes(raw), 9))
    out += png_chunk(b"IEND", b"")
    path.write_bytes(out)
