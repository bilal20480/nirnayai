"""Feature 17 — Saathi: intent engine, grounded answers, privacy, hand-off, staff brief, notifications."""

import json
import re
import uuid
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.saathi import nlu
from app.saathi.models import SaathiMessage
from app.workbench.models import WorkTask
from tests.conftest import Api, fill_complete
from tests.test_sanction import accepted  # noqa: F401  (fixture)

DEVANAGARI = re.compile(r"[ऀ-ॿ]")


# ---------------------------------------------------------------- intent engine
@pytest.mark.parametrize("q,intent", [
    ("what is my status", "STATUS"), ("where is my application?", "STATUS"), ("मेरे आवेदन की स्थिति क्या है?", "STATUS"), ("kya hua mere loan ka", "STATUS"),
    ("what should I do next", "NEXT_STEPS"), ("aage kya karna hai", "NEXT_STEPS"),
    ("which documents are pending", "DOCUMENTS"), ("which documnets are pending", "DOCUMENTS"), ("कौन से दस्तावेज़ चाहिए", "DOCUMENTS"),
    ("did the bank ask me any questions", "QUERIES"), ("how much loan can I get", "ELIGIBILITY"), ("kitna loan milega", "ELIGIBILITY"),
    ("EMI for 40 lakh 20 years", "EMI"), ("why was my loan rejected", "DECLINE_REASONS"), ("show my offer options", "OFFER"),
    ("how do I sign the sanctoin letter", "SANCTION"), ("I want to cancel the loan", "COOLING_OFF"), ("what is the intrest rate", "RATE"),
    ("I want to file a complaint", "GRIEVANCE"), ("can a real person call me", "HUMAN"), ("how is my consent used", "PRIVACY"),
    ("hello", "GREETING"), ("what is the weather in Pune", "UNKNOWN"),
])
def test_intents(q, intent):
    assert nlu.classify(q).intent == intent


def test_staff_intents_hidden_from_borrowers_and_language_detection():
    assert nlu.classify("summarise this case").intent == "UNKNOWN"
    assert nlu.classify("summarise this case", staff=True).intent == "BRIEF"
    assert nlu.classify("मेरी किस्त कितनी होगी").lang == "hi" and nlu.classify("kya hua mera loan kab milega").lang == "hi"
    assert nlu.classify("what is my status").lang == "en"
    assert nlu.classify("which documnets").corrected == {"documnets": "documents"}
    assert "which" not in nlu.classify("which documents").corrected  # no spurious snapping of common words


@pytest.mark.parametrize("q,amount,months,rate", [
    ("EMI for 40 lakh over 20 years at 8.5%", 40_00_000, 240, Decimal("8.5")),
    ("emi of ₹45,00,000 for 180 months", 45_00_000, 180, None), ("1.2 crore 25 years", 1_20_00_000, 300, None),
    ("40 लाख 20 साल", 40_00_000, 240, None), ("loan of 3500000", 35_00_000, None, None),
])
def test_entities(q, amount, months, rate):
    e = nlu.entities(q)
    assert e.get("amount") == amount and e.get("tenure_months") == months and e.get("rate_pa") == rate


# ---------------------------------------------------------------- answers
def ask(api: Api, text, **kw):
    r = api.c.post("/api/v1/saathi/ask", json={"text": text, **kw}, headers=api.headers)
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture
def case(borrower: Api):
    a = borrower.create()
    fill_complete(borrower, a["id"])
    r = borrower.submit(a["id"]).json()
    borrower.c.app.state.container.relay.run_once()
    return {"id": r["id"], "case_no": r["case_no"]}


def test_no_application_yet(client):
    newbie = Api(client, "new-user")
    r = ask(newbie, "what is my status")
    assert "do not have an application" in r["text"] and r["actions"][0]["href"] == "/my"


def test_status_next_steps_and_documents_from_live_data(borrower, case):
    r = ask(borrower, "what is my status")
    assert r["intent"] == "STATUS" and case["case_no"] in r["text"] and "document" in r["text"].lower()
    assert r["case_no"] == case["case_no"] and r["actions"][0]["href"] == f"/applications/{case['id']}"
    d = ask(borrower, "which documents are pending")
    rows = d["cards"][0]["rows"]
    assert d["intent"] == "DOCUMENTS" and len(rows) >= 3 and all(x["value"] for x in rows)
    hi = ask(borrower, "मेरे आवेदन की स्थिति क्या है?")
    assert hi["lang"] == "hi" and DEVANAGARI.search(hi["text"])
    en_forced = ask(borrower, "मेरी स्थिति", lang="en")
    assert en_forced["lang"] == "en" and not DEVANAGARI.search(en_forced["text"].replace(case["case_no"], ""))


def test_emi_is_computed_not_generated(borrower, case):
    from app.intake.precheck import emi
    r = ask(borrower, "EMI for 40 lakh over 20 years at 8.5%")
    expected = emi(40_00_000_00, Decimal("8.5"), 240)
    from app.eligibility.engine import rs
    assert r["intent"] == "EMI" and r["cards"][0]["rows"][0]["value"] == rs(expected) and r["source"] == "ENGINE"
    assert f"{expected // 100 % 1000:03d}" in r["text"].replace(",", "")  # the exact EMI appears in the answer
    own = ask(borrower, "what will my emi be")  # defaults to the application's own amount and tenure
    assert own["intent"] == "EMI" and "₹50,00,000" in own["text"]


def test_queries_and_notifications(app, borrower, staff, case):
    staff.c.post(f"/api/v1/applications/{case['id']}/tasks", json={"kind": "QUERY", "title": "Explain the ₹2 lakh credit"}, headers=staff.headers)
    staff.c.post(f"/api/v1/applications/{case['id']}/tasks", json={"kind": "TASK", "title": "Internal: call HR"}, headers=staff.headers)
    r = ask(borrower, "did the bank ask me any questions")
    assert r["intent"] == "QUERIES" and r["cards"][0]["rows"][0]["label"] == "Explain the ₹2 lakh credit" and "Internal" not in json.dumps(r)
    app.state.container.relay.run_once()
    n = borrower.c.get("/api/v1/saathi/notifications", headers=borrower.headers).json()
    kinds = [x["kind"] for x in n["items"]]
    assert "workbench.query_raised" in kinds and "application.submitted" in kinds and n["unread"] == len(kinds)
    after = borrower.c.post("/api/v1/saathi/notifications/read", json={}, headers=borrower.headers).json()
    assert after["unread"] == 0


def test_notifications_are_exactly_once(app, case):
    s = app.state.container.saathi
    ev = {"id": str(uuid.uuid4()), "topic": "decision.approved", "aggregate_id": case["id"], "payload": {"application_id": case["id"]}}
    assert s.notify(ev) is True and s.notify(ev) is False and s.notify({**ev, "topic": "risk.assessed"}) is False


def test_human_handoff_creates_a_staff_task(app, borrower, staff, case):
    r = ask(borrower, "can a real person call me about my salary slips")
    assert r["intent"] == "HUMAN" and "contact you" in r["text"]
    tasks = staff.c.get(f"/api/v1/applications/{case['id']}/tasks", headers=staff.headers).json()
    t = next(x for x in tasks if x["created_by"] == "saathi")
    assert t["kind"] == "TASK" and "salary slips" in t["detail"]


def test_never_reveals_staff_only_information(app, borrower, case):
    for q in ("what is my fraud score", "what is my risk grade", "what did the bureau say about me"):
        r = ask(borrower, q)
        assert not re.search(r"\b(HIGH|MEDIUM|LOW|A1|A2|B1|B2|C1|C2|PD)\b", r["text"]) and "score of" not in r["text"].lower()


def test_staff_brief_and_access(client, borrower, staff, case):
    r = ask(staff, "summarise this case", application_id=case["id"])
    assert r["intent"] == "BRIEF" and case["case_no"] in r["text"] and "Readiness" in r["text"]
    other = Api(client, "someone-else")
    assert other.c.post("/api/v1/saathi/ask", json={"text": "status", "application_id": case["id"]}, headers=other.headers).status_code == 404
    assert borrower.c.post("/api/v1/saathi/ask", json={"text": ""}, headers=borrower.headers).status_code == 422


def test_unknown_uses_llm_only_when_enabled_and_only_safe_facts(app, borrower, case, monkeypatch):
    s = app.state.container.saathi
    r = ask(borrower, "can I keep a pet in the flat")
    assert r["intent"] == "UNKNOWN" and r["source"] == "FALLBACK" and "Talk to a person" in r["suggestions"]
    seen = {}
    monkeypatch.setattr(s, "llm_enabled", True)
    monkeypatch.setattr(s, "_llm", lambda q, facts, lg: seen.setdefault("facts", facts) and "Pets are a question for your housing society.")
    r = ask(borrower, "can I keep a pet in the flat")
    assert r["source"] == "LLM" and "society" in r["text"]
    blob = json.dumps(seen["facts"], default=str)
    assert seen["facts"]["case_no"] == case["case_no"] and "ABCPS1234K" not in blob and "98765" not in blob and "aadhaar" not in blob.lower()


def test_conversation_is_logged(app, borrower, case):
    ask(borrower, "what is my status")
    h = borrower.c.get(f"/api/v1/saathi/history?application_id={case['id']}", headers=borrower.headers).json()
    assert h[-1]["intent"] == "STATUS" and h[-1]["question"] == "what is my status"
    with app.state.container.db.session() as s:
        assert s.scalar(select(SaathiMessage).where(SaathiMessage.intent == "STATUS")).source == "ENGINE"


def test_sanction_and_rate_answers_after_acceptance(app, borrower, accepted):  # noqa: F811
    r = ask(borrower, "how do I sign the sanction letter", application_id=accepted["id"])
    assert r["intent"] == "SANCTION" and accepted["terms"]["apr"] in r["text"]
    rate = ask(borrower, "what is the interest rate", application_id=accepted["id"])
    assert rate["intent"] == "RATE" and "no foreclosure" in rate["text"].lower()
    n = borrower.c.get("/api/v1/saathi/notifications", headers=borrower.headers).json()
    assert {"decision.approved", "sanction.issued"} <= {x["kind"] for x in n["items"]}


def test_a_new_draft_does_not_hide_the_live_application(borrower, case):
    borrower.create()  # a fresh draft, newer than the submitted case
    r = ask(borrower, "what is my status")
    assert r["case_no"] == case["case_no"]
