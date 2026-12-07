"""KFS (RBI 15 Apr 2024 format), repayment schedule, tranche plan and sanction letter (docs/14 §2). Pure."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from app.offers import engine as OE
from app.sanction.pdf import Pdf

POLICY_VERSION = "sanction-2026.12.1"
LENDER = {"name": "NIRNAY Housing Finance Ltd (demonstration)", "address": "Tower A, Business Bay, Pune 411014", "cin": "U65999MH2026PLC000000 (fictional)",
          "grievance_officer": "Grievance Redressal Officer, grievance@nirnay.example, 1800-000-0000",
          "nodal_officer": "Principal Nodal Officer, nodal@nirnay.example", "benchmark": "NIRNAY Prime Lending Rate (PLR)", "plr": Decimal("12.00")}
PENAL_CHARGE = 750_00          # per missed EMI, flat; not capitalised, not added to the rate
BOUNCE_CHARGE = 500_00
COOLING_OFF_DAYS = 3
VALIDITY_DAYS = 30
STAGES = (45, 60, 75, 90, 100)  # construction-linked plan milestones (%)


def _q(x: Decimal) -> int:
    return int(x.to_integral_value(ROUND_HALF_UP))


def schedule(amount: int, rate_pa: Decimal, months: int, instalment: int, first_due: date) -> list[dict[str, Any]]:
    """Amortisation: O(n). The last instalment absorbs rounding so the balance ends at exactly zero."""
    r = rate_pa / Decimal(1200)
    bal = amount
    out = []
    for k in range(1, months + 1):
        interest = _q(Decimal(bal) * r)
        pay = instalment if k < months else bal + interest
        principal = pay - interest
        bal -= principal
        due = _add_months(first_due, k - 1)
        out.append({"no": k, "due": due.isoformat(), "opening": bal + principal, "emi": pay, "interest": interest, "principal": principal, "closing": bal})
    return out


def _add_months(d: date, n: int) -> date:
    y, m = divmod(d.month - 1 + n, 12)
    year, month = d.year + y, m + 1
    day = min(d.day, [31, 29 if year % 4 == 0 and (year % 100 or year % 400 == 0) else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][month - 1])
    return date(year, month, day)


def first_due_date(today: date, emi_day: int | None) -> date:
    day = emi_day or 5
    nxt = _add_months(today.replace(day=1), 1)
    return nxt.replace(day=min(day, 28))


def tranches(amount: int, stage_pct: int | None, occupancy: str | None) -> list[dict[str, Any]]:
    """Construction-linked plan: cumulative disbursal never exceeds sanction × construction stage."""
    if occupancy != "UNDER_CONSTRUCTION":
        return [{"no": 1, "stage_pct": 100, "cumulative_pct": 100, "amount": amount, "condition": "On registration of the sale deed and creation of mortgage"}]
    now = max(0, min(100, stage_pct or 0))
    stops = [now] + [s for s in STAGES if s > now]
    out, prev = [], 0
    for i, s in enumerate(stops, 1):
        cum = _q(Decimal(amount) * s / 100)
        out.append({"no": i, "stage_pct": s, "cumulative_pct": s, "amount": cum - prev,
                    "condition": "Now: on agreement registration and architect certificate of current stage" if i == 1 else f"On architect certificate of {s}% completion"})
        prev = cum
    return out


def build(ctx: dict[str, Any], issued_on: date) -> dict[str, Any]:
    """ctx: case_no, borrowers, property, terms (accepted offer), conditions, authority, emi_day, stage_pct, occupancy."""
    t = ctx["terms"]
    amount, months, rate = int(t["amount"]), int(t["tenure_months"]), Decimal(str(t["rate_pa"]))
    instalment = int(t["emi"])
    sched = schedule(amount, rate, months, instalment, first_due_date(issued_on, ctx.get("emi_day")))
    total_interest = sum(x["interest"] for x in sched)
    fee, gst = OE.fees(amount)
    net = amount - fee - gst
    apr = OE.apr(net, instalment, months)
    spread = rate - LENDER["plr"]
    kfs = {
        "part_a": {
            "loan_amount": amount, "disbursal": tranches(amount, ctx.get("stage_pct"), ctx.get("occupancy")),
            "tenure_months": months, "instalment_type": "Equated monthly instalment (EMI)", "instalments": months, "emi": instalment,
            "first_due_date": sched[0]["due"], "interest": {"type": "Floating", "benchmark": LENDER["benchmark"], "benchmark_rate": str(LENDER["plr"]),
                                                            "spread": str(spread), "effective_rate": str(rate), "reset": "Quarterly, when the benchmark changes"},
            "fees_to_lender": [{"item": "Processing fee", "amount": fee, "timing": "Deducted from the first disbursal"},
                               {"item": "GST on processing fee (18%)", "amount": gst, "timing": "Deducted from the first disbursal"}],
            "third_party_charges": [{"item": "Stamp duty and registration of the mortgage", "amount": None, "timing": "At actuals, paid to the State Government"}],
            "net_disbursed": net, "total_interest": total_interest, "total_payable": total_interest + amount + fee + gst, "apr": str(apr),
            "contingent_charges": [{"item": "Penal charge for a missed EMI", "amount": PENAL_CHARGE, "note": "Flat; not added to the interest rate and not capitalised"},
                                   {"item": "Cheque / NACH bounce", "amount": BOUNCE_CHARGE, "note": "Per instance"},
                                   {"item": "Foreclosure / prepayment", "amount": 0, "note": "Nil for floating-rate home loans to individuals"}],
        },
        "part_b": {
            "recovery_agents": "Recovery agents may be engaged only as per RBI guidelines; their details will be shared before any contact.",
            "grievance": LENDER["grievance_officer"], "nodal_officer": LENDER["nodal_officer"],
            "transfer": "The loan may be transferred or securitised; your terms will not change.",
            "cooling_off": f"You may exit the loan within {COOLING_OFF_DAYS} days of signing without any penalty.",
            "lender": {k: LENDER[k] for k in ("name", "address", "cin")},
        },
        "annex_b_apr": {"net_disbursed": net, "emi": instalment, "instalments": months, "apr": str(apr),
                        "method": "APR is the annualised internal rate of return of the net amount disbursed against the EMIs."},
        "annex_c_schedule": sched,
    }
    letter = {
        "case_no": ctx["case_no"], "issued_on": issued_on.isoformat(), "valid_until": (issued_on + timedelta(days=VALIDITY_DAYS)).isoformat(),
        "borrowers": ctx["borrowers"], "property": ctx["property"], "amount": amount, "tenure_months": months, "rate_pa": str(rate), "emi": instalment,
        "security": "Equitable / registered mortgage of the property, and an assignment of the builder's allotment until registration",
        "conditions_precedent": ctx.get("conditions") or [],
        "mitc": [
            "Interest is floating, linked to the lender's PLR, and reset quarterly. When the rate changes we will tell you, and you may choose to change the EMI, the tenure, or both, switch to a fixed rate (where offered), or prepay.",
            "There are no foreclosure or prepayment charges on this loan.",
            "Penal charges for late payment are flat amounts shown in the Key Facts Statement; they are not added to the interest rate.",
            "Disbursal is linked to construction progress as shown in the disbursal plan.",
            "Insurance of the property against fire and natural calamities is required; life cover is optional and can be bought from any insurer.",
            "Original title documents will be returned within 30 days of full repayment.",
        ],
        "authority": ctx.get("authority"), "policy_version": POLICY_VERSION,
    }
    return {"kfs": kfs, "letter": letter}


def rupees(paise: int | None) -> str:
    if paise is None:
        return "at actuals"
    s = f"{paise / 100:,.2f}"
    whole, frac = s.split(".")
    digits = whole.replace(",", "")
    head, tail = digits[:-3], digits[-3:]
    parts = []
    while len(head) > 2:
        parts.insert(0, head[-2:])
        head = head[:-2]
    grouped = ",".join(([head] if head else []) + parts + [tail]) if len(digits) > 3 else digits
    return f"₹{grouped}.{frac}"


def pdf(doc: dict[str, Any]) -> bytes:
    """Render the KFS and sanction letter. Deterministic bytes for a given document."""
    k, s = doc["kfs"], doc["letter"]
    a = k["part_a"]
    p = Pdf(f"Sanction {s['case_no']}")
    p.text(LENDER["name"], 14, "F2")
    p.text(LENDER["address"], 8.5)
    p.heading("Key Facts Statement")
    p.kv([("Loan amount", rupees(a["loan_amount"])), ("Tenure", f"{a['tenure_months']} months"), ("Instalment", f"{a['instalment_type']}, {a['instalments']} instalments"),
          ("EMI", rupees(a["emi"])), ("First EMI due", a["first_due_date"]),
          ("Interest", f"{a['interest']['type']}: {a['interest']['benchmark']} {a['interest']['benchmark_rate']}% {'+' if Decimal(a['interest']['spread']) >= 0 else '-'} "
                       f"{abs(Decimal(a['interest']['spread']))}% = {a['interest']['effective_rate']}% p.a.; reset {a['interest']['reset'].lower()}"),
          *[(f["item"], f"{rupees(f['amount'])} ({f['timing'].lower()})") for f in a["fees_to_lender"]],
          *[(f["item"], f"{rupees(f['amount'])} ({f['timing'].lower()})") for f in a["third_party_charges"]],
          ("Net disbursed amount", rupees(a["net_disbursed"])), ("Total interest", rupees(a["total_interest"])),
          ("Total amount payable", rupees(a["total_payable"])), ("Annual percentage rate (APR)", f"{a['apr']}%"),
          *[(c["item"], f"{rupees(c['amount'])} - {c['note']}") for c in a["contingent_charges"]]])
    p.heading("Disbursal plan", 11)
    p.table(["Tranche", "Stage", "Amount", "Condition"], [[str(t["no"]), f"{t['stage_pct']}%", rupees(t["amount"]), t["condition"]] for t in a["disbursal"]], [8, 7, 18, 60])
    p.heading("Other information", 11)
    b = k["part_b"]
    p.kv([("Recovery agents", b["recovery_agents"]), ("Grievance redressal", b["grievance"]), ("Nodal officer", b["nodal_officer"]),
          ("Transfer of the loan", b["transfer"]), ("Cooling-off period", b["cooling_off"])])
    p.heading("Sanction letter")
    p.text(f"Case {s['case_no']} - issued {s['issued_on']} - valid until {s['valid_until']}", 9.5)
    p.text("To: " + ", ".join(x["name"] for x in s["borrowers"]), 9.5)
    p.space(4)
    p.text(f"We are pleased to sanction a home loan of {rupees(s['amount'])} for {s['tenure_months']} months at {s['rate_pa']}% p.a. (floating), "
           f"repayable in EMIs of {rupees(s['emi'])}, against {s['property']}.", 10)
    p.kv([("Security", s["security"])])
    if s["conditions_precedent"]:
        p.heading("Conditions before disbursal", 11)
        for c in s["conditions_precedent"]:
            p.text("- " + c, 9.5)
    p.heading("Most important terms and conditions", 11)
    for i, m in enumerate(s["mitc"], 1):
        p.text(f"{i}. {m}", 9.5)
    p.heading("Repayment schedule (Annex C)", 11)
    p.table(["No", "Due", "Opening", "EMI", "Interest", "Principal", "Closing"],
            [[str(r["no"]), r["due"], rupees(r["opening"]), rupees(r["emi"]), rupees(r["interest"]), rupees(r["principal"]), rupees(r["closing"])]
             for r in k["annex_c_schedule"]], [5, 12, 17, 13, 13, 14, 17])
    return p.bytes()
