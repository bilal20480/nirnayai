"""Performance checks on a realistic volume (1 lakh applications by default).

Run alone:  pytest tests/test_performance.py -s
Set NIRNAY_PERF_ROWS to change the volume.
"""

import os
import statistics
import time
import uuid
from datetime import timedelta

from sqlalchemy import insert, text

from app.core.time import utcnow
from app.intake.models import Applicant, Application, StatusCount
from tests.conftest import Api

ROWS = int(os.environ.get("NIRNAY_PERF_ROWS", "100000"))


def _seed(app, rows: int) -> None:
    now = utcnow()
    statuses = ["DRAFT", "SUBMITTED", "IN_PROCESSING", "WITHDRAWN"]
    apps, people = [], []
    for i in range(rows):
        app_id = uuid.uuid7()
        st = statuses[i % 4]
        apps.append({
            "id": app_id, "case_no": f"NIR-2025-{i:06d}", "owner_id": f"user-{i % 5000}", "channel": "WEB",
            "product": "HOME_LOAN", "purpose": "PURCHASE_BUILDER", "amount_paise": 5_000_000_00, "tenure_months": 240,
            "property": {}, "status": st, "version": 1, "primary_name": f"Applicant {i}",
            "created_at": now - timedelta(seconds=rows - i), "updated_at": now,
        })
        people.append({"id": uuid.uuid7(), "application_id": app_id, "role": "PRIMARY", "position": 0,
                       "personal": {}, "employment": {}, "financials": {}, "pan_hmac": f"{i:064x}",
                       "created_at": now, "updated_at": now})
    with app.state.db.session() as s:
        for chunk in range(0, rows, 10_000):
            s.execute(insert(Application), apps[chunk:chunk + 10_000])
            s.execute(insert(Applicant), people[chunk:chunk + 10_000])
        for st in statuses:
            s.execute(text("UPDATE status_counts SET count = count + :n WHERE status = :s"), {"n": rows // 4, "s": st})
        s.execute(text("ANALYZE"))


def _p95(samples: list[float]) -> float:
    return statistics.quantiles(samples, n=20)[18] * 1000  # ms


def test_queue_and_autosave_stay_fast_at_volume(app, staff: Api, borrower: Api):
    _seed(app, ROWS)

    # 1. deep keyset paging: walk 50 pages, every page should cost the same
    times, cursor = [], None
    for _ in range(50):
        url = "/api/v1/applications?status=SUBMITTED&limit=50" + (f"&cursor={cursor}" if cursor else "")
        t = time.perf_counter()
        page = staff.call("GET", url).json()
        times.append(time.perf_counter() - t)
        cursor = page["next_cursor"]
    first_pages, last_pages = statistics.mean(times[:5]), statistics.mean(times[-5:])
    print(f"\nqueue page p95 {_p95(times):.1f} ms over {ROWS:,} rows; first {first_pages*1000:.1f} ms, 50th {last_pages*1000:.1f} ms")
    assert _p95(times) < 50
    assert last_pages < first_pages * 3  # no growth with depth (OFFSET would grow linearly)

    # 2. the query plan uses the composite index, not a scan
    with app.state.db.session() as s:
        plan = " ".join(r[3] for r in s.execute(text(
            "EXPLAIN QUERY PLAN SELECT id FROM applications WHERE status='SUBMITTED' "
            "AND (created_at, id) < ('2100-01-01', 'z') ORDER BY created_at DESC, id DESC LIMIT 51")))
    print("plan:", plan)
    assert "ix_app_status_created" in plan and "SCAN applications" not in plan

    # 3. PAN blind-index lookup
    t = time.perf_counter()
    with app.state.db.session() as s:
        hit = s.execute(text("SELECT application_id FROM applicants WHERE pan_hmac = :h"), {"h": f"{ROWS - 1:064x}"}).all()
    lookup_ms = (time.perf_counter() - t) * 1000
    print(f"blind-index lookup {lookup_ms:.2f} ms")
    assert len(hit) == 1 and lookup_ms < 20

    # 4. autosave latency on a big table
    a = borrower.create()
    saves = []
    for i in range(40):
        t = time.perf_counter()
        r = borrower.patch(a["id"], "loan", {"amount": str(1_000_000 + i)})
        saves.append(time.perf_counter() - t)
        assert r.status_code == 200
    print(f"autosave p95 {_p95(saves):.1f} ms")
    assert _p95(saves) < 30

    # 5. queue totals read S rows, not COUNT(*)
    t = time.perf_counter()
    counts = staff.call("GET", "/api/v1/queue/counts").json()
    print(f"counts {(time.perf_counter() - t) * 1000:.1f} ms -> {counts}")
    assert counts["SUBMITTED"] == ROWS // 4

    assert StatusCount  # imported for clarity of what is being measured


def test_document_lookups_stay_fast_at_volume(app, borrower):
    """1 lakh stored pages / jobs: near-duplicate search and job claiming stay O(log n)."""
    import random

    from app.documents import dedupe
    from app.documents.models import Document, DocumentPage, Job

    rng = random.Random(1)
    a = borrower.create()
    now = utcnow()
    docs, pages, jobs, hashes = [], [], [], []
    for i in range(ROWS):
        did = uuid.uuid7()
        h = rng.getrandbits(64)
        hashes.append(h)
        b = dedupe.bands(h)
        docs.append({"id": did, "application_id": uuid.UUID(a["id"]), "checklist_code": "PAN_CARD", "status": "VERIFIED",
                     "source": "UPLOAD", "original_name": "x", "media_type": "image/png", "size": 1, "page_count": 1,
                     "upload_sha256": f"{i:064x}", "uploaded_by": "seed", "version": 1, "created_at": now, "updated_at": now})
        pages.append({"id": uuid.uuid7(), "document_id": did, "page_no": 1, "method": "OCR", "width": 1, "height": 1,
                      "dhash": dedupe.to_signed(h), "band0": b[0], "band1": b[1], "band2": b[2], "band3": b[3]})
        jobs.append({"id": uuid.uuid7(), "kind": "process_document", "document_id": did, "status": "DONE", "priority": 5,
                     "attempts": 1, "created_at": now})
    with app.state.db.session() as s:
        for c in range(0, ROWS, 10_000):
            s.execute(insert(Document), docs[c:c + 10_000])
            s.execute(insert(DocumentPage), pages[c:c + 10_000])
            s.execute(insert(Job), jobs[c:c + 10_000])
        s.execute(text("ANALYZE"))

    target = hashes[ROWS // 2] ^ 0b101  # 2 bits away from a stored page
    cipher = app.state.container.cipher
    t = time.perf_counter()
    with app.state.db.session() as s:
        found = dedupe.near_duplicates(s, cipher, target, "", uuid.uuid4())
    fast_ms = (time.perf_counter() - t) * 1000
    t = time.perf_counter()
    brute = [i for i, h in enumerate(hashes) if dedupe.hamming(h, target) <= dedupe.MAX_BITS]
    brute_ms = (time.perf_counter() - t) * 1000
    print(f"\nnear-duplicate lookup over {ROWS:,} pages: indexed {fast_ms:.1f} ms vs full scan {brute_ms:.1f} ms")
    assert len(found) == len(brute) == 1 and fast_ms < 50

    q = app.state.container.queue
    t = time.perf_counter()
    assert q.claim() is None  # 1 lakh finished jobs: claim must not scan them
    claim_ms = (time.perf_counter() - t) * 1000
    print(f"job claim with {ROWS:,} finished jobs: {claim_ms:.1f} ms")
    assert claim_ms < 20


def test_sanctions_screening_at_volume():
    """1 lakh watchlist names: blocked search stays in milliseconds."""
    import random

    from app.kyc.screening import Entry, NameIndex

    rng = random.Random(3)
    first = "rahul amit priya anita suresh mohammed abdul imran sanjay vikram deepak kavita ravi arjun farhan zubair hafiz osman".split()
    last = "sharma verma khan qureshi patel desai singh gupta reddy iyer nair ansari siddiqui malik hussain rahman joshi mehta".split()
    entries = [Entry(str(i), "T", "INDIVIDUAL", [f"{rng.choice(first)} {rng.choice(last)} " +
                     "".join(rng.choice("abcdefgikmnoprstuvz") for _ in range(rng.randint(5, 8)))], [], None) for i in range(ROWS)]
    entries.append(Entry("TARGET", "UNSC", "INDIVIDUAL", ["Hafiz Muhammad Saeed"], ["1950"], None))
    t = time.perf_counter()
    idx = NameIndex(entries)
    build = time.perf_counter() - t
    times = []
    for q in ("Hafiz Mohammed Saeed", "SAEED HAFIZ MOHAMMAD", "Hafiz Muhammad Sayeed"):
        t = time.perf_counter()
        top = idx.search(q, "1950-01-01")[0]
        times.append((time.perf_counter() - t) * 1000)
        assert top["ref"] == "TARGET" and top["potential"], q
    print(f"\nscreening {ROWS:,} names: index build {build:.2f} s, queries {', '.join(f'{x:.1f}' for x in times)} ms")
    assert max(times) < 50


def test_ledger_ingest_and_monthly_at_volume(app, borrower):
    """1 lakh transactions: idempotent re-ingest (all duplicates) and monthly aggregation."""
    from datetime import date as _date, timedelta as _td

    from app.connectors import ledger as LG

    a = borrower.create()
    aid = uuid.UUID(borrower.get(a["id"])["applicants"][0]["id"])
    rows, bal, d0 = [], 10_000_000, _date(2024, 1, 1)
    for i in range(ROWS):
        amt = 1000 + (i % 977) * 13
        direction = "CREDIT" if i % 3 == 0 else "DEBIT"
        bal = bal + amt if direction == "CREDIT" else bal - amt
        rows.append({"date": d0 + _td(days=i // 140), "direction": direction, "amount": amt, "balance": bal, "narration": f"TXN {i}"})
    with app.state.db.session() as s:
        acct = LG.upsert_account(s, application_id=uuid.UUID(a["id"]), applicant_id=aid, account_hmac="h" * 64, masked="XXXX1",
                                 bank="Test", ifsc=None, account_type=None, holder=None, source="AA")
        t = time.perf_counter()
        ins, dup = LG.ingest(s, acct, rows, "AA")
        first = time.perf_counter() - t
    with app.state.db.session() as s:
        acct = s.get(type(acct), acct.id)
        t = time.perf_counter()
        ins2, dup2 = LG.ingest(s, acct, rows, "DOCUMENT")
        again = time.perf_counter() - t
        t = time.perf_counter()
        months = LG.monthly(s, [acct.id])
        agg = time.perf_counter() - t
    print(f"\nledger {ROWS:,} rows: first ingest {first:.2f} s, re-ingest (all duplicates) {again:.2f} s, monthly aggregation {agg * 1000:.0f} ms over {len(months)} months")
    assert ins == ROWS and dup == 0 and ins2 == 0 and dup2 == ROWS
    assert sum(m["count"] for m in months) == ROWS
