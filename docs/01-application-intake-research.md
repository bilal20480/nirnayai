# Feature 1 — Loan Application Intake: Research and Design

Status: **built and tested** (see §13 for what changed from the plan during the build).
Project: NIRNAY AI (Hero Housing FinTech Challenge, PS-2).

---

## 1. What this feature does

Feature 1 is the front door of NIRNAY. It turns "I want a home loan" into a clean,
validated, uniquely identified **loan case** that every later feature (OCR, KYC,
eligibility, risk, decision) can work on.

**In scope**

| # | Capability |
|---|---|
| 1.1 | Create a loan case for **Home Loan** (purchase, construction, plot + construction, extension/renovation, balance transfer, top-up) and **LAP**. |
| 1.2 | Capture the **primary applicant + up to 3 co-applicants**: personal, contact, address, employment, income, existing loans. |
| 1.3 | Capture **loan request** (amount, tenure, purpose) and **property** details (identified or not, type, value, address). |
| 1.4 | **Save as draft and resume** at any point (multi-step form with autosave). |
| 1.5 | **Field validation** using Indian formats: PAN, Aadhaar (checksum), mobile, PIN code, IFSC, age limits. |
| 1.6 | **DPDP consent capture**: separate consent per purpose, stored with the exact notice version shown. |
| 1.7 | **Duplicate check**: the same PAN cannot have two active applications for the same property. |
| 1.8 | **Instant indicative check** at submit: rough FOIR and RBI LTV cap. It is advisory only; the real decision comes in Feature 5/10. |
| 1.9 | **Submit** (safe to retry, never creates two cases) and generate a **document checklist** tailored to the applicant profile. |
| 1.10 | **Case lifecycle**: a status machine with a full history of every change. |
| 1.11 | **Case list / queue** for staff, with filters and fast paging. |
| 1.12 | **Event** `application.submitted` published reliably for the next features. |

**Out of scope (later features)**: document upload and OCR (F2), real KYC/PAN/Aadhaar
verification calls (F3), bureau/AA/GST data pulls (F4), full eligibility (F5),
property valuation (F6), Saathi voice/chat (F17). Feature 1 leaves clean hooks for all of them.

---

## 2. Rules from regulation that shape the design

| Rule | What it means for us | Design response |
|---|---|---|
| **Aadhaar Data Vault** — UIDAI Circular No. 14 of 2025 (18 Jul 2025): full Aadhaar numbers only in a separate, encrypted, access-restricted vault; business systems use a reference key; keys in an HSM. | Our main tables must **never** contain a full Aadhaar number. | Separate `aadhaar_vault` table/module, AES-256-GCM encrypted, keyed by a random reference token. Main tables keep only `aadhaar_ref` + last 4 digits. In production the key moves to an HSM/KMS. |
| **Aadhaar masking** — first 8 digits redacted on any stored copy. | UI, logs, API responses show `XXXX XXXX 1234` only. | Masking applied in the response schema; a log filter scrubs 12-digit patterns. |
| **Aadhaar is not mandatory** for general KYC (KYC Directions 2025). | Applicant must be able to proceed with PAN + another OVD. | Aadhaar field optional; checklist offers Passport / Voter ID / Driving Licence instead. |
| **DPDP Act + DPDP Rules 2025** (notified 14 Nov 2025): stand-alone notice in plain language; consent free, specific, informed, by a clear affirmative action; as easy to withdraw as to give; separate purposes not bundled. | A single "I agree to everything" checkbox is not compliant. | `consents` table: one row per purpose (`credit_assessment`, `bureau_pull`, `account_aggregator`, `digilocker`, `marketing` optional), with notice version, timestamp, channel, IP/device. Withdrawal = new row (append-only). Submit is blocked only by the purposes that are truly necessary. |
| **Key Facts Statement** — RBI KFS circular (15 Apr 2024) and Digital Lending Directions 2025: KFS before the contract is executed. | Not at intake, but intake must collect what the KFS needs later. | Intake stores amount, tenure, purpose, product; KFS generation belongs to F14 (sanction). |
| **RBI LTV caps for individual housing loans**: ≤ ₹30 lakh → 90%; ₹30–75 lakh → 80%; > ₹75 lakh → 75%. Stamp duty/registration excluded, except when the house cost is ≤ ₹10 lakh. | We can warn at intake if the requested amount is above the cap. | Indicative LTV check in the instant pre-check (1.8). It is configuration-driven, so F9 can later replace it with versioned rules. |
| **Data localisation** (RBI). | Personal data stays in India. | Deployment note: AWS Mumbai (ap-south-1), matching the deck. |

> Caveat: the LTV figures and the DPDP details above come from law-firm and vendor
> summaries plus the HFC Master Directions summary. Before the final demo they should
> be checked once against the circular text on rbi.org.in / meity.gov.in. All of them are
> stored as **configuration**, not hard-coded, so a correction is a one-line change.

---

## 3. Data we capture

Fields were compiled from the public application forms of ICICI HFC, HDFC Bank, SBI,
IIFL HFC, Axis Bank, Jana Bank and SBM Bank, and trimmed to what underwriting actually uses.

**Loan request**: product (`HOME_LOAN` / `LAP`), purpose, amount requested, tenure
(months), preferred EMI date, sourcing channel.

**Applicant** (primary + co-applicants): role, relationship to primary, full name,
father's/spouse name, date of birth, gender, marital status, dependents, education,
PAN, Aadhaar (vault ref + last 4), mobile, email, current and permanent address
(with PIN code), years at current address, residence type (owned/rented/family).

**Employment**: type (`SALARIED` / `SELF_EMPLOYED_PROFESSIONAL` /
`SELF_EMPLOYED_BUSINESS` / `PENSIONER`), employer or business name, organisation
type, designation, years in current job, total experience, retirement age.
Self-employed: business vintage, GSTIN (optional), annual turnover.

**Income and obligations**: gross monthly income, net monthly income, other income,
existing loans (type, lender, EMI, outstanding, months left), credit card limits.

**Property**: identified yes/no, transaction type (builder/resale/self-construction/
plot), property type (flat/house/plot/commercial for LAP), market or agreement
value, stamp duty and registration, address and PIN, builder/project name, title
holder(s), occupancy (self/rented/vacant, for LAP).

**Consents**: as in section 2.

**Money is stored as integer paise (BIGINT)**, never floats. This avoids rounding
errors in FOIR/LTV arithmetic and costs a fixed 8 bytes per amount.

---

## 4. Case lifecycle (state machine)

```
            ┌───────── withdraw ─────────┐
            ▼                            │
DRAFT ──submit──► SUBMITTED ──handoff──► IN_PROCESSING ──► (F3…F10 stages)
  │                   │
  │ 30 days idle      └── withdraw ──► WITHDRAWN
  ▼
EXPIRED
```

- Feature 1 owns `DRAFT`, `SUBMITTED`, `WITHDRAWN`, `EXPIRED`, and hands off to `IN_PROCESSING`.
  Later features add their own stages (`KYC_PENDING`, `UNDER_REVIEW`, `APPROVED`,
  `REJECTED`, `REFERRED`, …) by extending one transition table.
- The allowed transitions are a **dictionary of sets**: `ALLOWED[from] = {to, …}`.
  Checking a move is one hash lookup, **O(1)** time and **O(S + T)** space for S states and T transitions.
- Every change writes one row to `application_status_history` (who, when, from, to, reason).
  This is append-only and will feed the hash-chained Decision Passport in Feature 12.
- **Status change and history row are written in the same database transaction**, so they can never disagree.

---

## 5. Efficiency research: choices and their time/space cost

n = number of applications in the database, k = page size, f = number of fields in a request.

### 5.1 Identifiers — UUIDv7
- **Choice**: primary keys are **UUIDv7** (time-ordered). Python 3.14 has `uuid.uuid7()` built in
  (checked on this machine); PostgreSQL 18 has `uuidv7()`.
- **Why**: random UUIDv4 keys insert all over the B-tree, causing page splits, half-empty
  pages and much more write-ahead log. Published PostgreSQL 18 benchmarks: about 2.2× faster
  inserts at 10M rows (37 s vs 84 s), an index about 23% smaller with 90% vs 69% leaf density,
  and range scans by id about 3× faster. At very small sizes the difference is negligible, but
  it costs nothing to start right.
- **Cost**: insert **O(log n)** with almost no page splits. Each key is 16 bytes.
- **Human-friendly case number**: `NIR-2026-000123` from a per-year counter. It's O(1)
  to generate and only used for display and search (unique index).

### 5.2 Draft autosave — section-level PATCH with optimistic locking
- Each form step saves only **its own section** (`PATCH /applications/{id}/sections/{name}`),
  not the whole application. Request size and validation work are **O(f_section)**, not O(f_total).
- Each application has a `version` integer. The client sends `If-Match: <version>`. The update
  is a single `UPDATE … WHERE id = ? AND version = ?`. If no row changes, someone else saved
  first and the API returns **409**. There are no locks held between requests and no lost updates.
- Frontend debounces autosave (800 ms after the last keystroke), so typing doesn't flood the server.
- **Cost**: **O(log n)** per save (primary key lookup). The space is the section only.

### 5.3 Safe submit — idempotency keys
- The client generates one `Idempotency-Key` per submit attempt and resends the same key on retry.
- The server stores `(user_id, key, request_sha256, response_status, response_body)` with a
  **UNIQUE (user_id, key)** constraint. The claim is atomic (`INSERT … ON CONFLICT DO NOTHING`).
  - Same key, same body → the stored response is returned. No second case is created.
  - Same key, different body → **422**.
  - Same key while the first request is still running → **409**.
- Rows are deleted after 24 hours by a cleanup job (index on `created_at`).
- **Cost**: **O(log n)** lookup. SHA-256 of the body is **O(size of body)**. Space is one small row per submit.

### 5.4 Duplicate detection — blind index instead of scanning
- PAN is stored **encrypted** (so a database leak doesn't expose it). Searching encrypted data
  normally means decrypting every row, which is O(n).
- Instead we also store `pan_hmac = HMAC-SHA256(secret, normalised PAN)`. This is a "blind index":
  equality search works, but the value reveals nothing without the secret.
- A **partial unique index** on `(pan_hmac, property_fingerprint)` **only for active cases**
  (`WHERE status IN ('DRAFT','SUBMITTED','IN_PROCESSING')`) enforces "no duplicate active
  application" inside the database. Withdrawn or expired cases don't block a new one.
- **Cost**: **O(log n)** instead of O(n). The index only holds active cases, so it stays small.

### 5.5 Validation — pure functions, fail fast, run on both sides
| Check | Method | Cost |
|---|---|---|
| PAN | Regex `^[A-Z]{3}[ABCFGHJLPT][A-Z][0-9]{4}[A-Z]$` (4th char = entity type; must be `P` for an individual). 5th char vs surname initial gives a **warning**, not an error, because some real PANs use another name part. | O(1) (fixed length 10) |
| Aadhaar | 12 digits, first digit not 0/1, **Verhoeff checksum** (table lookups). | O(1) (fixed length 12) |
| Mobile | `^[6-9][0-9]{9}$` | O(1) |
| PIN code | 6 digits, first digit 1–9. The state is derived from the first 2 digits via a small lookup table. | O(1) |
| IFSC | `^[A-Z]{4}0[A-Z0-9]{6}$` | O(1) |
| GSTIN | 15-char format + check-digit algorithm; the embedded PAN must match the applicant's PAN. | O(1) |
| Age | 21 to 65 at application; age at loan maturity ≤ 70 (salaried retirement age respected). Values are configurable. | O(1) |
| Amounts | > 0, ≤ product maximum; tenure 12–360 months. | O(1) |

- Whole-request validation is **O(f)**. Pydantic v2 (Rust core) does it in one pass.
- The same rules are exposed to the React form via the OpenAPI/JSON schema, so most mistakes are caught before any network call.

### 5.6 Instant indicative check at submit
- EMI = `P·r·(1+r)^n / ((1+r)^n − 1)`, computed once. **O(1)** using fast exponentiation (O(log n) multiplications on tenure n, effectively constant).
- FOIR = (existing EMIs + new EMI) / net monthly income, summed over applicants. **O(a + l)** for a applicants and l existing loans (both tiny).
- LTV = requested amount / property value, compared with the RBI tier table. **O(1)**.
- Output: `LIKELY_ELIGIBLE` / `NEEDS_REVIEW` / `LIKELY_INELIGIBLE` with plain-language reasons,
  plus an indicative maximum loan. It's labelled clearly as **indicative**, not a decision.

### 5.7 Document checklist — rule table lookup
- Required documents depend on (product, purpose, employment type, property type).
  They're stored as a small in-memory rule table loaded once at startup.
- Building the checklist is **O(r)** for r matching rules (about 20), so effectively constant. No database round trip.

### 5.8 Staff queue — keyset pagination
- OFFSET paging reads and throws away every skipped row. Page p costs O(p·k), and pages shift when new rows arrive.
  One published PostgreSQL test: 15,199 buffers for OFFSET vs 5 for keyset at row 1,000,000.
- **Keyset**: `WHERE status = ? AND (created_at, id) < (?, ?) ORDER BY created_at DESC, id DESC LIMIT k`
  with a composite index **(status, created_at DESC, id DESC)**. The cursor is an opaque base64 token.
- **Cost**: **O(log n + k)** per page, no matter how deep. Stable when rows are added.
- Total counts per status come from a tiny `status_counts` aggregate (updated in the same transaction
  as each status change), so dashboards read **O(S)** instead of `COUNT(*)`, which is O(n).

### 5.9 Reliable events — transactional outbox
- Problem: "save the case, then publish an event" can fail between the two steps, losing or duplicating work.
- Fix: write the event row into an `outbox` table **in the same transaction** as the status change.
  A small worker reads pending rows with `SELECT … FOR UPDATE SKIP LOCKED LIMIT 100`,
  delivers them, and marks them done. Several workers can run without blocking each other.
- Delivery is at-least-once, so consumers (later features) must be idempotent: they dedupe by event id.
- No Kafka is needed now. The deck's Kafka can be added behind the same interface later.
- **Cost**: **O(1)** extra row per event. Polling a batch is **O(log n + batch)** with a partial index `WHERE published_at IS NULL`.

### 5.10 Sensitive data handling
- PAN, Aadhaar and mobile are encrypted with **AES-256-GCM** (authenticated encryption) via the `cryptography`
  library. The cost is O(length), which is tiny. Encryption keys come from environment/KMS, never the repo.
- Responses mask values (`ABCDE****F`, `XXXX XXXX 1234`, `98XXXXXX10`).
- Logs pass through a redaction filter.

### 5.11 What we deliberately do NOT add now
| Not now | Reason |
|---|---|
| Redis cache | Config tables are tiny and live in process memory. Redis adds a network hop and a service to run, with no gain at this scale. |
| Kafka | The outbox gives the same reliability with zero extra infrastructure. |
| Microservices | One well-structured FastAPI app with modules per feature. We can split it later along the same module lines. |
| Storing files in the database | Files go to object storage in F2. The database keeps only metadata and hashes. |

---

## 6. Database tables (Feature 1)

| Table | Key columns | Indexes |
|---|---|---|
| `applications` | id (UUIDv7), case_no, product, purpose, amount_paise, tenure_months, status, version, created_by, created_at, updated_at, submitted_at | PK; UNIQUE(case_no); (status, created_at DESC, id DESC) |
| `applicants` | id, application_id, role, name fields, dob, pan_enc, pan_hmac, aadhaar_ref, aadhaar_last4, mobile_enc, email, addresses (JSON), residence | PK; (application_id); (pan_hmac) |
| `employments` | id, applicant_id, type, employer, … | (applicant_id) |
| `incomes` / `obligations` | id, applicant_id, amounts in paise | (applicant_id) |
| `properties` | id, application_id, type, value_paise, stamp_duty_paise, pin, address JSON, fingerprint | (application_id) |
| `consents` | id, applicant_id, purpose, granted (bool), notice_version, channel, ip, created_at | (applicant_id, purpose, created_at DESC) |
| `application_status_history` | id, application_id, from_status, to_status, actor, reason, created_at | (application_id, created_at) |
| `idempotency_keys` | user_id, key, request_sha256, status, response JSON, created_at | PK(user_id, key); (created_at) |
| `outbox` | id, topic, payload JSON, created_at, published_at, attempts | partial (created_at) WHERE published_at IS NULL |
| `status_counts` | status, count | PK(status) |
| `aadhaar_vault` | ref (random token), cipher, nonce, created_at | PK(ref) — separate schema/DB in production |
| Partial unique index | (pan_hmac, property_fingerprint) on active applications | enforces 1.7 |

**Space estimate**: about 2–3 KB per complete application across all tables (no files).
1 lakh applications ≈ 300 MB including indexes, which is comfortably small.

---

## 7. API (FastAPI, versioned under `/api/v1`)

| Method | Path | Purpose |
|---|---|---|
| POST | `/applications` | Create a draft (product + purpose). Returns id, case_no, version. |
| GET | `/applications/{id}` | Full case (sensitive fields masked). |
| PATCH | `/applications/{id}/sections/{section}` | Autosave one section (`If-Match` version). |
| POST | `/applications/{id}/applicants` | Add a co-applicant (max 3). |
| DELETE | `/applications/{id}/applicants/{aid}` | Remove a co-applicant (drafts only). |
| POST | `/applications/{id}/consents` | Record consent grant or withdrawal. |
| GET | `/applications/{id}/precheck` | Indicative FOIR/LTV check (no state change). |
| POST | `/applications/{id}/submit` | Submit (`Idempotency-Key` required). Returns checklist + precheck. |
| POST | `/applications/{id}/withdraw` | Withdraw with a reason. |
| GET | `/applications?status=&cursor=&limit=` | Staff queue, keyset paging. |
| GET | `/applications/{id}/history` | Status timeline. |
| GET | `/meta/form-config` | Products, purposes, enums, limits, consent notice text (cached by ETag). |

Errors use one consistent shape (RFC 9457 problem details), with field-level messages
the form can show next to each input.

---

## 8. Frontend

- React + TypeScript + Vite, matching the deck's tech stack.
- A **6-step wizard**: Loan → Applicant(s) → Employment & Income → Existing Loans → Property → Review & Consent.
- Shows the progress bar, which steps are complete, and resumes at the last step on reload.
- Client-side validation mirrors the server rules. PAN/Aadhaar inputs auto-format and mask.
- Autosave indicator ("Saved 2 s ago").
- Review screen shows the indicative pre-check in plain language before submit.
- Staff view: queue table with status filter chips and infinite scroll (keyset cursor).
- Accessible: labels on every field, keyboard navigation, readable contrast in the blue theme.

---

## 9. How we will test it

| Layer | Tests |
|---|---|
| Validators | PAN (valid, wrong entity char, lowercase), Aadhaar Verhoeff (known valid/invalid), mobile, PIN, IFSC, GSTIN, age edges (exactly 21, maturity at 70). |
| State machine | Every allowed move succeeds; every disallowed move is rejected; history row written each time. |
| API | Create → autosave → submit happy path; 409 on stale version; idempotent submit returns the same case on retry; 422 on reused key with a different body; duplicate PAN + property rejected; withdrawn case allows a new one. |
| Privacy | No full Aadhaar/PAN in any response or log line (scan test). |
| Outbox | Submit writes exactly one event; worker delivers it; redelivery is harmless. |
| Performance | Seed 1 lakh applications; deep-page queue request stays fast (target p95 < 50 ms locally); autosave p95 < 30 ms. |

---

## 10. Complexity summary

| Operation | Time | Space |
|---|---|---|
| Create draft | O(log n) | O(1) row |
| Autosave a section | O(log n + f_section) | O(f_section) |
| Validate a request | O(f) | O(f) |
| Duplicate check | O(log n) (partial unique index) | index over active cases only |
| Indicative pre-check | O(a + l) ≈ O(1) | O(1) |
| Document checklist | O(r) ≈ O(1) | in-memory rule table |
| Submit (idempotent) | O(log n + body) | 1 key row + 1 outbox row |
| Status change | O(1) transition check + O(log n) write | 1 history row |
| Queue page | O(log n + k) | O(k) |
| Status counts | O(S) | O(S) |

---

## 11. Stack and environment

- **Backend**: Python 3.14, FastAPI 0.165, Pydantic 2, SQLAlchemy 2.1, Alembic, `cryptography`, pytest + httpx.
  A dry-run install on this machine confirmed all of them are available for Python 3.14.
- **Database**: PostgreSQL 18 is the target (native `uuidv7()`, partial indexes, `SKIP LOCKED`, JSONB).
  This machine has **no PostgreSQL and no Docker**, so the decision is below.
- **Frontend**: React 18 + TypeScript + Vite + Tailwind (Node 24 is installed).
- New code lives in its own folder, `nirnay/`, separate from the existing ComplianceAI app in this repo.

## 12. Decision needed before building

**Database for local development**:
1. **Install PostgreSQL 18 locally (recommended).** Same database in development and the demo; all of the features above work as designed.
2. **SQLite for development, PostgreSQL for the demo.** Nothing to install, but `SKIP LOCKED` doesn't exist in SQLite
   (the outbox falls back to a single worker) and some behaviour differs between the two.

---

## Sources

- UIDAI Circular No. 14 of 2025 (Aadhaar Data Vault): https://uidai.gov.in/images/Circular-No.14_of-2025.pdf
- Khaitan & Co on ADV clarifications (Legal500): https://www.legal500.com/intelligence/india/privacy/vaulting-to-safety-uidai-issues-clarifications-on-applicability-of-aadhaar-data-vault-requirements
- DPDP Rules 2025 overview: https://en.wikipedia.org/wiki/Digital_Personal_Data_Protection_Rules,_2025
- DPDP for NBFCs (KS&K): https://ksandk.com/banking/dpdp-act-compliance-for-nbfcs/
- Consent under DPDP for banks: https://www.privacyglobal.org/blog/consent-under-dpdp-for-banks
- RBI Digital Lending Directions 2025 (Lexology): https://www.lexology.com/library/detail.aspx?g=b5bc9efb-1199-41ee-bc2d-4a149573793b
- Digital Lending Directions 2025 text (Kochhar & Co copy): https://kochhar.com/wp-content/uploads/2025/06/Digital-Lending-Directions-2025.pdf
- KYC framework changes 2025 (TaxGuru): https://taxguru.in/rbi/rbi-replaces-2016-kyc-rules-2025-framework.html
- RBI HFC Master Directions summary (CARE Ratings): https://www.careratings.com/uploads/newsfiles/19022021102125_RBI_Issues_Master_Directions_for_HFCs.pdf
- HFC Master Directions (Shardul Amarchand Mangaldas): https://www.amsshardul.com/insight/rbi-master-directions-on-non-banking-finance-company-housing-finance-company-2/
- Application forms: ICICI HFC https://www.icicihfc.com/all-pages-pdfs/forms-pdfs/home-loan/hf-43-ri-home-loan-application-form-cover-all-1.pdf ·
  IIFL HFC https://www.iiflhomeloans.com/themes/custom/iiflhfc/documents/LoanApplicationForm.pdf ·
  SBI https://sbi.bank.in/documents/53471/263971/Home+Loan+Application-English.pdf/f5d46151-9626-3aae-917e-499d1ce3d002 ·
  SBM https://www.sbm.bank.in/pdf/resources/HL-and-LAP-Application-Form.pdf
- PAN format: https://en.wikipedia.org/wiki/Permanent_account_number
- LOS stages: https://tatvacrm.com/resources/what-is-loan-origination · https://engineerbabu.com/blog/loan-origination-system/
- UUIDv7 benchmarks: https://www.credativ.de/en/blog/postgresql-en/a-deeper-look-at-old-uuidv4-vs-new-uuidv7-in-postgresql-18/ ·
  https://dev.to/fabwaseem/uuidv7-in-postgresql-18-uuidv7-vs-uuidv4-vs-bigint-primary-keys-benchmarked-1lae ·
  https://medium.com/fresha-data-engineering/uuidv7-in-postgresql-the-really-dense-story-766799f34447
- Keyset pagination: https://goldlapel.com/grounds/query-optimization/keyset-pagination
- Idempotency keys: https://brandur.org/idempotency-keys
- Transactional outbox: https://github.com/heyimMarc/transactional-outbox-postgres-example ·
  https://poojan.technokari.com/blog/postgres-outbox-instead-of-kafka


---

## 13. As built (December 2026)

**Decision taken:** SQLite for local development (WAL mode, foreign keys on, busy timeout).
Models are portable and an Alembic migration exists for PostgreSQL.

**Changes from the plan, and why**

| Plan | Built | Why |
|---|---|---|
| Separate `employments`, `incomes`, `obligations`, `properties` tables | Applicant sections (`personal`, `employment`, `financials`) and `property` are Pydantic-validated JSON columns. Anything searched or indexed (status, owner, PAN blind index, amounts, dates, dedupe key) is a real column. | Reading a full case is 2 indexed queries (application + ≤ 4 applicants), whatever the number of form fields. Each autosave touches one row. |
| PIN code → state derived from the first two digits | Not derived. The state is chosen from the official list of 36 states/UTs and validated. | Postal circles do not map cleanly to states (several cross state borders), so derivation would sometimes be wrong. |
| Partial unique index over `status IN (...)` | Partial unique index over `dedupe_key IS NOT NULL AND closed_at IS NULL`. The dedupe key is set only at submit. | Works unchanged when later features add new statuses. Abandoned drafts never block a new application. |
| Kafka-style events | Transactional outbox, with a relay thread inside the API process (1 s poll), exponential backoff and dead-lettering. | No extra infrastructure. The relay interface stays the same if Kafka is added later. |
| `Asia/Kolkata` tz database | Fixed UTC+05:30 offset. | Windows has no tz database, and India has had no DST since 1945. |

**Measured (SQLite, this laptop, 1 lakh applications)**

| Operation | Result |
|---|---|
| Staff queue page | p95 14.8 ms. Page 50 took 12.2 ms vs 18.7 ms for page 1, so cost does not grow with depth. |
| Query plan | `SEARCH applications USING COVERING INDEX ix_app_status_created` (no table scan). |
| PAN blind-index lookup | 0.93 ms. |
| Autosave | p95 14.5 ms. |
| Queue totals | 7.2 ms (reads 5 rows instead of `COUNT(*)`). |

**Tests: 104 passing**
- Validators: PAN, Verhoeff (typo and swap detection), GSTIN check character, IFSC, mobile, PIN, age edges including leap day.
- Precheck: EMI maths, RBI LTV tiers, the ₹10 lakh stamp-duty rule, FOIR, tenure capped by age, LAP property classes.
- State machine.
- API flows: version conflict 409, idempotent submit, 5 concurrent double-submits producing exactly one submission, duplicate blocking until withdrawn.
- Privacy: no plaintext PAN/mobile/Aadhaar in API responses, the loan DB, the vault DB, logs or events.
- Outbox retry; draft expiry; keyset paging walks every row exactly once; load test.

**Verified in the browser**

Borrower path:
1. Create a draft.
2. Autosave with the EMI preview.
3. Instant PAN error, then masking after save.
4. Submit blocked until the 3 required consents are given.
5. Submit gives "Likely eligible" with FOIR/LTV meters and a 10-document checklist.

Underwriter path:
1. Queue with status counts.
2. Search by PAN.
3. Start processing.
4. Events `application.created → submitted → in_processing` delivered.
