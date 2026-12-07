"""Single source of "now" (UTC, timezone-aware) so tests can freeze time."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta, timezone

# India has used a fixed UTC+05:30 offset with no daylight saving since 1945, so a fixed
# offset is exact and avoids needing the tz database (absent on Windows).
IST = timezone(timedelta(hours=5, minutes=30), "IST")


def utcnow() -> datetime:
    return datetime.now(UTC)


def today_ist() -> date:
    """Business date in India (ages, case-number year)."""
    return datetime.now(IST).date()


def as_utc(dt: datetime) -> datetime:
    """SQLite returns naive datetimes; treat them as UTC."""
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
