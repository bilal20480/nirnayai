"""Image quality gate, run before OCR so a bad photo costs milliseconds, not a second of OCR.

All measurements use a ≤ 1000 px greyscale thumbnail: O(w·h) on at most 1 megapixel.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from PIL import Image

MIN_LONG_SIDE = 800
# Variance of the Laplacian on the thumbnail. Calibrated against RapidOCR on rendered
# documents (Dec 2026): sharp ≈ 2000–3000; OCR still read every key field down to ≈ 1–3
# (Gaussian σ 3–4) and failed below ≈ 0.5–2.8 depending on font size. Sharpness alone cannot
# separate readable from unreadable in that band, so this gate only rejects extreme blur and
# a second, post-OCR rule ("almost no text found") catches the rest (pipeline.py).
BLUR_THRESHOLD = 0.6
DARK_LIMIT = 0.60      # share of near-black pixels
BRIGHT_LIMIT = 0.995   # share of near-white pixels (blank page)


@dataclass(slots=True)
class Quality:
    ok: bool
    width: int
    height: int
    sharpness: float
    dark_share: float
    bright_share: float
    problem: str | None = None
    message: str | None = None

    def as_dict(self) -> dict:
        return {k: getattr(self, k) for k in self.__slots__}


def laplacian_variance(gray: np.ndarray) -> float:
    g = gray.astype(np.float32)
    lap = -4 * g[1:-1, 1:-1] + g[:-2, 1:-1] + g[2:, 1:-1] + g[1:-1, :-2] + g[1:-1, 2:]
    return float(lap.var())


def assess(image: Image.Image) -> Quality:
    w, h = image.size
    thumb = image.convert("L")
    thumb.thumbnail((1000, 1000))
    gray = np.asarray(thumb)
    sharp = laplacian_variance(gray) if min(gray.shape) > 3 else 0.0
    dark = float((gray < 40).mean())
    bright = float((gray > 245).mean())
    q = Quality(True, w, h, round(sharp, 1), round(dark, 3), round(bright, 3))
    if max(w, h) < MIN_LONG_SIDE:
        q.ok, q.problem, q.message = False, "too_small", "The photo is too small to read. Take it closer, filling the frame with the document."
    elif bright > BRIGHT_LIMIT:
        q.ok, q.problem, q.message = False, "blank", "The page looks blank. Check that the right side of the document is photographed."
    elif dark > DARK_LIMIT:
        q.ok, q.problem, q.message = False, "too_dark", "The photo is too dark. Retake it in good light, without shadows."
    elif sharp < BLUR_THRESHOLD:
        q.ok, q.problem, q.message = False, "blurry", "The photo is blurry. Hold the phone steady, let it focus, and retake."
    return q
