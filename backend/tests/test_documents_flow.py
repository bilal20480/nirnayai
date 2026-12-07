"""End-to-end Feature 2 tests: API upload → worker (real RapidOCR) → results, flags, progress."""

import sqlite3
from datetime import timedelta

import pytest
from sqlalchemy import select, update

from app.core.time import utcnow
from app.documents.models import Blob, Document, DocumentPage, Job
from tests import docgen as G
from tests.conftest import Api, fill_complete


@pytest.fixture
def submitted(borrower: Api):
    a = borrower.create()
    fill_complete(borrower, a["id"])
    r = borrower.submit(a["id"])
    assert r.status_code == 200
    app = r.json()
    primary = app["applicants"][0]["id"]
    return {"app": app, "id": app["id"], "primary": primary}


def upload(api: Api, app_id: str, code: str, data: bytes, *, applicant: str | None = None, name: str = "file", password: str | None = None):
    url = f"/api/v1/applications/{app_id}/documents?checklist_code={code}&filename={name}"
    if applicant:
        url += f"&applicant_id={applicant}"
    headers = {**api.headers, "Content-Type": "application/octet-stream"}
    if password:
        headers["X-Pdf-Password"] = password
    return api.c.post(url, content=data, headers=headers)


def process(app) -> None:
    app.state.container.worker.drain()


def doc(api: Api, doc_id: str) -> dict:
    r = api.c.get(f"/api/v1/documents/{doc_id}", headers=api.headers)
    assert r.status_code == 200, r.text
    return r.json()


def fields(d: dict) -> dict:
    return {f["name"]: f for f in d["fields"]}


# ---------------------------------------------------------------- happy paths
def test_pan_card_photo_verified(app, borrower, submitted):
    r = upload(borrower, submitted["id"], "PAN_CARD", G.pan_card(), applicant=submitted["primary"], name="pan.jpg")
    assert r.status_code == 201 and r.json()["status"] == "QUEUED"
    process(app)
    d = doc(borrower, r.json()["id"])
    assert d["status"] == "VERIFIED", d["flags"]
    f = fields(d)
    assert f["pan"]["display"] == "ABCPS****K" and f["name"]["display"] == "RAHUL SHARMA" and f["dob"]["display"] == "1990-05-15"
    assert f["pan"]["bbox"] and 0 <= f["pan"]["bbox"][0] < f["pan"]["bbox"][2] <= 1
    assert d["pages"][0]["method"] == "OCR"


def test_digital_statement_skips_ocr_and_reconciles(app, borrower, staff, submitted):
    ocr = app.state.container.pipeline.d.ocr
    before = ocr.calls
    r = upload(borrower, submitted["id"], "BANK_STATEMENT_6M", G.bank_statement_pdf(), applicant=submitted["primary"], name="stmt.pdf")
    process(app)
    assert ocr.calls == before  # text layer only
    d = doc(staff, r.json()["id"])
    assert d["status"] == "VERIFIED", d["flags"]
    assert d["summary"]["reconciled"] is True and d["summary"]["transactions"] == 18
    assert len(d["transactions"]) == 18 and d["transactions"][0]["credit"] == 150000.0
    assert fields(d)["account_no"]["display"] == "XXXXXXXXXX7890"
    assert doc(borrower, r.json()["id"])["transactions"] == []  # row-level data is staff-only


def test_password_protected_statement_flow(app, borrower, submitted):
    data = G.encrypt_pdf(G.bank_statement_pdf(), "RAHU1505")
    r = upload(borrower, submitted["id"], "BANK_STATEMENT_6M", data, applicant=submitted["primary"])
    assert r.status_code == 422 and r.json()["reason"] == "password_required" and r.json()["errors"][0]["field"] == "password"
    r = upload(borrower, submitted["id"], "BANK_STATEMENT_6M", data, applicant=submitted["primary"], password="nope")
    assert r.json()["reason"] == "wrong_password"
    r = upload(borrower, submitted["id"], "BANK_STATEMENT_6M", data, applicant=submitted["primary"], password="RAHU1505")
    assert r.status_code == 201
    process(app)
    assert doc(borrower, r.json()["id"])["status"] == "VERIFIED"


def test_salary_slips_cover_three_months(app, borrower, submitted):
    for month in ("August 2026", "September 2026", "October 2026"):
        r = upload(borrower, submitted["id"], "SALARY_SLIPS_3M", G.salary_slip_pdf(month=month), applicant=submitted["primary"], name=f"{month}.pdf")
        assert r.status_code == 201
    process(app)
    prog = borrower.c.get(f"/api/v1/applications/{submitted['id']}/documents", headers=borrower.headers).json()
    item = next(i for i in prog["items"] if i["code"] == "SALARY_SLIPS_3M")
    assert item["status"] == "VERIFIED" and item["received_count"] == 3 and item["periods"] == ["2026-08", "2026-09", "2026-10"]


# ---------------------------------------------------------------- Aadhaar masking
def test_aadhaar_stored_masked_only(app, borrower, settings, submitted):
    r = upload(borrower, submitted["id"], "ADDRESS_PROOF", G.aadhaar_card(), applicant=submitted["primary"], name="aadhaar.jpg")
    process(app)
    d = doc(borrower, r.json()["id"])
    assert d["status"] == "VERIFIED", d["flags"]
    assert d["detected_type"] == "AADHAAR" and fields(d)["aadhaar_last4"]["display"] == f"XXXX XXXX {G.AADHAAR[-4:]}"
    assert d["masked_only"] is True
    c = app.state.container
    with c.db.session() as s:
        row = s.get(Document, __import__("uuid").UUID(d["id"]))
        assert row.blob_sha256 is None and row.incoming_sha256 is None  # original never kept
        page = s.scalar(select(DocumentPage).where(DocumentPage.document_id == row.id))
        assert G.AADHAAR not in c.cipher.decrypt(page.text_enc)
    # the stored image, read again by OCR, no longer contains the first 8 digits
    img = borrower.c.get(f"/api/v1/documents/{d['id']}/pages/1/image", headers=borrower.headers)
    assert img.status_code == 200 and img.headers["content-type"] == "image/png"
    from io import BytesIO

    from PIL import Image

    from app.documents.ocr import read_image
    text = read_image(Image.open(BytesIO(img.content)), c.pipeline.d.ocr).text.replace(" ", "")
    assert G.AADHAAR[:8] not in text and G.AADHAAR[:4] not in text
    # no plaintext number anywhere in the database files
    for url in (settings.database_url, settings.vault_database_url):
        con = sqlite3.connect(url.removeprefix("sqlite:///"))
        dump = "\n".join(con.iterdump())
        con.close()
        assert G.AADHAAR not in dump


def test_aadhaar_of_someone_else_flagged(app, borrower, submitted):
    other = "34567890123"
    from app.intake.validators import verhoeff_check_digit
    r = upload(borrower, submitted["id"], "ADDRESS_PROOF", G.aadhaar_card(number=other + verhoeff_check_digit(other)), applicant=submitted["primary"])
    process(app)
    d = doc(borrower, r.json()["id"])
    assert d["status"] == "NEEDS_REVIEW" and any(f["code"] == "AADHAAR_MISMATCH" for f in d["flags"])


# ---------------------------------------------------------------- rejections and flags
def test_blank_photo_rejected_before_ocr(app, borrower, submitted):
    from PIL import Image
    ocr = app.state.container.pipeline.d.ocr
    before = ocr.calls
    r = upload(borrower, submitted["id"], "PAN_CARD", G.to_bytes(Image.new("RGB", (1200, 800), "white")), applicant=submitted["primary"])
    process(app)
    d = doc(borrower, r.json()["id"])
    assert d["status"] == "REJECTED" and "blank" in d["message"].lower() and ocr.calls == before


def test_wrong_document_type_rejected(app, borrower, submitted):
    r = upload(borrower, submitted["id"], "SALARY_SLIPS_3M", G.pan_card(), applicant=submitted["primary"])
    process(app)
    d = doc(borrower, r.json()["id"])
    assert d["status"] == "REJECTED" and "PAN card" in d["message"]
    prog = borrower.c.get(f"/api/v1/applications/{submitted['id']}/documents", headers=borrower.headers).json()
    assert next(i for i in prog["items"] if i["code"] == "SALARY_SLIPS_3M")["status"] == "ACTION_NEEDED"


def test_tampered_statement_needs_review(app, staff, borrower, submitted):
    r = upload(borrower, submitted["id"], "BANK_STATEMENT_6M", G.bank_statement_pdf(tamper_row=7, producer="iLovePDF"), applicant=submitted["primary"])
    process(app)
    d = doc(staff, r.json()["id"])
    codes = {f["code"] for f in d["flags"]}
    assert d["status"] == "NEEDS_REVIEW" and {"BALANCE_MISMATCH", "EDITED_PDF"} <= codes
    assert any(not t["reconciled"] for t in d["transactions"])
    # the borrower is not told which fraud signal fired
    mine = doc(borrower, r.json()["id"])
    assert not {f["code"] for f in mine["flags"]} & {"BALANCE_MISMATCH", "EDITED_PDF"}
    assert "review" in mine["message"].lower() and "edited" not in mine["message"].lower()


def test_someone_elses_pan_card_flagged(app, borrower, submitted):
    r = upload(borrower, submitted["id"], "PAN_CARD", G.to_bytes(G.card(["INCOME TAX DEPARTMENT   GOVT. OF INDIA",
               "Permanent Account Number Card", "BQXPD5678M", "Name", "ANITA DESAI", "Date of Birth", "02/02/1985"])),
               applicant=submitted["primary"])
    process(app)
    codes = {f["code"] for f in doc(borrower, r.json()["id"])["flags"]}
    assert {"PAN_MISMATCH", "NAME_MISMATCH", "DOB_MISMATCH"} <= codes


def test_income_mismatch_on_slip(app, borrower, submitted):
    r = upload(borrower, submitted["id"], "SALARY_SLIPS_3M",
               G.salary_slip_pdf(net="90,000.00").replace(b"Total Deductions 30,000.00", b"Total Deductions 90,000.00"),
               applicant=submitted["primary"])
    process(app)
    assert "INCOME_MISMATCH" in {f["code"] for f in doc(borrower, r.json()["id"])["flags"]}


def test_same_document_in_another_application_flagged(app, client, borrower, submitted):
    data = G.pan_card()
    upload(borrower, submitted["id"], "PAN_CARD", data, applicant=submitted["primary"])
    process(app)
    other = Api(client, "fraudster")
    a = other.create()
    fill_complete(other, a["id"], pan="BQXPD5678M")
    assert other.submit(a["id"]).status_code == 200
    primary2 = other.get(a["id"])["applicants"][0]["id"]
    r = upload(other, a["id"], "PAN_CARD", data, applicant=primary2)
    process(app)
    d = doc(Api(client, "uw-1", "underwriter"), r.json()["id"])
    assert any(f["code"] == "DOCUMENT_REUSED" for f in d["flags"]) and d["status"] == "NEEDS_REVIEW"


def test_near_duplicate_recompressed_copy_flagged(app, client, borrower, submitted):
    upload(borrower, submitted["id"], "PAN_CARD", G.pan_card(), applicant=submitted["primary"])
    process(app)
    other = Api(client, "fraudster2")
    a = other.create()
    fill_complete(other, a["id"], pan="BQXPD5678M")
    other.submit(a["id"])
    primary2 = other.get(a["id"])["applicants"][0]["id"]
    from io import BytesIO

    from PIL import Image
    img = Image.open(BytesIO(G.pan_card()))
    recompressed = G.to_bytes(img.resize((1080, 688)))  # different bytes, same picture
    r = upload(other, a["id"], "PAN_CARD", recompressed, applicant=primary2)
    process(app)
    flag = next(f for f in doc(Api(client, "uw-1", "underwriter"), r.json()["id"])["flags"] if f["code"] == "DOCUMENT_REUSED")
    assert "near-identical" in flag["message"]


# ---------------------------------------------------------------- corrections, delete, idempotency
def test_borrower_corrects_low_confidence_field(app, borrower, submitted):
    data = G.salary_slip_pdf().replace(b"Net Pay 1,50,000.00", b"Net Pay")  # net pay unreadable
    r = upload(borrower, submitted["id"], "SALARY_SLIPS_3M", data, applicant=submitted["primary"])
    process(app)
    d = doc(borrower, r.json()["id"])
    assert d["status"] == "NEEDS_REVIEW" and any(f["code"] == "MISSING_FIELDS" for f in d["flags"])
    bad = borrower.c.patch(f"/api/v1/documents/{d['id']}/fields", json={"net_pay": "lots"}, headers={**borrower.headers, "If-Match": f'"v{d["version"]}"'})
    assert bad.status_code == 422 and bad.json()["errors"][0]["field"] == "net_pay"
    ok = borrower.c.patch(f"/api/v1/documents/{d['id']}/fields", json={"net_pay": "150000"}, headers={**borrower.headers, "If-Match": f'"v{d["version"]}"'})
    assert ok.status_code == 200, ok.text
    d2 = ok.json()
    assert d2["status"] == "VERIFIED" and fields(d2)["net_pay"]["source"] == "USER" and fields(d2)["net_pay"]["corrected_by"] == "user-rahul"
    assert any(f["code"] == "USER_CORRECTED" for f in d2["flags"])
    stale = borrower.c.patch(f"/api/v1/documents/{d['id']}/fields", json={"net_pay": "1"}, headers={**borrower.headers, "If-Match": f'"v{d["version"]}"'})
    assert stale.status_code == 409


def test_same_file_twice_is_one_document_and_one_blob(app, borrower, submitted):
    data = G.form16_pdf()
    r1 = upload(borrower, submitted["id"], "FORM_16_2Y", data, applicant=submitted["primary"])
    r2 = upload(borrower, submitted["id"], "FORM_16_2Y", data, applicant=submitted["primary"])
    assert r1.status_code == 201 and r2.status_code == 200 and r1.json()["id"] == r2.json()["id"]
    process(app)
    with app.state.container.db.session() as s:
        assert s.scalar(select(Blob.refs).where(Blob.sha256 == s.scalar(select(Document.blob_sha256)))) == 1


def test_delete_releases_blob(app, borrower, submitted):
    r = upload(borrower, submitted["id"], "FORM_16_2Y", G.form16_pdf(), applicant=submitted["primary"])
    process(app)
    c = app.state.container
    with c.db.session() as s:
        sha = s.scalar(select(Document.blob_sha256))
    assert c.blobs.exists(sha)
    assert borrower.c.delete(f"/api/v1/documents/{r.json()['id']}", headers=borrower.headers).status_code == 204
    assert not c.blobs.exists(sha)
    assert borrower.c.get(f"/api/v1/documents/{r.json()['id']}", headers=borrower.headers).status_code == 404


# ---------------------------------------------------------------- access, limits, polling
def test_upload_rules(app, client, borrower, submitted, settings):
    assert upload(borrower, submitted["id"], "NOT_ON_LIST", G.form16_pdf()).status_code == 422
    assert upload(borrower, submitted["id"], "PAN_CARD", G.pan_card()).status_code == 422  # applicant item needs applicant_id
    assert upload(borrower, submitted["id"], "PAN_CARD", b"MZ\x90\x00not a document", applicant=submitted["primary"]).json()["reason"] == "unsupported_type"
    big = b"%PDF-1.4\n" + b"0" * (settings.max_upload_mb * 1024 * 1024 + 10)
    assert upload(borrower, submitted["id"], "PAN_CARD", big, applicant=submitted["primary"]).status_code == 413
    assert upload(Api(client, "stranger"), submitted["id"], "PAN_CARD", G.pan_card(), applicant=submitted["primary"]).status_code == 404
    draft = borrower.create()
    assert upload(borrower, draft["id"], "PAN_CARD", G.pan_card()).status_code == 409


def test_progress_polling_uses_etag(app, borrower, submitted):
    url = f"/api/v1/applications/{submitted['id']}/documents"
    r = borrower.c.get(url, headers=borrower.headers)
    etag = r.headers["ETag"]
    assert borrower.c.get(url, headers={**borrower.headers, "If-None-Match": etag}).status_code == 304
    upload(borrower, submitted["id"], "FORM_16_2Y", G.form16_pdf(), applicant=submitted["primary"])
    assert borrower.c.get(url, headers={**borrower.headers, "If-None-Match": etag}).status_code == 200


# ---------------------------------------------------------------- worker reliability + retention
def test_crashed_worker_job_is_reclaimed_after_lease(app, borrower, submitted):
    r = upload(borrower, submitted["id"], "FORM_16_2Y", G.form16_pdf(), applicant=submitted["primary"])
    q = app.state.container.queue
    claimed = q.claim()  # a worker takes the job ... and dies
    assert claimed and q.claim() is None  # nobody else can take it while leased
    with app.state.container.db.session() as s:
        s.execute(update(Job).values(leased_until=utcnow() - timedelta(seconds=1)))
    process(app)  # lease expired: another worker finishes it
    d = doc(borrower, r.json()["id"])
    assert d["status"] == "VERIFIED", d["flags"]


def test_failing_job_retries_then_fails(app, borrower, submitted, monkeypatch):
    r = upload(borrower, submitted["id"], "FORM_16_2Y", G.form16_pdf(), applicant=submitted["primary"])
    c = app.state.container
    monkeypatch.setattr(c.pipeline, "process", lambda _id: (_ for _ in ()).throw(RuntimeError("disk full")))
    process(app)
    d = doc(borrower, r.json()["id"])
    assert d["status"] == "FAILED" and "upload it again" in d["message"]
    with c.db.session() as s:
        job = s.scalar(select(Job))
        assert job.status == "FAILED" and job.attempts == c.settings.job_max_attempts and "disk full" in job.last_error


def test_withdrawn_application_documents_get_retention_and_purge(app, borrower, submitted):
    upload(borrower, submitted["id"], "FORM_16_2Y", G.form16_pdf(), applicant=submitted["primary"])
    process(app)
    borrower.get(submitted["id"])
    borrower.call("POST", f"/api/v1/applications/{submitted['id']}/withdraw", app_id=submitted["id"], json={"reason": "Bought elsewhere"})
    c = app.state.container
    c.relay.run_once()  # delivers application.withdrawn → retention set
    with c.db.session() as s:
        d = s.scalar(select(Document))
        assert d.retain_until is not None and d.retain_until > utcnow() + timedelta(days=170)
        s.execute(update(Document).values(retain_until=utcnow() - timedelta(days=1)))
        sha = d.blob_sha256
    assert c.pipeline.purge_expired() == 1
    assert not c.blobs.exists(sha)
