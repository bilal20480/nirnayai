# Feature 10 — Credit decision — research

Goal: turn the evidence from Features 5 to 9 into a credit decision. That means:

* a system **recommendation**;
* the **sanctioning authority** the case needs;
* a recorded **human decision** (or a straight-through approval for clean, low-risk cases);
* **terms** priced for risk;
* **reasons** the borrower can be given.

The decision must be impossible to take on stale or incomplete evidence. It must also be
replayable: it records exactly which snapshots it rested on.

## 1. Requirements

| Need | Source | Design consequence |
|---|---|---|
| Sanction only by an officer with delegated power; a board-approved delegation of financial powers | RBI MD-HFC 2021 (credit policy, delegation); NHB inspection practice | A **delegation matrix** by loan amount and risk grade. The required level is the highest of the matrix level, the open deviations' levels and the referral override level. Committee cases need **two** distinct level-3 sign-offs. |
| Reasons for rejection in writing | RBI Fair Practices Code (HFC MD ch. VII) | A decline always carries principal reasons. Borrower-facing text is generated from knock-outs and risk reasons with **staff-only detail removed**: fraud and sanctions specifics become a neutral sentence. |
| If credit information influenced a rejection, tell the borrower which credit bureau, and that a free report is available | RBI Credit Information Reporting Directions 2025 (customer intimation); CICRA 2005 | A `bureau_notice` on declines driven by BUREAU or RISK reasons. |
| Risk-based pricing must be transparent and policy-based | RBI interest-rate guidance (board-approved model for spreads) | Spread by risk grade added to the product rate, shown in the decision terms. |
| Automated decisions are allowed within a board-approved framework, and accountability stays with the lender | RBI Digital Lending Directions 2025 | **Straight-through processing (STP)** only for clean cases, inside a limit. The record shows `channel = STP` and the rule set, risk model and policy versions. |
| Four-eyes control | Internal control norms | Committee decisions need two different approvers. Nobody can approve a case they're named on. |

## 2. Recommendation (pure function)

Inputs, all from the latest hash-cached snapshots:

* the Feature 9 outcome;
* the Feature 7 grade, PD and EL;
* the Feature 5 offer;
* the Feature 8 band and review.

The recommendation follows from the rules result:

| Rules result | Recommendation | Notes |
|---|---|---|
| DECLINE | DECLINE | the knock-outs are the reasons |
| INCOMPLETE | INCOMPLETE | what's missing is listed; no decision can be taken |
| REFER | REFER | can be approved only by level 2 or above, with a written observation per referral; fraud and sanctions referrals **cannot** be overridden here, only resolved in their own workflow |
| APPROVE_WITH_DEVIATIONS | needs the deviations approved first (Feature 9) | |
| APPROVE | APPROVE | |

Cost: O(rules) to read the outcome, O(1) everything else.

## 3. Delegation matrix (decision-policy-2026.12.1)

| Level | Role | Max amount | Worst grade |
|---|---|---|---|
| 1 | underwriter | ₹50 L | B2 |
| 2 | credit_manager | ₹1.5 Cr | C1 |
| 3 | admin (credit head) | ₹5 Cr | D |
| 4 | credit committee (2 × level 3) | product maximum | D |

* **Lookup:** two binary searches over a sorted list, O(log L) for L levels.
* **Grade E:** never sanctioned, because the rules make it a knock-out.

## 4. Terms and pricing

* **Amount:** min(requested, eligibility offer). If the offer is lower, the decision is an
  approval at a reduced amount, and Feature 13 handles the counter-offer acceptance.
* **Rate:** the product rate plus the grade spread.

  | Grade | A1 | A2 | B1 | B2 | C1 | C2 | D |
  |---|---|---|---|---|---|---|---|
  | Spread | +0 | +0.05 | +0.15 | +0.30 | +0.55 | +0.90 | +1.40 % |

  The spreads roughly cover each grade's expected loss plus capital.
* **EMI:** the standard annuity formula (Feature 1 `emi()`).
* **Conditions:** every CONDITION from Feature 9, carried into the sanction (Feature 14).

## 5. Straight-through processing

* **Eligible when all of these hold:**
  * the rules result is APPROVE with **no** deviations;
  * the grade is A1 or A2;
  * fraud is LOW;
  * the main earner's income evidence is HIGH;
  * collateral is FINAL;
  * the amount is ≤ ₹50 L;
  * no counter-offer is needed.
* **Trigger:** a subscriber to `rules.evaluated` approves eligible cases automatically.
* **Kill-switch:** `stp_enabled` in the settings.
* **Record:** `channel = STP`, with `decided_by = system`.

## 6. Freshness and replay

* **Stale-view guard:** a human decision must quote the `evaluation_id` the officer saw. If
  the rules evaluation has moved on, the request fails with 409 ("the case changed; review
  again"). This is optimistic concurrency and costs O(1).
* **Evidence:** the decision stores the ids and hashes of the eligibility, risk, fraud and
  rules snapshots, plus the rule-set, model and policy versions. Feature 12 (decision passport)
  replays from these.
* **Status:** the decision moves the application to **APPROVED** or **DECLINED** through the
  state machine, in the same transaction. The status history and the outbox event are written
  atomically.
* **Committee:** the first sign-off is stored. The second, by a different person, completes
  the decision. A changed evaluation voids the first sign-off.

## 7. Access

* **Staff:** recommendation, matrix, evidence, sign-offs.
* **Borrower:** after a decision only — the outcome, terms (amount, tenure, rate, EMI,
  conditions) or borrower-safe reasons, and the bureau notice.
* **Before a decision:** the borrower sees "under review".

## 8. As built

* **Code** (`app/decision/`):
  * `policy.py`: matrix, spreads, STP mandate, borrower texts.
  * `engine.py`: pure `matrix_level` (two binary searches), `price`, `terms`, `recommend`, `borrower_reasons`.
  * `models.py`: `credit_decisions` (one per application, with evidence) and `decision_signoffs`.
  * `service.py`, `router.py`.
* **Changes to earlier features:**
  * New statuses APPROVED and DECLINED. The `approve` and `decline` actions are system-only,
    so only the decision service can use them.
  * APPROVED is not terminal: the borrower can still withdraw. It also stays active for
    duplicate detection. DECLINED is terminal.
  * New staff role `credit_manager` (authority level 2), added to the login page.
* **Endpoints:**
  * `GET /applications/{id}/decision`: staff get the full view; the borrower gets only the decision once taken.
  * `POST …/decision/approve` with `{evaluation_id, note, referral_notes}`.
  * `POST …/decision/decline` with `{evaluation_id, note}`.
  * A mismatched `evaluation_id` returns 409 and the current id.
* **Straight-through approval:** subscribes to `rules.evaluated` and only considers APPROVE
  results; `settings.stp_enabled` switches it off.
* **Events:** `decision.approved`, `decision.declined` and `decision.first_signature`.
* **UI:** `DecisionPanel`.
  * Staff: recommendation and reason, the sanctioning authority with how each level was
    reached, terms (amount, tenure, base rate + spread, EMI, counter-offer), knock-outs,
    missing data, a referral observation input per referral (fraud and KYC shown as
    not overridable), conditions, the committee's first signature, a note, and
    approve/decline buttons.
  * Afterwards: the decision record with signers and observations.
  * Borrower: "under review", then the terms or the reasons and bureau notice.
* **Tests:**
  * 33 decision tests:
    * a 12-case matrix table and pricing;
    * recommendations across all five outcomes;
    * the STP mandate, flipping one condition at a time;
    * borrower-safe reasons;
    * the real-case view;
    * approval with the stale guard, history, counts and withdrawal afterwards;
    * a referral needing a credit manager and observations;
    * a fraud referral that can't be overridden;
    * committee dual control;
    * decline with a knock-out and the bureau notice, a decline refused while incomplete, a judgement decline;
    * STP on and off;
    * the borrower being refused.
  * 1 new state-machine test, plus updated status-count and terminal-state expectations.
  * 368 tests in total.
* **Browser check (Rahul, NIR-2026-000001):**
  * **Before:** REFER with credit-manager authority. Matrix level 1, deviation level 1,
    referral override level 2. Terms: ₹45,00,000 at 8.55% (8.50% + 0.05% for A2) over
    20 years, EMI ₹39,195. The fraud referral (score 61) was shown as not overridable.
  * **Fraud review:** cleared with a dev-demo note, since the linked Vikram case is
    fictional and the edited statement is a synthetic test fixture. Only the documents
    referral remained.
  * **Approval:** as credit manager `cm.anita`, through the UI, with an observation on
    that referral and a sanction note. The case is now **APPROVED**, with the stage-disbursal
    condition carried into the sanction.
  * **Borrower view:** only the terms and conditions, and "withdraw" as the only action.
