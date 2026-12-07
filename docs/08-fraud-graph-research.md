# Feature 8 — Fraud graph — research

Goal: catch the frauds a single application cannot reveal on its own: one identity under two
PANs, a salary account shared by "different" borrowers, the same flat financed twice, one
forged payslip reused across a DSA's files, and rings of applications tied together by phones,
devices and addresses. Each signal must be explainable to a fraud control unit (FCU), fast to
recompute as data arrives, and visible to staff only.

## 1. Regulatory frame

| Requirement | Source | Design consequence |
|---|---|---|
| Early Warning Signals (EWS) framework, red-flagging of accounts, examination by a fraud risk management committee | RBI Master Directions on Fraud Risk Management in NBFCs (incl. HFCs), 15 Jul 2024 | Each signal is an EWS with evidence. HIGH-band cases are referred to the FCU, and the FCU records CLEARED or CONFIRMED with a reason (audit trail). |
| Natural justice before declaring fraud (SBI v. Rajesh Agarwal, SC 2023) | Same Directions, para 8 | The system never declares fraud and never auto-rejects. It refers the case, and people decide. |
| Data minimisation; purpose limitation | DPDP Act 2023 | Identifiers are compared as keyed blind indexes (HMAC). The graph stores no raw PAN, mobile or account number. Displays are masked. |
| Reporting confirmed fraud (FMR to RBI, CFR) | RBI Directions | A CONFIRMED review emits `fraud.confirmed` for Feature 14 reports and propagates to linked cases. |

## 2. What is linked (entity resolution)

| Kind | Normalisation before the blind index | Strength | Notes |
|---|---|---|---|
| PAN | upper-case, existing `pan_hmac` | identity | a person key; same PAN with a different name/DOB is a mismatch |
| AADHAAR | Aadhaar vault reference (one ref per number) | identity | same Aadhaar under a different PAN is a criminal offence (s.139A) |
| BANK | AA account HMAC (Feature 4) | strong | salary account shared by different people → fabricated income |
| MOBILE | last 10 digits | strong | OTP channel; a shared mobile defeats KYC |
| EMAIL | lower-case; Gmail dots and `+tag` removed | medium | |
| DEVICE | consent IP + user agent | medium | DSA "file factories" submit many people from one device |
| PROPERTY | address line + PIN, lower-case, punctuation and filler words removed | strong | same flat financed twice (double financing) |
| DOCUMENT | SHA-256 of the uploaded file, plus Feature 2 near-duplicate flags (dHash) | strong | forged documents reused across files |
| ADDRESS | current residential address, same normalisation | weak | families and PG hostels share these, so the weight is low |

A link is suspicious only when the two rows belong to **different people** (person = PAN index,
or the name+DOB index if there's no PAN). The same person on two of their own applications is a
repeat applicant, not a fraud signal. Co-applicants on the same application are never linked.

## 3. Data structure and complexity

Options considered:

| Option | Link lookup | Ring discovery | Deletes and withdrawals | Verdict |
|---|---|---|---|---|
| Pairwise comparison of every application | O(n · k) per case | O(n²) | easy | no (n = 10⁵–10⁶) |
| Graph database (Neo4j/TigerGraph) | O(k) | native | easy | an extra system to run, and overkill for one-to-three-hop questions |
| Persistent union-find over all links | O(α(n)) | O(1) component id | **cannot un-union** when a link is removed | no |
| **Inverted identifier index + bounded BFS** | **O(k · log n)** B-tree probes | **O(Σ degree)** over the case's neighbourhood, capped | rebuild a case's keys in O(k) | **chosen** |

`fraud_keys(kind, key, application_id, applicant_id, person, display)` is indexed on
`(key, kind)` (the key is an HMAC with a per-kind purpose, so a batched `key IN (…)` probe
uses the index directly). The application–identifier bipartite graph is implicit in that index.

* **Indexing a case**: delete its rows and insert the fresh ones: O(k), with k ≈ 10–40.
* **Direct links**: one index probe per key: O(k log n).
* **Rings**: breadth-first search from the case over strong kinds, up to 3 application hops
  and 200 applications. Each step is an index probe, so the cost is bounded by the
  neighbourhood, not by n.
* **Hub control**: a key held by more than 25 applications (a builder's sales-office phone, a
  branch kiosk IP) is not traversed. It is reported once as a hub. This stops one shared value
  from merging the whole book into a single "ring", and keeps the BFS bounded.

## 4. Signals (EWS) and score

| Code | Weight | Fires when |
|---|---|---|
| AADHAAR_MULTIPLE_PAN | 45 | the same Aadhaar appears with a different PAN in another application |
| PAN_IDENTITY_MISMATCH | 40 | the same PAN appears with a different name or date of birth in another application |
| LINKED_TO_CONFIRMED_FRAUD | 45 | an application within the ring was confirmed as fraud by the FCU |
| PROPERTY_MULTIPLE_FINANCING | 35 | the same property appears in another application by a different person |
| DOCUMENT_REUSED | 35 | the same or a near-identical document appears in another person's application |
| SHARED_BANK_ACCOUNT | 30 | a bank account appears in another person's application |
| DOCUMENT_TAMPERING | 25 | Feature 2 raised edited-PDF, incremental-update, invalid-signature or arithmetic flags |
| SHARED_MOBILE | 20 | the mobile appears in another person's application |
| RING | 10 per person beyond 2, max 35 | the linked component holds 3 or more distinct people |
| DEVICE_VELOCITY | 15 | one device appears for 3 or more people within 30 days |
| SHARED_EMAIL | 15 | the email appears in another person's application |
| PROPERTY_INFLATION | 15 | Feature 6 flagged the agreement value above the AVM range |
| INCOME_OVERSTATED | 12 | Feature 5 found declared income well above verified income |
| SHARED_ADDRESS | 6 | the residential address appears in another person's application |

**Score.** The score combines signals with noisy-OR:

    score = 100 × (1 − Π (1 − wᵢ / 100))

Each code counts once, at its highest weight, with all its evidence listed. The score is
bounded at 100, monotone (a new signal never lowers it) and readable ("two independent 30 % and
20 % signals give 44"). The weights are judgement-based priors from industry practice, so they
are fully explainable. With confirmed outcomes from FCU reviews they can be refitted as a
logistic model, which is a calibration change and not a redesign.

**Bands.**
* LOW: below 25.
* MEDIUM: 25–59; the underwriter reviews it.
* HIGH: 60 or above; refer to the FCU.

## 5. Workflow and recompute

* **Triggers:** `application.submitted`, `document.processed`, `document.corrected`,
  `data.aa_fetched`, `property.valued` and `kyc.*`.
* **Coalescing:** events mark the case dirty and are coalesced per relay batch.
* **Two-way recompute:** after a case is re-indexed and scored, the cases it links to are
  scored again once (one round, not recursively). The older application learns about the new
  one too.
* **Snapshots:** `fraud_assessments` holds content-addressed snapshots (SHA-256 of signals and
  graph), so an unchanged result is reused.
* **FCU review:** `fraud_reviews` holds the FCU decision: CLEARED or CONFIRMED, a mandatory
  note, the reviewer and the time.
  * CLEARED applies to the signal set it was made on. A new or stronger signal reopens the case.
  * CONFIRMED adds LINKED_TO_CONFIRMED_FRAUD to every case in its ring and emits `fraud.confirmed`.
* **Queue:** `GET /fraud/alerts` lists the latest MEDIUM/HIGH cases (for the Feature 11 workbench).
* **Access:** everything is staff only. The borrower API returns 403, and the borrower is never
  told about a fraud referral.

## 6. Out of scope / next

* External bureaux such as the CIBIL Hunter-style shared fraud database.
* Employer verification against EPFO and MCA, for shell-employer detection.
* Device fingerprinting beyond IP and user agent.
* A learned weighting once confirmed outcomes exist.

## 7. As built

* **Code** (`app/fraud/`):
  * `policy.py`: weights, bands, limits.
  * `keys.py`: normalisation and masking.
  * `models.py`: `fraud_keys` indexed on `(key, kind)`, plus `fraud_assessments` and `fraud_reviews`.
  * `service.py`: indexing, links, ring search, scoring, review, alerts, event flush.
  * `router.py`.
* **Indexing:** the index is diff-updated, so unchanged identifiers keep their first-seen time
  for the 30-day device window. Drafts are not indexed.
* **Probes:** direct links take one batched `key IN (…)` probe, and the ring search takes one
  probe per hop.
* **Endpoints** (staff only; the borrower gets 403):
  * `GET /applications/{id}/fraud`
  * `GET /applications/{id}/fraud/history`
  * `POST /applications/{id}/fraud/review` with `{decision: CLEARED|CONFIRMED, note ≥ 10 chars}`
  * `GET /fraud/alerts`
* **Events:**
  * Subscribes to `application.submitted`, `document.*`, `data.aa_fetched`, `property.valued` and `kyc.*`.
  * After a case is scored, the cases it links to are rescored once (trigger `linked.case_changed`).
  * Emits `fraud.assessed` and `fraud.confirmed`.
* **UI:** `FraudPanel` on the case page, staff only. It shows the band and score, the action, the
  signals with evidence and links to the other cases, a radial link graph, the hubs, and the
  review form with clear and confirm buttons.
* **Tests:** 14 new, 300 in total. They cover:
  * two-way learning between linked cases, and two-hop rings;
  * hubs not being followed, device velocity and tampering flags;
  * the same person re-applying (not a signal) and the same PAN with a different date of birth;
  * clear, reopen and confirm, with confirmed fraud propagating;
  * staff-only access;
  * a case assessed against 100,000 indexed keys in under 150 ms.
  * The outbox reliability test now ignores derived events.
* **Browser check:**
  * Rahul's case NIR-2026-000001 first showed MEDIUM 25 from Feature 2's tampering flags on his bank statement.
  * A fictional second applicant, NIR-2026-000003 (Vikram Rao), was created reusing Rahul's mobile and the same flat.
  * The worker scored the new case and rescored Rahul's case to HIGH 61: same property (35), tampering (25) and mobile (20).
  * The graph shows both cases joined by the two identifiers.
  * Clearing the Vikram case recorded the decision, and it shows as "Cleared by reviewer".
