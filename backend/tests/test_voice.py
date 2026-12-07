"""Feature 18 — apply by voice: completeness, in-memory document prefill, Aadhaar token."""

import uuid

import pytest
from sqlalchemy import func, select

from app.documents.enums import DocType
from app.documents.extract import Extraction, Field
from app.documents.models import Document
from app.voice.prefill import parse_address, say_rupees, split_name, suggestions
from tests import docgen
from tests.conftest import Api, fill_complete

URL = "/api/v1/applications/{}/prefill/document"


def prefill(api: Api, app_id, data: bytes, **params):
    return api.c.post(URL.format(app_id), content=data, params=params, headers=api.headers)


def by_field(body):
    return {s["field"]: s for s in body["suggestions"]}


# ---------------------------------------------------------------- pure mapping
def test_name_split_address_parse_and_money_display():
    assert split_name("RAHUL KUMAR SHARMA") == {"first_name": "Rahul", "middle_name": "Kumar", "last_name": "Sharma"}
    assert split_name("Priya") == {"first_name": "Priya"}
    a = parse_address("S/O Suresh Sharma, Flat 402, Sunrise Towers, MG Road, Pune, Maharashtra - 411001", None)
    assert a == {"pincode": "411001", "state": "Maharashtra", "city": "Pune",
                 "line1": "S/O Suresh Sharma, Flat 402, Sunrise Towers, MG Road"}
    assert parse_address("", "560001") == {"pincode": "560001"}
    assert say_rupees(1_50_000_00) == "₹1,50,000" and say_rupees(45_00_000_00) == "₹45,00,000" and say_rupees(999_00) == "₹999"


def test_suggestions_drop_values_the_form_would_reject_and_keep_best():
    ex = Extraction()
    ex.put(Field("pan", "AAACI1234B", 0.99))  # a company PAN: not valid for a person
    ex.put(Field("name", "RAHUL SHARMA", 0.9))
    ex.put(Field("dob", "1990-05-15", 0.95))
    got = {s.field: s for s in suggestions(DocType.PAN_CARD, ex)}
    assert "pan" not in got and got["first_name"].value == "Rahul" and got["date_of_birth"].display == "15 May 1990"


# ---------------------------------------------------------------- completeness
def test_completeness_matches_submit_and_shrinks_as_fields_are_filled(borrower):
    a = borrower.create()
    r = borrower.c.get(f"/api/v1/applications/{a['id']}/completeness", headers=borrower.headers).json()
    fields = {m["field"] for m in r["missing"]}
    assert r["editable"] and not r["complete"] and {"loan/amount", "loan/tenure_months", "applicants/0/personal/pan"} <= fields
    assert r["applicants"][0]["role"] == "PRIMARY" and r["version"] == a["version"]
    sub = borrower.submit(a["id"])
    assert {e["field"] for e in sub.json()["errors"]} == fields  # exactly what submit would reject with
    fill_complete(borrower, a["id"])
    done = borrower.c.get(f"/api/v1/applications/{a['id']}/completeness", headers=borrower.headers).json()
    assert done["complete"] and done["missing"] == []


def test_completeness_is_private(client, borrower):
    a = borrower.create()
    other = Api(client, "someone-else")
    assert other.c.get(f"/api/v1/applications/{a['id']}/completeness", headers=other.headers).status_code == 404


# ---------------------------------------------------------------- prefill
def test_pan_card_prefill_reads_identity_and_stores_nothing(app, borrower):
    a = borrower.create()
    r = prefill(borrower, a["id"], docgen.pan_card(), expect="PAN_CARD")
    assert r.status_code == 200, r.text
    b = r.json()
    f = by_field(b)
    assert b["doc_type"] == "PAN_CARD" and b["matches_expected"] and b["aadhaar"] is None
    assert f["pan"]["value"] == docgen.PAN and f["first_name"]["value"] == "Rahul" and f["last_name"]["value"] == "Sharma"
    assert f["father_or_spouse_name"]["value"] == "Suresh Sharma" and f["date_of_birth"]["value"] == "1990-05-15"
    assert f["date_of_birth"]["display"] == "15 May 1990" and b["ms"] >= 0
    with app.state.container.db.session() as s:
        assert s.scalar(select(func.count()).select_from(Document)) == 0  # in-memory only
    # the suggestions are PATCH-ready: the personal section accepts them unchanged
    body = {k: v["value"] for k, v in f.items()}
    applicant = b["applicant_id"]
    assert borrower.patch_applicant(a["id"], applicant, "personal", body).status_code == 200


def test_salary_slip_and_form16_fill_income(borrower):
    a = borrower.create()
    slip = by_field(prefill(borrower, a["id"], docgen.salary_slip_pdf()).json())
    assert slip["employment_type"]["value"] == "SALARIED" and "INFOSYS" in slip["employer_name"]["value"].upper()
    assert slip["net_monthly_income"]["value"] == "150000.00" and slip["net_monthly_income"]["display"] == "₹1,50,000"
    assert slip["gross_monthly_income"]["value"] == "180000.00" and not slip["net_monthly_income"]["approximate"]
    f16 = by_field(prefill(borrower, a["id"], docgen.form16_pdf()).json())
    assert f16["gross_monthly_income"]["value"] == "180000.00" and f16["gross_monthly_income"]["approximate"]
    assert f16["employer_name"]["value"] == "INFOSYS LIMITED"
    itr = by_field(prefill(borrower, a["id"], docgen.itr_pdf()).json())
    assert itr["gross_monthly_income"]["value"] == "180000.00" and itr["pan"]["value"] == docgen.PAN
    prop = by_field(prefill(borrower, a["id"], docgen.property_doc_pdf()).json())
    assert prop["address.pincode"]["value"] == "411045" and prop["value"]["value"] == "7500000.00"


def test_aadhaar_number_never_leaves_the_server_and_token_is_bound(client, app, borrower):
    a = borrower.create()
    r = prefill(borrower, a["id"], docgen.aadhaar_card(), expect="AADHAAR")
    assert r.status_code == 200, r.text
    assert docgen.AADHAAR not in r.text and docgen.AADHAAR[:4] + " " + docgen.AADHAAR[4:8] not in r.text
    b = r.json()
    assert b["aadhaar"]["masked"] == f"XXXX XXXX {docgen.AADHAAR[-4:]}"
    f = by_field(b)
    assert f["gender"]["value"] == "MALE" and f["date_of_birth"]["value"] == "1990-05-15"
    token, applicant = b["aadhaar"]["token"], b["applicant_id"]
    url = f"/api/v1/applications/{a['id']}/prefill/aadhaar"

    # another user cannot redeem it, even on their own application
    other = Api(client, "someone-else")
    mine = other.create()
    r2 = other.c.post(f"/api/v1/applications/{mine['id']}/prefill/aadhaar", json={"applicant_id": mine["applicants"][0]["id"], "token": token},
                      headers={**other.headers, "If-Match": f'"v{mine["version"]}"'})
    assert r2.status_code == 403
    # tampering is detected
    bad = token[:-4] + ("AAAA" if not token.endswith("AAAA") else "BBBB")
    assert borrower.c.post(url, json={"applicant_id": applicant, "token": bad},
                           headers={**borrower.headers, "If-Match": f'"v{a["version"]}"'}).status_code == 422
    ok = borrower.c.post(url, json={"applicant_id": applicant, "token": token}, headers={**borrower.headers, "If-Match": f'"v{a["version"]}"'})
    assert ok.status_code == 200, ok.text
    p0 = ok.json()["applicants"][0]["personal"]
    assert docgen.AADHAAR not in ok.text and p0["aadhaar_masked"].endswith(docgen.AADHAAR[-4:])
    from app.intake.models import Applicant
    with app.state.container.db.session() as s:
        ref = s.scalar(select(Applicant.aadhaar_ref).where(Applicant.application_id == uuid.UUID(a["id"])))
    assert app.state.container.vault.reveal(ref) == docgen.AADHAAR  # stored only in the vault
    # a token is single-purpose but harmless to replay: same number, same applicant
    assert borrower.c.post(url, json={"applicant_id": applicant, "token": token},
                           headers={**borrower.headers, "If-Match": f'"v{ok.json()["version"]}"'}).status_code == 200


def test_expired_token_is_rejected(app, borrower, monkeypatch):
    from datetime import timedelta

    from app.voice import service as vs
    a = borrower.create()
    b = prefill(borrower, a["id"], docgen.aadhaar_card(), expect="AADHAAR").json()
    later = vs.utcnow() + timedelta(minutes=16)
    monkeypatch.setattr(vs, "utcnow", lambda: later)
    r = borrower.c.post(f"/api/v1/applications/{a['id']}/prefill/aadhaar", json={"applicant_id": b["applicant_id"], "token": b["aadhaar"]["token"]},
                        headers={**borrower.headers, "If-Match": f'"v{a["version"]}"'})
    assert r.status_code == 422 and "expired" in r.text


@pytest.mark.parametrize("data,status,reason", [(b"not a document at all", 422, "unsupported_type"), (b"", 422, None)])
def test_bad_files_are_rejected_clearly(borrower, data, status, reason):
    a = borrower.create()
    r = prefill(borrower, a["id"], data)
    assert r.status_code == status and r.json()["errors"][0]["field"] == "file", r.text
    assert r.json().get("reason") == reason


def test_blurred_photo_asks_for_a_retake(borrower):
    a = borrower.create()
    r = prefill(borrower, a["id"], docgen.pan_card(blur=6))
    assert r.status_code == 422 and r.json()["errors"][0]["field"] == "file"


def test_prefill_only_on_own_draft_and_rate_limited(client, app, borrower, monkeypatch):
    a = borrower.create()
    other = Api(client, "someone-else")
    assert prefill(other, a["id"], docgen.pan_card()).status_code == 404
    fill_complete(borrower, a["id"])
    borrower.submit(a["id"])
    assert prefill(borrower, a["id"], docgen.pan_card()).status_code == 409  # submitted: use the document upload instead
    from app.voice import service as vs
    monkeypatch.setattr(vs, "PREFILL_PER_HOUR", 1)
    d = borrower.create()
    assert prefill(borrower, d["id"], docgen.itr_pdf()).status_code == 200
    assert prefill(borrower, d["id"], docgen.itr_pdf()).status_code == 429
