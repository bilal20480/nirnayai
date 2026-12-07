"""Offer options, APR and paths to the requested amount — pure, from the stored eligibility snapshot
(docs/13 §2–4). Binary search over tenure: O(log T); everything else O(1) per option."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from app.intake.precheck import emi, principal_for_emi

POLICY_VERSION = "offers-2026.12.1"
VALID_DAYS = 30
MIN_TENURE = 12
ROUND_TENURES = (120, 180, 240, 300, 360)
FEE_RATE, FEE_MIN, FEE_MAX, GST = Decimal("0.005"), 3_000_00, 10_000_00, Decimal("0.18")
LAKH = 1_00_000_00
INF = 10 ** 18


def fees(amount: int) -> tuple[int, int]:
    fee = int((Decimal(amount) * FEE_RATE).to_integral_value(ROUND_HALF_UP))
    fee = max(FEE_MIN, min(FEE_MAX, fee))
    return fee, int((Decimal(fee) * GST).to_integral_value(ROUND_HALF_UP))


def apr(net: int, instalment: int, n: int) -> Decimal:
    """Annualised IRR (12 × monthly) of: receive `net` now, pay `instalment` for n months. Bisection."""
    if net <= 0 or instalment <= 0 or n <= 0:
        return Decimal(0)

    def pv(i: float) -> float:
        return instalment * (1 - (1 + i) ** -n) / i if i > 0 else instalment * n

    lo, hi = 1e-9, 0.05
    for _ in range(80):
        mid = (lo + hi) / 2
        if pv(mid) > net:
            lo = mid
        else:
            hi = mid
    return (Decimal(str((lo + hi) / 2)) * 1200).quantize(Decimal("0.01"), ROUND_HALF_UP)


class Frontier:
    """A(t) = min(principal_for_emi(E, r, t), L, M, P): non-decreasing in t."""

    def __init__(self, elig: dict[str, Any], rate_pa: Decimal) -> None:
        c = elig.get("constraints") or {}
        self.E = int(elig.get("max_emi") or 0)
        self.caps = [int(c[k]) for k in ("LTV", "INCOME_MULTIPLE", "PRODUCT_MAX") if c.get(k) is not None]
        self.t_max = max(MIN_TENURE, int(elig.get("max_tenure_months") or MIN_TENURE))
        self.rate = rate_pa
        self.income, self.obligations = int(elig.get("household_income") or 0), int(elig.get("obligations") or 0)
        self.foir_cap = Decimal(str(elig.get("foir_cap") or "0")) / 100
        self.constraints = c

    def capacity(self, t: int) -> int:
        return principal_for_emi(self.E, self.rate, t)

    def amount_cap(self, t: int) -> int:
        return min([self.capacity(t)] + self.caps) if self.caps else self.capacity(t)

    def min_tenure(self, amount: int, upto: int | None = None) -> int | None:
        """Smallest t in [12, upto] with A(t) >= amount, or None. O(log T)."""
        hi = upto or self.t_max
        if self.amount_cap(hi) < amount:
            return None
        lo = MIN_TENURE
        while lo < hi:
            mid = (lo + hi) // 2
            if self.amount_cap(mid) >= amount:
                hi = mid
            else:
                lo = mid + 1
        return lo

    def affordable(self, amount: int, t: int) -> bool:
        return MIN_TENURE <= t <= self.t_max and emi(amount, self.rate, t) <= self.E and all(amount <= c for c in self.caps)


def option(code: str, label: str, amount: int, t: int, rate: Decimal, fr: Frontier, note: str = "") -> dict[str, Any]:
    e = emi(amount, rate, t)
    fee, gst = fees(amount)
    net = amount - fee - gst
    return {"id": f"{code}-{amount}-{t}", "code": code, "label": label, "note": note, "amount": amount, "tenure_months": t, "rate_pa": str(rate),
            "emi": e, "total_interest": e * t - amount, "processing_fee": fee, "gst_on_fee": gst, "net_disbursal": net,
            "total_payable": e * t + fee + gst, "apr": str(apr(net, e, t)), "affordable": fr.affordable(amount, t),
            "within_sanction": True}


def options(elig: dict[str, Any], rate: Decimal, sanctioned: int, tenure: int, requested: int) -> list[dict[str, Any]]:
    fr = Frontier(elig, rate)
    out: list[dict[str, Any]] = [option("SANCTIONED", "Approved terms", sanctioned, tenure, rate, fr)]
    if fr.t_max > tenure and fr.affordable(sanctioned, fr.t_max):
        out.append(option("LOWEST_EMI", "Lowest EMI", sanctioned, fr.t_max, rate, fr, f"Longest tenure your age allows ({fr.t_max // 12} years)."))
    t_min = fr.min_tenure(sanctioned)
    if t_min is not None and t_min < tenure:
        out.append(option("LEAST_INTEREST", "Least interest", sanctioned, t_min, rate, fr, "Shortest tenure your income can support."))
    for t in ROUND_TENURES:
        if t_min is not None and t_min <= t <= fr.t_max and t != tenure and fr.affordable(sanctioned, t):
            out.append(option("TENURE", f"{t // 12} years", sanctioned, t, rate, fr))
    if requested > sanctioned:
        lower = max(LAKH, (sanctioned // 2) // LAKH * LAKH)
        if lower < sanctioned and fr.affordable(lower, tenure):
            out.append(option("LOWER_AMOUNT", "Smaller loan", lower, tenure, rate, fr, "If you would rather borrow less."))
    seen, uniq = set(), []
    for o in out:
        k = (o["amount"], o["tenure_months"])
        if k not in seen:
            seen.add(k)
            uniq.append(o)
    first, rest = uniq[0], sorted(uniq[1:], key=lambda o: (o["amount"] != sanctioned, o["tenure_months"]))
    return [first] + rest[:6]


def paths_to(elig: dict[str, Any], rate: Decimal, requested: int, tenure: int) -> dict[str, Any]:
    """What it would take to lend the full requested amount (advisory; needs a fresh credit review)."""
    fr = Frontier(elig, rate)
    c = fr.constraints
    binding = []
    if fr.capacity(tenure) < requested:
        binding.append("INCOME")
    for k in ("LTV", "INCOME_MULTIPLE", "PRODUCT_MAX"):
        if c.get(k) is not None and int(c[k]) < requested:
            binding.append(k)
    paths: list[dict[str, Any]] = []
    if "INCOME" in binding:
        t = None
        if all(cap >= requested for cap in fr.caps):
            t = fr.min_tenure(requested)
        if t is not None:
            paths.append({"code": "LONGER_TENURE", "title": f"Take {t // 12} years {t % 12} months instead of {tenure // 12} years".replace(" 0 months", ""),
                          "tenure_months": t, "emi": emi(requested, rate, t)})
        need_emi = emi(requested, rate, tenure)
        if fr.foir_cap > 0:
            extra = int(((Decimal(need_emi + fr.obligations) / fr.foir_cap) - fr.income).to_integral_value(ROUND_HALF_UP))
            if extra > 0:
                paths.append({"code": "ADD_CO_APPLICANT", "title": "Add a co-applicant with verified income", "extra_monthly_income": extra})
        free = need_emi - fr.E
        if fr.obligations >= free > 0:
            paths.append({"code": "CLOSE_LOANS", "title": "Close existing loans before disbursal", "emi_to_free": free})
    if "LTV" in binding:
        paths.append({"code": "OWN_CONTRIBUTION", "title": "Pay more towards the property yourself", "extra_contribution": requested - int(c["LTV"])})
    if "INCOME_MULTIPLE" in binding:
        mult_ratio = Decimal(int(c["INCOME_MULTIPLE"])) / Decimal(fr.income) if fr.income else Decimal(0)
        if mult_ratio:
            paths.append({"code": "MORE_INCOME", "title": "Show more household income",
                          "extra_monthly_income": int((Decimal(requested) / mult_ratio - fr.income).to_integral_value(ROUND_HALF_UP))})
    return {"requested": requested, "binding": binding, "paths": paths, "possible": "PRODUCT_MAX" not in binding and bool(paths)}
