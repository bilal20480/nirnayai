"""Minimal dependency-free PDF 1.4 writer: text in the standard fonts, rules, automatic page breaks.

Deterministic output (no timestamps inside), so the same document always has the same SHA-256.
Standard fonts are WinAnsi-encoded: '₹' is written as 'Rs.' and other non-Latin-1 text is replaced.
"""

from __future__ import annotations

W, H = 595, 842          # A4 in points
MARGIN, LEADING = 50, 1.35
FONTS = {"F1": "Helvetica", "F2": "Helvetica-Bold", "F3": "Courier"}
AVG_CHAR = {"F1": 0.5, "F2": 0.55, "F3": 0.6}  # em widths used for wrapping


def _clean(text: str) -> str:
    t = text.replace("₹", "Rs. ").replace("–", "-").replace("—", "-").replace("’", "'").replace("“", '"').replace("”", '"').replace("•", "-").replace("×", "x")
    t = t.encode("latin-1", "replace").decode("latin-1")
    return t.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


class Pdf:
    def __init__(self, title: str) -> None:
        self.title = title
        self.pages: list[list[str]] = [[]]
        self.y = H - MARGIN

    def _ensure(self, height: float) -> None:
        if self.y - height < MARGIN:
            self.pages.append([])
            self.y = H - MARGIN

    def text(self, s: str, size: float = 10, font: str = "F1", indent: float = 0) -> None:
        width = W - 2 * MARGIN - indent
        max_chars = max(10, int(width / (size * AVG_CHAR[font])))
        for para in (s or "").split("\n"):
            words, line = para.split(" "), ""
            lines = []
            for w in words:
                if len(line) + len(w) + 1 > max_chars and line:
                    lines.append(line)
                    line = w
                else:
                    line = f"{line} {w}" if line else w
            lines.append(line)
            for ln in lines:
                self._ensure(size * LEADING)
                self.y -= size * LEADING
                self.pages[-1].append(f"BT /{font} {size} Tf {MARGIN + indent:.1f} {self.y:.1f} Td ({_clean(ln)}) Tj ET")

    def heading(self, s: str, size: float = 13) -> None:
        self.space(6)
        self.text(s, size, "F2")
        self.rule()

    def rule(self) -> None:
        self._ensure(6)
        self.y -= 4
        self.pages[-1].append(f"0.6 w {MARGIN} {self.y:.1f} m {W - MARGIN} {self.y:.1f} l S")
        self.y -= 2

    def space(self, h: float) -> None:
        self._ensure(h)
        self.y -= h

    def kv(self, rows: list[tuple[str, str]], size: float = 9.5, key_width: float = 190) -> None:
        for k, v in rows:
            start_page, y0 = len(self.pages), self.y
            self.text(k, size, "F2")
            if len(self.pages) == start_page:
                self.y = y0  # value on the same line as the key
            self.text(v, size, "F1", indent=key_width)

    def table(self, header: list[str], rows: list[list[str]], widths: list[int], size: float = 7.5) -> None:
        def line(cells: list[str]) -> str:
            return "".join(str(c)[: w - 1].rjust(w - 1) + " " if i else str(c)[: w - 1].ljust(w) for i, (c, w) in enumerate(zip(cells, widths)))
        self.text(line(header), size, "F3")
        self.rule()
        for r in rows:
            self.text(line(r), size, "F3")

    def bytes(self) -> bytes:
        objs: list[bytes] = []
        font_ids = {}
        objs.append(b"")  # 1: catalog (filled below)
        objs.append(b"")  # 2: pages
        for name, base in FONTS.items():
            objs.append(f"<< /Type /Font /Subtype /Type1 /BaseFont /{base} /Encoding /WinAnsiEncoding >>".encode())
            font_ids[name] = len(objs)
        page_ids = []
        total = len(self.pages)
        for i, ops in enumerate(self.pages, 1):
            footer = f"BT /F1 8 Tf {MARGIN} 28 Td ({_clean(self.title)} - page {i} of {total}) Tj ET"
            stream = "\n".join(ops + [footer]).encode("latin-1")
            objs.append(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
            content_id = len(objs)
            res = " ".join(f"/{n} {font_ids[n]} 0 R" for n in FONTS)
            objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {W} {H}] /Resources << /Font << {res} >> >> /Contents {content_id} 0 R >>".encode())
            page_ids.append(len(objs))
        objs[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
        objs[1] = f"<< /Type /Pages /Kids [{' '.join(f'{p} 0 R' for p in page_ids)}] /Count {len(page_ids)} >>".encode()
        objs.append(f"<< /Title ({_clean(self.title)}) /Producer (NIRNAY) >>".encode())
        info_id = len(objs)
        out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        offsets = []
        for n, body in enumerate(objs, 1):
            offsets.append(len(out))
            out += f"{n} 0 obj\n".encode() + body + b"\nendobj\n"
        xref = len(out)
        out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
        for off in offsets:
            out += f"{off:010d} 00000 n \n".encode()
        out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R /Info {info_id} 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
        return bytes(out)
