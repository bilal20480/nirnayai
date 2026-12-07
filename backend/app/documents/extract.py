"""Field extraction per document type: label anchors + layout + strict validators.

No trained model (LayoutLMv3 is non-commercial; see docs/02 §4.9). Each candidate value must
pass the same validators the application form uses (PAN, Verhoeff, IFSC, GSTIN, dates,
money); a value that fails is discarded rather than stored, which removes most OCR misreads.
Cost per document is O(lines) per label lookup, with a handful of labels per type.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from app.documents.enums import DocType, FlagCode, Severity
from app.documents.layout import Line, Page
from app.intake import validators as V

EXTRACTOR_VERSION = "extract-2026.12.1"


# ---------------------------------------------------------------- result types
@dataclass(slots=True)
class Field:
    name: str
    value: str
    confidence: float
    page_no: int | None = None
    bbox: list[float] | None = None
    sensitive: bool = False
    display: str | None = None


@dataclass(slots=True)
class FlagSpec:
    code: FlagCode
    severity: Severity
    message: str
    detail: dict | None = None


@dataclass(slots=True)
class Txn:
    row_no: int
    date: str
    narration: str
    debit: int
    credit: int
    balance: int | None
    reconciled: bool = True


@dataclass(slots=True)
class Extraction:
    fields: dict[str, Field] = field(default_factory=dict)
    flags: list[FlagSpec] = field(default_factory=list)
    transactions: list[Txn] = field(default_factory=list)
    summary: dict = field(default_factory=dict)
    required: tuple[str, ...] = ()
    # in-memory only, never persisted (e.g. the full Aadhaar number for masking / vault compare)
    secrets: dict[str, str] = field(default_factory=dict)

    def put(self, f: Field | None) -> None:
        if f is not None and (f.name not in self.fields or f.confidence > self.fields[f.name].confidence):
            self.fields[f.name] = f

    def missing(self) -> list[str]:
        return [r for r in self.required if r not in self.fields]


# ---------------------------------------------------------------- parsing helpers
MONEY = re.compile(r"(?<![\d.])(?:₹|rs\.?|inr)?\s*(\d{1,3}(?:,\d{2,3})+(?:\.\d{1,2})?|\d+\.\d{2}|\d{3,})(?![\d,])", re.I)
MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}
DATE_NUM = re.compile(r"\b(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{2,4})\b")
DATE_TXT = re.compile(r"\b(\d{1,2})[\s\-/]*(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*[\s\-/,]*(\d{2,4})\b", re.I)
MONTH_YEAR = re.compile(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*[\s\-/,']*(\d{4}|\d{2})\b", re.I)
AY = re.compile(r"\b(20\d{2})\s*[-–/]\s*(\d{2}|20\d{2})\b")


def to_paise(raw: str) -> int | None:
    try:
        return int((Decimal(raw.replace(",", "").replace("₹", "").strip()) * 100).to_integral_value())
    except (InvalidOperation, ValueError):
        return None


def rupees(paise: int) -> str:
    r, p = divmod(paise, 100)
    return f"{r}.{p:02d}" if p else str(r)


def _year(y: str) -> int:
    n = int(y)
    return n + (2000 if n < 50 else 1900) if n < 100 else n


def parse_date(text: str) -> str | None:
    for m in DATE_NUM.finditer(text):
        d, mo, y = int(m.group(1)), int(m.group(2)), _year(m.group(3))
        try:
            return date(y, mo, d).isoformat()
        except ValueError:
            continue
    for m in DATE_TXT.finditer(text):
        try:
            return date(_year(m.group(3)), MONTHS[m.group(2).lower()[:3]], int(m.group(1))).isoformat()
        except ValueError:
            continue
    return None


def all_dates(text: str) -> list[str]:
    out = []
    for m in DATE_NUM.finditer(text):
        try:
            out.append(date(_year(m.group(3)), int(m.group(2)), int(m.group(1))).isoformat())
        except ValueError:
            pass
    for m in DATE_TXT.finditer(text):
        try:
            out.append(date(_year(m.group(3)), MONTHS[m.group(2).lower()[:3]], int(m.group(1))).isoformat())
        except ValueError:
            pass
    return out


_TO_LETTER = str.maketrans({"0": "O", "1": "I", "5": "S", "8": "B", "2": "Z", "6": "G", "4": "A"})
_TO_DIGIT = str.maketrans({"O": "0", "D": "0", "Q": "0", "I": "1", "L": "1", "S": "5", "B": "8", "Z": "2", "G": "6"})


def fix_pan(token: str) -> str | None:
    """Undo the usual OCR confusions by position (letters 1-5 and 10, digits 6-9), then validate."""
    t = re.sub(r"[^A-Za-z0-9]", "", token).upper()
    if len(t) != 10:
        return None
    fixed = t[:5].translate(_TO_LETTER) + t[5:9].translate(_TO_DIGIT) + t[9].translate(_TO_LETTER)
    try:
        return V.normalise_pan(fixed)
    except ValueError:
        return None


def mask_tail(value: str, keep: int = 4) -> str:
    return "X" * max(0, len(value) - keep) + value[-keep:]


# ---------------------------------------------------------------- document view
@dataclass(slots=True)
class Doc:
    pages: list[Page]

    def lines(self) -> Iterator[tuple[Page, Line]]:
        for p in self.pages:
            for line in p.lines:
                yield p, line

    @property
    def text(self) -> str:
        return "\n".join(p.text for p in self.pages)

    def field_at(self, name: str, value: str, page: Page, line: Line, conf: float, **kw) -> Field:
        return Field(name, value, round(min(1.0, conf), 3), page.page_no, page.frac(line.x0, line.y0, line.x1, line.y1), **kw)

    def label_value(self, name: str, label: str, value: re.Pattern[str] | Callable[[str], str | None],
                    *, below: int = 2, factor: float = 1.0, **kw) -> Field | None:
        """Value on the same line after the label, else on one of the next ``below`` lines."""
        lab = re.compile(label, re.I)
        for page in self.pages:
            lines = page.lines
            for i, line in enumerate(lines):
                m = lab.search(line.text)
                if not m:
                    continue
                candidates = [(line.text[m.end():], line)] + [(lines[j].text, lines[j]) for j in range(i + 1, min(len(lines), i + 1 + below))]
                for txt, ln in candidates:
                    got = _match(value, txt)
                    if got:
                        return self.field_at(name, got, page, ln, ln.score * factor, **kw)
        return None

    def first(self, name: str, value: re.Pattern[str] | Callable[[str], str | None], *, factor: float = 0.85,
              where: Callable[[str], bool] | None = None, **kw) -> Field | None:
        for page, line in self.lines():
            if where and not where(line.text):
                continue
            got = _match(value, line.text)
            if got:
                return self.field_at(name, got, page, line, line.score * factor, **kw)
        return None


def _match(value: re.Pattern[str] | Callable[[str], str | None], text: str) -> str | None:
    if callable(value) and not isinstance(value, re.Pattern):
        return value(text)
    m = value.search(text)
    if not m:
        return None
    return m.group(1) if m.groups() else m.group(0)


def money_in(text: str) -> str | None:
    m = MONEY.search(text)
    if not m:
        return None
    p = to_paise(m.group(1))
    return rupees(p) if p is not None else None


def pan_in(text: str, *, individual: bool | None = None) -> str | None:
    for tok in re.findall(r"[A-Za-z0-9]{10}", text.replace(" ", "")) + re.findall(r"\b[A-Za-z0-9]{10}\b", text):
        p = fix_pan(tok)
        if p and (individual is None or (p[3] == "P") == individual):
            return p
    return None


def date_in(text: str) -> str | None:
    return parse_date(text)


def name_in(text: str) -> str | None:
    t = re.sub(r"[^A-Za-z .']", " ", text)
    t = re.sub(r"\s+", " ", t).strip(" .")
    if len(t) < 3 or len(t.split()) > 6:
        return None
    try:
        return V.normalise_name(t).upper()
    except ValueError:
        return None


def _pan_field(doc: Doc, name: str = "pan", individual: bool | None = True) -> Field | None:
    f = doc.first(name, lambda t: pan_in(t, individual=individual), factor=0.98)
    if f:
        f.sensitive, f.display = True, f"{f.value[:5]}****{f.value[-1]}"
    return f


# ---------------------------------------------------------------- per-type extractors
def extract_pan_card(doc: Doc) -> Extraction:
    ex = Extraction(required=("pan", "name", "dob"))
    ex.put(_pan_field(doc))
    ex.put(doc.label_value("name", r"^\s*name\b(?!.*father)", name_in, below=1))
    ex.put(doc.label_value("father_name", r"father'?s?\s*name", name_in, below=1))
    if "name" not in ex.fields:  # old card layout: holder's name is the line after "GOVT. OF INDIA"
        ex.put(doc.label_value("name", r"govt\.?\s*of\s*india", name_in, below=1, factor=0.8))
    ex.put(doc.label_value("dob", r"date\s*of\s*birth|\bdob\b", date_in, below=1) or doc.first("dob", date_in))
    return ex


AADHAAR_NUM = re.compile(r"(?<!\d)([2-9]\d{3})\s?(\d{4})\s?(\d{4})(?!\d)")


def find_aadhaar(text: str) -> str | None:
    for m in AADHAAR_NUM.finditer(text):
        num = "".join(m.groups())
        if V.verhoeff_valid(num):
            return num
    return None


def extract_aadhaar(doc: Doc) -> Extraction:
    ex = Extraction(required=("aadhaar_last4", "name"))
    for page, line in doc.lines():
        num = find_aadhaar(line.text)
        if num:
            ex.secrets["aadhaar"] = num
            ex.put(doc.field_at("aadhaar_last4", num[-4:], page, line, line.score, display=f"XXXX XXXX {num[-4:]}"))
            break
    dob = doc.label_value("dob", r"\bdob\b|date\s*of\s*birth|जन्म", date_in, below=0)
    if dob:
        ex.put(dob)
    else:
        yob = doc.label_value("yob", r"year\s*of\s*birth", re.compile(r"\b(19\d{2}|20\d{2})\b"), below=0)
        ex.put(yob)
    # name: the line just above the DOB / year-of-birth line on the front side
    for page in doc.pages:
        for i, line in enumerate(page.lines):
            if re.search(r"\bdob\b|date\s*of\s*birth|year\s*of\s*birth", line.text, re.I) and i > 0:
                for j in range(i - 1, max(-1, i - 3), -1):
                    n = name_in(page.lines[j].text)
                    if n and not re.search(r"government|india|authority", n, re.I):
                        ex.put(doc.field_at("name", n, page, page.lines[j], page.lines[j].score * 0.9))
                        break
    ex.put(doc.first("gender", re.compile(r"\b(male|female|transgender)\b", re.I), factor=0.95))
    if "gender" in ex.fields:
        ex.fields["gender"].value = ex.fields["gender"].value.upper()
    addr = doc.label_value("address", r"\baddress\b\s*:?", lambda t: t.strip(" :,") or None, below=0, factor=0.8)
    ex.put(addr)
    pin = doc.first("pincode", re.compile(r"(?<!\d)([1-9]\d{5})(?!\d)"), where=lambda t: not AADHAAR_NUM.search(t))
    ex.put(pin)
    return ex


MRZ1 = re.compile(r"P<IND([A-Z<]+)")
MRZ2 = re.compile(r"([A-Z][0-9]{7})<?\dIND(\d{6})\d([MF<])(\d{6})")


def _mrz_date(yymmdd: str, future: bool) -> str | None:
    y, m, d = int(yymmdd[:2]), int(yymmdd[2:4]), int(yymmdd[4:])
    year = 2000 + y if (future or y <= datetime.now().year % 100) else 1900 + y
    try:
        return date(year, m, d).isoformat()
    except ValueError:
        return None


def extract_passport(doc: Doc) -> Extraction:
    ex = Extraction(required=("passport_no", "name"))
    compact = doc.text.replace(" ", "").upper()
    m1, m2 = MRZ1.search(compact), MRZ2.search(compact)
    if m1:
        surname, _, given = m1.group(1).partition("<<")
        ex.put(Field("name", f"{given.replace('<', ' ').strip()} {surname.replace('<', ' ').strip()}".strip(), 0.95))
    if m2:
        ex.put(Field("passport_no", m2.group(1), 0.97, sensitive=True, display=mask_tail(m2.group(1), 3)))
        ex.put(Field("dob", _mrz_date(m2.group(2), False) or "", 0.95))
        exp = _mrz_date(m2.group(4), True)
        if exp:
            ex.put(Field("expiry", exp, 0.95))
    if "passport_no" not in ex.fields:
        f = doc.first("passport_no", re.compile(r"\b([A-Z][0-9]{7})\b"))
        if f:
            f.sensitive, f.display = True, mask_tail(f.value, 3)
        ex.put(f)
    ex.fields = {k: v for k, v in ex.fields.items() if v.value}
    return ex


def extract_voter_id(doc: Doc) -> Extraction:
    ex = Extraction(required=("epic_no", "name"))
    f = doc.first("epic_no", re.compile(r"\b([A-Z]{3}[0-9]{7})\b"), factor=0.95)
    if f:
        f.sensitive, f.display = True, mask_tail(f.value, 4)
    ex.put(f)
    ex.put(doc.label_value("name", r"elector'?s?\s*name|^\s*name\b", name_in, below=1))
    ex.put(doc.label_value("dob", r"date\s*of\s*birth|\bdob\b", date_in, below=1))
    return ex


DL = re.compile(r"\b([A-Z]{2})[\s\-]?(\d{2})[\s\-]?((?:19|20)\d{2})[\s\-]?(\d{7})\b")


def extract_driving_licence(doc: Doc) -> Extraction:
    ex = Extraction(required=("dl_no", "name"))
    f = doc.first("dl_no", lambda t: "".join(m.groups()) if (m := DL.search(t.upper())) else None, factor=0.95)
    if f:
        f.sensitive, f.display = True, mask_tail(f.value, 4)
    ex.put(f)
    ex.put(doc.label_value("name", r"^\s*name\b", name_in, below=1))
    ex.put(doc.label_value("dob", r"date\s*of\s*birth|\bdob\b", date_in, below=1))
    ex.put(doc.label_value("expiry", r"valid\s*(?:till|upto|up to)|validity", date_in, below=1))
    return ex


def _month(text: str) -> str | None:
    m = MONTH_YEAR.search(text)
    if not m:
        return None
    return f"{_year(m.group(2)):04d}-{MONTHS[m.group(1).lower()[:3]]:02d}"


def extract_salary_slip(doc: Doc) -> Extraction:
    ex = Extraction(required=("employer", "month", "net_pay"))
    for page, line in doc.lines():  # employer: first substantial line that is not a title word
        if len(re.findall(r"[A-Za-z]{2,}", line.text)) >= 2 and not re.search(r"pay\s*slip|salary\s*slip|payslip|month", line.text, re.I):
            # the issuer's name heads the slip; an all-capitals first line is almost always it
            factor = 0.9 if line.text.isupper() else 0.7
            ex.put(doc.field_at("employer", line.text.strip(), page, line, line.score * factor))
            break
    ex.put(doc.label_value("month", r"pay\s*slip|salary\s*slip|for the month|month|period", _month, below=1)
           or doc.first("month", _month))
    ex.put(doc.label_value("gross_pay", r"gross\s*(?:earnings|salary|pay)|total\s*earnings|total\s*gross", money_in, below=1))
    ex.put(doc.label_value("total_deductions", r"total\s*deductions?", money_in, below=1))
    ex.put(doc.label_value("net_pay", r"net\s*(?:pay|salary|amount|payable)|take\s*home", money_in, below=1))
    ex.put(_pan_field(doc))
    g, d, n = (ex.fields.get(k) for k in ("gross_pay", "total_deductions", "net_pay"))
    if g and d and n:
        gp, dp, np_ = to_paise(g.value), to_paise(d.value), to_paise(n.value)
        if None not in (gp, dp, np_) and abs(gp - dp - np_) > 100:  # type: ignore[operator]
            ex.flags.append(FlagSpec(FlagCode.SALARY_ARITHMETIC, Severity.HIGH,
                                     "Gross pay minus deductions does not equal net pay on this slip.",
                                     {"gross": g.value, "deductions": d.value, "net": n.value}))
        else:
            for f in (g, d, n):  # the three numbers agree: strong evidence they were read correctly
                f.confidence = min(1.0, f.confidence + 0.1)
    if n:
        ex.summary["net_pay"] = n.value
    if "month" in ex.fields:
        ex.summary["month"] = ex.fields["month"].value
    return ex


TAN = re.compile(r"\b([A-Z]{4}\d{5}[A-Z])\b")


def _ay(text: str) -> str | None:
    m = AY.search(text)
    if not m:
        return None
    start, end = int(m.group(1)), m.group(2)
    end2 = int(end[-2:])
    return f"{start}-{end2:02d}" if (start + 1) % 100 == end2 else None


def extract_form16(doc: Doc) -> Extraction:
    ex = Extraction(required=("employee_pan", "assessment_year", "tan"))
    ex.put(doc.label_value("certificate_no", r"certificate\s*no\.?", re.compile(r"\b([A-Z0-9]{6,8})\b"), below=1))
    ex.put(doc.label_value("tan", r"\btan\b", TAN, below=2) or doc.first("tan", TAN))
    emp = doc.label_value("employee_pan", r"pan\s*of\s*(?:the\s*)?employee", lambda t: pan_in(t, individual=True), below=2)
    emp = emp or _pan_field(doc, "employee_pan")
    if emp:
        emp.sensitive, emp.display = True, f"{emp.value[:5]}****{emp.value[-1]}"
    ex.put(emp)
    ex.put(doc.label_value("assessment_year", r"assessment\s*year", _ay, below=2) or doc.first("assessment_year", _ay))
    ex.put(doc.label_value("gross_salary", r"gross\s*salary|total\s*amount\s*of\s*salary", money_in, below=1))
    ex.put(doc.label_value("tds", r"total\s*tax\s*deducted|amount\s*of\s*tax\s*deducted|tax\s*deducted", money_in, below=1))
    ex.put(doc.label_value("employer", r"name\s*and\s*address\s*of\s*the\s*employer", lambda t: t.strip(" :") or None, below=1, factor=0.95))
    if "assessment_year" in ex.fields:
        ex.summary["assessment_year"] = ex.fields["assessment_year"].value
    return ex


def extract_itr(doc: Doc) -> Extraction:
    ex = Extraction(required=("pan", "assessment_year", "gross_total_income"))
    ex.put(doc.label_value("acknowledgement_no", r"acknowledg(?:e)?ment\s*(?:number|no)", re.compile(r"\b(\d{15})\b"), below=1))
    ex.put(doc.first("form", re.compile(r"\b(ITR[-\s]?[1-7V])\b", re.I)))
    ex.put(_pan_field(doc, individual=None))
    ex.put(doc.label_value("assessment_year", r"assessment\s*year", _ay, below=1) or doc.first("assessment_year", _ay))
    ex.put(doc.label_value("gross_total_income", r"gross\s*total\s*income", money_in, below=1))
    ex.put(doc.label_value("total_income", r"(?<!gross )\btotal\s*income\b", money_in, below=1))
    ex.put(doc.label_value("tax_paid", r"taxes?\s*paid|total\s*tax\s*paid", money_in, below=1))
    if "assessment_year" in ex.fields:
        ex.summary["assessment_year"] = ex.fields["assessment_year"].value
    return ex


BANKS = ("State Bank of India", "HDFC Bank", "ICICI Bank", "Axis Bank", "Kotak Mahindra Bank", "Punjab National Bank",
         "Bank of Baroda", "Canara Bank", "Union Bank of India", "IDFC FIRST Bank", "IndusInd Bank", "Yes Bank",
         "Bank of India", "Indian Bank", "Federal Bank", "Central Bank of India", "AU Small Finance Bank")


def _bank_name(text: str) -> str | None:
    low = text.lower()
    for b in BANKS:
        if b.lower() in low:
            return b
    return None


def _months_between(a: str, b: str) -> float:
    da, db = date.fromisoformat(a), date.fromisoformat(b)
    return ((db - da).days + 1) / 30.44


def extract_bank_statement(doc: Doc, months_required: int = 6) -> Extraction:
    ex = Extraction(required=("account_no", "period_from", "period_to"))
    ex.put(doc.first("bank", _bank_name, factor=1.0))
    acct = doc.label_value("account_no", r"a/?c\.?\s*no|account\s*(?:no|number)", re.compile(r"(?<!\d)(\d{9,18})(?!\d)"), below=1)
    if acct:
        acct.sensitive, acct.display = True, mask_tail(acct.value)
    ex.put(acct)
    ex.put(doc.label_value("ifsc", r"\bifsc\b", lambda t: _ifsc(t), below=1))
    period = doc.label_value("period", r"statement\s*(?:period|from)|period|from", lambda t: _period(t), below=1)
    if period:
        a, b = period.value.split("|")
        ex.put(Field("period_from", a, period.confidence, period.page_no, period.bbox))
        ex.put(Field("period_to", b, period.confidence, period.page_no, period.bbox))
    ex.put(doc.label_value("opening_balance", r"opening\s*balance", money_in, below=1))
    ex.put(doc.label_value("closing_balance", r"closing\s*balance", money_in, below=1))

    txns = parse_transactions(doc)
    opening = to_paise(ex.fields["opening_balance"].value) if "opening_balance" in ex.fields else None
    mismatches = reconcile(txns, opening)
    ex.transactions = txns
    if not txns:
        ex.flags.append(FlagSpec(FlagCode.MISSING_FIELDS, Severity.MEDIUM, "Could not read the transaction table. The underwriter will check it manually."))
    elif mismatches:
        first = mismatches[0]
        ex.flags.append(FlagSpec(FlagCode.BALANCE_MISMATCH, Severity.HIGH,
                                 f"Running balance does not add up on {len(mismatches)} row(s), starting at row {first.row_no} ({first.date}). "
                                 "An amount may have been edited.", {"rows": [t.row_no for t in mismatches[:20]]}))
    if txns and "closing_balance" in ex.fields and txns[-1].balance is not None:
        if abs(txns[-1].balance - (to_paise(ex.fields["closing_balance"].value) or 0)) > 1:
            ex.flags.append(FlagSpec(FlagCode.BALANCE_MISMATCH, Severity.HIGH,
                                     "The closing balance does not match the last transaction's balance."))
    # coverage
    start = ex.fields["period_from"].value if "period_from" in ex.fields else (txns[0].date if txns else None)
    end = ex.fields["period_to"].value if "period_to" in ex.fields else (txns[-1].date if txns else None)
    if start and end:
        covered = _months_between(start, end)
        ex.summary.update(period_from=start, period_to=end, months_covered=round(covered, 1))
        if covered < months_required - 0.5:
            ex.flags.append(FlagSpec(FlagCode.STATEMENT_PERIOD_SHORT, Severity.MEDIUM,
                                     f"The statement covers about {covered:.1f} months; {months_required} months are needed."))
    ex.summary.update(
        transactions=len(txns),
        total_credits=rupees(sum(t.credit for t in txns)), total_debits=rupees(sum(t.debit for t in txns)),
        reconciled=bool(txns) and not mismatches,
    )
    return ex


def _ifsc(t: str) -> str | None:
    m = re.search(r"\b([A-Z]{4}0[A-Z0-9]{6})\b", t.upper())
    return m.group(1) if m else None


def _period(t: str) -> str | None:
    ds = all_dates(t)
    return f"{ds[0]}|{ds[1]}" if len(ds) >= 2 and ds[0] <= ds[1] else None


_COLS = {
    "date": r"^(?:txn\s*)?date$|^tran(?:saction)?\s*date$|^date$",
    "narration": r"narration|particulars|description|details|remarks",
    "debit": r"debit|withdrawal|\bdr\b|withdrawals",
    "credit": r"credit|deposit|\bcr\b|deposits",
    "balance": r"balance",
}


def parse_transactions(doc: Doc) -> list[Txn]:
    """Map rows to columns using the header's x positions, then read each dated row.
    Narration lines without a date are appended to the previous row. O(lines)."""
    txns: list[Txn] = []
    for page in doc.pages:
        cols: dict[str, float] = {}
        header_idx = None
        for i, line in enumerate(page.lines):
            low = line.text.lower()
            if "balance" in low and "date" in low and re.search(_COLS["debit"], low) and re.search(_COLS["credit"], low):
                for b in line.boxes:
                    for key, pat in _COLS.items():
                        if key not in cols and re.search(pat, b.text.strip().lower()):
                            cols[key] = (b.x0 + b.x1) / 2
                header_idx = i
                break
        if header_idx is None or not {"debit", "credit", "balance"} <= cols.keys():
            continue
        money_cols = {k: cols[k] for k in ("debit", "credit", "balance")}
        for line in page.lines[header_idx + 1:]:
            first = line.boxes[0].text
            d = parse_date(first) if DATE_NUM.match(first.strip()) or DATE_TXT.match(first.strip()) else None
            amounts: dict[str, int] = {}
            words: list[str] = []
            for b in line.boxes[1:] if d else line.boxes:
                m = MONEY.fullmatch(b.text.strip().replace(" ", "")) if b.text.strip() else None
                if m and (b.x0 + b.x1) / 2 > (cols.get("narration", 0) + 40):
                    cx = (b.x0 + b.x1) / 2
                    col = min(money_cols, key=lambda k: abs(money_cols[k] - cx))
                    p = to_paise(m.group(1))
                    if p is not None:
                        amounts[col] = p
                else:
                    words.append(b.text.strip())
            if d and "balance" in amounts:
                txns.append(Txn(len(txns) + 1, d, " ".join(words)[:300], amounts.get("debit", 0), amounts.get("credit", 0), amounts["balance"]))
            elif not d and txns and not amounts and words and not re.search(r"closing|total|page \d", " ".join(words), re.I):
                txns[-1].narration = (txns[-1].narration + " " + " ".join(words))[:300]
    return txns


def reconcile(txns: list[Txn], opening: int | None) -> list[Txn]:
    """balance[i] must equal balance[i-1] − debit[i] + credit[i]. O(rows), O(1) extra memory.
    Editing a single amount breaks the arithmetic, so this is the strongest tamper signal."""
    bad = []
    prev = opening
    for t in txns:
        if prev is not None and t.balance is not None and abs(prev - t.debit + t.credit - t.balance) > 1:
            t.reconciled = False
            bad.append(t)
        prev = t.balance if t.balance is not None else prev
    return bad


def extract_loan_statement(doc: Doc) -> Extraction:
    ex = Extraction(required=("emi",))
    ex.put(doc.first("lender", _bank_name, factor=1.0))
    acct = doc.label_value("loan_account", r"loan\s*(?:account|a/c)\s*(?:no|number)?", re.compile(r"\b([A-Z0-9]{8,20})\b"), below=1)
    if acct:
        acct.sensitive, acct.display = True, mask_tail(acct.value)
    ex.put(acct)
    ex.put(doc.label_value("emi", r"\bemi\b|instal+ment\s*amount", money_in, below=1))
    ex.put(doc.label_value("outstanding", r"principal\s*outstanding|outstanding\s*(?:principal|balance|amount)", money_in, below=1))
    return ex


def _gstin(t: str) -> str | None:
    for tok in re.findall(r"\b[0-9]{2}[A-Z0-9]{13}\b", t.upper()):
        try:
            return V.normalise_gstin(tok)
        except ValueError:
            continue
    return None


def extract_gst(doc: Doc) -> Extraction:
    ex = Extraction(required=("gstin",))
    ex.put(doc.first("gstin", _gstin, factor=1.0))
    ex.put(doc.label_value("period", r"tax\s*period|return\s*period|period", _month, below=1))
    ex.put(doc.label_value("taxable_value", r"total\s*taxable\s*value|taxable\s*value|turnover", money_in, below=1))
    return ex


def extract_property(doc: Doc) -> Extraction:
    ex = Extraction()
    ex.put(doc.label_value("registration_no", r"registration\s*no|document\s*no|doc\.?\s*no", re.compile(r"\b([A-Z0-9/\-]{4,25})\b"), below=1))
    ex.put(doc.first("document_date", date_in))
    pins = sorted({m for m in re.findall(r"(?<!\d)([1-9]\d{5})(?!\d)", doc.text)})
    if pins:
        ex.put(Field("pincodes", ",".join(pins), 0.8))
    amounts = [to_paise(m.group(1)) for m in MONEY.finditer(doc.text)]
    amounts = [a for a in amounts if a and a >= 1_00_000 * 100]  # ≥ ₹1 lakh: price / consideration
    if amounts:
        ex.put(Field("largest_amount", rupees(max(amounts)), 0.6))
    return ex


def extract_none(doc: Doc) -> Extraction:
    return Extraction()


EXTRACTORS: dict[DocType, Callable[..., Extraction]] = {
    DocType.PAN_CARD: extract_pan_card, DocType.AADHAAR: extract_aadhaar, DocType.PASSPORT: extract_passport,
    DocType.VOTER_ID: extract_voter_id, DocType.DRIVING_LICENCE: extract_driving_licence,
    DocType.SALARY_SLIP: extract_salary_slip, DocType.FORM_16: extract_form16, DocType.ITR: extract_itr,
    DocType.BANK_STATEMENT: extract_bank_statement, DocType.LOAN_STATEMENT: extract_loan_statement,
    DocType.GST_RETURN: extract_gst, DocType.PROPERTY_DOC: extract_property,
    DocType.PHOTO: extract_none, DocType.OTHER: extract_none,
}


def extract(doc_type: DocType, pages: list[Page], *, months_required: int = 6) -> Extraction:
    fn = EXTRACTORS[doc_type]
    doc = Doc(pages)
    ex = fn(doc, months_required) if doc_type == DocType.BANK_STATEMENT else fn(doc)
    for name in ("dob", "expiry", "document_date"):
        if name in ex.fields and not re.match(r"^\d{4}-\d{2}-\d{2}$", ex.fields[name].value or ""):
            ex.fields.pop(name)
    return ex
