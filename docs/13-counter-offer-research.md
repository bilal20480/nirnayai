# Feature 13 — Counter-offers and offer options — research

Goal: once a loan is approved (Feature 10), give the borrower real choices within what was
sanctioned. If they were approved for less than they asked (a **counter-offer**), also show
exactly what it would take to get the full amount. Every option shows:

* EMI;
* total interest;
* total payable;
* fees;
* the **annual percentage rate (APR)**.

The borrower accepts one option with a recorded declaration. Feature 14 then issues the
sanction letter and Key Facts Statement for exactly those terms.

## 1. Requirements

| Need | Source | Design consequence |
|---|---|---|
| All-inclusive cost (APR) disclosed before the borrower commits; Key Facts Statement for retail loans | RBI circular on Key Facts Statement, 15 Apr 2024 (all REs incl. HFCs, from 1 Oct 2024); KFS annex APR method | Every option carries an APR computed by IRR on the actual cash flows (net disbursal versus EMIs). Fees are itemised. |
| A borrower may accept or decline a reduced sanction; terms communicated in writing; reasons for a lower amount | RBI Fair Practices Code (HFC MD ch. VII) | Each counter-offer says why the amount is lower (the binding limit) and what would change it. Decline is one click and withdraws the application. |
| Lending within the sanctioning authority's approval | Feature 10 delegation | Options at or below the sanctioned amount are **within the sanction**, so they can be accepted directly. Paths to a higher amount are **advisory**: choosing one raises a review task for staff and never changes the sanction by itself. |
| Affordability at the price actually charged | Prudence | Options are checked against the EMI capacity at the **risk-priced** rate (Feature 10), which is stricter than the indicative rate the eligibility engine used. |
| Offer validity | HFC practice (sanction valid 30–90 days) | Valid for 30 days. Expired options can't be accepted; a sweep moves the case to EXPIRED. |

## 2. The offer frontier

Feature 5 already worked out the limits that apply to this case, in its stored snapshot (the
exact one the decision used, from its evidence id):

* `max_emi` E;
* the LTV cap L, the income-multiple cap M and the product cap P (none depend on tenure);
* the age-capped maximum tenure T_max.

At the priced monthly rate r, the most that can be lent over t months is

    A(t) = min( principal_for_emi(E, r, t), L, M, P )

A(t) never decreases as t grows. So for a target amount S, the **shortest affordable tenure**
is the smallest t with A(t) ≥ S, found by binary search over the months between 12 and
T_max: O(log T_max), about 9 steps. No pass over every tenure is needed, and no extra engine
run.

**Options generated** (cost O(log T) plus O(1) each):

| Option | Amount | Tenure | Why |
|---|---|---|---|
| Sanctioned | S | T | the approved terms |
| Lowest EMI | S | T_max | longest tenure the age cap allows |
| Least interest | S | t_min(S) | shortest tenure still affordable |
| Round tenures | S | 10, 15, 20, 25, 30 years ∩ [t_min, T_max] | familiar choices |
| Lower amount (counter-offers) | ⌊S/2⌋, rounded to ₹1 L | T | if the borrower prefers a smaller loan |

Options are deduplicated by (amount, tenure), and there are at most 7.

## 3. Ways to reach the requested amount R (advisory, for counter-offers)

Which path applies depends on the binding limit at R. Each one is closed-form, O(1), or a
binary search:

| Limit that binds | Path | Formula |
|---|---|---|
| Repayment capacity (FOIR) | **Longer tenure** | t = smallest t ≤ T_max with principal_for_emi(E, r, t) ≥ R, if one exists |
| Repayment capacity (FOIR) | **Add a co-applicant's income** | extra income = (emi(R, r, T) + obligations) / FOIR cap − household income |
| Repayment capacity (FOIR) | **Close an existing loan** | the EMI freed by closing loans must be ≥ emi(R, r, T) − E |
| Property value (LTV) | **Higher own contribution** | R − L more paid by the borrower, or a property valued higher |
| Income multiple | **More income** | R / multiple − household income |
| Product maximum | none | — |

Choosing a path creates a workbench task ("borrower asks to be reconsidered for ₹R by …")
with all the figures, so staff can re-underwrite.

## 4. Pricing, fees and APR

* **Rate:** the decision's risk-priced rate, fixed for the option.
* **Processing fee:** 0.50% of the amount, minimum ₹3,000, maximum ₹10,000, plus 18% GST. This is
  an illustrative schedule; the real one comes from the lender's board-approved schedule.
* **Cash flows:** at t₀ the borrower receives amount − fee − GST; then n monthly EMIs.
* **IRR:** the monthly rate i solves Σ EMI / (1+i)^k = net disbursal. It's found by bisection
  between 0 and 5% a month over 80 iterations, so 80 × n operations, and a tolerance of 1e-12 is
  reached long before that.
* **APR:** 12 × i (the nominal annual rate, as in the KFS illustration).
* **Totals:** total interest = n × EMI − amount; total payable = n × EMI + fees.

## 5. Acceptance

* **What's stored:** one `offer_sets` row per approved application (options, the sanctioned
  terms, valid until, status). Acceptance records the chosen option's full terms and their
  SHA-256, the declaration text version, the user, the IP and user agent, and the time.
* **Accepting** in-sanction terms emits `offer.accepted`, which Feature 14 uses to issue the
  sanction letter and KFS.
* **Declining** withdraws the application through the state machine, with the reason
  "counter-offer declined".
* **Staff:** can add a custom option. It must be at or below the sanctioned amount and within
  [12, T_max], and is affordable-checked like the others.
* **Who sees it:** everything is visible to both staff and the borrower. These are the
  borrower's own terms, and they contain no internal detail.

## 6. As built

* **Code** (`app/offers/`):
  * `engine.py`: fees, APR by bisection, the `Frontier` (EMI capacity, caps, maximum tenure,
    binary-searched minimum tenure), `options` and `paths_to`.
  * `models.py`: `offer_sets` and `offer_acceptances`.
  * `service.py`, `router.py`.
* **Generation:** the offer set is built on `decision.approved` (or lazily on the first read),
  from the eligibility snapshot the decision used and the decision's priced rate.
* **Lapsing:** new state-machine action `lapse`, APPROVED → EXPIRED (system only).
  `sweep_expired()` runs on each read and accept attempt, and can be called by a scheduler.
* **Endpoints:**

  | Endpoint | Who |
  |---|---|
  | `GET /applications/{id}/offer` | borrower and staff |
  | `POST …/offer/accept` `{option_id, declaration_accepted}` | borrower; IP and user agent recorded |
  | `POST …/offer/decline` `{reason}` | borrower; withdraws the application |
  | `POST …/offer/review` `{path, note}` | borrower |
  | `POST …/offer/options` `{amount (₹), tenure_months}` | staff; within the sanction and affordable |

* **Events:** `offer.issued`, `offer.accepted` (with the terms and their SHA-256),
  `offer.declined`, `offer.review_requested`, `offer.expired`.
* **UI:** `OfferPanel` on the case page, for the borrower and staff.
  * A counter-offer banner with the binding limit.
  * The option table: amount, tenure, EMI, total interest, fees, APR with the rate, total payable.
  * Net disbursal shown before acceptance, the declaration checkbox, accept, and decline with a reason.
  * "To get the full amount" paths with "Ask us to reconsider".
  * A staff custom-option form.
* **Tests:** 13 new, 410 in total. They cover:
  * fees (minimum, maximum, GST);
  * APR equal to the nominal rate with no fees, and NPV ≈ 0 at the computed APR;
  * binary-searched minimum tenure equal to a linear scan over 60 random cases;
  * options all within the sanction, affordable and unique, with "least interest" minimal and
    "lowest EMI" at the maximum tenure;
  * every path formula;
  * the flow: issue on approval, accept (declaration, staff refused, unknown option, terms
    hash, event, no second accept), decline withdraws, review requests, custom option limits,
    lapse after validity, access.
* **Browser check (Rahul, NIR-2026-000001, approved ₹45 L at 8.55%):**
  * Five options from 5 yr 9 mo (least interest, EMI ₹82,784) to 24 years (lowest EMI ₹36,829).
  * Fees ₹10,000 + ₹1,800 GST, so ₹44,88,200 is paid out.
  * APRs from 8.58% to 8.65%, against the 8.55% rate.
  * As rahul.sharma, the approved terms were accepted with the declaration (EMI ₹39,195,
    APR 8.59%). The offer is ACCEPTED and the staff view shows the acceptance and the terms hash.
