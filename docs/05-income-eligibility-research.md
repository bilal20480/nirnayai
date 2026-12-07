# Feature 5 — Income Assessment and Eligibility: Research and Design

Status: **built, tested and verified** — see "As built" at the end.
Feature 1 gave an **indicative** pre-check from declared numbers. Feature 5 computes the
**assessed** eligibility from **verified** sources:
- the bank ledger, bureau and tax data from Feature 4;
- documents from Feature 2;
- identity from Feature 3.

Every figure carries its source and formula.

---

## 1. What this feature does

| # | Capability |
|---|---|
| 5.1 | **Salaried income** from salary credits in the bank ledger (median of the last 6 months), corroborated by salary slips (Feature 2), AIS/26AS annual pay (Feature 4) and the declared figure. Variable pay above the median is counted at 50 %. |
| 5.2 | **Self-employed income** under three lender programmes: **ITR income** (average of the last 2 years; a lower latest year is used alone), **GST surrogate** (12-month GSTR-3B turnover × policy margin) and **banking surrogate** (Average Bank Balance on the 5th/15th/25th of each month; eligible EMI = ABB ÷ 1.5). The best permitted programme is used, with programme caps. |
| 5.3 | **Obligations** from the credit bureau (live EMIs; credit cards at 5 % of outstanding), plus declared loans not in the bureau, cross-checked against EMI-like bank debits. |
| 5.4 | **Behaviour flags**: cheque/ACH bounces (last 6 months), salary gaps, income volatility, declared-vs-verified gaps, bureau DPD (handed to Feature 7). |
| 5.5 | **Household eligibility**: earning co-applicants are added; FOIR band by income; tenure capped by age at maturity; LTV cap by RBI tier (property value now; Feature 6 replaces it with the valuation); loan-to-income multiple cap; product limits. |
| 5.6 | **Result**: assessed income per applicant with confidence, eligible EMI, **maximum eligible loan** and the binding constraint ("limited by LTV", "limited by FOIR"…), plus instant **what-if** for tenure and amount. |
| 5.7 | **Versioned snapshots**: each assessment stores its inputs hash and policy version. It is recomputed only when an input changes, **automatically** on data events (statement fetched, bureau pulled, document verified). |

---

## 2. Policy basis (all values are configuration, versioned in `eligibility/policy.py`)

| Item | Value used | Basis |
|---|---|---|
| FOIR bands on net household income | ≤ ₹50k: 50 % · ≤ ₹1 L: 55 % · > ₹1 L: 65 % | Same bands as Feature 1. Published lender practice ranges 40–70 % by income (sources below). |
| Variable pay | 50 % of the average above the base salary | Lenders take 50–75 % of variable income. |
| Self-employed ITR | Average of last 2 years; if the latest year is lower, the latest year alone | Common practice ("if income fell, use the lower figure"). |
| GST surrogate margin | 8 % of 12-month taxable turnover (trading default; configurable by industry) | Surrogate programmes size on GST turnover. |
| Banking surrogate | ABB on the 5th/15th/25th; eligible EMI = ABB ÷ 1.5 | ABB-to-EMI norms in published surrogate policies (0.5–1.5×). |
| Loan-to-income cap | 60 × assessed monthly income | Published 48–60× multiple caps. |
| Credit card obligation | 5 % of outstanding | Same as Feature 1. |
| Self-employed haircut | FOIR band − 5 points | Self-employed typically get 10–20 % lower eligibility. |
| LTV / tenure / product limits | Feature 1 policy (RBI LTV tiers) | |

These are **lender policy assumptions** for the demo, labelled as such. Feature 9 (rules engine) will manage them as versioned rules.

---

## 3. Efficiency research: choices and costs

### 3.1 Work from aggregates, not raw transactions
- Monthly credits/debits and salary/EMI classification already come from Feature 4's single GROUP BY. Salary median and volatility over 6–12 months are **O(months)**, not O(transactions).
- **ABB** needs balances on 3 days × 12 months. Each is "last balance on or before day D", one indexed seek on `(account_id, txn_date)`: **36 × O(log n)** per account instead of a scan.

### 3.2 Compute once per input change (content-addressed snapshots)
- The inputs (declared fields, ledger aggregates, bureau features, tax/GST facts, property value, policy version) are serialised canonically and hashed (SHA-256).
- If the latest snapshot has the same hash, it is returned as is: **O(1)**. Otherwise the pure calculation runs (milliseconds) and a new snapshot is appended. History stays auditable for the Decision Passport (Feature 12).

### 3.3 Event-driven recompute with coalescing
- Data events (`data.aa_fetched`, `data.bureau_pulled`, `data.gst_fetched`, `data.tax_fetched`, `document.processed`, `kyc.*`) enqueue an `eligibility_recompute` job keyed by application.
- A burst of 10 events within a second costs **one** recompute: the job is skipped if a newer one is queued, and the hash check skips unchanged inputs.

### 3.4 Pure, closed-form maths
- EMI and its inverse are closed-form with Decimal (from Feature 1): O(1).
- What-if for any tenure or amount is a pure function call, so the UI slider calls a GET endpoint that returns in milliseconds without writing anything.

### 3.5 Storage
| Table | Purpose |
|---|---|
| `eligibility_assessments` | Application, inputs hash, policy version, result JSON (per-applicant income with sources, obligations, flags, constraints, max loan), created_at, trigger. Index `(application_id, created_at)`. |

---

## 4. API
| Method | Path | Purpose |
|---|---|---|
| GET | `/applications/{id}/eligibility` | Latest assessment (computes if inputs changed). Borrowers see the summary; staff see the full breakdown. |
| GET | `/applications/{id}/eligibility/what-if?tenure_months=&amount=` | Instant recalculation, nothing stored |
| GET | `/applications/{id}/eligibility/history` | Staff: all snapshots with triggers |

## 5. Tests (planned)
- Salaried: median salary ignores a one-off bonus; variable pay at 50 %; slip / AIS / declared corroboration; income shortfall flag.
- Self-employed: ITR averaging rules; GST surrogate; ABB computation equals brute force; best programme chosen; caps.
- Obligations from bureau (cards at 5 %); declared loans not in bureau added; bounce flags.
- Co-applicant clubbing; non-earning excluded.
- Binding constraint correctly named (FOIR vs LTV vs multiple vs product cap); tenure capped by age.
- Snapshot reuse when nothing changed; new snapshot after a data event; coalesced jobs.
- What-if matches the full calculation.

---

## Sources
- FOIR and eligibility practice: https://eligibilitytools.in/guides/home-loan-eligibility-india/ · https://ravishankarjha.com/how-banks-calculate-home-loan-eligibility-complete-breakdown-india-2026/
- Self-employed income: https://drawmagic.in/blog/1180-home-loan-eligibility-self-employed · https://www.dealplexus.com/blog/home-loan-self-employed · https://www.bajajfinserv.in/how-much-itr-required-for-home-loan
- Surrogate programmes (ABB, GST): https://www.rbl.bank.in/business-banking/business/partnering-your-growth/current-accounts/business-loans · https://www.ashvfinance.com/products/business-loan-gst-surrogate/ · https://www.scribd.com/document/894225317/UBL-and-UBL-One-Pager-19052025

---

## As built

**Code:** `backend/app/eligibility/`
- `policy.py`: every number in §2, versioned (`eligibility-2026.12.2`).
- `engine.py`: the pure calculation. No I/O; each figure carries a `basis` string.
- `service.py`: fact gathering, snapshots, event handling.
- `router.py`: the three endpoints in §4.
- UI: `frontend/src/components/EligibilityCard.tsx`, shown on the case page.

**How the facts are gathered** (`service._facts`, one pass per applicant):

| Fact | Source |
|---|---|
| Salary credits, bounces | Feature 4 monthly ledger aggregate. Only **complete** months count (the current month is excluded); the last 6 are used. |
| ABB | Balances on the 5th/15th/25th of the last 12 complete months. One ordered fetch per account, then `bisect` for each date: O(t + 36·log t). A test checks it against a brute-force scan on ~140 random transactions. |
| Salary slips / ITR | `net_pay` and `gross_total_income` + `assessment_year` from Feature 2 documents that are VERIFIED or NEEDS_REVIEW. |
| Obligations | Latest bureau report: EMIs, cards at 5 %, live lenders. Declared loans from a lender already in the bureau are not counted twice. |
| AIS | Section 192 salary for the latest assessment year. |
| GST | Last 12 GSTR-3B periods. |

**Design changes made during the build:**

| Planned | Built | Why |
|---|---|---|
| A queued `eligibility_recompute` job per event | **In-process coalescing**: subscribers mark the application dirty; `Relay.after_batch` runs one recompute per application per outbox batch | Simpler and needs no new table. A batch with an AA fetch and a bureau pull gives exactly one new snapshot (tested). The hash check still skips unchanged inputs. |
| Trigger = event topic | Trigger also records **why** an on-demand read recomputed: `policy.changed` or `inputs.changed` | Found in browser testing: a recompute after a policy bump was labelled "first assessment". The Decision Passport needs the true reason. |
| Basis text with Western digit grouping | `engine.rs()` formats ₹ with Indian grouping (₹1,50,000) | Underwriters read lakh/crore. |
| — | The 60× income multiple applies only when there is an assessed income; under the banking-ABB programme alone it does not | ABB sizes the EMI directly, so a 0 × 60 cap would wrongly block every ABB case. |

**Privacy:**
- Borrowers see only the outcome, amounts, EMI, tenure and the binding limit in words.
- Per-applicant sources, flags, obligations, constraint values, the inputs hash and history are staff-only (tested).
- History is 403 for borrowers. Another borrower gets 404.

**Measured:**
- Dev case: `GET /eligibility` takes about 12 ms, including fact gathering and the hash check. What-if also takes about 12 ms.
- Test: repeat assessment with unchanged inputs is under 50 ms.

**Tests: 30**, in `tests/test_eligibility.py`. They cover:
- Salaried:
  - The median ignores a one-off bonus; variable pay is counted at 50 %.
  - The declared figure caps the verified one.
  - Slips that agree give HIGH confidence; slips that disagree give MEDIUM.
  - SALARY_GAP and INCOME_SHORTFALL flags.
  - Fallbacks: slips, then declared (LOW).
  - A not-earning applicant contributes nothing.
  - Bounces are flagged.
- Self-employed:
  - ITR: two-year average; a lower latest year is used alone.
  - GST beats ITR when it is higher.
  - ABB sets the EMI capacity.
  - The 5-point FOIR haircut applies.
- Obligations: bureau plus cards; a declared loan already in the bureau is skipped; loans with ≤ 6 months left are ignored; a declared card counts only when there is no bureau report.
- Household: co-applicant income is clubbed.
- Binding constraint: LTV, FOIR (with exact EMI inverse maths) and income multiple; tenure capped by age; not-eligible cases.
- ABB bisect equals brute force.
- API: borrower vs staff view; another borrower gets 404; snapshot reused; AA + bureau events give one recompute with HIGH confidence; history; what-if equals the full calculation and stores nothing; tenure validation; coalescing; recompute reasons; speed; ₹ formatting.

**Verified in the browser (case NIR-2026-000001, Rahul):**
- Underwriter:
  - "Eligible for the full amount": ₹45 L asked, ₹60 L maximum, EMI ₹39,052.
  - Income ₹1,50,000 with HIGH confidence. Bank median of 6 complete months; slips ₹1,50,000; AIS ₹1,80,000 gross; declared ₹1,50,000.
  - Obligations ₹14,250: bureau EMI ₹12,000 + 5 % of the ₹45,000 card balance. The declared HDFC auto loan is not double-counted.
  - FOIR 65 %; maximum tenure 24 yr (age 36 → 60).
  - Limits: LTV 80 % ₹60 L (binding) < 60× income ₹90 L < FOIR ₹95.9 L < product ₹10 Cr.
  - The tenure slider at 10 yr shows ₹60 L and EMI ₹55,794, and is marked as a preview.
  - History lists both snapshots.
- Borrower: the summary and slider only, with no breakdown.

**Hands over to later features:**
- Feature 6: replaces the declared property value with the valuation. The input hash changes, so a new snapshot is created automatically.
- Feature 7: takes the flags and bureau DPD.
- Feature 9: moves `policy.py` into managed rules.
- Feature 12: reads snapshots by `inputs_hash`.
- Feature 13: uses `what_if` to build counter-offers.
