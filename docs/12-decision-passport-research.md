# Feature 12 — Decision passport — research

Goal: for every credit decision, a **passport**. That's one document that:

* states what was decided, on which evidence, under which policy, model and rule versions,
  and by whom;
* is **tamper-evident**: any change to any part is detectable;
* is **replayable**: an auditor can re-run each engine on the stored inputs and get the same
  answer;
* is **selectively disclosable**: the borrower gets a verifiable copy of *their* part without
  seeing staff-only fraud, bureau or underwriting detail.

## 1. Requirements

| Need | Source | Design consequence |
|---|---|---|
| Record of the basis of every credit decision, retained and producible to inspectors | RBI MD-HFC (credit appraisal records); RBI KYC MD (record keeping, 5 years after closure); PMLA rule 3 | One immutable passport per decision. It's created automatically when the decision is taken, and never updated. |
| Explainability of automated / model-assisted decisions; model governance | RBI Digital Lending Directions 2025; model risk practice (Feature 7) | The passport pins every version (eligibility policy, risk model with its metrics, rule set with its digest, decision policy, fraud policy) and holds the full rule trace and scorecard. |
| Reasons communicated to the borrower | RBI Fair Practices Code | A public part that carries the outcome, terms or reasons and the bureau notice, with no staff-only content. |
| Integrity for an outside reviewer without trusting our database | Audit practice | A Merkle root over the sections, an **Ed25519 signature** on it, and a **hash-chained ledger** across passports. The public key is published. |

## 2. Integrity design

### 2.1 Sections and canonical form

The passport is a list of **sections** (leaves), each `{name, audience, data}`. Audience is
PUBLIC or STAFF. Each section is serialised canonically: JSON with keys sorted, compact
separators and UTF-8 text, the same rule as RFC 8785 for our value types (no floats beyond
those we round). The same content always gives the same bytes.

### 2.2 Merkle tree (RFC 6962 / RFC 9162 construction)

    leaf_hash(d)  = SHA-256(0x00 ‖ canonical(d))
    node_hash(l,r)= SHA-256(0x01 ‖ l ‖ r)
    MTH(D[0:n])   = MTH(D[0:k]) ⊕ MTH(D[k:n]) via node_hash,  k = largest power of 2 < n

* The 0x00 and 0x01 domain separation stops a leaf being passed off as an inner node
  (second-preimage attack).
* **Build:** O(n). **Inclusion proof:** O(log n) hashes. **Proof check:** O(log n).

| Option | Integrity | Selective disclosure | Cost |
|---|---|---|---|
| Hash of the whole document | yes | no: everything must be shown to verify | O(n) |
| Signature per section | yes | yes | n signatures, n × 64 bytes |
| **Merkle root + one signature** | yes | **yes**, ~log₂ n hashes per disclosed section | one signature, O(n) build |

### 2.3 Signature

* **Algorithm:** Ed25519 (RFC 8032) over `root ‖ seq ‖ prev_chain_hash ‖ created_at`.
* **Key:** derived with HKDF-SHA256 from the deployment's key material (`info = "nirnay
  passport signing v1"`). In production it would sit in an HSM or KMS.
* **Publication:** the public key and its `key_id` (the first 16 hex characters of SHA-256 of
  the public key) are served at `/passport/public-key`.

### 2.4 Ledger (hash chain)

    chain_hash(seq) = SHA-256(chain_hash(seq−1) ‖ root(seq) ‖ seq),   chain_hash(0) = 32 zero bytes

* **Effect:** deleting, reordering or editing an earlier passport breaks every later
  `chain_hash`.
* **Checking the whole chain:** O(N). **Checking one passport's link:** O(1).
* **Anchoring:** the head can be published (for example a daily head in a newspaper notice or
  a timestamping service). That's out of scope here, but the head endpoint exists.

## 3. Replay (re-execution)

Each engine is pure and deterministic, so the passport re-runs it on the **stored inputs of
the exact snapshots the decision used**. Those are the evidence ids from Feature 10, not the
latest rows.

| Engine | Inputs replayed | Compared |
|---|---|---|
| Eligibility (F5) | stored `CaseFacts` and `ApplicantFacts` | outcome, eligible amount, offer, EMI, binding limit |
| Risk (F7) | stored characteristic values + the model artefact **of that version** | score, PD, grade; LGD from the stored EAD, rate and distress value |
| Rules (F9) | stored facts + rule set **of that version** + the approvals the decision saw | result, set of fired rules |
| Decision (F10) | stored rules outcome + facts + eligibility | recommendation, amount, rate, EMI, required authority |

Each check reports MATCH, MISMATCH, or ENGINE_CHANGED. ENGINE_CHANGED means the code's policy
version differs from the one stored; the result is still shown, but flagged. The cost is the
sum of the engines, a few milliseconds.

## 4. Sections

| Section | Audience | Content |
|---|---|---|
| `public.application` | PUBLIC | case number, product, purpose, amount, tenure, submitted at, applicant names |
| `public.decision` | PUBLIC | outcome, date, terms and conditions, or reasons and bureau notice |
| `public.basis` | PUBLIC | which checks were carried out (no values): KYC, income evidence, credit report, valuations, policy version |
| `staff.kyc` | STAFF | per-applicant KYC status, method, screening result |
| `staff.documents` | STAFF | checklist status and flag counts |
| `staff.eligibility` | STAFF | snapshot id and hash, income breakdown, constraints, FOIR, LTV |
| `staff.property` | STAFF | collateral, checks, valuation reports |
| `staff.bureau` | STAFF | per-applicant bureau summary features |
| `staff.risk` | STAFF | grade, PD, LGD, EL, reasons, scorecard lines, model version and metrics |
| `staff.fraud` | STAFF | band, score, signals, review |
| `staff.rules` | STAFF | rule set version and digest, result, full trace, deviation approvals |
| `staff.decision` | STAFF | recommendation, authority, signers, referral notes, evidence ids |
| `staff.timeline` | STAFF | status history and work events (SLA) |

* **Borrower copy:** the PUBLIC sections with their inclusion proofs, plus the signed root.
  The borrower or their advisor can verify it **without the staff sections**.
* **Staff copy:** everything.

## 5. Storage and cost

* **Table:** `decision_passports`, holding id, application, decision, `seq` (unique, the ledger
  position), sections, leaf hashes, root, previous chain hash, chain hash, signature, key id
  and created at.
* **Size:** about 10–60 kB of JSON per passport, written once.
* **Creation:** triggered by `decision.approved` / `decision.declined`. It's idempotent: if a
  passport already exists for the decision, nothing happens.
* **Sequence:** under concurrency, `seq` is the next value from `max(seq)+1` inside the same
  transaction. On PostgreSQL that's a `SERIALIZABLE` / advisory-lock section; SQLite already
  serialises writers.

## 6. As built

* **Code** (`app/passport/`):
  * `merkle.py`: canonical JSON, RFC 6962 tree, audit paths, the RFC 9162 verification
    algorithm, the chain hash.
  * `signing.py`: Ed25519 with an HKDF-derived key; key id = SHA-256 of the public key.
  * `sections.py`: the 13 sections, built from the decision's evidence ids. Bureau reports,
    reviews, approvals and work events are bounded by the decision time.
  * `replay.py`: eligibility, risk (score and LGD), rules (with the approvals the decision
    saw), decision.
  * `models.py`: `decision_passports`, with `seq` unique and the exact `signed_at` text that
    was signed.
  * `service.py`, `router.py`.
* **Creation:** the passport is issued on `decision.approved` / `decision.declined` through
  the relay, or lazily on the first GET for decisions taken before this feature. It's
  idempotent, and emits `passport.issued`.
* **Endpoints:**

  | Endpoint | Who | What |
  |---|---|---|
  | `GET /passport/public-key` | no login | the signing key |
  | `POST /passport/verify` | no login | checks any exported document |
  | `GET /applications/{id}/passport` | staff | everything |
  | `GET /applications/{id}/passport` | borrower | the PUBLIC sections with their proofs |
  | `GET /applications/{id}/passport/verify` | staff | stored integrity, link to the previous passport, replay |
  | `GET /passport/ledger?verify=true` | staff | walks the chain and reports `broken_at_seq` |

* **Fix found by this feature:**
  * **Bug:** the Feature 7 risk service cached the trained model per process. A second
    database, such as a fresh deployment, never got its `risk_models` row, so replay
    couldn't find the model.
  * **Fix:** each service instance now ensures the row once.
  * **Regression test:** `test_model_artefact_is_stored_in_every_database`.
* **UI:** `/applications/:id/passport`, linked from the decision card.
  * Shows the header (root, signature, key id, ledger link) and readable sections; public
    sections open, staff sections collapsed.
  * "Verify and replay" for staff, "Verify this copy" for the borrower, which checks the
    downloaded document with the public endpoint.
  * Download JSON and print.
* **Tests:** 9 new, 397 in total. They cover:
  * the Merkle structure against the RFC definition, and every proof for n ≤ 33;
  * domain separation;
  * signatures with the right key, the wrong key and a changed message;
  * issue on decision with all 13 sections and no raw identifiers;
  * the borrower copy verifying alone; a changed value detected; a document re-signed with a
    foreign key rejected;
  * all four engines replaying to MATCH;
  * idempotency, chaining, and a database edit caught by both the ledger walk and the stored
    check;
  * access rules.
* **Browser check (Rahul, NIR-2026-000001):**
  * The passport was issued lazily as ledger #1, 13 sections under one root.
  * Staff "Verify and replay" passed every section, key, signature, ledger link, root and
    previous-passport check. The replay was a MATCH for eligibility, risk, rules and decision.
  * Logged in as rahul.sharma, the borrower copy holds 3 sections, verified alone against the
    same signed root.
  * Fixed during the check: long JSON values made the page scroll sideways. The value column is
    now `minmax(0,1fr)` and long text wraps.
