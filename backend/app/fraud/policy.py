"""Fraud graph policy: signal weights, bands, graph limits (docs/08 §3–4)."""

from __future__ import annotations

POLICY_VERSION = "fraud-2026.12.1"

# kinds traversed when looking for rings (ADDRESS is too common to chain on)
RING_KINDS = frozenset({"AADHAAR", "BANK", "MOBILE", "EMAIL", "DEVICE", "PROPERTY", "DOCUMENT"})
MAX_HOPS = 3
MAX_RING_APPS = 200
HUB_DEGREE = 25            # a key on more applications than this is a hub: reported, not traversed
DEVICE_WINDOW_DAYS = 30
DEVICE_VELOCITY_PEOPLE = 3

WEIGHTS = {
    "AADHAAR_MULTIPLE_PAN": 45,
    "LINKED_TO_CONFIRMED_FRAUD": 45,
    "PAN_IDENTITY_MISMATCH": 40,
    "PROPERTY_MULTIPLE_FINANCING": 35,
    "DOCUMENT_REUSED": 35,
    "SHARED_BANK_ACCOUNT": 30,
    "DOCUMENT_TAMPERING": 25,
    "SHARED_MOBILE": 20,
    "DEVICE_VELOCITY": 15,
    "SHARED_EMAIL": 15,
    "PROPERTY_INFLATION": 15,
    "INCOME_OVERSTATED": 12,
    "SHARED_ADDRESS": 6,
}
RING_PER_PERSON, RING_MAX = 10, 35

LINK_SIGNAL = {"AADHAAR": "AADHAAR_MULTIPLE_PAN", "BANK": "SHARED_BANK_ACCOUNT", "MOBILE": "SHARED_MOBILE", "EMAIL": "SHARED_EMAIL",
               "PROPERTY": "PROPERTY_MULTIPLE_FINANCING", "DOCUMENT": "DOCUMENT_REUSED", "ADDRESS": "SHARED_ADDRESS"}

TITLES = {
    "AADHAAR_MULTIPLE_PAN": "Same Aadhaar used with a different PAN",
    "LINKED_TO_CONFIRMED_FRAUD": "Linked to an application confirmed as fraud",
    "PAN_IDENTITY_MISMATCH": "Same PAN with a different name or date of birth",
    "PROPERTY_MULTIPLE_FINANCING": "Same property in another person's application",
    "DOCUMENT_REUSED": "Document reused from another person's application",
    "SHARED_BANK_ACCOUNT": "Bank account shared with another applicant",
    "DOCUMENT_TAMPERING": "Signs of document tampering",
    "SHARED_MOBILE": "Mobile number shared with another applicant",
    "DEVICE_VELOCITY": "Many applicants from one device",
    "SHARED_EMAIL": "Email shared with another applicant",
    "PROPERTY_INFLATION": "Agreement value above the market range",
    "INCOME_OVERSTATED": "Declared income well above verified income",
    "SHARED_ADDRESS": "Residential address shared with another applicant",
    "RING": "Part of a group of linked applications",
}

TAMPER_FLAGS = frozenset({"EDITED_PDF", "MODIFIED_AFTER_PERIOD", "INCREMENTAL_UPDATES", "SIGNATURE_INVALID", "SALARY_ARITHMETIC", "BALANCE_MISMATCH"})

BANDS = ((60, "HIGH"), (25, "MEDIUM"), (0, "LOW"))
ACTION = {"HIGH": "Refer to the fraud control unit before any decision.", "MEDIUM": "Underwriter to review the linked applications.",
          "LOW": "No action needed."}
REVIEW_DECISIONS = ("CLEARED", "CONFIRMED")
