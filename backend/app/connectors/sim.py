"""Deterministic simulators for AA FIPs, a credit bureau, a GSP and the income-tax AIS.

They produce data in the real formats (ReBIT deposit FI JSON, CIBIL-style tradelines with a
36-month DPD grid, GSTR-3B rows, AIS TDS rows) from the fictional registry, seeded by PAN so
every run gives the same data. Real adapters replace them by config (docs/04).
"""

from __future__ import annotations

import hashlib
import random
from datetime import date, timedelta
from typing import Any

from app.kyc.providers import Registry


def _months_back(today: date, n: int) -> list[date]:
    out, y, m = [], today.year, today.month
    for _ in range(n):
        out.append(date(y, m, 1))
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    return out[::-1]


class SimFip:
    """Builds ReBIT `deposit` FI data (Profile, Summary, Transactions) for the persona's account."""

    def __init__(self, registry: Registry) -> None:
        self.registry = registry

    def linked_accounts(self, pan: str) -> list[dict[str, Any]]:
        p = self.registry.by_pan.get(pan) or {}
        b = (p.get("finance") or {}).get("bank")
        if not b:
            return []
        return [{"linkRefNumber": f"LRN-{pan}-1", "fipId": b["fip"], "maskedAccNumber": "X" * (len(b["number"]) - 4) + b["number"][-4:],
                 "accType": b["type"], "fiType": "DEPOSIT", "bank": b["bank"]}]

    def fi_data(self, pan: str, date_from: date, date_to: date) -> dict[str, Any]:
        p = self.registry.by_pan[pan]
        f = p["finance"]
        b = f["bank"]
        rng = random.Random(pan)
        balance = rng.randint(80_000, 250_000) * 100
        opening = balance
        txns: list[dict[str, Any]] = []
        n = 0

        # Balances are generated over a fixed 24-month history and *then* filtered, so the same
        # transaction always carries the same running balance whatever date range is requested
        # (as with a real bank).
        def add(d: date, kind: str, amount: int, mode: str, narration: str) -> None:
            nonlocal balance, n, opening
            if d > date_to:
                return
            balance = balance + amount if kind == "CREDIT" else balance - amount
            n += 1
            if d < date_from:
                opening = balance
                return
            txns.append({"txnId": f"{pan[-4:]}{d:%Y%m%d}{n:04d}", "type": kind, "mode": mode, "amount": f"{amount / 100:.2f}",
                         "currentBalance": f"{balance / 100:.2f}", "transactionTimestamp": f"{d.isoformat()}T10:{n % 60:02d}:00+05:30",
                         "valueDate": d.isoformat(), "narration": narration, "reference": f"REF{n:06d}"})

        months = _months_back(date_to, 24)
        for m in months:
            if f.get("salary_net"):
                add(m.replace(day=1), "CREDIT", f["salary_net"] * 100, "NEFT", f"SALARY {f.get('employer', 'EMPLOYER')} {m:%b%Y}".upper())
            if f.get("monthly_turnover"):
                for k in range(8):  # business receipts through the month
                    add(m.replace(day=2 + 3 * k), "CREDIT", int(f["monthly_turnover"] / 8 * rng.uniform(0.85, 1.15)) * 100, "NEFT",
                        f"NEFT CR {rng.choice(['ASHOK STORES', 'GANESH AGENCIES', 'RIDDHI MART', 'SAI TRADERS'])}")
                add(m.replace(day=26), "DEBIT", int(f["monthly_turnover"] * 0.7) * 100, "RTGS", "RTGS DR SUPPLIER PAYMENT")
            for e in f.get("emis", []):
                add(m.replace(day=5), "DEBIT", e["emi"] * 100, "ACH", f"ACH D {e['lender'].upper()} EMI")
            for d in (8, 14, 19, 23):
                add(m.replace(day=d), "DEBIT", rng.randint(1500, 12000) * 100, "UPI", f"UPI/{rng.choice(['GROCERY', 'FUEL', 'PHARMACY', 'ELECTRICITY', 'RESTAURANT'])}")
            add(m.replace(day=10), "DEBIT", rng.randint(15000, 25000) * 100, "NEFT", "RENT TRANSFER")
            if f.get("bounce_month") == m.month:
                add(m.replace(day=6), "DEBIT", 59000, "OTHERS", "ACH RETURN CHARGES INSUFFICIENT FUNDS")
        return {"account": {"type": "deposit", "maskedAccNumber": "X" * (len(b["number"]) - 4) + b["number"][-4:],
                            "linkedAccRef": f"LRN-{pan}-1", "version": "2.0",
                            "Profile": {"Holders": {"type": "SINGLE", "Holder": [{"name": p["name"], "pan": pan, "mobile": p.get("mobile")}]}},
                            "Summary": {"currentBalance": f"{balance / 100:.2f}", "currency": "INR", "type": b["type"], "ifscCode": b["ifsc"],
                                        "branch": "MAIN", "status": "ACTIVE", "openingDate": "2015-06-01"},
                            "Transactions": {"startDate": date_from.isoformat(), "endDate": date_to.isoformat(), "Transaction": txns},
                            "_opening_balance": f"{opening / 100:.2f}", "_number": b["number"], "_bank": b["bank"]}}


def _grid(months: int, late_at: int | None = None, code: str = "030", reported_from: int = 0) -> list[str]:
    """Newest month first. 'XXX' = not reported."""
    g = []
    for i in range(36):
        if i >= months:
            g.append("XXX")
        elif late_at is not None and i == late_at:
            g.append(code)
        else:
            g.append("000" if i >= reported_from else "000")
    return g


class SimBureau:
    name = "CIBIL-SIM"

    def __init__(self, registry: Registry) -> None:
        self.registry = registry

    def report(self, pan: str, today: date) -> dict[str, Any] | None:
        p = self.registry.by_pan.get(pan)
        if not p or "finance" not in p:
            return None
        f = p["finance"]
        tls = []
        for e in f.get("emis", []):
            opened = date.fromisoformat(e["opened"])
            age = (today.year - opened.year) * 12 + today.month - opened.month
            tls.append({"lender": e["lender"], "type": e["type"], "ownership": "INDIVIDUAL", "secured": e["type"] in ("AUTO_LOAN", "HOME_LOAN", "LAP"),
                        "sanctioned": e["sanctioned"], "outstanding": e["outstanding"], "emi": e["emi"], "opened": e["opened"], "closed": None,
                        "dpd": _grid(min(age, 36), e.get("late_months_ago"), e.get("late_dpd", "030")), "status": "ACTIVE"})
        for c in f.get("cards", []):
            tls.append({"lender": c["lender"], "type": "CREDIT_CARD", "ownership": "INDIVIDUAL", "secured": False, "sanctioned": c["limit"],
                        "outstanding": c["outstanding"], "emi": 0, "opened": c["opened"], "closed": None, "dpd": _grid(36), "status": "ACTIVE"})
        for c in f.get("closed", []):
            closed = date.fromisoformat(c["closed"])
            gap = (today.year - closed.year) * 12 + today.month - closed.month
            g = ["XXX"] * min(gap, 36) + ["000"] * max(0, 36 - gap)
            if c.get("late_months_ago") is not None and c["late_months_ago"] < 36:
                g[c["late_months_ago"]] = "030"
            if c.get("written_off") and gap < 36:
                g[gap] = "LSS"
            tls.append({"lender": c["lender"], "type": c["type"], "ownership": "INDIVIDUAL", "secured": False, "sanctioned": c["sanctioned"],
                        "outstanding": 0, "emi": 0, "opened": c["opened"], "closed": c["closed"], "dpd": g[:36],
                        "status": "WRITTEN_OFF" if c.get("written_off") else "CLOSED"})
        enquiries = [{"date": (today - timedelta(days=q["days_ago"])).isoformat(), "member": q["member"], "purpose": q["purpose"], "amount": q["amount"]}
                     for q in f.get("enquiries", [])]
        return {"bureau": self.name, "controlNumber": f"CN{int(hashlib.sha256(pan.encode()).hexdigest(), 16) % 10**10:010d}", "score": f.get("score"),
                "name": p["name"], "dob": p.get("dob"), "tradelines": tls, "enquiries": enquiries, "reportDate": today.isoformat()}


class SimGsp:
    name = "GSP-SIM"

    def __init__(self, registry: Registry) -> None:
        self.registry = registry

    def gstin_for(self, pan: str) -> str | None:
        return ((self.registry.by_pan.get(pan) or {}).get("finance") or {}).get("gstin")

    def returns(self, pan: str, today: date, months: int = 24) -> list[dict[str, Any]]:
        f = (self.registry.by_pan.get(pan) or {}).get("finance") or {}
        if not f.get("gstin"):
            return []
        rng = random.Random("gst" + pan)
        out = []
        late = set(f.get("late_filings", []))
        for i, m in enumerate(_months_back(today.replace(day=1) - timedelta(days=1), months)):
            due = (m.replace(day=28) + timedelta(days=4)).replace(day=20)
            delay = 18 if (months - 1 - i) in late else 0
            turnover = int(f["monthly_turnover"] * rng.uniform(0.85, 1.15) * (1 + 0.004 * i))
            for form, factor in (("GSTR3B", 1.0), ("GSTR1", 1.0 if i % 9 else 1.06)):
                out.append({"gstin": f["gstin"], "period": f"{m:%Y-%m}", "form": form, "taxable_turnover": int(turnover * factor),
                            "tax_paid": int(turnover * 0.18) if form == "GSTR3B" else 0, "due_on": due.isoformat(),
                            "filed_on": (due + timedelta(days=delay)).isoformat()})
        return out


class SimAis:
    name = "AIS-SIM"

    def __init__(self, registry: Registry) -> None:
        self.registry = registry

    def credits(self, pan: str, today: date) -> list[dict[str, Any]]:
        f = (self.registry.by_pan.get(pan) or {}).get("finance") or {}
        if not f.get("salary_gross"):
            return []
        out = []
        fy_end = today.year if today.month > 3 else today.year - 1
        for k in (1, 0):
            ay = f"{fy_end - k}-{(fy_end - k + 1) % 100:02d}"
            annual = f["salary_gross"] * 12
            out.append({"assessment_year": ay, "deductor_tan": f.get("employer_tan", "XXXX00000X"), "deductor_name": f["employer"],
                        "section": "192", "amount_paid": annual, "tds": int(annual * 0.118)})
        return out
