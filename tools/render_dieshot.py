#!/usr/bin/env python3
"""PNG and optical post-processing helpers shared by the ASIC die renderer.

`tools/render_asic_dieshot.py` imports these helpers.  Only the Python
standard library is used, and output is deterministic for a given input.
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


def build_glow(buf: bytearray, n: int) -> tuple[list[list[float]], int]:
    """Low-resolution blurred highlight map for the optical bloom pass."""
    grid = 160
    cell = n // grid
    gr = [[0.0] * grid for _ in range(grid)]
    gg = [[0.0] * grid for _ in range(grid)]
    gb = [[0.0] * grid for _ in range(grid)]
    for gy in range(grid):
        y0 = gy * cell
        for gx in range(grid):
            x0 = gx * cell
            sr = sg = sb = 0.0
            for y in range(y0, y0 + cell):
                off = (y * n + x0) * 3
                for _ in range(cell):
                    r, g, b = buf[off], buf[off + 1], buf[off + 2]
                    lum = 0.2126 * r + 0.7152 * g + 0.0722 * b
                    h = max(0.0, lum - 128.0) / 127.0
                    if h:
                        sr += r * h
                        sg += g * h
                        sb += b * h
                    off += 3
            gr[gy][gx] = sr / (cell * cell)
            gg[gy][gx] = sg / (cell * cell)
            gb[gy][gx] = sb / (cell * cell)

    def blur(src: list[list[float]]) -> list[list[float]]:
        tmp = [[0.0] * grid for _ in range(grid)]
        dst = [[0.0] * grid for _ in range(grid)]
        for y in range(grid):
            row = src[y]
            for x in range(grid):
                s = 0.0
                for k in (-2, -1, 0, 1, 2):
                    xx = x + k
                    if 0 <= xx < grid:
                        s += row[xx]
                tmp[y][x] = s / 5.0
        for y in range(grid):
            for x in range(grid):
                s = 0.0
                for k in (-2, -1, 0, 1, 2):
                    yy = y + k
                    if 0 <= yy < grid:
                        s += tmp[yy][x]
                dst[y][x] = s / 5.0
        return dst

    return [blur(gr), blur(gg), blur(gb)], grid


def finish_image(buf: bytearray, size: int, margin: int, seed: int,
                 die_box: tuple[int, int, int, int] | None = None) -> bytearray:
    """Apply optical lighting, thin-film sheen, bloom, vignette and fine grain."""
    n = size
    if die_box is None:
        die_box = (margin, margin, n - margin, n - margin)
    bx0, by0, bx1, by1 = die_box
    (glow_r, glow_g, glow_b), grid = build_glow(buf, n)
    margin_f = float(margin)
    xs = [(x + 0.5) / n for x in range(n)]
    out = bytearray(n * n * 3)

    def lum_row(y: int) -> list[float]:
        row = buf[y * n * 3:(y + 1) * n * 3]
        return [0.2126 * row[i] + 0.7152 * row[i + 1] + 0.0722 * row[i + 2]
                for i in range(0, n * 3, 3)]

    lum_prev: list[float] | None = None
    lum_cur = lum_row(0)
    for y in range(n):
        ny = (y + 0.5) / n
        in_die_y = by0 <= y < by1
        gy = ny * grid - 0.5
        lum_next = lum_row(y + 1) if y + 1 < n else lum_cur
        for x in range(n):
            nx = xs[x]
            off = (y * n + x) * 3
            r = float(buf[off])
            g = float(buf[off + 1])
            b = float(buf[off + 2])
            lum_px = lum_cur[x]

            # Deterministic film grain.
            h = (x * 374761393 + y * 668265263 + seed * 2246822519) & 0xFFFFFFFF
            h = ((h ^ (h >> 13)) * 1274126177) & 0xFFFFFFFF
            noise = (((h >> 16) & 255) / 255.0 - 0.5)

            gx = nx * grid - 0.5
            x0 = max(0, min(grid - 1, int(gx)))
            y0 = max(0, min(grid - 1, int(gy)))
            x1 = min(grid - 1, x0 + 1)
            y1 = min(grid - 1, y0 + 1)
            tx = max(0.0, min(1.0, gx - x0))
            ty = max(0.0, min(1.0, gy - y0))
            br = ((glow_r[y0][x0] * (1 - tx) + glow_r[y0][x1] * tx) * (1 - ty) +
                  (glow_r[y1][x0] * (1 - tx) + glow_r[y1][x1] * tx) * ty)
            bg = ((glow_g[y0][x0] * (1 - tx) + glow_g[y0][x1] * tx) * (1 - ty) +
                  (glow_g[y1][x0] * (1 - tx) + glow_g[y1][x1] * tx) * ty)
            bb = ((glow_b[y0][x0] * (1 - tx) + glow_b[y0][x1] * tx) * (1 - ty) +
                  (glow_b[y1][x0] * (1 - tx) + glow_b[y1][x1] * tx) * ty)

            if not in_die_y or not (bx0 <= x < bx1):
                # Dark package surround: soft vignette, faint edge bounce.
                dx = max(bx0 - x, x - (bx1 - 1), 0)
                dy = max(by0 - y, y - (by1 - 1), 0)
                edge = max(0.0, min(1.0, min(dx, dy) / margin_f))
                k = 0.5 + 0.5 * edge * edge
                r = r * k + br * 0.18 + 2.0
                g = g * k + bg * 0.18 + 2.0
                b = b * k + bb * 0.18 + 3.0
                lum_w = 0.9
            else:
                # Directional relief from actual GDS edges: light from upper-left.
                ll = lum_cur[x - 1] if x > 0 else lum_px
                lr = lum_cur[x + 1] if x + 1 < n else lum_px
                lt = lum_prev[x] if lum_prev is not None else lum_px
                lb = lum_next[x] if y + 1 < n else lum_px
                emboss = ((lr + lb) - (ll + lt)) / 255.0
                if emboss > 0.0:
                    e = min(1.1, emboss) * 24.0
                    r += e * 1.00
                    g += e * 0.90
                    b += e * 0.72
                else:
                    e = max(-1.1, emboss) * 21.0
                    r += e * 0.78
                    g += e * 0.88
                    b += e * 1.08

                # Thin-film interference with slow cloudy phase variation.
                cloud = (0.55 * math.sin(nx * 5.3 + ny * 3.1 + 0.4) +
                         0.45 * math.sin(nx * 11.7 - ny * 8.3 + 1.9))
                phase = (nx * 0.66 + ny * 0.40) * 14.5 + 0.62 + cloud * 1.15
                wr = math.sin(phase)
                wg = math.sin(phase + 2.0944)
                wb = math.sin(phase + 4.1888)
                lum = lum_px / 255.0
                dark = max(0.0, min(1.0, 1.0 - lum * 3.1))
                # Exposed silicon gets vivid thin-film color and cloudy mottling.
                r += dark * (19.0 + 23.0 * wr)
                g += dark * (23.0 + 21.0 * wg)
                b += dark * (31.0 + 24.0 * wb)
                # Soft upper-left illumination and a glossy diagonal sweep.
                lx = 1.0 - 0.27 * ((nx - 0.40) ** 2 + (ny - 0.36) ** 2)
                sweep = math.exp(-(((0.62 * nx + 0.78 * ny - 0.76) / 0.17) ** 2))
                sweep2 = max(0.0, 1.0 - abs((nx + ny) - 1.03) * 3.0)
                lit = lx + 0.045 * wr + 0.035 * cloud + 0.035 * sweep2
                r *= lit
                g *= lit
                b *= lit
                # Thin-film hue modulation over dielectrics and metals.
                tint = 1.0 + 0.085 * cloud + 0.035 * wr
                r *= tint * (1.0 + 0.10 * wr)
                g *= tint * (1.0 + 0.10 * wg)
                b *= tint * (1.0 + 0.10 * wb)
                # Broad specular reflection band, weighted by material brightness.
                spec = sweep * (10.0 + 0.18 * lum_px)
                r += spec * 1.00
                g += spec * 0.96
                b += spec * 0.86
                # Optical bloom from the bright metal/pad layers.
                r += br * 0.40
                g += bg * 0.40
                b += bb * 0.40
                # Slight warm highlight on bright metal and fine grain weight.
                glint = max(0.0, wr) ** 5 * (12.0 + 0.55 * lum_px)
                r += glint
                g += glint * 0.94
                b += glint * 0.80
                lum_w = 4.2 - 1.6 * min(1.0, lum * 1.4)
                # Gentle corner vignette.
                vx = nx - 0.5
                vy = ny - 0.5
                vig = 1.0 - 0.22 * (vx * vx + vy * vy) * 2.0
                r *= vig
                g *= vig
                b *= vig
            r += noise * lum_w
            g += noise * lum_w
            b += noise * lum_w
            out[off] = 0 if r < 0 else 255 if r > 255 else int(r)
            out[off + 1] = 0 if g < 0 else 255 if g > 255 else int(g)
            out[off + 2] = 0 if b < 0 else 255 if b > 255 else int(b)
        lum_prev = lum_cur
        lum_cur = lum_next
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
