"""Text boxes, lines and pages — the common shape for both OCR output and PDF text layers."""

from __future__ import annotations

import re
from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class Box:
    text: str
    score: float
    x0: float
    y0: float
    x1: float
    y1: float

    @property
    def cy(self) -> float:
        return (self.y0 + self.y1) / 2

    @property
    def h(self) -> float:
        return self.y1 - self.y0


@dataclass(slots=True)
class Line:
    boxes: list[Box]
    text: str
    x0: float
    y0: float
    x1: float
    y1: float
    score: float


@dataclass(slots=True)
class Page:
    page_no: int
    method: str  # TEXT_LAYER | OCR | NONE
    width: float
    height: float
    boxes: list[Box] = field(default_factory=list)
    lines: list[Line] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "\n".join(line.text for line in self.lines)

    @property
    def mean_confidence(self) -> float | None:
        if not self.boxes:
            return None
        return sum(b.score for b in self.boxes) / len(self.boxes)

    def frac(self, x0: float, y0: float, x1: float, y1: float) -> list[float]:
        """Box as fractions of the page, so the UI can highlight it at any zoom."""
        w, h = self.width or 1, self.height or 1
        return [round(x0 / w, 4), round(y0 / h, 4), round(x1 / w, 4), round(y1 / h, 4)]


def group_lines(boxes: list[Box]) -> list[Line]:
    """Sweep boxes top-to-bottom; a box joins the current line when its vertical centre falls
    inside the line's band. O(k log k) for k boxes (the sorts dominate)."""
    if not boxes:
        return []
    ordered = sorted(boxes, key=lambda b: (b.cy, b.x0))
    lines: list[list[Box]] = []
    band_top = band_bot = 0.0
    for b in ordered:
        if lines and band_top <= b.cy <= band_bot:
            lines[-1].append(b)
            band_top, band_bot = min(band_top, b.y0 + b.h * 0.25), max(band_bot, b.y1 - b.h * 0.25)
        else:
            lines.append([b])
            band_top, band_bot = b.y0 + b.h * 0.2, b.y1 - b.h * 0.2
    out = []
    for group in lines:
        group.sort(key=lambda b: b.x0)
        text = re.sub(r"\s+", " ", " ".join(b.text.strip() for b in group)).strip()
        out.append(Line(
            boxes=group, text=text,
            x0=min(b.x0 for b in group), y0=min(b.y0 for b in group),
            x1=max(b.x1 for b in group), y1=max(b.y1 for b in group),
            score=sum(b.score for b in group) / len(group),
        ))
    return out


def finish(page: Page) -> Page:
    page.lines = group_lines(page.boxes)
    return page
