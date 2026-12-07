# Feature 14 — Sanction letter, Key Facts Statement, e-signature and reports — research

Goal: turn the accepted offer (Feature 13) into the documents the law requires.

* **The Key Facts Statement (KFS)**, in RBI's standard format, with the APR and the full
  repayment schedule.
* **The sanction letter**, carrying the most important terms and conditions (MITC), the
  conditions precedent and the stage-linked disbursal plan.

The borrower signs both with a one-time code. A cooling-off period follows, during which they
can walk away without cost. Staff and compliance also get the regulatory registers and MIS
they need, as CSV or JSON.

## 1. Requirements

| Need | Source | Design consequence |
|---|---|---|
| KFS in the standard format before execution, in a language the borrower understands: APR, all fees, net disbursal, total payable, repayment schedule; no charge not in the KFS can be levied | RBI circular *Key Facts Statement for Loans & Advances*, 15 Apr 2024 (Annex A Parts 1–2, Annex B APR illustration, Annex C repayment schedule), from 1 Oct 2024 | KFS sections A (interest and fees), B (qualitative), C (schedule). Every number comes from the accepted terms, and there's a test that the schedule's total interest equals the KFS figure. |
| Penal charges, not penal interest; disclosed in the KFS; not capitalised | RBI *Fair Lending Practice – Penal Charges in Loan Accounts*, 18 Aug 2023 | A fixed penal charge for a missed EMI, disclosed, and "not added to the interest rate". |
| Floating-rate resets: tell the borrower at sanction about EMI vs tenure changes, switching to fixed, prepayment | RBI *Reset of Floating Interest Rate on EMI based Personal Loans*, 18 Aug 2023 | A sanction letter clause plus the benchmark (the lender's PLR), the spread and the reset periodicity. |
| No foreclosure or prepayment charges on floating-rate home loans to individuals | RBI / NHB directions for HFCs | Stated in the KFS. |
| Disbursal linked to construction stages; no upfront disbursal for incomplete projects | RBI circular on housing loans to incomplete projects (2013), carried into the HFC directions | A tranche plan capped at sanction × construction stage (from Feature 6). The first tranche is limited to the current stage. |
| MITC acknowledged by the borrower | NHB Fair Practices Code for HFCs | MITC in the sanction letter, covered by the signature. |
| Cooling-off (look-up) period: exit without penalty | RBI Digital Lending Directions 2025 (at least 3 days for loans of 7 days or more) | `cooling_off_until = signed_at + 3 days`; exit cancels the sanction (WITHDRAWN). |
| Electronic signature with integrity | IT Act 2000 s.3A / 10A; Evidence Act s.65B | OTP-based signature over the **SHA-256 of the exact PDF bytes and of the canonical terms**, with IP, user agent and time. Aadhaar eSign (an ESP under the IT Act Second Schedule) is the production upgrade. |
| Registers and MIS for inspection; fraud reporting fields | RBI MD-HFC returns; RBI Fraud Risk Management directions 2024 | Reports: sanction register, decision MIS (outcomes, TAT percentiles, SLA, grade mix, decline reasons), confirmed-fraud register. |

## 2. Documents

### 2.1 Repayment schedule (Annex C)

For each month k: interest_k = round(balance × r), principal_k = EMI − interest_k, then the
balance falls. The **last instalment** absorbs any rounding, so the balance ends at exactly zero.

* **Cost:** O(n) time and O(n) space, with n ≤ 360 rows.
* **Precision:** done in Decimal with paise rounding, half-up.

### 2.2 KFS content

| Part | Content |
|---|---|
| A | sanctioned amount; disbursal schedule; tenure; instalment type (monthly EMI) and count; EMI; interest type (floating), benchmark, spread, effective rate, reset periodicity; fees payable to the lender (processing fee + GST); third-party charges (stamp duty and registration, payable at actuals); net disbursed amount; total interest; total amount payable; **APR**; penal charges; foreclosure charges (nil) |
| B | recovery agents; grievance redressal officer and nodal officer; transfer or securitisation; cooling-off period; lender's details |
| C | the full schedule |

The APR illustration (Annex B) is the IRR from Feature 13. The same function gives the same
number, so the KFS and the offer can never disagree.

### 2.3 PDF without dependencies

No PDF library is installed, and fetching one just for this isn't worth it. A small writer
emits PDF 1.4:

* the standard Helvetica and Courier fonts;
* text and rule operators;
* automatic page breaks;
* an xref table.

Output is O(size) and deterministic. Standard fonts have no ₹ glyph, so the PDF writes **"Rs."**,
while the HTML view keeps ₹. The **SHA-256 of the PDF bytes** is what gets signed.

## 3. Signing flow

1. **Issue:** once the offer is accepted (`offer.accepted`), the case is APPROVED, so the
   sanction package is generated: KFS + sanction letter JSON, the PDF, and their hashes.
   Validity is 30 days.
2. **Send code:** the borrower asks for a code. It's an OTP to their mobile, with purpose
   `sanction`, a 5-minute TTL and 5 attempts.
3. **Sign:** the borrower enters the code and ticks "I have read the KFS and sanction letter".
   Stored: the signature (PDF hash, terms hash, method `OTP`, the masked mobile, IP, user
   agent, time) and `cooling_off_until`. The application moves APPROVED → **SANCTIONED** through
   the state machine, and `sanction.signed` is emitted.
4. **Exit:** during cooling-off, the borrower can exit, which moves the case SANCTIONED →
   WITHDRAWN with no charges.
5. **Integrity:** re-hashing the stored PDF must match the signed hash, and the verify endpoint
   checks it.

## 4. Reports

| Report | Rows | Cost |
|---|---|---|
| Sanction register | one per sanction issued in the range: case, borrower, amount, rate, tenure, EMI, APR, authority, issued and signed dates, status | O(k) via `ix_sanction_issued` |
| Decision MIS | totals by outcome, channel and authority; approval rate; grade mix; top decline reasons; TAT (submitted → decided) median and 90th percentile; SLA met % | O(k log k) for the percentiles (sort); everything else one pass |
| Fraud register | FCU-confirmed cases: case, amount, date confirmed, reviewer, signals (the fields an FMR return needs) | O(k) |

* **Formats:** each report is available as JSON or CSV (RFC 4180, UTF-8 with a BOM so Excel
  opens ₹ correctly).
* **Access:** staff only. The date range is required for the large registers, and k is capped
  at 50,000 rows per call.

## 5. As built

* **Code** (`app/sanction/`):
  * `pdf.py`: a PDF 1.4 writer with Helvetica, Helvetica-Bold and Courier, wrapping, rules,
    key-value rows, monospaced tables, page footers, and xref and trailer.
  * `documents.py`: `schedule` (O(n), the last instalment absorbs rounding), `tranches`
    (construction-linked: 45 → 60 → 75 → 90 → 100%, or one tranche when the property is ready),
    `build` (KFS parts A and B, Annex B APR, Annex C schedule, sanction letter with MITC and
    conditions precedent) and `pdf`.
  * `models.py`: `sanction_packages` (document JSON, PDF bytes and SHA-256, the accepted terms
    hash, signature, cooling-off).
  * `service.py`, `router.py`.
* **Reports** (`app/reports/service.py`): sanction register, decision MIS, fraud register,
  CSV with a BOM, and percentile by linear interpolation (the numpy default).
* **State machine:**
  * New status **SANCTIONED**, reached by the system-only `sanction` action from APPROVED.
  * `withdraw` is now also allowed from SANCTIONED, for the cooling-off exit.
  * SANCTIONED counts as active for duplicate detection.
* **Endpoints:**

  | Endpoint | Purpose |
  |---|---|
  | `GET /applications/{id}/sanction` | the package as JSON |
  | `GET /applications/{id}/sanction/pdf` | the PDF |
  | `POST …/sanction/code` | send the signing OTP to the masked mobile |
  | `POST …/sanction/sign` `{code, consent}` | sign |
  | `POST …/sanction/exit` | cooling-off exit |
  | `GET …/sanction/verify` | PDF hash, accepted terms hash, signature hash |
  | `GET /dev/sanction-otp/{id}` | dev only: the last code sent |
  | `GET /reports/{name}?date_from&date_to&format=json\|csv` | reports, staff only |

* **Events:** issued on `offer.accepted` (or lazily); emits `sanction.issued`,
  `sanction.signed`, `sanction.exited`.
* **UI:**
  * `SanctionPanel`, for the borrower and staff: KFS figures with APR, charges, disbursal plan,
    letter and MITC, the schedule (collapsible), the PDF hash, Open PDF, consent, send code,
    sign, the signature banner and the cooling-off exit.
  * `/reports` page with a report picker, dates, summary tiles, table and CSV download.
  * New status label and badge.
* **Tests:** 11 new, 421 in total. They cover:
  * the schedule amortising to zero, with decreasing interest and month-end dates in leap years;
  * tranches never running ahead of construction;
  * KFS consistency: net disbursal, total interest from the schedule, total payable, APR equal
    to the offer's, PLR plus spread equal to the rate, nil foreclosure;
  * a valid PDF: every xref offset points at its object, the output is deterministic, ₹ is
    written as "Rs.", and text is escaped;
  * percentile against numpy, and CSV;
  * the flow: issue after acceptance with the accepted terms, the PDF hash, the OTP (consent,
    staff refused, wrong code), SANCTIONED, no second signature, verify;
  * cooling-off exit and its deadline, a tampered PDF refused, the reports.
  * Two expectations were updated for the new status: queue counts and the state machine.
* **Fix during build:** the dev route `/dev/otp/sanction/{id}` was shadowed by KYC's
  `/dev/otp/{purpose}/{aid}` route (Literal purposes → 422). It moved to `/dev/sanction-otp/{id}`.
* **Browser check (Rahul, NIR-2026-000001):**
  * **Issue:** the package was issued lazily from the accepted offer. The KFS read PLR 12.00%
    − 3.45% = 8.55% floating, EMI ₹39,195 from 5 Jan 2027, fees ₹10,000 + ₹1,800 GST, net
    ₹44,88,200, total interest ₹49,06,696, total payable ₹94,18,496, APR 8.59%.
  * **Total interest:** ₹1 lower than the offer screen, because the KFS sums the real schedule,
    where the last EMI absorbs rounding.
  * **Tranches:** 45/60/75/90/100%.
  * **PDF:** the bytes downloaded in the browser hash to the stored SHA-256. The browser pane
    can't display PDFs.
  * **Signing:** signed with the OTP sent to 98XXXXXX10. The case is **SANCTIONED**, the
    status history says "Sanction letter and KFS signed", and verify is valid.
  * **Reports:** decision MIS showed 1 approval (A2, credit manager, TAT 17.58 h). The
    sanction register had 1 row (APR 8.59%, SIGNED, total ₹45,00,000).
