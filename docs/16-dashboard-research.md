# Feature 16 — Management dashboard — research

Goal: one page where the business and credit heads see how lending is going. It should load
in milliseconds at any volume.

* **Flow:** applications in, decisions, approvals, offers accepted, sanctions; and the
  conversion between each stage.
* **Speed:** turnaround time (median and p90) and SLA adherence.
* **Quality:** approval rate, STP share, risk grade mix, expected loss of the book.
* **Control:** confirmed fraud, open red alerts, cooling-off exits.
* **Trends:** each KPI against the previous period of the same length.

## 1. Options for computing it

| Option | Read cost | Write cost | Correctness | Verdict |
|---|---|---|---|---|
| Query the source tables on every page view | O(N) scans and joins per view | none | exact | No: it gets slower as the book grows, and competes with operations. |
| Periodic batch rollup (cron) | O(days × metrics) | O(N) per run | stale between runs | Acceptable, but numbers lag. |
| **Event-driven rollup with exactly-once application** | **O(days × metrics)** | **O(1) per event** | exact, near real time | **Chosen.** |
| OLAP store (ClickHouse / Druid) | O(1) | separate pipeline | exact | Overkill at this size; the design ports to it unchanged. |

## 2. Exactly-once counters on an at-least-once bus

The outbox delivers at least once (Feature 1), so a retried event must not count twice.

    apply(event):
        BEGIN
          INSERT INTO metric_events(event_id)        -- primary key; a duplicate stops here
          UPSERT metric_daily(day, metric, dim) += v -- one row per metric touched
        COMMIT

* **Same transaction:** the de-duplication row and the increments commit together, or not at
  all. That gives exactly-once *effect*.
* **Cost:** O(m) per event for the m metrics it touches (at most about 5).
* **Day:** the IST calendar date of the event's `created_at` (the business day).
* **Dimension:** the product (HOME_LOAN, LAP, …), plus an "ALL" row for fast totals.

**Backfill.** On startup, if the rollup is empty, every relevant event already in the outbox
(published or pending) is replayed through the same `apply`. That's O(E) once. Since
`metric_events` de-duplicates, a pending event later delivered by the relay is not counted
again.

**Housekeeping:** `metric_events` rows older than 30 days are purged. That's longer than the
relay's maximum retry span, about 10 attempts, at most 1 h each.

## 3. Metrics

| Event | Metrics (count; amounts in paise) |
|---|---|
| application.submitted | submitted, submitted_amount |
| decision.approved | approved, approved_amount, decided, stp (if channel STP), counter_offers, tat_bucket_k |
| decision.declined | declined, decided, tat_bucket_k |
| offer.accepted / declined / expired | offers_accepted (+ amount) / offers_declined / offers_expired |
| sanction.signed / exited | sanctioned, sanctioned_amount / cooling_off_exits |
| fraud.confirmed | fraud_confirmed |
| monitoring.alert_raised (RED) | red_alerts |

**TAT distribution: log-spaced histogram buckets**

* **Bucket edges (hours):** 1, 2, 4, 8, 12, 24, 36, 48, 72, 96, 120, 168, 240, 336, ∞.
* **Median and p90 over any period:** merge the buckets (O(B)) and interpolate linearly within
  the bucket holding the quantile.
* **Accuracy:** the error is bounded by the bucket width, which is the standard trade-off
  (HdrHistogram / Prometheus histograms). It's exact enough for a dashboard, at O(1) storage
  per day.

## 4. What the page shows

* **KPI tiles:** this period, previous period, and the change.
* **Funnel:** submitted → decided → approved → offer accepted → sanctioned, with the step
  conversion %.
  * These are **flow** counts in the period, not a cohort. The page labels them that way.
* **Daily series:** submitted, approved, declined and sanctioned, zero-filled, as an SVG chart.
* **Product mix.**
* **Live:**
  * status counts (the `status_counts` table from Feature 1, O(1));
  * workbench open, overdue and ready;
  * active alerts by severity;
  * the **book**: approved and sanctioned exposure, grade mix, and expected loss from each
    loan's latest risk snapshot (O(k)).

## 5. Access

Staff only.

* **Read cost:** one range query per period on `metric_daily(day)`, plus a handful of O(1)
  live queries.
* **Target:** under 50 ms for 90 days × ~25 metrics × a few products.

## 6. As built

* **Code** (`app/dashboard/`):
  * `models.py`: `metric_daily` with primary key (day, metric, dim); `metric_events` with the
    event id as primary key.
  * `service.py`: `apply` (the de-duplication row and the counter upserts in one transaction;
    a duplicate raises IntegrityError and is skipped), `backfill` (replays the stored outbox
    when the rollup is empty), `purge` (in the hourly housekeeping), `overview`, and
    `tat_quantile`.
  * `router.py`: `GET /dashboard?days=7|30|90`, staff only.
* **Wiring:**
  * The subscriber queues events and applies them in `after_batch`, the same pattern as the
    other subscribers, so it never writes inside the relay's transaction.
  * The backfill runs when the container is built.
  * Hardening found while testing: the monitoring flush now skips aggregate ids that aren't
    application ids, instead of failing the batch hook.
* **UI:** `/dashboard`, with Dashboard as the first staff nav item.
  * Period switch (7/30/90 days).
  * Eight KPI tiles with the change against the previous period. Colour shows good or bad,
    and "lower is better" is used for decision time and fraud.
  * Funnel bars with step conversion.
  * A daily-flow line chart (dataviz method):
    * categorical slots 1–3, validated: CVD ΔE 12.6, normal-vision 28.1, contrast WARN for
      orange and aqua, so direct end labels and a table view are provided;
    * 2px lines, a recessive grid, one y-axis, a legend;
    * a crosshair tooltip that flips side near the right edge;
    * end labels nudged apart so they never collide;
    * a "Show table" toggle.
  * Decision-time histogram, book by risk grade, product table, and a "right now" panel.
* **Tests:** 7 new, 437 in total. They cover:
  * histogram quantile error bounded by the bucket width (2,000 log-normal samples against numpy);
  * exactly-once application, irrelevant topics ignored, the RED-only alert metric;
  * the backfill counted once, with the relay redelivering the same pending events not
    double-counting;
  * the full flow from submission to sanction (KPIs, funnel, series, products, live book,
    status counts);
  * previous-period deltas, access and validation;
  * a 90-day read against 180 days × 22 metrics × 3 dims in under 100 ms.
* **Browser check:**
  * The dashboard showed the real dev history, backfilled from the outbox: 2 submitted, 1
    approved (100%), 1 sanctioned ₹45,00,000, median decision time 18 h (p90 22.8 h),
    offer acceptance 100%, 1 red alert.
  * Book: ₹45,00,000 with expected loss ₹6,498 (14.4 bps), grade B2. That's the latest risk
    snapshot after the simulated bureau drop in Feature 15.
  * The funnel read 2 → 1 → 1 → 1 → 1.
  * The tooltip showed submitted 2, approved 1, declined 0, sanctioned 1 for 7 Dec.
  * Fixed during the check: the Vite watcher had missed the nav edit (touching the file
    reloaded it); end-label collisions; the tooltip side.
