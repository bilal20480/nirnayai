"""Intake policy parameters.

Regulatory values (RBI LTV caps, the ₹10 lakh stamp-duty exception) and lender-policy
values (FOIR bands, indicative rates, age limits) live here as data, not code. Feature 9
(regulation-to-code engine) will later load versioned copies of these; until then this
module is the single place to change them. Every value cites its basis.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from app.intake.enums import ConsentPurpose, EmploymentType, Product, PropertyType

POLICY_VERSION = "intake-2026.12.1"

RUPEE = 100  # paise per rupee
LAKH = 100_000 * RUPEE
CRORE = 100 * LAKH


@dataclass(frozen=True, slots=True)
class ProductLimits:
    min_amount_paise: int
    max_amount_paise: int
    min_tenure_months: int
    max_tenure_months: int
    indicative_rate_pa: Decimal  # lender policy; used only for the indicative EMI


PRODUCT_LIMITS: dict[Product, ProductLimits] = {
    Product.HOME_LOAN: ProductLimits(1 * LAKH, 10 * CRORE, 12, 360, Decimal("8.50")),
    Product.LAP: ProductLimits(5 * LAKH, 10 * CRORE, 12, 180, Decimal("10.00")),
}

# RBI: LTV caps for housing loans to individuals (HFC Master Directions / bank circulars).
# (upper bound of loan amount in paise, max LTV). Checked in order; first match wins.
HOME_LOAN_LTV_TIERS: tuple[tuple[int, Decimal], ...] = (
    (30 * LAKH, Decimal("0.90")),
    (75 * LAKH, Decimal("0.80")),
    (10**18, Decimal("0.75")),
)
# RBI: stamp duty / registration may be added to property cost only when cost <= ₹10 lakh.
STAMP_DUTY_INCLUSION_CEILING_PAISE = 10 * LAKH

# Lender policy (not RBI-mandated): LAP LTV by property class.
LAP_LTV: dict[str, Decimal] = {"RESIDENTIAL": Decimal("0.65"), "COMMERCIAL": Decimal("0.55"), "INDUSTRIAL": Decimal("0.50")}
LAP_INELIGIBLE_PROPERTY = frozenset({PropertyType.PLOT})  # vacant plots are not accepted as LAP collateral

# Lender policy: FOIR cap by household net monthly income (upper bound in paise, cap).
FOIR_BANDS: tuple[tuple[int, Decimal], ...] = (
    (50_000 * RUPEE, Decimal("0.50")),
    (100_000 * RUPEE, Decimal("0.55")),
    (10**18, Decimal("0.65")),
)
# Lender policy: rental/other income is counted at 50% (it is less stable than salary).
OTHER_INCOME_WEIGHT = Decimal("0.50")
# If the request exceeds the indicative maximum by more than half, it is flagged as unlikely.
INELIGIBLE_IF_ELIGIBLE_BELOW_SHARE_OF_REQUEST = Decimal("0.50")
# Loans ending within this many months are ignored in FOIR (common lender practice).
IGNORE_OBLIGATION_IF_MONTHS_LEFT_AT_MOST = 6
# Credit cards: notional EMI = 5% of outstanding (common bureau/lender convention).
CREDIT_CARD_NOTIONAL_EMI_RATE = Decimal("0.05")

# Age rules (lender policy).
PRIMARY_MIN_AGE = 21
PRIMARY_MAX_AGE = 65
CO_APPLICANT_MIN_AGE = 18
CO_APPLICANT_MAX_AGE = 75
DEFAULT_RETIREMENT_AGE = 60
MAX_RETIREMENT_AGE = 65
MAX_AGE_AT_MATURITY: dict[EmploymentType, int] = {
    EmploymentType.SELF_EMPLOYED_PROFESSIONAL: 70,
    EmploymentType.SELF_EMPLOYED_BUSINESS: 70,
    EmploymentType.PENSIONER: 75,
}

MAX_CO_APPLICANTS = 3

# DPDP: stand-alone, plain-language notice per purpose. Bump the version when text changes;
# every consent row stores the version the person actually saw.
CONSENT_NOTICE_VERSION = "2026-12-v1"
CONSENT_NOTICES: dict[ConsentPurpose, str] = {
    ConsentPurpose.CREDIT_ASSESSMENT: (
        "We will use the personal, income, employment and property details you give in this "
        "application only to assess this loan application and, if approved, to sanction and service the loan."
    ),
    ConsentPurpose.KYC_VERIFICATION: (
        "We will verify your identity and address using your PAN and the identity document you choose, "
        "as required by RBI KYC rules. Your full Aadhaar number is never stored in our loan systems."
    ),
    ConsentPurpose.BUREAU_PULL: (
        "We will fetch your credit report from a credit information company (such as CIBIL) "
        "to check your repayment history for this application."
    ),
    ConsentPurpose.ACCOUNT_AGGREGATOR: (
        "We will request your bank statements through an RBI-licensed Account Aggregator. "
        "You approve the exact accounts and period in the Account Aggregator app."
    ),
    ConsentPurpose.DIGILOCKER: (
        "We will fetch the documents you select (for example PAN or property papers) from your DigiLocker."
    ),
    ConsentPurpose.GST_RETURNS: (
        "We will fetch your GST returns (GSTR-3B and GSTR-1, up to 24 months) through a GST Suvidha Provider after you "
        "approve with the OTP sent by the GST portal, only to assess your business income for this application."
    ),
    ConsentPurpose.INCOME_TAX_RECORDS: (
        "We will fetch your Annual Information Statement / Form 26AS (tax deducted and income reported) with your OTP "
        "approval, only to confirm your income for this application."
    ),
    ConsentPurpose.MARKETING: (
        "We may contact you about other loan or insurance products. This is optional and does not affect your application."
    ),
}
CONSENT_RIGHTS_TEXT = (
    "You can withdraw any consent at any time from this application page; withdrawing is as easy as giving it. "
    "Withdrawing a required consent stops processing of the application. "
    "Grievances: grievance@nirnay.example (Data Protection Officer)."
)
