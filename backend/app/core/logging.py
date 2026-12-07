"""Logging with a redaction filter: Aadhaar-like 12-digit numbers, PANs and mobile numbers
are masked before any log line is written (defence in depth — the code never logs them on
purpose)."""

from __future__ import annotations

import logging
import re

_AADHAAR = re.compile(r"(?<!\d)[2-9]\d{3}[\s-]?\d{4}[\s-]?(\d{4})(?!\d)")
_PAN = re.compile(r"\b([A-Z]{5})\d{4}([A-Z])\b")
_MOBILE = re.compile(r"(?<!\d)(?:\+91[\s-]?)?([6-9]\d)\d{6}(\d{2})(?!\d)")


def redact(text: str) -> str:
    text = _AADHAAR.sub(r"XXXX XXXX \1", text)
    text = _PAN.sub(r"\1****\2", text)
    return _MOBILE.sub(r"\1XXXXXX\2", text)


class RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact(record.getMessage())
        record.args = None
        return True


def configure_logging(level: int = logging.INFO) -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    handler.addFilter(RedactingFilter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
