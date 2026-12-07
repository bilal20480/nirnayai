"""Document checklist generated from the applicant profile.

The rule table is loaded once at import; building a checklist scans it once per applicant:
O(r · a) with r ≈ 25 rules and a ≤ 4 applicants, i.e. effectively constant. No database
access. Feature 2 (document upload/OCR) consumes this list.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from app.intake.enums import (
    EmploymentType,
    ObligationType,
    Occupancy,
    Product,
    Purpose,
    TransactionType,
)


@dataclass(frozen=True, slots=True)
class ApplicantFacts:
    applicant_id: str
    name: str
    employment_type: EmploymentType | None
    has_loan_obligations: bool
    has_gstin: bool


@dataclass(frozen=True, slots=True)
class CaseFacts:
    product: Product
    purpose: Purpose
    property_identified: bool
    transaction_type: TransactionType | None
    occupancy: Occupancy | None


@dataclass(frozen=True, slots=True)
class DocRule:
    code: str
    label: str
    why: str
    applies: Callable[..., bool]
    accepts: tuple[str, ...] = ()


_ET = EmploymentType
_SALARIED = {_ET.SALARIED}
_SE = {_ET.SELF_EMPLOYED_BUSINESS, _ET.SELF_EMPLOYED_PROFESSIONAL}

APPLICANT_RULES: tuple[DocRule, ...] = (
    DocRule("PAN_CARD", "PAN card", "Mandatory identity document for loans (KYC).", lambda a: True),
    DocRule("PHOTO", "Recent passport-size photograph", "Identity verification.", lambda a: True),
    DocRule(
        "ADDRESS_PROOF", "Proof of address", "KYC: any one officially valid document.", lambda a: True,
        accepts=("Aadhaar (masked: first 8 digits hidden)", "Passport", "Voter ID", "Driving licence"),
    ),
    DocRule("SALARY_SLIPS_3M", "Salary slips — last 3 months", "Confirms current monthly income.", lambda a: a.employment_type in _SALARIED),
    DocRule("FORM_16_2Y", "Form 16 — last 2 years", "Confirms annual income and tax deducted.", lambda a: a.employment_type in _SALARIED),
    DocRule("BANK_STATEMENT_6M", "Bank statement — last 6 months (salary account)", "Shows salary credits and existing EMIs.",
            lambda a: a.employment_type in _SALARIED | {_ET.PENSIONER}),
    DocRule("PENSION_PROOF", "Pension payment order and last 3 pension slips", "Confirms pension income.", lambda a: a.employment_type == _ET.PENSIONER),
    DocRule("ITR_3Y", "Income tax returns with computation — last 3 years", "Main income proof for the self-employed.", lambda a: a.employment_type in _SE),
    DocRule("FINANCIALS_2Y", "Audited balance sheet and P&L — last 2 years", "Shows business turnover and profit.", lambda a: a.employment_type == _ET.SELF_EMPLOYED_BUSINESS),
    DocRule("BANK_STATEMENT_12M", "Bank statements — last 12 months (all business accounts)", "Shows business cash flow and EMIs.", lambda a: a.employment_type in _SE),
    DocRule(
        "BUSINESS_PROOF", "Proof of business existence", "Confirms the business has run for the stated years.",
        lambda a: a.employment_type == _ET.SELF_EMPLOYED_BUSINESS,
        accepts=("GST registration certificate", "Udyam registration", "Shop and establishment licence"),
    ),
    DocRule("GST_RETURNS_12M", "GST returns — last 12 months", "Cross-checks turnover.", lambda a: a.has_gstin),
    DocRule("QUALIFICATION_PROOF", "Professional qualification and registration certificate", "Confirms the profession.",
            lambda a: a.employment_type == _ET.SELF_EMPLOYED_PROFESSIONAL),
    DocRule("LOAN_STATEMENTS_12M", "Statements of existing loans — last 12 months", "Confirms current EMIs and repayment track.",
            lambda a: a.has_loan_obligations),
)

_P = Purpose
_BT = {_P.BALANCE_TRANSFER, _P.LAP_BALANCE_TRANSFER}
_BUILD = {_P.SELF_CONSTRUCTION, _P.PLOT_PLUS_CONSTRUCTION, _P.EXTENSION, _P.RENOVATION}

CASE_RULES: tuple[DocRule, ...] = (
    DocRule("ALLOTMENT_LETTER", "Builder allotment letter", "Confirms the unit allotted to you.",
            lambda c: c.purpose == _P.PURCHASE_BUILDER and c.property_identified),
    DocRule("BUILDER_BUYER_AGREEMENT", "Builder-buyer agreement", "Sets the price and payment schedule.",
            lambda c: c.purpose == _P.PURCHASE_BUILDER and c.property_identified),
    DocRule("PAYMENT_RECEIPTS", "Receipts of payments made to the builder", "Shows your own contribution.",
            lambda c: c.purpose == _P.PURCHASE_BUILDER and c.property_identified),
    DocRule("SALE_AGREEMENT", "Agreement for sale", "Sets the price agreed with the seller.",
            lambda c: c.purpose == _P.PURCHASE_RESALE and c.property_identified),
    DocRule("TITLE_CHAIN", "Chain of title documents (previous sale deeds)", "Proves clear ownership of the property.",
            lambda c: c.property_identified and (c.purpose == _P.PURCHASE_RESALE or c.product == Product.LAP)),
    DocRule("TITLE_DEED", "Title deed / sale deed of the property", "Proves you own the property or plot.",
            lambda c: c.purpose in _BUILD | {_P.TOP_UP} or c.product == Product.LAP),
    DocRule("APPROVED_PLAN", "Approved building plan", "Confirms construction is legal.",
            lambda c: c.property_identified and (c.purpose in _BUILD or c.product == Product.LAP or c.purpose == _P.PURCHASE_RESALE)),
    DocRule("COST_ESTIMATE", "Construction cost estimate from an architect or engineer", "Basis for the loan amount.",
            lambda c: c.purpose in _BUILD),
    DocRule("ENCUMBRANCE_CERT", "Encumbrance certificate — last 13 years", "Shows there are no existing charges on the property.",
            lambda c: c.property_identified and (c.purpose == _P.PURCHASE_RESALE or c.product == Product.LAP)),
    DocRule("PROPERTY_TAX_RECEIPT", "Latest property tax receipt", "Confirms the property record and dues.",
            lambda c: c.product == Product.LAP or c.purpose in {_P.EXTENSION, _P.RENOVATION, _P.TOP_UP}),
    DocRule("OCCUPANCY_CERT", "Occupancy / completion certificate", "Confirms the building is complete and approved.",
            lambda c: c.property_identified and (c.purpose == _P.PURCHASE_RESALE or c.product == Product.LAP)
            and c.occupancy != Occupancy.UNDER_CONSTRUCTION),
    DocRule("RENT_AGREEMENT", "Current rent agreement", "Supports rental income and occupancy.",
            lambda c: c.product == Product.LAP and c.occupancy == Occupancy.RENTED),
    DocRule("EXISTING_SANCTION_LETTER", "Sanction letter of the existing loan", "Needed to take over the loan.", lambda c: c.purpose in _BT),
    DocRule("EXISTING_LOAN_STATEMENT", "Existing loan statement — last 12 months", "Shows repayment track on the loan being transferred.",
            lambda c: c.purpose in _BT | {_P.TOP_UP}),
    DocRule("LIST_OF_DOCUMENTS", "List of property documents held by the current lender", "Needed to collect originals at transfer.",
            lambda c: c.purpose in _BT),
    DocRule("FORECLOSURE_LETTER", "Foreclosure letter from the current lender", "Gives the exact amount to close the old loan.",
            lambda c: c.purpose in _BT),
)

_LOAN_TYPES = frozenset(set(ObligationType) - {ObligationType.CREDIT_CARD})


def build_checklist(case: CaseFacts, applicants: list[ApplicantFacts]) -> list[dict]:
    items: list[dict] = []
    for a in applicants:
        for r in APPLICANT_RULES:
            if r.applies(a):
                items.append({
                    "code": r.code, "label": r.label, "why": r.why, "accepts": list(r.accepts),
                    "scope": "APPLICANT", "applicant_id": a.applicant_id, "applicant_name": a.name,
                    "status": "PENDING",
                })
    for r in CASE_RULES:
        if r.applies(case):
            items.append({
                "code": r.code, "label": r.label, "why": r.why, "accepts": list(r.accepts),
                "scope": "CASE", "applicant_id": None, "applicant_name": None, "status": "PENDING",
            })
    return items


def has_loan_obligations(obligation_types: list[str]) -> bool:
    return any(t in _LOAN_TYPES for t in obligation_types)
