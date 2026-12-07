"""Request schemas (strict: unknown fields rejected) and helpers to convert to storage form.

Draft sections are PATCH semantics: only fields present in the request are changed, an
explicit ``null`` clears a field. Validation is a single pass over the fields: O(f).
Money arrives as rupees (max 2 decimals) and is stored as integer paise.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Annotated, Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator

from app.core.time import today_ist
from app.intake import validators as V
from app.intake.enums import (
    Channel,
    ConsentPurpose,
    Education,
    EmploymentType,
    Gender,
    MaritalStatus,
    ObligationType,
    Occupancy,
    OrganisationType,
    Product,
    Profession,
    PropertyType,
    Purpose,
    Relationship,
    ResidenceType,
    TransactionType,
    canonical_state,
)

Money = Annotated[Decimal, Field(ge=0, le=Decimal("100000000000"), max_digits=14, decimal_places=2)]
ShortText = Annotated[str, Field(min_length=2, max_length=150)]


def to_paise(value: Decimal | None) -> int | None:
    return None if value is None else int(value * 100)


def to_rupees(paise: int | None) -> str | None:
    if paise is None:
        return None
    rupees, rem = divmod(paise, 100)
    return f"{rupees}.{rem:02d}" if rem else str(rupees)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    # field names holding money; converted to paise for storage
    MONEY: ClassVar[frozenset[str]] = frozenset()

    def to_storage(self) -> dict[str, Any]:
        """Only the fields the client actually sent (PATCH), in storage form."""
        out: dict[str, Any] = {}
        for name in self.model_fields_set:
            value = getattr(self, name)
            out[name] = _store(value, name in self.MONEY)
        return out

    def to_storage_full(self) -> dict[str, Any]:
        """Every field (used for nested objects such as an address), in storage form."""
        return {name: _store(getattr(self, name), name in self.MONEY) for name in type(self).model_fields}


def _store(value: Any, is_money: bool) -> Any:
    if value is None:
        return None
    if is_money:
        return to_paise(value)
    if isinstance(value, _Strict):
        return value.to_storage_full()
    if isinstance(value, list):
        return [_store(v, False) for v in value]
    if isinstance(value, date):
        return value.isoformat()
    if hasattr(value, "value"):  # enums
        return value.value
    return value


_Nested = _Strict  # readability alias for nested value objects


# ---- create ------------------------------------------------------------------------------

class CreateApplicationIn(_Strict):
    product: Product
    purpose: Purpose
    channel: Channel = Channel.WEB


# ---- loan --------------------------------------------------------------------------------

class LoanSectionIn(_Strict):
    MONEY: ClassVar[frozenset[str]] = frozenset({"amount"})
    product: Product | None = None
    purpose: Purpose | None = None
    amount: Money | None = None
    tenure_months: int | None = Field(default=None, ge=1, le=480)
    emi_day: int | None = Field(default=None, ge=1, le=28)


# ---- personal ------------------------------------------------------------------------------

class AddressIn(_Nested):
    line1: str = Field(min_length=3, max_length=200)
    line2: str | None = Field(default=None, max_length=200)
    landmark: str | None = Field(default=None, max_length=100)
    city: str = Field(min_length=2, max_length=80)
    district: str | None = Field(default=None, max_length=80)
    state: str
    pincode: str

    @field_validator("pincode")
    @classmethod
    def _pin(cls, v: str) -> str:
        return V.normalise_pincode(v)

    @field_validator("state")
    @classmethod
    def _state(cls, v: str) -> str:
        return canonical_state(v)


class PersonalSectionIn(_Strict):
    first_name: str | None = None
    middle_name: str | None = None
    last_name: str | None = None
    father_or_spouse_name: str | None = None
    date_of_birth: date | None = None
    gender: Gender | None = None
    marital_status: MaritalStatus | None = None
    dependents: int | None = Field(default=None, ge=0, le=15)
    education: Education | None = None
    pan: str | None = None
    aadhaar: str | None = Field(default=None, description="Write-only. Stored in the Aadhaar vault, never returned.")
    email: EmailStr | None = None
    mobile: str | None = None
    current_address: AddressIn | None = None
    permanent_same_as_current: bool | None = None
    permanent_address: AddressIn | None = None
    years_at_current_address: int | None = Field(default=None, ge=0, le=100)
    residence_type: ResidenceType | None = None
    relationship_to_primary: Relationship | None = None

    @field_validator("first_name", "middle_name", "last_name", "father_or_spouse_name")
    @classmethod
    def _name(cls, v: str | None) -> str | None:
        return None if v is None or v == "" else V.normalise_name(v)

    @field_validator("date_of_birth")
    @classmethod
    def _dob(cls, v: date | None) -> date | None:
        return None if v is None else V.validate_dob(v, today_ist())

    @field_validator("pan")
    @classmethod
    def _pan(cls, v: str | None) -> str | None:
        return None if v is None else V.validate_individual_pan(v)

    @field_validator("aadhaar")
    @classmethod
    def _aadhaar(cls, v: str | None) -> str | None:
        return None if v is None else V.normalise_aadhaar(v)

    @field_validator("mobile")
    @classmethod
    def _mobile(cls, v: str | None) -> str | None:
        return None if v is None else V.normalise_mobile(v)

    @field_validator("email")
    @classmethod
    def _email(cls, v: str | None) -> str | None:
        return None if v is None else v.lower()


# ---- employment ----------------------------------------------------------------------------

class EmploymentSectionIn(_Strict):
    MONEY: ClassVar[frozenset[str]] = frozenset({"annual_turnover"})
    employment_type: EmploymentType | None = None
    employer_name: ShortText | None = None
    organisation_type: OrganisationType | None = None
    designation: Annotated[str, Field(max_length=100)] | None = None
    industry: Annotated[str, Field(max_length=100)] | None = None
    months_in_current_job: int | None = Field(default=None, ge=0, le=600)
    total_experience_months: int | None = Field(default=None, ge=0, le=720)
    retirement_age: int | None = Field(default=None, ge=50, le=70)
    business_name: ShortText | None = None
    business_vintage_months: int | None = Field(default=None, ge=0, le=1200)
    profession: Profession | None = None
    gstin: str | None = None
    annual_turnover: Money | None = None

    @field_validator("gstin")
    @classmethod
    def _gstin(cls, v: str | None) -> str | None:
        return None if v is None or v == "" else V.normalise_gstin(v)

    @model_validator(mode="after")
    def _experience(self) -> EmploymentSectionIn:
        if (self.months_in_current_job is not None and self.total_experience_months is not None
                and self.total_experience_months < self.months_in_current_job):
            raise ValueError("Total experience cannot be less than time in the current job.")
        return self


# ---- financials ------------------------------------------------------------------------------

class ObligationIn(_Nested):
    MONEY: ClassVar[frozenset[str]] = frozenset({"emi", "outstanding"})
    type: ObligationType
    lender: str = Field(min_length=2, max_length=100)
    emi: Money = Decimal(0)
    outstanding: Money = Decimal(0)
    months_remaining: int | None = Field(default=None, ge=0, le=480)

    @model_validator(mode="after")
    def _shape(self) -> ObligationIn:
        if self.type == ObligationType.CREDIT_CARD:
            if self.outstanding is None:
                raise ValueError("Enter the credit card outstanding amount.")
        elif self.emi <= 0:
            raise ValueError("Enter the monthly EMI for this loan.")
        return self


class FinancialsSectionIn(_Strict):
    MONEY: ClassVar[frozenset[str]] = frozenset({"gross_monthly_income", "net_monthly_income", "other_monthly_income"})
    gross_monthly_income: Money | None = None
    net_monthly_income: Money | None = None
    other_monthly_income: Money | None = None
    salary_bank_ifsc: str | None = None
    obligations: list[ObligationIn] | None = Field(default=None, max_length=20)

    @field_validator("salary_bank_ifsc")
    @classmethod
    def _ifsc(cls, v: str | None) -> str | None:
        return None if v is None or v == "" else V.normalise_ifsc(v)

    @model_validator(mode="after")
    def _net_le_gross(self) -> FinancialsSectionIn:
        if (self.gross_monthly_income is not None and self.net_monthly_income is not None
                and self.net_monthly_income > self.gross_monthly_income):
            raise ValueError("Net (take-home) income cannot be more than gross income.")
        return self


# ---- property --------------------------------------------------------------------------------

class PropertySectionIn(_Strict):
    MONEY: ClassVar[frozenset[str]] = frozenset({"value", "stamp_duty_and_registration", "construction_cost"})
    identified: bool | None = None
    transaction_type: TransactionType | None = None
    property_type: PropertyType | None = None
    value: Money | None = Field(default=None, description="Agreement value (purchase) or current market value")
    stamp_duty_and_registration: Money | None = None
    construction_cost: Money | None = None
    address: AddressIn | None = None
    project_name: Annotated[str, Field(max_length=150)] | None = None
    builder_name: Annotated[str, Field(max_length=150)] | None = None
    title_holders: list[Annotated[str, Field(min_length=2, max_length=100)]] | None = Field(default=None, max_length=5)
    occupancy: Occupancy | None = None
    built_up_area_sqft: int | None = Field(default=None, ge=50, le=1_000_000)
    age_years: int | None = Field(default=None, ge=0, le=150)


# ---- actions ---------------------------------------------------------------------------------

class AddApplicantIn(_Strict):
    relationship_to_primary: Relationship


class ConsentIn(_Strict):
    applicant_id: str
    purpose: ConsentPurpose
    granted: bool
    notice_version: str = Field(min_length=1, max_length=32)


class SubmitIn(_Strict):
    declaration_accepted: Literal[True] = Field(
        description="Applicant confirms the details are true and complete.")


class WithdrawIn(_Strict):
    reason: str = Field(min_length=3, max_length=500)


class HandoffIn(_Strict):
    note: str | None = Field(default=None, max_length=500)
