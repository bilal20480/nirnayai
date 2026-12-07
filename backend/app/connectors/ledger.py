"""Unified bank ledger for AA-fetched and uploaded statements (docs/04 §3.1, §3.3).

* Account identity across sources: HMAC(account number) — no number stored in clear.
* Transaction identity: SHA-256(date | direction | amount | balance). The same transaction
  from an uploaded PDF and from AA gets the same key, so a UNIQUE(account, key) index makes
  ingestion idempotent and prevents double-counted income: O(log n) per row.
* Monthly aggregates: one GROUP BY over (account_id, txn_date).
"""

from __future__ import annotations

import hashlib
import re
import uuid
from datetime import date
from typing import Any, Iterable

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.connectors.models import FinAccount, FinTransaction

SALARY = re.compile(r"\b(sal|salary|payroll)\b", re.I)
EMI = re.compile(r"\b(emi|ach d|nach|ecs|loan)\b", re.I)
BOUNCE = re.compile(r"(return|bounce|insufficient|dishonour)", re.I)


def txn_key(d: date, direction: str, amount_paise: int, balance_paise: int | None) -> str:
    return hashlib.sha256(f"{d.isoformat()}|{direction}|{amount_paise}|{balance_paise}".encode()).hexdigest()


def upsert_account(s: Session, *, application_id: uuid.UUID, applicant_id: uuid.UUID, account_hmac: str, masked: str,
                   bank: str | None, ifsc: str | None, account_type: str | None, holder: str | None, source: str,
                   summary: dict[str, Any] | None = None) -> FinAccount:
    acct = s.scalar(select(FinAccount).where(FinAccount.applicant_id == applicant_id, FinAccount.account_hmac == account_hmac))
    if acct is None:
        acct = FinAccount(application_id=application_id, applicant_id=applicant_id, account_hmac=account_hmac, masked_number=masked,
                          bank=bank, ifsc=ifsc, account_type=account_type, holder_name=holder, sources=[source], summary=summary)
        s.add(acct)
        s.flush()
    else:
        acct.bank = acct.bank or bank
        acct.ifsc = acct.ifsc or ifsc
        acct.account_type = acct.account_type or account_type
        acct.holder_name = acct.holder_name or holder
        if source not in (acct.sources or []):
            acct.sources = [*(acct.sources or []), source]
        if summary:
            acct.summary = {**(acct.summary or {}), **summary}
    return acct


def ingest(s: Session, account: FinAccount, rows: Iterable[dict[str, Any]], source: str) -> tuple[int, int]:
    """Batch INSERT … ON CONFLICT (account_id, txn_key) DO NOTHING. Returns (inserted, duplicates).
    The unique index does the dedupe: O(log n) per row, no pre-scan, safe under concurrency."""
    if s.get_bind().dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert
    values = []
    for r in rows:
        values.append({"id": uuid.uuid7(), "account_id": account.id, "txn_key": txn_key(r["date"], r["direction"], r["amount"], r.get("balance")),
                       "txn_date": r["date"], "amount_paise": r["amount"], "direction": r["direction"], "balance_paise": r.get("balance"),
                       "mode": r.get("mode"), "narration": (r.get("narration") or "")[:300], "reference": r.get("reference"), "source": source})
    if not values:
        return 0, 0
    # one prepared statement executed for all rows (executemany): no per-chunk SQL compilation
    stmt = insert(FinTransaction).on_conflict_do_nothing(index_elements=["account_id", "txn_key"])
    before = s.scalar(select(func.count()).select_from(FinTransaction).where(FinTransaction.account_id == account.id))
    s.execute(stmt, values)
    after = s.scalar(select(func.count()).select_from(FinTransaction).where(FinTransaction.account_id == account.id))
    inserted = after - before
    return inserted, len(values) - inserted


def monthly(s: Session, account_ids: list[uuid.UUID]) -> list[dict[str, Any]]:
    """Per account and month: credits, debits, salary-like credits, EMI-like debits, bounces,
    lowest balance — in one SQL GROUP BY."""
    if not account_ids:
        return []
    dialect = s.get_bind().dialect.name
    month = func.strftime("%Y-%m", FinTransaction.txn_date) if dialect == "sqlite" else func.to_char(FinTransaction.txn_date, "YYYY-MM")
    credit = case((FinTransaction.direction == "CREDIT", FinTransaction.amount_paise), else_=0)
    debit = case((FinTransaction.direction == "DEBIT", FinTransaction.amount_paise), else_=0)
    rows = s.execute(
        select(FinTransaction.account_id, month.label("m"), func.sum(credit), func.sum(debit), func.count(),
               func.min(FinTransaction.balance_paise))
        .where(FinTransaction.account_id.in_(account_ids))
        .group_by(FinTransaction.account_id, month).order_by(FinTransaction.account_id, month)
    ).all()
    # pattern-based columns need the narration; a second grouped pass over the same index
    pats = s.execute(select(FinTransaction.account_id, month, FinTransaction.direction, FinTransaction.amount_paise, FinTransaction.narration)
                     .where(FinTransaction.account_id.in_(account_ids))).all()
    extra: dict[tuple, dict[str, int]] = {}
    for acct, m, direction, amount, narration in pats:
        e = extra.setdefault((acct, m), {"salary": 0, "emi": 0, "bounces": 0})
        if direction == "CREDIT" and SALARY.search(narration):
            e["salary"] += amount
        if direction == "DEBIT" and EMI.search(narration) and not BOUNCE.search(narration):
            e["emi"] += amount
        if BOUNCE.search(narration):
            e["bounces"] += 1
    return [{"account_id": str(a), "month": m, "credits": c or 0, "debits": d or 0, "count": n, "min_balance": mb,
             **extra.get((a, m), {"salary": 0, "emi": 0, "bounces": 0})} for a, m, c, d, n, mb in rows]


def parse_rebit_deposit(fi: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    acc = fi["account"]
    summary = acc.get("Summary", {})
    txns = []
    for t in acc.get("Transactions", {}).get("Transaction", []):
        txns.append({"date": date.fromisoformat(t["valueDate"]), "direction": t["type"], "amount": round(float(t["amount"]) * 100),
                     "balance": round(float(t["currentBalance"]) * 100), "mode": t.get("mode"), "narration": t.get("narration", ""),
                     "reference": t.get("txnId")})
    holder = (acc.get("Profile", {}).get("Holders", {}).get("Holder") or [{}])[0]
    meta = {"masked": acc.get("maskedAccNumber"), "ifsc": summary.get("ifscCode"), "type": summary.get("type"),
            "holder": holder.get("name"), "current_balance": summary.get("currentBalance"), "status": summary.get("status")}
    return meta, txns
