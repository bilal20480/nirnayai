"""Identifier normalisation and masking for the fraud graph (docs/08 §2). Pure functions."""

from __future__ import annotations

import re

_FILLER = {"flat", "no", "number", "apartment", "apt", "house", "the", "near", "opp", "opposite", "road", "rd", "street", "st",
           "floor", "unit", "tower", "wing", "building", "bldg", "society", "soc", "off"}


def mobile(value: str | None) -> str | None:
    digits = re.sub(r"\D", "", value or "")
    return digits[-10:] if len(digits) >= 10 else None


def email(value: str | None) -> str | None:
    v = (value or "").strip().lower()
    if "@" not in v:
        return None
    local, domain = v.rsplit("@", 1)
    local = local.split("+", 1)[0]
    if domain in ("gmail.com", "googlemail.com"):
        local, domain = local.replace(".", ""), "gmail.com"
    return f"{local}@{domain}"


def address(addr: dict | None) -> str | None:
    """Line + PIN, lower-case, punctuation and filler words removed; numbers kept (they tell flats apart)."""
    if not addr or not addr.get("line1") or not addr.get("pincode"):
        return None
    tokens = [t for t in re.split(r"[^a-z0-9]+", str(addr["line1"]).lower()) if t and t not in _FILLER]
    return " ".join(tokens) + "|" + str(addr["pincode"]).strip()


def person_name(name: str | None) -> str:
    return " ".join(sorted(re.split(r"[^a-z]+", (name or "").lower()))).strip()


def mask_email(v: str) -> str:
    local, _, domain = v.partition("@")
    return f"{local[:2]}***@{domain}"


def mask_address(addr: dict) -> str:
    line = str(addr.get("line1") or "")
    return f"{line[:18]}{'…' if len(line) > 18 else ''}, {addr.get('pincode', '')}"


def mask_ip(ip: str | None) -> str:
    if not ip:
        return "unknown"
    parts = ip.split(".")
    return ".".join(parts[:2] + ["x", "x"]) if len(parts) == 4 else ip[:8] + "…"


def browser(ua: str | None) -> str:
    u = ua or ""
    for name in ("Edg", "Chrome", "Firefox", "Safari", "python-httpx", "testclient"):
        if name in u:
            return {"Edg": "Edge", "python-httpx": "script", "testclient": "test client"}.get(name, name)
    return "unknown browser"
