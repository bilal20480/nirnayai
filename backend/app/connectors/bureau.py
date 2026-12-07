"""Credit report normalisation and derived features (docs/04 §3.4). One pass: O(a·36)."""

from __future__ import annotations

from datetime import date
from typing import Any

SEVERE = {"SUB": 90, "DBT": 120, "LSS": 180, "WOF": 180}


def dpd_value(code: str) -> int | None:
    """'000'→0, '030'→30, 'XXX'→None (not reported), 'STD'→0, 'SMA'→30, 'SUB'/'DBT'/'LSS'→severe."""
    c = code.strip().upper()
    if c in ("XXX", "", "NA"):
        return None
    if c.isdigit():
        return int(c)
    if c == "STD":
        return 0
    if c.startswith("SMA"):
        return 30
    return SEVERE.get(c, 0)


def features(report: dict[str, Any], today: date) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    tls = []
    f = {"score": report.get("score"), "live_accounts": 0, "total_emi": 0, "unsecured_outstanding": 0, "total_outstanding": 0,
         "max_dpd_12m": 0, "max_dpd_24m": 0, "accounts_30p_12m": 0, "accounts_90p_24m": 0, "written_off": 0, "settled": 0,
         "card_limit": 0, "card_balance": 0, "oldest_account_months": 0}
    for t in report["tradelines"]:
        vals = [dpd_value(c) for c in t["dpd"]]
        m12 = max((v for v in vals[:12] if v is not None), default=0)
        m24 = max((v for v in vals[:24] if v is not None), default=0)
        status = t["status"]
        if any(c in ("LSS", "WOF") for c in t["dpd"]) or status == "WRITTEN_OFF":
            status = "WRITTEN_OFF"
            f["written_off"] += 1
        if status == "SETTLED":
            f["settled"] += 1
        live = t.get("closed") is None
        if live:
            f["live_accounts"] += 1
            f["total_emi"] += t.get("emi") or 0
            f["total_outstanding"] += t["outstanding"]
            if not t["secured"]:
                f["unsecured_outstanding"] += t["outstanding"]
        if t["type"] == "CREDIT_CARD" and live:
            f["card_limit"] += t["sanctioned"]
            f["card_balance"] += t["outstanding"]
        f["max_dpd_12m"] = max(f["max_dpd_12m"], m12)
        f["max_dpd_24m"] = max(f["max_dpd_24m"], m24)
        f["accounts_30p_12m"] += m12 >= 30
        f["accounts_90p_24m"] += m24 >= 90
        opened = date.fromisoformat(t["opened"])
        f["oldest_account_months"] = max(f["oldest_account_months"], (today.year - opened.year) * 12 + today.month - opened.month)
        tls.append({**t, "max_dpd_12m": m12, "max_dpd_24m": m24, "status": status})
    enq = [date.fromisoformat(e["date"]) for e in report.get("enquiries", [])]
    f["enquiries_3m"] = sum((today - d).days <= 92 for d in enq)
    f["enquiries_6m"] = sum((today - d).days <= 183 for d in enq)
    f["card_utilisation"] = round(f["card_balance"] / f["card_limit"], 3) if f["card_limit"] else None
    return f, tls
