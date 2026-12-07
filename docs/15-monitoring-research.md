# Feature 15 — Monitoring: model drift, portfolio early warnings, operations — research

Goal: keep watching after the decision, on three fronts.

1. **Model and policy monitoring.** Is the population being scored still the one the
   scorecard was built on, and are approval and decline patterns stable?
2. **Portfolio early-warning signals (EWS)** on sanctioned loans. Has anything changed since
   the sanction that suggests stress or fraud?
3. **Operational health.** Are events flowing, are jobs keeping up, are SLAs being met?

Every check raises **alerts** with a lifecycle and clears them when the condition goes away.
The whole cycle must be cheap enough to run every few minutes.

## 1. Requirements

| Need | Source | Design consequence |
|---|---|---|
| Ongoing model validation; monitor population stability and performance; back-testing | RBI draft directions on model risk management (2024–25), Basel model-risk practice; Feature 7 model card | PSI on the score distribution against the **training baseline stored in the model artefact**, plus a CSI for each characteristic against the training bin counts. Banded at < 0.10 stable, 0.10–0.25 monitor, > 0.25 significant shift. |
| Early Warning Signals and Red-Flagged Accounts for fraud | RBI Master Directions on Fraud Risk Management (NBFCs incl. HFCs), 2024, §§ on EWS and RFA | Loan-level EWS that compare the current data with the snapshot the decision used. Fraud escalation is RED (a red-flag candidate) and goes to the FCU. |
| Early recognition of stress (SMA-0/1/2) | RBI prudential framework (IRACP, 2021 clarifications) | Signals that come before the days-past-due count on our own loan: bureau delinquency elsewhere, salary stopped, bounces, score drop, loan stacking (an enquiry spike). Our own SMA needs the loan system and is out of scope. |
| Operational resilience; outbox and queue health | Internal SRE practice; RBI IT governance directions 2023 (monitoring of critical systems) | Metrics for outbox lag and dead events, the job queue and failures, document processing p90, workbench SLA breaches. Each has an AMBER and a RED threshold. |

## 2. Model drift

**Population Stability Index**, with bins b. Here e_b is the expected share and a_b the actual share:

    PSI = Σ_b (a_b − e_b) · ln(a_b / e_b),  shares floored at 1e-4

**Score PSI**

* **Bins:** the 9 training-score deciles in `model.score_baseline` cut the score line into 10
  bins, each expected to hold 10%.
* **Actual counts:** for the latest risk snapshot of each application in the window, a binary
  search over 9 cut points places each score. O(n log 10).
* **Minimum sample:** 30 applications. Below that the result is reported as INSUFFICIENT_DATA,
  not as stable.

**Characteristic Stability Index (CSI)**

* **Expected shares:** the training bin counts per characteristic, already in the artefact.
* **Actual shares:** the bin of each line in the stored risk results, one pass. O(n · c).
* **Output:** the characteristics are ranked by CSI, so a drifting input (for example card
  utilisation rising) is visible even when the overall score hasn't moved yet.

**Decision mix**

* Weekly approval rate, STP share and grade mix over the last 8 weeks.
* A jump of more than 15 percentage points in approval rate week on week raises an AMBER alert.

**Realised performance:** real Gini and calibration need defaults, which need the loan
management system. That's noted as out of scope, and the monitor is ready to take a
performance feed.

## 3. Portfolio early warnings (loan level)

The **subjects** are applications that are APPROVED or SANCTIONED. For each one, the
**reference** is the rules facts snapshot the decision used (Feature 10 evidence); the
**current** values are the latest stored data.

| Signal | Rule | Severity |
|---|---|---|
| FRAUD_ESCALATED | fraud band is now HIGH, or review CONFIRMED, where it was LOW/MEDIUM at decision | RED (red-flag candidate) |
| NEW_DELINQUENCY | worst DPD in 12 months ≥ 30 now and > at decision | RED if ≥ 60, else AMBER |
| WRITTEN_OFF_ELSEWHERE | written-off or settled count increased | RED |
| SCORE_DROP | bureau score fell ≥ 50 points | AMBER (RED if ≥ 100) |
| LOAN_STACKING | enquiries in 6 months up by ≥ 3 | AMBER |
| SALARY_STOPPED | no salary credit in the last 2 complete months, where salary existed before | AMBER |
| BOUNCES | ≥ 2 bounces in the last 3 complete months | AMBER |
| NEW_PROPERTY_CHARGE | CERSAI check now FLAG/FAIL, where it was PASS at decision | RED |

* **Status:** the loan status is the worst signal (GREEN when there are none).
* **Cost:** one indexed read per source per loan, so O(L) for L loans per cycle.
* **Re-checking on events:** besides the cycle, a new bureau pull, AA fetch or fraud
  assessment for a monitored loan re-checks that one loan immediately.

## 4. Operational health

| Metric | AMBER | RED |
|---|---|---|
| Outbox oldest pending age | > 5 min | > 30 min |
| Dead events | > 0 | > 10 |
| Job queue: queued items | > 50 | > 200 |
| Failed jobs (24 h) | > 0 | > 10 |
| Document processing p90 (24 h) | > 30 s | > 120 s |
| Workbench overdue share | > 10% | > 25% |

Each metric is one aggregate query, so the whole check is O(1) round trips.

## 5. Alerts

* **Fingerprint:** each alert has `fingerprint = scope | code | subject`. At most one open
  alert exists per fingerprint (a partial unique index on open alerts).
* **Each cycle:**
  * for every condition that holds: insert the alert if new, otherwise bump `last_seen`, the
    value and the severity;
  * for every open alert whose condition no longer holds: auto-RESOLVED by `system`.
  * The upsert is O(k) for k conditions.
* **Lifecycle:** OPEN → ACKNOWLEDGED (by a person, with a note) → RESOLVED.
  * A resolved alert that recurs opens a new one, which keeps the history.
* **Events:**
  * a new RED alert emits `monitoring.alert_raised`, which Feature 16 (dashboard) and
    Feature 17 (Saathi) consume;
  * a loan's EWS turning RED also creates a workbench-style note on the case timeline.

## 6. Scheduling

* **When:** the cycle runs in the API's background thread every `monitoring_interval_seconds`
  (15 min) and on demand (`POST /monitoring/run`, admin).
* **Expiry sweep:** the same thread now also runs the Feature 13 offer-expiry sweep, which
  had no scheduler.
* **Overlap:** a cycle is idempotent. Running it twice changes nothing but `last_seen`.

## 7. As built

* **Code** (`app/monitoring/`):
  * `policy.py`: thresholds.
  * `drift.py`: PSI, bands, shares, binned counts.
  * `checks.py`: `model` (score PSI on the latest risk snapshot per application in the window,
    CSI per characteristic from the stored result lines, grade mix, 8 weekly buckets, the
    approval-jump test), `ops` (aggregate queries), and `loan` / `portfolio` (signals against
    the rules facts of the decision's evidence; bureau worst-of across applicants; ledger
    salary and bounces via `LG.monthly`).
  * `models.py`: `monitoring_alerts`, with a partial unique index on the fingerprint where
    status ≠ RESOLVED; `monitoring_runs`.
  * `service.py`: reconcile, cycle, loan re-check, reads, lifecycle, dev simulation.
  * `router.py`.
* **Scheduling:** the API background thread runs the cycle every `monitoring_interval_seconds`
  (900) and once at startup. The same tick now runs the Feature 13 offer-expiry sweep.
* **Events:** a monitored loan is re-checked on `data.bureau_pulled`, `data.aa_fetched`,
  `fraud.assessed`, `fraud.confirmed` and `property.valued`. A new RED alert emits
  `monitoring.alert_raised` and adds a readable note to the case timeline.
* **Endpoints:**

  | Endpoint | Purpose |
  |---|---|
  | `GET /monitoring/summary`, `/monitoring/model?window_days`, `/monitoring/ops`, `/monitoring/portfolio` | the monitors |
  | `GET /applications/{id}/monitoring` | one loan |
  | `GET /monitoring/alerts?status&scope`, `POST …/alerts/{id}/ack`, `…/resolve` | the alert lifecycle; resolving needs a note |
  | `POST /monitoring/run` | admin: run a cycle now |
  | `POST /dev/monitoring/simulate/{id}` | dev only: SCORE_DROP or LOAN_STACKING |

* **UI:**
  * `/monitoring`, with tabs:
    * Alerts: active or resolved, with notes for acknowledge and resolve.
    * Model drift: score bins against the training deciles, CSI ranked with expandable bin
      bars, weekly decisions, grade mix.
    * Portfolio early warnings.
    * Operations: metric tiles with their AMBER/RED thresholds.
  * `MonitoringCard` on approved and sanctioned cases, with the dev simulation buttons.
* **Tests:** 9 new, 430 in total. They cover:
  * PSI values, bands, the empty-bin floor, and bin cut points;
  * insufficient data, then stable on a training-like population, then a low-score flood
    raising a RED SCORE_PSI alert that auto-resolves when the data recovers;
  * CSI ranking a drifted input first;
  * ops thresholds for dead and lagging events;
  * a healthy loan showing GREEN;
  * a simulated bureau drop going RED, with the alert, case note, event, acknowledge,
    recurrence and resolve;
  * loan stacking, salary stopped and bounces from ledger rows;
  * an idempotent cycle, and access rules.
* **Fixed during the browser check:**
  * `bg-brand-600` isn't in the colour palette, so the drift bars (and the Feature 11 team-load
    bars) had no fill. Both now use `brand-500`.
  * Early-warning case notes were written as raw data. They now read as text.
* **Browser check:**
  * The startup cycle ran in 36 ms.
  * Model drift reported INSUFFICIENT_DATA, since the dev database holds 2 scored applications.
  * Operations were all GREEN.
  * Rahul's sanctioned loan started GREEN. The simulated bureau refresh turned it RED: score
    782 → 662 (−120), and a new 30-day delay elsewhere (AMBER).
  * Two open alerts appeared, the portfolio showed 1 red loan, and the timeline note was added.
