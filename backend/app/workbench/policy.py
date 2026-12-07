"""Workbench policy: SLA, virtual-deadline boosts, roster, stages (docs/11)."""

from __future__ import annotations

from datetime import date

POLICY_VERSION = "workbench-2026.12.1"
SLA_WORKING_DAYS = 5
SLA_CUTOFF_HOUR_IST = 18          # due at 18:00 IST on the last working day
QUERY_DUE_DAYS = 3                # borrower queries: working days to reply

# bank holidays: fixed-date national / Maharashtra ones every year, plus dated ones (illustrative list)
FIXED_HOLIDAYS = {(1, 26), (5, 1), (8, 15), (10, 2), (12, 25)}
DATED_HOLIDAYS = {date(2026, 12, 25), date(2027, 1, 26), date(2027, 3, 22), date(2027, 4, 14), date(2027, 10, 29), date(2027, 11, 8)}

BOOST_HOURS = {
    "READY_TO_DECIDE": 24, "AWAITING_SIGNATURE": 36, "REFERRED": 12, "DEVIATIONS": 12,
    "FRAUD_HIGH": 48, "LARGE_LOAN": 6, "WAITING_ON_BORROWER": -72,
}
BOOST_LABEL = {
    "READY_TO_DECIDE": "ready to decide", "AWAITING_SIGNATURE": "second signature waiting", "REFERRED": "referred to a senior",
    "DEVIATIONS": "deviations to approve", "FRAUD_HIGH": "high fraud score, not reviewed", "LARGE_LOAN": "loan ₹1 Cr or more",
    "WAITING_ON_BORROWER": "waiting on the borrower",
}
LARGE_LOAN_RUPEES = 1_00_00_000

OPEN_STATUSES = frozenset({"SUBMITTED", "IN_PROCESSING", "ON_HOLD"})
STAGES = ("NEW", "WAITING_FOR_DATA", "DEVIATIONS", "REFERRED", "READY_TO_DECIDE", "AWAITING_SIGNATURE", "ON_HOLD")
VIEWS = ("mine", "unassigned", "team", "ready", "overdue", "waiting")

ROLE_LEVEL = {"underwriter": 1, "credit_manager": 2, "admin": 3}
REASSIGN_LEVEL = 2

# fictional development roster (no real people)
ROSTER = (
    ("priya.uw", "Priya Nair", "underwriter", 1, 25),
    ("rohan.uw", "Rohan Kulkarni", "underwriter", 1, 25),
    ("cm.anita", "Anita Desai", "credit_manager", 2, 20),
    ("head.ravi", "Ravi Menon", "admin", 3, 10),
)

TASK_KINDS = ("QUERY", "TASK")
