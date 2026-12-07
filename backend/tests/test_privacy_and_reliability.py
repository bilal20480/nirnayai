import logging
import sqlite3
import threading
import uuid
from datetime import timedelta

from app.core.logging import RedactingFilter, redact
from app.core.time import utcnow
from tests.conftest import Api, fill_complete, valid_aadhaar

PAN = "ABCPS1234K"
MOBILE = "9876543210"


def _dump_sqlite(url: str) -> str:
    path = url.removeprefix("sqlite:///")
    con = sqlite3.connect(path)
    try:
        return "\n".join(con.iterdump())
    finally:
        con.close()


# ------------------------------------------------------------------ privacy
def test_api_never_returns_full_identifiers(borrower: Api):
    app = borrower.create()
    fill_complete(borrower, app["id"])
    text = borrower.call("GET", f"/api/v1/applications/{app['id']}").text
    assert PAN not in text and MOBILE not in text and valid_aadhaar() not in text
    a = borrower.get(app["id"])["applicants"][0]["personal"]
    assert a["pan_masked"] == "ABCPS****K"
    assert a["mobile_masked"] == "98XXXXXX10"
    assert a["aadhaar_masked"] == f"XXXX XXXX {valid_aadhaar()[-4:]}" and a["has_aadhaar"] is True
    assert "aadhaar" not in a and "pan" not in a and "mobile" not in a


def test_database_holds_no_plaintext_identifiers(borrower: Api, settings):
    app = borrower.create()
    fill_complete(borrower, app["id"])
    loan_db = _dump_sqlite(settings.database_url)
    assert PAN not in loan_db and MOBILE not in loan_db
    assert valid_aadhaar() not in loan_db  # Aadhaar lives only in the vault...
    vault_db = _dump_sqlite(settings.vault_database_url)
    assert "aadhaar_vault" in vault_db and valid_aadhaar() not in vault_db  # ...and even there it is encrypted


def test_vault_reuses_reference_for_same_number(app):
    vault = app.state.intake.vault
    ref1 = vault.store(valid_aadhaar())
    ref2 = vault.store(valid_aadhaar())
    assert ref1 == ref2 and ref1.startswith("adv_")
    assert vault.reveal(ref1) == valid_aadhaar()


def test_log_redaction(caplog):
    msg = f"pan={PAN} aadhaar={valid_aadhaar()} mobile=+91 {MOBILE}"
    red = redact(msg)
    assert PAN not in red and valid_aadhaar() not in red and MOBILE not in red
    logger = logging.getLogger("test.redaction")
    logger.addFilter(RedactingFilter())
    with caplog.at_level(logging.INFO, logger="test.redaction"):
        logger.info("submitted %s", PAN)
    assert PAN not in caplog.text and "ABCPS****K" in caplog.text


def test_staff_pan_search_uses_blind_index(borrower: Api, staff: Api):
    app = borrower.create()
    fill_complete(borrower, app["id"])
    found = staff.call("GET", f"/api/v1/applications?pan={PAN.lower()}").json()["items"]
    assert [i["id"] for i in found] == [app["id"]]
    assert staff.call("GET", "/api/v1/applications?pan=ZZZPZ9999Z").json()["items"] == []
    assert borrower.call("GET", f"/api/v1/applications?pan={PAN}").status_code == 403


# ------------------------------------------------------------------ idempotent submit
def test_submit_retry_with_same_key_is_replayed(borrower: Api):
    app = borrower.create()
    fill_complete(borrower, app["id"])
    first = borrower.submit(app["id"], key="retry-key-0001")
    assert first.status_code == 200
    # the client never saw the answer and retries with the same key (and the old version)
    replay = borrower.call("POST", f"/api/v1/applications/{app['id']}/submit", json={"declaration_accepted": True},
                           headers={"Idempotency-Key": "retry-key-0001", "If-Match": f'"v{first.json()["version"] - 1}"'})
    assert replay.status_code == 200 and replay.headers["Idempotent-Replayed"] == "true"
    assert replay.json()["id"] == first.json()["id"] and replay.json()["status"] == "SUBMITTED"


def test_submit_key_required_and_released_on_failure(borrower: Api, app):
    a = borrower.create()
    r = borrower.call("POST", f"/api/v1/applications/{a['id']}/submit", app_id=a["id"], json={"declaration_accepted": True})
    assert r.status_code == 428 and r.json()["code"] == "idempotency_key_required"
    r = borrower.submit(a["id"], key="incomplete-0001")
    assert r.status_code == 422
    assert not app.state.idempotency.exists("user-rahul", "submit", "incomplete-0001")  # can retry after fixing


def test_reusing_key_for_other_request_rejected(borrower: Api):
    a = borrower.create()
    fill_complete(borrower, a["id"])
    assert borrower.submit(a["id"], key="shared-key-0001").status_code == 200
    b = borrower.create()
    r = borrower.submit(b["id"], key="shared-key-0001")
    assert r.status_code == 422


def test_concurrent_double_submit_creates_one_submission(client, borrower: Api):
    a = borrower.create()
    fill_complete(borrower, a["id"])
    version = borrower.version[a["id"]]
    results = []

    def go():
        r = client.post(f"/api/v1/applications/{a['id']}/submit", json={"declaration_accepted": True},
                        headers={**borrower.headers, "If-Match": f'"v{version}"', "Idempotency-Key": "double-click-01"})
        results.append(r.status_code)

    threads = [threading.Thread(target=go) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert 200 in results and set(results) <= {200, 409}
    hist = borrower.call("GET", f"/api/v1/applications/{a['id']}/history").json()
    assert [h["to_status"] for h in hist].count("SUBMITTED") == 1


# ------------------------------------------------------------------ events
def test_outbox_delivers_each_event_and_retries_failures(borrower: Api, app):
    relay = app.state.relay
    seen: list[str] = []
    fail_once = {"done": False}

    def handler(ev):
        if ev["topic"] == "application.submitted" and not fail_once["done"]:
            fail_once["done"] = True
            raise RuntimeError("downstream unavailable")
        if ev["topic"].startswith("application."):  # derived events (fraud.assessed, …) are not under test here
            seen.append(ev["topic"])

    relay.subscribe("*", handler)
    a = borrower.create()
    fill_complete(borrower, a["id"])
    borrower.submit(a["id"])
    relay.run_once()
    assert seen == ["application.created"]  # submitted failed and is scheduled for retry
    from sqlalchemy import update

    from app.intake.models import OutboxEvent
    with app.state.db.session() as s:  # fast-forward the backoff
        s.execute(update(OutboxEvent).values(next_attempt_at=utcnow() - timedelta(seconds=1)))
    relay.run_once()
    assert seen == ["application.created", "application.submitted"]
    while relay.run_once():  # derived events raised by subscribers drain too
        pass
    assert seen == ["application.created", "application.submitted"]  # nothing delivered twice
    assert relay.run_once() == 0  # nothing left


def test_events_carry_no_personal_data(borrower: Api, app):
    captured = []
    app.state.relay.subscribe("*", captured.append)
    a = borrower.create()
    fill_complete(borrower, a["id"])
    borrower.submit(a["id"])
    app.state.relay.run_once()
    text = repr(captured)
    assert PAN not in text and MOBILE not in text and "Rahul" not in text


# ------------------------------------------------------------------ housekeeping
def test_stale_drafts_expire(borrower: Api, app, staff: Api):
    a = borrower.create()
    assert app.state.intake.expire_stale_drafts() == 0
    expired = app.state.intake.expire_stale_drafts(now=utcnow() + timedelta(days=31))
    assert expired == 1
    got = borrower.get(a["id"])
    assert got["status"] == "EXPIRED" and got["allowed_actions"] == []
    assert staff.call("GET", "/api/v1/queue/counts").json()["EXPIRED"] == 1


def test_keyset_pagination_walks_all_rows_once(borrower: Api):
    ids = {borrower.create()["id"] for _ in range(7)}
    seen, cursor = [], None
    while True:
        url = "/api/v1/applications?limit=3" + (f"&cursor={cursor}" if cursor else "")
        page = borrower.call("GET", url).json()
        seen += [i["id"] for i in page["items"]]
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert len(seen) == 7 and set(seen) == ids
    assert seen == sorted(seen, reverse=True)  # UUIDv7: newest first == id order
    assert borrower.call("GET", "/api/v1/applications?cursor=garbage").status_code == 422


def test_unknown_application_is_404(borrower: Api):
    assert borrower.call("GET", f"/api/v1/applications/{uuid.uuid4()}").status_code == 404
