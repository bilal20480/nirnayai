"""Feature 13 — counter-offers: frontier, APR, paths to the full amount, acceptance, decline, expiry."""

import hashlib
import random
import uuid
from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.intake.models import Application, OutboxEvent
from app.intake.precheck import emi, principal_for_emi
from app.offers import engine as OE
from app.offers.models import OfferSet
from app.passport.merkle import canonical
from tests.conftest import Api, fill_complete
from tests.test_rules import facts as rule_facts

L = 1_00_000_00  # ₹1 lakh in paise
R = Decimal("8.55")


def elig(max_emi=71_500_00, ltv=600 * L // 10, mult=660 * L // 10, t_max=264, income=1_10_000_00, obligations=0, foir="65.0"):
    return {"constraints": {"LTV": ltv, "INCOME_MULTIPLE": mult, "PRODUCT_MAX": 1000 * L}, "max_emi": max_emi, "max_tenure_months": t_max,
            "household_income": income, "obligations": obligations, "foir_cap": foir}


# ---------------------------------------------------------------- pure
def test_fees_and_gst():
    assert OE.fees(10 * L) == (5_000_00, 900_00)        # 0.5 % of ₹10 L, plus 18 % GST
    assert OE.fees(1 * L) == (3_000_00, 540_00)         # minimum ₹3,000
    assert OE.fees(50 * L) == (10_000_00, 1_800_00)     # capped at ₹10,000


def test_apr_is_the_irr():
    assert OE.apr(10 * L, emi(10 * L, Decimal("9"), 12), 12) == Decimal("9.00")  # no fees → nominal
    a = 40 * L
    e = emi(a, R, 240)
    fee, gst = OE.fees(a)
    rate = OE.apr(a - fee - gst, e, 240)
    assert rate > R
    i = float(rate) / 1200
    npv = sum(e / (1 + i) ** k for k in range(1, 241)) - (a - fee - gst)
    assert abs(npv) < a * 1e-4


def test_min_tenure_equals_a_linear_scan():
    rnd = random.Random(4)
    for _ in range(60):
        fr = OE.Frontier(elig(max_emi=rnd.randint(10, 150) * 1000_00, ltv=rnd.randint(10, 120) * L, t_max=rnd.randint(60, 360)), R)
        target = rnd.randint(5, 100) * L
        brute = next((t for t in range(OE.MIN_TENURE, fr.t_max + 1) if fr.amount_cap(t) >= target), None)
        assert fr.min_tenure(target) == brute


def test_options_are_within_sanction_affordable_and_unique():
    e = elig()
    opts = OE.options(e, R, 40 * L, 240, 70 * L)
    fr = OE.Frontier(e, R)
    assert opts[0]["code"] == "SANCTIONED" and opts[0]["amount"] == 40 * L and len(opts) <= 7
    assert len({(o["amount"], o["tenure_months"]) for o in opts}) == len(opts)
    assert all(o["amount"] <= 40 * L and o["affordable"] for o in opts)
    by = {o["code"]: o for o in opts}
    assert by["LOWEST_EMI"]["tenure_months"] == 264 and by["LOWEST_EMI"]["emi"] < opts[0]["emi"]
    t = by["LEAST_INTEREST"]["tenure_months"]
    assert fr.affordable(40 * L, t) and not fr.affordable(40 * L, t - 1)
    assert by["LEAST_INTEREST"]["total_interest"] < opts[0]["total_interest"]
    assert by["LOWER_AMOUNT"]["amount"] == 20 * L
    o = opts[0]
    assert o["total_payable"] == o["emi"] * o["tenure_months"] + o["processing_fee"] + o["gst_on_fee"]


def test_paths_when_repayment_capacity_binds():
    e = elig(max_emi=38_500_00, ltv=900 * L // 10, mult=900 * L // 10, income=80_000_00, obligations=8_000_00, foir="55.0")
    p = OE.paths_to(e, R, 45 * L, 180)
    assert p["binding"] == ["INCOME"] and p["possible"]
    by = {x["code"]: x for x in p["paths"]}
    t = by["LONGER_TENURE"]["tenure_months"]
    assert principal_for_emi(38_500_00, R, t) >= 45 * L > principal_for_emi(38_500_00, R, t - 1) and 180 < t <= 264
    extra = by["ADD_CO_APPLICANT"]["extra_monthly_income"]
    assert (Decimal(emi(45 * L, R, 180) + 8_000_00) / (80_000_00 + extra)) <= Decimal("0.5500001")
    assert by["CLOSE_LOANS"]["emi_to_free"] == emi(45 * L, R, 180) - 38_500_00


def test_paths_when_property_value_or_product_binds():
    p = OE.paths_to(elig(ltv=40 * L), R, 50 * L, 240)
    assert "LTV" in p["binding"] and {"code": "OWN_CONTRIBUTION", "title": "Pay more towards the property yourself", "extra_contribution": 10 * L} in p["paths"]
    e = elig()
    e["constraints"]["PRODUCT_MAX"] = 30 * L
    assert OE.paths_to(e, R, 50 * L, 240)["possible"] is False


# ---------------------------------------------------------------- flow
@pytest.fixture
def offered(app, client, borrower, monkeypatch):
    """Approved for less than asked: the rules see a ₹80 L request, eligibility offers ₹50 L."""
    c = app.state.container

    def gather(app_id):
        c.eligibility.assess(app_id)
        c.risk.assess(app_id)
        c.fraud.assess(app_id)
        return rule_facts(loan__amount=80 * 1_00_000)
    monkeypatch.setattr(c.rules, "_gather", gather)
    a = borrower.create()
    fill_complete(borrower, a["id"])
    case = borrower.submit(a["id"]).json()
    uw = Api(client, "priya.uw", "underwriter")
    v = uw.c.get(f"/api/v1/applications/{case['id']}/decision", headers=uw.headers).json()
    assert v["terms"]["counter_offer"] is True, v["terms"]
    r = uw.c.post(f"/api/v1/applications/{case['id']}/decision/approve", headers=uw.headers,
                  json={"evaluation_id": v["evaluation_id"], "note": "Approve at the eligible amount."})
    assert r.status_code == 200, r.text
    for _ in range(3):
        c.relay.run_once()
    return {"id": case["id"], "uw": uw}


def offer(api: Api, c):
    r = api.c.get(f"/api/v1/applications/{c['id']}/offer", headers=api.headers)
    assert r.status_code == 200, r.text
    return r.json()


def post(api: Api, c, path, body):
    return api.c.post(f"/api/v1/applications/{c['id']}/offer/{path}", json=body, headers=api.headers)


def test_issued_after_approval_with_reasons_and_paths(app, borrower, offered):
    with app.state.container.db.session() as s:
        assert s.get(OfferSet, uuid.UUID(offered["id"])) is not None  # created by the event, not by the first read
    o = offer(borrower, offered)
    assert o["status"] == "OPEN" and o["counter_offer"] and o["sanctioned"] < o["requested"] == 80 * L and o["binding_reason"]
    assert o["can_accept"] and o["options"][0]["code"] == "SANCTIONED" and o["paths"]["requested"] == 80 * L
    assert all(float(x["apr"]) > float(x["rate_pa"]) for x in o["options"])  # fees make the APR higher than the rate
    assert offer(offered["uw"], offered)["can_accept"] is False


def test_accept_records_terms_and_emits_event(app, borrower, offered):
    o = offer(borrower, offered)
    choice = next(x for x in o["options"] if x["code"] == "LOWEST_EMI") if any(x["code"] == "LOWEST_EMI" for x in o["options"]) else o["options"][0]
    assert post(borrower, offered, "accept", {"option_id": choice["id"], "declaration_accepted": False}).status_code == 422
    assert post(offered["uw"], offered, "accept", {"option_id": choice["id"], "declaration_accepted": True}).status_code == 403
    assert post(borrower, offered, "accept", {"option_id": "nope", "declaration_accepted": True}).status_code == 404
    r = post(borrower, offered, "accept", {"option_id": choice["id"], "declaration_accepted": True})
    assert r.status_code == 200, r.text
    acc = r.json()["acceptance"]
    assert r.json()["status"] == "ACCEPTED" and acc["terms"]["emi"] == choice["emi"] and acc["terms"]["apr"] == choice["apr"]
    assert acc["terms_sha256"] == hashlib.sha256(canonical(acc["terms"])).hexdigest()
    assert post(borrower, offered, "accept", {"option_id": choice["id"], "declaration_accepted": True}).status_code == 409
    with app.state.container.db.session() as s:
        ev = s.scalar(select(OutboxEvent).where(OutboxEvent.topic == "offer.accepted", OutboxEvent.aggregate_id == offered["id"]))
        assert ev is not None and ev.payload["terms_sha256"] == acc["terms_sha256"]


def test_decline_withdraws_the_application(app, borrower, offered):
    r = post(borrower, offered, "decline", {"reason": "Need the full amount"})
    assert r.status_code == 200 and r.json()["status"] == "DECLINED"
    with app.state.container.db.session() as s:
        assert s.get(Application, uuid.UUID(offered["id"])).status == "WITHDRAWN"
    assert post(borrower, offered, "decline", {}).status_code == 409


def test_review_request_for_the_full_amount(borrower, offered):
    o = offer(borrower, offered)
    path = o["paths"]["paths"][0]["code"]
    r = post(borrower, offered, "review", {"path": path, "note": "My wife can join as co-applicant."})
    assert r.status_code == 200 and r.json()["review_requests"][0]["path"] == path
    assert post(borrower, offered, "review", {"path": path}).status_code == 409
    assert post(borrower, offered, "review", {"path": "MAGIC"}).status_code == 404
    assert offer(offered["uw"], offered)["review_requests"][0]["note"].startswith("My wife")


def test_staff_custom_option_within_sanction(borrower, offered):
    uw = offered["uw"]
    o = offer(uw, offered)
    s_amt = o["sanctioned"] // 100
    assert post(uw, offered, "options", {"amount": str(s_amt + 100000), "tenure_months": 240}).status_code == 422
    assert post(uw, offered, "options", {"amount": str(s_amt), "tenure_months": o["max_tenure_months"] + 12}).status_code == 422
    r = post(uw, offered, "options", {"amount": str(s_amt - 500000), "tenure_months": 216})
    assert r.status_code == 200, r.text
    custom = next(x for x in r.json()["options"] if x["code"] == "CUSTOM")
    assert custom["amount"] == (s_amt - 500000) * 100 and custom["label"] == "Offered by priya.uw"
    assert post(borrower, offered, "options", {"amount": "100000", "tenure_months": 120}).status_code == 403


def test_offer_lapses_after_validity(app, borrower, offered):
    c = app.state.container
    with c.db.session() as s:
        valid_until = s.get(OfferSet, uuid.UUID(offered["id"])).valid_until
    assert c.offers.sweep_expired(now=valid_until - timedelta(minutes=1)) == 0
    assert c.offers.sweep_expired(now=valid_until + timedelta(days=1)) == 1
    o = offer(borrower, offered)
    assert o["status"] == "EXPIRED" and not o["can_accept"]
    with c.db.session() as s:
        assert s.get(Application, uuid.UUID(offered["id"])).status == "EXPIRED"
    assert post(borrower, offered, "accept", {"option_id": o["options"][0]["id"], "declaration_accepted": True}).status_code == 409


def test_access(client, offered):
    other = Api(client, "someone-else")
    assert other.c.get(f"/api/v1/applications/{offered['id']}/offer", headers=other.headers).status_code == 404
