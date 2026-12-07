"""Registers and MIS for inspection (docs/14 §4): sanction register, decision MIS, confirmed-fraud register.

One indexed range query per report and one pass over its rows; TAT percentiles by sorting the
k durations: O(k log k). CSV is RFC 4180 with a UTF-8 BOM so spreadsheet tools read ₹ correctly.
"""

from __future__ import annotations

import csv
import io
from collections import Counter
from datetime import date, datetime, time, timedelta
from typing import Any

from sqlalchemy import select

from app.core.auth import Principal
from app.core.db import Database
from app.core.errors import Forbidden, Unprocessable
from app.core.time import IST
from app.decision.models import CreditDecision
from app.fraud.models import FraudAssessment, FraudReview
from app.intake.models import Application
from app.sanction.models import SanctionPackage
from app.workbench.models import WorkItem

MAX_ROWS = 50_000
REPORTS = ("sanction-register", "decision-mis", "fraud-register")


def _range(d_from: date, d_to: date) -> tuple[datetime, datetime]:
    if d_to < d_from:
        raise Unprocessable("date_to must be on or after date_from.")
    if (d_to - d_from).days > 366:
        raise Unprocessable("Choose a range of at most one year.")
    return datetime.combine(d_from, time.min, IST), datetime.combine(d_to + timedelta(days=1), time.min, IST)


def percentile(sorted_vals: list[float], q: float) -> float | None:
    """Linear interpolation between closest ranks (same as numpy's default)."""
    if not sorted_vals:
        return None
    pos = (len(sorted_vals) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(sorted_vals) - 1)
    return round(sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo), 2)


def to_csv(rows: list[dict[str, Any]]) -> str:
    buf = io.StringIO()
    if rows:
        w = csv.DictWriter(buf, fieldnames=list(rows[0].keys()), lineterminator="\r\n")
        w.writeheader()
        for r in rows:
            w.writerow({k: ("" if v is None else v) for k, v in r.items()})
    return "﻿" + buf.getvalue()


def _rs(paise: int | None) -> str | None:
    return None if paise is None else f"{paise / 100:.2f}"


class ReportService:
    def __init__(self, db: Database) -> None:
        self.db = db

    def run(self, p: Principal, name: str, d_from: date, d_to: date) -> dict[str, Any]:
        if not p.is_staff:
            raise Forbidden("Reports are available to staff only.")
        if name not in REPORTS:
            raise Unprocessable(f"Unknown report. Choose one of {', '.join(REPORTS)}.")
        start, end = _range(d_from, d_to)
        fn = {"sanction-register": self._sanctions, "decision-mis": self._mis, "fraud-register": self._fraud}[name]
        with self.db.session() as s:
            out = fn(s, start, end)
        return {"report": name, "from": d_from.isoformat(), "to": d_to.isoformat(), **out}

    def _sanctions(self, s, start, end) -> dict[str, Any]:
        rows = []
        q = (select(SanctionPackage, Application, CreditDecision).join(Application, Application.id == SanctionPackage.application_id)
             .join(CreditDecision, CreditDecision.id == SanctionPackage.decision_id)
             .where(SanctionPackage.issued_at >= start, SanctionPackage.issued_at < end).order_by(SanctionPackage.issued_at).limit(MAX_ROWS))
        for pkg, app, dec in s.execute(q):
            a = pkg.document["kfs"]["part_a"]
            rows.append({"case_no": app.case_no, "borrower": app.primary_name, "product": app.product, "amount": _rs(a["loan_amount"]),
                         "rate_pa": a["interest"]["effective_rate"], "tenure_months": a["tenure_months"], "emi": _rs(a["emi"]), "apr": a["apr"],
                         "net_disbursed": _rs(a["net_disbursed"]), "authority": dec.authority, "channel": dec.channel,
                         "issued_at": pkg.issued_at.isoformat(), "signed_at": pkg.signed_at.isoformat() if pkg.signed_at else None,
                         "status": pkg.status, "conditions": len(pkg.document["letter"]["conditions_precedent"]), "pdf_sha256": pkg.pdf_sha256})
        total = sum(pkg_amount for pkg_amount in (int(round(float(r["amount"]) * 100)) for r in rows))
        return {"rows": rows, "count": len(rows), "total_sanctioned": _rs(total)}

    def _mis(self, s, start, end) -> dict[str, Any]:
        q = (select(CreditDecision, Application, WorkItem.sla_met).join(Application, Application.id == CreditDecision.application_id)
             .outerjoin(WorkItem, WorkItem.application_id == CreditDecision.application_id)
             .where(CreditDecision.created_at >= start, CreditDecision.created_at < end).limit(MAX_ROWS))
        outcome, channel, authority, grade, reasons = Counter(), Counter(), Counter(), Counter(), Counter()
        tat, amounts, sla = [], [], Counter()
        for dec, app, met in s.execute(q):
            outcome[dec.outcome] += 1
            channel[dec.channel] += 1
            authority[dec.authority] += 1
            grade[((dec.evidence or {}).get("risk") or {}).get("grade") or "—"] += 1
            if dec.outcome == "DECLINED":
                for r in dec.reasons:
                    if r.get("code") != "OFFICER_NOTE":
                        reasons[r.get("title") or r.get("code")] += 1
                if not [r for r in dec.reasons if r.get("code") != "OFFICER_NOTE"]:
                    reasons["Judgement decline"] += 1
            if dec.outcome == "APPROVED" and dec.amount_paise:
                amounts.append(dec.amount_paise)
            if app.submitted_at:
                tat.append((dec.created_at - app.submitted_at).total_seconds() / 3600)
            if met is not None:
                sla["met" if met else "missed"] += 1
        tat.sort()
        n = sum(outcome.values())
        rows = [{"metric": "decisions", "value": n}, {"metric": "approved", "value": outcome["APPROVED"]}, {"metric": "declined", "value": outcome["DECLINED"]},
                {"metric": "approval_rate_pct", "value": round(100 * outcome["APPROVED"] / n, 1) if n else None},
                {"metric": "straight_through", "value": channel["STP"]},
                {"metric": "amount_approved_total", "value": _rs(sum(amounts))},
                {"metric": "tat_hours_median", "value": percentile(tat, 0.5)}, {"metric": "tat_hours_p90", "value": percentile(tat, 0.9)},
                {"metric": "sla_met_pct", "value": round(100 * sla["met"] / (sla["met"] + sla["missed"]), 1) if sla else None}]
        return {"rows": rows, "by_outcome": dict(outcome), "by_channel": dict(channel), "by_authority": dict(authority), "by_grade": dict(sorted(grade.items())),
                "decline_reasons": dict(reasons.most_common(10)), "count": n}

    def _fraud(self, s, start, end) -> dict[str, Any]:
        q = (select(FraudReview, Application).join(Application, Application.id == FraudReview.application_id)
             .where(FraudReview.decision == "CONFIRMED", FraudReview.created_at >= start, FraudReview.created_at < end)
             .order_by(FraudReview.created_at).limit(MAX_ROWS))
        rows = []
        for rev, app in s.execute(q):
            fa = s.get(FraudAssessment, rev.assessment_id)
            rows.append({"case_no": app.case_no, "borrower": app.primary_name, "amount": _rs(app.amount_paise), "product": app.product,
                         "confirmed_at": rev.created_at.isoformat(), "confirmed_by": rev.reviewer, "fraud_score": fa.score if fa else None,
                         "signals": "; ".join(x["title"] for x in (fa.signals if fa else [])), "note": rev.note, "application_status": app.status})
        return {"rows": rows, "count": len(rows)}
