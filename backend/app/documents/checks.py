"""Authenticity signals (PDF metadata / signatures) and cross-checks against the application.

Signals raise flags for the underwriter; none of them rejects a document on its own
(published lender guidance: "the pattern is what matters").
"""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any

from rapidfuzz import fuzz

from app.core.crypto import BlindIndexer
from app.documents.enums import DocType, FlagCode, Severity
from app.documents.extract import Extraction, FlagSpec, to_paise
from app.intake.models import Applicant, Application

# Consumer editors / converters that a bank, payroll system or TRACES never uses to issue a document.
EDITOR = re.compile(
    r"ilovepdf|smallpdf|sejda|pdfescape|pdf-xchange|pdfxchange|phantompdf|foxit\s*(?:phantom|editor)|libreoffice|openoffice|"
    r"microsoft\W*word|canva|photoshop|gimp|pdfelement|wondershare|nitro|soda\s*pdf|pdf24|inkscape|wps\s*office|"
    r"adobe\s*acrobat\s*(?:pro|standard)|hipdf|pdffiller|docfly", re.I)
ISSUED_DIGITALLY = frozenset({DocType.BANK_STATEMENT, DocType.FORM_16, DocType.ITR, DocType.SALARY_SLIP,
                              DocType.LOAN_STATEMENT, DocType.GST_RETURN})


def authenticity(info: dict[str, Any] | None, doc_type: DocType, ex: Extraction) -> list[FlagSpec]:
    if not info:
        return []
    flags: list[FlagSpec] = []
    tool = " / ".join(x for x in (info.get("producer"), info.get("creator")) if x)
    if doc_type in ISSUED_DIGITALLY and tool and EDITOR.search(tool):
        flags.append(FlagSpec(FlagCode.EDITED_PDF, Severity.HIGH,
                              f"This PDF was last produced by an editing tool ({tool[:80]}), not by the issuer's system.",
                              {"producer": info.get("producer"), "creator": info.get("creator")}))
    period_to = ex.fields.get("period_to")
    modified = info.get("modified")
    if period_to and modified:
        try:
            gap = (datetime.fromisoformat(modified).date() - date.fromisoformat(period_to.value)).days
            if gap > 45:
                flags.append(FlagSpec(FlagCode.MODIFIED_AFTER_PERIOD, Severity.MEDIUM,
                                      f"The file was modified {gap} days after the statement period ended.",
                                      {"modified": modified, "period_to": period_to.value}))
        except ValueError:
            pass
    sigs = [s for s in info.get("signatures", []) if s.get("checked")]
    if sigs:
        good = [s for s in sigs if s.get("intact") and s.get("valid")]
        if len(good) < len(sigs):
            flags.append(FlagSpec(FlagCode.SIGNATURE_INVALID, Severity.HIGH,
                                  "The digital signature on this PDF is broken: the content was changed after signing.",
                                  {"signatures": sigs}))
        elif all(s.get("covers_whole_file") for s in good):
            flags.append(FlagSpec(FlagCode.SIGNATURE_VALID, Severity.INFO,
                                  f"Digitally signed by {good[0].get('signer') or 'the issuer'}; unchanged since signing.",
                                  {"signatures": sigs}))
    elif doc_type in ISSUED_DIGITALLY and (info.get("eof_markers") or 1) > 2:
        flags.append(FlagSpec(FlagCode.INCREMENTAL_UPDATES, Severity.MEDIUM,
                              f"The PDF was re-saved {info['eof_markers'] - 1} times after it was created.",
                              {"eof_markers": info.get("eof_markers")}))
    return flags


def _norm_name(n: str) -> str:
    return re.sub(r"[^A-Z ]", " ", n.upper()).replace("  ", " ").strip()


def name_score(a: str, b: str) -> float:
    a, b = _norm_name(a), _norm_name(b)
    if not a or not b:
        return 0.0
    score = max(fuzz.token_sort_ratio(a, b), fuzz.token_set_ratio(a, b))
    # initials: "R SHARMA" vs "RAHUL SHARMA"
    ta, tb = a.split(), b.split()
    if len(ta) == len(tb) and all(x == y or (len(x) == 1 and y.startswith(x)) or (len(y) == 1 and x.startswith(y))
                                  for x, y in zip(sorted(ta, key=len, reverse=True), sorted(tb, key=len, reverse=True))):
        score = max(score, 92)
    return float(score)


def cross_check(ex: Extraction, doc_type: DocType, applicant: Applicant | None, app: Application,
                indexer: BlindIndexer, vault_hmac: str | None) -> list[FlagSpec]:
    flags: list[FlagSpec] = []
    f = ex.fields
    if applicant is not None:
        pan_field = f.get("pan") or f.get("employee_pan")
        if pan_field and applicant.pan_hmac and pan_field.value[3] == "P":
            if indexer.index(pan_field.value, purpose="pan") != applicant.pan_hmac:
                flags.append(FlagSpec(FlagCode.PAN_MISMATCH, Severity.HIGH,
                                      "The PAN on this document is different from the PAN in the application."))
        if "name" in f and applicant.full_name:
            score = name_score(f["name"].value, applicant.full_name)
            if score < 75:
                flags.append(FlagSpec(FlagCode.NAME_MISMATCH, Severity.HIGH,
                                      f"Name on document ({f['name'].value}) does not match the applicant ({applicant.full_name}).",
                                      {"score": score}))
            elif score < 90:
                flags.append(FlagSpec(FlagCode.NAME_MISMATCH, Severity.MEDIUM,
                                      f"Name on document ({f['name'].value}) only partly matches the applicant ({applicant.full_name}).",
                                      {"score": score}))
        dob = (applicant.personal or {}).get("date_of_birth")
        if dob and "dob" in f and f["dob"].value != dob:
            flags.append(FlagSpec(FlagCode.DOB_MISMATCH, Severity.HIGH, "Date of birth on the document differs from the application.",
                                  {"document": f["dob"].value}))
        if dob and "yob" in f and f["yob"].value != dob[:4]:
            flags.append(FlagSpec(FlagCode.DOB_MISMATCH, Severity.HIGH, "Year of birth on the document differs from the application."))
        if doc_type == DocType.AADHAAR and "aadhaar_last4" in f:
            if applicant.aadhaar_last4 and f["aadhaar_last4"].value != applicant.aadhaar_last4:
                flags.append(FlagSpec(FlagCode.AADHAAR_MISMATCH, Severity.HIGH, "This Aadhaar does not match the number given in the application."))
            elif vault_hmac and ex.secrets.get("aadhaar") and indexer.index(ex.secrets["aadhaar"], purpose="aadhaar") != vault_hmac:
                flags.append(FlagSpec(FlagCode.AADHAAR_MISMATCH, Severity.HIGH, "This Aadhaar does not match the number given in the application."))
        employer = (applicant.employment or {}).get("employer_name")
        if employer and doc_type in (DocType.SALARY_SLIP, DocType.FORM_16) and "employer" in f:
            if fuzz.partial_ratio(_norm_name(employer), _norm_name(f["employer"].value)) < 80:
                flags.append(FlagSpec(FlagCode.EMPLOYER_MISMATCH, Severity.MEDIUM,
                                      f"Employer on document ({f['employer'].value[:60]}) differs from the application ({employer})."))
        declared = (applicant.financials or {}).get("net_monthly_income")
        if declared and doc_type == DocType.SALARY_SLIP and "net_pay" in f:
            got = to_paise(f["net_pay"].value) or 0
            if declared and abs(got - declared) / declared > 0.15:
                flags.append(FlagSpec(FlagCode.INCOME_MISMATCH, Severity.MEDIUM,
                                      f"Net pay on this slip (₹{got // 100:,}) differs from the declared take-home income (₹{declared // 100:,}) by more than 15%.",
                                      {"slip_paise": got, "declared_paise": declared}))
    if doc_type == DocType.PROPERTY_DOC and "pincodes" in f:
        want = ((app.property or {}).get("address") or {}).get("pincode")
        if want and want not in f["pincodes"].value.split(","):
            flags.append(FlagSpec(FlagCode.PIN_MISMATCH, Severity.MEDIUM, f"The property PIN code {want} does not appear in this document."))
    for name in ("expiry",):
        if name in f and f[name].value < date.today().isoformat():
            flags.append(FlagSpec(FlagCode.EXPIRED_DOCUMENT, Severity.HIGH, f"This document expired on {f[name].value}."))
    return flags
