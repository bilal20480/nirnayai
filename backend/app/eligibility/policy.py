"""Eligibility policy (lender assumptions for the demo, versioned; docs/05 §2).
Feature 9 (rules engine) will manage these as versioned rules."""

from decimal import Decimal

POLICY_VERSION = "eligibility-2026.12.3"
SALARY_WINDOW_MONTHS = 6
MIN_SALARY_MONTHS = 3
VARIABLE_PAY_WEIGHT = Decimal("0.50")
INCOME_TOLERANCE = Decimal("0.10")           # declared vs verified
SELF_EMPLOYED_FOIR_HAIRCUT = Decimal("0.05")
GST_MARGIN = Decimal("0.08")                 # net margin on taxable turnover (trading default)
ABB_TO_EMI = Decimal("1.5")                  # ABB must be ≥ 1.5 × total EMIs
ABB_DAYS = (5, 15, 25)
LOAN_TO_INCOME_MULTIPLE = 60                 # × assessed monthly household income
BOUNCE_LOOKBACK_MONTHS = 6
PARTIAL_SHARE = Decimal("0.50")              # eligible ≥ 50 % of request → partial
