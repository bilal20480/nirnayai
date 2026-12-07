"""Offer options after approval: generate from the decision's own eligibility snapshot, let the
borrower accept (with a recorded declaration) or decline, staff add a custom option, lapse on expiry."""

from __future__ import annotations

import hashlib
import threading
import uuid
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select

from app.core.auth import Principal, Role
from app.core.db import Database
from app.core.errors import Conflict, Forbidden, NotFound, Unprocessable
from app.core.time import utcnow
from app.decision.models import CreditDecision
from app.eligibility.service import EligibilityAssessment
from app.events.outbox import emit
from app.intake.models import Application
from app.intake.service import IntakeService
from app.offers import engine as OE
from app.offers.models import OfferAcceptance, OfferSet
from app.passport.merkle import canonical

DECLARATION_VERSION = "offer-declaration-2026.12"
DECLARATION = ("I have read the loan amount, tenure, interest rate, EMI, fees and annual percentage rate (APR) of the option I chose. "
               "I accept these terms and understand that the sanction letter and Key Facts Statement will follow for my signature.")
SYSTEM = Principal(user_id="system", role=Role.ADMIN)


class OfferService:
    def __init__(self, db: Database, intake: IntakeService) -> None:
        self.db, self.intake = db, intake
        self._dirty: set[str] = set()
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ generate
    def _elig(self, s, dec: CreditDecision) -> dict[str, Any]:
        ref = (dec.evidence or {}).get("eligibility") or {}
        row = s.get(EligibilityAssessment, uuid.UUID(ref["id"])) if ref.get("id") else None
        return row.result if row else {}

    def generate(self, app_id: uuid.UUID) -> OfferSet | None:
        with self.db.session() as s:
            existing = s.get(OfferSet, app_id)
            if existing is not None:
                return existing
            dec = s.scalar(select(CreditDecision).where(CreditDecision.application_id == app_id))
            if dec is None or dec.outcome != "APPROVED":
                return None
            elig = self._elig(s, dec)
            rate = Decimal(dec.rate_pa or "0")
            opts = OE.options(elig, rate, dec.amount_paise, dec.tenure_months, dec.requested_paise)
            paths = OE.paths_to(elig, rate, dec.requested_paise, dec.tenure_months) if dec.requested_paise > dec.amount_paise else None
            row = OfferSet(application_id=app_id, decision_id=dec.id, status="OPEN", counter_offer=dec.counter_offer,
                           requested_paise=dec.requested_paise, sanctioned_paise=dec.amount_paise, options=opts, paths=paths,
                           review_requests=[], policy_version=OE.POLICY_VERSION, valid_until=dec.created_at + timedelta(days=OE.VALID_DAYS))
            s.add(row)
            emit(s, "offer.issued", app_id, {"application_id": str(app_id), "counter_offer": dec.counter_offer, "options": len(opts)})
            s.flush()
            return row

    # ------------------------------------------------------------------ read
    def _load(self, s, p: Principal, app_id: uuid.UUID) -> tuple[Application, OfferSet]:
        app = s.get(Application, app_id)
        if app is None or (not p.is_staff and app.owner_id != p.user_id):
            raise NotFound("Application not found.")
        row = s.get(OfferSet, app_id)
        if row is None:
            raise NotFound("There is no offer on this application.")
        return app, row

    def view(self, p: Principal, app_id: uuid.UUID) -> dict[str, Any]:
        self.generate(app_id)
        self.sweep_expired(app_ids=[app_id])
        with self.db.session() as s:
            app, row = self._load(s, p, app_id)
            acc = s.scalar(select(OfferAcceptance).where(OfferAcceptance.application_id == app_id))
            dec = s.get(CreditDecision, row.decision_id)
            elig = self._elig(s, dec)
            why = elig.get("binding_label") if row.counter_offer else None
            return {"status": row.status, "counter_offer": row.counter_offer, "requested": row.requested_paise, "sanctioned": row.sanctioned_paise,
                    "binding_reason": why, "options": row.options, "paths": row.paths, "review_requests": row.review_requests,
                    "valid_until": row.valid_until.isoformat(), "policy_version": row.policy_version, "max_tenure_months": OE.Frontier(elig, Decimal(dec.rate_pa)).t_max,
                    "declaration": {"version": DECLARATION_VERSION, "text": DECLARATION},
                    "acceptance": {"option_id": acc.option_id, "terms": acc.terms, "terms_sha256": acc.terms_sha256, "accepted_by": acc.accepted_by,
                                   "accepted_at": acc.accepted_at.isoformat()} if acc else None,
                    "can_accept": not p.is_staff and row.status == "OPEN" and app.status == "APPROVED"}

    # ------------------------------------------------------------------ borrower actions
    def accept(self, p: Principal, app_id: uuid.UUID, option_id: str, declaration_accepted: bool, *, ip: str | None, user_agent: str | None) -> dict[str, Any]:
        if p.is_staff:
            raise Forbidden("Only the applicant can accept an offer.")
        if not declaration_accepted:
            raise Unprocessable("Confirm the declaration to accept the offer.", errors=[{"field": "declaration_accepted", "message": "Tick the declaration."}])
        self.sweep_expired(app_ids=[app_id])
        with self.db.session() as s:
            app, row = self._load(s, p, app_id)
            if row.status != "OPEN" or app.status != "APPROVED":
                raise Conflict(f"This offer is {row.status.lower()} and can no longer be accepted.")
            opt = next((o for o in row.options if o["id"] == option_id), None)
            if opt is None:
                raise NotFound("That option is not part of this offer.")
            if not opt["within_sanction"] or (opt["code"] != "SANCTIONED" and not opt["affordable"]):
                raise Conflict("That option is outside the approved sanction.")
            terms = {k: opt[k] for k in ("amount", "tenure_months", "rate_pa", "emi", "processing_fee", "gst_on_fee", "net_disbursal",
                                         "total_interest", "total_payable", "apr")}
            digest = hashlib.sha256(canonical(terms)).hexdigest()
            s.add(OfferAcceptance(application_id=app_id, option_id=option_id, terms=terms, terms_sha256=digest, declaration_version=DECLARATION_VERSION,
                                  accepted_by=p.user_id, ip_address=ip, user_agent=(user_agent or "")[:300] or None))
            row.status, row.closed_at = "ACCEPTED", utcnow()
            emit(s, "offer.accepted", app_id, {"application_id": str(app_id), "option_id": option_id, "terms_sha256": digest, **terms})
        return self.view(p, app_id)

    def decline(self, p: Principal, app_id: uuid.UUID, reason: str | None) -> dict[str, Any]:
        if p.is_staff:
            raise Forbidden("Only the applicant can decline an offer.")
        with self.db.session() as s:
            app, row = self._load(s, p, app_id)
            if row.status != "OPEN":
                raise Conflict(f"This offer is already {row.status.lower()}.")
            row.status, row.closed_at = "DECLINED", utcnow()
            self.intake._transition(s, app, "withdraw", p, f"Offer declined{': ' + reason.strip()[:200] if reason and reason.strip() else ''}")
            emit(s, "offer.declined", app_id, {"application_id": str(app_id)})
        return self.view(p, app_id)

    def request_review(self, p: Principal, app_id: uuid.UUID, path_code: str, note: str | None) -> dict[str, Any]:
        if p.is_staff:
            raise Forbidden("Only the applicant can ask for a review.")
        with self.db.session() as s:
            app, row = self._load(s, p, app_id)
            if row.status != "OPEN" or not row.paths:
                raise Conflict("There is no open counter-offer to review.")
            path = next((x for x in row.paths["paths"] if x["code"] == path_code), None)
            if path is None:
                raise NotFound("That option is not available for this application.")
            if any(r["path"] == path_code for r in row.review_requests):
                raise Conflict("You have already asked for this.")
            req = {"path": path_code, "title": path["title"], "detail": path, "note": (note or "").strip()[:500] or None,
                   "by": p.user_id, "at": utcnow().isoformat(), "requested_amount": row.requested_paise}
            row.review_requests = [*row.review_requests, req]
            emit(s, "offer.review_requested", app_id, {"application_id": str(app_id), "path": path_code})
        return self.view(p, app_id)

    # ------------------------------------------------------------------ staff
    def add_option(self, p: Principal, app_id: uuid.UUID, amount: int, tenure: int) -> dict[str, Any]:
        if not p.is_staff:
            raise Forbidden("Only staff can add an option.")
        with self.db.session() as s:
            app, row = self._load(s, p, app_id)
            if row.status != "OPEN":
                raise Conflict("Options can only be added to an open offer.")
            dec = s.get(CreditDecision, row.decision_id)
            fr = OE.Frontier(self._elig(s, dec), Decimal(dec.rate_pa))
            if amount > row.sanctioned_paise:
                raise Unprocessable("A custom option cannot exceed the sanctioned amount.")
            if not fr.affordable(amount, tenure):
                raise Unprocessable(f"Not affordable or outside 12–{fr.t_max} months at {dec.rate_pa}%.")
            opt = OE.option("CUSTOM", f"Offered by {p.user_id}", amount, tenure, Decimal(dec.rate_pa), fr)
            if any(o["id"] == opt["id"] for o in row.options):
                raise Conflict("That option is already on the offer.")
            row.options = [*row.options, opt]
        return self.view(p, app_id)

    # ------------------------------------------------------------------ expiry and events
    def sweep_expired(self, now: datetime | None = None, app_ids: list[uuid.UUID] | None = None) -> int:
        now = now or utcnow()
        n = 0
        with self.db.session() as s:
            q = select(OfferSet).where(OfferSet.status == "OPEN", OfferSet.valid_until < now)
            if app_ids is not None:
                q = q.where(OfferSet.application_id.in_(app_ids))
            for row in s.scalars(q):
                row.status, row.closed_at = "EXPIRED", now
                app = s.get(Application, row.application_id)
                if app is not None and app.status == "APPROVED":
                    self.intake._transition(s, app, "lapse", SYSTEM, f"Offer not accepted within {OE.VALID_DAYS} days")
                emit(s, "offer.expired", row.application_id, {"application_id": str(row.application_id)})
                n += 1
        return n

    def on_event(self, event: dict[str, Any]) -> None:
        app_id = (event.get("payload") or {}).get("application_id") or event.get("aggregate_id")
        if app_id:
            with self._lock:
                self._dirty.add(app_id)

    def flush(self) -> int:
        with self._lock:
            dirty, self._dirty = self._dirty, set()
        return sum(1 for a in dirty if self.generate(uuid.UUID(a)) is not None)
