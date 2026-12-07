# Feature 11 — Underwriter workbench — research

Goal: give credit staff one place to run their day.

* **Queues:** "my work", unassigned, team, ready to decide, overdue.
* **Ordering:** a queue sorted by what matters (SLA and readiness), with each case's position
  explained.
* **Assignment:** automatic, to the right person (enough authority, least loaded), with claim
  and reassign.
* **Queries to the borrower** that pause the SLA clock.
* **Internal tasks and notes.**
* **Timeline:** one per case, merged from every feature.
* **Readiness checklist:** a "next action" view so nobody has to open nine panels to know
  what to do.

The queue must stay fast with 10⁵–10⁶ open cases and must not need periodic recomputation.

## 1. Requirements

| Need | Source | Design consequence |
|---|---|---|
| Decide within a committed time (TAT) and tell the borrower | RBI Fair Practices Code (HFC MD ch. VII: acknowledge, process, and convey decisions in a stipulated time); RBI Customer Service guidance | An SLA per case in **working days**, from submission, excluding the time the case waits on the borrower. Overdue cases rise to the top. |
| Segregation of duties; decisions within delegated powers | RBI MD-HFC credit policy; Feature 10 matrix | Auto-allocation only to staff whose authority level covers the case's required level. Reassigning someone else's case needs credit manager or above. |
| Audit trail of queries and observations | NHB/RBI inspection expectations | Tasks and notes are append-only (status changes are recorded, text is never edited). The timeline merges every source. |
| Workload fairness and capacity | Operations | Least-loaded allocation with a per-person capacity cap. Cases over capacity go to the unassigned pool. |

## 2. Queue ordering without periodic recomputation

A score like `w₁·urgency(now) + w₂·readiness + …` changes every minute. Keeping a stored score
fresh would mean an O(n) sweep every few minutes, and computing it at read time would mean an
O(n log n) sort per page.

**Choice: a virtual deadline, in the spirit of earliest-deadline-first scheduling.**

    effective_due = sla_due_at − Σ boost_hours(case)

Every case ages at the same rate, so the *order* by `effective_due` never changes with time. It
changes only when a case's own facts change. Because of that, the order can be stored and indexed:

* **Index:** `(effective_due, application_id)`.
* **A queue page** is a keyset range scan, O(log n + page).
* **An event** for one case re-computes that case's row only, O(1).
* **Overdue** is `sla_due_at < now`, evaluated at read time.

| Boost | Hours | Why |
|---|---|---|
| Ready to decide | 24 | Finish what can be finished. |
| Awaiting second committee signature | 36 | A sign-off is waiting on someone. |
| Fraud HIGH, not reviewed | 48 | Containment first. |
| Referred / deviations to approve | 12 | Needs a senior person; route it early. |
| Loan ≥ ₹1 Cr | 6 | Larger exposure. |
| Waiting on the borrower | −72 | Nothing for staff to do. Its SLA clock is paused anyway. |

The UI shows the boosts, so the order is explainable ("ready to decide +24 h, ₹1 Cr+ +6 h").

## 3. SLA in working days

* **Target:** decision within **5 working days** of submission (`sla_working_days`).
* **Working day:** Monday to Saturday, except Sundays, the 2nd and 4th Saturdays, and listed
  bank holidays (RBI NI-Act holidays, a configurable set).
* **Adding n working days:** walks at most n + (n / 5 + 2) · 2 calendar days, and a holiday
  check is a set lookup, O(1). In practice that's O(n) with n ≤ 10.
* **Pause:** opening a borrower query records `paused_at`. A response, or the query closing,
  adds the paused time to `sla_due_at`.

## 4. Allocation

**Roster.** `staff_members` holds each person's user id, role, authority level, capacity and
whether they're active.

**Allocating a case** that needs authority level r (Feature 10 matrix, deviation and referral
levels):

1. Read the open-item counts per assignee in one grouped query, O(u).
2. Build a min-heap of **(level, load ÷ capacity, last assigned at, user)** over the active
   staff with level ≥ r and load < capacity.
3. Pop the top. That's O(u + log u) per case, and O(u + m log u) for a batch of m.

The **lowest competent authority** goes first, which keeps senior staff free for cases only
they can sanction. Within a level, the lowest utilisation goes first, and ties go to whoever
was assigned least recently (round robin). If nobody is eligible, the case stays in the
unassigned pool.

**Routing a case that isn't ready yet.** While a case is NEW or WAITING_FOR_DATA, its risk grade
is provisional, because the credit report may be missing. Routing therefore uses the amount
alone. Once the case is referred, has deviations or is ready, the full Feature 10 level applies,
and a case whose owner lacks that authority is **escalated** automatically.

**Manual moves.**

| Action | Who |
|---|---|
| Claim (self-assign) | anyone eligible |
| Release | the assignee |
| Reassign | credit manager or above, and only to an eligible person |

Every move is recorded on the timeline.

## 5. Tasks, queries and notes

* **`work_tasks`:** kind QUERY (to the borrower) or TASK (internal); OPEN → RESPONDED → DONE,
  or CANCELLED. Each has a due date, an assignee, a response and its timestamps.
* **Borrower view:** only QUERY items. The borrower can respond once per query, and staff
  then close it.
* **`case_notes`:** append-only internal notes. Staff only.
* **Timeline:** a k-way merge of already-sorted streams, O(N log k) via `heapq.merge`, with
  each stream read by an indexed query. The streams are:
  * status history;
  * assignment events;
  * tasks;
  * notes;
  * the decision;
  * fraud reviews;
  * deviation approvals.

## 6. Readiness and next actions

`GET /applications/{id}/workbench` builds one compact summary from the **stored** latest
snapshots, without recomputing any feature, so it's O(1) indexed reads:

* the stage;
* the SLA (due, left, overdue, paused);
* the assignee;
* the virtual-deadline boosts;
* a checklist: KYC, documents, bank data, bureau, valuation, eligibility, risk, fraud review,
  rules, decision;
* next actions generated from the rules' pending facts, open referrals and deviations, open
  tasks and the decision state.

**Stage values:**

| Stage | When |
|---|---|
| NEW | not yet evaluated |
| WAITING_FOR_DATA | rules result INCOMPLETE |
| DEVIATIONS | deviations to approve |
| REFERRED | referrals open |
| READY_TO_DECIDE | rules say APPROVE or DECLINE |
| AWAITING_SIGNATURE | committee first signature recorded |
| ON_HOLD | compliance hold |

`waiting_on_borrower` is a separate flag, set while a borrower query is open.

## 7. Recompute triggers

* **Subscribes to:**
  * `application.*` (submitted, in_processing, on_hold, approved, declined, withdrawn, expired);
  * `rules.evaluated`, `fraud.assessed`, `fraud.confirmed`;
  * `decision.first_signature`, `decision.approved`, `decision.declined`.
* **Coalescing:** events mark the case dirty, and one refresh runs per case per relay batch.
  A refresh reads the stored latest snapshots, upserts the work item, and auto-allocates it if
  it's unassigned.
* **Leaving the queue:** a decided, withdrawn or expired case closes its work item.

## 8. As built

* **Code** (`app/workbench/`):
  * `policy.py`: SLA days, holidays, boosts, roster, views.
  * `sla.py`: pure working-day arithmetic, boosts, virtual deadline.
  * `models.py`: `staff_members`, `work_items` (indexed on `(open, effective_due, id)`,
    `(assignee, open, …)` and `(stage, open, …)`), `work_events`, `work_tasks`, `case_notes`.
  * `service.py`, `router.py`.
* **Startup:** the fictional roster (priya.uw, rohan.uw, cm.anita, head.ravi) is seeded, and
  any open case without an item is backfilled (an anti-join, so it runs once).
* **Settings:** `sla_working_days = 5`, `auto_assign = true`.
* **Routing a fresh case:** while it's NEW or WAITING_FOR_DATA, only the amount is used, because
  the grade is provisional and the "pull the credit report" referral must not escalate a case
  before data exists. Once referred, with deviations, or ready, the full Feature 10 level
  applies and under-authorised owners are escalated automatically.
* **Endpoints:**

  | Endpoint | Purpose |
  |---|---|
  | `GET /workbench/queue?view=mine\|unassigned\|team\|ready\|overdue\|waiting&cursor=` | the queue, keyset-paged |
  | `GET /workbench/summary` | counts per view, my stages, SLA met |
  | `GET /workbench/team`, `PATCH /workbench/team/{user}` (admin) | roster and load |
  | `GET /applications/{id}/workbench` | readiness checklist, SLA, owner, next actions |
  | `POST /applications/{id}/assign` | claim, release, or reassign (credit manager+) |
  | `GET` and `POST /applications/{id}/tasks`, `POST /tasks/{id}/respond` (borrower), `POST /tasks/{id}/close` | queries and tasks |
  | `POST /applications/{id}/notes`, `GET /applications/{id}/timeline` | notes and the merged timeline |

* **Next actions:** data-gap referrals (KYC, bureau, valuation, documents, income) map onto the
  same action as the missing fact, so nothing is listed twice. A borrower reply to review, or
  an overdue follow-up, goes first.
* **UI:**
  * `/queue` is now the **Workbench**: views with counts, a queue table (stage, risk and fraud,
    owner and required level, SLA, and why the case sits where it does), the team load bars,
    admin "mark away", and the full application list as the last tab.
  * The case page gains `WorkbenchBar` (owner, SLA, claim/release/reassign, readiness chips,
    next actions), `TasksPanel` (staff raise queries and tasks; borrowers reply) and
    `TimelinePanel` (notes and the merged timeline).
* **Tests:** 20 new, 388 in total. They cover:
  * working days, including 2nd/4th Saturdays and holidays, and SLA arithmetic;
  * the virtual-deadline order being time-invariant;
  * auto-assignment round robin, a ready case jumping the queue, keyset paging that covers
    everything once;
  * claim, release and reassign permissions, escalation, capacity limits;
  * the query pause and resume, with the due date shifting by the paused time;
  * borrower visibility, and the reply being refused when a member of staff tries it;
  * notes, timeline order, readiness;
  * a decision closing the item with `sla_met`;
  * a queue page against 2,000 extra rows in under 50 ms.
* **Browser check:**
  * The backfill put the fictional Vikram case NIR-2026-000003 into the workbench,
    auto-assigned to priya.uw with 7 days of SLA. Its stage moved to "Waiting for data" by
    event.
  * The readiness checklist shows 3/10, with deduplicated next actions.
  * A salary-slip query paused the SLA. The borrower (vikram.rao) saw "Questions from our team"
    and replied, and the SLA resumed. The timeline merged assignment → query → pause → reply →
    resume, and "Review the borrower's reply" now leads the next actions.
