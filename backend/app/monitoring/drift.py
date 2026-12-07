"""Population and characteristic stability (docs/15 §2). Pure."""

from __future__ import annotations

import bisect
import math

FLOOR = 1e-4


def psi(expected: list[float], actual: list[float]) -> float:
    """Σ (a − e)·ln(a/e) over bins of shares (each list sums to 1); shares floored at 1e-4."""
    total = 0.0
    for e, a in zip(expected, actual):
        e, a = max(e, FLOOR), max(a, FLOOR)
        total += (a - e) * math.log(a / e)
    return round(total, 4)


def band(value: float | None, monitor: float, shift: float) -> str:
    if value is None:
        return "INSUFFICIENT_DATA"
    return "STABLE" if value < monitor else ("MONITOR" if value < shift else "SHIFT")


def shares(counts: list[int]) -> list[float]:
    n = sum(counts)
    return [c / n for c in counts] if n else [0.0 for _ in counts]


def score_bins(scores: list[float], cuts: list[float]) -> list[int]:
    """Counts per bin defined by sorted cut points (len(cuts)+1 bins): O(n log k)."""
    counts = [0] * (len(cuts) + 1)
    for s in scores:
        counts[bisect.bisect_right(cuts, s)] += 1
    return counts
