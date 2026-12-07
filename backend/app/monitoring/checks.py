"""The three monitors (docs/15 §2–4). Each returns (report, conditions); a condition becomes an alert."""

from __future__ import annotations

import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select

from app.connectors import ledger as LG
from app.connectors.models import CreditReport, FinAccount
from app.core.time import utcnow
from app.decision.models import CreditDecision
from app.documents.models import Document, Job
from app.fraud.models import FraudAssessment, FraudReview
from app.intake.models import Application, OutboxEvent
from app.monitoring import drift as DR
from app.monitoring import policy as MP
from app.property.models import PropertyCheck
from app.risk.models import RiskAssessment
from app.rules.models import RuleEvaluation
from app.workbench.models import WorkItem


@dataclass
class Condition:
    scope: str          # MODEL | OPS | LOAN
    code: str
    subject: str
    severity: str       # AMBER | RED
    title: str
    detail: dict[str, Any] = field(default_factory=dict)
    application_id: uuid.UUID | None = None

    @property
    def fingerprint(self) -> str:
        return f"{self.scope}|{self.code}|{self.subject}"


# ---------------------------------------------------------------------------- model drift
def model(s, artifact: dict[str, Any], window_days: int = MP.WINDOW_DAYS, now: datetime | None = None) -> tuple[dict[str, Any], list[Condition]]:
    now = now or utcnow()
    since = now - timedelta(days=window_days)
    latest = select(RiskAssessment.application_id, func.max(RiskAssessment.created_at).label("at")).where(
        RiskAssessment.created_at >= since).group_by(RiskAssessment.application_id).subquery()
    rows = s.scalars(select(RiskAssessment).join(latest, (latest.c.application_id == RiskAssessment.application_id)
                                                 & (latest.c.at == RiskAssessment.created_at))).all()
    n = len(rows)
    cuts = artifact["score_baseline"]["deciles"]
    counts = DR.score_bins([r.result["score"] for r in rows], cuts)
    score_psi = DR.psi([0.1] * 10, DR.shares(counts)) if n >= MP.MIN_SAMPLE else None
    chars = []
    for ch in artifact["characteristics"]:
        keys = [b["key"] for b in ch["bins"]]
        exp = DR.shares([b["n"] for b in ch["bins"]])
        act_counts = Counter()
        for r in rows:
            ln = next((x for x in r.result["lines"] if x["key"] == ch["key"]), None)
            if ln:
                act_counts[ln["bin"]] += 1
        act = DR.shares([act_counts.get(k, 0) for k in keys])
        value = DR.psi(exp, act) if n >= MP.MIN_SAMPLE else None
        chars.append({"key": ch["key"], "label": ch["label"], "csi": value, "band": DR.band(value, MP.PSI_MONITOR, MP.PSI_SHIFT),
                      "bins": [{"key": k, "label": b["label"], "expected": round(e, 4), "actual": round(a, 4)} for k, b, e, a in zip(keys, ch["bins"], exp, act)]})
    chars.sort(key=lambda c: -(c["csi"] or 0))
    grades = Counter(r.grade for r in rows)
    # weekly decision mix
    week0 = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    start = week0 - timedelta(weeks=MP.WEEKS - 1)
    weeks = [{"week": (start + timedelta(weeks=i)).date().isoformat(), "decisions": 0, "approved": 0, "stp": 0} for i in range(MP.WEEKS)]
    for created, outcome, channel in s.execute(select(CreditDecision.created_at, CreditDecision.outcome, CreditDecision.channel)
                                               .where(CreditDecision.created_at >= start)):
        i = min(MP.WEEKS - 1, max(0, (created - start).days // 7))
        weeks[i]["decisions"] += 1
        weeks[i]["approved"] += outcome == "APPROVED"
        weeks[i]["stp"] += channel == "STP"
    for w in weeks:
        w["approval_rate_pct"] = round(100 * w["approved"] / w["decisions"], 1) if w["decisions"] else None
    conds: list[Condition] = []
    sb = DR.band(score_psi, MP.PSI_MONITOR, MP.PSI_SHIFT)
    if sb in ("MONITOR", "SHIFT"):
        conds.append(Condition("MODEL", "SCORE_PSI", artifact["version"], "RED" if sb == "SHIFT" else "AMBER",
                               f"Score distribution has {'shifted' if sb == 'SHIFT' else 'moved'} from the training population", {"psi": score_psi, "n": n}))
    for c in chars:
        if c["band"] == "SHIFT":
            conds.append(Condition("MODEL", "CHARACTERISTIC_CSI", c["key"], "AMBER", f"Input '{c['label']}' has shifted", {"csi": c["csi"], "n": n}))
    done = [w for w in weeks[:-1] if w["decisions"] >= MP.MIN_WEEK]
    if len(done) >= 2 and abs(done[-1]["approval_rate_pct"] - done[-2]["approval_rate_pct"]) > MP.APPROVAL_JUMP_PP:
        conds.append(Condition("MODEL", "APPROVAL_RATE_JUMP", done[-1]["week"], "AMBER", "Approval rate changed sharply week on week",
                               {"from": done[-2]["approval_rate_pct"], "to": done[-1]["approval_rate_pct"]}))
    report = {"model_version": artifact["version"], "window_days": window_days, "sample": n, "min_sample": MP.MIN_SAMPLE,
              "score_psi": score_psi, "score_band": sb, "score_bins": [{"bin": i + 1, "expected": 0.1, "actual": round(a, 4)} for i, a in enumerate(DR.shares(counts))],
              "cuts": cuts, "characteristics": chars, "grades": dict(sorted(grades.items())), "weeks": weeks,
              "thresholds": {"monitor": MP.PSI_MONITOR, "shift": MP.PSI_SHIFT},
              "note": "Realised default performance (Gini, calibration) needs repayment data from the loan system."}
    return report, conds


# ---------------------------------------------------------------------------- operations
def ops(s, now: datetime | None = None) -> tuple[dict[str, Any], list[Condition]]:
    now = now or utcnow()
    oldest = s.scalar(select(func.min(OutboxEvent.created_at)).where(OutboxEvent.status == "PENDING"))
    day = now - timedelta(hours=24)
    times = sorted(x for x in s.scalars(select(Document.processing_ms).where(Document.created_at >= day, Document.processing_ms.is_not(None))))
    p90 = times[min(len(times) - 1, int(0.9 * len(times)))] / 1000 if times else 0.0
    open_items = s.scalar(select(func.count()).select_from(WorkItem).where(WorkItem.open.is_(True))) or 0
    overdue = s.scalar(select(func.count()).select_from(WorkItem).where(WorkItem.open.is_(True), WorkItem.sla_due_at < now,
                                                                         WorkItem.sla_paused_at.is_(None))) or 0
    metrics = {
        "outbox_lag_seconds": round((now - oldest).total_seconds(), 1) if oldest else 0.0,
        "outbox_pending": s.scalar(select(func.count()).select_from(OutboxEvent).where(OutboxEvent.status == "PENDING")) or 0,
        "dead_events": s.scalar(select(func.count()).select_from(OutboxEvent).where(OutboxEvent.status == "DEAD")) or 0,
        "jobs_queued": s.scalar(select(func.count()).select_from(Job).where(Job.status == "QUEUED")) or 0,
        "jobs_failed_24h": s.scalar(select(func.count()).select_from(Job).where(Job.status == "FAILED", Job.created_at >= day)) or 0,
        "doc_p90_seconds": round(p90, 2), "documents_24h": len(times),
        "open_cases": open_items, "overdue_cases": overdue, "overdue_share_pct": round(100 * overdue / open_items, 1) if open_items else 0.0,
    }
    conds = []
    status = {}
    for k, (amber, red) in MP.OPS.items():
        v = metrics[k]
        sev = "RED" if v > red else ("AMBER" if v > amber else None)
        status[k] = sev or "GREEN"
        if sev:
            conds.append(Condition("OPS", k.upper(), "system", sev, MP.OPS_TITLE[k], {"value": v, "amber": amber, "red": red}))
    return {"metrics": metrics, "status": status, "thresholds": {k: {"amber": a, "red": r} for k, (a, r) in MP.OPS.items()}}, conds


# ---------------------------------------------------------------------------- loan early warnings
def _worst_report(s, app: Application) -> dict[str, Any] | None:
    best = None
    for a in app.applicants:
        rep = s.scalar(select(CreditReport).where(CreditReport.applicant_id == a.id).order_by(CreditReport.pulled_at.desc()).limit(1))
        if rep is None:
            continue
        f = rep.features or {}
        cur = {"score": rep.score if a.role == "PRIMARY" else None, "dpd12": int(f.get("max_dpd_12m") or 0), "wo": int(f.get("written_off") or 0) + int(f.get("settled") or 0),
               "enq": int(f.get("enquiries_6m") or 0) if a.role == "PRIMARY" else None, "pulled_at": rep.pulled_at.isoformat()}
        if best is None:
            best = cur
        else:
            best = {"score": best["score"] if best["score"] is not None else cur["score"], "dpd12": max(best["dpd12"], cur["dpd12"]),
                    "wo": best["wo"] + cur["wo"], "enq": best["enq"] if best["enq"] is not None else cur["enq"], "pulled_at": max(best["pulled_at"], cur["pulled_at"])}
    return best


def loan(s, app: Application, today_month: str | None = None) -> tuple[dict[str, Any], list[Condition]]:
    dec = s.scalar(select(CreditDecision).where(CreditDecision.application_id == app.id))
    ref_ev = s.get(RuleEvaluation, uuid.UUID(dec.evidence["rules"]["id"])) if dec and (dec.evidence or {}).get("rules") else None
    ref = ref_ev.facts if ref_ev else {}
    signals: list[tuple[str, str, dict]] = []
    rep = _worst_report(s, app)
    if rep:
        r_score, r_dpd = ref.get("bureau.score"), ref.get("bureau.max_dpd_12m") or 0
        r_wo = (ref.get("bureau.written_off") or 0) + (ref.get("bureau.settled") or 0)
        if rep["dpd12"] >= 30 and rep["dpd12"] > r_dpd:
            signals.append(("NEW_DELINQUENCY", "RED" if rep["dpd12"] >= 60 else "AMBER", {"dpd_12m": rep["dpd12"], "at_decision": r_dpd}))
        if rep["wo"] > r_wo:
            signals.append(("WRITTEN_OFF_ELSEWHERE", "RED", {"count": rep["wo"], "at_decision": r_wo}))
        if r_score and rep["score"] and r_score - rep["score"] >= MP.SCORE_DROP_AMBER:
            drop = r_score - rep["score"]
            signals.append(("SCORE_DROP", "RED" if drop >= MP.SCORE_DROP_RED else "AMBER", {"score": rep["score"], "at_decision": r_score, "drop": drop}))
        if rep["enq"] is not None and ref.get("bureau.enquiries_6m") is not None and rep["enq"] - ref["bureau.enquiries_6m"] >= MP.ENQUIRY_SPIKE:
            signals.append(("LOAN_STACKING", "AMBER", {"enquiries_6m": rep["enq"], "at_decision": ref["bureau.enquiries_6m"]}))
    # bank behaviour after sanction
    accts = [a.id for ap in app.applicants for a in s.scalars(select(FinAccount).where(FinAccount.applicant_id == ap.id))]
    if accts:
        months: dict[str, dict[str, int]] = {}
        for m in LG.monthly(s, accts):
            agg = months.setdefault(m["month"], {"salary": 0, "bounces": 0})
            agg["salary"] += m["salary"]
            agg["bounces"] += m["bounces"]
        cur = today_month or utcnow().strftime("%Y-%m")
        complete = sorted(k for k in months if k < cur)
        if len(complete) >= 3 and all(months[k]["salary"] == 0 for k in complete[-2:]) and any(months[k]["salary"] > 0 for k in complete[:-2]):
            signals.append(("SALARY_STOPPED", "AMBER", {"months": complete[-2:]}))
        b3 = sum(months[k]["bounces"] for k in complete[-3:])
        if b3 >= MP.BOUNCES_3M:
            signals.append(("BOUNCES", "AMBER", {"bounces_3m": b3}))
    fa = s.scalar(select(FraudAssessment).where(FraudAssessment.application_id == app.id).order_by(FraudAssessment.created_at.desc()).limit(1))
    rev = s.scalar(select(FraudReview).where(FraudReview.application_id == app.id).order_by(FraudReview.created_at.desc()).limit(1))
    if (fa is not None and fa.band == "HIGH" and ref.get("fraud.band") in ("LOW", "MEDIUM", None)) or (rev is not None and rev.decision == "CONFIRMED"):
        signals.append(("FRAUD_ESCALATED", "RED", {"band": fa.band if fa else None, "score": fa.score if fa else None,
                                                   "review": rev.decision if rev else None, "at_decision": ref.get("fraud.band")}))
    cersai = s.scalar(select(PropertyCheck.result).where(PropertyCheck.application_id == app.id, PropertyCheck.check == "CERSAI"))
    if cersai in ("FLAG", "FAIL") and ref.get("property.check.cersai") == "PASS":
        signals.append(("NEW_PROPERTY_CHARGE", "RED", {"cersai": cersai}))
    conds = [Condition("LOAN", code, app.case_no, sev, MP.EWS_TITLE[code], detail, app.id) for code, sev, detail in signals]
    worst = "RED" if any(c.severity == "RED" for c in conds) else ("AMBER" if conds else "GREEN")
    return {"application_id": str(app.id), "case_no": app.case_no, "borrower": app.primary_name, "status": app.status, "ews": worst,
            "amount": dec.amount_paise if dec else None, "signals": [{"code": c.code, "severity": c.severity, "title": c.title, "detail": c.detail} for c in conds],
            "bureau_checked_at": rep["pulled_at"] if rep else None, "reference": "decision snapshot" if ref else "none"}, conds


def portfolio(s, today_month: str | None = None) -> tuple[list[dict[str, Any]], list[Condition]]:
    out, conds = [], []
    for app in s.scalars(select(Application).where(Application.status.in_(MP.MONITORED_STATUSES)).order_by(Application.created_at)):
        r, c = loan(s, app, today_month)
        out.append(r)
        conds += c
    return out, conds
