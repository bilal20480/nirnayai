"""Property valuation workflow (docs/06 §1).

run()     staff: locate -> AVM -> circle-rate, inflation, RERA, CERSAI, title checks -> assign
          the valuers RBI requires -> provisional collateral.
report()  valuer: submit a report -> divergence check (third report if > 15 %) -> final
          collateral = lower value, capped by the agreement value.
Collateral changes emit ``property.valued``; Feature 5 recomputes eligibility on it.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import date
from decimal import ROUND_DOWN, Decimal
from typing import Any

from rapidfuzz import fuzz
from sqlalchemy import delete, func, select

from app.core.auth import Principal, Role, require_staff
from app.core.db import Database
from app.core.errors import Conflict, Forbidden, NotFound, Unprocessable
from app.core.time import today_ist, utcnow
from app.events.outbox import emit
from app.intake.models import Application
from app.property import avm as A
from app.property import policy as PP
from app.property import seed as S
from app.property.models import (
    CircleRate,
    Collateral,
    Locality,
    MarketTransaction,
    Project,
    PropertyCheck,
    PropertyValuation,
    Valuer,
)

CHECK_ORDER = ("LOCATION", "AREA", "RERA", "TITLE", "CERSAI", "CIRCLE", "INFLATION", "VALUER_GAP", "AVM_GAP", "PANEL")
STAFF_ONLY_CHECKS = frozenset({"CIRCLE", "INFLATION", "VALUER_GAP", "AVM_GAP", "CERSAI"})
CHECK_LABEL = {"LOCATION": "Location", "RERA": "RERA registration", "TITLE": "Title", "CERSAI": "Existing charge (CERSAI)",
               "CIRCLE": "Circle rate", "INFLATION": "Agreement vs market", "VALUER_GAP": "Valuer agreement", "AVM_GAP": "Valuers vs AVM",
               "AREA": "Area", "PANEL": "Valuer panel"}


def _pct(x: Decimal) -> str:
    return f"{(x * 100).quantize(Decimal('0.1'))}%"


def rs(paise: int | None) -> str:
    if paise is None:
        return "-"
    digits = str((abs(paise) + 50) // 100)  # nearest rupee, same as the UI
    head, groups = digits[:-3], [digits[-3:]]
    while head:
        groups.insert(0, head[-2:])
        head = head[:-2]
    return "₹" + ",".join(groups)


def required_reports(loan: int, property_value: int) -> tuple[int, int]:
    """(reports, of which independent) per RBI HFC Master Direction 2021."""
    if loan >= PP.TWO_INDEPENDENT_LOAN or property_value >= PP.TWO_INDEPENDENT_PROPERTY:
        return 2, 2
    if loan >= PP.TWO_REPORTS_LOAN:
        return 2, 1
    return 1, 0


def floor_from_unit(text: str | None) -> int | None:
    """'Unit 1203' / 'Flat 402' -> 12 / 4 (Indian unit numbering: floor then unit on floor)."""
    m = re.search(r"(?:unit|flat|apt|apartment|office|shop)\s*(?:no\.?\s*)?([A-Z]?-?)(\d{3,4})\b", text or "", re.I)
    return int(m.group(2)[:-2]) if m else None


class PropertyService:
    def __init__(self, db: Database, *, seed_per_locality: int = 400) -> None:
        self.db = db
        self.seed_per_locality = seed_per_locality

    def ensure_market(self) -> None:
        with self.db.session() as s:
            if not S.seeded(s):
                S.seed(s, today_ist(), per_locality=self.seed_per_locality)

    # ------------------------------------------------------------------ run (staff)
    def run(self, p: Principal, app_id: uuid.UUID, area_sqft: int | None = None, floor: int | None = None) -> dict[str, Any]:
        require_staff(p)
        self.ensure_market()
        with self.db.session() as s:
            app = s.get(Application, app_id)
            if app is None:
                raise NotFound("Application not found.")
            if app.status not in ("SUBMITTED", "IN_PROCESSING", "ON_HOLD"):
                raise Conflict("Valuation starts after the application is submitted.")
            prop = dict(app.property or {})
            if not prop.get("identified") or not prop.get("property_type") or not (prop.get("address") or {}).get("pincode"):
                raise Unprocessable("The property is not identified yet (type and address with PIN code are needed).")
            if area_sqft:
                prop["built_up_area_sqft"] = area_sqft
            if floor is not None:
                prop["floor"] = floor
            app.property = prop  # site inputs from the technical officer are kept with the case
            ptype, addr = prop["property_type"], prop["address"]
            segment, pclass = PP.SEGMENT_OF[ptype], PP.CLASS_OF[ptype]
            checks: dict[str, tuple[str, str, dict]] = {}

            # 1. locate: RERA project if named, else the PIN-code centroid
            project = None
            if prop.get("project_name"):
                key = S.name_key(prop["project_name"])
                project = s.scalar(select(Project).where(Project.name_key == key).limit(1))
            locality = s.get(Locality, addr["pincode"])
            if project:
                lat, lon, city, located = project.lat, project.lon, project.city, f"RERA project {project.name} ({project.rera_no})"
            elif locality:
                lat, lon, city, located = locality.lat, locality.lon, locality.city, f"PIN code {locality.pincode} centre ({locality.name})"
            else:
                lat = lon = city = None
                located = "location not found"
            checks["LOCATION"] = ("PASS", f"Located by {located}.", {"lat": lat, "lon": lon}) if lat is not None else \
                ("FLAG", f"PIN code {addr['pincode']} is outside the valuation coverage; valuer reports only.", {})

            # 2. AVM
            area = prop.get("built_up_area_sqft")
            fl = prop.get("floor")
            if fl is None:
                fl = floor_from_unit(addr.get("line1"))
            age = prop.get("age_years") or 0
            avm_row = None
            if area and lat is not None:
                subj = A.Subject(lat, lon, city, segment, int(area), fl, int(age), today_ist())
                h = hashlib.sha256(json.dumps([lat, lon, segment, area, fl, age, subj.as_of.strftime("%Y-%m"), PP.POLICY_VERSION]).encode()).hexdigest()
                avm_row = s.scalar(select(PropertyValuation).where(PropertyValuation.application_id == app.id, PropertyValuation.kind == "AVM")
                                   .order_by(PropertyValuation.created_at.desc()).limit(1))
                if avm_row is None or avm_row.inputs_hash != h:
                    r = A.estimate(s, subj)
                    avm_row = PropertyValuation(application_id=app.id, kind="AVM", status="DONE", value_paise=r["value"],
                                                rate_per_sqft_paise=r.get("rate_per_sqft"), low_paise=r.get("low"), high_paise=r.get("high"),
                                                confidence=r["confidence"], inputs_hash=h, policy_version=PP.POLICY_VERSION,
                                                detail={"subject": {"lat": lat, "lon": lon, "city": city, "segment": segment, "area_sqft": area,
                                                                    "floor": fl, "age_years": age, "located_by": located},
                                                        **{k: v for k, v in r.items() if k not in ("value", "low", "high", "confidence", "rate_per_sqft")}})
                    s.add(avm_row)
                    s.flush()
                checks["AREA"] = ("PASS", f"{area} sq ft used{' (from site inputs)' if area_sqft else ''}.", {})
            elif not area:
                checks["AREA"] = ("PENDING", "Built-up area not given; the AVM runs once the area is entered or the valuer reports it.", {})

            # 3. circle rate and agreement-value checks (staff-only: possible under/over-reporting)
            agreement = prop.get("value")
            cr = s.get(CircleRate, (addr["pincode"], segment))
            circle_value = cr.rate_per_sqft_paise * int(area) if (cr and area) else None
            if circle_value and agreement:
                floor_ok = Decimal(circle_value) * (1 - PP.CIRCLE_TOLERANCE)
                if agreement < floor_ok:
                    checks["CIRCLE"] = ("FLAG", f"Agreement value {rs(agreement)} is more than 10% below the circle-rate value {rs(circle_value)} "
                                                f"({rs(cr.rate_per_sqft_paise)}/sq ft). Possible under-reporting.", {"circle_value": circle_value})
                else:
                    checks["CIRCLE"] = ("PASS", f"Agreement value is at or above the circle-rate value {rs(circle_value)}.", {"circle_value": circle_value})
            elif cr is None:
                checks["CIRCLE"] = ("PENDING", "No circle rate on file for this PIN code and property class.", {})
            if avm_row and avm_row.value_paise and agreement:
                limit = Decimal(avm_row.high_paise) * (1 + PP.INFLATION_TOLERANCE)
                if agreement > limit:
                    checks["INFLATION"] = ("FLAG", f"Agreement value {rs(agreement)} is above the market range "
                                                   f"({rs(avm_row.low_paise)}-{rs(avm_row.high_paise)}) by more than 15%. Possible over-valuation.", {})
                else:
                    checks["INFLATION"] = ("PASS", f"Agreement value is consistent with the market range {rs(avm_row.low_paise)}-{rs(avm_row.high_paise)}.", {})

            # 4. RERA
            builder_deal = prop.get("transaction_type") == "BUILDER_PURCHASE"
            if builder_deal or prop.get("project_name"):
                if project is None:
                    checks["RERA"] = ("FLAG", f"Project '{prop.get('project_name') or '-'}' was not found in the RERA registry.", {})
                else:
                    det = {"rera_no": project.rera_no, "promoter": project.promoter, "status": project.status, "valid_until": project.valid_until.isoformat(),
                           "approved_for_funding": project.approved_for_funding, "progress_pct": project.progress_pct, "floors": project.floors}
                    promoter_ok = not prop.get("builder_name") or fuzz.token_set_ratio(S.name_key(prop["builder_name"]), S.name_key(project.promoter)) >= 85
                    if project.status in ("LAPSED", "REVOKED") or (project.status == "REGISTERED" and project.valid_until < today_ist()):
                        checks["RERA"] = ("FAIL", f"RERA registration {project.rera_no} is {project.status.lower()} (valid until {project.valid_until:%d %b %Y}).", det)
                    elif not promoter_ok:
                        checks["RERA"] = ("FLAG", f"Builder '{prop.get('builder_name')}' does not match the RERA promoter '{project.promoter}'.", det)
                    elif fl is not None and fl > project.floors:
                        checks["RERA"] = ("FLAG", f"Floor {fl} is above the {project.floors} floors registered for the project.", det)
                    else:
                        apf = "approved for funding" if project.approved_for_funding else "not yet approved for funding (project appraisal needed)"
                        checks["RERA"] = ("PASS", f"RERA {project.rera_no} {project.status.lower()}, valid until {project.valid_until:%d %b %Y}; "
                                                  f"{project.progress_pct}% built; {apf}.", det)

            # 5. CERSAI (simulated search) and title
            ckey = S.name_key(prop.get("project_name")) or S.name_key(addr.get("line1"))
            charge = S.CERSAI_CHARGES.get(ckey)
            checks["CERSAI"] = ("FLAG", f"A {charge['type'].lower()} in favour of {charge['lender']} is registered (since {charge['created']}).", charge) \
                if charge else ("PASS", "No existing security interest registered against this property (simulated CERSAI search).", {})
            if project and project.approved_for_funding and builder_deal and checks.get("RERA", ("",))[0] == "PASS":
                checks["TITLE"] = ("PASS", "Title pre-verified under the approved-project (APF) appraisal.", {})
            else:
                checks["TITLE"] = ("PENDING", "Legal opinion and encumbrance search requested from the panel advocate.", {})

            for code, (result, message, detail) in checks.items():
                self._set_check(s, app.id, code, result, message, detail)

            # 6. valuers required by RBI
            basis_value = max(agreement or 0, (avm_row.value_paise or 0) if avm_row else 0)
            n_reports, n_independent = required_reports(app.amount_paise or 0, basis_value)
            project_key = project.rera_no if project else S.name_key(prop.get("project_name")) or None
            assigned = self._assign(s, app, city, project_key, n_reports, n_independent, prop, round_=1)

            self._update_collateral(s, app, prop, avm_row)
            return {"reports_required": n_reports, "independent_required": n_independent, "assigned": assigned}

    def _set_check(self, s, app_id, code, result, message, detail) -> None:
        row = s.scalar(select(PropertyCheck).where(PropertyCheck.application_id == app_id, PropertyCheck.check == code))
        if row is None:
            s.add(PropertyCheck(application_id=app_id, check=code, result=result, message=message[:300], detail=detail,
                                staff_only=code in STAFF_ONLY_CHECKS))
        else:
            row.result, row.message, row.detail, row.created_at = result, message[:300], detail, utcnow()

    def _assign(self, s, app: Application, city: str | None, project_key: str | None, n_reports: int, n_independent: int,
                prop: dict, round_: int) -> list[str]:
        """Pick valuers: active, covers the city, no conflict (builder / applicants), rotation on the
        project, least open work first. Returns the ids newly assigned in this round."""
        existing = s.scalars(select(PropertyValuation).where(PropertyValuation.application_id == app.id, PropertyValuation.kind == "VALUER",
                                                             PropertyValuation.status != "CANCELLED")).all()
        if round_ == 1 and [v for v in existing if v.round == 1]:
            return []  # already assigned
        taken = {v.valuer_id for v in existing}
        parties = [prop.get("builder_name") or ""] + [a.full_name or "" for a in app.applicants]
        open_work = dict(s.execute(select(PropertyValuation.valuer_id, func.count()).where(PropertyValuation.status == "ASSIGNED")
                                   .group_by(PropertyValuation.valuer_id)).all())
        recent: list[str] = []
        if project_key:
            recent = list(s.scalars(select(PropertyValuation.valuer_id).where(PropertyValuation.project_key == project_key,
                                                                               PropertyValuation.kind == "VALUER")
                                    .order_by(PropertyValuation.created_at.desc()).limit(PP.VALUER_ROTATION_WINDOW)))
        pool = []
        for v in s.scalars(select(Valuer).where(Valuer.active.is_(True))):
            if v.id in taken or (city and city not in v.cities):
                continue
            if any(fuzz.token_set_ratio(S.name_key(lp), S.name_key(pt)) >= 90 for lp in v.linked_parties for pt in parties if pt):
                continue  # conflict of interest
            if recent.count(v.id) >= PP.VALUER_ROTATION_MAX:
                continue  # rotation
            pool.append(v)
        pool.sort(key=lambda v: (open_work.get(v.id, 0), v.id))
        chosen = [v for v in pool if v.independent][:n_independent]
        for v in pool:
            if len(chosen) >= n_reports:
                break
            if v not in chosen:
                chosen.append(v)
        if len(chosen) < n_reports:
            self._set_check(s, app.id, "PANEL", "FLAG",
                            "Not enough eligible valuers on the panel for this city; assign manually.", {})
        for v in chosen:
            s.add(PropertyValuation(application_id=app.id, kind="VALUER", valuer_id=v.id, status="ASSIGNED", round=round_,
                                    project_key=project_key, policy_version=PP.POLICY_VERSION))
        s.flush()
        return [v.id for v in chosen]

    # ------------------------------------------------------------------ valuer
    def assignments(self, p: Principal) -> list[dict[str, Any]]:
        if p.role != Role.VALUER:
            raise Forbidden("Only empanelled valuers have assignments.")
        with self.db.session() as s:
            rows = s.execute(select(PropertyValuation, Application).join(Application, Application.id == PropertyValuation.application_id)
                             .where(PropertyValuation.valuer_id == p.user_id, PropertyValuation.kind == "VALUER")
                             .order_by(PropertyValuation.created_at.desc()).limit(100)).all()
            out = []
            for v, app in rows:
                prop = app.property or {}
                # a valuer gets what a site visit needs: no income, credit or identity data
                out.append({"id": str(v.id), "case_no": app.case_no, "status": v.status, "round": v.round, "assigned_at": v.created_at.isoformat(),
                            "property": {k: prop.get(k) for k in ("property_type", "transaction_type", "project_name", "builder_name", "address",
                                                                  "built_up_area_sqft", "age_years", "occupancy", "floor")},
                            "value": v.value_paise, "submitted_at": v.submitted_at.isoformat() if v.submitted_at else None})
            return out

    def report(self, p: Principal, valuation_id: uuid.UUID, value: int, area_sqft: int, construction_stage_pct: int | None,
               remarks: str) -> dict[str, Any]:
        if p.role != Role.VALUER:
            raise Forbidden("Only the assigned valuer can submit this report.")
        with self.db.session() as s:
            v = s.get(PropertyValuation, valuation_id)
            if v is None or v.valuer_id != p.user_id or v.kind != "VALUER":
                raise NotFound("Assignment not found.")
            if v.status != "ASSIGNED":
                raise Conflict("This report has already been submitted.")
            v.value_paise, v.status, v.submitted_at = value, "SUBMITTED", utcnow()
            v.rate_per_sqft_paise = value // area_sqft
            v.detail = {"area_sqft": area_sqft, "construction_stage_pct": construction_stage_pct, "remarks": remarks}
            s.flush()
            app = s.get(Application, v.application_id)
            self._after_report(s, app)
            return {"status": v.status}

    def _after_report(self, s, app: Application) -> None:
        reports = s.scalars(select(PropertyValuation).where(PropertyValuation.application_id == app.id, PropertyValuation.kind == "VALUER",
                                                            PropertyValuation.status != "CANCELLED")).all()
        if any(r.status == "ASSIGNED" for r in reports):
            return  # wait for the rest
        values = sorted(r.value_paise for r in reports)
        prop = app.property or {}
        avm_row = s.scalar(select(PropertyValuation).where(PropertyValuation.application_id == app.id, PropertyValuation.kind == "AVM")
                           .order_by(PropertyValuation.created_at.desc()).limit(1))
        if len(values) == 2:
            gap = Decimal(values[1] - values[0]) / Decimal(values[0])
            if gap > PP.VALUER_GAP_TOLERANCE:
                self._set_check(s, app.id, "VALUER_GAP", "FLAG", f"The two reports differ by {_pct(gap)} ({rs(values[0])} vs {rs(values[1])}); "
                                                                  "a third valuation has been ordered.", {"values": values})
                city = (avm_row.detail.get("subject") or {}).get("city") if avm_row else None
                pk = reports[0].project_key
                self._assign(s, app, city, pk, 1, 1, prop, round_=2)
                self._update_collateral(s, app, prop, avm_row)
                return
            self._set_check(s, app.id, "VALUER_GAP", "PASS", f"The reports agree within {_pct(gap)}.", {"values": values})
        elif len(values) >= 3:
            # with a third report, use the lower of the two closest values
            pairs = sorted(((values[i + 1] - values[i], i) for i in range(len(values) - 1)))
            i = pairs[0][1]
            self._set_check(s, app.id, "VALUER_GAP", "PASS", f"Third report received; the two closest values are {rs(values[i])} and {rs(values[i + 1])}.",
                            {"values": values})
        self._update_collateral(s, app, prop, avm_row, reports=reports)

    # ------------------------------------------------------------------ collateral
    def _update_collateral(self, s, app: Application, prop: dict, avm_row, reports=None) -> None:
        agreement = prop.get("value")
        pclass = PP.CLASS_OF.get(prop.get("property_type") or "", "RESIDENTIAL")
        stage = None
        if reports:
            values = sorted(r.value_paise for r in reports)
            if len(values) >= 3:
                pairs = sorted(((values[i + 1] - values[i], i) for i in range(len(values) - 1)))
                market = values[pairs[0][1]]
            else:
                market = values[0]
            stages = [r.detail.get("construction_stage_pct") for r in reports if r.detail.get("construction_stage_pct") is not None]
            stage = min(stages) if stages else None
            status = "FINAL"
            basis = f"lower of {len(reports)} valuer report(s) = {rs(market)}"
            if avm_row and avm_row.value_paise:
                gap = abs(Decimal(market - avm_row.value_paise)) / Decimal(avm_row.value_paise)
                if gap > PP.AVM_GAP_TOLERANCE:
                    self._set_check(s, app.id, "AVM_GAP", "FLAG", f"Valuer value {rs(market)} differs from the AVM {rs(avm_row.value_paise)} by {_pct(gap)}; "
                                                                  "underwriter review needed.", {})
                    status = "REVIEW"
                else:
                    self._set_check(s, app.id, "AVM_GAP", "PASS", f"Valuer value is within {_pct(gap)} of the AVM.", {})
        elif avm_row and avm_row.value_paise:
            market, status = avm_row.value_paise, "PROVISIONAL"
            basis = f"AVM {rs(avm_row.value_paise)} (valuer reports pending)"
        else:
            s.execute(delete(Collateral).where(Collateral.application_id == app.id))
            return
        purchase = prop.get("transaction_type") in ("BUILDER_PURCHASE", "RESALE", "PLOT_PURCHASE")
        ltv_value = min(market, agreement) if (purchase and agreement) else market
        if purchase and agreement and agreement < market:
            basis += f"; capped at the agreement value {rs(agreement)}"
        row = s.get(Collateral, app.id)
        changed = row is None or row.ltv_value_paise != ltv_value or row.status != status
        if row is None:
            row = Collateral(application_id=app.id)
            s.add(row)
        row.status, row.market_value_paise, row.ltv_value_paise = status, market, ltv_value
        row.realisable_paise = int((Decimal(market) * PP.REALISABLE[pclass]).to_integral_value(ROUND_DOWN))
        row.distress_paise = int((Decimal(market) * PP.DISTRESS[pclass]).to_integral_value(ROUND_DOWN))
        row.basis, row.construction_stage_pct, row.updated_at = basis[:300], stage, utcnow()
        if changed:
            emit(s, "property.valued", app.id, {"application_id": str(app.id), "status": status, "ltv_value": ltv_value})

    # ------------------------------------------------------------------ read
    def get(self, p: Principal, app_id: uuid.UUID) -> dict[str, Any]:
        with self.db.session() as s:
            app = s.get(Application, app_id)
            if app is None or (not p.is_staff and app.owner_id != p.user_id):
                raise NotFound("Application not found.")
            col = s.get(Collateral, app.id)
            checks = sorted(s.scalars(select(PropertyCheck).where(PropertyCheck.application_id == app.id)),
                            key=lambda c: CHECK_ORDER.index(c.check) if c.check in CHECK_ORDER else 99)
            vals = s.scalars(select(PropertyValuation).where(PropertyValuation.application_id == app.id)
                             .order_by(PropertyValuation.created_at)).all()
            reports = [v for v in vals if v.kind == "VALUER"]
            valuers = {v.id: v for v in s.scalars(select(Valuer).where(Valuer.id.in_([r.valuer_id for r in reports])))}
            if not vals and not checks:
                stage = "NOT_STARTED"
            elif col is not None and col.status == "FINAL":
                stage = "DONE"
            else:
                stage = "IN_PROGRESS"
            base = {"stage": stage,
                    "visits": [{"firm": valuers[r.valuer_id].firm, "status": r.status, "round": r.round} for r in reports],
                    "checks": [{"check": c.check, "label": CHECK_LABEL.get(c.check, c.check), "result": c.result, "message": c.message}
                               for c in checks if not c.staff_only],
                    "accepted_value": col.ltv_value_paise if (col and col.status == "FINAL") else None}
            if not p.is_staff:
                return base
            avm = next((v for v in reversed(vals) if v.kind == "AVM"), None)
            return {**base,
                    "checks": [{"check": c.check, "label": CHECK_LABEL.get(c.check, c.check), "result": c.result, "message": c.message,
                                "staff_only": c.staff_only, "detail": c.detail} for c in checks],
                    "avm": None if avm is None else {
                        "id": str(avm.id), "value": avm.value_paise, "rate_per_sqft": avm.rate_per_sqft_paise, "low": avm.low_paise,
                        "high": avm.high_paise, "confidence": avm.confidence, "created_at": avm.created_at.isoformat(),
                        "subject": avm.detail.get("subject"), "dispersion": avm.detail.get("dispersion"), "q80": avm.detail.get("q80"),
                        "reason": avm.detail.get("reason"), "comparables": avm.detail.get("comparables", [])},
                    "reports": [{"id": str(r.id), "valuer": valuers[r.valuer_id].name, "firm": valuers[r.valuer_id].firm,
                                 "independent": valuers[r.valuer_id].independent, "status": r.status, "round": r.round, "value": r.value_paise,
                                 "rate_per_sqft": r.rate_per_sqft_paise, "detail": r.detail, "submitted_at": r.submitted_at.isoformat() if r.submitted_at else None}
                                for r in reports],
                    "collateral": None if col is None else {
                        "status": col.status, "market_value": col.market_value_paise, "ltv_value": col.ltv_value_paise,
                        "realisable": col.realisable_paise, "distress": col.distress_paise, "basis": col.basis,
                        "construction_stage_pct": col.construction_stage_pct, "updated_at": col.updated_at.isoformat()},
                    "policy_version": PP.POLICY_VERSION}

    def collateral_for(self, s, app_id: uuid.UUID) -> Collateral | None:
        return s.get(Collateral, app_id)
