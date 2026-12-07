"""Feature 14 — KFS, schedule, tranche plan, PDF, OTP e-signature, cooling-off, reports."""

import hashlib
import re
import uuid
from datetime import date, timedelta
from decimal import Decimal

import numpy as np
import pytest
from sqlalchemy import select

from app.intake.models import Application
from app.intake.precheck import emi
from app.offers import engine as OE
from app.reports.service import percentile, to_csv
from app.sanction import documents as D
from app.sanction.models import SanctionPackage
from app.sanction.pdf import Pdf
from tests.conftest import Api, fill_complete
from tests.test_rules import facts as rule_facts

L = 1_00_000_00
R = Decimal("8.55")


# ---------------------------------------------------------------- pure
def test_schedule_amortises_to_zero():
    e = emi(45 * L, R, 240)
    s = D.schedule(45 * L, R, 240, e, date(2027, 1, 5))
    assert len(s) == 240 and s[-1]["closing"] == 0 and sum(x["principal"] for x in s) == 45 * L
    assert all(x["emi"] == e for x in s[:-1]) and abs(s[-1]["emi"] - e) < 240  # last instalment absorbs rounding
    assert all(a["interest"] >= b["interest"] for a, b in zip(s, s[1:]))
    assert s[0]["due"] == "2027-01-05" and s[1]["due"] == "2027-02-05" and s[12]["due"] == "2028-01-05"
    assert D._add_months(date(2027, 1, 31), 1) == date(2027, 2, 28) and D._add_months(date(2028, 1, 31), 1) == date(2028, 2, 29)


def test_tranches_never_exceed_construction_progress():
    t = D.tranches(45 * L, 45, "UNDER_CONSTRUCTION")
    assert [x["stage_pct"] for x in t] == [45, 60, 75, 90, 100] and sum(x["amount"] for x in t) == 45 * L
    cum = 0
    for x in t:
        cum += x["amount"]
        assert cum <= 45 * L * x["stage_pct"] / 100 + 1
    assert D.tranches(45 * L, 72, "UNDER_CONSTRUCTION")[0]["stage_pct"] == 72
    ready = D.tranches(45 * L, None, "READY")
    assert len(ready) == 1 and ready[0]["amount"] == 45 * L


def _ctx(**kw):
    e = emi(45 * L, R, 240)
    return {"case_no": "NIR-T", "borrowers": [{"name": "Rahul Sharma", "role": "PRIMARY"}], "property": "Unit 1203, Green Meadows, Pune",
            "terms": {"amount": 45 * L, "tenure_months": 240, "rate_pa": "8.55", "emi": e}, "conditions": ["Stage-linked disbursal"],
            "authority": "CREDIT_MANAGER", "stage_pct": 45, "occupancy": "UNDER_CONSTRUCTION", "emi_day": 5, **kw}


def test_kfs_figures_are_consistent():
    doc = D.build(_ctx(), date(2026, 12, 7))
    a = doc["kfs"]["part_a"]
    fee, gst = OE.fees(45 * L)
    assert a["net_disbursed"] == 45 * L - fee - gst and a["fees_to_lender"][0]["amount"] == fee
    assert a["total_interest"] == sum(x["interest"] for x in doc["kfs"]["annex_c_schedule"])
    assert a["total_payable"] == a["total_interest"] + 45 * L + fee + gst
    assert a["apr"] == str(OE.apr(a["net_disbursed"], a["emi"], 240))  # same APR as the offer (Feature 13)
    assert Decimal(a["interest"]["benchmark_rate"]) + Decimal(a["interest"]["spread"]) == Decimal(a["interest"]["effective_rate"])
    assert any(c["item"].startswith("Foreclosure") and c["amount"] == 0 for c in a["contingent_charges"])
    assert doc["letter"]["valid_until"] == "2027-01-06" and doc["letter"]["conditions_precedent"] == ["Stage-linked disbursal"]


def test_pdf_is_valid_and_deterministic():
    doc = D.build(_ctx(), date(2026, 12, 7))
    b = D.pdf(doc)
    assert b.startswith(b"%PDF-1.4") and b.rstrip().endswith(b"%%EOF") and D.pdf(doc) == b
    xref = int(re.search(rb"startxref\n(\d+)", b).group(1))
    table = b[xref:].split(b"\n")
    n = int(table[1].split()[1])
    for i in range(1, n):
        off = int(table[2 + i][:10])
        assert b[off:].startswith(f"{i} 0 obj".encode())  # every xref entry points at its object
    assert b"Rs. 45,00,000.00" in b and "₹".encode() not in b
    assert b.count(b"/Type /Page ") >= 5  # 240-row schedule spills over several pages


def test_pdf_escapes_text():
    p = Pdf("t")
    p.text("a (b) \\ c")
    assert b"a \\(b\\) \\\\ c" in p.bytes()


def test_percentile_and_csv():
    vals = sorted([3.0, 1.0, 4.0, 1.5, 9.0, 2.6, 5.3])
    for q in (0.0, 0.5, 0.9, 1.0):
        assert percentile(vals, q) == pytest.approx(float(np.percentile(vals, q * 100)), abs=0.01)
    assert percentile([], 0.5) is None
    out = to_csv([{"case_no": "A", "amount": "1.00", "x": None}])
    assert out.startswith("﻿case_no,amount,x\r\nA,1.00,\r\n")


# ---------------------------------------------------------------- flow
@pytest.fixture
def accepted(app, client, borrower, monkeypatch):
    c = app.state.container

    def gather(app_id):
        c.eligibility.assess(app_id)
        c.risk.assess(app_id)
        c.fraud.assess(app_id)
        return rule_facts(loan__amount=20 * 1_00_000)
    monkeypatch.setattr(c.rules, "_gather", gather)
    a = borrower.create()
    fill_complete(borrower, a["id"])
    case = borrower.submit(a["id"]).json()
    uw = Api(client, "priya.uw", "underwriter")
    v = uw.c.get(f"/api/v1/applications/{case['id']}/decision", headers=uw.headers).json()
    assert uw.c.post(f"/api/v1/applications/{case['id']}/decision/approve", headers=uw.headers,
                     json={"evaluation_id": v["evaluation_id"], "note": "Approve for the sanction test."}).status_code == 200
    for _ in range(3):
        c.relay.run_once()
    o = borrower.c.get(f"/api/v1/applications/{case['id']}/offer", headers=borrower.headers).json()
    r = borrower.c.post(f"/api/v1/applications/{case['id']}/offer/accept", headers=borrower.headers,
                        json={"option_id": o["options"][0]["id"], "declaration_accepted": True})
    assert r.status_code == 200, r.text
    for _ in range(2):
        c.relay.run_once()
    return {"id": case["id"], "case_no": case["case_no"], "uw": uw, "terms": r.json()["acceptance"]["terms"]}


def get(api: Api, c, path=""):
    return api.c.get(f"/api/v1/applications/{c['id']}/sanction{path}", headers=api.headers)


def post(api: Api, c, path, body=None):
    return api.c.post(f"/api/v1/applications/{c['id']}/sanction/{path}", json=body or {}, headers=api.headers)


def code_for(api: Api, c) -> str:
    return api.c.get(f"/api/v1/dev/sanction-otp/{c['id']}").json()["code"]


def test_issued_after_acceptance_with_the_accepted_terms(app, borrower, accepted):
    with app.state.container.db.session() as s:
        assert s.get(SanctionPackage, uuid.UUID(accepted["id"])) is not None  # by the event
    v = get(borrower, accepted).json()
    a = v["document"]["kfs"]["part_a"]
    t = accepted["terms"]
    assert v["status"] == "ISSUED" and v["can_sign"] and a["loan_amount"] == t["amount"] and a["emi"] == t["emi"] and a["apr"] == t["apr"]
    r = get(borrower, accepted, "/pdf")
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf" and hashlib.sha256(r.content).hexdigest() == v["pdf_sha256"]
    assert get(accepted["uw"], accepted).json()["can_sign"] is False


def test_sign_with_otp_moves_to_sanctioned(app, borrower, accepted):
    assert post(borrower, accepted, "sign", {"code": "123456", "consent": False}).status_code == 422
    assert post(accepted["uw"], accepted, "code").status_code == 403
    r = post(borrower, accepted, "code")
    assert r.status_code == 200 and r.json()["sent_to"].startswith("98")
    code = code_for(borrower, accepted)
    wrong = "000000" if code != "000000" else "111111"
    assert post(borrower, accepted, "sign", {"code": wrong, "consent": True}).status_code == 422
    r = post(borrower, accepted, "sign", {"code": code, "consent": True})
    assert r.status_code == 200, r.text
    v = r.json()
    assert v["status"] == "SIGNED" and v["application_status"] == "SANCTIONED" and v["can_exit"]
    assert v["signature"]["pdf_sha256"] == v["pdf_sha256"] and v["signature"]["method"] == "OTP" and v["signature"]["mobile"].startswith("98")
    assert post(borrower, accepted, "sign", {"code": code, "consent": True}).status_code == 409
    assert get(accepted["uw"], accepted, "/verify").json()["valid"] is True


def test_cooling_off_exit_and_its_deadline(app, borrower, accepted):
    post(borrower, accepted, "code")
    post(borrower, accepted, "sign", {"code": code_for(borrower, accepted), "consent": True})
    c = app.state.container
    with c.db.session() as s:
        pkg = s.get(SanctionPackage, uuid.UUID(accepted["id"]))
        assert timedelta(days=3) - (pkg.cooling_off_until - pkg.signed_at) < timedelta(seconds=1)
        pkg.cooling_off_until = pkg.signed_at - timedelta(seconds=1)  # period over
    assert post(borrower, accepted, "exit", {}).status_code == 409
    with c.db.session() as s:
        s.get(SanctionPackage, uuid.UUID(accepted["id"])).cooling_off_until += timedelta(days=3)
    r = post(borrower, accepted, "exit", {"reason": "Changed my mind"})
    assert r.status_code == 200 and r.json()["status"] == "EXITED"
    with c.db.session() as s:
        assert s.get(Application, uuid.UUID(accepted["id"])).status == "WITHDRAWN"


def test_tampered_pdf_cannot_be_signed(app, borrower, accepted):
    with app.state.container.db.session() as s:
        pkg = s.get(SanctionPackage, uuid.UUID(accepted["id"]))
        pkg.pdf = pkg.pdf.replace(b"Rs. ", b"Rs.  ", 1)
    assert get(accepted["uw"], accepted, "/verify").json()["valid"] is False
    post(borrower, accepted, "code")
    r = post(borrower, accepted, "sign", {"code": code_for(borrower, accepted), "consent": True})
    assert r.status_code == 409 and "integrity" in r.json()["detail"]


def test_reports(app, client, borrower, accepted):
    uw = accepted["uw"]
    today = date.today().isoformat()
    params = f"date_from={(date.today() - timedelta(days=2)).isoformat()}&date_to={(date.today() + timedelta(days=1)).isoformat()}"
    reg = uw.c.get(f"/api/v1/reports/sanction-register?{params}", headers=uw.headers).json()
    assert reg["count"] == 1 and reg["rows"][0]["case_no"] == accepted["case_no"] and reg["rows"][0]["apr"] == accepted["terms"]["apr"]
    mis = uw.c.get(f"/api/v1/reports/decision-mis?{params}", headers=uw.headers).json()
    assert mis["by_outcome"] == {"APPROVED": 1} and mis["count"] == 1 and {r["metric"] for r in mis["rows"]} >= {"tat_hours_median", "approval_rate_pct"}
    csv_r = uw.c.get(f"/api/v1/reports/sanction-register?{params}&format=csv", headers=uw.headers)
    assert csv_r.headers["content-type"].startswith("text/csv") and csv_r.text.lstrip("﻿").startswith("case_no,borrower,product,amount")
    assert uw.c.get(f"/api/v1/reports/fraud-register?{params}", headers=uw.headers).json()["count"] == 0
    assert uw.c.get(f"/api/v1/reports/decision-mis?date_from={today}&date_to=2020-01-01", headers=uw.headers).status_code == 422
    assert uw.c.get(f"/api/v1/reports/nope?{params}", headers=uw.headers).status_code == 422
    assert borrower.c.get(f"/api/v1/reports/decision-mis?{params}", headers=borrower.headers).status_code == 403
