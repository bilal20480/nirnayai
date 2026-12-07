"""Working-day SLA arithmetic and the virtual deadline (docs/11 §2–3). Pure functions."""

from __future__ import annotations

from datetime import date, datetime, timedelta

from app.core.time import IST
from app.workbench import policy as WP


def is_working_day(d: date) -> bool:
    """Mon–Sat, except Sundays, 2nd and 4th Saturdays, and bank holidays. O(1)."""
    if d.weekday() == 6:
        return False
    if d.weekday() == 5 and (d.day - 1) // 7 in (1, 3):
        return False
    return (d.month, d.day) not in WP.FIXED_HOLIDAYS and d not in WP.DATED_HOLIDAYS


def add_working_days(start: datetime, n: int) -> datetime:
    """Due time: WP.SLA_CUTOFF_HOUR_IST on the n-th working day after the start (IST). O(n)."""
    d = start.astimezone(IST).date()
    count = 0
    while count < n:
        d += timedelta(days=1)
        if is_working_day(d):
            count += 1
    return datetime(d.year, d.month, d.day, WP.SLA_CUTOFF_HOUR_IST, tzinfo=IST)


def working_days_between(a: date, b: date) -> int:
    """Working days in (a, b]; negative if b < a."""
    if b < a:
        return -working_days_between(b, a)
    return sum(1 for i in range(1, (b - a).days + 1) if is_working_day(a + timedelta(days=i)))


def boosts(stage: str, *, fraud_high_open: bool, amount_rupees: int, waiting_on_borrower: bool) -> dict[str, int]:
    b: dict[str, int] = {}
    if stage in WP.BOOST_HOURS:
        b[stage] = WP.BOOST_HOURS[stage]
    if fraud_high_open:
        b["FRAUD_HIGH"] = WP.BOOST_HOURS["FRAUD_HIGH"]
    if amount_rupees >= WP.LARGE_LOAN_RUPEES:
        b["LARGE_LOAN"] = WP.BOOST_HOURS["LARGE_LOAN"]
    if waiting_on_borrower:
        b["WAITING_ON_BORROWER"] = WP.BOOST_HOURS["WAITING_ON_BORROWER"]
    return b


def effective_due(sla_due: datetime, b: dict[str, int]) -> datetime:
    """Earliest-deadline-first key: order by it never changes as time passes."""
    return sla_due - timedelta(hours=sum(b.values()))
