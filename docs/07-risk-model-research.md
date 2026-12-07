# Feature 7 — Credit risk model (PD, LGD, expected loss) — research

Goal: for every application, a **probability of default (PD)**, a **loss given default (LGD)**,
the **exposure at default (EAD)** and the **expected loss (EL = PD × LGD × EAD)**, with a risk
grade, reason codes an underwriter can read out to a borrower, and a model card an auditor can
check. It must recompute itself when bureau, income or valuation data change (Features 4–6),
cost almost nothing per case, and never be a black box.

## 1. What the regulator and the business need

| Need | Source | Consequence for the design |
|---|---|---|
| Explainable decisions; reasons for rejection must be communicated | RBI Fair Practices Code for HFCs (Master Direction – NBFC-HFC, 2021, §ch. VII); RBI Digital Lending Directions 2025 | Every score must decompose into named, additive parts; top reasons must map to plain-language text. |
| Model risk management: documented development, validation, monitoring | RBI draft/final model-risk guidance for REs (2024–25), Basel “SR 11-7”-style practice | Model artefact stored with version, training sample, metrics (AUC/Gini, KS, calibration), bins and WoE; reproducible from a seed. |
| No discriminatory variables | Fair lending practice; DPDP Act 2023 purpose limitation | No gender, religion, caste, marital status, pincode-as-proxy or name in the model. Only credit behaviour, affordability, collateral, employment type. |
| PD on a 12-month horizon, 90+ DPD definition | RBI IRACP (NPA = 90 days overdue) | Target = “90+ DPD within 12 months of disbursal”. |
| Collateral-driven loss for secured home loans | SARFAESI enforcement, Feature 6 distress value | LGD from the distress value, recovery costs and the time to recover, not a flat number. |

## 2. Options considered

| Approach | Accuracy | Explainability | Data need | Scoring cost | Verdict |
|---|---|---|---|---|---|
| Expert rules only (points by judgement) | low, uncalibrated | high | none | O(c) | No PD; cannot be validated. |
| **WoE logistic scorecard** | good (Gini 0.55–0.75 on retail books) | **additive points per characteristic; reason codes are exact** | 10³–10⁵ loans | **O(c · log b)** | **Chosen.** Industry standard for Indian retail lending (CIBIL-style); monotone by construction. |
| Gradient-boosted trees (XGBoost/LightGBM) + SHAP | +2–5 Gini points | needs SHAP (O(T·L·D) per case), less stable reason codes | 10⁵+ | O(T·D) | Kept as a future challenger once real performance data exists. |
| Neural nets | similar to GBM on tabular data | poor | 10⁶ | — | Rejected. |

`c` = characteristics (10), `b` = bins per characteristic (≤ 7), `T` trees, `D` depth.

A scorecard is a logistic regression on Weight-of-Evidence-encoded bins. Scoring is a table
lookup per characteristic (binary search over ≤ 7 edges) and a sum: ~10 lookups, microseconds,
O(c) memory for the card. The PD of the summed score is closed-form.

## 3. The model

### 3.1 Target and data

No real performance data exists in this prototype, so the model is trained on a **seeded
synthetic portfolio** (60,000 loans) generated from a latent credit-quality factor with realistic
marginal distributions (bureau score centred near 740, most FOIR 30–60 %, LTV 50–90 %, ~22 %
self-employed, ~12 % new-to-credit) and a *known* true default process with non-linearities
(e.g. risk rises sharply above 90 % card utilisation and above 60 % FOIR). Portfolio 12-month
90+ DPD rate ≈ 2.5 %, in line with listed HFC home-loan books (GNPA 1–3 %).

Because the generator is known, tests can check that the fitted model recovers the right *shape*
(monotone WoE, sensible signs) and discriminates well on a 30 % hold-out. Replacing the generator
with the lender’s real booked-loan table is a data swap, not a code change.

### 3.2 Characteristics (no protected attributes)

| # | Characteristic | Bins | Source |
|---|---|---|---|
| 1 | Bureau score (primary) | no hit · < 650 · 650–699 · 700–749 · 750–799 · ≥ 800 | F4 credit report |
| 2 | Worst DPD in 24 m (all applicants; written-off/settled → worst bin) | 0 · 1–29 · 30–59 · 60–89 · 90+ / derogatory | F4 tradelines |
| 3 | Enquiries in 6 m (primary) | 0 · 1–2 · 3–4 · 5+ | F4 |
| 4 | Card utilisation | no cards · < 30 % · 30–60 % · 60–90 % · > 90 % | F4 |
| 5 | Credit vintage (oldest account) | no hit · < 12 m · 12–36 · 36–84 · 84+ | F4 |
| 6 | FOIR after the new EMI | unknown · < 35 % · 35–45 · 45–55 · 55–65 · ≥ 65 % | F5 |
| 7 | LTV (loan ÷ collateral value) | unknown · < 60 % · 60–70 · 70–75 · 75–80 · 80–85 · ≥ 85 % | F5 + F6 |
| 8 | Income evidence confidence | HIGH · MEDIUM · LOW · NONE | F5 |
| 9 | Bounced payments in 6 m | 0 · 1 · 2+ | F4 ledger via F5 |
| 10 | Employment type | salaried · self-employed professional · self-employed business · pensioner/other | F1 |

Bins are **business-defined** (auditable, stable across retrains) and then made **monotone**
automatically: after computing WoE, any adjacent pair that breaks the expected direction is
merged (pool-adjacent-violators, O(b²) per characteristic, b ≤ 7). “Missing/no hit” is its own
bin with its own WoE — missing data is information, not an error.

WoE with Laplace smoothing (0.5 per cell) so empty bins stay finite:

    WoE_i = ln( (good_i + 0.5) / (G + 0.5·b) ) − ln( (bad_i + 0.5) / (B + 0.5·b) )
    IV    = Σ (dist_good_i − dist_bad_i) · WoE_i

Characteristics with IV < 0.02 would be dropped (none are).

### 3.3 Fit

Logistic regression of default on the 10 WoE columns, fitted by **iteratively re-weighted least
squares** (Newton–Raphson) with a tiny ridge (λ = 10⁻⁶) for stability:
O(iter · n · c²) ≈ 8 × 42,000 × 100 → a few milliseconds with NumPy. Expected signs: every
coefficient negative (higher WoE = more goods = lower default); a positive coefficient would
make points run the wrong way and fails a test.

### 3.4 Score scaling and PD

Points-to-double-the-odds scaling (CIBIL-like range): **600 points at good:bad odds 50 : 1,
20 points doubles the odds.**

    factor = 20 / ln 2,   offset = 600 − factor · ln 50
    points_ij = round( (−β_j · WoE_ij − α / c) · factor + offset / c )
    score = Σ_j points_ij,   PD = 1 / (1 + exp((score − offset) / factor))

The PD is computed from the **integer** score, so “the score is the sum of the points on the card”
holds exactly and the PD is a pure function of it.

### 3.5 Master scale (risk grades)

| Grade | PD from | to |
|---|---|---|
| A1 | 0 | 0.25 % |
| A2 | 0.25 % | 0.5 % |
| B1 | 0.5 % | 1 % |
| B2 | 1 % | 2 % |
| C1 | 2 % | 4 % |
| C2 | 4 % | 8 % |
| D | 8 % | 16 % |
| E | 16 % | 100 % |

Doubling bands are stable under recalibration. The grade is found by binary search over 7 edges.

### 3.6 Reason codes

For each characteristic, *points lost* = best possible points − points received. The four
characteristics with the largest loss (> 0) are the reasons, each with a plain-language message
per bin (“Recent missed payment of 30–59 days on a credit account”). This is exact for an
additive model — no approximation like SHAP is needed — and costs O(c log c).

### 3.7 Validation (stored on the model card)

* **AUC / Gini** (Gini = 2·AUC − 1) on the hold-out, rank-based in O(n log n).
* **KS** — max distance between cumulative good and bad score distributions, O(n log n).
* **Calibration** — hold-out deciles: mean predicted PD vs observed default rate, and the Brier score.
* **Information value** per characteristic and the full bin table (counts, bad rate, WoE, points).
* **Score distribution baseline** (deciles of the training score) for Feature 15’s PSI drift check.

Acceptance (tests): Gini ≥ 0.5, KS ≥ 0.35, every characteristic monotone where ordinal,
all β < 0, calibration error of the hold-out mean PD within 20 % relative of the observed rate.

## 4. LGD and EAD

**EAD.** A home loan is a fully committed term loan: EAD = the amount offered (Feature 5), or
the amount requested if no offer exists; for under-construction property the undisbursed part is
committed, so the credit conversion factor is 100 %.

**LGD** — workout approach with a downturn collateral value:

    claim       = EAD · (1 + r · 0.5)                     six months of unpaid interest before default
    recovery    = min(claim, distress · (1 − costs)) / (1 + r)^t
    LGD_sale    = max(0, 1 − recovery / EAD)
    LGD         = max(floor, (1 − cure) · LGD_sale + cure · cure_loss)

| Parameter | Value | Why |
|---|---|---|
| Collateral | **distress value** from Feature 6 (residential 75 % of market) | downturn value, not market value |
| No Feature 6 valuation yet | declared value × 0.75 × 0.85 | 15 % extra haircut for an unverified value |
| Recovery costs | 8 % | legal (SARFAESI notices, DRT), auction, brokerage |
| Time to recover t | 2.5 years | typical SARFAESI possession + auction timeline |
| Discount rate r | the loan rate | economic LGD |
| Cure rate | 30 % | share of 90+ DPD home loans that return to regular payment |
| Cure loss | 2 % | arrears interest and collection cost on cured loans |
| Floor | 10 % | Basel IRB retail residential floor |

Also reported: downturn LTV = EAD ÷ distress value. **EL = PD × LGD × EAD**, shown in rupees and in
basis points of EAD (the annual risk cost a price must cover — used by Feature 13 counter-offers).

## 5. Storage, triggers and complexity

* `risk_models` — one row per model version: spec hash, artefact JSON (bins, WoE, points, β,
  metrics), built once at startup if missing (≈ 0.3 s) and cached in memory.
* `risk_assessments` — content-addressed snapshots like Feature 5: SHA-256 of the canonical inputs
  (characteristic values + EAD/LGD inputs + model version); unchanged hash → O(1) reuse.
* Triggers: the same data events as eligibility plus `property.valued`; the risk `flush` runs
  **after** the eligibility flush in the same relay batch (registration order), so a burst of
  events costs one eligibility and one risk recompute per application. Inputs are read from the
  latest eligibility snapshot, which is itself hash-cached.
* Per assessment: O(a · t) to read bureau rows already summarised by Feature 4, O(c log b) to
  score, O(1) LGD. Memory O(c · b) for the card.

## 6. Access

Risk outputs are **staff only** (like fraud signals and income breakdowns): the borrower API
returns 403. The decision letter (Feature 10/12) will carry the reason texts, not the score.

## 7. Out of scope / next

Rules and knock-outs (Feature 9), the decision itself (Feature 10), fraud (Feature 8),
behavioural scores and drift monitoring (Feature 15 uses the stored baseline).

## 8. As built

* `app/risk/policy.py` — characteristics, bins, scaling, master scale, LGD parameters.
  `synth.py` — seeded 60,000-loan portfolio; signal weights tuned so the hold-out Gini is
  realistic (a first cut gave 0.875, which no real home-loan scorecard reaches).
  `scorecard.py` — binning, pool-adjacent-violators merge, WoE, IRLS, integer points, AUC/KS
  (mid-rank ties), deciles, Brier, score baseline; `score()` for a single case.
  `lgd.py` — workout LGD and EL. `service.py` — inputs, hash-cached snapshots, events. `router.py`.
* **Model (risk-pd-2026.12.1):** hold-out Gini 0.706 (AUC 0.853), KS 0.554, mean PD 2.52 % vs
  2.44 % observed, Brier 0.021. 10 IRLS iterations, all β < 0, all ordinal bins monotone with no
  merges needed. Training takes about 0.5 s, once per process; the artefact is stored in
  `risk_models` and cached in memory. Scoring takes under 0.5 ms per case.
* **Endpoints (staff only, the borrower gets 403):** `GET /applications/{id}/risk`,
  `/risk/history`, `GET /risk/model`.
* **Events:** the service subscribes to the eligibility triggers. Its flush runs after the
  eligibility flush, and each new snapshot emits `risk.assessed` (for Feature 10).
* **UI:** `RiskCard` on the case page, staff only. It shows the grade tile, score, PD, LGD and EL,
  the top 4 reasons with the points lost, a scorecard table with bars, the LGD workings, the
  model card (metrics, calibration deciles, master scale, bins) and the history.
* **Browser check on NIR-2026-000001:**
  * Grade A2, score 646, PD 0.40 %, LGD 11.09 %, EL ₹2,018 (4.5 bps of ₹45 L). The final
    valuation's ₹72 L distress value gives a 62.5 % downturn LTV.
  * Top reason: a 30–59-day delay in the last 24 months (−34 pts).
  * A cached GET takes 18 ms. Tests: 23 new, 286 in total.
