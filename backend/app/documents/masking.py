"""Aadhaar masking (Aadhaar Offline Verification Regulations 2021, reg. 14(1)(mb); RBI KYC
Directions 2025): the first 8 digits are blacked out before any copy is stored. The QR code
is blacked out too, because it carries the holder's personal data.

Masking works on the OCR / text-layer boxes, so it needs no extra model: for each box that
contains the number (or one of its 4-digit groups), the share of the box occupied by the
first 8 digits is painted over. If the number was read but no box could be located, the
caller must not store any image of the document (fail closed).
"""

from __future__ import annotations

import re

from PIL import Image, ImageDraw

from app.documents.layout import Page

PAD = 3  # pixels of safety margin around each masked area


def mask_rects(page: Page, number: str, img_w: int, img_h: int) -> list[tuple[int, int, int, int]]:
    sx, sy = img_w / (page.width or img_w), img_h / (page.height or img_h)
    first8, g1, g2 = number[:8], number[:4], number[4:8]
    rects = []
    for b in page.boxes:
        digits = re.sub(r"\D", "", b.text)
        x0, y0, x1, y1 = b.x0 * sx, b.y0 * sy, b.x1 * sx, b.y1 * sy
        if first8 in digits:
            # end position (in characters) of the 8th digit of the number inside this box
            start = digits.index(first8)
            seen, end_char = 0, len(b.text)
            for i, ch in enumerate(b.text):
                if ch.isdigit():
                    seen += 1
                    if seen == start + 8:
                        end_char = i + 1
                        break
            frac = end_char / max(1, len(b.text))
            rects.append((int(x0) - PAD, int(y0) - PAD, int(x0 + (x1 - x0) * frac) + PAD, int(y1) + PAD))
        elif digits in (g1, g2, g1 + g2):
            rects.append((int(x0) - PAD, int(y0) - PAD, int(x1) + PAD, int(y1) + PAD))
    return rects


def qr_rects(image: Image.Image) -> list[tuple[int, int, int, int]]:
    try:
        import zxingcpp
    except ImportError:  # pragma: no cover
        return []
    out = []
    for r in zxingcpp.read_barcodes(image):
        pos = r.position
        xs = [pos.top_left.x, pos.top_right.x, pos.bottom_left.x, pos.bottom_right.x]
        ys = [pos.top_left.y, pos.top_right.y, pos.bottom_left.y, pos.bottom_right.y]
        out.append((min(xs) - 10, min(ys) - 10, max(xs) + 10, max(ys) + 10))
    return out


def apply(image: Image.Image, rects: list[tuple[int, int, int, int]]) -> Image.Image:
    img = image.convert("RGB").copy()
    draw = ImageDraw.Draw(img)
    for r in rects:
        draw.rectangle(r, fill="black")
    return img


def mask_text(text: str, number: str) -> str:
    """Replace the number (with or without spaces) by its masked form in stored page text."""
    pattern = r"\s?".join(re.escape(number[i:i + 4]) for i in range(0, 12, 4))
    return re.sub(pattern, f"XXXX XXXX {number[-4:]}", text)
