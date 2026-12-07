"""Feature 6: property valuation, technical and legal checks."""

import math
import random
import time
import uuid
from datetime import date

import pytest
from sqlalchemy import select

from app.core.db import Base, Database
from app.core.time import today_ist
from app.property import avm as A
from app.property import geo
from app.property import policy as PP
from app.property import seed as S
from app.property.models import MarketTransaction, PropertyValuation
from app.property.service import floor_from_unit, required_reports
from tests.conftest import PROPERTY_ADDRESS, Api, fill_complete

R = 100
L = 1_00_000 * R  # Rs 1 lakh in paise
TODAY = date(2026, 12, 7)
GREEN_MEADOWS = {"identified": True, "transaction_type": "BUILDER_PURCHASE", "property_type": "APARTMENT", "value": "8000000",
                 "stamp_duty_and_registration": "560000", "address": PROPERTY_ADDRESS, "project_name": "Green Meadows",
                 "builder_name": "Kolte Patil", "occupancy": "UNDER_CONSTRUCTION"}


# ---------------------------------------------------------------- market fixture (pure, in-memory)
@pytest.fixture(scope="module")
def market():
    db = Database("sqlite:///:memory:")
    import app.intake.models  # noqa: F401
    import app.property.models  # noqa: F401
    Base.metadata.create_all(db.engine)
    with db.session() as s:
        S.seed(s, TODAY, per_locality=400)
    return db


# ---------------------------------------------------------------- geo
def test_geohash_known_vector_and_cells():
    assert geo.encode(57.64911, 10.40744, 11) == "u4pruydqqvj"
    gh = geo.encode(18.559, 73.7868, 6)
    lat_lo, lat_hi, lon_lo, lon_hi = geo.bounds(gh)
    assert lat_lo <= 18.559 <= lat_hi and lon_lo <= 73.7868 <= lon_hi
    cells = geo.neighbours(gh)
    assert len(cells) == 9 and gh in cells and all(len(c) == 6 for c in cells)
    assert 500 < geo.cell_size_m(6) < 700
    # Pune to Mumbai is about 120 km
    assert 115_000 < geo.haversine_m(18.5204, 73.8567, 19.0760, 72.8777) < 125_000


def test_knn_equals_brute_force(market):
    rnd = random.Random(3)
    with market.session() as s:
        everything = s.execute(select(MarketTransaction.id, MarketTransaction.lat, MarketTransaction.lon, MarketTransaction.segment,
                                      MarketTransaction.sale_date)).all()
        for _ in range(12):
            loc = rnd.choice(S.LOCALITIES)
            subj = A.Subject(loc[4] + rnd.uniform(-0.01, 0.01), loc[5] + rnd.uniform(-0.01, 0.01), loc[1], "APARTMENT", 1000, 5, 2, TODAY)
            got = [str(r[0]) for _, r in A.candidates(s, subj)]
            cutoff = S.month_add(TODAY.replace(day=1), -PP.MAX_COMPARABLE_AGE_MONTHS)
            brute = sorted(((geo.haversine_m(subj.lat, subj.lon, la, lo), str(i)) for i, la, lo, seg, d in everything
                            if seg == "APARTMENT" and cutoff <= d <= TODAY))
            brute = [i for dist, i in brute if dist <= PP.MAX_COMPARABLE_DISTANCE_M][:PP.K_COMPARABLES]
            assert got == brute


# ---------------------------------------------------------------- AVM
@pytest.mark.parametrize("pin,area,floor,age", [("411045", 1000, 12, 0), ("411038", 750, 3, 10), ("400076", 1400, 20, 5), ("560066", 1200, 0, 15)])
def test_avm_recovers_true_value(market, pin, area, floor, age):
    loc = next(x for x in S.LOCALITIES if x[0] == pin)
    with market.session() as s:
        r = A.estimate(s, A.Subject(loc[4], loc[5], loc[1], "APARTMENT", area, floor, age, TODAY))
    truth = S.true_rate(loc[6], "APARTMENT", area, age, floor, 1.0) * area * 100
    assert abs(r["value"] / truth - 1) < 0.06, (r["value"], truth)
    assert r["low"] < r["value"] < r["high"] and r["confidence"] in ("HIGH", "MEDIUM")
    c = r["comparables"][0]
    assert set(c["adjustments"]) == {"time", "size", "age", "floor"} and c["distance_m"] <= r["comparables"][-1]["distance_m"]


def test_one_outlier_does_not_move_the_estimate(market):
    loc = S.LOCALITIES[0]
    subj = A.Subject(loc[4], loc[5], loc[1], "APARTMENT", 1000, 5, 0, TODAY)
    with market.session() as s:
        before = A.estimate(s, subj)["value"]
        s.add(MarketTransaction(city="Pune", locality="Baner", pincode="411045", lat=loc[4], lon=loc[5], geohash=geo.encode(loc[4], loc[5], 9),
                                segment="APARTMENT", area_sqft=1000, floor=5, age_years=0, price_paise=10 * before, sale_date=TODAY))
        s.flush()
        r = A.estimate(s, subj)
        after = r["value"]
        mean_rate = sum(c["adjusted_rate"] for c in r["comparables"]) / len(r["comparables"])
        s.rollback()
    # the weighted median shifts by at most one rank; a mean would jump by more than 30 %
    assert abs(after / before - 1) < 0.05
    assert mean_rate * subj.area_sqft > before * 1.3


def test_conformal_range_coverage(market):
    """About 80 % of held-out sales should fall inside the P10-P90 band."""
    rnd = random.Random(11)
    with market.session() as s:
        rows = s.execute(select(MarketTransaction).where(MarketTransaction.city == "Pune", MarketTransaction.segment == "APARTMENT")).scalars().all()
        test_rows = rnd.sample(rows, 150)
        idx = A.hpi(s, "Pune")
        inside = n = 0
        for t in test_rows:
            r = A.estimate(s, A.Subject(t.lat, t.lon, "Pune", "APARTMENT", t.area_sqft, t.floor, t.age_years, t.sale_date), exclude=t.id, index=idx)
            if r["value"] is None:  # the earliest sales have too few prior comparables
                continue
            n += 1
            inside += r["low"] <= t.price_paise <= r["high"]
    assert n >= 100 and 0.70 <= inside / n <= 0.92


def test_too_few_comparables_gives_no_value(market):
    with market.session() as s:
        r = A.estimate(s, A.Subject(26.9, 75.8, "Jaipur", "APARTMENT", 1000, 1, 0, TODAY))
    assert r["value"] is None and r["confidence"] == "NONE"


def test_knn_speed_on_one_lakh_sales():
    db = Database("sqlite:///:memory:")
    import app.intake.models  # noqa: F401
    Base.metadata.create_all(db.engine)
    with db.session() as s:
        S.seed(s, TODAY, per_locality=7_700)  # 1,00,100 sales
        subj = A.Subject(18.559, 73.7868, "Pune", "APARTMENT", 1000, 12, 0, TODAY)
        A.estimate(s, subj)  # builds the calibration once
        t = time.perf_counter()
        for _ in range(10):
            r = A.estimate(s, subj)
        per = (time.perf_counter() - t) / 10
    print(f"AVM on 1 lakh sales: {per * 1000:.1f} ms per valuation")
    assert r["value"] and per < 0.25


# ---------------------------------------------------------------- policy units
def test_rbi_report_counts():
    assert required_reports(49 * L, 70 * L) == (1, 0)
    assert required_reports(60 * L, 80 * L) == (2, 1)
    assert required_reports(80 * L, 95 * L) == (2, 2)
    assert required_reports(30 * L, 120 * L) == (2, 2)  # property >= Rs 1 Cr


def test_floor_from_unit_number():
    assert floor_from_unit("Tower B, Unit 1203, Green Meadows") == 12
    assert floor_from_unit("Flat 402, Sunrise Towers") == 4
    assert floor_from_unit("Plot 7, Sector 4") is None


# ---------------------------------------------------------------- API flow
_PAN = random.Random(5)


def new_pan() -> str:
    """A distinct valid PAN per case (the duplicate-application guard blocks same PAN + property)."""
    letters = "ABCDEFGHJKLMNPQRSTUVWXYZ"
    return "".join(_PAN.choice(letters) for _ in range(3)) + "PS" + f"{_PAN.randint(0, 9999):04d}" + _PAN.choice(letters)


def make_case(api: Api, amount: str = "5000000", **prop) -> dict:
    a = api.create()
    fill_complete(api, a["id"], pan=new_pan())
    if prop or amount != "5000000":
        assert api.patch(a["id"], "property", {**GREEN_MEADOWS, **prop}).status_code == 200
        assert api.patch(a["id"], "loan", {"amount": amount, "tenure_months": 240, "emi_day": 5}).status_code == 200
    app_ = api.submit(a["id"]).json()
    assert app_["status"] == "SUBMITTED", app_
    return {"id": app_["id"], "aid": app_["applicants"][0]["id"]}


def run(api: Api, case, **body):
    return api.c.post(f"/api/v1/applications/{case['id']}/property/valuation", json=body, headers=api.headers)


def view(api: Api, case):
    return api.c.get(f"/api/v1/applications/{case['id']}/property", headers=api.headers).json()


def checks(v) -> dict:
    return {c["check"]: c for c in v["checks"]}


def valuer(client, vid) -> Api:
    return Api(client, vid, "valuer")


def submit(client, vid, value, area=1000, stage=45):
    v = valuer(client, vid)
    a = [x for x in v.c.get("/api/v1/valuer/assignments", headers=v.headers).json() if x["status"] == "ASSIGNED"][0]
    r = v.c.post(f"/api/v1/valuations/{a['id']}/report", json={"value": str(value), "area_sqft": area, "construction_stage_pct": stage,
                                                               "remarks": "Site visited; matches plan."}, headers=v.headers)
    assert r.status_code == 200, r.text
    return a


def test_full_flow_green_meadows(app, client, borrower, staff):
    case = make_case(borrower)
    r = run(staff, case, area_sqft=1000)
    assert r.status_code == 200, r.text
    v = r.json()
    c = checks(v)
    assert c["LOCATION"]["result"] == "PASS" and "Green Meadows" in c["LOCATION"]["message"]
    assert c["RERA"]["result"] == "PASS" and "approved for funding" in c["RERA"]["message"] and c["RERA"]["detail"]["progress_pct"] == 45
    assert c["TITLE"]["result"] == "PASS" and c["CERSAI"]["result"] == "PASS"
    assert c["CIRCLE"]["result"] == "PASS" and c["INFLATION"]["result"] == "PASS"
    avm = v["avm"]
    assert avm["subject"]["floor"] == 12 and avm["subject"]["area_sqft"] == 1000 and len(avm["comparables"]) == PP.K_COMPARABLES
    truth = S.true_rate(9_500, "APARTMENT", 1000, 0, 12, 1.0) * 1000 * 100
    assert abs(avm["value"] / truth - 1) < 0.08
    # Rs 50 L loan: two reports, one independent; val.desai is linked to the builder and is never picked
    assert sorted(x["valuer"] for x in v["reports"]) == ["Lakshmi Iyer", "Sneha Patil"]
    col = v["collateral"]
    assert col["status"] == "PROVISIONAL" and col["ltv_value"] == 80 * L and "AVM" in col["basis"]

    # borrower: stage and neutral checks only
    b = view(borrower, case)
    assert set(b) == {"stage", "visits", "checks", "accepted_value"} and b["stage"] == "IN_PROGRESS"
    assert not {"CIRCLE", "INFLATION", "CERSAI"} & set(checks(b)) and b["accepted_value"] is None

    # valuers see only their own assignment and only property data
    iyer = valuer(client, "val.iyer").c.get("/api/v1/valuer/assignments", headers=valuer(client, "val.iyer").headers).json()
    assert len(iyer) == 1 and iyer[0]["property"]["project_name"] == "Green Meadows"
    assert "applicants" not in iyer[0] and "amount" not in iyer[0]
    assert valuer(client, "val.mehta").c.get("/api/v1/valuer/assignments", headers=valuer(client, "val.mehta").headers).json() == []
    assert borrower.c.get("/api/v1/valuer/assignments", headers=borrower.headers).status_code == 403
    # someone else cannot file a report on this assignment
    other = valuer(client, "val.mehta")
    assert other.c.post(f"/api/v1/valuations/{iyer[0]['id']}/report", json={"value": "9000000", "area_sqft": 1000},
                        headers=other.headers).status_code == 404

    submit(client, "val.iyer", 9_500_000)
    assert view(staff, case)["collateral"]["status"] == "PROVISIONAL"  # waits for the second report
    submit(client, "tech.patil", 9_700_000, stage=40)
    v = view(staff, case)
    c = checks(v)
    assert c["VALUER_GAP"]["result"] == "PASS"
    col = v["collateral"]
    assert col["status"] == "FINAL" and col["market_value"] == 95 * L and col["ltv_value"] == 80 * L
    assert "capped at the agreement value" in col["basis"] and col["construction_stage_pct"] == 40
    assert col["realisable"] == int(95 * L * 0.90) and col["distress"] == int(95 * L * 0.75)
    assert view(borrower, case)["accepted_value"] == 80 * L and view(borrower, case)["stage"] == "DONE"

    # a report cannot be filed twice
    a = valuer(client, "val.iyer")
    first = a.c.get("/api/v1/valuer/assignments", headers=a.headers).json()[0]
    assert a.c.post(f"/api/v1/valuations/{first['id']}/report", json={"value": "1", "area_sqft": 1000}, headers=a.headers).status_code == 409

    # Feature 5 picks the valuation up through the outbox
    app.state.container.relay.run_once()
    e = staff.c.get(f"/api/v1/applications/{case['id']}/eligibility", headers=staff.headers).json()
    assert e["trigger"] == "property.valued" and e["property_value"] == 80 * L and "final valuation" in e["property_basis"]


def test_low_valuation_makes_ltv_bind(app, client, borrower, staff):
    case = make_case(borrower)
    run(staff, case, area_sqft=1000)
    submit(client, "val.iyer", 6_000_000)
    submit(client, "tech.patil", 6_200_000)
    v = view(staff, case)
    assert v["collateral"]["ltv_value"] == 60 * L
    assert checks(v)["AVM_GAP"]["result"] == "FLAG" and v["collateral"]["status"] == "REVIEW"
    app.state.container.relay.run_once()
    e = staff.c.get(f"/api/v1/applications/{case['id']}/eligibility", headers=staff.headers).json()
    assert e["binding_constraint"] == "LTV" and e["eligible"] == 48 * L and e["outcome"] == "PARTIAL"  # 80 % of Rs 60 L


def test_divergent_reports_order_a_third(app, client, borrower, staff):
    case = make_case(borrower)
    run(staff, case, area_sqft=1000)
    submit(client, "val.iyer", 7_000_000)
    submit(client, "tech.patil", 9_500_000)
    v = view(staff, case)
    assert checks(v)["VALUER_GAP"]["result"] == "FLAG" and "third valuation" in checks(v)["VALUER_GAP"]["message"]
    third = [r for r in v["reports"] if r["round"] == 2]
    assert len(third) == 1 and third[0]["independent"] and third[0]["status"] == "ASSIGNED"
    vid = {"Farhan Khan": "val.khan", "Anil Mehta": "val.mehta"}[third[0]["valuer"]]
    submit(client, vid, 9_200_000)
    v = view(staff, case)
    assert v["collateral"]["market_value"] == 92 * L  # lower of the two closest (92 L, 95 L)
    assert checks(v)["VALUER_GAP"]["result"] == "PASS"


def test_large_loan_needs_two_independent_valuers(app, borrower, staff):
    case = make_case(borrower, amount="8000000", value="12000000")
    v = run(staff, case, area_sqft=1250).json()
    reps = v["reports"]
    assert len(reps) == 2 and all(r["independent"] for r in reps)


def test_under_reported_agreement_is_flagged_staff_only(borrower, staff):
    case = make_case(borrower, amount="2000000", value="3000000")  # circle value is about Rs 61.8 L for 1000 sq ft
    v = run(staff, case, area_sqft=1000).json()
    assert checks(v)["CIRCLE"]["result"] == "FLAG" and "under-reporting" in checks(v)["CIRCLE"]["message"]
    assert "CIRCLE" not in checks(view(borrower, case))


def test_inflated_agreement_is_flagged(borrower, staff):
    case = make_case(borrower, amount="9000000", value="20000000")
    v = run(staff, case, area_sqft=1000).json()
    assert checks(v)["INFLATION"]["result"] == "FLAG"


def test_lapsed_rera_and_existing_charge(borrower, staff):
    addr = {**PROPERTY_ADDRESS, "pincode": "411057", "line1": "Wing A, Flat 503, Skyline Residency"}
    case = make_case(borrower, project_name="Skyline Residency", builder_name="Skyline Infra", address=addr)
    v = run(staff, case, area_sqft=900).json()
    c = checks(v)
    assert c["RERA"]["result"] == "FAIL" and "lapsed" in c["RERA"]["message"]
    assert c["CERSAI"]["result"] == "FLAG" and "Sunrise Housing Finance" in c["CERSAI"]["message"]
    assert c["TITLE"]["result"] == "PENDING"
    b = checks(view(borrower, case))
    assert b["RERA"]["result"] == "FAIL" and "CERSAI" not in b


def test_promoter_mismatch_and_unknown_project(borrower, staff):
    case = make_case(borrower, builder_name="Shadow Builders")
    assert checks(run(staff, case, area_sqft=1000).json())["RERA"]["result"] == "FLAG"
    case2 = make_case(borrower, project_name="Imaginary Heights")
    c = checks(run(staff, case2, area_sqft=1000).json())
    assert c["RERA"]["result"] == "FLAG" and "not found" in c["RERA"]["message"]
    assert c["LOCATION"]["result"] == "PASS" and "PIN code" in c["LOCATION"]["message"]


def test_missing_area_waits_for_valuer(borrower, staff):
    case = make_case(borrower)
    v = run(staff, case).json()
    assert checks(v)["AREA"]["result"] == "PENDING" and v["avm"] is None and v["collateral"] is None
    assert len(v["reports"]) == 2


def test_rotation_skips_a_valuer_used_too_often_on_the_project(app, borrower, staff):
    case = make_case(borrower)
    c = app.state.container
    other = make_case(borrower)
    c.property.ensure_market()  # the panel is seeded with the market data
    with c.db.session() as s:
        for _ in range(PP.VALUER_ROTATION_MAX):
            s.add(PropertyValuation(application_id=uuid.UUID(other["id"]), kind="VALUER", valuer_id="val.iyer", status="SUBMITTED",
                                    value_paise=1, project_key="P52100047711", policy_version=PP.POLICY_VERSION))
    v = run(staff, case, area_sqft=1000).json()
    names = {r["valuer"] for r in v["reports"]}
    assert "Lakshmi Iyer" not in names and "Rohan Desai" not in names and len(names) == 2


def test_access_rules_and_idempotent_run(borrower, staff):
    a = borrower.create()
    fill_complete(borrower, a["id"])
    assert run(staff, {"id": a["id"]}, area_sqft=1000).status_code == 409  # still a draft
    case = {"id": borrower.submit(a["id"]).json()["id"]}
    assert run(borrower, case, area_sqft=1000).status_code == 403
    first = run(staff, case, area_sqft=1000).json()
    again = run(staff, case, area_sqft=1000).json()
    assert [r["id"] for r in first["reports"]] == [r["id"] for r in again["reports"]]
    assert first["avm"]["id"] == again["avm"]["id"]  # same inputs, AVM not recomputed
    assert borrower.c.post(f"/api/v1/valuations/{first['reports'][0]['id']}/report", json={"value": "1", "area_sqft": 100},
                           headers=borrower.headers).status_code == 403
