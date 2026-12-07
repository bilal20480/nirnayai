# Feature 4 — Data Connectors (Account Aggregator, Credit Bureau, GST, Income Tax): Research and Design

Status: **built and tested** (see §6).
Feature 4 brings **verified source data** into the case. It replaces typed-in income and
"trust me" statements with data fetched from the source, with the customer's consent. Feature 5
(income and eligibility) computes on top of it.

---

## 1. What this feature does

| # | Capability |
|---|---|
| 4.1 | **Account Aggregator (AA) consent journey**: create a consent request (purpose, FI types, date range, data life), the customer approves in the AA app (simulated screen here), we receive a signed notification, then request and fetch data. |
| 4.2 | **End-to-end encrypted FI data**: ephemeral X25519 key agreement per fetch (Curve25519 ECDH, AES-GCM, as used across the AA ecosystem). The AA never sees plaintext. |
| 4.3 | **Deposit-account parsing** (ReBIT `deposit` schema: Profile, Summary, Transactions with `txnId`, `type` CREDIT/DEBIT, `mode`, `amount`, `currentBalance`, `valueDate`, `narration`) into a **unified ledger** shared with Feature 2's uploaded statements. |
| 4.4 | **Credit bureau pull** (CIBIL-style report: score 300–900, tradelines with 36-month DPD grid, ownership, enquiries), normalised into tradelines plus derived features. |
| 4.5 | **GST returns** through a GSP with OTP consent: GSTR-3B monthly summary and GSTR-1 outward supplies, turnover trend, filing delays, 1-vs-3B gap. |
| 4.6 | **Income tax records** (AIS / Form 26AS through taxpayer consent): TDS by deductor and year, which confirms employer and salary. |
| 4.7 | **Consent ledger** per source (status, purpose, range, data life, revocation) and **automatic deletion** when the data life or legal retention ends. |
| 4.8 | **Staff "Data" view**: accounts, monthly credit/debit totals, bureau summary, GST trend and tax credits, with per-item provenance. |

---

## 2. Rules and standards that shape the design

| Source | Requirement | Design response |
|---|---|---|
| ReBIT AA consent artefact | Fields: `consentStart/Expiry`, `consentMode` (STORE/VIEW/QUERY), `fetchType` (ONETIME/PERIODIC), `consentTypes` (PROFILE/SUMMARY/TRANSACTIONS), `fiTypes`, `Purpose{code}`, `FIDataRange{from,to}` (to ≤ today), `DataLife{unit,value}`, `Frequency`. | We build the artefact exactly with these fields. Underwriting uses **ONETIME, STORE, 12 months of DEPOSIT data, DataLife 6 MONTH**. The purpose code is configurable. Sources disagree on 101/104/105 meanings, so this must be confirmed against `api.rebit.org.in/purpose` and Sahamati templates before go-live. |
| Sahamati / AA encryption | Per fetch, the FIU and FIP each make an ephemeral Curve25519 key pair + 32-byte nonce. Shared secret via ECDH; session key derived from the secret and XOR of the nonces; AES-GCM. AA is data-blind. | Implemented with `cryptography` (X25519 + HKDF-SHA256 + AES-256-GCM): salt = first 20 bytes and IV = last 12 bytes of `nonceFIU ⊕ nonceFIP` (the widely used Rahasya convention). Private keys live only in memory for the session. |
| ReBIT deposit schema | Transaction attributes `txnId`, `type`, `mode`, `amount`, `currentBalance`, `transactionTimestamp`, `valueDate`, `narration`, `reference`. | Parsed 1:1. Dedupe key `(account, txnId)`. Amounts stored as integer paise. |
| RBI Credit Information Reporting Directions 2025 + CIC Directions (Nov 2025) | CICs alert the customer on every CIR access. Credit information received may be stored **≤ 6 months** or until consent is withdrawn, whichever is earlier. | Bureau pull only with the `BUREAU_PULL` consent (Feature 1). The report is stored encrypted with `retain_until = pull + 6 months`, purged by the housekeeping job, and deleted early if consent is withdrawn. |
| GST data access | The taxpayer enables API access on the GST portal, then gives OTP-based consent per session via a GSP. GSTR-1, 2A/2B, 3B; from July 2025, 3B liability is locked to GSTR-1. | GSP adapter interface with an OTP step; simulator returns 24 months. Analysis treats pre-July-2025 1-vs-3B gaps as informational. |
| DPDP | Purpose limitation; separate consent per purpose. | Two new optional consent purposes: `GST_RETURNS`, `INCOME_TAX_RECORDS` (notice text in the Feature 1 policy file, version bumped). |

---

## 3. Efficiency research: choices and costs

### 3.1 One ledger for every bank source, with dedupe in the database
- Feature 2 parses uploaded statements; Feature 4 fetches AA data. Both write to **`fin_accounts` + `fin_transactions`**.
- Without dedupe, a customer who uploads a statement and also shares the same account via AA would have salary counted twice.
- Each transaction gets `txn_key`: the AA `txnId` when present, else `SHA-256(date|amount|direction|balance|normalised narration)`. A **unique index on (account_id, txn_key)** makes ingestion idempotent: insert-or-ignore, **O(log n)** per row, no pre-scan.
- Account identity across sources is `HMAC(account number)` (blind index), the same pattern as PAN. Uploaded and AA copies of one account merge without storing the number in clear.

### 3.2 Asynchronous, event-driven AA flow (no polling loops)
- Consent approval and FI readiness arrive as **signed notifications** (`/aa/notifications`, HMAC-SHA256 over the body with a shared secret, constant-time compare).
- Each notification queues a **job** (reusing the Feature 2 lease queue), which performs FI request → fetch → decrypt → parse → store. The web request returns immediately, so the UI never waits on the AA network. Polling uses ETag/304 as in Feature 2.

### 3.3 Monthly aggregates in one pass
- Feature 5 needs monthly credit/debit totals, salary-like credits, EMI-like debits and bounce counts.
- These are computed with **one `GROUP BY (account, month)` query** over an index on `(account_id, txn_date)`: O(t) for t transactions, done in SQL instead of Python.
- Results are cached in `fin_monthly` and refreshed only for accounts that received new rows (dirty flag), so repeat views cost O(months).

### 3.4 Credit bureau
- **Reuse window:** one pull per applicant per 30 days. Repeat requests read the stored report. Every hard enquiry shows on the customer's report and can lower the score, so this also protects the customer and saves the per-pull fee. Lookup by `(applicant, bureau, pulled_at)`: O(log n).
- **DPD grid parsing:** the 36-month string (3 chars per month: `000`, `030`, `XXX`, `STD`, `SUB`, `DBT`, `LSS`) is parsed once on ingest: O(36) per tradeline.
- **Derived features**, stored on the report: max DPD in the last 12 and 24 months, accounts 30+/60+/90+, write-offs/settlements, number of live loans, total EMI, unsecured share, enquiries in the last 3 and 6 months, credit card utilisation, oldest account age. All in one pass over the tradelines: O(a·36).
- Raw report XML/JSON is stored **encrypted** in the blob store; only the normalised, needed fields live in tables.

### 3.5 GST and tax
- 24 monthly GSTR-3B rows per GSTIN, so trends (12-month turnover, growth, volatility, filing delay days, 1-vs-3B gap) are O(24).
- **Bank-vs-GST cross-check** (Feature 5 uses it): 12-month GST turnover vs bank credits from the ledger, two aggregates already computed.
- Tax: AIS/26AS TDS rows per deductor per year confirm the employer name (fuzzy match from Feature 2) and annual salary.

### 3.6 Security
- AA keys are ephemeral, held in memory only, and never logged.
- FI payloads are decrypted in memory and only normalised rows are stored; the raw encrypted payload is kept in the blob store for audit until the DataLife ends.
- Notification HMAC secret comes from settings. Replayed notifications are rejected: the notification id is unique (insert-or-ignore).

### 3.7 Data model
| Table | Purpose | Key index |
|---|---|---|
| `data_consents` | One per consent request: source (AA/BUREAU/GST/ITR), handle, status, purpose, artefact JSON, data_from/to, data_life_until, approved/revoked timestamps | (applicant_id, source, created_at); UNIQUE(handle) |
| `aa_notifications` | Notification id, consent handle, type, received_at (replay protection) | PK(notification_id) |
| `fin_accounts` | applicant, source(s), bank/FIP, masked number, `account_hmac`, type, IFSC, holder name, summary JSON, retain_until | UNIQUE(applicant_id, account_hmac) |
| `fin_transactions` | account, txn_date, amount_paise, direction, balance_paise, mode, narration, reference, `txn_key`, source | UNIQUE(account_id, txn_key); (account_id, txn_date) |
| `credit_reports` | applicant, bureau, score, pulled_at, retain_until, blob sha, features JSON | (applicant_id, bureau, pulled_at) |
| `tradelines` | report, lender, type, ownership, sanctioned, outstanding, emi, opened/closed, dpd grid, max_dpd_12m/24m, status flags | (report_id) |
| `bureau_enquiries` | report, date, member, purpose, amount | (report_id) |
| `gst_returns` | applicant, gstin, period, form, taxable turnover, tax paid, filed_on, due_on | UNIQUE(gstin, period, form) |
| `tax_credits` | applicant, assessment year, deductor TAN/name, amount paid, TDS, section | (applicant_id, ay) |

---

## 4. API

| Method | Path | Purpose |
|---|---|---|
| POST | `/applicants/{aid}/aa/consents` | Create an AA consent request → returns the redirect URL to the AA (simulated AA screen) |
| POST | `/aa/notifications` | AA → FIU signed notification (consent status, FI ready) |
| GET | `/applications/{id}/data` | Everything fetched for the case: consents, accounts, monthly aggregates, bureau summary, GST, tax |
| POST | `/applicants/{aid}/bureau/pull` | Credit bureau pull (needs `BUREAU_PULL` consent; reuses a report < 30 days old) |
| POST | `/applicants/{aid}/gst/otp` · `/gst/verify` | GSP OTP consent and fetch |
| POST | `/applicants/{aid}/tax/otp` · `/tax/verify` | Income-tax AIS/26AS consent and fetch |
| POST | `/data-consents/{id}/revoke` | Revoke a consent → stops use and schedules deletion |
| GET/POST | `/sim/aa/{handle}` | **Simulated AA app** (dev only): shows the request and linked accounts, approve or reject |

---

## 5. Tests (planned)
| Area | Tests |
|---|---|
| Crypto | FIU ↔ simulated FIP ECDH round trip; tampered ciphertext fails; different nonces give different keys |
| AA | Consent artefact fields and range validation (to ≤ today); notification signature required; replayed notification ignored; approve → job → fetch → ledger; reject leaves no data; revoke deletes data |
| Ledger | Same statement via upload and AA → no duplicate transactions; monthly aggregates match a brute-force sum |
| Bureau | Consent required; 30-day reuse (no second pull); DPD parsing incl. XXX/STD/SUB/LSS; derived features; retention 6 months + purge |
| GST / Tax | OTP flows; turnover trend, filing delay, 1-vs-3B gap; TDS employer match |
| Performance | 1 lakh transactions: idempotent re-ingest stays O(log n) per row; monthly aggregation time |

---

## Sources
- AA consent flow and artefact: https://docs.setu.co/data/account-aggregator/api-integration/consent-flow · https://www.onemoney.in/docs/api/sdk_consent.html · https://www.omsaa.com/docs · https://sahamati.org.in/wp-content/uploads/2024/12/Pragati-20241219-Fair-Use-in-the-AA-Ecosystem.pdf
- AA encryption: https://docs.setu.co/data/account-aggregator/v1/encryption · https://www.perfios-aa.in/index.php/ecdh-encryption/ · https://www.onemoney.in/docs/api/securitydataintransit.html · https://github.com/Sahamati/fiu-data-governance
- ReBIT deposit schema: https://specifications.rebit.org.in/api_schema/account_aggregator/documentation/deposit.html
- Credit reports: https://www.thewealthwisher.com/wp-content/uploads/docs/CIBIL_CIR.pdf · https://www.iifl.com/blogs/credit-score/how-to-read-cibil-report
- RBI credit information directions: https://www.lexology.com/library/detail.aspx?g=c23043f2-7e33-4f94-938e-55726f4cd60b · https://www.outlookmoney.com/banking/cics-to-alert-customers-via-sms-or-email-on-credit-report-usage-rbi-issues-master-directions · https://in.fintaxblog.com/rbi-credit-information-companies-cic-directions-2025/
- GST for lenders: https://irisgst.com/10-tips-and-tricks-to-jump-start-using-gst-data-for-lending/ · https://dev.to/befisc/gstr-1-vs-3b-reconciliation-what-the-gap-tells-a-lender-1lck · https://precisa.in/blog/gstr-analysis-lenders-guide-2026/


---

## 6. As built (December 2026)

**Code:** `backend/app/connectors/` contains:

| Module | Purpose |
|---|---|
| aa_crypto | X25519 + HKDF + AES-GCM |
| models | Database tables |
| sim | FIP / bureau / GSP / AIS simulators from the fictional registry |
| ledger | Unified ledger, idempotent ingest, monthly aggregates, ReBIT parser |
| bureau | DPD codes, derived features |
| service, router | Logic and API |

Also: frontend `DataPanel.tsx` and `pages/AaSimulator.tsx`; migration `bd3ba9bf3ad3`.

**Changes from the plan, and why**

| Plan | Built | Why |
|---|---|---|
| Ledger key = AA `txnId`, else a content hash | **Content hash for every source** (date, direction, amount, balance); `txnId` kept as the reference | An uploaded PDF has no `txnId`. The same transaction must get the same key from both sources, or income is double-counted. A test proves zero duplicates when AA and upload overlap. |
| Insert-or-ignore per row | **One prepared `INSERT … ON CONFLICT DO NOTHING` executed for all rows** | Measured 18 s → **3.5 s** for 1 lakh rows; re-ingesting the same rows takes 2.5 s and inserts nothing. |
| Simulated balances from the requested start date | Balances generated over a fixed 24-month history, then filtered | Testing showed different ranges gave the same transaction different balances. A real bank's running balance does not depend on the query range. |
| Startup schema via `create_all` | **Alembic `upgrade head` at dev/prod startup** (`app/core/schema.py`); tests still use `create_all` | Adding a column to `jobs` broke the existing dev database. Migrations now upgrade databases in place; a legacy database is stamped once. |
| Job queue for documents only | Generic jobs (`kind` + `payload`, nullable `document_id`) with handlers per kind | The AA fetch runs in the same worker with the same leases and retries. |
| — | Two new optional consent purposes: `GST_RETURNS`, `INCOME_TAX_RECORDS` (notice text added; existing texts unchanged so the notice version stays `2026-12-v1`) | Separate consent per purpose (DPDP). |

**Measured (1 lakh transactions in one account):**
- First ingest 3.5 s.
- Duplicate re-ingest 2.5 s.
- Monthly aggregation 0.75 s across 24 months. A real account has a few thousand rows a year, so this is milliseconds in practice.

**Tests: 22 connector tests + 1 load test.** They cover:
- ECDH round trip, tamper and third-party decryption fail.
- Consent gates.
- Full AA flow into the ledger (salary and EMI recognised every month); rejected consent leaves no data.
- HMAC signature required; notification replay ignored.
- AA + upload overlap gives zero duplicates; uploaded statement joins the ledger via the outbox.
- Aggregates equal a brute-force sum; revocation deletes data.
- Bureau features (score 782, DPD 30 within 24 months, card use 15 %, 1 enquiry) and 30-day reuse with no second pull; bad-history persona (90 DPD, write-off, 3 enquiries, 96 % card use).
- Consent withdrawal; 183-day retention and purge; DPD code mapping.
- Tax credits by OTP; GST for a business owner (24 months, 2 late filings, max delay 18 days, 1-vs-3B gap); no-GSTIN case.

**Verified in the browser:**
1. Borrower: Connect bank via AA → simulated AA screen (period, data life, masked account) → Approve.
2. The worker fetched and decrypted 86 transactions.
3. Tax records by OTP.
4. Underwriter: monthly table (₹1,50,000 salary and ₹12,000 EMI every month), credit report 782 with tradelines and DPD grid, AIS tax credits.

**Not real yet:** AA (FIU registration + AA partner), bureau (CIC membership), GSP and AIS access are simulators. The purpose code (`NIRNAY_AA_PURPOSE_CODE`, default 105) must be confirmed against ReBIT/Sahamati.
