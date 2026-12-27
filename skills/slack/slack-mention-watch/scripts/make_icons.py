#!/usr/bin/env python3
"""Draws the dashboard's icons next to this file: apple-touch-icon.png (180x180, opaque, full bleed;
iOS rounds the corners itself) and favicon.png (32x32, rounded tile, transparent corners). The mark
is an @ built from two rings and a hook. Python stdlib only; the dashboard never runs this.

Run after changing a value here:  python3 make_icons.py
"""
import math
import struct
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
TILE, MARK = (0x41, 0x49, 0xA8), (0xF0, 0xF2, 0xF7)  # DESIGN.md, light: fill and on-fill
INNER, STROKE = 0.41, 0.27  # inner ring and line width, as shares of the outer ring's radius
OPEN = math.radians(52)  # where the outer ring ends, below the hook on the right


def mark(x, y):
    """Distance from (x, y) to the @; the outer ring has radius 1, y points down."""
    mid, bend, drop = (1 + INNER) / 2, (1 - INNER) / 2, 0.12
    lines = [abs(math.hypot(x, y) - INNER)]  # inner ring
    if 0 <= math.atan2(y, x) < OPEN:  # in the gap: the nearest point is an end of the outer ring
        lines += [math.hypot(x - 1, y), math.hypot(x - math.cos(OPEN), y - math.sin(OPEN))]
    else:
        lines.append(abs(math.hypot(x, y) - 1))
    lines.append(math.hypot(x - INNER, y - min(max(y, -INNER), drop)))  # stem
    lines.append(math.hypot(x - 1, y - min(max(y, 0), drop)))  # outer ring down to the hook
    if y >= drop:
        lines.append(abs(math.hypot(x - mid, y - drop) - bend))  # hook
    return min(lines) - STROKE / 2


def png(size, radius, corner=None):
    """radius: the outer ring's, as a share of the size; corner: the tile's, None = full bleed."""
    r, rows = radius * size, bytearray()
    for j in range(size):
        rows.append(0)  # PNG filter: none
        for i in range(size):
            x, y = i + 0.5 - size / 2, j + 0.5 - size / 2
            ink = min(max(0.5 - mark(x / r, y / r) * r, 0), 1)
            rows += bytes(round(t + (m - t) * ink) for t, m in zip(TILE, MARK))
            if corner is not None:
                c = corner * size
                dx, dy = (max(abs(v) - size / 2 + c, 0) for v in (x, y))
                rows.append(round(255 * min(max(0.5 - math.hypot(dx, dy) + c, 0), 1)))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    head = struct.pack(">IIBBBBB", size, size, 8, 2 if corner is None else 6, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head) + chunk(b"IDAT", zlib.compress(bytes(rows), 9))
            + chunk(b"IEND", b""))


if __name__ == "__main__":
    (HERE / "apple-touch-icon.png").write_bytes(png(180, 0.29))
    (HERE / "favicon.png").write_bytes(png(32, 0.37, corner=0.22))
