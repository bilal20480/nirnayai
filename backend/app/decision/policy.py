"""Decision policy: delegation matrix, risk-based pricing, STP mandate (docs/10 §3–5)."""

from __future__ import annotations

from decimal import Decimal

POLICY_VERSION = "decision-policy-2026.12.1"
GRADES = ("A1", "A2", "B1", "B2", "C1", "C2", "D", "E")

# (level, label, max amount in rupees, worst grade allowed) — both columns non-decreasing
MATRIX = (
    (1, "UNDERWRITER", 50_00_000, "B2"),
    (2, "CREDIT_MANAGER", 1_50_00_000, "C1"),
    (3, "CREDIT_HEAD", 5_00_00_000, "D"),
    (4, "CREDIT_COMMITTEE", 10_00_00_000, "D"),
)
LEVEL_LABEL = {lvl: label for lvl, label, *_ in MATRIX}
ROLE_LEVEL = {"underwriter": 1, "credit_manager": 2, "admin": 3}
COMMITTEE_LEVEL, COMMITTEE_SIGNATURES = 4, 2
REFERRAL_OVERRIDE_LEVEL = 2
NOT_OVERRIDABLE = frozenset({"FRAUD", "KYC"})  # resolved only in their own workflows (FCU, compliance)

SPREAD = {"A1": Decimal("0"), "A2": Decimal("0.05"), "B1": Decimal("0.15"), "B2": Decimal("0.30"), "C1": Decimal("0.55"),
          "C2": Decimal("0.90"), "D": Decimal("1.40")}

STP_MAX_AMOUNT = 50_00_000
STP_GRADES = frozenset({"A1", "A2"})

NOTE_MIN, DECLINE_NOTE_MIN = 10, 20

BORROWER_TEXT = {
    "KYC": "We could not complete the identity and compliance checks that the law requires.",
    "FRAUD": "Your application did not pass our verification checks.",
}
