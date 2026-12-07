"""Feature 3 — KYC and identity verification."""

import io
import random
import sqlite3
from datetime import timedelta
from pathlib import Path

import pytest
from PIL import Image, PngImagePlugin
from sqlalchemy import select, update

from app.core.time import utcnow
from app.kyc import liveness as LV
from app.kyc.face import Face, FaceEngine
from app.kyc.models import KycCheck, OtpChallenge
from app.kyc.screening import Entry, NameIndex, normalise, parse_un_xml
from tests.conftest import Api, fill_complete

FACES = Path(__file__).parent / "fixtures" / "faces"


# ---------------------------------------------------------------- test face engine
class PoseTaggedFaces(FaceEngine):
    """Real detection + real embeddings. Test frames may carry a PNG text tag 'pose' that
    sets the landmarks' yaw/pitch (we have no head-turn photos of public-domain subjects).
    Pose estimation itself is unit-tested below with synthetic landmarks."""

    def analyse(self, image_bytes: bytes, max_side: int = 640) -> Face:
        face = super().analyse(image_bytes, max_side)
        pose = Image.open(io.BytesIO(image_bytes)).info.get("pose")
        if pose:
            lm = face.landmarks.copy()
            eye = float(abs(lm[1][0] - lm[0][0]))
            dx, dy = {"LEFT": (0.35, 0), "RIGHT": (-0.35, 0), "UP": (0, -0.25), "DOWN": (0, 0.3), "CENTER": (0, 0)}[pose]
            lm[2][0] += dx * eye
            lm[2][1] += dy * float(abs(((lm[3][1] + lm[4][1]) / 2) - ((lm[0][1] + lm[1][1]) / 2)))
            face = Face(face.box, face.score, lm, face.feature, face.image_size)
        return face


def frame(name: str, pose: str | None = None) -> bytes:
    img = Image.open(FACES / f"{name}.jpg").convert("RGB")
    buf = io.BytesIO()
    info = PngImagePlugin.PngInfo()
    if pose:
        info.add_text("pose", pose)
    img.save(buf, "PNG", pnginfo=info)
    return buf.getvalue()


@pytest.fixture
def app(settings):
    from app.container import build
    from app.main import create_app
    from tests.conftest import shared_ocr
    return create_app(settings, container=build(settings, ocr=shared_ocr(), faces=PoseTaggedFaces()))


@pytest.fixture
def case(borrower: Api):
    a = borrower.create()
    fill_complete(borrower, a["id"])
    app = borrower.submit(a["id"]).json()
    return {"id": app["id"], "aid": app["applicants"][0]["id"]}


def post(api: Api, path: str, json=None):
    return api.c.post(f"/api/v1{path}", json=json, headers=api.headers)


def otp(api: Api, purpose: str, aid: str) -> str:
    r = api.c.get(f"/api/v1/dev/otp/{purpose}/{aid}")
    assert r.status_code == 200, r.text
    return r.json()["code"]


def verify_mobile(api, aid):
    assert post(api, f"/applicants/{aid}/kyc/mobile/otp").status_code == 200
    r = post(api, f"/applicants/{aid}/kyc/mobile/verify", {"code": otp(api, "mobile", aid)})
    assert r.status_code == 200, r.text
    return r.json()


def do_liveness(api, aid, names=("obama_b",) * 3):
    start = post(api, f"/applicants/{aid}/kyc/liveness/start").json()
    files = [("frames", (f"f{i}.png", frame(n, pose), "image/png")) for i, (n, pose) in enumerate(zip(names, start["sequence"]))]
    return api.c.post(f"/api/v1/applicants/{aid}/kyc/liveness/complete", data={"nonce": start["nonce"]}, files=files, headers=api.headers)


# ---------------------------------------------------------------- OTP
def test_mobile_otp_flow_and_limits(app, borrower, case):
    aid = case["aid"]
    r = post(borrower, f"/applicants/{aid}/kyc/mobile/otp")
    assert r.status_code == 200 and r.json()["sent_to"] == "98XXXXXX10"
    assert post(borrower, f"/applicants/{aid}/kyc/mobile/otp").status_code == 429  # 30 s cooldown
    bad = post(borrower, f"/applicants/{aid}/kyc/mobile/verify", {"code": "000000" if otp(borrower, "mobile", aid) != "000000" else "111111"})
    assert bad.status_code == 422 and "4 attempt" in bad.json()["detail"]
    ok = post(borrower, f"/applicants/{aid}/kyc/mobile/verify", {"code": otp(borrower, "mobile", aid)})
    assert ok.status_code == 200 and ok.json()["steps"]["mobile"] == "DONE"
    assert post(borrower, f"/applicants/{aid}/kyc/mobile/verify", {"code": otp(borrower, "mobile", aid)}).status_code == 409  # single use


def test_otp_attempt_limit_and_expiry(app, borrower, case):
    aid = case["aid"]
    post(borrower, f"/applicants/{aid}/kyc/mobile/otp")
    code = otp(borrower, "mobile", aid)
    wrong = "123456" if code != "123456" else "654321"
    for _ in range(5):
        post(borrower, f"/applicants/{aid}/kyc/mobile/verify", {"code": wrong})
    assert post(borrower, f"/applicants/{aid}/kyc/mobile/verify", {"code": code}).status_code in (409, 429)
    with app.state.db.session() as s:  # expire the cooldown and issue a new code, then expire it
        s.execute(update(OtpChallenge).values(created_at=utcnow() - timedelta(minutes=10)))
    post(borrower, f"/applicants/{aid}/kyc/mobile/otp")
    code = otp(borrower, "mobile", aid)
    with app.state.db.session() as s:
        s.execute(update(OtpChallenge).where(OtpChallenge.consumed_at.is_(None)).values(expires_at=utcnow() - timedelta(seconds=1)))
    r = post(borrower, f"/applicants/{aid}/kyc/mobile/verify", {"code": code})
    assert r.status_code == 409 and "expired" in r.json()["detail"]


def test_otp_never_stored_in_clear(app, borrower, case, settings):
    post(borrower, f"/applicants/{case['aid']}/kyc/mobile/otp")
    code = otp(borrower, "mobile", case["aid"])
    con = sqlite3.connect(settings.database_url.removeprefix("sqlite:///"))
    rows = con.execute("select code_hmac, subject_hmac from otp_challenges").fetchall()
    con.close()
    assert rows and all(code not in r[0] and "9876543210" not in r[1] for r in rows)


# ---------------------------------------------------------------- PAN
def test_pan_verified_and_cached(app, borrower, case):
    provider = app.state.container.kyc.p.pan
    before = provider.calls
    r = post(borrower, f"/applicants/{case['aid']}/kyc/pan")
    assert r.status_code == 200 and r.json()["steps"]["pan"] == "DONE"
    post(borrower, f"/applicants/{case['aid']}/kyc/pan")
    assert provider.calls == before + 1  # second check served from the 30-day cache
    with app.state.db.session() as s:
        cached = [c.cached for c in s.scalars(select(KycCheck).where(KycCheck.check_type == "PAN"))]
    assert cached == [False, True]


def test_inoperative_pan_fails(app, client, case):
    api = Api(client, "anita")
    a = api.create()
    fill_complete(api, a["id"], pan="BQXPD5678M")
    app_ = api.submit(a["id"]).json()
    aid = app_["applicants"][0]["id"]
    r = post(api, f"/applicants/{aid}/kyc/pan").json()
    assert r["status"] == "FAILED" and any(x["code"] == "PAN_INOPERATIVE" for x in r["reasons"])


def test_pan_not_found_fails(app, client):
    api = Api(client, "nobody")
    a = api.create()
    fill_complete(api, a["id"], pan="ZZZPQ9999Q")
    aid = api.submit(a["id"]).json()["applicants"][0]["id"]
    assert post(api, f"/applicants/{aid}/kyc/pan").json()["status"] == "FAILED"


def test_circuit_breaker_opens(app, borrower, case):
    k = app.state.container.kyc
    k.p.pan.fail = lambda: True
    for _ in range(2):
        r = post(borrower, f"/applicants/{case['aid']}/kyc/pan")
        assert r.status_code == 503
    assert not k.p.breakers["pan"].allow()
    k.p.pan.fail = None
    k.p.breakers["pan"].opened_at -= 120  # cooldown elapsed: half-open lets a call through
    assert post(borrower, f"/applicants/{case['aid']}/kyc/pan").status_code == 200


def test_kyc_needs_consent(app, borrower, case):
    post(borrower, f"/applications/{case['id']}/consents", {"applicant_id": case["aid"], "purpose": "KYC_VERIFICATION",
                                                              "granted": False, "notice_version": "2026-12-v1"})
    r = post(borrower, f"/applicants/{case['aid']}/kyc/pan")
    assert r.status_code == 403 and r.json()["consent"] == "KYC_VERIFICATION"


# ---------------------------------------------------------------- e-KYC, DigiLocker, CKYC
def test_aadhaar_ekyc(app, borrower, case):
    r = post(borrower, f"/applicants/{case['aid']}/kyc/aadhaar/otp", {})
    assert r.status_code == 200 and r.json()["sent_to"] == "98XXXXXX10"
    r = post(borrower, f"/applicants/{case['aid']}/kyc/aadhaar/verify", {"code": otp(borrower, "aadhaar", case["aid"])})
    assert r.status_code == 200 and r.json()["method"] == "AADHAAR_EKYC" and r.json()["steps"]["identity"] == "DONE"


def test_digilocker_requires_its_own_consent(app, borrower, case):
    assert post(borrower, f"/applicants/{case['aid']}/kyc/digilocker").status_code == 403
    post(borrower, f"/applications/{case['id']}/consents", {"applicant_id": case["aid"], "purpose": "DIGILOCKER",
                                                              "granted": True, "notice_version": "2026-12-v1"})
    r = post(borrower, f"/applicants/{case['aid']}/kyc/digilocker")
    assert r.status_code == 200 and r.json()["method"] == "DIGILOCKER"


def test_ckyc_search_masked_then_download(app, borrower, staff, case):
    r = post(borrower, f"/applicants/{case['aid']}/kyc/ckyc/search").json()
    assert r["found"] and r["ckyc_masked"] == "XXXXXXXXXX8901"
    r = post(borrower, f"/applicants/{case['aid']}/kyc/ckyc/verify", {"code": otp(borrower, "ckyc", case["aid"])})
    assert r.status_code == 200 and r.json()["method"] == "CKYC"
    detail = staff.c.get(f"/api/v1/applicants/{case['aid']}/kyc", headers=staff.headers).json()
    assert detail["sources"]["CKYC"]["ckyc_masked"] == "XXXXXXXXXX8901"
    assert "30012345678901" not in str(detail)


# ---------------------------------------------------------------- face + liveness
def test_full_kyc_verified(app, borrower, staff, case):
    aid = case["aid"]
    verify_mobile(borrower, aid)
    post(borrower, f"/applicants/{aid}/kyc/pan")
    post(borrower, f"/applicants/{aid}/kyc/aadhaar/otp", {})
    post(borrower, f"/applicants/{aid}/kyc/aadhaar/verify", {"code": otp(borrower, "aadhaar", aid)})
    r = do_liveness(borrower, aid)  # sim registry photo for this persona = obama_a; selfies = obama_b
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["liveness"]["passed"] is True and body["status"] == "VERIFIED", body["reasons"]
    assert body["face_score"] is None  # borrowers do not see raw scores
    st = staff.c.get(f"/api/v1/applicants/{aid}/kyc", headers=staff.headers).json()
    assert st["face_score"] >= 0.45 and st["risk_category"] == "LOW" and st["rekyc_due_on"]
    ov = borrower.c.get(f"/api/v1/applications/{case['id']}/kyc", headers=borrower.headers).json()
    assert ov["verified"] == 1 and ov["complete"]


def test_selfie_of_someone_else_goes_to_review(app, borrower, staff, case):
    aid = case["aid"]
    verify_mobile(borrower, aid)
    post(borrower, f"/applicants/{aid}/kyc/pan")
    post(borrower, f"/applicants/{aid}/kyc/aadhaar/otp", {})
    post(borrower, f"/applicants/{aid}/kyc/aadhaar/verify", {"code": otp(borrower, "aadhaar", aid)})
    body = do_liveness(borrower, aid, ("biden_a", "biden_b", "biden_a")).json()
    assert body["status"] == "NEEDS_REVIEW"
    st = staff.c.get(f"/api/v1/applicants/{aid}/kyc", headers=staff.headers).json()
    assert st["face_score"] < 0.363 and any(x["code"] == "FACE_NO_MATCH" for x in st["reasons"])
    assert not any(x["code"] == "FACE_NO_MATCH" for x in body["reasons"])  # staff-only reason
    r = post(staff, f"/applicants/{aid}/kyc/review", {"decision": "REJECT", "note": "Selfie is a different person"})
    assert r.json()["status"] == "REJECTED"


def test_liveness_rejects_static_photo_and_mixed_people(app, borrower, case):
    aid = case["aid"]
    start = post(borrower, f"/applicants/{aid}/kyc/liveness/start").json()
    files = [("frames", (f"f{i}.png", frame("obama_b"), "image/png")) for i in range(3)]  # same frontal photo 3 times
    r = borrower.c.post(f"/api/v1/applicants/{aid}/kyc/liveness/complete", data={"nonce": start["nonce"]}, files=files, headers=borrower.headers)
    live = r.json()["liveness"]
    assert not live["passed"] and any("did not move" in x for x in live["reasons"])
    again = borrower.c.post(f"/api/v1/applicants/{aid}/kyc/liveness/complete", data={"nonce": start["nonce"]}, files=files, headers=borrower.headers)
    assert again.status_code == 409  # nonce is single-use
    body = do_liveness(borrower, aid, ("obama_b", "harris_a", "obama_b")).json()
    assert any("same person" in x for x in body["liveness"]["reasons"])


def test_no_face_photo(app, borrower, case):
    start = post(borrower, f"/applicants/{case['aid']}/kyc/liveness/start").json()
    blank = io.BytesIO()
    Image.new("RGB", (640, 480), "grey").save(blank, "PNG")
    files = [("frames", (f"f{i}.png", blank.getvalue(), "image/png")) for i in range(3)]
    r = borrower.c.post(f"/api/v1/applicants/{case['aid']}/kyc/liveness/complete", data={"nonce": start["nonce"]}, files=files, headers=borrower.headers)
    assert "No face" in r.json()["liveness"]["reasons"][0]


def _face(yaw_dx=0.0, pitch=0.55):
    import numpy as np
    lm = np.array([[100, 100], [160, 100], [130 + 60 * yaw_dx, 100 + 60 * pitch], [110, 160], [150, 160]], float)
    return Face((0, 0, 200, 200), 0.99, lm, np.zeros((1, 128), np.float32), (300, 300))


@pytest.mark.parametrize("dx,pitch,expected", [(0, 0.55, "CENTER"), (0.35, 0.55, "LEFT"), (-0.35, 0.55, "RIGHT"),
                                                (0, 0.25, "UP"), (0, 0.9, "DOWN")])
def test_pose_classification(dx, pitch, expected):
    assert LV.pose_of(_face(dx, pitch)) == expected


def test_challenge_is_random_and_starts_frontal():
    seqs = {tuple(LV.new_challenge(random.Random(i))[1]) for i in range(50)}
    assert len(seqs) > 6 and all(s[0] == "CENTER" and s[1] != s[2] for s in seqs)


# ---------------------------------------------------------------- screening
UN_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<CONSOLIDATED_LIST><INDIVIDUALS>
 <INDIVIDUAL><DATAID>1</DATAID><FIRST_NAME>ABDUL</FIRST_NAME><SECOND_NAME>KARIM</SECOND_NAME><THIRD_NAME>QURESHI</THIRD_NAME>
  <REFERENCE_NUMBER>QDi.999</REFERENCE_NUMBER><NATIONALITY><VALUE>Testland</VALUE></NATIONALITY>
  <INDIVIDUAL_ALIAS><QUALITY>Good</QUALITY><ALIAS_NAME>Abdel Kareem Qureshy</ALIAS_NAME></INDIVIDUAL_ALIAS>
  <INDIVIDUAL_DATE_OF_BIRTH><TYPE_OF_DATE>EXACT</TYPE_OF_DATE><DATE>1971-03-04</DATE></INDIVIDUAL_DATE_OF_BIRTH></INDIVIDUAL>
 <INDIVIDUAL><DATAID>2</DATAID><FIRST_NAME>RAHUL</FIRST_NAME><SECOND_NAME>SHARMA</SECOND_NAME><REFERENCE_NUMBER>QDi.777</REFERENCE_NUMBER>
  <INDIVIDUAL_DATE_OF_BIRTH><TYPE_OF_DATE>EXACT</TYPE_OF_DATE><DATE>1962-07-01</DATE></INDIVIDUAL_DATE_OF_BIRTH></INDIVIDUAL>
</INDIVIDUALS><ENTITIES><ENTITY><DATAID>3</DATAID><FIRST_NAME>TEST FRONT ORGANISATION</FIRST_NAME><REFERENCE_NUMBER>QDe.1</REFERENCE_NUMBER>
 <ENTITY_ALIAS><ALIAS_NAME>TFO</ALIAS_NAME></ENTITY_ALIAS></ENTITY></ENTITIES></CONSOLIDATED_LIST>"""


def test_parse_un_xml_and_variants():
    entries = parse_un_xml(UN_XML)
    assert {e.ref for e in entries} == {"QDi.999", "QDi.777", "QDe.1"}
    idx = NameIndex(entries)
    for q in ("Abdul Karim Qureshi", "QURESHI ABDUL KARIM", "Abdel Kareem Qureshy", "Mr. Abdul-Karim Qureshi"):
        top = idx.search(q, "1971-03-04")[0]
        assert top["ref"] == "QDi.999" and top["potential"] and top["dob"] == "SAME", q
    namesake = idx.search("Rahul Sharma", "1990-05-15")[0]
    assert namesake["ref"] == "QDi.777" and namesake["dob"] == "DIFFERENT" and not namesake["potential"]


def test_xml_bombs_are_refused():
    bomb = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;&a;&a;">]><CONSOLIDATED_LIST>&b;</CONSOLIDATED_LIST>'
    with pytest.raises(Exception):
        parse_un_xml(bomb)


def test_blocked_search_equals_brute_force():
    rng = random.Random(5)
    toks = "rahul amit priya anita suresh muhammad abd imran sanjay vikram sharma khan qureshi patel desai singh gupta reddy".split()
    entries = [Entry(str(i), "T", "INDIVIDUAL", [" ".join(rng.sample(toks, 3))], [], None) for i in range(3000)]
    idx = NameIndex(entries)
    from rapidfuzz import fuzz
    for _ in range(40):
        q = " ".join(rng.sample(toks, 3))
        fast = {c["ref"] for c in idx.search(q, None, limit=10_000) if c["score"] >= 90}
        brute = {e.ref for e in idx.entries if max(fuzz.token_sort_ratio(normalise(q), n) for n in e.norms) >= 90}
        assert brute <= fast


def test_list_update_flags_existing_customer_and_freezes_on_confirm(app, borrower, staff, case):
    aid = case["aid"]
    post(borrower, f"/applicants/{aid}/kyc/pan")  # clear screening on onboarding
    assert borrower.c.get(f"/api/v1/applicants/{aid}/kyc", headers=borrower.headers).json()["steps"]["screening"] == "DONE"
    csv = b"ref,type,name,aliases,birth,nationality\nMHA-42,INDIVIDUAL,Rahul Sharma,R. Sharma,1990-05-15,Indian\n"
    r = staff.c.post("/api/v1/admin/watchlists/MHA/import?format=csv", content=csv, headers=staff.headers)
    assert r.status_code == 200 and r.json()["existing_customers_flagged"] == 1
    st = staff.c.get(f"/api/v1/applicants/{aid}/kyc", headers=staff.headers).json()
    assert st["status"] == "NEEDS_REVIEW" and st["screening"]["decision"] == "POTENTIAL" and st["screening"]["candidates"][0]["ref"] == "MHA-42"
    assert post(staff, f"/applicants/{aid}/kyc/review", {"decision": "APPROVE", "note": "looks fine"}).status_code == 409
    assert post(borrower, f"/applicants/{aid}/kyc/screening-decision", {"decision": "FALSE_POSITIVE", "note": "not allowed for borrowers"}).status_code == 403
    r = post(staff, f"/applicants/{aid}/kyc/screening-decision", {"decision": "CONFIRMED", "note": "DOB, name and nationality match MHA-42"})
    assert r.json()["status"] == "REJECTED"
    app_ = staff.get(case["id"])
    assert app_["status"] == "ON_HOLD"


def test_false_positive_clears_and_raises_risk(app, borrower, staff, case):
    aid = case["aid"]
    csv = b"ref,type,name,aliases,birth,nationality\nMHA-43,INDIVIDUAL,Rahul Sharma,,1990,Indian\n"
    staff.c.post("/api/v1/admin/watchlists/MHA/import?format=csv", content=csv, headers=staff.headers)
    r = post(staff, f"/applicants/{aid}/kyc/screening-decision", {"decision": "FALSE_POSITIVE", "note": "Different father's name and address"})
    assert r.status_code == 200 and r.json()["steps"]["screening"] == "DONE"
    post(borrower, f"/applicants/{aid}/kyc/screen")  # re-screening the same match stays cleared
    st = staff.c.get(f"/api/v1/applicants/{aid}/kyc", headers=staff.headers).json()
    assert st["steps"]["screening"] == "DONE" and st["risk_category"] == "HIGH"
