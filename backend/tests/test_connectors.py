"""Feature 4 — data connectors."""

import json
from datetime import date, timedelta

import pytest
from sqlalchemy import func, select, update

from app.connectors import bureau as B
from app.connectors.aa_crypto import EphemeralKeys
from app.connectors.models import CreditReport, FinAccount, FinTransaction
from app.core.time import utcnow
from tests import docgen as G
from tests.conftest import Api, fill_complete


@pytest.fixture
def case(borrower: Api):
    a = borrower.create()
    fill_complete(borrower, a["id"])
    app = borrower.submit(a["id"]).json()
    return {"id": app["id"], "aid": app["applicants"][0]["id"]}


def consent(api: Api, case, purpose: str, granted: bool = True):
    r = api.c.post(f"/api/v1/applications/{case['id']}/consents", headers=api.headers,
                   json={"applicant_id": case["aid"], "purpose": purpose, "granted": granted, "notice_version": "2026-12-v1"})
    assert r.status_code == 201, r.text


def post(api: Api, path: str, json_body=None, **kw):
    return api.c.post(f"/api/v1{path}", json=json_body, headers=api.headers, **kw)


def data(api: Api, case) -> dict:
    return api.c.get(f"/api/v1/applications/{case['id']}/data", headers=api.headers).json()["applicants"][0]


def aa_flow(app, api, case, approve=True):
    r = post(api, f"/applicants/{case['aid']}/aa/consents", {"months": 6})
    assert r.status_code == 201, r.text
    handle = r.json()["handle"]
    view = api.c.get(f"/api/v1/sim/aa/{handle}").json()
    assert view["accounts"][0]["maskedAccNumber"].endswith("7890")
    assert post(api, f"/sim/aa/{handle}/decision", {"approve": approve}).status_code == 200
    app.state.container.worker.drain()
    return r.json()


# ---------------------------------------------------------------- crypto
def test_aa_ecdh_roundtrip_and_tamper():
    fiu, fip = EphemeralKeys(), EphemeralKeys()
    secret = b'{"account": "data"}'
    ct = fip.encrypt(secret, fiu.material)
    assert fiu.decrypt(ct, fip.material) == secret
    import base64
    raw = bytearray(base64.b64decode(ct))
    raw[3] ^= 1
    with pytest.raises(Exception):
        fiu.decrypt(base64.b64encode(bytes(raw)).decode(), fip.material)
    other = EphemeralKeys()
    with pytest.raises(Exception):
        other.decrypt(ct, fip.material)  # a third party cannot read it


# ---------------------------------------------------------------- AA
def test_aa_requires_consent(app, borrower, case):
    assert post(borrower, f"/applicants/{case['aid']}/aa/consents", {}).status_code == 403


def test_aa_full_flow_into_ledger(app, borrower, staff, case):
    consent(borrower, case, "ACCOUNT_AGGREGATOR")
    created = aa_flow(app, borrower, case)
    art = created["artefact"]
    assert art["fetchType"] == "ONETIME" and art["consentMode"] == "STORE" and art["fiTypes"] == ["DEPOSIT"]
    assert art["FIDataRange"]["to"][:10] <= date.today().isoformat()
    d = data(staff, case)
    assert d["consents"][0]["status"] == "FETCHED" and "transactions received" in d["consents"][0]["message"]
    acct = d["accounts"][0]
    assert acct["masked"].endswith("7890") and acct["sources"] == ["AA"] and acct["bank"] == "HDFC Bank"
    months = d["monthly"]
    assert len(months) >= 5 and all(m["salary"] == 150_000_00 for m in months[1:])
    assert all(m["emi"] == 12_000_00 for m in months[1:])


def test_aa_rejected_leaves_no_data(app, borrower, case):
    consent(borrower, case, "ACCOUNT_AGGREGATOR")
    aa_flow(app, borrower, case, approve=False)
    d = data(borrower, case)
    assert d["consents"][0]["status"] == "REJECTED" and d["accounts"] == []


def test_notification_signature_and_replay(app, borrower, case, client):
    consent(borrower, case, "ACCOUNT_AGGREGATOR")
    handle = post(borrower, f"/applicants/{case['aid']}/aa/consents", {}).json()["handle"]
    body = json.dumps({"notificationId": "N-1", "ConsentStatusNotification": {"consentHandle": handle, "consentStatus": "ACTIVE"}},
                      separators=(",", ":")).encode()
    assert client.post("/api/v1/aa/notifications", content=body).status_code == 401
    assert client.post("/api/v1/aa/notifications", content=body, headers={"X-Signature": "0" * 64}).status_code == 401
    sig = app.state.container.connectors.sign(body)
    assert client.post("/api/v1/aa/notifications", content=body, headers={"X-Signature": sig}).json()["status"] == "accepted"
    assert client.post("/api/v1/aa/notifications", content=body, headers={"X-Signature": sig}).json()["status"] == "duplicate-ignored"


def test_same_account_from_upload_and_aa_is_not_double_counted(app, borrower, staff, case):
    c = app.state.container
    consent(borrower, case, "ACCOUNT_AGGREGATOR")
    aa_flow(app, borrower, case)
    with c.db.session() as s:
        before = s.scalar(select(func.count()).select_from(FinTransaction))
    # simulate the uploaded statement reaching the ledger with exactly the AA rows (same account number)
    from app.connectors import ledger as LG
    pan = "ABCPS1234K"
    fi = c.connectors.fip.fi_data(pan, date.today() - timedelta(days=180), date.today())
    _, rows = LG.parse_rebit_deposit(fi)
    with c.db.session() as s:
        acct = s.scalar(select(FinAccount))
        acct2 = LG.upsert_account(s, application_id=acct.application_id, applicant_id=acct.applicant_id,
                                  account_hmac=c.indexer.index("50100234567890", purpose="account"), masked="XXXX7890",
                                  bank="HDFC Bank", ifsc=None, account_type=None, holder=None, source="DOCUMENT")
        assert acct2.id == acct.id and set(acct2.sources) == {"AA", "DOCUMENT"}
        ins, dup = LG.ingest(s, acct2, rows, "DOCUMENT")
    with c.db.session() as s:
        after = s.scalar(select(func.count()).select_from(FinTransaction))
    assert after == before and dup == len(rows) and ins == 0


def test_uploaded_statement_joins_ledger(app, borrower, staff, case):
    url = f"/api/v1/applications/{case['id']}/documents?checklist_code=BANK_STATEMENT_6M&applicant_id={case['aid']}&filename=s.pdf"
    r = borrower.c.post(url, content=G.bank_statement_pdf(), headers={**borrower.headers, "Content-Type": "application/octet-stream"})
    assert r.status_code == 201
    app.state.container.worker.drain()
    app.state.container.relay.run_once()
    d = data(staff, case)
    assert d["accounts"] and d["accounts"][0]["sources"] == ["DOCUMENT"]
    assert sum(m["count"] for m in d["monthly"]) == 18


def test_monthly_aggregates_match_brute_force(app, borrower, case):
    consent(borrower, case, "ACCOUNT_AGGREGATOR")
    aa_flow(app, borrower, case)
    c = app.state.container
    with c.db.session() as s:
        rows = s.scalars(select(FinTransaction)).all()
        from app.connectors import ledger as LG
        agg = {m["month"]: m for m in LG.monthly(s, [rows[0].account_id])}
    for m, a in agg.items():
        credits = sum(t.amount_paise for t in rows if t.direction == "CREDIT" and t.txn_date.strftime("%Y-%m") == m)
        debits = sum(t.amount_paise for t in rows if t.direction == "DEBIT" and t.txn_date.strftime("%Y-%m") == m)
        assert (a["credits"], a["debits"]) == (credits, debits)


def test_revoke_deletes_aa_data(app, borrower, case):
    consent(borrower, case, "ACCOUNT_AGGREGATOR")
    aa_flow(app, borrower, case)
    cid = data(borrower, case)["consents"][0]["id"]
    r = post(borrower, f"/data-consents/{cid}/revoke")
    assert r.json()["status"] == "REVOKED" and r.json()["deleted"] > 0
    assert data(borrower, case)["accounts"] == []


# ---------------------------------------------------------------- bureau
def test_bureau_pull_features_and_reuse(app, borrower, staff, case):
    c = app.state.container.connectors
    r = post(borrower, f"/applicants/{case['aid']}/bureau/pull").json()
    assert r["score"] == 782 and not r["reused"]
    f = r["features"]
    assert f["live_accounts"] == 2 and f["total_emi"] == 12000 and f["max_dpd_12m"] == 0 and f["max_dpd_24m"] == 30
    assert f["card_utilisation"] == 0.15 and f["enquiries_6m"] == 1 and f["name_match"] >= 90
    again = post(borrower, f"/applicants/{case['aid']}/bureau/pull").json()
    assert again["reused"] and c.bureau_calls == 1  # no second hard enquiry within 30 days
    d = data(staff, case)
    assert d["bureau"]["score"] == 782 and len(d["bureau"]["tradelines"]) == 3
    assert "tradelines" not in data(borrower, case)["bureau"]  # details are staff-only


def test_bureau_needs_consent_and_expires(app, borrower, case):
    consent(borrower, case, "BUREAU_PULL", granted=False)
    assert post(borrower, f"/applicants/{case['aid']}/bureau/pull").status_code == 403
    consent(borrower, case, "BUREAU_PULL")
    post(borrower, f"/applicants/{case['aid']}/bureau/pull")
    c = app.state.container
    with c.db.session() as s:
        r = s.scalar(select(CreditReport))
        assert (r.retain_until - r.pulled_at).days == 183
        s.execute(update(CreditReport).values(retain_until=utcnow() - timedelta(days=1)))
    assert c.connectors.purge() >= 1
    with c.db.session() as s:
        assert s.scalar(select(func.count()).select_from(CreditReport)) == 0


@pytest.mark.parametrize("code,val", [("000", 0), ("030", 30), ("XXX", None), ("STD", 0), ("SMA1", 30), ("SUB", 90), ("LSS", 180)])
def test_dpd_codes(code, val):
    assert B.dpd_value(code) == val


def test_bad_bureau_history(client, app):
    api = Api(client, "anita")
    a = api.create()
    fill_complete(api, a["id"], pan="BQXPD5678M")
    app_ = api.submit(a["id"]).json()
    case = {"id": app_["id"], "aid": app_["applicants"][0]["id"]}
    f = post(api, f"/applicants/{case['aid']}/bureau/pull").json()["features"]
    assert f["max_dpd_12m"] == 90 and f["written_off"] == 1 and f["enquiries_3m"] == 3 and f["card_utilisation"] == 0.96


# ---------------------------------------------------------------- GST and tax
def test_tax_credits_via_otp(app, borrower, staff, case):
    assert post(borrower, f"/applicants/{case['aid']}/tax/otp").status_code == 403
    consent(borrower, case, "INCOME_TAX_RECORDS")
    assert post(borrower, f"/applicants/{case['aid']}/tax/otp").status_code == 200
    code = borrower.c.get(f"/api/v1/dev/otp-data/tax/{case['aid']}").json()["code"]
    assert post(borrower, f"/applicants/{case['aid']}/tax/verify", {"code": code}).json()["records"] == 2
    tax = data(staff, case)["tax"]
    assert tax[-1]["deductor"] == "INFOSYS LIMITED" and tax[-1]["amount"] == 2_160_000


def test_gst_for_business_owner(app, client):
    api = Api(client, "vikram")
    a = api.create()
    fill_complete(api, a["id"], pan="BCDPM4321K")
    app_ = api.submit(a["id"]).json()
    case = {"id": app_["id"], "aid": app_["applicants"][0]["id"]}
    consent(api, case, "GST_RETURNS")
    assert post(api, f"/applicants/{case['aid']}/gst/otp").status_code == 200
    code = api.c.get(f"/api/v1/dev/otp-data/gst/{case['aid']}").json()["code"]
    assert post(api, f"/applicants/{case['aid']}/gst/verify", {"code": code}).json()["records"] == 48
    g = data(Api(client, "uw", "underwriter"), case)["gst"]
    assert g["months"] == 24 and 18_000_000 < g["turnover_12m"] < 26_000_000
    assert g["late_filings"] == 2 and g["max_delay_days"] == 18 and g["gstr1_vs_3b_max_gap"] > 0.05


def test_gst_without_registration(app, borrower, case):
    consent(borrower, case, "GST_RETURNS")
    r = post(borrower, f"/applicants/{case['aid']}/gst/otp")
    assert r.status_code == 409 and "No GST registration" in r.json()["detail"]
