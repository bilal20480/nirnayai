"""Closed vocabularies for intake. ``LABELS`` drives the form dropdowns (served by /meta)."""

from __future__ import annotations

from enum import StrEnum


class Product(StrEnum):
    HOME_LOAN = "HOME_LOAN"
    LAP = "LAP"


class Purpose(StrEnum):
    # Home loan
    PURCHASE_BUILDER = "PURCHASE_BUILDER"
    PURCHASE_RESALE = "PURCHASE_RESALE"
    SELF_CONSTRUCTION = "SELF_CONSTRUCTION"
    PLOT_PLUS_CONSTRUCTION = "PLOT_PLUS_CONSTRUCTION"
    EXTENSION = "EXTENSION"
    RENOVATION = "RENOVATION"
    BALANCE_TRANSFER = "BALANCE_TRANSFER"
    TOP_UP = "TOP_UP"
    # Loan against property
    BUSINESS_EXPANSION = "BUSINESS_EXPANSION"
    WORKING_CAPITAL = "WORKING_CAPITAL"
    PERSONAL_NEEDS = "PERSONAL_NEEDS"
    LAP_BALANCE_TRANSFER = "LAP_BALANCE_TRANSFER"


PURPOSES_BY_PRODUCT: dict[Product, tuple[Purpose, ...]] = {
    Product.HOME_LOAN: (
        Purpose.PURCHASE_BUILDER, Purpose.PURCHASE_RESALE, Purpose.SELF_CONSTRUCTION,
        Purpose.PLOT_PLUS_CONSTRUCTION, Purpose.EXTENSION, Purpose.RENOVATION,
        Purpose.BALANCE_TRANSFER, Purpose.TOP_UP,
    ),
    Product.LAP: (
        Purpose.BUSINESS_EXPANSION, Purpose.WORKING_CAPITAL, Purpose.PERSONAL_NEEDS,
        Purpose.LAP_BALANCE_TRANSFER,
    ),
}
# reverse map, O(1) lookup
PRODUCT_OF_PURPOSE: dict[Purpose, Product] = {p: prod for prod, ps in PURPOSES_BY_PRODUCT.items() for p in ps}

# Purposes where the borrower may apply before choosing a property (pre-approval).
PROPERTY_OPTIONAL_PURPOSES = frozenset({Purpose.PURCHASE_BUILDER, Purpose.PURCHASE_RESALE})


class Channel(StrEnum):
    WEB = "WEB"
    MOBILE = "MOBILE"
    BRANCH = "BRANCH"
    DSA = "DSA"
    SAATHI = "SAATHI"


class ApplicationStatus(StrEnum):
    DRAFT = "DRAFT"
    SUBMITTED = "SUBMITTED"
    IN_PROCESSING = "IN_PROCESSING"
    WITHDRAWN = "WITHDRAWN"
    EXPIRED = "EXPIRED"
    ON_HOLD = "ON_HOLD"  # compliance hold, e.g. a confirmed sanctions match (UAPA freeze-and-report)
    APPROVED = "APPROVED"  # credit decision (Feature 10)
    DECLINED = "DECLINED"
    SANCTIONED = "SANCTIONED"  # sanction letter + KFS signed by the borrower (Feature 14)


class ApplicantRole(StrEnum):
    PRIMARY = "PRIMARY"
    CO_APPLICANT = "CO_APPLICANT"


class Relationship(StrEnum):
    SPOUSE = "SPOUSE"
    PARENT = "PARENT"
    CHILD = "CHILD"
    SIBLING = "SIBLING"
    BUSINESS_PARTNER = "BUSINESS_PARTNER"
    OTHER_RELATIVE = "OTHER_RELATIVE"


class Gender(StrEnum):
    MALE = "MALE"
    FEMALE = "FEMALE"
    TRANSGENDER = "TRANSGENDER"


class MaritalStatus(StrEnum):
    SINGLE = "SINGLE"
    MARRIED = "MARRIED"
    DIVORCED = "DIVORCED"
    WIDOWED = "WIDOWED"


class Education(StrEnum):
    BELOW_GRADUATE = "BELOW_GRADUATE"
    GRADUATE = "GRADUATE"
    POST_GRADUATE = "POST_GRADUATE"
    PROFESSIONAL = "PROFESSIONAL"


class ResidenceType(StrEnum):
    OWNED = "OWNED"
    RENTED = "RENTED"
    FAMILY_OWNED = "FAMILY_OWNED"
    EMPLOYER_PROVIDED = "EMPLOYER_PROVIDED"


class EmploymentType(StrEnum):
    SALARIED = "SALARIED"
    SELF_EMPLOYED_PROFESSIONAL = "SELF_EMPLOYED_PROFESSIONAL"
    SELF_EMPLOYED_BUSINESS = "SELF_EMPLOYED_BUSINESS"
    PENSIONER = "PENSIONER"
    NOT_EARNING = "NOT_EARNING"


EARNING_TYPES = frozenset(set(EmploymentType) - {EmploymentType.NOT_EARNING})
SELF_EMPLOYED_TYPES = frozenset({EmploymentType.SELF_EMPLOYED_PROFESSIONAL, EmploymentType.SELF_EMPLOYED_BUSINESS})


class OrganisationType(StrEnum):
    GOVERNMENT = "GOVERNMENT"
    PSU = "PSU"
    MNC = "MNC"
    PUBLIC_LIMITED = "PUBLIC_LIMITED"
    PRIVATE_LIMITED = "PRIVATE_LIMITED"
    LLP = "LLP"
    PARTNERSHIP = "PARTNERSHIP"
    PROPRIETORSHIP = "PROPRIETORSHIP"
    OTHER = "OTHER"


class Profession(StrEnum):
    DOCTOR = "DOCTOR"
    CHARTERED_ACCOUNTANT = "CHARTERED_ACCOUNTANT"
    COMPANY_SECRETARY = "COMPANY_SECRETARY"
    ARCHITECT = "ARCHITECT"
    ENGINEER = "ENGINEER"
    LAWYER = "LAWYER"
    OTHER = "OTHER"


class ObligationType(StrEnum):
    HOME_LOAN = "HOME_LOAN"
    LAP = "LAP"
    AUTO_LOAN = "AUTO_LOAN"
    PERSONAL_LOAN = "PERSONAL_LOAN"
    BUSINESS_LOAN = "BUSINESS_LOAN"
    EDUCATION_LOAN = "EDUCATION_LOAN"
    GOLD_LOAN = "GOLD_LOAN"
    CREDIT_CARD = "CREDIT_CARD"
    OTHER = "OTHER"


class PropertyType(StrEnum):
    APARTMENT = "APARTMENT"
    INDEPENDENT_HOUSE = "INDEPENDENT_HOUSE"
    VILLA = "VILLA"
    PLOT = "PLOT"
    COMMERCIAL_SHOP = "COMMERCIAL_SHOP"
    COMMERCIAL_OFFICE = "COMMERCIAL_OFFICE"
    INDUSTRIAL = "INDUSTRIAL"


RESIDENTIAL_PROPERTY = frozenset({PropertyType.APARTMENT, PropertyType.INDEPENDENT_HOUSE, PropertyType.VILLA, PropertyType.PLOT})


class TransactionType(StrEnum):
    BUILDER_PURCHASE = "BUILDER_PURCHASE"
    RESALE = "RESALE"
    SELF_CONSTRUCTION = "SELF_CONSTRUCTION"
    PLOT_PURCHASE = "PLOT_PURCHASE"
    ALREADY_OWNED = "ALREADY_OWNED"


class Occupancy(StrEnum):
    SELF_OCCUPIED = "SELF_OCCUPIED"
    RENTED = "RENTED"
    VACANT = "VACANT"
    UNDER_CONSTRUCTION = "UNDER_CONSTRUCTION"


class ConsentPurpose(StrEnum):
    CREDIT_ASSESSMENT = "CREDIT_ASSESSMENT"
    KYC_VERIFICATION = "KYC_VERIFICATION"
    BUREAU_PULL = "BUREAU_PULL"
    ACCOUNT_AGGREGATOR = "ACCOUNT_AGGREGATOR"
    DIGILOCKER = "DIGILOCKER"
    GST_RETURNS = "GST_RETURNS"
    INCOME_TAX_RECORDS = "INCOME_TAX_RECORDS"
    MARKETING = "MARKETING"


REQUIRED_CONSENTS = (ConsentPurpose.CREDIT_ASSESSMENT, ConsentPurpose.KYC_VERIFICATION, ConsentPurpose.BUREAU_PULL)


INDIAN_STATES: tuple[str, ...] = (
    "Andhra Pradesh", "Arunachal Pradesh", "Assam", "Bihar", "Chhattisgarh", "Goa", "Gujarat", "Haryana",
    "Himachal Pradesh", "Jharkhand", "Karnataka", "Kerala", "Madhya Pradesh", "Maharashtra", "Manipur",
    "Meghalaya", "Mizoram", "Nagaland", "Odisha", "Punjab", "Rajasthan", "Sikkim", "Tamil Nadu", "Telangana",
    "Tripura", "Uttar Pradesh", "Uttarakhand", "West Bengal",
    "Andaman and Nicobar Islands", "Chandigarh", "Dadra and Nagar Haveli and Daman and Diu", "Delhi",
    "Jammu and Kashmir", "Ladakh", "Lakshadweep", "Puducherry",
)
_STATE_LOOKUP = {s.lower(): s for s in INDIAN_STATES}


def canonical_state(value: str) -> str:
    """Case-insensitive match against the official list; O(1) dict lookup."""
    found = _STATE_LOOKUP.get(" ".join(value.split()).lower())
    if not found:
        raise ValueError("Choose a state or union territory from the list.")
    return found


class PrecheckOutcome(StrEnum):
    LIKELY_ELIGIBLE = "LIKELY_ELIGIBLE"
    NEEDS_REVIEW = "NEEDS_REVIEW"
    LIKELY_INELIGIBLE = "LIKELY_INELIGIBLE"


def humanise(value: str) -> str:
    return value.replace("_", " ").title().replace("Lap", "LAP").replace("Emi", "EMI")


LABELS: dict[str, str] = {
    Product.HOME_LOAN: "Home Loan",
    Product.LAP: "Loan Against Property",
    Purpose.PURCHASE_BUILDER: "Buy from builder",
    Purpose.PURCHASE_RESALE: "Buy resale property",
    Purpose.SELF_CONSTRUCTION: "Build on my own plot",
    Purpose.PLOT_PLUS_CONSTRUCTION: "Buy plot and build",
    Purpose.EXTENSION: "Extend my home",
    Purpose.RENOVATION: "Renovate my home",
    Purpose.BALANCE_TRANSFER: "Transfer my home loan",
    Purpose.TOP_UP: "Top-up on my home loan",
    Purpose.BUSINESS_EXPANSION: "Business expansion",
    Purpose.WORKING_CAPITAL: "Working capital",
    Purpose.PERSONAL_NEEDS: "Personal needs (education, medical, marriage)",
    Purpose.LAP_BALANCE_TRANSFER: "Transfer my existing LAP",
    EmploymentType.SALARIED: "Salaried",
    EmploymentType.SELF_EMPLOYED_PROFESSIONAL: "Self-employed professional",
    EmploymentType.SELF_EMPLOYED_BUSINESS: "Self-employed business",
    EmploymentType.PENSIONER: "Pensioner",
    EmploymentType.NOT_EARNING: "Not earning",
    ConsentPurpose.CREDIT_ASSESSMENT: "Assess this loan application",
    ConsentPurpose.KYC_VERIFICATION: "Verify my identity (KYC)",
    ConsentPurpose.BUREAU_PULL: "Check my credit report",
    ConsentPurpose.ACCOUNT_AGGREGATOR: "Fetch bank statements via Account Aggregator",
    ConsentPurpose.DIGILOCKER: "Fetch documents from DigiLocker",
    ConsentPurpose.GST_RETURNS: "Fetch my GST returns",
    ConsentPurpose.INCOME_TAX_RECORDS: "Fetch my tax credit statement (AIS / 26AS)",
    ConsentPurpose.MARKETING: "Send me offers about other products",
}


def label(value: str) -> str:
    return LABELS.get(value, humanise(value))
