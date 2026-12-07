"""Geohash and great-circle distance, no dependencies.

Geohash interleaves longitude/latitude bits into base-32. Points that share a prefix are in
the same cell, so a B-tree index on the string supports "cell" lookups as range scans. A
query searches its cell plus the 8 neighbours, which covers every point within one cell
width (docs/06 §3.1).
"""

from __future__ import annotations

import math

_B32 = "0123456789bcdefghjkmnpqrstuvwxyz"
_DEC = {c: i for i, c in enumerate(_B32)}
EARTH_M = 6_371_008.8


def encode(lat: float, lon: float, precision: int = 6) -> str:
    lat_lo, lat_hi, lon_lo, lon_hi = -90.0, 90.0, -180.0, 180.0
    out, bits, ch, even = [], 0, 0, True
    while len(out) < precision:
        if even:
            mid = (lon_lo + lon_hi) / 2
            if lon >= mid:
                ch, lon_lo = (ch << 1) | 1, mid
            else:
                ch, lon_hi = ch << 1, mid
        else:
            mid = (lat_lo + lat_hi) / 2
            if lat >= mid:
                ch, lat_lo = (ch << 1) | 1, mid
            else:
                ch, lat_hi = ch << 1, mid
        even = not even
        bits += 1
        if bits == 5:
            out.append(_B32[ch])
            bits, ch = 0, 0
    return "".join(out)


def bounds(gh: str) -> tuple[float, float, float, float]:
    """(lat_lo, lat_hi, lon_lo, lon_hi) of a cell."""
    lat_lo, lat_hi, lon_lo, lon_hi = -90.0, 90.0, -180.0, 180.0
    even = True
    for c in gh:
        v = _DEC[c]
        for shift in range(4, -1, -1):
            bit = (v >> shift) & 1
            if even:
                mid = (lon_lo + lon_hi) / 2
                lon_lo, lon_hi = (mid, lon_hi) if bit else (lon_lo, mid)
            else:
                mid = (lat_lo + lat_hi) / 2
                lat_lo, lat_hi = (mid, lat_hi) if bit else (lat_lo, mid)
            even = not even
    return lat_lo, lat_hi, lon_lo, lon_hi


def neighbours(gh: str) -> list[str]:
    """The cell and its 8 neighbours (computed from the cell centre ± one cell size)."""
    lat_lo, lat_hi, lon_lo, lon_hi = bounds(gh)
    dlat, dlon = lat_hi - lat_lo, lon_hi - lon_lo
    clat, clon = (lat_lo + lat_hi) / 2, (lon_lo + lon_hi) / 2
    cells = []
    for i in (-1, 0, 1):
        for j in (-1, 0, 1):
            la = max(-89.999999, min(89.999999, clat + i * dlat))
            lo = ((clon + j * dlon + 180) % 360) - 180
            c = encode(la, lo, len(gh))
            if c not in cells:
                cells.append(c)
    return cells


def cell_size_m(precision: int) -> float:
    """Approximate smaller side of a cell in metres (latitude extent), for radius checks."""
    lat_lo, lat_hi, _, _ = bounds("t" * precision)
    return (lat_hi - lat_lo) * math.pi / 180 * EARTH_M


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_M * math.asin(math.sqrt(a))
