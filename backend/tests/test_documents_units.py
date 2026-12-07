"""Unit tests for Feature 2 building blocks (no OCR needed: digital PDFs use the text layer)."""

import io
import random

import pytest
from PIL import Image

from app.documents import checks, dedupe, masking
from app.documents.classify import classify
from app.documents.enums import DocType, FlagCode, Severity
from app.documents.extract import extract, reconcile, Txn
from app.documents.filecheck import PDF, PNG, PasswordRequired, UploadRejected, inspect_pdf, sanitize_image, sniff
from app.documents.ocr import read_pdf
from app.documents.storage import BlobStore
from tests import docgen as G


class NoOcr:
    """Digital PDFs must never reach OCR."""

    def read(self, image):
        raise AssertionError("OCR called for a page that has a text layer")


def pages_of(data: bytes):
    info, clean = inspect_pdf(data, None, 50)
    pages, _ = read_pdf(clean, NoOcr(), 1600)
    return info, pages


# ---------------------------------------------------------------- storage
def test_blob_store_encrypts_and_dedupes(tmp_path):
    store = BlobStore(tmp_path, b"k" * 32)
    data = b"Statement of Account for RAHUL SHARMA ABCPS1234K" * 20
    sha1, sha2 = store.put(data), store.put(data)
    assert sha1 == sha2
    files = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert len(files) == 1 and b"RAHUL" not in files[0].read_bytes()
    assert store.get(sha1) == data


def test_blob_tamper_detected(tmp_path):
    store = BlobStore(tmp_path, b"k" * 32)
    sha = store.put(b"hello world" * 10)
    path = next(p for p in tmp_path.rglob("*") if p.is_file())
    raw = bytearray(path.read_bytes())
    raw[-5] ^= 0xFF
    path.write_bytes(bytes(raw))
    with pytest.raises(Exception):
        store.get(sha)


def test_blob_wrong_master_key_cannot_read(tmp_path):
    sha = BlobStore(tmp_path, b"a" * 32).put(b"secret document")
    with pytest.raises(Exception):
        BlobStore(tmp_path, b"b" * 32).get(sha)


# ---------------------------------------------------------------- upload safety
def test_sniff_uses_content_not_name():
    assert sniff(b"%PDF-1.7 ...") == PDF
    with pytest.raises(UploadRejected):
        sniff(b"MZ\x90\x00 this is an exe")


def test_image_is_reencoded_and_metadata_stripped():
    img = Image.new("RGB", (900, 600), "white")
    exif = img.getexif()
    exif[0x8825] = {1: "N"}  # GPS IFD
    buf = io.BytesIO()
    img.save(buf, "PNG", exif=exif)
    payload = buf.getvalue() + b"<?php system($_GET['c']); ?>"  # polyglot: data appended after the image
    clean, media, w, h = sanitize_image(payload, PNG, 40)
    assert media == PNG and (w, h) == (900, 600)
    assert b"<?php" not in clean
    assert not Image.open(io.BytesIO(clean)).getexif()


def test_decompression_bomb_rejected():
    big = Image.new("L", (9000, 9000))  # 81 MP
    buf = io.BytesIO()
    big.save(buf, "PNG")
    with pytest.raises(UploadRejected) as e:
        sanitize_image(buf.getvalue(), PNG, 40)
    assert e.value.code == "image_too_large"


def test_corrupt_image_rejected():
    with pytest.raises(UploadRejected):
        sanitize_image(b"\x89PNG\r\n\x1a\n" + b"garbage" * 50, PNG, 40)


def test_pdf_with_javascript_rejected():
    data = G.pdf([G.lines_page(["Statement of Account"])], extra_catalog="/OpenAction << /S /JavaScript /JS (app.alert(1)) >> ")
    with pytest.raises(UploadRejected) as e:
        inspect_pdf(data, None, 50)
    assert e.value.code == "active_content"


def test_pdf_page_limit():
    data = G.pdf([G.lines_page([f"page {i}"]) for i in range(6)])
    with pytest.raises(UploadRejected) as e:
        inspect_pdf(data, None, 5)
    assert e.value.code == "too_many_pages"


def test_password_protected_statement():
    data = G.encrypt_pdf(G.bank_statement_pdf(), "RAHU1505")
    with pytest.raises(PasswordRequired) as e:
        inspect_pdf(data, None, 50)
    assert e.value.code == "password_required"
    with pytest.raises(PasswordRequired) as e:
        inspect_pdf(data, "wrong", 50)
    assert e.value.code == "wrong_password"
    info, clean = inspect_pdf(data, "RAHU1505", 50)
    assert info.encrypted
    # the kept copy opens without the password: the worker never needs it
    info2, _ = inspect_pdf(clean, None, 50)
    assert not info2.encrypted


# ---------------------------------------------------------------- classification + extraction (text layer)
@pytest.mark.parametrize("maker,expected", [
    (G.bank_statement_pdf, DocType.BANK_STATEMENT), (G.form16_pdf, DocType.FORM_16), (G.itr_pdf, DocType.ITR),
    (G.salary_slip_pdf, DocType.SALARY_SLIP), (G.property_doc_pdf, DocType.PROPERTY_DOC),
])
def test_classify_digital_documents(maker, expected):
    _, pages = pages_of(maker())
    text = "\n".join(p.text for p in pages)
    assert classify(text, printable_chars=len(text)).doc_type == expected


def test_classify_photo_when_no_text():
    assert classify("", printable_chars=3).doc_type == DocType.PHOTO


def test_bank_statement_extraction_and_reconciliation():
    _, pages = pages_of(G.bank_statement_pdf(months=6))
    ex = extract(DocType.BANK_STATEMENT, pages, months_required=6)
    f = ex.fields
    assert f["bank"].value == "HDFC Bank" and f["ifsc"].value == "HDFC0001234"
    assert f["account_no"].sensitive and f["account_no"].display.endswith("7890")
    assert len(ex.transactions) == 18 and all(t.reconciled for t in ex.transactions)
    assert ex.summary["reconciled"] is True and ex.summary["months_covered"] >= 5.9
    assert not [x for x in ex.flags if x.severity != Severity.INFO]
    salary = [t for t in ex.transactions if "SALARY" in t.narration]
    assert len(salary) == 6 and all(t.credit == 150_000_00 for t in salary)


def test_edited_amount_breaks_reconciliation():
    _, pages = pages_of(G.bank_statement_pdf(tamper_row=5))
    ex = extract(DocType.BANK_STATEMENT, pages)
    flag = next(x for x in ex.flags if x.code == FlagCode.BALANCE_MISMATCH)
    assert flag.severity == Severity.HIGH and flag.detail["rows"][0] == 5


def test_closing_balance_mismatch():
    _, pages = pages_of(G.bank_statement_pdf(close_mismatch=True))
    assert any(x.code == FlagCode.BALANCE_MISMATCH for x in extract(DocType.BANK_STATEMENT, pages).flags)


def test_short_statement_period():
    _, pages = pages_of(G.bank_statement_pdf(months=3))
    ex = extract(DocType.BANK_STATEMENT, pages, months_required=6)
    assert any(x.code == FlagCode.STATEMENT_PERIOD_SHORT for x in ex.flags)


def test_reconcile_is_linear_and_exact():
    txns = [Txn(1, "2026-01-01", "a", 0, 100, 1100), Txn(2, "2026-01-02", "b", 50, 0, 1050), Txn(3, "2026-01-03", "c", 0, 0, 1040)]
    bad = reconcile(txns, 1000)
    assert [t.row_no for t in bad] == [3]


def test_form16_and_itr_fields():
    _, pages = pages_of(G.form16_pdf())
    f = extract(DocType.FORM_16, pages).fields
    assert f["employee_pan"].value == G.PAN and f["tan"].value == "BLRI01234F"
    assert f["assessment_year"].value == "2026-27" and f["gross_salary"].value == "2160000" and f["tds"].value == "256320"
    assert f["certificate_no"].value == "TQWXYZA"
    _, pages = pages_of(G.itr_pdf())
    f = extract(DocType.ITR, pages).fields
    assert f["gross_total_income"].value == "2160000" and f["total_income"].value == "2010000"
    assert f["acknowledgement_no"].value == "123456789012345"


def test_salary_slip_arithmetic_check():
    _, pages = pages_of(G.salary_slip_pdf(net="1,60,000.00"))
    ex = extract(DocType.SALARY_SLIP, pages)
    assert any(x.code == FlagCode.SALARY_ARITHMETIC for x in ex.flags)


# ---------------------------------------------------------------- authenticity
def _flags(data, doc_type=DocType.BANK_STATEMENT):
    info, pages = pages_of(data)
    ex = extract(doc_type, pages)
    return {x.code: x for x in checks.authenticity(info.as_dict(), doc_type, ex)}


def test_editor_producer_flagged():
    assert FlagCode.EDITED_PDF in _flags(G.bank_statement_pdf(producer="iLovePDF"))
    assert FlagCode.EDITED_PDF not in _flags(G.bank_statement_pdf())


def test_modified_long_after_period_flagged():
    assert FlagCode.MODIFIED_AFTER_PERIOD in _flags(G.bank_statement_pdf(mod_date="D:20270301120000"))


def test_incremental_updates_flagged():
    assert FlagCode.INCREMENTAL_UPDATES in _flags(G.with_incremental_update(G.bank_statement_pdf(), times=3))


def test_valid_signature_recognised_and_tampering_detected():
    signed = G.sign_pdf(G.form16_pdf())
    flags = _flags(signed, DocType.FORM_16)
    assert FlagCode.SIGNATURE_VALID in flags and "Infosys Payroll DSC" in flags[FlagCode.SIGNATURE_VALID].message
    # change one byte inside the signed range (the "Gross Salary" amount)
    idx = signed.index(b"21,60,000.00")
    tampered = signed[:idx] + b"29" + signed[idx + 2:]
    info, _ = inspect_pdf(tampered, None, 50)
    sig = info.signatures[0]
    assert sig["checked"] and not sig["intact"]
    assert FlagCode.SIGNATURE_INVALID in {x.code for x in checks.authenticity(info.as_dict(), DocType.FORM_16, extract(DocType.FORM_16, []))}


# ---------------------------------------------------------------- duplicates
def test_multi_index_bands_find_every_hash_within_3_bits():
    rng = random.Random(7)
    stored = [rng.getrandbits(64) for _ in range(3000)]
    index = [{}, {}, {}, {}]
    for i, h in enumerate(stored):
        for k, b in enumerate(dedupe.bands(h)):
            index[k].setdefault(b, []).append(i)
    for _ in range(200):
        target = rng.choice(stored)
        probe = target
        for bit in rng.sample(range(64), rng.randint(0, 3)):
            probe ^= 1 << bit
        brute = {i for i, h in enumerate(stored) if dedupe.hamming(h, probe) <= 3}
        cands = set()
        for k, b in enumerate(dedupe.bands(probe)):
            cands.update(index[k].get(b, []))
        fast = {i for i in cands if dedupe.hamming(stored[i], probe) <= 3}
        assert fast == brute and len(cands) < 50  # tiny candidate set vs 3000 stored


def test_signed_storage_roundtrip():
    for h in (0, 1, (1 << 64) - 1, 1 << 63):
        assert dedupe.to_unsigned(dedupe.to_signed(h)) == h


def test_mask_text():
    assert masking.mask_text(f"UID {G.AADHAAR[:4]} {G.AADHAAR[4:8]} {G.AADHAAR[8:]} ok", G.AADHAAR) == f"UID XXXX XXXX {G.AADHAAR[8:]} ok"
    assert G.AADHAAR not in masking.mask_text(f"x{G.AADHAAR}y", G.AADHAAR)


# ---------------------------------------------------------------- cross-check helpers
@pytest.mark.parametrize("a,b,ok", [("RAHUL SHARMA", "Rahul Sharma", True), ("SHARMA RAHUL", "Rahul Sharma", True),
                                     ("R SHARMA", "Rahul Sharma", True), ("ANITA DESAI", "Rahul Sharma", False)])
def test_name_score(a, b, ok):
    assert (checks.name_score(a, b) >= 90) is ok
