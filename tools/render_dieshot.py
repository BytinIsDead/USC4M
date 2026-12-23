#!/usr/bin/env python3
"""PNG and optical post-processing helpers shared by the ASIC die renderer.

`tools/render_asic_dieshot.py` imports these helpers.  Only the Python
standard library is used, and output is deterministic for a given input.

The post-processing pass is intentionally light: a cool optical bloom from
the brightest top-metal areas, a small directional relief from real GDS
edges, a gentle illumination falloff, a slow thin-film hue drift and fine
deterministic sensor-style grain.  It never invents geometry.
"""

from __future__ import annotations

import math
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
    """Box-filter an ss x ss block grid down to (w // ss) square pixels."""
    out_w = w // ss
    out = bytearray(out_w * out_w * 3)
    if ss == 2:
        stride = w * 3
        for y in range(out_w):
            row0 = (y * 2) * stride
            row1 = row0 + stride
            out_off = y * out_w * 3
            for x in range(out_w):
                a = row0 + x * 6
                b = row1 + x * 6
                out[out_off] = (buf[a] + buf[a + 3] + buf[b] + buf[b + 3] + 2) >> 2
                out[out_off + 1] = (buf[a + 1] + buf[a + 4] + buf[b + 1] + buf[b + 4] + 2) >> 2
                out[out_off + 2] = (buf[a + 2] + buf[a + 5] + buf[b + 2] + buf[b + 5] + 2) >> 2
                out_off += 3
        return out
    stride = w * 3
    inv = 1.0 / (ss * ss)
    for y in range(out_w):
        out_off = y * out_w * 3
        for x in range(out_w):
            r = g = b = 0
            for dy in range(ss):
                base = (y * ss + dy) * stride + x * ss * 3
                for dx in range(ss):
                    o = base + dx * 3
                    r += buf[o]
                    g += buf[o + 1]
                    b += buf[o + 2]
            out[out_off] = int(r * inv + 0.5)
            out[out_off + 1] = int(g * inv + 0.5)
            out[out_off + 2] = int(b * inv + 0.5)
            out_off += 3
    return out


def _box_blur(src: list[float], n: int, radius: int) -> list[float]:
    """Separable box blur over an n x n float image."""
    out = [0.0] * (n * n)
    pre = [0.0] * (n + 1)
    for y in range(n):
        row = y * n
        acc = 0.0
        pre[0] = 0.0
        for x in range(n):
            acc += src[row + x]
            pre[x + 1] = acc
        for x in range(n):
            a = x - radius
            if a < 0:
                a = 0
            b = x + radius + 1
            if b > n:
                b = n
            out[row + x] = (pre[b] - pre[a]) / (b - a)
    pre2 = [0.0] * (n + 1)
    for x in range(n):
        acc = 0.0
        pre2[0] = 0.0
        for y in range(n):
            acc += out[y * n + x]
            pre2[y + 1] = acc
        for y in range(n):
            a = y - radius
            if a < 0:
                a = 0
            b = y + radius + 1
            if b > n:
                b = n
            src[y * n + x] = (pre2[b] - pre2[a]) / (b - a)
    return src


def finish_image(buf: bytearray, size: int, margin: int, seed: int,
                 die_box: tuple[int, int, int, int] | None = None) -> bytearray:
    """Apply light optical finishing to an RGB raster of the real GDS layers."""
    n = size
    if die_box is None:
        die_box = (margin, margin, n - margin, n - margin)
    bx0, by0, bx1, by1 = die_box
    lum = [0.0] * (n * n)
    for p in range(n * n):
        off = p * 3
        lum[p] = 0.2126 * buf[off] + 0.7152 * buf[off + 1] + 0.0722 * buf[off + 2]

    # Bright-pass mask from top-metal highlights, blurred into a soft bloom.
    tmp = [0.0] * (n * n)
    for p in range(n * n):
        v = (lum[p] - 185.0) / 70.0
        if v < 0.0:
            v = 0.0
        elif v > 1.0:
            v = 1.0
        tmp[p] = v
    bloom = _box_blur(tmp, n, 2)

    out = bytearray(n * n * 3)
    margin_f = float(max(1, margin))
    tau = 6.283185307179586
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
                              (lum[row + x - 1] + lum[row - n + x])) * 0.022
                    if relief > 6.0:
                        relief = 6.0
                    elif relief < -6.0:
                        relief = -6.0
                else:
                    relief = 0.0
                nx = (x + 0.5) / n
                lit = 1.02 - 0.045 * (0.5 * nx + 0.5 * ny)
                vx = nx - 0.5
                vy = ny - 0.5
                lit *= 1.0 - 0.045 * (vx * vx + vy * vy) * 2.0
                glow = bloom[row + x] * 26.0
                # Slow interference-colour drift across the die, like a thin
                # oxide/nitride film of slightly varying thickness.
                t = 0.62 * nx + 0.38 * ny
                r *= 1.0 + 0.045 * math.sin(tau * (1.15 * t + 0.03))
                g *= 1.0 + 0.045 * math.sin(tau * (1.15 * t + 0.36))
                b *= 1.0 + 0.045 * math.sin(tau * (1.15 * t + 0.69))
                r = r * lit + relief + noise * 1.4 + glow
                g = g * lit + relief + noise * 1.4 + glow * 0.93
                b = b * lit + relief + noise * 1.4 + glow * 0.72
            else:
                dx = max(bx0 - x, x - (bx1 - 1), 0)
                dy = max(by0 - y, y - (by1 - 1), 0)
                d = (dx * dx + dy * dy) ** 0.5
                k = 0.78 + 0.22 * min(1.0, d / max(margin_f, 12.0))
                r = r * k + noise * 0.4
                g = g * k + noise * 0.4
                b = b * k + noise * 0.4
            out[off] = 0 if r < 0 else 255 if r > 255 else int(r)
            out[off + 1] = 0 if g < 0 else 255 if g > 255 else int(g)
            out[off + 2] = 0 if b < 0 else 255 if b > 255 else int(b)
    return out


def png_chunk(typ: bytes, data: bytes) -> bytes:
    return (struct.pack(">I", len(data)) + typ + data +
            struct.pack(">I", zlib.crc32(typ + data) & 0xFFFFFFFF))


def write_png(path: Path, pixels: bytearray, w: int, h: int,
              text_chunks: dict[str, str]) -> None:
    raw = bytearray()
    stride = w * 3
    for y in range(h):
        raw.append(0)
        raw += pixels[y * stride:(y + 1) * stride]
    out = bytearray(b"\x89PNG\r\n\x1a\n")
    out += png_chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
    for key, value in text_chunks.items():
        out += png_chunk(b"tEXt", key.encode("latin-1") + b"\x00" + value.encode("latin-1"))
    out += png_chunk(b"IDAT", zlib.compress(bytes(raw), 9))
    out += png_chunk(b"IEND", b"")
    path.write_bytes(out)
