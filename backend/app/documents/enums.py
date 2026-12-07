"""Vocabularies for documents (Feature 2)."""

from __future__ import annotations

from enum import StrEnum


class DocStatus(StrEnum):
    QUEUED = "QUEUED"
    PROCESSING = "PROCESSING"
    VERIFIED = "VERIFIED"
    NEEDS_REVIEW = "NEEDS_REVIEW"
    REJECTED = "REJECTED"
    FAILED = "FAILED"
    DELETED = "DELETED"


FINAL_STATUSES = frozenset({DocStatus.VERIFIED, DocStatus.NEEDS_REVIEW, DocStatus.REJECTED, DocStatus.FAILED})
ACTIVE_STATUSES = frozenset(set(DocStatus) - {DocStatus.DELETED, DocStatus.REJECTED, DocStatus.FAILED})


class DocType(StrEnum):
    PAN_CARD = "PAN_CARD"
    AADHAAR = "AADHAAR"
    PASSPORT = "PASSPORT"
    VOTER_ID = "VOTER_ID"
    DRIVING_LICENCE = "DRIVING_LICENCE"
    PHOTO = "PHOTO"
    SALARY_SLIP = "SALARY_SLIP"
    FORM_16 = "FORM_16"
    ITR = "ITR"
    BANK_STATEMENT = "BANK_STATEMENT"
    LOAN_STATEMENT = "LOAN_STATEMENT"
    GST_RETURN = "GST_RETURN"
    PROPERTY_DOC = "PROPERTY_DOC"
    OTHER = "OTHER"


class Severity(StrEnum):
    INFO = "INFO"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"


class FlagCode(StrEnum):
    LOW_QUALITY = "LOW_QUALITY"
    WRONG_DOCUMENT_TYPE = "WRONG_DOCUMENT_TYPE"
    MISSING_FIELDS = "MISSING_FIELDS"
    PAN_MISMATCH = "PAN_MISMATCH"
    NAME_MISMATCH = "NAME_MISMATCH"
    DOB_MISMATCH = "DOB_MISMATCH"
    EMPLOYER_MISMATCH = "EMPLOYER_MISMATCH"
    INCOME_MISMATCH = "INCOME_MISMATCH"
    AADHAAR_MISMATCH = "AADHAAR_MISMATCH"
    PIN_MISMATCH = "PIN_MISMATCH"
    SALARY_ARITHMETIC = "SALARY_ARITHMETIC"
    BALANCE_MISMATCH = "BALANCE_MISMATCH"
    STATEMENT_PERIOD_SHORT = "STATEMENT_PERIOD_SHORT"
    EDITED_PDF = "EDITED_PDF"
    MODIFIED_AFTER_PERIOD = "MODIFIED_AFTER_PERIOD"
    INCREMENTAL_UPDATES = "INCREMENTAL_UPDATES"
    SIGNATURE_INVALID = "SIGNATURE_INVALID"
    SIGNATURE_VALID = "SIGNATURE_VALID"
    DOCUMENT_REUSED = "DOCUMENT_REUSED"
    EXPIRED_DOCUMENT = "EXPIRED_DOCUMENT"
    USER_CORRECTED = "USER_CORRECTED"


# Flags that by themselves keep a document out of VERIFIED.
BLOCKING_SEVERITIES = frozenset({Severity.MEDIUM, Severity.HIGH})


class FieldSource(StrEnum):
    TEXT_LAYER = "TEXT_LAYER"
    OCR = "OCR"
    USER = "USER"


# checklist code (Feature 1) -> document types that satisfy it
ACCEPTED_TYPES: dict[str, frozenset[DocType]] = {
    "PAN_CARD": frozenset({DocType.PAN_CARD}),
    "PHOTO": frozenset({DocType.PHOTO}),
    "ADDRESS_PROOF": frozenset({DocType.AADHAAR, DocType.PASSPORT, DocType.VOTER_ID, DocType.DRIVING_LICENCE}),
    "SALARY_SLIPS_3M": frozenset({DocType.SALARY_SLIP}),
    "FORM_16_2Y": frozenset({DocType.FORM_16}),
    "BANK_STATEMENT_6M": frozenset({DocType.BANK_STATEMENT}),
    "BANK_STATEMENT_12M": frozenset({DocType.BANK_STATEMENT}),
    "PENSION_PROOF": frozenset({DocType.OTHER, DocType.SALARY_SLIP}),
    "ITR_3Y": frozenset({DocType.ITR}),
    "FINANCIALS_2Y": frozenset({DocType.OTHER}),
    "BUSINESS_PROOF": frozenset({DocType.GST_RETURN, DocType.OTHER}),
    "GST_RETURNS_12M": frozenset({DocType.GST_RETURN}),
    "QUALIFICATION_PROOF": frozenset({DocType.OTHER}),
    "LOAN_STATEMENTS_12M": frozenset({DocType.LOAN_STATEMENT, DocType.BANK_STATEMENT}),
    "EXISTING_LOAN_STATEMENT": frozenset({DocType.LOAN_STATEMENT, DocType.BANK_STATEMENT}),
}
PROPERTY_CODES = frozenset({
    "ALLOTMENT_LETTER", "BUILDER_BUYER_AGREEMENT", "PAYMENT_RECEIPTS", "SALE_AGREEMENT", "TITLE_CHAIN", "TITLE_DEED",
    "APPROVED_PLAN", "COST_ESTIMATE", "ENCUMBRANCE_CERT", "PROPERTY_TAX_RECEIPT", "OCCUPANCY_CERT", "RENT_AGREEMENT",
    "EXISTING_SANCTION_LETTER", "LIST_OF_DOCUMENTS", "FORECLOSURE_LETTER",
})
# Expected type used when a code has no specific detector (generic docs are never "wrong type").
LENIENT_TYPES = frozenset({DocType.OTHER, DocType.PROPERTY_DOC})


def accepted_for(code: str) -> frozenset[DocType]:
    if code in PROPERTY_CODES:
        return frozenset({DocType.PROPERTY_DOC, DocType.OTHER})
    return ACCEPTED_TYPES.get(code, frozenset({DocType.OTHER}))


# processing priority: identity first (unblocks KYC), then income, then the rest
PRIORITY: dict[str, int] = {"PAN_CARD": 0, "ADDRESS_PROOF": 0, "PHOTO": 1, "SALARY_SLIPS_3M": 2, "FORM_16_2Y": 2,
                            "ITR_3Y": 2, "BANK_STATEMENT_6M": 2, "BANK_STATEMENT_12M": 2}


def priority_for(code: str) -> int:
    return PRIORITY.get(code, 5)
