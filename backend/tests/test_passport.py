"""Feature 12 — decision passport: Merkle proofs, signatures, ledger, selective disclosure, replay."""

import copy
import uuid

import pytest
from sqlalchemy import select

from app.passport import merkle as M
from app.passport import signing as SG
from app.passport.models import DecisionPassport
from tests.conftest import Api, fill_complete
from tests.test_rules import facts as rule_facts

LAKH = 1_00_000


# ---------------------------------------------------------------- pure
def test_merkle_matches_the_rfc6962_definition_and_proofs_verify():
    L = [M.leaf_hash({"i": i}) for i in range(5)]
    a, b, c, d, e = L
    assert M.root(L[:1]) == a
    assert M.root(L[:3]) == M.node_hash(M.node_hash(a, b), c)
    assert M.root(L) == M.node_hash(M.node_hash(M.node_hash(a, b), M.node_hash(c, d)), e)
    for n in range(1, 34):
        leaves = [M.leaf_hash({"i": i}) for i in range(n)]
        r = M.root(leaves)
        for m in range(n):
            p = M.proof(leaves, m)
            assert len(p) <= max(0, (n - 1).bit_length())
            assert M.verify(leaves[m], m, n, p, r)
            assert not M.verify(M.leaf_hash({"i": "forged"}), m, n, p, r)
            assert not M.verify(leaves[m], (m + 1) % n, n, p, r) or n == 1


def test_domain_separation_and_canonical_form():
    assert M.leaf_hash({"a": 1, "b": 2}) == M.leaf_hash({"b": 2, "a": 1})  # key order does not matter
    x, y = M.leaf_hash({"x": 1}), M.leaf_hash({"y": 1})
    assert M.node_hash(x, y) != M.leaf_hash([x.hex(), y.hex()])  # a node can never pass as a leaf
    assert M.chain(M.ZERO, x, 1) != M.chain(M.ZERO, x, 2)


def test_signatures():
    s1, s2 = SG.Signer(b"k" * 64), SG.Signer(b"j" * 64)
    msg = SG.message("ab" * 32, 1, "00" * 32, "2026-12-07T00:00:00+00:00")
    sig = s1.sign(msg)
    assert SG.verify(s1.public_b64, msg, sig) and not SG.verify(s2.public_b64, msg, sig)
    assert not SG.verify(s1.public_b64, msg + b"x", sig)
    assert SG.Signer(b"k" * 64).public_b64 == s1.public_b64 and len(s1.key_id) == 16  # deterministic from key material


# ---------------------------------------------------------------- flow
@pytest.fixture
def decided(app, client, borrower, monkeypatch):
    """An approved case; the rules see controlled (clean) facts, everything else is real."""
    c = app.state.container
    def gather(app_id):  # run the real engines (so their snapshots exist), then hand the rules clean facts
        c.eligibility.assess(app_id)
        c.risk.assess(app_id)
        c.fraud.assess(app_id)
        return rule_facts(loan__amount=10 * LAKH)
    monkeypatch.setattr(c.rules, "_gather", gather)
    a = borrower.create()
    fill_complete(borrower, a["id"])
    case = borrower.submit(a["id"]).json()
    uw = Api(client, "priya.uw", "underwriter")
    v = uw.c.get(f"/api/v1/applications/{case['id']}/decision", headers=uw.headers).json()
    r = uw.c.post(f"/api/v1/applications/{case['id']}/decision/approve", headers=uw.headers,
                  json={"evaluation_id": v["evaluation_id"], "note": "Clean case for the passport test."})
    assert r.status_code == 200, r.text
    for _ in range(3):
        c.relay.run_once()
    return {"id": case["id"], "case_no": case["case_no"], "uw": uw}


def passport(api: Api, c):
    return api.c.get(f"/api/v1/applications/{c['id']}/passport", headers=api.headers)


def test_issued_on_decision_with_all_sections(app, decided):
    with app.state.container.db.session() as s:
        row = s.scalar(select(DecisionPassport).where(DecisionPassport.application_id == uuid.UUID(decided["id"])))
        assert row is not None and row.seq == 1 and row.prev_chain_hash == M.ZERO.hex()
    doc = passport(decided["uw"], decided).json()
    names = [x["name"] for x in doc["sections"]]
    assert names[:3] == ["public.application", "public.decision", "public.basis"]
    assert {"staff.kyc", "staff.documents", "staff.eligibility", "staff.property", "staff.bureau", "staff.risk", "staff.fraud", "staff.rules",
            "staff.decision", "staff.timeline"} <= set(names)
    dec = next(x for x in doc["sections"] if x["name"] == "staff.decision")["data"]
    assert dec["decided_by"][0]["by"] == "priya.uw" and dec["evidence"]["rules"]["id"]
    assert doc["key_id"] == app.state.container.passport.signer.key_id
    raw = str(doc)
    assert "ABCPS1234K" not in raw and "9876543210" not in raw  # no raw PAN / mobile anywhere


def test_borrower_copy_discloses_public_sections_only_and_verifies_alone(client, borrower, decided):
    doc = passport(borrower, decided).json()
    assert doc["disclosed"] == "PUBLIC" and {x["audience"] for x in doc["sections"]} == {"PUBLIC"} and doc["leaf_count"] > len(doc["sections"])
    assert next(x for x in doc["sections"] if x["name"] == "public.decision")["data"]["outcome"] == "APPROVED"
    r = client.post("/api/v1/passport/verify", json=doc)  # no login: anyone can check it
    assert r.status_code == 200 and r.json()["valid"] is True, r.json()
    # change one number in a disclosed section
    forged = copy.deepcopy(doc)
    next(x for x in forged["sections"] if x["name"] == "public.decision")["data"]["rate_pa"] = "6.00"
    out = client.post("/api/v1/passport/verify", json=forged).json()
    assert out["valid"] is False and any(c["detail"] == "content was changed" for c in out["checks"])
    # re-sign with someone else's key
    other = SG.Signer(b"x" * 64)
    resigned = {**doc, "public_key": other.public_b64, "signature": other.sign(SG.message(doc["root"], doc["seq"], doc["prev_chain_hash"], doc["signed_at"]))}
    out = client.post("/api/v1/passport/verify", json=resigned).json()
    assert out["valid"] is False and any(c["check"] == "signing key" and not c["ok"] for c in out["checks"])
    assert client.post("/api/v1/passport/verify", json={"root": "zz"}).json()["valid"] is False
    assert client.get("/api/v1/passport/public-key").json()["algorithm"] == "Ed25519"


def test_replay_reproduces_every_engine(decided):
    uw = decided["uw"]
    r = uw.c.get(f"/api/v1/applications/{decided['id']}/passport/verify", headers=uw.headers).json()
    assert r["valid"] is True, r["checks"]
    by = {x["engine"]: x for x in r["replay"]}
    assert set(by) == {"eligibility", "risk", "rules", "decision"}
    assert all(x["status"] == "MATCH" for x in by.values()), [(x["engine"], x["status"], x["differences"]) for x in r["replay"]]
    assert "amount" in by["decision"]["compared"] and "fired" in by["rules"]["compared"]


def test_idempotent_chained_and_tamper_evident(app, client, borrower, decided, monkeypatch):
    c = app.state.container
    first = c.passport.build(uuid.UUID(decided["id"]))
    assert c.passport.build(uuid.UUID(decided["id"])).id == first.id  # once per decision
    # a second decision → second passport linked to the first
    a = borrower.create()
    fill_complete(borrower, a["id"], pan="ABCPS1234Z")
    case = borrower.submit(a["id"]).json()
    uw = decided["uw"]
    v = uw.c.get(f"/api/v1/applications/{case['id']}/decision", headers=uw.headers).json()
    assert uw.c.post(f"/api/v1/applications/{case['id']}/decision/decline", headers=uw.headers,
                     json={"evaluation_id": v["evaluation_id"], "note": "Judgement decline for the ledger test."}).status_code == 200
    second = c.passport.build(uuid.UUID(case["id"]))
    assert second.seq == 2 and second.prev_chain_hash == first.chain_hash
    pub = passport(borrower, {"id": case["id"]}).json()
    d = next(x for x in pub["sections"] if x["name"] == "public.decision")["data"]
    assert d["outcome"] == "DECLINED" and d["reasons"] and "staff_reasons" not in d
    ledger = uw.c.get("/api/v1/passport/ledger?verify=true", headers=uw.headers).json()
    assert ledger == {**ledger, "count": 2, "head_seq": 2, "verified": True, "broken_at_seq": None}
    # someone edits the first passport in the database
    with c.db.session() as s:
        row = s.get(DecisionPassport, first.id)
        secs = copy.deepcopy(row.sections)
        secs[1]["data"]["rate_pa"] = "6.00"
        row.sections = secs
    assert uw.c.get("/api/v1/passport/ledger?verify=true", headers=uw.headers).json()["broken_at_seq"] == 1
    r = uw.c.get(f"/api/v1/applications/{decided['id']}/passport/verify", headers=uw.headers).json()
    assert r["valid"] is False


def test_access(client, borrower, staff):
    a = borrower.create()
    fill_complete(borrower, a["id"])
    case = borrower.submit(a["id"]).json()
    assert passport(staff, case).status_code == 404  # no decision yet
    other = Api(client, "someone-else")
    assert passport(other, case).status_code == 404
    assert borrower.c.get(f"/api/v1/applications/{case['id']}/passport/verify", headers=borrower.headers).status_code == 403
    assert borrower.c.get("/api/v1/passport/ledger", headers=borrower.headers).status_code == 403
