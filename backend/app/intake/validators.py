"""Pure validation functions for Indian identifiers and applicant data.

Each function takes a raw value, returns the normalised value, and raises ``ValueError``
with a plain-language message. All identifiers have a fixed maximum length, so every check
is O(1) time and O(1) space.
"""

from __future__ import annotations

import re
from datetime import date

# ---- PAN ---------------------------------------------------------------------------------
# 3 letters (series) + entity type + name initial + 4 digits + check letter.
# 4th character: P individual, C company, H HUF, F firm, A AOP, T trust, B BOI,
# L local authority, J artificial juridical person, G government.
_PAN = re.compile(r"^[A-Z]{3}[ABCFGHJLPT][A-Z][0-9]{4}[A-Z]$")


def normalise_pan(value: str) -> str:
    pan = re.sub(r"\s+", "", value).upper()
    if not _PAN.match(pan):
        raise ValueError("PAN must look like ABCDE1234F (5 letters, 4 digits, 1 letter).")
    return pan


def validate_individual_pan(value: str) -> str:
    pan = normalise_pan(value)
    if pan[3] != "P":
        raise ValueError("This PAN belongs to a business or other entity. Enter the applicant's personal PAN (4th letter 'P').")
    return pan


def pan_name_warning(pan: str, last_name: str | None, first_name: str | None = None) -> str | None:
    """5th PAN character is usually the surname initial. Mismatch is a warning, not an error,
    because some PANs use another part of the name."""
    initials = {n.strip()[0].upper() for n in (last_name, first_name) if n and n.strip()}
    if initials and pan[4] not in initials:
        return "The 5th letter of the PAN does not match the surname initial. Please double-check the PAN."
    return None


# ---- Aadhaar (Verhoeff checksum) ----------------------------------------------------------
_D = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9), (1, 2, 3, 4, 0, 6, 7, 8, 9, 5), (2, 3, 4, 0, 1, 7, 8, 9, 5, 6),
    (3, 4, 0, 1, 2, 8, 9, 5, 6, 7), (4, 0, 1, 2, 3, 9, 5, 6, 7, 8), (5, 9, 8, 7, 6, 0, 4, 3, 2, 1),
    (6, 5, 9, 8, 7, 1, 0, 4, 3, 2), (7, 6, 5, 9, 8, 2, 1, 0, 4, 3), (8, 7, 6, 5, 9, 3, 2, 1, 0, 4),
    (9, 8, 7, 6, 5, 4, 3, 2, 1, 0),
)
_P = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9), (1, 5, 7, 6, 2, 8, 3, 0, 9, 4), (5, 8, 0, 3, 7, 9, 6, 1, 4, 2),
    (8, 9, 1, 6, 0, 4, 3, 5, 2, 7), (9, 4, 5, 3, 1, 2, 6, 8, 7, 0), (4, 2, 8, 6, 5, 7, 3, 9, 0, 1),
    (2, 7, 9, 3, 8, 0, 6, 4, 1, 5), (7, 0, 4, 6, 9, 1, 3, 2, 5, 8),
)
_INV = (0, 4, 3, 2, 1, 5, 6, 7, 8, 9)


def verhoeff_valid(digits: str) -> bool:
    c = 0
    for i, ch in enumerate(reversed(digits)):
        c = _D[c][_P[i % 8][ord(ch) - 48]]
    return c == 0


def verhoeff_check_digit(digits: str) -> str:
    """Check digit to append to ``digits`` (used to build valid test numbers)."""
    c = 0
    for i, ch in enumerate(reversed(digits)):
        c = _D[c][_P[(i + 1) % 8][ord(ch) - 48]]
    return str(_INV[c])


_AADHAAR = re.compile(r"^[2-9][0-9]{11}$")


def normalise_aadhaar(value: str) -> str:
    num = re.sub(r"[\s-]+", "", value)
    if not _AADHAAR.match(num):
        raise ValueError("Aadhaar must be 12 digits and cannot start with 0 or 1.")
    if not verhoeff_valid(num):
        raise ValueError("This Aadhaar number is not valid. Please check for a typing mistake.")
    return num


# ---- contact / location -------------------------------------------------------------------
_MOBILE = re.compile(r"^[6-9][0-9]{9}$")


def normalise_mobile(value: str) -> str:
    num = re.sub(r"[\s-]+", "", value)
    if num.startswith("+91"):
        num = num[3:]
    elif len(num) == 11 and num.startswith("0"):
        num = num[1:]
    if not _MOBILE.match(num):
        raise ValueError("Enter a 10-digit Indian mobile number starting with 6, 7, 8 or 9.")
    return num


_PIN = re.compile(r"^[1-9][0-9]{5}$")


def normalise_pincode(value: str) -> str:
    pin = re.sub(r"\s+", "", value)
    if not _PIN.match(pin):
        raise ValueError("PIN code must be 6 digits and cannot start with 0.")
    return pin


_IFSC = re.compile(r"^[A-Z]{4}0[A-Z0-9]{6}$")


def normalise_ifsc(value: str) -> str:
    code = value.strip().upper()
    if not _IFSC.match(code):
        raise ValueError("IFSC must be 11 characters like HDFC0001234 (5th character is 0).")
    return code


# ---- GSTIN (format + mod-36 check character) ----------------------------------------------
_GSTIN = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
_B36 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def gstin_check_char(first14: str) -> str:
    total = 0
    for i, ch in enumerate(first14):
        product = _B36.index(ch) * (2 if i % 2 else 1)
        total += product // 36 + product % 36
    return _B36[(36 - total % 36) % 36]


def normalise_gstin(value: str) -> str:
    g = value.strip().upper()
    if not _GSTIN.match(g):
        raise ValueError("GSTIN must be 15 characters like 27ABCDE1234F1Z5.")
    state = int(g[:2])
    if not (1 <= state <= 38 or state in (97, 99)):
        raise ValueError("GSTIN starts with an unknown state code.")
    if gstin_check_char(g[:14]) != g[14]:
        raise ValueError("This GSTIN is not valid. Please check for a typing mistake.")
    return g


def gstin_pan(gstin: str) -> str:
    return gstin[2:12]


# ---- names / people -----------------------------------------------------------------------
_NAME = re.compile(r"^[A-Za-z][A-Za-z .'\-]{0,99}$")


def normalise_name(value: str) -> str:
    name = re.sub(r"\s+", " ", value).strip()
    if not _NAME.match(name):
        raise ValueError("Use letters, spaces, dots, apostrophes or hyphens only (max 100 characters).")
    return name


def age_on(dob: date, on: date) -> int:
    return on.year - dob.year - ((on.month, on.day) < (dob.month, dob.day))


def validate_dob(dob: date, today: date) -> date:
    if dob >= today:
        raise ValueError("Date of birth must be in the past.")
    if age_on(dob, today) > 100:
        raise ValueError("Please check the date of birth.")
    return dob
