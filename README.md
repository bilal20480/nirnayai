# NIRNAY AI — Digitally Automated Mortgage Underwriting Engine

Hero Housing FinTech Challenge, PS-2. Built feature by feature; each feature has a research
and design note in [`docs/`](docs/).

| # | Feature | Status |
|---|---|---|
| 1 | Loan application intake (Home Loan + LAP) | ✅ Built and tested — see [docs/01](docs/01-application-intake-research.md) |
| 2 | Document upload, OCR and verification | ✅ Built and tested — see [docs/02](docs/02-document-upload-ocr-research.md) |
| 3 | KYC and identity verification (OTP, PAN, e-KYC, DigiLocker, CKYC, face + liveness, sanctions) | ✅ Built and tested — see [docs/03](docs/03-kyc-identity-research.md) |
| 4 | Data connectors: Account Aggregator, credit bureau, GST, income tax | ✅ Built and tested — see [docs/04](docs/04-data-connectors-research.md) |
| 5 | Income assessment and eligibility (salaried / self-employed programmes, obligations, FOIR/LTV/multiple limits, what-if, versioned snapshots) | ✅ Built and tested — see [docs/05](docs/05-income-eligibility-research.md) |
| 6 | Property valuation: AVM from comparable sales, circle-rate / RERA / CERSAI / title checks, RBI valuer rules, valuer portal, collateral value | ✅ Built and tested — see [docs/06](docs/06-property-valuation-research.md) |
| 7 | Credit risk: WoE logistic scorecard PD (Gini 0.71), master-scale grades, reason codes, collateral LGD, expected loss, model card | ✅ Built and tested — see [docs/07](docs/07-risk-model-research.md) |
| 8 | Fraud graph: blind-indexed identifier links between different people, bounded ring search, hub control, EWS score, FCU review with confirmed-fraud propagation | ✅ Built and tested — see [docs/08](docs/08-fraud-graph-research.md) |
| 9 | Credit policy rules engine: safe expression language (three-valued logic), knock-outs / deviations / referrals / conditions, delegated authority, lapsing approvals, versioned rule sets with maker-checker and back-test | ✅ Built and tested — see [docs/09](docs/09-rules-engine-research.md) |
| 10 | Credit decision: recommendation, delegation matrix (amount × grade), committee dual control, stale-view guard, risk-based pricing, straight-through approval, borrower-safe reasons and bureau notice | ✅ Built and tested — see [docs/10](docs/10-credit-decision-research.md) |
| 11 | Underwriter workbench: event-maintained work items, earliest-deadline queue (virtual deadline, no re-sorting), working-day SLA paused while the borrower owes a reply, lowest-competent-authority least-loaded allocation with escalation, borrower queries, tasks, notes, merged timeline, readiness and next actions | ✅ Built and tested — see [docs/11](docs/11-underwriter-workbench-research.md) |
| 12 | Decision passport: one signed record per decision — RFC 6962 Merkle root over 13 sections, Ed25519 signature, hash-chained ledger, borrower copy with inclusion proofs (selective disclosure), stateless verify, engine replay | ✅ Built and tested — see [docs/12](docs/12-decision-passport-research.md) |
| 13 | Offer options and counter-offers: affordability frontier by binary search over tenure, APR by IRR with itemised fees, paths to the requested amount, accept with declaration, decline, staff custom option, 30-day lapse | ✅ Built and tested — see [docs/13](docs/13-counter-offer-research.md) |
| 14 | Sanction letter + Key Facts Statement (RBI 2024 format, APR, schedule, stage-linked tranches, MITC), dependency-free deterministic PDF, OTP e-signature bound to the PDF hash, 3-day cooling-off exit, sanction register / decision MIS / fraud register (JSON + CSV) | ✅ Built and tested — see [docs/14](docs/14-sanction-kfs-reports-research.md) |
| 15 | Monitoring: score PSI and characteristic CSI against the training baseline, weekly decision mix, loan early-warning signals vs the decision snapshot, operational health, alerts with one-open-per-fingerprint and auto-resolve, scheduled cycle | ✅ Built and tested — see [docs/15](docs/15-monitoring-research.md) |
| 16 | Management dashboard: exactly-once event-driven daily rollups (dedupe by event id, outbox backfill), KPIs vs previous period, funnel, TAT p50/p90 from log-spaced histograms, daily flow chart, product mix, live book with grade exposure and expected loss | ✅ Built and tested — see [docs/16](docs/16-dashboard-research.md) |
| 17 | Saathi loan companion: English/Hindi/Hinglish intent engine (inverted index + fuzzy typos), answers grounded in each feature's borrower-safe view, EMI/APR calculator, hand-off to a person, staff case brief, exactly-once notifications, conversation log, optional Claude fallback (off by default) | ✅ Built and tested — see [docs/17](docs/17-saathi-research.md) |
| 18 | Apply by voice (`/voice`): asks whether you want voice help, then which loan; reads your PAN, Aadhaar and salary slip in memory and asks only for what is still missing, in English or Hindi. On-device speech when available, early end-of-speech detection, read-back of critical values, spoken consent and submit, typing fallback | ✅ Built and tested — see [docs/18](docs/18-voice-application-research.md) |

## Run locally (Windows, macOS, Linux)

Requirements: Python 3.14, Node 24.

```bash
# backend
cd nirnay/backend
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt      # macOS/Linux: .venv/bin/python
.venv/Scripts/python scripts/init_env.py                      # once: creates .env with fresh encryption keys
.venv/Scripts/python scripts/fetch_models.py                  # once: face models (YuNet MIT, SFace Apache-2.0)
.venv/Scripts/python -m uvicorn app.asgi:app --port 8010      # API docs: http://127.0.0.1:8010/docs
.venv/Scripts/python -m app.worker                            # third terminal: OCR + data-fetch worker

# frontend (second terminal)
cd nirnay/frontend
npm install
npm run dev                                                   # http://localhost:5174
```

Sign in on the development sign-in screen as a **borrower** to apply, or as an **underwriter**
to see the queue. (Real OTP/SSO login is a later feature; identity is sent as
`X-User-Id` / `X-User-Role` headers until then.)

## Tests

```bash
cd nirnay/backend
.venv/Scripts/python -m pytest -q                 # 490 tests, includes 1-lakh-row load tests
.venv/Scripts/python -m pytest tests/test_performance.py -s   # prints the timings

cd ../frontend
npm test                                          # voice parsers and dialogue (node --test, no extra packages)
```

Voice works in Chrome and Edge with a microphone. Other browsers get the same guided flow
with typed answers.

## Layout

```
nirnay/
  docs/                      research + design notes per feature
  backend/
    app/core/                config, DB, encryption, errors, auth, idempotency, pagination, logging
    app/intake/              Feature 1: models, schemas, validators, state machine, precheck, checklist, service, API
    app/documents/           Feature 2: upload, OCR, classification, extraction, checks, job queue
    app/kyc/                 Feature 3: OTP, PAN/e-KYC/DigiLocker/CKYC, face match, liveness, sanctions
    app/connectors/          Feature 4: Account Aggregator, unified ledger, bureau, GST, tax
    app/eligibility/         Feature 5: pure eligibility engine, policy, snapshots, what-if
    app/property/            Feature 6: geohash kNN AVM, checks, valuer workflow, collateral
    app/risk/                Feature 7: synthetic portfolio, scorecard training/scoring, LGD/EL, snapshots
    app/fraud/               Feature 8: identifier index, links, ring BFS, EWS signals, FCU reviews
    app/rules/               Feature 9: rule language, compiler, facts, default policy, rule sets, deviations
    app/decision/            Feature 10: recommendation, delegation matrix, pricing, STP, decisions, sign-offs
    app/workbench/           Feature 11: work items, SLA, allocation, queries/tasks, notes, timeline
    app/passport/            Feature 12: Merkle tree, signing, sections, replay, ledger
    app/offers/              Feature 13: offer frontier, APR, paths, acceptance, expiry
    app/sanction/            Feature 14: KFS, schedule, tranches, PDF writer, e-sign, cooling-off
    app/reports/             Feature 14: sanction register, decision MIS, fraud register
    app/monitoring/          Feature 15: drift, ops health, loan EWS, alerts, cycle
    app/dashboard/           Feature 16: exactly-once rollups, KPIs, funnel, TAT histogram, live book
    app/saathi/              Feature 17: intent engine, grounded answers, notifications, optional Claude fallback
    app/voice/               Feature 18: completeness, in-memory document prefill, Aadhaar token
    app/vault/               Aadhaar Data Vault (separate encrypted database)
    app/events/              transactional outbox + relay
    alembic/                 migrations (run automatically at dev startup)
    tests/
  frontend/                  React + TypeScript + Vite + Tailwind
    src/pages/               borrower wizard, case view, staff queue
    src/lib/                 API client (ETag/If-Match, idempotency), autosave hook, validators
```

## Database

Local development uses SQLite (WAL mode). All models are portable; set
`NIRNAY_DATABASE_URL=postgresql+psycopg://…` and run `alembic upgrade head` to use PostgreSQL.
The Aadhaar vault uses its own database (`NIRNAY_VAULT_DATABASE_URL`).
