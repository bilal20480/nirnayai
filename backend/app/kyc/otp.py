"""One-time passwords and rate limits.

* Codes come from ``secrets``; only HMAC-SHA256(salt, code) is stored and compared in
  constant time, so a database leak does not reveal live codes.
* TTL 5 min, 5 attempts, 30 s resend cooldown, 5 sends per subject per hour.
* Subjects (mobile numbers, vault refs) are stored as HMAC blind indexes, never in clear.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
from collections import deque
from datetime import datetime, timedelta

from sqlalchemy import select, update

from app.core.crypto import BlindIndexer
from app.core.db import Database
from app.core.errors import ApiError, Conflict, Unprocessable
from app.core.time import utcnow
from app.kyc.models import OtpChallenge, RateCounter

log = logging.getLogger("nirnay.otp")

TTL = timedelta(minutes=5)
MAX_ATTEMPTS = 5
COOLDOWN = timedelta(seconds=30)
SENDS_PER_HOUR = 5


class TooManyRequests(ApiError):
    status, code, title = 429, "rate_limited", "Too many attempts"


class SmsGateway:
    """Development gateway: logs a masked notice and keeps the last code per subject so the
    dev-only endpoint can show it. Production swaps in an SMS provider (DLT-registered)."""

    def __init__(self, keep_codes: bool) -> None:
        self.keep_codes = keep_codes
        self.outbox: dict[tuple[str, str], str] = {}
        self.sent: deque[tuple[str, str]] = deque(maxlen=100)

    def send(self, purpose: str, subject_key: str, destination_masked: str, code: str) -> None:
        log.info("OTP for %s sent to %s", purpose, destination_masked)
        self.sent.append((purpose, destination_masked))
        if self.keep_codes:
            self.outbox[(purpose, subject_key)] = code


def _window(now: datetime, size: timedelta) -> datetime:
    epoch = int(now.timestamp())
    return datetime.fromtimestamp(epoch - epoch % int(size.total_seconds()), tz=now.tzinfo)


class RateLimiter:
    def __init__(self, db: Database) -> None:
        self.db = db

    def hit(self, key: str, limit: int, window: timedelta, s=None) -> None:
        """Count one event; raise 429 when the window's limit is exceeded. O(1)."""
        now = utcnow()
        start = _window(now, window)
        own = s is None
        ctx = self.db.session() if own else None
        sess = ctx.__enter__() if own else s
        try:
            row = sess.get(RateCounter, (key, start))
            if row is None:
                sess.add(RateCounter(key=key, window_start=start, count=1))
                sess.flush()
                return
            if row.count >= limit:
                retry = int((start + window - now).total_seconds()) + 1
                raise TooManyRequests(f"Too many attempts. Try again in {retry // 60 + 1} minute(s).", extra={"retry_after": retry})
            row.count += 1
        finally:
            if own:
                ctx.__exit__(None, None, None)


class OtpService:
    def __init__(self, db: Database, indexer: BlindIndexer, gateway: SmsGateway, limiter: RateLimiter) -> None:
        self.db, self.indexer, self.gateway, self.limiter = db, indexer, gateway, limiter

    def subject_key(self, purpose: str, subject: str) -> str:
        return self.indexer.index(f"{purpose}:{subject}", purpose="otp")

    @staticmethod
    def _digest(salt: str, code: str) -> str:
        return hmac.new(salt.encode(), code.encode(), hashlib.sha256).hexdigest()

    def send(self, purpose: str, subject: str, destination_masked: str) -> dict:
        key = self.subject_key(purpose, subject)
        now = utcnow()
        with self.db.session() as s:
            last = s.scalar(select(OtpChallenge).where(OtpChallenge.purpose == purpose, OtpChallenge.subject_hmac == key)
                            .order_by(OtpChallenge.created_at.desc()).limit(1))
            if last is not None and last.consumed_at is None and now - last.created_at < COOLDOWN:
                wait = int((COOLDOWN - (now - last.created_at)).total_seconds()) + 1
                raise TooManyRequests(f"Please wait {wait} seconds before asking for a new code.", extra={"retry_after": wait})
            self.limiter.hit(f"otp-send:{key}", SENDS_PER_HOUR, timedelta(hours=1), s)
            # a new code replaces any older unused one
            s.execute(update(OtpChallenge).where(OtpChallenge.purpose == purpose, OtpChallenge.subject_hmac == key,
                                                 OtpChallenge.consumed_at.is_(None)).values(consumed_at=now))
            code = f"{secrets.randbelow(1_000_000):06d}"
            salt = secrets.token_hex(16)
            s.add(OtpChallenge(purpose=purpose, subject_hmac=key, code_hmac=self._digest(salt, code), salt=salt,
                               expires_at=now + TTL))
        self.gateway.send(purpose, key, destination_masked, code)
        return {"sent_to": destination_masked, "expires_in": int(TTL.total_seconds()), "resend_after": int(COOLDOWN.total_seconds())}

    def verify(self, purpose: str, subject: str, code: str) -> None:
        if not (code.isdigit() and len(code) == 6):
            raise Unprocessable("Enter the 6-digit code.", errors=[{"field": "code", "message": "Enter the 6-digit code."}])
        key = self.subject_key(purpose, subject)
        now = utcnow()
        with self.db.session() as s:
            ch = s.scalar(select(OtpChallenge).where(OtpChallenge.purpose == purpose, OtpChallenge.subject_hmac == key,
                                                     OtpChallenge.consumed_at.is_(None)).order_by(OtpChallenge.created_at.desc()).limit(1))
            if ch is None:
                raise Conflict("No active code. Ask for a new one.")
            if ch.expires_at < now:
                ch.consumed_at = now
                raise Conflict("This code has expired. Ask for a new one.")
            if ch.attempts >= MAX_ATTEMPTS:
                ch.consumed_at = now
                raise TooManyRequests("Too many wrong attempts. Ask for a new code.")
            ch.attempts += 1
            if not hmac.compare_digest(ch.code_hmac, self._digest(ch.salt, code)):
                left = MAX_ATTEMPTS - ch.attempts
                if left <= 0:
                    ch.consumed_at = now
                s.commit()
                raise Unprocessable(f"That code is not right. {left} attempt(s) left." if left else "That code is not right. Ask for a new one.",
                                    errors=[{"field": "code", "message": "Wrong code."}])
            ch.consumed_at = now

    def dev_last_code(self, purpose: str, subject: str) -> str | None:
        return self.gateway.outbox.get((purpose, self.subject_key(purpose, subject)))
