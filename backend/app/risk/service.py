"""Credit risk for an application: PD scorecard + LGD + expected loss, as versioned snapshots.

Inputs come from Feature 4 (bureau), Feature 5 (the latest, hash-cached eligibility snapshot:
FOIR, income evidence, offer) and Feature 6 (collateral distress value). Snapshots are
content-addressed like eligibility: an unchanged input hash returns the stored row (docs/07 §5).
Staff only.
"""

from __future__ import annotations

import hashlib
import json
import threading
import uuid
from decimal import Decimal
from typing import Any

from sqlalchemy import select

from app.connectors.models import CreditReport
from app.core.auth import Principal
from app.core.db import Database
from app.core.errors import Forbidden, NotFound
from app.eligibility.service import TRIGGERS as ELIGIBILITY_TRIGGERS
from app.eligibility.service import EligibilityAssessment, EligibilityService
from app.events.outbox import emit
from app.intake.models import Application
from app.property.models import Collateral
from app.risk import lgd as L
from app.risk import policy as RP
from app.risk import scorecard as SC
from app.risk.models import RiskAssessment, RiskModel

TRIGGERS = ELIGIBILITY_TRIGGERS
_MODELS: dict[str, dict[str, Any]] = {}  # spec hash -> artefact (one training per process)
_MODEL_LOCK = threading.Lock()
EMPLOYMENT_MAP = {"SALARIED": "SALARIED", "SELF_EMPLOYED_PROFESSIONAL": "SELF_EMPLOYED_PROFESSIONAL", "SELF_EMPLOYED_BUSINESS": "SELF_EMPLOYED_BUSINESS"}
LGD_PARAMS = f"{RP.RECOVERY_COSTS}|{RP.RECOVERY_YEARS}|{RP.ARREARS_YEARS}|{RP.CURE_RATE}|{RP.CURE_LOSS}|{RP.LGD_FLOOR}|{RP.DISTRESS_SHARE_UNVERIFIED}"


class RiskService:
    def __init__(self, db: Database, eligibility: EligibilityService) -> None:
        self.db, self.eligibility = db, eligibility
        self._persisted = False  # this instance's database holds the current artefact row
        self._dirty: dict[str, str] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ model
    def model(self) -> dict[str, Any]:
        """The active scorecard: memory cache -> stored artefact -> train once (~0.5 s)."""
        h = SC.spec_hash()
        if h in _MODELS and self._persisted:
            return _MODELS[h]
        with _MODEL_LOCK:
            if h in _MODELS and self._persisted:
                return _MODELS[h]
            with self.db.session() as s:
                row = s.get(RiskModel, RP.MODEL_VERSION)
                if row is None or row.spec_hash != h:
                    # trained once per process; every database still gets its own artefact row,
                    # which passports (Feature 12) need to replay the score
                    art = _MODELS.get(h) or SC.train()
                    if row is None:
                        s.add(RiskModel(version=RP.MODEL_VERSION, spec_hash=h, artifact=art))
                    else:
                        row.spec_hash, row.artifact = h, art
                else:
                    art = row.artifact
            _MODELS[h] = art
            self._persisted = True
            return art

    # ------------------------------------------------------------------ inputs
    @staticmethod
    def _inputs(s, app: Application, er: EligibilityAssessment) -> dict[str, Any]:
        r = er.result
        people = r.get("applicants") or []
        facts = {a["applicant_id"]: a for a in (er.inputs.get("applicants") or [])}
        primary = next((p for p in people if p["role"] == "PRIMARY"), people[0] if people else None)
        earner = max(people, key=lambda p: p["assessed_income"], default=None)
        reports: dict[str, CreditReport] = {}
        for a in app.applicants:
            rep = s.scalar(select(CreditReport).where(CreditReport.applicant_id == a.id).order_by(CreditReport.pulled_at.desc()).limit(1))
            if rep is not None:
                reports[str(a.id)] = rep
        pr = reports.get(primary["applicant_id"]) if primary else None
        worst = None
        for rep in reports.values():
            f = rep.features or {}
            d = 120 if (f.get("written_off") or f.get("settled")) else int(f.get("max_dpd_24m") or 0)
            worst = d if worst is None else max(worst, d)
        pf = (pr.features or {}) if pr else {}

        ead = r.get("offer") or r.get("requested") or 0
        col = s.get(Collateral, app.id)
        value = col.ltv_value_paise if col else r.get("property_value")
        if col is not None:
            distress, basis = col.distress_paise, f"distress value from the {col.status.lower()} valuation"
        elif r.get("property_value"):
            distress = int(Decimal(r["property_value"]) * RP.DISTRESS_SHARE_UNVERIFIED)
            basis = "declared property value × 0.75 × 0.85 (not yet valued)"
        else:
            distress, basis = None, "no property value — unsecured loss assumed"
        values = {
            "BUREAU_SCORE": pr.score if pr and pr.score else None,
            "WORST_DPD_24M": worst,
            "ENQUIRIES_6M": pf.get("enquiries_6m") if pr else None,
            "CARD_UTILISATION": pf.get("card_utilisation") if pr else None,
            "CREDIT_VINTAGE": pf.get("oldest_account_months") or None if pr else None,
            "FOIR": float(r["foir_at_offer"]) / 100 if r.get("foir_at_offer") else None,
            "LTV": round(ead / value, 4) if value and ead else None,
            "INCOME_CONFIDENCE": earner["confidence"] if earner else "NONE",
            "BOUNCES_6M": sum(int(f.get("bounces_6m") or 0) for f in facts.values()),
            "EMPLOYMENT": EMPLOYMENT_MAP.get(primary["employment_type"] if primary else None, "OTHER"),
        }
        return {"values": values, "ead": ead, "distress": distress, "lgd_basis": basis, "rate_pa": r.get("rate_pa"),
                "eligibility_id": str(er.id), "eligibility_outcome": r.get("outcome"), "bureau_reports": len(reports),
                "model": RP.MODEL_VERSION, "lgd_params": LGD_PARAMS}

    # ------------------------------------------------------------------ assessment
    def assess(self, app_id: uuid.UUID, trigger: str = "on_demand") -> RiskAssessment:
        er = self.eligibility.assess(app_id, trigger)  # hash-cached: O(1) when nothing changed
        model = self.model()
        with self.db.session() as s:
            app = s.get(Application, app_id)
            if app is None:
                raise NotFound("Application not found.")
            er = s.get(EligibilityAssessment, er.id)
            inputs = self._inputs(s, app, er)
            hashed = {k: v for k, v in inputs.items() if k != "eligibility_id"}  # same facts under a new eligibility id → same risk
            h = hashlib.sha256(json.dumps(hashed, sort_keys=True, default=str).encode()).hexdigest()
            last = s.scalar(select(RiskAssessment).where(RiskAssessment.application_id == app.id).order_by(RiskAssessment.created_at.desc()).limit(1))
            if last is not None and last.inputs_hash == h:
                return last
            if last is not None and trigger == "on_demand":
                trigger = "model.changed" if last.model_version != RP.MODEL_VERSION else "inputs.changed"
            sc = SC.score(model, inputs["values"])
            rate = Decimal(inputs["rate_pa"] or "0") / 100
            loss = L.lgd(inputs["ead"], rate, inputs["distress"], inputs["lgd_basis"])
            el = L.expected_loss(sc["pd"], loss["lgd_fraction"], inputs["ead"])
            result = {**sc, "pd": round(sc["pd"], 6), "lgd": loss, "ead": inputs["ead"], **el,
                      "eligibility_outcome": inputs["eligibility_outcome"], "eligibility_id": inputs["eligibility_id"],
                      "bureau_reports": inputs["bureau_reports"],
                      "model": {"version": model["version"], "gini": model["metrics"]["gini"], "ks": model["metrics"]["ks"]}}
            row = RiskAssessment(application_id=app.id, inputs_hash=h, model_version=RP.MODEL_VERSION, trigger=trigger, grade=sc["grade"],
                                 pd=result["pd"], inputs=json.loads(json.dumps(inputs, default=str)), result=result)
            s.add(row)
            emit(s, "risk.assessed", app.id, {"application_id": str(app.id), "grade": sc["grade"], "pd": result["pd"], "el": el["el"]})
            s.flush()
            return row

    def _authorise(self, p: Principal, app_id: uuid.UUID) -> None:
        if not p.is_staff:
            raise Forbidden("Risk assessments are available to underwriters only.")
        with self.db.session() as s:
            if s.get(Application, app_id) is None:
                raise NotFound("Application not found.")

    def get(self, p: Principal, app_id: uuid.UUID) -> dict[str, Any]:
        self._authorise(p, app_id)
        row = self.assess(app_id)
        return {"assessment_id": str(row.id), "created_at": row.created_at.isoformat(), "trigger": row.trigger,
                "model_version": row.model_version, "inputs_hash": row.inputs_hash, **row.result}

    def history(self, p: Principal, app_id: uuid.UUID) -> list[dict[str, Any]]:
        self._authorise(p, app_id)
        with self.db.session() as s:
            rows = s.scalars(select(RiskAssessment).where(RiskAssessment.application_id == app_id)
                             .order_by(RiskAssessment.created_at.desc()).limit(50)).all()
            return [{"id": str(r.id), "created_at": r.created_at.isoformat(), "trigger": r.trigger, "grade": r.grade, "pd": r.pd,
                     "score": r.result["score"], "lgd": r.result["lgd"]["lgd"], "el": r.result["el"], "inputs_hash": r.inputs_hash[:12]} for r in rows]

    def model_card(self, p: Principal) -> dict[str, Any]:
        if not p.is_staff:
            raise Forbidden("The model card is available to staff only.")
        return {**self.model(), "grades": [{"grade": g, "label": RP.GRADE_LABEL[g], "pd_from": ([0.0] + list(RP.GRADE_EDGES))[i],
                                            "pd_to": (list(RP.GRADE_EDGES) + [1.0])[i]} for i, g in enumerate(RP.GRADES)]}

    # ------------------------------------------------------------------ event-driven recompute (coalesced)
    def on_event(self, event: dict[str, Any]) -> None:
        app_id = (event.get("payload") or {}).get("application_id") or event.get("aggregate_id")
        if app_id:
            with self._lock:
                self._dirty[app_id] = event["topic"]

    def flush(self) -> int:
        with self._lock:
            dirty, self._dirty = self._dirty, {}
        for app_id, topic in dirty.items():
            try:
                self.assess(uuid.UUID(app_id), trigger=topic)
            except NotFound:
                pass
        return len(dirty)
