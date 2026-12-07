"""Risk model policy: characteristics, bins, scaling, master scale, LGD parameters (docs/07)."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

MODEL_VERSION = "risk-pd-2026.12.1"
SEED = 20261207
PORTFOLIO_SIZE = 60_000
TEST_SHARE = 0.30
TARGET_BAD_RATE = 0.025        # 12-month 90+ DPD on the synthetic home-loan book

# points-to-double-the-odds scaling: 600 at good:bad 50:1, 20 points doubles the odds
BASE_SCORE, BASE_ODDS, PDO = 600, 50, 20

# master scale: upper PD edge of each grade (the last grade is open-ended)
GRADES = ("A1", "A2", "B1", "B2", "C1", "C2", "D", "E")
GRADE_EDGES = (0.0025, 0.005, 0.01, 0.02, 0.04, 0.08, 0.16)
GRADE_LABEL = {"A1": "Very low", "A2": "Very low", "B1": "Low", "B2": "Low", "C1": "Moderate", "C2": "Elevated", "D": "High", "E": "Very high"}

REASONS_SHOWN = 4

# LGD (docs/07 §4)
DISTRESS_SHARE_UNVERIFIED = Decimal("0.75") * Decimal("0.85")  # declared value, no valuation yet
RECOVERY_COSTS = Decimal("0.08")
RECOVERY_YEARS = Decimal("2.5")
ARREARS_YEARS = Decimal("0.5")
CURE_RATE = Decimal("0.30")
CURE_LOSS = Decimal("0.02")
LGD_FLOOR = Decimal("0.10")


@dataclass(frozen=True)
class Char:
    key: str
    label: str
    kind: str                         # "num" | "cat"
    bin_labels: tuple[str, ...]       # numeric: len(edges)+1 labels; categorical: one per category
    reason: str                       # template, {bin} = bin label
    edges: tuple[float, ...] = ()     # numeric: bin i = bisect_right(edges, x)
    categories: tuple[str, ...] = ()
    missing: bool = False             # has a MISSING bin
    missing_label: str = "unknown"
    missing_reason: str = ""
    direction: int = 0                # +1: risk rises with bin index, -1: falls, 0: unordered
    fmt: str = "{:g}"
    extra: dict = field(default_factory=dict)


CHARACTERISTICS: tuple[Char, ...] = (
    Char("BUREAU_SCORE", "Bureau score", "num", ("below 650", "650–699", "700–749", "750–799", "800 and above"),
         "Credit bureau score is {bin}", edges=(650, 700, 750, 800), missing=True, missing_label="no bureau record",
         missing_reason="No record with the credit bureau (new to credit)", direction=-1, fmt="{:.0f}"),
    Char("WORST_DPD_24M", "Worst delay, 24 months", "num", ("none", "1–29 days", "30–59 days", "60–89 days", "90+ days or written off/settled"),
         "Most serious payment delay on a credit account in the last 24 months: {bin}", edges=(1, 30, 60, 90), missing=True,
         missing_label="no credit history", missing_reason="No repayment history to assess", direction=1, fmt="{:.0f} days"),
    Char("ENQUIRIES_6M", "Credit enquiries, 6 months", "num", ("none", "1–2", "3–4", "5 or more"),
         "{bin} applications for credit in the last 6 months", edges=(1, 3, 5), missing=True, missing_label="no bureau record",
         missing_reason="No bureau record of credit enquiries", direction=1, fmt="{:.0f}"),
    Char("CARD_UTILISATION", "Card utilisation", "num", ("below 30%", "30–60%", "60–90%", "above 90%"),
         "Credit card balances are {bin} of the limits", edges=(0.30, 0.60, 0.90), missing=True, missing_label="no credit cards",
         missing_reason="No credit card history", direction=1, fmt="{:.0%}"),
    Char("CREDIT_VINTAGE", "Credit history length", "num", ("under 1 year", "1–3 years", "3–7 years", "7 years or more"),
         "Credit history of {bin}", edges=(12, 36, 84), missing=True, missing_label="no credit history",
         missing_reason="No credit history", direction=-1, fmt="{:.0f} months"),
    Char("FOIR", "Repayments / income (after this loan)", "num", ("below 35%", "35–45%", "45–55%", "55–65%", "65% or more"),
         "Repayments including this loan would take {bin} of monthly income", edges=(0.35, 0.45, 0.55, 0.65), missing=True,
         missing_label="income not assessed", missing_reason="Monthly income could not be assessed", direction=1, fmt="{:.1%}"),
    Char("LTV", "Loan / property value", "num", ("below 60%", "60–70%", "70–75%", "75–80%", "80–85%", "85% or more"),
         "Loan is {bin} of the property value", edges=(0.60, 0.70, 0.75, 0.80, 0.85), missing=True,
         missing_label="value not established", missing_reason="Property value is not yet established", direction=1, fmt="{:.1%}"),
    Char("INCOME_CONFIDENCE", "Income evidence", "cat", ("strong", "moderate", "weak", "none"),
         "Evidence of income is {bin}", categories=("HIGH", "MEDIUM", "LOW", "NONE"), direction=1),
    Char("BOUNCES_6M", "Bounced payments, 6 months", "num", ("none", "1", "2 or more"),
         "{bin} bounced payment(s) in the last 6 months", edges=(1, 2), direction=1, fmt="{:.0f}"),
    Char("EMPLOYMENT", "Employment type", "cat", ("salaried", "self-employed professional", "self-employed business", "pensioner / other"),
         "Employment type: {bin}", categories=("SALARIED", "SELF_EMPLOYED_PROFESSIONAL", "SELF_EMPLOYED_BUSINESS", "OTHER")),
)
CHAR_BY_KEY = {c.key: c for c in CHARACTERISTICS}
