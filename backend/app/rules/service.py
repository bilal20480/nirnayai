"""Policy rules for applications: facts -> compiled active rule set -> outcome + trace (docs/09).

Rule sets are versioned with maker-checker approval and a back-test; evaluations are
content-addressed snapshots (facts + rule-set digest + approvals); deviation approvals are
bound to the facts they were given on and lapse when those change.
"""

from __future__ import annotations

import hashlib
import json
import threading
import uuid
from collections import Counter
from typing import Any

from sqlalchemy import func, select

from app.core.auth import Principal, Role
from app.core.db import Database
from app.core.errors import Conflict, Forbidden, NotFound, Unprocessable
from app.core.time import today_ist, utcnow
from app.eligibility.service import EligibilityService
from app.events.outbox import emit
from app.fraud.models import FraudAssessment
from app.fraud.service import FraudService
from app.intake.models import Application
from app.risk.service import RiskService
from app.rules import default_policy as DP
from app.rules import engine as E
from app.rules import facts as F
from app.rules.models import DeviationApproval, RuleEvaluation, RuleSet

TRIGGERS = ("application.submitted", "risk.assessed", "fraud.assessed", "fraud.confirmed", "property.valued", "document.processed",
            "document.corrected", "document.deleted", "data.aa_fetched", "data.bureau_pulled", "kyc.verified", "kyc.failed", "kyc.review",
            "screening.potential_match", "screening.confirmed_match")
_CACHE: dict[str, E.CompiledSet] = {}


class RulesService:
    def __init__(self, db: Database, eligibility: EligibilityService, risk: RiskService, fraud: FraudService) -> None:
        self.db, self.eligibility, self.risk, self.fraud = db, eligibility, risk, fraud
        self._dirty: dict[str, str] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ rule sets
    def ensure_default(self) -> None:
        with self.db.session() as s:
            if s.scalar(select(RuleSet.version).where(RuleSet.status == "ACTIVE")) is None and s.get(RuleSet, DP.VERSION) is None:
                E.compile_set(DP.VERSION, DP.RULES)  # never activate an invalid default
                s.add(RuleSet(version=DP.VERSION, status="ACTIVE", rules=DP.RULES, digest=E.digest(DP.RULES), created_by="system",
                              approved_by="system", approved_at=utcnow(), note="Default credit policy"))

    @staticmethod
    def compiled(row: RuleSet) -> E.CompiledSet:
        cs = _CACHE.get(row.digest)
        if cs is None:
            cs = _CACHE[row.digest] = E.compile_set(row.version, row.rules)
        return cs

    def _active(self, s) -> RuleSet:
        row = s.scalar(select(RuleSet).where(RuleSet.status == "ACTIVE"))
        if row is None:
            raise Conflict("No active rule set.")
        return row

    @staticmethod
    def _admin(p: Principal) -> None:
        if p.role != Role.ADMIN:
            raise Forbidden("Only credit policy administrators can change rule sets.")

    @staticmethod
    def _staff(p: Principal) -> None:
        if not p.is_staff:
            raise Forbidden("Policy rules are available to staff only.")

    @staticmethod
    def _set_view(r: RuleSet, full: bool = True) -> dict[str, Any]:
        out = {"version": r.version, "status": r.status, "digest": r.digest[:12], "note": r.note, "based_on": r.based_on, "rules_count": len(r.rules),
               "created_by": r.created_by, "created_at": r.created_at.isoformat(), "submitted_by": r.submitted_by,
               "submitted_at": r.submitted_at.isoformat() if r.submitted_at else None, "approved_by": r.approved_by,
               "approved_at": r.approved_at.isoformat() if r.approved_at else None, "review_note": r.review_note}
        if full:
            out["rules"] = r.rules
        return out

    def list_sets(self, p: Principal) -> list[dict[str, Any]]:
        self._staff(p)
        with self.db.session() as s:
            return [self._set_view(r, False) for r in s.scalars(select(RuleSet).order_by(RuleSet.created_at.desc()))]

    def get_set(self, p: Principal, version: str) -> dict[str, Any]:
        self._staff(p)
        with self.db.session() as s:
            r = s.get(RuleSet, version)
            if r is None:
                raise NotFound("Rule set not found.")
            return self._set_view(r)

    @staticmethod
    def validate(rules: list[dict]) -> dict[str, Any]:
        compiled, errors = E.validate(rules)
        return {"valid": not errors, "errors": errors, "rules": len(rules),
                "facts_used": sorted(set().union(*[c.facts for c in compiled])) if compiled else []}

    def _next_version(self, s) -> str:
        today = today_ist()
        prefix = f"credit-policy-{today.year}.{today.month:02d}."
        taken = [v for v in s.scalars(select(RuleSet.version).where(RuleSet.version.like(prefix + "%")))]
        n = max((int(v.rsplit(".", 1)[1]) for v in taken if v.rsplit(".", 1)[1].isdigit()), default=0)
        # the default set is named 2026.12.1, so "credit-policy-2026.12." may already hold it
        return f"{prefix}{n + 1}"

    def create_draft(self, p: Principal, rules: list[dict], note: str | None, based_on: str | None) -> dict[str, Any]:
        self._admin(p)
        v = self.validate(rules)
        if not v["valid"]:
            raise Unprocessable("The rule set has errors.", errors=[{"field": f"{e['code']}.{e['field']}", "message": e["message"]} for e in v["errors"]])
        with self.db.session() as s:
            if based_on and s.get(RuleSet, based_on) is None:
                raise NotFound("The rule set it is based on was not found.")
            row = RuleSet(version=self._next_version(s), status="DRAFT", rules=rules, digest=E.digest(rules), note=(note or "")[:500] or None,
                          based_on=based_on, created_by=p.user_id)
            s.add(row)
            s.flush()
            return self._set_view(row)

    def submit(self, p: Principal, version: str) -> dict[str, Any]:
        self._admin(p)
        with self.db.session() as s:
            r = s.get(RuleSet, version)
            if r is None:
                raise NotFound("Rule set not found.")
            if r.status != "DRAFT":
                raise Conflict(f"Only a draft can be submitted (this one is {r.status}).")
            r.status, r.submitted_by, r.submitted_at = "PENDING_APPROVAL", p.user_id, utcnow()
            return self._set_view(r)

    def approve(self, p: Principal, version: str, note: str | None) -> dict[str, Any]:
        """Maker-checker: the approver cannot be the author. The previous active set retires."""
        self._admin(p)
        with self.db.session() as s:
            r = s.get(RuleSet, version)
            if r is None:
                raise NotFound("Rule set not found.")
            if r.status != "PENDING_APPROVAL":
                raise Conflict(f"Only a submitted rule set can be approved (this one is {r.status}).")
            if p.user_id in (r.created_by, r.submitted_by):
                raise Forbidden("A rule set must be approved by someone other than its author (maker-checker).")
            E.compile_set(r.version, r.rules)
            for old in s.scalars(select(RuleSet).where(RuleSet.status == "ACTIVE")):
                old.status, old.retired_at = "RETIRED", utcnow()
            s.flush()
            r.status, r.approved_by, r.approved_at, r.review_note = "ACTIVE", p.user_id, utcnow(), (note or "")[:500] or None
            emit(s, "rules.activated", r.version, {"version": r.version, "by": p.user_id})
            return self._set_view(r)

    def reject(self, p: Principal, version: str, note: str) -> dict[str, Any]:
        self._admin(p)
        if len((note or "").strip()) < 10:
            raise Unprocessable("Say why the rule set is rejected (at least 10 characters).")
        with self.db.session() as s:
            r = s.get(RuleSet, version)
            if r is None:
                raise NotFound("Rule set not found.")
            if r.status != "PENDING_APPROVAL":
                raise Conflict(f"Only a submitted rule set can be rejected (this one is {r.status}).")
            r.status, r.review_note = "REJECTED", note.strip()[:500]
            return self._set_view(r)

    def simulate(self, p: Principal, version: str | None = None, rules: list[dict] | None = None, limit: int = 5000) -> dict[str, Any]:
        """Back-test a draft (or ad-hoc rules) against the stored latest facts of each application,
        compared with the active set. No facts are regathered: O(n · Σ nodes)."""
        self._staff(p)
        with self.db.session() as s:
            active = self._active(s)
            if version:
                r = s.get(RuleSet, version)
                if r is None:
                    raise NotFound("Rule set not found.")
                cand = self.compiled(r)
            else:
                v = self.validate(rules or [])
                if not v["valid"]:
                    raise Unprocessable("The rule set has errors.", errors=[{"field": f"{e['code']}.{e['field']}", "message": e["message"]} for e in v["errors"]])
                cand = E.compile_set("ad-hoc", rules or [])
            cur = self.compiled(active)
            latest = select(RuleEvaluation.application_id, func.max(RuleEvaluation.created_at).label("at")).group_by(RuleEvaluation.application_id).subquery()
            rows = s.execute(select(RuleEvaluation, Application.case_no).join(
                latest, (latest.c.application_id == RuleEvaluation.application_id) & (latest.c.at == RuleEvaluation.created_at))
                .join(Application, Application.id == RuleEvaluation.application_id).limit(limit)).all()
            approvals = self._approvals(s, [r.application_id for r, _ in rows])
            before, after, fires, changed = Counter(), Counter(), Counter(), []
            for ev, case_no in rows:
                ap = approvals.get(ev.application_id, {})
                a, b = E.evaluate(cur, ev.facts, ap), E.evaluate(cand, ev.facts, ap)
                before[a["result"]] += 1
                after[b["result"]] += 1
                for t in b["trace"]:
                    if t["status"] == "FIRED":
                        fires[t["code"]] += 1
                if a["result"] != b["result"]:
                    changed.append({"application_id": str(ev.application_id), "case_no": case_no, "from": a["result"], "to": b["result"],
                                    "newly_fired": sorted({t["code"] for t in b["trace"] if t["status"] == "FIRED"} - {t["code"] for t in a["trace"] if t["status"] == "FIRED"})})
            return {"against": active.version, "candidate": cand.version, "applications": len(rows), "before": dict(before), "after": dict(after),
                    "changed": changed[:200], "changed_count": len(changed), "rule_fires": dict(fires.most_common())}

    # ------------------------------------------------------------------ evaluation
    @staticmethod
    def _approvals(s, app_ids) -> dict[uuid.UUID, dict[str, dict]]:
        out: dict[uuid.UUID, dict[str, dict]] = {}
        if not app_ids:
            return out
        for a in s.scalars(select(DeviationApproval).where(DeviationApproval.application_id.in_(app_ids)).order_by(DeviationApproval.created_at)):
            out.setdefault(a.application_id, {})[a.rule_code] = {"facts_digest": a.facts_digest, "by": a.approved_by, "role": a.role,
                                                                  "at": a.created_at.isoformat(), "note": a.note}
        return out

    def _gather(self, app_id: uuid.UUID) -> dict[str, Any]:
        er = self.eligibility.assess(app_id)
        rk = self.risk.assess(app_id)
        fa, _ = self.fraud.assess(app_id)
        with self.db.session() as s:
            app = s.get(Application, app_id)
            fraud_view = self.fraud._present(s, s.get(FraudAssessment, fa.id))
            return F.gather(s, app, er.result, er.inputs, rk.result, fraud_view)

    def evaluate(self, app_id: uuid.UUID, trigger: str = "on_demand") -> RuleEvaluation:
        with self.db.session() as s:
            if s.get(Application, app_id) is None:
                raise NotFound("Application not found.")
        facts = self._gather(app_id)
        with self.db.session() as s:
            active = self._active(s)
            cs = self.compiled(active)
            approvals = self._approvals(s, [app_id]).get(app_id, {})
            h = hashlib.sha256(json.dumps({"facts": facts, "rules": active.digest, "approvals": approvals}, sort_keys=True, default=str).encode()).hexdigest()
            last = s.scalar(select(RuleEvaluation).where(RuleEvaluation.application_id == app_id).order_by(RuleEvaluation.created_at.desc()).limit(1))
            if last is not None and last.inputs_hash == h:
                return last
            if last is not None and trigger == "on_demand":
                trigger = "rules.changed" if last.rule_set != active.version else "inputs.changed"
            out = E.evaluate(cs, facts, approvals)
            row = RuleEvaluation(application_id=app_id, rule_set=active.version, inputs_hash=h, trigger=trigger, result=out["result"], facts=facts, outcome=out)
            s.add(row)
            emit(s, "rules.evaluated", app_id, {"application_id": str(app_id), "result": out["result"], "rule_set": active.version})
            s.flush()
            return row

    def _authorise(self, p: Principal, app_id: uuid.UUID) -> None:
        self._staff(p)
        with self.db.session() as s:
            if s.get(Application, app_id) is None:
                raise NotFound("Application not found.")

    def get(self, p: Principal, app_id: uuid.UUID) -> dict[str, Any]:
        self._authorise(p, app_id)
        row = self.evaluate(app_id)
        return self._view(row)

    @staticmethod
    def _view(row: RuleEvaluation) -> dict[str, Any]:
        return {"evaluation_id": str(row.id), "created_at": row.created_at.isoformat(), "trigger": row.trigger, **row.outcome, "facts": row.facts}

    def approve_deviation(self, p: Principal, app_id: uuid.UUID, code: str, note: str) -> dict[str, Any]:
        self._authorise(p, app_id)
        if len((note or "").strip()) < 10:
            raise Unprocessable("Give the reason for approving the deviation (at least 10 characters).")
        row = self.evaluate(app_id)
        dev = next((d for d in row.outcome["deviations"] if d["code"] == code), None)
        if dev is None:
            raise Conflict("This rule is not an open deviation on the current evaluation.")
        if "approval" in dev:
            raise Conflict("This deviation is already approved.")
        level = E.ROLE_LEVEL.get(p.role.value, 0)
        if level < E.AUTHORITY[dev["authority"]]:
            raise Forbidden(f"This deviation needs {dev['authority'].replace('_', ' ').lower()} approval.")
        with self.db.session() as s:
            active = self._active(s)
            rule = next(r for r in self.compiled(active).rules if r.code == code)
            s.add(DeviationApproval(application_id=app_id, rule_code=code, rule_set=active.version, authority=dev["authority"],
                                    facts_digest=E.facts_digest(rule, row.facts), approved_by=p.user_id, role=p.role.value, note=note.strip()[:1000]))
            emit(s, "rules.deviation_approved", app_id, {"application_id": str(app_id), "rule": code, "by": p.user_id})
        return self._view(self.evaluate(app_id, "deviation.approved"))

    def history(self, p: Principal, app_id: uuid.UUID) -> list[dict[str, Any]]:
        self._authorise(p, app_id)
        with self.db.session() as s:
            rows = s.scalars(select(RuleEvaluation).where(RuleEvaluation.application_id == app_id).order_by(RuleEvaluation.created_at.desc()).limit(50)).all()
            return [{"id": str(r.id), "created_at": r.created_at.isoformat(), "trigger": r.trigger, "result": r.result, "rule_set": r.rule_set,
                     "fired": [t["code"] for t in r.outcome["trace"] if t["status"] == "FIRED"]} for r in rows]

    @staticmethod
    def fact_schema() -> list[dict[str, str]]:
        return [{"name": k, "type": t, "description": d} for k, (t, d) in F.SCHEMA.items()]

    # ------------------------------------------------------------------ events
    def on_event(self, event: dict[str, Any]) -> None:
        app_id = (event.get("payload") or {}).get("application_id") or event.get("aggregate_id")
        if app_id:
            with self._lock:
                self._dirty[app_id] = event["topic"]

    def flush(self) -> int:
        with self._lock:
            dirty, self._dirty = self._dirty, {}
        n = 0
        for app_id, topic in dirty.items():
            try:
                with self.db.session() as s:
                    app = s.get(Application, uuid.UUID(app_id))
                    if app is None or app.status == "DRAFT":
                        continue
                self.evaluate(uuid.UUID(app_id), trigger=topic)
                n += 1
            except (NotFound, Conflict):
                pass
        return n
