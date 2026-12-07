"""Feature 8 — fraud graph: identifier links, rings, hubs, EWS score, FCU review, access."""

import itertools
import time
import uuid

import pytest
from sqlalchemy import select

from app.fraud import keys as K
from app.fraud import policy as FP
from app.fraud.models import FraudAssessment, FraudKey
from app.fraud.service import band_of, noisy_or
from tests.conftest import ADDRESS, Api, fill_complete, valid_aadhaar
from tests.test_property import new_pan

_N = itertools.count(1)
PERSONAL = {"first_name": "Rahul", "last_name": "Sharma", "father_or_spouse_name": "Suresh Sharma", "date_of_birth": "1990-05-15",
            "gender": "MALE", "marital_status": "MARRIED", "dependents": 2, "education": "GRADUATE", "email": "Rahul.Sharma@example.com",
            "mobile": "+91 98765 43210", "current_address": ADDRESS, "permanent_same_as_current": True, "years_at_current_address": 5,
            "residence_type": "RENTED"}


def case(api: Api, *, pan: str | None = None, unique: bool = True, submit: bool = True, ua: str | None = None, **personal) -> dict:
    """A submitted application. unique=True gives it its own mobile, email, Aadhaar, home, property
    and device, so only the identifiers a test chooses to share link it to others."""
    n = next(_N) + 1000
    api.headers["User-Agent"] = ua or (f"browser-{n}" if unique else "shared-browser")
    a = api.create()
    pan = pan or new_pan()
    fill_complete(api, a["id"], pan=pan)
    aid = api.get(a["id"])["applicants"][0]["id"]
    if unique:
        body = {**PERSONAL, "pan": pan, "email": f"person{n}@example.com", "mobile": f"+91 9{n:09d}",
                "aadhaar": valid_aadhaar(f"{3 + n % 6}{n:010d}"), "current_address": {**ADDRESS, "line1": f"House {n}, Lane {n}"}}
        body.update(personal)
        assert api.patch_applicant(a["id"], aid, "personal", body).status_code == 200
        r = api.patch(a["id"], "property", {"identified": True, "transaction_type": "BUILDER_PURCHASE", "property_type": "APARTMENT",
                                            "value": "8000000", "stamp_duty_and_registration": "560000",
                                            "address": {"line1": f"Tower C, Unit {n}, Green Meadows", "city": "Pune", "state": "Maharashtra", "pincode": "411045"},
                                            "project_name": "Green Meadows", "builder_name": "Kolte Patil", "occupancy": "UNDER_CONSTRUCTION"})
        assert r.status_code == 200, r.text
    elif personal:
        assert api.patch_applicant(a["id"], aid, "personal", {**PERSONAL, "pan": pan, "aadhaar": valid_aadhaar(), **personal}).status_code == 200
    out = {"id": a["id"], "aid": aid, "pan": pan}
    if submit:
        r = api.submit(a["id"])
        assert r.status_code == 200 and r.json()["status"] == "SUBMITTED", r.text
        out["case_no"] = r.json()["case_no"]
        api.c.app.state.container.relay.run_once()  # application.submitted → indexed and scored, as in the app
    return out


def fraud(api: Api, c) -> dict:
    r = api.c.get(f"/api/v1/applications/{c['id']}/fraud", headers=api.headers)
    assert r.status_code == 200, r.text
    return r.json()


def codes(f) -> set[str]:
    return {x["code"] for x in f["signals"]}


# ---------------------------------------------------------------- pure
def test_normalisation():
    assert K.mobile("+91 98765-43210") == K.mobile("09876543210") == "9876543210" and K.mobile("12345") is None
    assert K.email("R.a.h.u.l+loans@GMAIL.com") == K.email("rahul@googlemail.com") == "rahul@gmail.com"
    assert K.email("ra.hul@example.com") == "ra.hul@example.com"  # dots matter outside Gmail
    a = K.address({"line1": "Flat No. 402, Sunrise Towers, M.G. Road", "pincode": "411001"})
    assert a == K.address({"line1": "402 sunrise towers m g", "pincode": "411001"})
    assert a != K.address({"line1": "Flat 403, Sunrise Towers, MG Road", "pincode": "411001"})  # a different flat
    assert K.person_name("Sharma  Rahul") == K.person_name("rahul sharma")
    assert K.mask_email("rahul@example.com") == "ra***@example.com" and K.mask_ip("10.1.2.3") == "10.1.x.x"


def test_noisy_or_and_bands():
    assert noisy_or([]) == 0 and noisy_or([30, 20]) == 44 and noisy_or([45, 45, 40]) == 82
    assert noisy_or([30, 20, 6]) >= noisy_or([30, 20])  # monotone
    assert noisy_or([100]) == 100
    assert band_of(0) == "LOW" and band_of(24) == "LOW" and band_of(25) == "MEDIUM" and band_of(59) == "MEDIUM" and band_of(60) == "HIGH"


# ---------------------------------------------------------------- links
def test_clean_case_is_low_and_indexed(app, borrower, staff):
    c = case(borrower)
    f = fraud(staff, c)
    assert f["score"] == 0 and f["band"] == "LOW" and f["signals"] == [] and f["review_status"] == "NONE"
    with app.state.container.db.session() as s:
        kinds = {k.kind for k in s.scalars(select(FraudKey).where(FraudKey.application_id == uuid.UUID(c["id"])))}
        raw = [k.key for k in s.scalars(select(FraudKey))]
    assert {"PAN", "AADHAAR", "MOBILE", "EMAIL", "ADDRESS", "PROPERTY", "DEVICE"} <= kinds
    assert all(len(k) == 64 for k in raw) and not any("98765" in k for k in raw)  # only blind indexes stored
    assert fraud(staff, c)["assessment_id"] == f["assessment_id"]  # snapshot reused


def test_drafts_are_not_indexed(app, borrower):
    c = case(borrower, submit=False)
    svc = app.state.container.fraud
    svc.assess(uuid.UUID(c["id"]))
    with app.state.container.db.session() as s:
        assert s.scalar(select(FraudKey).where(FraudKey.application_id == uuid.UUID(c["id"]))) is None


def test_different_people_sharing_everything_is_high_and_both_sides_learn(app, borrower, staff):
    first = case(borrower, unique=False)
    app.state.container.relay.run_once()
    second = case(borrower, unique=False)
    app.state.container.relay.run_once()  # application.submitted → second scored, then first rescored once
    f2 = fraud(staff, second)
    assert {"AADHAAR_MULTIPLE_PAN", "PROPERTY_MULTIPLE_FINANCING", "SHARED_MOBILE", "SHARED_EMAIL", "SHARED_ADDRESS"} <= codes(f2)
    assert f2["score"] == noisy_or([x["weight"] for x in f2["signals"]]) >= 60
    assert f2["band"] == "HIGH" and f2["action"].startswith("Refer")
    ev = next(x for x in f2["signals"] if x["code"] == "SHARED_MOBILE")["evidence"][0]
    assert ev["case_no"] == first["case_no"] and ev["display"].startswith("Mobile 98XXXXXX10")
    with app.state.container.db.session() as s:
        last = s.scalar(select(FraudAssessment).where(FraudAssessment.application_id == uuid.UUID(first["id"])).order_by(FraudAssessment.created_at.desc()).limit(1))
        assert last.trigger == "linked.case_changed" and "SHARED_MOBILE" in {x["code"] for x in last.signals}
    g = f2["graph"]
    root = next(n for n in g["nodes"] if n.get("root"))
    assert root["label"] == second["case_no"] and any(n["type"] == "identifier" and n["kind"] == "MOBILE" for n in g["nodes"])


def test_same_person_reapplying_is_not_a_signal(borrower, staff):
    pan = new_pan()
    case(borrower, pan=pan, email="same.person@example.com", mobile="+91 9111111111")
    again = case(borrower, pan=pan, email="same.person@example.com", mobile="+91 9111111111")
    assert fraud(staff, again)["signals"] == []


def test_same_pan_different_date_of_birth(borrower, staff):
    pan = new_pan()
    case(borrower, pan=pan)
    other = case(borrower, pan=pan, date_of_birth="1984-02-20")
    f = fraud(staff, other)
    assert "PAN_IDENTITY_MISMATCH" in codes(f) and f["band"] == "MEDIUM"


def test_ring_found_through_two_hops(app, borrower, staff):
    a = case(borrower, mobile="+91 9222222222")
    b = case(borrower, mobile="+91 9222222222", email="ring.b@example.com")
    c = case(borrower, email="ring.b@example.com")
    fa = fraud(staff, a)
    ring = next(x for x in fa["signals"] if x["code"] == "RING")
    assert ring["weight"] == FP.RING_PER_PERSON and fa["graph"]["applications"] == 3
    assert "SHARED_EMAIL" not in codes(fa)  # a is linked to c only through b
    labels = {n["label"] for n in fa["graph"]["nodes"] if n["type"] == "application"}
    assert labels == {a["case_no"], b["case_no"], c["case_no"]}


def test_hub_identifier_is_reported_not_followed(app, borrower, staff, monkeypatch):
    monkeypatch.setattr(FP, "HUB_DEGREE", 1)
    cases = [case(borrower, mobile="+91 9333333333") for _ in range(3)]
    f = fraud(staff, cases[0])
    assert "SHARED_MOBILE" not in codes(f) and "RING" not in codes(f)
    assert f["graph"]["hubs"][0]["kind"] == "MOBILE" and f["graph"]["hubs"][0]["applications"] == 2


def test_device_velocity(app, borrower, staff):
    cs = [case(borrower, ua="same-kiosk") for _ in range(3)]  # three different people, one device
    f = fraud(staff, cs[-1])
    dv = next(x for x in f["signals"] if x["code"] == "DEVICE_VELOCITY")
    assert dv["evidence"][0]["people"] == 3


def test_document_tampering_flag_feeds_the_score(app, borrower, staff):
    from app.documents.models import Document, DocumentFlag
    c = case(borrower)
    with app.state.container.db.session() as s:
        d = Document(application_id=uuid.UUID(c["id"]), applicant_id=uuid.UUID(c["aid"]), checklist_code="SALARY_SLIP", detected_type="SALARY_SLIP",
                     status="NEEDS_REVIEW", original_name="slip.pdf", media_type="application/pdf", size=10, upload_sha256="ab" * 32, uploaded_by="t")
        s.add(d)
        s.flush()
        s.add(DocumentFlag(document_id=d.id, code="EDITED_PDF", severity="HIGH", message="Edited with an online PDF editor after it was issued."))
    f = fraud(staff, c)
    assert "DOCUMENT_TAMPERING" in codes(f) and f["score"] == FP.WEIGHTS["DOCUMENT_TAMPERING"] and f["band"] == "MEDIUM"


# ---------------------------------------------------------------- review, alerts, access
def test_borrower_cannot_see_anything(borrower, staff):
    c = case(borrower)
    base = f"/api/v1/applications/{c['id']}/fraud"
    assert borrower.c.get(base, headers=borrower.headers).status_code == 403
    assert borrower.c.post(f"{base}/review", json={"decision": "CLEARED", "note": "nothing to see here"}, headers=borrower.headers).status_code == 403
    assert borrower.c.get("/api/v1/fraud/alerts", headers=borrower.headers).status_code == 403
    assert staff.c.get(f"/api/v1/applications/{uuid.uuid4()}/fraud", headers=staff.headers).status_code == 404


def test_review_clear_reopen_and_confirm_propagates(app, borrower, staff):
    a = case(borrower, mobile="+91 9444444444")
    b = case(borrower, mobile="+91 9444444444")
    url = f"/api/v1/applications/{b['id']}/fraud/review"
    assert staff.c.post(url, json={"decision": "CLEARED", "note": "short"}, headers=staff.headers).status_code == 422
    r = staff.c.post(url, json={"decision": "CLEARED", "note": "Brothers sharing a family phone; verified on call."}, headers=staff.headers)
    assert r.status_code == 200 and r.json()["review_status"] == "CLEARED"
    assert fraud(staff, b)["review_status"] == "CLEARED"
    # a new, stronger signal reopens the cleared case: confirming fraud on a links b to it
    r = staff.c.post(f"/api/v1/applications/{a['id']}/fraud/review", json={"decision": "CONFIRMED", "note": "Forged salary slips confirmed by employer."},
                     headers=staff.headers)
    assert r.status_code == 200 and r.json()["review_status"] == "CONFIRMED"
    fb = fraud(staff, b)
    assert "LINKED_TO_CONFIRMED_FRAUD" in codes(fb) and fb["review_status"] == "REOPENED"
    assert fb["score"] == noisy_or([FP.WEIGHTS["LINKED_TO_CONFIRMED_FRAUD"], FP.WEIGHTS["SHARED_MOBILE"]])
    alerts = staff.c.get("/api/v1/fraud/alerts", headers=staff.headers).json()
    assert alerts[0]["score"] == max(x["score"] for x in alerts)
    assert any(x["case_no"] == b["case_no"] and x["review_status"] == "REOPENED" for x in alerts)
    assert all(x["band"] in ("HIGH", "MEDIUM") for x in alerts)


# ---------------------------------------------------------------- scale
def test_lookup_is_index_bound_at_scale(app, borrower, staff):
    c = case(borrower)
    filler = case(borrower)  # the 100,000 rows hang off another application
    db = app.state.container.db
    from app.core.time import utcnow
    with db.session() as s:
        other = uuid.UUID(filler["id"])
        s.execute(FraudKey.__table__.insert(), [
            {"id": uuid.uuid4(), "application_id": other, "applicant_id": None, "kind": "MOBILE", "key": f"{i:064x}", "person": f"p{i}",
             "identity": None, "display": "Mobile", "created_at": utcnow()} for i in range(100_000)])
    svc = app.state.container.fraud
    svc.assess(uuid.UUID(c["id"]))
    t = time.perf_counter()
    for _ in range(5):
        svc.assess(uuid.UUID(c["id"]))
    assert (time.perf_counter() - t) / 5 < 0.15
