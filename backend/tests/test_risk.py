"""Feature 7 — credit risk: WoE scorecard PD, LGD, expected loss, snapshots and access."""

import math
import random
import time
import uuid
from decimal import Decimal

import numpy as np
import pytest
from sqlalchemy import select

from app.risk import lgd as L
from app.risk import policy as RP
from app.risk import scorecard as SC
from app.risk.models import RiskAssessment
from app.risk.policy import CHAR_BY_KEY, CHARACTERISTICS
from tests.conftest import Api, fill_complete
from tests.test_connectors import aa_flow, consent, post
from tests.test_property import make_case, run

R = 100
LAKH = 1_00_000 * R

BEST = {"BUREAU_SCORE": 820, "WORST_DPD_24M": 0, "ENQUIRIES_6M": 0, "CARD_UTILISATION": 0.1, "CREDIT_VINTAGE": 120, "FOIR": 0.30,
        "LTV": 0.55, "INCOME_CONFIDENCE": "HIGH", "BOUNCES_6M": 0, "EMPLOYMENT": "SALARIED"}
WORST = {"BUREAU_SCORE": 610, "WORST_DPD_24M": 95, "ENQUIRIES_6M": 7, "CARD_UTILISATION": 0.97, "CREDIT_VINTAGE": 8, "FOIR": 0.70,
         "LTV": 0.88, "INCOME_CONFIDENCE": "NONE", "BOUNCES_6M": 3, "EMPLOYMENT": "SELF_EMPLOYED_BUSINESS"}


@pytest.fixture(scope="module")
def model():
    return SC.train()


# ---------------------------------------------------------------- model quality (docs/07 §3.7 acceptance)
def test_model_discriminates_and_is_calibrated(model):
    m = model["metrics"]
    assert m["gini"] >= 0.5 and m["ks"] >= 0.35, m
    assert abs(m["mean_pd_test"] / m["observed_test"] - 1) < 0.20
    assert model["iterations"] < 30 and model["sample"]["test"] > 15_000
    d = m["deciles"]
    assert d[-1]["observed"] > 5 * d[4]["observed"] >= 0  # riskiest decile far worse than the middle
    assert [x["predicted"] for x in d] == sorted(x["predicted"] for x in d)
    assert len(model["score_baseline"]["deciles"]) == 9


def test_every_coefficient_negative_and_information_value(model):
    for ch in model["characteristics"]:
        assert ch["beta"] < 0, ch["key"]
        assert ch["iv"] > 0.002, ch["key"]


def test_woe_and_points_monotone_for_ordinal_characteristics(model):
    for ch in model["characteristics"]:
        c = CHAR_BY_KEY[ch["key"]]
        if c.direction == 0:
            continue
        pts = [b["points"] for b in ch["bins"] if b["key"] != "MISSING"]
        woe = [b["woe"] for b in ch["bins"] if b["key"] != "MISSING"]
        if c.direction > 0:  # risk rises with the bin → points fall
            assert all(a >= b for a, b in zip(woe, woe[1:])) and all(a >= b for a, b in zip(pts, pts[1:])), ch["key"]
        else:
            assert all(a <= b for a, b in zip(woe, woe[1:])) and all(a <= b for a, b in zip(pts, pts[1:])), ch["key"]


def test_training_is_reproducible(model):
    again = SC.train()
    assert again["metrics"] == model["metrics"] and again["characteristics"] == model["characteristics"]
    assert again["spec_hash"] == SC.spec_hash()


def test_pool_adjacent_violators_merges_a_reversal():
    c = CHAR_BY_KEY["ENQUIRIES_6M"]  # direction +1: bad rate must not fall as enquiries rise
    good = np.array([1000.0, 1000, 1000, 1000, 500])
    bad = np.array([10.0, 40, 20, 80, 10])  # bin 2 is safer than bin 1: a reversal
    groups = SC.monotone_groups(c, good, bad)
    assert [1, 2] in groups and groups[-1] == [4]
    w = SC._woe(good, bad, groups, 5)[:-1]
    assert all(a >= b for a, b in zip(w, w[1:]))


# ---------------------------------------------------------------- scoring
def test_bins_follow_edges_and_missing():
    s = CHAR_BY_KEY["BUREAU_SCORE"]
    assert SC.bin_of(s, 649) == "b0" and SC.bin_of(s, 650) == "b1" and SC.bin_of(s, 800) == "b4"
    assert SC.bin_of(s, None) == "MISSING" and SC.bin_of(s, float("nan")) == "MISSING"
    assert SC.bin_of(CHAR_BY_KEY["EMPLOYMENT"], "PENSIONER") == "OTHER"
    assert SC.bin_of(CHAR_BY_KEY["BOUNCES_6M"], None) == "b0"


def test_score_is_the_sum_of_points_and_pd_follows(model):
    rnd = random.Random(7)
    for _ in range(200):
        vals = {k: rnd.choice([BEST[k], WORST[k], None]) for k in BEST}
        r = SC.score(model, vals)
        assert r["score"] == sum(ln["points"] for ln in r["lines"])
        assert r["pd"] == pytest.approx(1 / (1 + math.exp((r["score"] - SC.OFFSET) / SC.FACTOR)))
        assert r["grade"] == RP.GRADES[sum(r["pd"] >= e for e in RP.GRADE_EDGES)]


def test_best_and_worst_profiles_and_reason_codes(model):
    best, worst = SC.score(model, BEST), SC.score(model, WORST)
    assert best["grade"] in ("A1", "A2") and best["reasons"] == [] and best["points_to_next_grade"] in (None,) + tuple(range(1, 999))
    assert worst["grade"] in ("D", "E") and worst["pd"] > 0.08
    lost = [x["points_lost"] for x in worst["reasons"]]
    assert len(lost) == RP.REASONS_SHOWN and lost == sorted(lost, reverse=True) and min(lost) > 0
    assert worst["reasons"][0]["message"] and "{" not in worst["reasons"][0]["message"]
    # the top reason is the characteristic with the largest gap to its best bin
    gaps = {ln["key"]: ln["lost"] for ln in worst["lines"]}
    assert worst["reasons"][0]["key"] == max(gaps, key=gaps.get)


def test_worsening_any_characteristic_never_lowers_pd(model):
    base = SC.score(model, BEST)["pd"]
    for c in CHARACTERISTICS:
        if c.direction == 0:
            continue
        assert SC.score(model, {**BEST, c.key: WORST[c.key]})["pd"] >= base, c.key


def test_points_to_next_grade_is_exact(model):
    r = SC.score(model, {**BEST, "WORST_DPD_24M": 45, "BUREAU_SCORE": 690})
    need = r["points_to_next_grade"]
    assert need and need > 0
    better = RP.GRADES[RP.GRADES.index(r["grade"]) - 1]
    assert SC.grade_of(SC.pd_of(r["score"] + need)) == better
    assert SC.grade_of(SC.pd_of(r["score"] + need - 1)) == r["grade"]


def test_auc_and_ks_match_brute_force():
    rnd = np.random.default_rng(3)
    s = rnd.integers(0, 40, 400).astype(float)  # many ties
    y = (rnd.random(400) < 1 / (1 + np.exp((s - 25) / 5))).astype(int)
    pos, neg = s[y == 1], s[y == 0]
    brute = sum((p > q) + 0.5 * (p == q) for p in pos for q in neg) / (len(pos) * len(neg))
    assert SC.auc(s, y) == pytest.approx(brute)
    ks_brute = max(abs((pos <= t).mean() - (neg <= t).mean()) for t in np.unique(s))
    assert SC.ks(s, y) == pytest.approx(ks_brute)


def test_scoring_speed(model):
    t = time.perf_counter()
    for _ in range(2000):
        SC.score(model, WORST)
    assert (time.perf_counter() - t) / 2000 < 0.0005  # < 0.5 ms per case


# ---------------------------------------------------------------- LGD and EL
def _lgd_float(ead, r, distress):
    claim = ead * (1 + r * 0.5)
    rec = min(claim, distress * 0.92) / (1 + r) ** 2.5 if distress else 0
    sale = max(0.0, 1 - rec / ead)
    return max(0.10, 0.7 * sale + 0.3 * 0.02)


@pytest.mark.parametrize("ead,distress", [(45 * LAKH, 56_25_000 * R), (45 * LAKH, 40 * LAKH), (45 * LAKH, 20 * LAKH), (45 * LAKH, None)])
def test_lgd_matches_formula(ead, distress):
    out = L.lgd(ead, Decimal("0.0875"), distress, "test")
    assert out["lgd_fraction"] == pytest.approx(_lgd_float(ead, 0.0875, distress), rel=1e-9)
    if distress is None:
        assert out["lgd_fraction"] == pytest.approx(0.706) and out["downturn_ltv"] is None


def test_lgd_floor_and_ordering():
    assert L.lgd(45 * LAKH, Decimal("0"), 90 * LAKH, "x")["floored"] is True
    vals = [L.lgd(45 * LAKH, Decimal("0.09"), d * LAKH, "x")["lgd_fraction"] for d in (80, 50, 40, 30, 10)]
    assert vals == sorted(vals)  # less collateral → higher loss


def test_expected_loss():
    e = L.expected_loss(0.02, 0.25, 50 * LAKH)
    assert e["el"] == 25_000 * R and e["el_bps"] == 50.0  # 2 % × 25 % × ₹50 L = ₹25,000


# ---------------------------------------------------------------- service, API, snapshots, events
@pytest.fixture
def submitted(borrower: Api):
    a = borrower.create()
    fill_complete(borrower, a["id"])
    app_ = borrower.submit(a["id"]).json()
    return {"id": app_["id"], "aid": app_["applicants"][0]["id"]}


def risk(api: Api, case_):
    return api.c.get(f"/api/v1/applications/{case_['id']}/risk", headers=api.headers)


def test_staff_only_and_snapshot_reuse(app, borrower, staff, submitted):
    assert risk(borrower, submitted).status_code == 403
    assert borrower.c.get("/api/v1/risk/model", headers=borrower.headers).status_code == 403
    r = risk(staff, submitted)
    assert r.status_code == 200, r.text
    b = r.json()
    assert set(b) >= {"score", "pd", "grade", "lgd", "ead", "el", "el_bps", "reasons", "lines", "model"}
    assert "BUREAU_SCORE" in b["missing"] and b["lgd"]["basis"].startswith("declared")  # nothing fetched or valued yet
    assert risk(staff, submitted).json()["assessment_id"] == b["assessment_id"]
    card = staff.c.get("/api/v1/risk/model", headers=staff.headers).json()
    assert card["version"] == RP.MODEL_VERSION and len(card["grades"]) == 8 and len(card["characteristics"]) == 10


def test_unknown_application_404(staff):
    assert staff.c.get(f"/api/v1/applications/{uuid.uuid4()}/risk", headers=staff.headers).status_code == 404


def test_bureau_and_bank_data_rescore_through_events(app, borrower, staff, submitted):
    c = app.state.container
    first = risk(staff, submitted).json()
    consent(borrower, submitted, "ACCOUNT_AGGREGATOR")
    aa_flow(app, borrower, submitted)
    post(borrower, f"/applicants/{submitted['aid']}/bureau/pull")
    c.relay.run_once()
    with c.db.session() as s:
        rows = s.scalars(select(RiskAssessment).where(RiskAssessment.application_id == uuid.UUID(submitted["id"]))
                         .order_by(RiskAssessment.created_at)).all()
        assert len(rows) == 2 and rows[-1].trigger.startswith("data.")
    after = risk(staff, submitted).json()
    assert after["assessment_id"] == str(rows[-1].id)
    assert "BUREAU_SCORE" not in after["missing"] and after["bureau_reports"] == 1
    line = {ln["key"]: ln for ln in after["lines"]}
    assert line["INCOME_CONFIDENCE"]["value"] == "HIGH" and line["BUREAU_SCORE"]["value"] > 300
    assert after["score"] != first["score"]
    elig = staff.c.get(f"/api/v1/applications/{submitted['id']}/eligibility", headers=staff.headers).json()
    assert after["eligibility_id"] == elig["assessment_id"]
    hist = staff.c.get(f"/api/v1/applications/{submitted['id']}/risk/history", headers=staff.headers).json()
    assert len(hist) == 2 and hist[0]["grade"] == after["grade"]


def test_valuation_switches_lgd_to_distress_value(app, borrower, staff):
    c = app.state.container
    case_ = make_case(borrower, amount="4500000")
    before = risk(staff, case_).json()
    assert run(staff, case_, area_sqft=1000).json()["collateral"] is not None
    c.relay.run_once()
    after = risk(staff, case_).json()
    assert "valuation" in after["lgd"]["basis"] and after["assessment_id"] != before["assessment_id"]
    from app.property.models import Collateral
    with c.db.session() as s:
        col = s.get(Collateral, uuid.UUID(case_["id"]))
        assert after["lgd"]["distress"] == col.distress_paise
        line = {ln["key"]: ln for ln in after["lines"]}
        assert line["LTV"]["value"] == pytest.approx(after["ead"] / col.ltv_value_paise, abs=1e-4)


def test_coalescing_and_speed(app, staff, submitted):
    svc = app.state.container.risk
    for topic in ("data.aa_fetched", "data.bureau_pulled", "property.valued") * 5:
        svc.on_event({"topic": topic, "aggregate_id": submitted["id"], "payload": {"application_id": submitted["id"]}})
    assert svc.flush() == 1 and svc.flush() == 0
    svc.assess(uuid.UUID(submitted["id"]))
    t = time.perf_counter()
    for _ in range(20):
        svc.assess(uuid.UUID(submitted["id"]))
    assert (time.perf_counter() - t) / 20 < 0.05  # cached path: two hash checks


def test_model_artefact_is_stored_in_every_database(app):
    """The trained artefact is cached per process, but each database must still hold its row
    (passport replay reads it). Regression: a second database got no row."""
    from app.risk.models import RiskModel
    c = app.state.container
    SC.train()  # make sure the process cache is warm, as it is after any earlier test
    c.risk.model()
    with c.db.session() as s:
        row = s.get(RiskModel, RP.MODEL_VERSION)
        assert row is not None and row.spec_hash == SC.spec_hash()
