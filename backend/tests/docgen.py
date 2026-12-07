"""Synthetic Indian loan documents for tests: card photos (images) and digital PDFs with a
real text layer. Nothing here is a real person's data."""

from __future__ import annotations

import io
from datetime import date, timedelta

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from app.intake.validators import verhoeff_check_digit

PAN = "ABCPS1234K"
NAME = "RAHUL SHARMA"
FATHER = "SURESH SHARMA"
DOB = "15/05/1990"
AADHAAR = "23456789012" + verhoeff_check_digit("23456789012")


def font(size: int):
    for name in ("arial.ttf", "DejaVuSans.ttf", "LiberationSans-Regular.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size)


def card(lines: list[str], w: int = 1100, h: int = 700, size: int = 36, blur: float = 0.0, qr: str | None = None) -> Image.Image:
    img = Image.new("RGB", (w, h), (250, 250, 245))
    d = ImageDraw.Draw(img)
    f = font(size)
    y = 40
    for line in lines:
        d.text((50, y), line, fill="black", font=f)
        y += int(size * 1.7)
    if qr:
        import zxingcpp
        code = zxingcpp.create_barcode(qr, zxingcpp.BarcodeFormat.QRCode)
        q = Image.fromarray(code.to_image(scale=6)).convert("RGB")
        img.paste(q, (w - q.width - 40, 40))
    if blur:
        img = img.filter(ImageFilter.GaussianBlur(blur))
    return img


def to_bytes(img: Image.Image, fmt: str = "JPEG") -> bytes:
    buf = io.BytesIO()
    img.save(buf, fmt, quality=92) if fmt == "JPEG" else img.save(buf, fmt)
    return buf.getvalue()


def pan_card(**kw) -> bytes:
    return to_bytes(card(["INCOME TAX DEPARTMENT        GOVT. OF INDIA", "Permanent Account Number Card", PAN,
                          "Name", NAME, "Father's Name", FATHER, "Date of Birth", DOB], **kw))


def aadhaar_card(number: str = AADHAAR, name: str = "Rahul Sharma", **kw) -> bytes:
    spaced = f"{number[:4]} {number[4:8]} {number[8:]}"
    return to_bytes(card(["Government of India", name, f"DOB: {DOB}", "Male", spaced,
                          "Aadhaar - Aam Aadmi ka Adhikar"], qr=f"<PrintLetterBarcodeData uid=\"{number}\" name=\"{name}\"/>", **kw))


def salary_slip_img(month: str = "October 2026", net: str = "1,50,000.00", gross: str = "1,80,000.00",
                    deductions: str = "30,000.00", employer: str = "INFOSYS LIMITED", **kw) -> bytes:
    lines = [employer, f"Payslip for the month of {month}",
             f"Employee Name: {NAME}    Employee ID: 104233", f"PAN: {PAN}    Designation: Senior Engineer",
             "Earnings              Amount      Deductions          Amount",
             "Basic Salary          72,000.00   Provident Fund      8,640.00",
             "House Rent Allowance  36,000.00   Income Tax         21,360.00",
             f"Gross Earnings {gross}", f"Total Deductions {deductions}", f"Net Pay {net}"]
    return to_bytes(card(lines, 1500, 1050, 32, **kw))


# ---------------------------------------------------------------- minimal PDF writer
def _esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def pdf(pages: list[list[tuple[float, float, str]]], *, producer: str = "Finacle Statement Engine",
        creator: str | None = None, mod_date: str | None = None, extra_catalog: str = "", font_size: int = 9) -> bytes:
    """Each page is a list of (x, y_from_top, text) cells on an A4 page; each cell is its own
    text object so the text layer keeps cell positions (like real bank-generated PDFs)."""
    objs: list[bytes] = []

    def add(body: str | bytes) -> int:
        objs.append(body.encode("latin-1") if isinstance(body, str) else body)
        return len(objs)

    font_id = add("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
    pages_id_placeholder = len(objs) + 1
    add("PAGES")  # placeholder, replaced below
    kids = []
    for cells in pages:
        stream = "".join(f"BT /F1 {font_size} Tf {x:.1f} {842 - y:.1f} Td ({_esc(t)}) Tj ET\n" for x, y, t in cells)
        content_id = add(f"<< /Length {len(stream.encode('latin-1'))} >>\nstream\n{stream}endstream")
        kids.append(add(f"<< /Type /Page /Parent {pages_id_placeholder} 0 R /MediaBox [0 0 595 842] "
                        f"/Resources << /Font << /F1 {font_id} 0 R >> >> /Contents {content_id} 0 R >>"))
    objs[pages_id_placeholder - 1] = (f"<< /Type /Pages /Kids [{' '.join(f'{k} 0 R' for k in kids)}] /Count {len(kids)} >>").encode()
    catalog_id = add(f"<< /Type /Catalog /Pages {pages_id_placeholder} 0 R {extra_catalog}>>")
    info = f"<< /Producer ({_esc(producer)}) /CreationDate (D:20261101090000) "
    if creator:
        info += f"/Creator ({_esc(creator)}) "
    if mod_date:
        info += f"/ModDate ({mod_date}) "
    info_id = add(info + ">>")
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for i, body in enumerate(objs, start=1):
        offsets.append(out.tell())
        out.write(f"{i} 0 obj\n".encode() + body + b"\nendobj\n")
    xref = out.tell()
    out.write(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode())
    for off in offsets:
        out.write(f"{off:010d} 00000 n \n".encode())
    out.write(f"trailer\n<< /Size {len(objs) + 1} /Root {catalog_id} 0 R /Info {info_id} 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return out.getvalue()


def lines_page(lines: list[str], x: float = 50, top: float = 60, step: float = 16) -> list[tuple[float, float, str]]:
    return [(x, top + i * step, t) for i, t in enumerate(lines)]


def salary_slip_pdf(month: str = "September 2026", net: str = "1,50,000.00") -> bytes:
    return pdf([lines_page(["INFOSYS LIMITED", f"Payslip for the month of {month}", f"Employee Name: {NAME}", f"PAN: {PAN}",
                            "Gross Earnings 1,80,000.00", "Total Deductions 30,000.00", f"Net Pay {net}"])],
               producer="SAP NetWeaver Payroll")


def form16_pdf(**kw) -> bytes:
    return pdf([lines_page([
        "FORM NO. 16", "[See rule 31(1)(a)]", "PART A", "Certificate under section 203 of the Income-tax Act, 1961",
        "Certificate No. TQWXYZA", "Name and address of the Employer: INFOSYS LIMITED, Bengaluru",
        "TAN of the Deductor: BLRI01234F", "PAN of the Deductor: AAACI1234B", f"PAN of the Employee: {PAN}",
        "Assessment Year 2026-27", "Period with the Employer: 01-Apr-2025 to 31-Mar-2026",
        "Gross Salary 21,60,000.00", "Total tax deducted 2,56,320.00", "Generated through TRACES"])],
        producer=kw.pop("producer", "TRACES PDF Generation Utility"), **kw)


def itr_pdf() -> bytes:
    return pdf([lines_page([
        "INDIAN INCOME TAX RETURN ACKNOWLEDGEMENT", "ITR-V", "Assessment Year 2026-27", f"PAN {PAN}", f"Name {NAME}",
        "Acknowledgement Number 123456789012345", "Gross Total Income 21,60,000", "Total Income 20,10,000",
        "Taxes Paid 2,56,320"])], producer="Income Tax Department e-Filing")


def bank_statement_pdf(months: int = 6, tamper_row: int | None = None, producer: str = "Finacle Statement Engine",
                       mod_date: str | None = None, extra_catalog: str = "", close_mismatch: bool = False) -> bytes:
    start = date(2026, 5, 1)
    end = start + timedelta(days=int(months * 30.44) - 1)
    head = [(50, 40, "HDFC Bank Ltd"), (50, 56, "Statement of Account"), (50, 72, f"Account Name: {NAME}"),
            (50, 88, "Account No: 50100234567890"), (50, 104, "IFSC: HDFC0001234"),
            (50, 120, f"Statement Period: From {start:%d/%m/%Y} To {end:%d/%m/%Y}"), (50, 136, "Opening Balance 1,00,000.00")]
    cols = [(50, "Date"), (110, "Narration"), (330, "Withdrawal"), (410, "Deposit"), (490, "Balance")]
    header = [(x, 160, t) for x, t in cols]
    rows, bal, y = [], 100_000_00, 176
    entries = []
    d = start
    while d <= end:
        entries.append((d.replace(day=1), "SALARY INFOSYS LTD", 0, 150_000_00))
        entries.append((d.replace(day=5), "EMI HDFC AUTO LOAN", 12_000_00, 0))
        entries.append((d.replace(day=12), "UPI GROCERY STORE", 8_450_50, 0))
        m = d.month + 1
        d = date(d.year + (m > 12), (m - 1) % 12 + 1, 1)
    pages, cur = [], head + header
    for i, (dt, narr, dr, cr) in enumerate(entries, start=1):
        bal = bal - dr + cr
        shown_dr = dr + (500_00 if tamper_row == i else 0)  # edited withdrawal, balance left as it was
        cur += [(50, y, dt.strftime("%d/%m/%Y")), (110, y, narr)]
        if shown_dr:
            cur.append((330, y, f"{shown_dr / 100:,.2f}"))
        if cr:
            cur.append((410, y, f"{cr / 100:,.2f}"))
        cur.append((490, y, f"{bal / 100:,.2f}"))
        y += 16
        if y > 800:
            pages.append(cur)
            cur, y = [(x, 60, t) for x, t in cols], 76
    closing = bal + (1_00 if close_mismatch else 0)
    cur.append((50, y + 10, f"Closing Balance {closing / 100:,.2f}"))
    pages.append(cur)
    return pdf(pages, producer=producer, mod_date=mod_date, extra_catalog=extra_catalog)


def with_incremental_update(data: bytes, times: int = 2) -> bytes:
    """Append no-op incremental update sections (what an editor does when it re-saves)."""
    out = data
    for _ in range(times):
        startxref = out.rfind(b"startxref")
        prev = int(out[startxref:].split()[1])
        out += f"xref\n0 0\ntrailer\n<< /Size 1 /Prev {prev} >>\nstartxref\n{prev}\n%%EOF\n".encode()
    return out


def property_doc_pdf(pin: str = "411045") -> bytes:
    return pdf([lines_page(["AGREEMENT FOR SALE", "Registration No. PNE/4521/2026", "Date: 12/08/2026",
                            "Vendor: KOLTE PATIL DEVELOPERS LTD", f"Purchaser: {NAME}",
                            f"Flat No. 1203, Tower B, Green Meadows, Pune {pin}", "Total consideration Rs. 75,00,000.00"])],
               producer="Sub-Registrar e-Registration")


def encrypt_pdf(data: bytes, password: str) -> bytes:
    from pyhanko.pdf_utils.crypt import StandardSecurityHandler
    from pyhanko.pdf_utils.reader import PdfFileReader
    from pyhanko.pdf_utils.writer import copy_into_new_writer

    w = copy_into_new_writer(PdfFileReader(io.BytesIO(data)))
    w.security_handler = StandardSecurityHandler.build_from_pw(password, password)
    w._assign_security_handler(w.security_handler)  # noqa: SLF001
    out = io.BytesIO()
    w.write(out)
    return out.getvalue()


def sign_pdf(data: bytes) -> bytes:
    """Sign with a throwaway self-signed certificate (pyHanko)."""
    from datetime import UTC, datetime

    from asn1crypto import keys as a_keys
    from asn1crypto import x509 as a_x509
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID
    from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
    from pyhanko.sign import signers
    from pyhanko_certvalidator.registry import SimpleCertificateStore

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Infosys Payroll DSC")])
    now = datetime.now(UTC)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(days=1))
            .not_valid_after(now + timedelta(days=365))
            .add_extension(x509.KeyUsage(True, True, False, False, False, False, False, False, False), critical=True)
            .sign(key, hashes.SHA256()))
    signer = signers.SimpleSigner(
        signing_cert=a_x509.Certificate.load(cert.public_bytes(serialization.Encoding.DER)),
        signing_key=a_keys.PrivateKeyInfo.load(key.private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.PKCS8,
                                                                 serialization.NoEncryption())),
        cert_registry=SimpleCertificateStore(),
    )
    out = signers.sign_pdf(IncrementalPdfFileWriter(io.BytesIO(data)), signers.PdfSignatureMetadata(field_name="Sig1"), signer=signer)
    return out.getvalue()
