"""Intake use-cases. Every public method is one unit of work (one DB transaction).

Complexity per call (n = applications, a ≤ 4 applicants, f = fields in a section):
create O(log n) · read O(log n) · section save O(log n + f) · submit O(log n + f_total)
· list page O(log n + k) · counts O(S).
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import select, tuple_, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, noload

from app.core.auth import Principal, Role
from app.core.config import Settings
from app.core.crypto import BlindIndexer, Cipher, mask_aadhaar_last4, mask_mobile, mask_pan
from app.core.db import Database
from app.core.errors import (
    Conflict,
    DuplicateApplication,
    Forbidden,
    NotFound,
    PreconditionRequired,
    Unprocessable,
    VersionConflict,
)
from app.core.pagination import decode_cursor, encode_cursor
from app.core.time import today_ist, utcnow
from app.events.outbox import emit
from app.intake import checklist as CL
from app.intake import policy as P
from app.intake import precheck as PC
from app.intake import schemas as SC
from app.intake import state_machine as SM
from app.intake import validators as V
from app.intake.enums import (
    EARNING_TYPES,
    PRODUCT_OF_PURPOSE,
    PROPERTY_OPTIONAL_PURPOSES,
    PURPOSES_BY_PRODUCT,
    REQUIRED_CONSENTS,
    SELF_EMPLOYED_TYPES,
    ApplicantRole,
    ApplicationStatus,
    ConsentPurpose,
    EmploymentType,
    ObligationType,
    Occupancy,
    Product,
    PropertyType,
    Purpose,
    TransactionType,
    label,
)
from app.intake.models import (
    Applicant,
    Application,
    CaseCounter,
    Consent,
    StatusCount,
    StatusHistory,
)
from app.vault.aadhaar_vault import AadhaarVault

SYSTEM = Principal(user_id="system", role=Role.ADMIN)
APPLICANT_SECTIONS = {"personal": SC.PersonalSectionIn, "employment": SC.EmploymentSectionIn, "financials": SC.FinancialsSectionIn}
_ETAG = re.compile(r'^(?:W/)?"?v?(\d+)"?$')


def parse_if_match(header: str | None) -> int:
    if not header:
        raise PreconditionRequired("Send If-Match with the application version you last loaded (e.g. \"v3\").")
    m = _ETAG.match(header.strip())
    if not m:
        raise Unprocessable("If-Match must look like \"v3\".")
    return int(m.group(1))


@dataclass(slots=True)
class FieldError:
    field: str
    message: str

    def as_dict(self) -> dict[str, str]:
        return {"field": self.field, "message": self.message}


class IntakeService:
    def __init__(self, db: Database, vault: AadhaarVault, cipher: Cipher, indexer: BlindIndexer, settings: Settings) -> None:
        self.db = db
        self.vault = vault
        self.cipher = cipher
        self.indexer = indexer
        self.settings = settings

    # ------------------------------------------------------------------ setup
    def ensure_reference_rows(self) -> None:
        with self.db.session() as s:
            existing = set(s.scalars(select(StatusCount.status)))
            for st in ApplicationStatus:
                if st.value not in existing:
                    s.add(StatusCount(status=st.value, count=0))

    # ------------------------------------------------------------------ helpers
    def _load(self, s: Session, app_id: uuid.UUID, p: Principal, *, for_write: bool = False) -> Application:
        app = s.get(Application, app_id)
        if app is None or (not p.is_staff and app.owner_id != p.user_id):
            # same answer for "missing" and "not yours": never reveal other people's cases
            raise NotFound("Application not found.")
        if for_write and app.owner_id != p.user_id:
            raise Forbidden("Only the applicant who created this application can change it.")
        return app

    @staticmethod
    def _check_version(app: Application, expected: int) -> None:
        if app.version != expected:
            raise VersionConflict(
                "This application was updated elsewhere. Reload to see the latest details.",
                extra={"current_version": app.version},
            )

    @staticmethod
    def _require_editable(app: Application) -> None:
        if app.status not in SM.EDITABLE:
            raise Conflict("Only draft applications can be edited.", extra={"current_status": app.status})

    @staticmethod
    def _touch(app: Application) -> None:
        # forces an UPDATE of the application row, which bumps its version (optimistic lock)
        app.updated_at = utcnow()

    def _next_case_no(self, s: Session) -> str:
        """One atomic upsert: INSERT (year, 1) ON CONFLICT DO UPDATE last = last + 1 RETURNING last.
        O(log n), race-free on both SQLite and PostgreSQL."""
        year = today_ist().year
        dialect = s.get_bind().dialect.name
        if dialect == "postgresql":
            from sqlalchemy.dialects.postgresql import insert
        else:
            from sqlalchemy.dialects.sqlite import insert
        stmt = insert(CaseCounter).values(year=year, last=1)
        stmt = stmt.on_conflict_do_update(index_elements=[CaseCounter.year], set_={"last": CaseCounter.last + 1})
        seq = s.execute(stmt.returning(CaseCounter.last)).scalar_one()
        return f"NIR-{year}-{seq:06d}"

    @staticmethod
    def _bump_count(s: Session, status: str, delta: int) -> None:
        s.execute(update(StatusCount).where(StatusCount.status == status).values(count=StatusCount.count + delta))

    def _transition(self, s: Session, app: Application, action_name: str, p: Principal, reason: str | None = None) -> None:
        action = SM.resolve(action_name, ApplicationStatus(app.status))
        if action.staff_only and not p.is_staff:
            raise Forbidden("Only underwriters and admins can do this.")
        if action.owner_only and app.owner_id != p.user_id:
            raise Forbidden("Only the applicant can do this.")
        src, dst = app.status, action.target.value
        now = utcnow()
        app.status = dst
        app.updated_at = now
        if action.target in SM.TERMINAL:
            app.closed_at = now
        self._bump_count(s, src, -1)
        self._bump_count(s, dst, +1)
        s.add(StatusHistory(application_id=app.id, from_status=src, to_status=dst, action=action_name,
                            actor_id=p.user_id, actor_role=p.role.value, reason=reason))
        emit(s, f"application.{action.target.value.lower()}", app.id, self._event_payload(app, p, reason))

    @staticmethod
    def _event_payload(app: Application, p: Principal, reason: str | None = None) -> dict[str, Any]:
        # ids and business facts only — no personal data in events
        return {
            "application_id": str(app.id), "case_no": app.case_no, "status": app.status,
            "product": app.product, "purpose": app.purpose, "amount_paise": app.amount_paise,
            "actor_id": p.user_id, "actor_role": p.role.value, "reason": reason,
        }

    def _find_applicant(self, app: Application, applicant_id: uuid.UUID) -> Applicant:
        for a in app.applicants:
            if a.id == applicant_id:
                return a
        raise NotFound("Applicant not found in this application.")

    # ------------------------------------------------------------------ create / read
    def create(self, p: Principal, data: SC.CreateApplicationIn) -> dict[str, Any]:
        if p.role != Role.BORROWER:
            raise Forbidden("Applications are created by the borrower (assisted journeys come with the DSA feature).")
        self._check_purpose(data.product, data.purpose)
        with self.db.session() as s:
            app = Application(
                case_no=self._next_case_no(s), owner_id=p.user_id, channel=data.channel.value,
                product=data.product.value, purpose=data.purpose.value, status=ApplicationStatus.DRAFT.value,
                property={},
            )
            app.applicants.append(Applicant(role=ApplicantRole.PRIMARY.value, position=0, personal={}, employment={}, financials={}))
            s.add(app)
            s.flush()
            self._bump_count(s, ApplicationStatus.DRAFT.value, +1)
            s.add(StatusHistory(application_id=app.id, from_status=None, to_status=app.status, action="create",
                                actor_id=p.user_id, actor_role=p.role.value))
            emit(s, "application.created", app.id, self._event_payload(app, p))
            s.flush()
            return self.present(s, app, p)

    def get(self, p: Principal, app_id: uuid.UUID) -> dict[str, Any]:
        with self.db.session() as s:
            return self.present(s, self._load(s, app_id, p), p)

    @staticmethod
    def _check_purpose(product: Product, purpose: Purpose) -> None:
        if PRODUCT_OF_PURPOSE[purpose] != product:
            raise Unprocessable(
                f"'{label(purpose)}' is not available for {label(product)}.",
                errors=[{"field": "purpose", "message": f"Choose a purpose that matches {label(product)}."}],
            )

    # ------------------------------------------------------------------ draft sections
    def patch_loan(self, p: Principal, app_id: uuid.UUID, expected: int, data: SC.LoanSectionIn) -> dict[str, Any]:
        with self.db.session() as s:
            app = self._load(s, app_id, p, for_write=True)
            self._require_editable(app)
            self._check_version(app, expected)
            changes = data.to_storage()
            product = Product(changes.get("product") or app.product)
            purpose = Purpose(changes.get("purpose") or app.purpose)
            if "product" in changes and "purpose" not in changes and PRODUCT_OF_PURPOSE[purpose] != product:
                purpose = PURPOSES_BY_PRODUCT[product][0]  # switching product resets to its first purpose
            self._check_purpose(product, purpose)
            app.product, app.purpose = product.value, purpose.value
            if "amount" in changes:
                app.amount_paise = changes["amount"]
            if "tenure_months" in changes:
                app.tenure_months = changes["tenure_months"]
            if "emi_day" in changes:
                app.emi_day = changes["emi_day"]
            self._touch(app)
            s.flush()
            return self.present(s, app, p)

    def patch_property(self, p: Principal, app_id: uuid.UUID, expected: int, data: SC.PropertySectionIn) -> dict[str, Any]:
        with self.db.session() as s:
            app = self._load(s, app_id, p, for_write=True)
            self._require_editable(app)
            self._check_version(app, expected)
            app.property = {**(app.property or {}), **data.to_storage()}
            self._touch(app)
            s.flush()
            return self.present(s, app, p)

    def add_applicant(self, p: Principal, app_id: uuid.UUID, expected: int, data: SC.AddApplicantIn) -> dict[str, Any]:
        with self.db.session() as s:
            app = self._load(s, app_id, p, for_write=True)
            self._require_editable(app)
            self._check_version(app, expected)
            if len(app.applicants) - 1 >= P.MAX_CO_APPLICANTS:
                raise Conflict(f"An application can have at most {P.MAX_CO_APPLICANTS} co-applicants.")
            used = {a.position for a in app.applicants}
            position = next(i for i in range(1, P.MAX_CO_APPLICANTS + 1) if i not in used)
            app.applicants.append(Applicant(
                role=ApplicantRole.CO_APPLICANT.value, position=position,
                relationship_to_primary=data.relationship_to_primary.value, personal={}, employment={}, financials={},
            ))
            self._touch(app)
            s.flush()
            return self.present(s, app, p)

    def remove_applicant(self, p: Principal, app_id: uuid.UUID, applicant_id: uuid.UUID, expected: int) -> dict[str, Any]:
        with self.db.session() as s:
            app = self._load(s, app_id, p, for_write=True)
            self._require_editable(app)
            self._check_version(app, expected)
            a = self._find_applicant(app, applicant_id)
            if a.role == ApplicantRole.PRIMARY.value:
                raise Conflict("The primary applicant cannot be removed.")
            app.applicants.remove(a)
            self._touch(app)
            s.flush()
            return self.present(s, app, p)

    def patch_applicant(self, p: Principal, app_id: uuid.UUID, applicant_id: uuid.UUID, section: str,
                        expected: int, raw: dict[str, Any]) -> dict[str, Any]:
        schema = APPLICANT_SECTIONS.get(section)
        if schema is None:
            raise NotFound(f"Unknown section '{section}'. Use one of: {', '.join(APPLICANT_SECTIONS)}.")
        data = schema.model_validate(raw)
        with self.db.session() as s:
            app = self._load(s, app_id, p, for_write=True)
            self._require_editable(app)
            self._check_version(app, expected)
            a = self._find_applicant(app, applicant_id)
            changes = data.to_storage()
            if section == "personal":
                self._apply_personal(app, a, changes)
            elif section == "employment":
                if changes.get("employment_type") == EmploymentType.NOT_EARNING.value and a.role == ApplicantRole.PRIMARY.value:
                    raise Unprocessable("The primary applicant must have an income.",
                                        errors=[{"field": "employment_type", "message": "The primary applicant must have an income."}])
                a.employment = {**(a.employment or {}), **changes}
            else:
                a.financials = {**(a.financials or {}), **changes}
            a.updated_at = utcnow()
            self._touch(app)
            s.flush()
            return self.present(s, app, p)

    def _apply_personal(self, app: Application, a: Applicant, changes: dict[str, Any]) -> None:
        if "relationship_to_primary" in changes:
            if a.role == ApplicantRole.PRIMARY.value:
                raise Unprocessable("The primary applicant has no relationship to set.",
                                    errors=[{"field": "relationship_to_primary", "message": "Not applicable to the primary applicant."}])
            a.relationship_to_primary = changes.pop("relationship_to_primary")
        pan = changes.pop("pan", ...)
        if pan is not ...:
            if pan is None:
                a.pan_enc = a.pan_hmac = None
            else:
                digest = self.indexer.index(pan, purpose="pan")
                if any(o.pan_hmac == digest for o in app.applicants if o.id != a.id):
                    raise Conflict("This PAN is already used by another applicant in this application.",
                                   errors=[{"field": "pan", "message": "Each applicant needs their own PAN."}])
                a.pan_enc, a.pan_hmac = self.cipher.encrypt(pan), digest
        aadhaar = changes.pop("aadhaar", ...)
        if aadhaar is not ...:
            if aadhaar is None:
                a.aadhaar_ref = a.aadhaar_last4 = None
            else:
                a.aadhaar_ref, a.aadhaar_last4 = self.vault.store(aadhaar), aadhaar[-4:]
        mobile = changes.pop("mobile", ...)
        if mobile is not ...:
            a.mobile_enc = None if mobile is None else self.cipher.encrypt(mobile)
        if changes.get("permanent_same_as_current"):
            changes["permanent_address"] = None
        personal = {**(a.personal or {}), **changes}
        names = [personal.get("first_name"), personal.get("middle_name"), personal.get("last_name")]
        a.full_name = " ".join(n for n in names if n) or None
        warning = None
        if a.pan_enc:
            warning = V.pan_name_warning(self.cipher.decrypt(a.pan_enc), personal.get("last_name"), personal.get("first_name"))
        personal["pan_name_warning"] = warning
        a.personal = personal
        if a.role == ApplicantRole.PRIMARY.value:
            app.primary_name = a.full_name

    # ------------------------------------------------------------------ consents
    def record_consent(self, p: Principal, app_id: uuid.UUID, data: SC.ConsentIn, *, ip: str | None, user_agent: str | None) -> dict[str, Any]:
        if data.notice_version != P.CONSENT_NOTICE_VERSION:
            raise Conflict("The consent notice has changed. Please read the latest notice and try again.",
                           extra={"current_notice_version": P.CONSENT_NOTICE_VERSION})
        try:
            applicant_id = uuid.UUID(data.applicant_id)
        except ValueError as exc:
            raise Unprocessable("Invalid applicant id.") from exc
        with self.db.session() as s:
            app = self._load(s, app_id, p, for_write=True)
            if app.status in {st.value for st in SM.TERMINAL}:
                raise Conflict("This application is closed.")
            a = self._find_applicant(app, applicant_id)
            if not data.granted and data.purpose in REQUIRED_CONSENTS and app.status != ApplicationStatus.DRAFT.value:
                emit(s, "application.consent_withdrawn", app.id,
                     {**self._event_payload(app, p), "applicant_id": str(a.id), "purpose": data.purpose.value})
            s.add(Consent(application_id=app.id, applicant_id=a.id, purpose=data.purpose.value, granted=data.granted,
                          notice_version=data.notice_version, channel=app.channel, actor_id=p.user_id,
                          ip_address=ip, user_agent=(user_agent or "")[:300] or None))
            s.flush()
            return self.present(s, app, p)

    @staticmethod
    def _latest_consents(s: Session, app: Application) -> dict[uuid.UUID, dict[str, dict[str, Any]]]:
        rows = s.scalars(
            select(Consent).where(Consent.applicant_id.in_([a.id for a in app.applicants]))
            .order_by(Consent.created_at, Consent.id)
        ).all()
        latest: dict[uuid.UUID, dict[str, dict[str, Any]]] = {a.id: {} for a in app.applicants}
        for c in rows:  # later rows overwrite earlier ones: O(c)
            latest.setdefault(c.applicant_id, {})[c.purpose] = {
                "granted": c.granted, "notice_version": c.notice_version, "at": c.created_at.isoformat(),
            }
        return latest

    # ------------------------------------------------------------------ precheck / submit
    def _precheck_input(self, app: Application) -> PC.PrecheckInput:
        today = today_ist()
        applicants = []
        for a in app.applicants:
            dob = a.personal.get("date_of_birth")
            age = V.age_on(date.fromisoformat(dob), today) if dob else None
            et = a.employment.get("employment_type")
            obligations = tuple(
                PC.ObligationInput(ObligationType(o["type"]), o.get("emi") or 0, o.get("outstanding") or 0, o.get("months_remaining"))
                for o in (a.financials.get("obligations") or [])
            )
            applicants.append(PC.ApplicantInput(
                is_primary=a.role == ApplicantRole.PRIMARY.value, age=age,
                employment_type=EmploymentType(et) if et else None,
                net_monthly_income_paise=a.financials.get("net_monthly_income") or 0,
                other_monthly_income_paise=a.financials.get("other_monthly_income") or 0,
                retirement_age=a.employment.get("retirement_age"), obligations=obligations,
            ))
        prop = app.property or {}
        return PC.PrecheckInput(
            product=Product(app.product), amount_paise=app.amount_paise or 0, tenure_months=app.tenure_months or 0,
            applicants=tuple(applicants),
            property=PC.PropertyInput(
                identified=bool(prop.get("identified")),
                property_type=PropertyType(prop["property_type"]) if prop.get("property_type") else None,
                value_paise=prop.get("value"), stamp_duty_paise=prop.get("stamp_duty_and_registration"),
            ),
        )

    def precheck(self, p: Principal, app_id: uuid.UUID) -> dict[str, Any]:
        with self.db.session() as s:
            app = self._load(s, app_id, p)
            missing = []
            if not app.amount_paise:
                missing.append({"field": "loan/amount", "message": "Enter the loan amount."})
            if not app.tenure_months:
                missing.append({"field": "loan/tenure_months", "message": "Enter the loan tenure."})
            if missing:
                raise Unprocessable("Enter the loan amount and tenure to see an estimate.", errors=missing)
            return PC.run_precheck(self._precheck_input(app)).as_dict()

    def completeness_errors(self, app: Application, consents: dict[uuid.UUID, dict[str, dict[str, Any]]]) -> list[dict[str, str]]:
        """Everything that must be true before submit. O(a · f)."""
        errs: list[FieldError] = []
        add = lambda f, m: errs.append(FieldError(f, m))  # noqa: E731
        product, purpose = Product(app.product), Purpose(app.purpose)
        limits = P.PRODUCT_LIMITS[product]

        # loan
        if not app.amount_paise:
            add("loan/amount", "Enter the loan amount.")
        elif not (limits.min_amount_paise <= app.amount_paise <= limits.max_amount_paise):
            add("loan/amount", f"{label(product)} amount must be between ₹{limits.min_amount_paise // 100:,} and ₹{limits.max_amount_paise // 100:,}.")
        if not app.tenure_months:
            add("loan/tenure_months", "Enter the loan tenure.")
        elif not (limits.min_tenure_months <= app.tenure_months <= limits.max_tenure_months):
            add("loan/tenure_months", f"Tenure must be between {limits.min_tenure_months} and {limits.max_tenure_months} months.")

        # property
        prop = app.property or {}
        needs_property = purpose not in PROPERTY_OPTIONAL_PURPOSES
        if needs_property and not prop.get("identified"):
            add("property/identified", "This loan purpose needs the property details.")
        if prop.get("identified"):
            for key, msg in (("transaction_type", "Choose how the property is being acquired."),
                             ("property_type", "Choose the property type."),
                             ("value", "Enter the property value."),
                             ("address", "Enter the property address.")):
                if not prop.get(key):
                    add(f"property/{key}", msg)
            if product == Product.LAP and prop.get("transaction_type") not in (None, TransactionType.ALREADY_OWNED.value):
                add("property/transaction_type", "For a Loan Against Property, the property must already be owned.")
            if product == Product.LAP and not prop.get("occupancy"):
                add("property/occupancy", "Tell us who occupies the property.")
            if purpose in (Purpose.SELF_CONSTRUCTION, Purpose.PLOT_PLUS_CONSTRUCTION) and not prop.get("construction_cost"):
                add("property/construction_cost", "Enter the estimated construction cost.")
            if prop.get("value") and prop.get("stamp_duty_and_registration") is None and transaction_is_purchase(prop):
                add("property/stamp_duty_and_registration", "Enter stamp duty and registration charges (0 if not known yet).")

        # applicants
        today = today_ist()
        earning = 0
        for i, a in enumerate(app.applicants):
            base = f"applicants/{i}"
            pers, emp, fin = a.personal or {}, a.employment or {}, a.financials or {}
            who = "primary applicant" if a.role == ApplicantRole.PRIMARY.value else f"co-applicant {i}"
            for key, msg in (("first_name", "Enter the first name."), ("last_name", "Enter the last name."),
                             ("date_of_birth", "Enter the date of birth."), ("gender", "Choose a gender."),
                             ("marital_status", "Choose a marital status."), ("current_address", "Enter the current address."),
                             ("residence_type", "Choose the residence type.")):
                if not pers.get(key):
                    add(f"{base}/personal/{key}", msg)
            if not a.pan_hmac:
                add(f"{base}/personal/pan", f"Enter the PAN of the {who}.")
            if not a.mobile_enc:
                add(f"{base}/personal/mobile", "Enter the mobile number.")
            if a.role == ApplicantRole.PRIMARY.value and not pers.get("email"):
                add(f"{base}/personal/email", "Enter the email address.")
            if not pers.get("permanent_same_as_current") and not pers.get("permanent_address"):
                add(f"{base}/personal/permanent_address", "Enter the permanent address or tick 'same as current'.")
            if a.role != ApplicantRole.PRIMARY.value and not a.relationship_to_primary:
                add(f"{base}/personal/relationship_to_primary", "Choose the relationship to the primary applicant.")
            if pers.get("date_of_birth"):
                age = V.age_on(date.fromisoformat(pers["date_of_birth"]), today)
                lo, hi = ((P.PRIMARY_MIN_AGE, P.PRIMARY_MAX_AGE) if a.role == ApplicantRole.PRIMARY.value
                          else (P.CO_APPLICANT_MIN_AGE, P.CO_APPLICANT_MAX_AGE))
                if not lo <= age <= hi:
                    add(f"{base}/personal/date_of_birth", f"The {who} must be between {lo} and {hi} years old (now {age}).")

            et = emp.get("employment_type")
            if not et:
                add(f"{base}/employment/employment_type", "Choose the employment type.")
            else:
                et = EmploymentType(et)
                required: tuple[tuple[str, str], ...] = ()
                if et == EmploymentType.SALARIED:
                    required = (("employer_name", "Enter the employer name."), ("organisation_type", "Choose the organisation type."),
                                ("months_in_current_job", "Enter time in the current job."),
                                ("total_experience_months", "Enter total work experience."))
                elif et == EmploymentType.SELF_EMPLOYED_BUSINESS:
                    required = (("business_name", "Enter the business name."), ("business_vintage_months", "Enter how long the business has run."),
                                ("annual_turnover", "Enter the annual turnover."), ("organisation_type", "Choose the business constitution."))
                elif et == EmploymentType.SELF_EMPLOYED_PROFESSIONAL:
                    required = (("profession", "Choose the profession."), ("business_vintage_months", "Enter years in practice."))
                for key, msg in required:
                    if emp.get(key) is None:
                        add(f"{base}/employment/{key}", msg)
                if et in SELF_EMPLOYED_TYPES and emp.get("gstin") and a.pan_enc:
                    if V.gstin_pan(emp["gstin"]) != self.cipher.decrypt(a.pan_enc):
                        add(f"{base}/employment/gstin", "The PAN inside the GSTIN does not match this applicant's PAN.")
                if et in EARNING_TYPES:
                    earning += 1
                    if not fin.get("net_monthly_income"):
                        add(f"{base}/financials/net_monthly_income", "Enter the monthly take-home income.")
                    if not fin.get("gross_monthly_income"):
                        add(f"{base}/financials/gross_monthly_income", "Enter the gross monthly income.")

            got = consents.get(a.id, {})
            for purpose_ in REQUIRED_CONSENTS:
                c = got.get(purpose_.value)
                if not c or not c["granted"]:
                    add(f"{base}/consents/{purpose_.value}", f"Consent needed from the {who}: {label(purpose_)}.")
        if earning == 0:
            add("applicants", "At least one applicant must have an income.")
        return [e.as_dict() for e in errs]

    def _dedupe_key(self, app: Application) -> str:
        primary = app.applicants[0]
        prop = app.property or {}
        if prop.get("identified") and prop.get("address"):
            addr = prop["address"]
            fingerprint = addr.get("pincode", "") + "|" + re.sub(r"[^a-z0-9]", "", (addr.get("line1") or "").lower())
        else:
            fingerprint = "UNIDENTIFIED"
        return self.indexer.index(f"{primary.pan_hmac}|{app.product}|{fingerprint}", purpose="dedupe")

    def submit(self, p: Principal, app_id: uuid.UUID, expected: int) -> dict[str, Any]:
        with self.db.session() as s:
            app = self._load(s, app_id, p, for_write=True)
            self._check_version(app, expected)
            SM.resolve("submit", ApplicationStatus(app.status))
            consents = self._latest_consents(s, app)
            errors = self.completeness_errors(app, consents)
            if errors:
                raise Unprocessable(f"{len(errors)} detail(s) need attention before submitting.", errors=errors)

            key = self._dedupe_key(app)
            clash = s.scalar(select(Application.case_no).where(
                Application.dedupe_key == key, Application.closed_at.is_(None), Application.id != app.id))
            if clash:
                raise DuplicateApplication(
                    f"An active application ({clash}) already exists for this PAN and property. "
                    "Withdraw it first or continue with that application.", extra={"existing_case_no": clash})
            app.dedupe_key = key
            result = PC.run_precheck(self._precheck_input(app))
            app.precheck = result.as_dict()
            app.policy_version = P.POLICY_VERSION
            app.checklist = self._checklist(app)
            app.submitted_at = utcnow()
            self._transition(s, app, "submit", p)
            try:
                s.flush()
            except IntegrityError as exc:  # concurrent submit of a duplicate won the race
                raise DuplicateApplication("An active application already exists for this PAN and property.") from exc
            return self.present(s, app, p)

    @staticmethod
    def _checklist(app: Application) -> list[dict[str, Any]]:
        prop = app.property or {}
        case = CL.CaseFacts(
            product=Product(app.product), purpose=Purpose(app.purpose), property_identified=bool(prop.get("identified")),
            transaction_type=TransactionType(prop["transaction_type"]) if prop.get("transaction_type") else None,
            occupancy=Occupancy(prop["occupancy"]) if prop.get("occupancy") else None,
        )
        people = [
            CL.ApplicantFacts(
                applicant_id=str(a.id), name=a.full_name or "",
                employment_type=EmploymentType(a.employment["employment_type"]) if a.employment.get("employment_type") else None,
                has_loan_obligations=CL.has_loan_obligations([o["type"] for o in a.financials.get("obligations") or []]),
                has_gstin=bool(a.employment.get("gstin")),
            )
            for a in app.applicants
        ]
        return CL.build_checklist(case, people)

    # ------------------------------------------------------------------ other transitions
    def withdraw(self, p: Principal, app_id: uuid.UUID, expected: int, reason: str) -> dict[str, Any]:
        with self.db.session() as s:
            app = self._load(s, app_id, p)
            if not p.is_staff and app.owner_id != p.user_id:
                raise Forbidden("You cannot withdraw this application.")
            self._check_version(app, expected)
            self._transition(s, app, "withdraw", p, reason)
            s.flush()
            return self.present(s, app, p)

    def handoff(self, p: Principal, app_id: uuid.UUID, expected: int, note: str | None) -> dict[str, Any]:
        with self.db.session() as s:
            app = self._load(s, app_id, p)
            self._check_version(app, expected)
            self._transition(s, app, "handoff", p, note)
            s.flush()
            return self.present(s, app, p)

    def expire_stale_drafts(self, *, now: datetime | None = None, batch: int = 500) -> int:
        """Drafts idle longer than the policy are expired. Uses ix_app_status_updated: O(log n + k)."""
        cutoff = (now or utcnow()) - timedelta(days=self.settings.draft_expiry_days)
        with self.db.session() as s:
            apps = s.scalars(
                select(Application).options(noload(Application.applicants))
                .where(Application.status == ApplicationStatus.DRAFT.value, Application.updated_at < cutoff)
                .order_by(Application.updated_at).limit(batch)
            ).all()
            for app in apps:
                self._transition(s, app, "expire", SYSTEM, f"No activity for {self.settings.draft_expiry_days} days")
            return len(apps)

    # ------------------------------------------------------------------ queries
    def list(self, p: Principal, *, status: ApplicationStatus | None, cursor: str | None, limit: int,
             case_no: str | None = None, pan: str | None = None) -> dict[str, Any]:
        q = select(Application).options(noload(Application.applicants))
        if not p.is_staff:
            q = q.where(Application.owner_id == p.user_id)
        if status:
            q = q.where(Application.status == status.value)
        if case_no:
            q = q.where(Application.case_no == case_no.strip().upper())
        if pan:
            if not p.is_staff:
                raise Forbidden("Only staff can search by PAN.")
            try:
                digest = self.indexer.index(V.normalise_pan(pan), purpose="pan")
            except ValueError as exc:
                raise Unprocessable(str(exc), errors=[{"field": "pan", "message": str(exc)}]) from exc
            q = q.where(Application.id.in_(select(Applicant.application_id).where(Applicant.pan_hmac == digest)))
        if cursor:
            ts, last_id = decode_cursor(cursor)
            q = q.where(tuple_(Application.created_at, Application.id) < (ts, last_id))
        q = q.order_by(Application.created_at.desc(), Application.id.desc()).limit(limit + 1)
        with self.db.session() as s:
            rows = s.scalars(q).all()
        page, more = rows[:limit], len(rows) > limit
        return {
            "items": [self.summary(a) for a in page],
            "next_cursor": encode_cursor(page[-1].created_at, page[-1].id) if more and page else None,
        }

    def history(self, p: Principal, app_id: uuid.UUID) -> list[dict[str, Any]]:
        with self.db.session() as s:
            app = self._load(s, app_id, p)
            rows = s.scalars(select(StatusHistory).where(StatusHistory.application_id == app.id)
                             .order_by(StatusHistory.created_at, StatusHistory.id)).all()
            return [{"from_status": h.from_status, "to_status": h.to_status, "action": h.action, "actor_id": h.actor_id,
                     "actor_role": h.actor_role, "reason": h.reason, "at": h.created_at.isoformat()} for h in rows]

    def counts(self, p: Principal) -> dict[str, int]:
        if not p.is_staff:
            raise Forbidden("Only staff can view queue totals.")
        with self.db.session() as s:
            return {r.status: r.count for r in s.scalars(select(StatusCount))}

    # ------------------------------------------------------------------ presentation
    @staticmethod
    def summary(app: Application) -> dict[str, Any]:
        return {
            "id": str(app.id), "case_no": app.case_no, "status": app.status, "product": app.product,
            "purpose": app.purpose, "amount": SC.to_rupees(app.amount_paise), "tenure_months": app.tenure_months,
            "primary_name": app.primary_name, "channel": app.channel,
            "precheck_outcome": (app.precheck or {}).get("outcome"),
            "created_at": app.created_at.isoformat(), "updated_at": app.updated_at.isoformat(),
            "submitted_at": app.submitted_at.isoformat() if app.submitted_at else None,
        }

    def present(self, s: Session, app: Application, p: Principal) -> dict[str, Any]:
        consents = self._latest_consents(s, app)
        is_owner = app.owner_id == p.user_id
        return {
            **self.summary(app),
            "version": app.version,
            "owner_id": app.owner_id,
            "loan": {
                "product": app.product, "purpose": app.purpose, "amount": SC.to_rupees(app.amount_paise),
                "tenure_months": app.tenure_months, "emi_day": app.emi_day,
            },
            "property": _money_out(app.property or {}, SC.PropertySectionIn.MONEY),
            "applicants": [self._present_applicant(a, consents.get(a.id, {})) for a in app.applicants],
            "precheck": app.precheck,
            "checklist": app.checklist,
            "policy_version": app.policy_version,
            "allowed_actions": SM.allowed_actions(ApplicationStatus(app.status), p, is_owner=is_owner),
            "closed_at": app.closed_at.isoformat() if app.closed_at else None,
        }

    def _present_applicant(self, a: Applicant, consents: dict[str, dict[str, Any]]) -> dict[str, Any]:
        pan = self.cipher.decrypt(a.pan_enc) if a.pan_enc else None
        mobile = self.cipher.decrypt(a.mobile_enc) if a.mobile_enc else None
        personal = dict(a.personal or {})
        warning = personal.pop("pan_name_warning", None)
        financials = _money_out(a.financials or {}, SC.FinancialsSectionIn.MONEY)
        if financials.get("obligations"):
            financials["obligations"] = [_money_out(o, SC.ObligationIn.MONEY) for o in financials["obligations"]]
        return {
            "id": str(a.id), "role": a.role, "position": a.position, "relationship_to_primary": a.relationship_to_primary,
            "full_name": a.full_name,
            "personal": {**personal, "pan_masked": mask_pan(pan), "aadhaar_masked": mask_aadhaar_last4(a.aadhaar_last4),
                         "mobile_masked": mask_mobile(mobile), "has_aadhaar": a.aadhaar_ref is not None},
            "employment": _money_out(a.employment or {}, SC.EmploymentSectionIn.MONEY),
            "financials": financials,
            "consents": {cp.value: consents.get(cp.value) for cp in ConsentPurpose},
            "warnings": [warning] if warning else [],
        }


def transaction_is_purchase(prop: dict[str, Any]) -> bool:
    return prop.get("transaction_type") in (TransactionType.BUILDER_PURCHASE.value, TransactionType.RESALE.value,
                                            TransactionType.PLOT_PURCHASE.value)


def _money_out(data: dict[str, Any], money_keys: frozenset[str]) -> dict[str, Any]:
    return {k: (SC.to_rupees(v) if k in money_keys else v) for k, v in data.items()}
