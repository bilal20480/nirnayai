"""Turn a document extraction into form suggestions (pure, O(fields)).

Every suggestion names the form section and field it fills, the value in the exact shape the
section PATCH accepts, a display string for read-back, and a confidence. Values that would fail
the form's own validators are dropped here, so the assistant never proposes something the
server will reject.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from app.documents.enums import DocType
from app.documents.extract import Extraction, to_paise
from app.intake import validators as V
from app.intake.enums import INDIAN_STATES

MONTH_NAMES = ("January", "February", "March", "April", "May", "June", "July", "August", "September",
               "October", "November", "December")
PIN = re.compile(r"(?<!\d)([1-9]\d{5})(?!\d)")
_STATES = sorted(INDIAN_STATES, key=len, reverse=True)  # longest first: "West Bengal" before "Bengal"-like overlaps
LOW_CONFIDENCE = 0.85  # below this the assistant always reads the value back before saving


@dataclass(slots=True)
class Suggestion:
    section: str            # personal | employment | financials | property
    field: str              # key inside the section PATCH body
    value: Any              # PATCH-ready value
    display: str            # what the assistant says / shows
    confidence: float
    label: str              # human name of the field
    source: str             # which document field it came from
    approximate: bool = False

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def say_date(iso: str) -> str:
    y, m, d = iso.split("-")
    return f"{int(d)} {MONTH_NAMES[int(m) - 1]} {y}"


def rupees_str(paise: int) -> str:
    """'52000.00' — the decimal rupee string the Money fields accept."""
    return str((Decimal(paise) / 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def say_rupees(paise: int) -> str:
    r = paise // 100
    s = str(r)
    if len(s) > 3:  # Indian grouping: 12,34,567
        head, tail = s[:-3], s[-3:]
        head = re.sub(r"(\d)(?=(\d{2})+$)", r"\1,", head)
        s = f"{head},{tail}"
    return f"₹{s}"


def nice_name(raw: str) -> str | None:
    """Form-valid name in title case (cards print names in capitals). None if the form would reject it."""
    try:
        clean = V.normalise_name(raw)
    except ValueError:
        return None
    return clean.title() if clean.isupper() or clean.islower() else clean


def split_name(full: str) -> dict[str, str] | None:
    clean = nice_name(full)
    if clean is None:
        return None
    parts = clean.split()
    if not parts:
        return None
    if len(parts) == 1:
        return {"first_name": parts[0]}
    out = {"first_name": parts[0], "last_name": parts[-1]}
    if len(parts) > 2:
        out["middle_name"] = " ".join(parts[1:-1])
    return out


def find_state(text: str) -> str | None:
    low = " " + re.sub(r"[^a-z ]", " ", text.lower()) + " "
    for st in _STATES:
        if f" {st.lower()} " in low:
            return st
    return None


def parse_address(raw: str, pincode: str | None) -> dict[str, str]:
    """Best-effort split of a printed address into line1 / city / state / pincode.
    Returns only the parts it is sure of; the dialogue asks for the rest."""
    text = " ".join(raw.split())
    out: dict[str, str] = {}
    pin = pincode or (m.group(1) if (m := PIN.search(text)) else None)
    if pin:
        out["pincode"] = pin
        text = text.replace(pin, " ")
    state = find_state(text)
    if state:
        out["state"] = state
        text = re.sub(re.escape(state), " ", text, flags=re.I)
    parts = [p.strip(" -:") for p in re.split(r"[,\n]", text) if p.strip(" -:")]
    parts = [p for p in parts if not re.fullmatch(r"(?i)india|dist\.?|district", p)]
    if len(parts) >= 2:
        city = re.sub(r"(?i)^(dist\.?|district)\s*", "", parts[-1]).strip()
        if 2 <= len(city) <= 80 and not re.search(r"\d", city):
            out["city"] = city.title()
            parts = parts[:-1]
    line1 = ", ".join(parts)
    if 3 <= len(line1) <= 200:
        out["line1"] = line1
    return out


def _f(ex: Extraction, name: str):
    f = ex.fields.get(name)
    return f if f is not None and f.value else None


def suggestions(doc_type: DocType, ex: Extraction) -> list[Suggestion]:
    out: list[Suggestion] = []
    add = out.append

    def name_fields(src: str) -> None:
        f = _f(ex, src)
        parts = split_name(f.value) if f else None
        if parts:
            for k, v in parts.items():
                add(Suggestion("personal", k, v, v, f.confidence, k.replace("_", " "), src))

    def dob(src: str = "dob") -> None:
        f = _f(ex, src)
        if f and re.fullmatch(r"\d{4}-\d{2}-\d{2}", f.value):
            add(Suggestion("personal", "date_of_birth", f.value, say_date(f.value), f.confidence, "date of birth", src))

    def pan(src: str = "pan") -> None:
        f = _f(ex, src)
        if f:
            try:
                v = V.validate_individual_pan(f.value)
            except ValueError:
                return
            add(Suggestion("personal", "pan", v, v, f.confidence, "PAN", src))

    def money(src: str, section: str, field: str, label: str, divide: int = 1) -> None:
        f = _f(ex, src)
        p = to_paise(f.value) if f else None
        if p:
            p = p // divide
            add(Suggestion(section, field, rupees_str(p), say_rupees(p), round(f.confidence * (0.85 if divide > 1 else 1), 3),
                           label, src, approximate=divide > 1))

    if doc_type == DocType.PAN_CARD:
        pan()
        name_fields("name")
        f = _f(ex, "father_name")
        if f:
            v = nice_name(f.value)
            if v:
                add(Suggestion("personal", "father_or_spouse_name", v, v, f.confidence, "father's name", "father_name"))
        dob()
    elif doc_type in (DocType.AADHAAR, DocType.PASSPORT, DocType.VOTER_ID, DocType.DRIVING_LICENCE):
        name_fields("name")
        dob()
        g = _f(ex, "gender")
        if g and g.value in ("MALE", "FEMALE", "TRANSGENDER"):
            add(Suggestion("personal", "gender", g.value, g.value.title(), g.confidence, "gender", "gender"))
        a, pin = _f(ex, "address"), _f(ex, "pincode")
        if a or pin:
            addr = parse_address(a.value if a else "", pin.value if pin else None)
            if addr:
                conf = min(x.confidence for x in (a, pin) if x is not None)
                shown = ", ".join(addr[k] for k in ("line1", "city", "state", "pincode") if k in addr)
                add(Suggestion("personal", "current_address", addr, shown, round(conf * 0.9, 3), "current address", "address"))
    elif doc_type == DocType.SALARY_SLIP:
        emp = _f(ex, "employer")
        if emp:
            add(Suggestion("employment", "employment_type", "SALARIED", "Salaried", 0.95, "employment type", "doc_type"))
            add(Suggestion("employment", "employer_name", emp.value.strip()[:100], emp.value.strip()[:100], emp.confidence,
                           "employer", "employer"))
        money("net_pay", "financials", "net_monthly_income", "monthly take-home pay")
        money("gross_pay", "financials", "gross_monthly_income", "monthly gross pay")
        pan()
    elif doc_type == DocType.FORM_16:
        emp = _f(ex, "employer")
        if emp:
            name = emp.value.split(",")[0].strip()[:100]
            add(Suggestion("employment", "employment_type", "SALARIED", "Salaried", 0.95, "employment type", "doc_type"))
            add(Suggestion("employment", "employer_name", name, name, emp.confidence, "employer", "employer"))
        money("gross_salary", "financials", "gross_monthly_income", "monthly gross pay (annual ÷ 12)", divide=12)
        pan("employee_pan")
    elif doc_type == DocType.ITR:
        pan()
        name_fields("name")
        money("gross_total_income", "financials", "gross_monthly_income", "monthly gross income (annual ÷ 12)", divide=12)
    elif doc_type == DocType.PROPERTY_DOC:
        pins = _f(ex, "pincodes")
        if pins:
            first = pins.value.split(",")[0]
            add(Suggestion("property", "address.pincode", first, first, pins.confidence, "property PIN code", "pincodes"))
        money("largest_amount", "property", "value", "property value")

    # one suggestion per (section, field): keep the most confident
    best: dict[tuple[str, str], Suggestion] = {}
    for s in out:
        k = (s.section, s.field)
        if k not in best or s.confidence > best[k].confidence:
            best[k] = s
    return list(best.values())
