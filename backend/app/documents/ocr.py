"""Text acquisition: PDF text layer first, OCR only when a page has no usable text.

OCR engine: RapidOCR = PaddleOCR PP-OCR models on ONNX Runtime (CPU). Measured on the
dev laptop (docs/02 §4.6): ~1.1 s per page with 4 threads at ~1240–1600 px, vs 2.4 s with
the default thread pool, so threads and input size are fixed explicitly.
"""

from __future__ import annotations

import logging
import threading
from typing import Protocol

import numpy as np
import pypdfium2 as pdfium
from PIL import Image

from app.documents.layout import Box, Page, finish

log = logging.getLogger("nirnay.ocr")

MIN_TEXT_LAYER_CHARS = 40  # fewer printable characters than this = scanned page, needs OCR


class OcrEngine(Protocol):
    def read(self, image: Image.Image) -> list[Box]: ...


class RapidOcrEngine:
    """Thread-safe lazy singleton per process: the ONNX sessions are created once and reused."""

    def __init__(self, threads: int = 4, max_side: int = 1600) -> None:
        self.threads = threads
        self.max_side = max_side
        self._engine = None
        self._lock = threading.Lock()
        self.calls = 0

    def _get(self):
        if self._engine is None:
            with self._lock:
                if self._engine is None:
                    for name in ("RapidOCR", "rapidocr"):
                        logging.getLogger(name).setLevel(logging.WARNING)
                    from rapidocr import RapidOCR

                    self._engine = RapidOCR(params={
                        "EngineConfig.onnxruntime.intra_op_num_threads": self.threads,
                        "EngineConfig.onnxruntime.inter_op_num_threads": 1,
                        "Global.log_level": "warning",
                    })
        return self._engine

    def _run(self, image: Image.Image) -> list[Box]:
        scale = 1.0
        long_side = max(image.size)
        if long_side > self.max_side:
            scale = self.max_side / long_side
            image = image.resize((round(image.width * scale), round(image.height * scale)), Image.LANCZOS)
        out = self._get()(np.asarray(image.convert("RGB")))
        self.calls += 1
        boxes: list[Box] = []
        if out.boxes is None or out.txts is None:
            return boxes
        for quad, txt, score in zip(out.boxes, out.txts, out.scores):
            xs, ys = [float(p[0]) / scale for p in quad], [float(p[1]) / scale for p in quad]
            if txt and txt.strip():
                boxes.append(Box(txt.strip(), float(score), min(xs), min(ys), max(xs), max(ys)))
        return boxes

    def read(self, image: Image.Image) -> list[Box]:
        boxes = self._run(image)
        # Phone photo taken sideways: most text boxes are tall and thin. Retry rotated once.
        long_boxes = [b for b in boxes if len(b.text) >= 4]
        if long_boxes and sum((b.y1 - b.y0) > 1.5 * (b.x1 - b.x0) for b in long_boxes) > 0.6 * len(long_boxes):
            for angle in (90, 270):
                rotated = self._run(image.rotate(angle, expand=True))
                if sum(len(b.text) * b.score for b in rotated) > 1.5 * sum(len(b.text) * b.score for b in boxes):
                    log.info("page re-read rotated by %s degrees", angle)
                    return rotated
        return boxes


def text_layer(page: pdfium.PdfPage) -> list[Box]:
    """Text runs with positions from a digital PDF page (PDF origin is bottom-left)."""
    _, height = page.get_size()
    tp = page.get_textpage()
    try:
        boxes = []
        for i in range(tp.count_rects()):
            left, bottom, right, top = tp.get_rect(i)
            txt = tp.get_text_bounded(left, bottom, right, top).strip()
            if txt:
                boxes.append(Box(txt, 1.0, left, height - top, right, height - bottom))
        return boxes
    finally:
        tp.close()


def printable_chars(boxes: list[Box]) -> int:
    return sum(sum(c.isalnum() for c in b.text) for b in boxes)


def render(page: pdfium.PdfPage, max_side: int) -> Image.Image:
    w, h = page.get_size()
    scale = max_side / max(w, h)
    return page.render(scale=scale).to_pil().convert("RGB")


def read_pdf(data: bytes, engine: OcrEngine, max_side: int) -> tuple[list[Page], list[Image.Image | None]]:
    """Returns pages (in PDF point coordinates) and, for OCR'd pages, the rendered image."""
    pdf = pdfium.PdfDocument(data)
    pages: list[Page] = []
    images: list[Image.Image | None] = []
    try:
        for i in range(len(pdf)):
            p = pdf[i]
            try:
                w, h = p.get_size()
                boxes = text_layer(p)
                if printable_chars(boxes) >= MIN_TEXT_LAYER_CHARS:
                    pages.append(finish(Page(i + 1, "TEXT_LAYER", w, h, boxes)))
                    images.append(None)
                    continue
                img = render(p, max_side)
                sx, sy = w / img.width, h / img.height
                ocr = [Box(b.text, b.score, b.x0 * sx, b.y0 * sy, b.x1 * sx, b.y1 * sy) for b in engine.read(img)]
                pages.append(finish(Page(i + 1, "OCR" if ocr else "NONE", w, h, ocr)))
                images.append(img)
            finally:
                p.close()
    finally:
        pdf.close()
    return pages, images


def render_pages(data: bytes, max_side: int, only: int | None = None) -> list[Image.Image]:
    pdf = pdfium.PdfDocument(data)
    try:
        idx = range(len(pdf)) if only is None else [only - 1]
        return [render(pdf[i], max_side) for i in idx]
    finally:
        pdf.close()


def read_image(image: Image.Image, engine: OcrEngine) -> Page:
    boxes = engine.read(image)
    return finish(Page(1, "OCR" if boxes else "NONE", image.width, image.height, boxes))
