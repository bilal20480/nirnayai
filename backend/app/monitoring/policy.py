"""Monitoring thresholds (docs/15)."""

from __future__ import annotations

POLICY_VERSION = "monitoring-2026.12.1"
PSI_MONITOR, PSI_SHIFT = 0.10, 0.25
MIN_SAMPLE = 30
WINDOW_DAYS = 90
APPROVAL_JUMP_PP = 15.0
WEEKS = 8
MIN_WEEK = 10

SCORE_DROP_AMBER, SCORE_DROP_RED = 50, 100
ENQUIRY_SPIKE = 3
BOUNCES_3M = 2

# (metric, amber, red) — value above the threshold triggers
OPS = {
    "outbox_lag_seconds": (300, 1800), "dead_events": (0, 10), "jobs_queued": (50, 200), "jobs_failed_24h": (0, 10),
    "doc_p90_seconds": (30, 120), "overdue_share_pct": (10, 25),
}
OPS_TITLE = {
    "outbox_lag_seconds": "Events are waiting too long to be delivered", "dead_events": "Events failed permanently (dead letters)",
    "jobs_queued": "Document jobs are piling up", "jobs_failed_24h": "Document jobs failed in the last 24 hours",
    "doc_p90_seconds": "Document processing is slow", "overdue_share_pct": "Many open cases are past their SLA",
}
EWS_TITLE = {
    "FRAUD_ESCALATED": "Fraud risk escalated after sanction", "NEW_DELINQUENCY": "New delinquency on another credit account",
    "WRITTEN_OFF_ELSEWHERE": "Account written off or settled elsewhere", "SCORE_DROP": "Bureau score dropped",
    "LOAN_STACKING": "Many new credit enquiries (possible loan stacking)", "SALARY_STOPPED": "Salary credits stopped",
    "BOUNCES": "Bounced payments", "NEW_PROPERTY_CHARGE": "New charge registered on the property",
}
MONITORED_STATUSES = ("APPROVED", "SANCTIONED")
