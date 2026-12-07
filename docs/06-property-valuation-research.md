# Feature 6 — Property Valuation and Technical/Legal Checks: Research and Design

Status: **built, tested and verified** — see "As built" at the end.

Features 1 and 5 size the loan on the **declared** property value. Feature 6 replaces that
with a **verified collateral value**, using:
- an automated valuation (AVM) from comparable transactions;
- the government circle rate (ready reckoner) as a floor and sanity check;
- independent valuer reports as RBI requires;
- project / RERA, title and existing-charge checks.

The verified value flows into Feature 5 automatically: the eligibility input hash changes, so a new snapshot is created.

---

## 1. What this feature does

| # | Capability |
|---|---|
| 6.1 | **Geo-locate the property**: project registry (simulated, like MahaRERA) gives the exact location for builder projects; otherwise the PIN-code centroid. |
| 6.2 | **AVM from comparables**: the k nearest recent registered transactions of the same property class are **adjusted** for time (city price index), size, age and floor. The estimate is their similarity-weighted median rate × area. |
| 6.3 | **Confidence and range**: weighted dispersion of the adjusted comparables plus a calibrated error band (split-conformal residuals per city) gives a P10–P90 range and a confidence grade. |
| 6.4 | **Circle-rate check**: ready-reckoner rate × area. If the agreement value is **below** the circle rate (beyond the 10 % tax tolerance), it is flagged for under-reporting. The circle value is also a sanity floor for the AVM. |
| 6.5 | **Inflation / collusion check**: an agreement value more than 15 % above the AVM's upper band is flagged as possible over-valuation (fraud signal, **staff-only**, handed to Feature 8). |
| 6.6 | **Valuer workflow** (RBI HFC Directions): loan ≥ ₹50 L needs 2 reports (≥ 1 independent); loan ≥ ₹75 L or property ≥ ₹1 Cr needs 2 independent reports. The **lower** value is used. Valuers are assigned from an empanelled panel by rotation with conflict checks (not linked to the builder or applicants; not used on the same project too often). A gap of more than 15 % between reports or vs the AVM triggers a third report or review. |
| 6.7 | **Project / RERA check**: registration found, valid (not lapsed or revoked), promoter matches builder name, project approved-for-funding (APF) status, construction progress %. |
| 6.8 | **Title and charge checks (simulated)**: encumbrance certificate (13–30 years of transfers), CERSAI search for existing mortgages, title holders vs applicants. |
| 6.9 | **Collateral value for LTV** = min(agreement value or declared value, lower valuer value), with the AVM as a cross-check. The case gets a `collateral` block; Feature 5 uses it instead of the declared value; event `property.valued` triggers recompute. |
| 6.10 | **Realisable and distress values**: realisable value (market × policy haircut) and forced-sale value, for Feature 7 (LGD) and Feature 15 (monitoring). |

---

## 2. Regulatory and policy basis

| Item | Value | Basis |
|---|---|---|
| Two valuations, lower one used | Loan ₹50–75 L: 2 reports, ≥ 1 independent. Loan ≥ ₹75 L: 2 independent. Property ≥ ₹1 Cr: 2 independent. | RBI Master Direction – HFC (Reserve Bank) Directions, 2021, para on valuation of properties. RBI has penalised HFCs for breaches. |
| Independent valuer | No direct or indirect interest; empanelled; rotation | Same Direction; lender valuation policies |
| LTV on cost excluding stamp duty / registration (included only for loans ≤ ₹10 L) | Feature 1 rule, unchanged | RBI housing-loan LTV circulars |
| Circle-rate tolerance | Agreement may be up to 10 % below the stamp-duty value without tax consequence | Income-tax Act ss. 43CA / 50C / 56(2)(x) (10 % safe harbour) |
| Over-valuation tolerance | Agreement > AVM P90 × 1.15 → flag | Lender policy (demo assumption) |
| Valuer divergence | > 15 % between the two reports → third valuation | Common lender practice (demo assumption) |
| Realisable / distress haircuts | 90 % / 75 % of market (residential), 80 % / 65 % (commercial) | Lender policy assumptions, labelled as such |
| RERA | Projects > 500 m² or > 8 units must be registered | RERA Act 2016, s. 3 |

---

## 3. Efficiency research: choices and costs

### 3.1 Spatial search for comparables
| Option | Query cost | Notes |
|---|---|---|
| Scan all transactions, haversine each | O(n) | 1 lakh rows ≈ 100 ms in Python. Too slow per request. |
| SQLite R*Tree | O(log n + m) | SQLite only. No direct PostgreSQL equivalent without PostGIS. |
| **Geohash prefix ranges on a B-tree index** | **9 × O(log n) + m** | Portable (SQLite and PostgreSQL). Precision 6 ≈ 1.2 × 0.6 km cells. Query the cell plus its 8 neighbours as range scans `geohash >= p AND geohash < p || '~'`. Widen to precision 5 (≈ 4.9 km) only if fewer than k results. |

**Chosen:** geohash-6 column with index `(property_class, geohash, sale_date)`. Candidates are filtered by class and recency in the index, then exact haversine distance on only m candidates (typically tens to hundreds), then top-k with `heapq.nsmallest`: **O(m log k)**.

### 3.2 Adjustment and estimate
- **Time adjustment:** a city-month price index (HPI) as a dict. Adjusted rate = rate × HPI(now) / HPI(sale month): O(1).
- **Hedonic adjustments:** size (−3 % per doubling of area: larger units have a lower ₹/sqft), age (−1 %/yr up to 30 %), floor (+0.5 %/floor up to 10 %). All closed-form, O(1) per comparable.
- **Weights:** w = 1/(1 + d/500 m) × recency (half-life 12 months) × size similarity.
- **Weighted median** of the adjusted rate is robust to one bad comparable: O(k log k), k = 15.
- **Dispersion:** weighted IQR of adjusted rates / median, giving the confidence grade (HIGH < 10 %, MEDIUM < 20 %, else LOW; also LOW if k < 5 or the nearest is > 3 km).

### 3.3 Calibrated range (conformal)
- An offline job (run at seed time and nightly) does leave-one-out on a sample of transactions per city. It predicts each from its neighbours and stores |log error| quantiles (q80, q90) in `avm_calibration`.
- At request time the range is estimate × exp(±q80), giving P10–P90: **O(1)**.
- This follows "spatially weighted conformal prediction" for AVMs. Even without that refinement, split-conformal intervals have guaranteed coverage under exchangeability.

### 3.4 Lookup tables
- Circle rates: `(state, city, locality/pincode, class) → ₹/sqft`, a primary-key lookup: O(1).
- Project registry: `(state, registration no.)`, plus a normalised project-name index for when only the name is known: O(log n).

### 3.5 Caching and recompute
- A valuation is stored as `property_valuations` rows (kind AVM / VALUER / CIRCLE) with an inputs hash.
- The AVM is recomputed only when the address, area, type or age change, or when the comparables index version changes.
- `property.valued` is emitted only when the **collateral value** changes, so Feature 5 recomputes once.

### 3.6 Storage
| Table | Purpose |
|---|---|
| `market_transactions` | Synthetic registered sales: city, locality, pincode, lat, lon, geohash, class, area, floor, age, price, sale_date. Index `(property_class, geohash, sale_date)`. |
| `price_index` | (city, month) → index |
| `circle_rates` | (state, city, pincode, class) → ₹/sqft |
| `projects` | RERA registry simulation: reg no., name, promoter, location, status, expiry, APF flag, progress %, units |
| `valuers` | Panel: name, firm, independent flag, linked builders, active |
| `property_valuations` | Application, kind, valuer, value, rate, range, confidence, comparables JSON, inputs hash, status (ASSIGNED / SUBMITTED), created / submitted |
| `property_checks` | Application, check (RERA / TITLE / CERSAI / CIRCLE / INFLATION / VALUER_GAP), result, detail JSON |
| `avm_calibration` | (city, class) → q80, q90, n |

---

## 4. API
| Method | Path | Purpose |
|---|---|---|
| POST | `/applications/{id}/property/valuation` | Staff: run AVM + circle + RERA + title/CERSAI checks; assign required valuers |
| GET | `/applications/{id}/property` | Borrower: status summary. Staff: full valuation, comparables, checks, collateral value |
| POST | `/valuations/{id}/report` | Valuer (role `valuer`): submit value, rate, area found, construction stage, remarks |
| GET | `/valuer/assignments` | Valuer: own assignments only |
| GET | `/applications/{id}/property/comparables` | Staff: comparables with adjustments (map/table) |

## 5. Tests (planned)
- Geohash encode/neighbours correctness; the kNN result equals a brute-force haversine top-k on 1 lakh rows; query time under 50 ms.
- Adjustments (time, size, age, floor) and the weighted median; one outlier does not move the estimate.
- Confidence grades; conformal range coverage on held-out synthetic data (~80 %).
- Circle-rate under-reporting flag at 10 % tolerance; inflation flag; both staff-only.
- Valuer count by RBI threshold (₹49 L → 1, ₹60 L → 2 with 1 independent, ₹80 L → 2 independent, property ₹1.2 Cr → 2 independent); conflict exclusion; rotation; lower value used; > 15 % gap triggers a third report.
- RERA: valid, lapsed, promoter mismatch, unregistered; CERSAI existing charge; title holder mismatch.
- Collateral = min(agreement, lower valuation); `property.valued` triggers an eligibility recompute that binds on the new LTV.
- Access: a valuer sees only their own assignments; borrowers never see flags or comparables.

---

## Sources
- RBI Master Direction – NBFC – Housing Finance Company (Reserve Bank) Directions, 2021: https://rbidocs.rbi.org.in/rdocs/notification/PDFs/MD10007CE48ADE2FB4BF981444FE1349E3B71.PDF · copy: https://fidcindia.org.in/wp-content/uploads/2020/05/RBI-17-02-21-HFC-MASTER-DIRECTIONS.pdf
- Enforcement example (two independent valuations ≥ ₹75 L): https://theprint.in/economy/rbi-imposes-penalties-on-three-housing-finance-companies-for-non-compliance-with-directions/2257055/
- HFC valuation policy example: https://www.starhfl.com/wp-content/uploads/2024/08/Valuation-Policy.pdf
- AVM methods (comparables / hedonic / kNN): https://en.wikipedia.org/wiki/Automated_valuation_model · https://dna.firstam.com/insights-blog/avm
- Conformal prediction for AVMs: https://arxiv.org/pdf/2312.06531
- Circle rates vs market in India: https://indiapost.org/property-valuation-india

---

## As built

**Code:** `backend/app/property/`
- `geo.py`: geohash, neighbours, haversine. No dependencies.
- `avm.py`: comparable search, adjustments, estimate, calibration.
- `seed.py`: the synthetic market, circle rates, RERA projects and valuer panel.
- `service.py`: the workflow.
- `router.py`: the endpoints in section 4.
- `policy.py`: every number in section 2, versioned (`valuation-2026.12.1`).
- UI:
  - `PropertyPanel.tsx` on the case page.
  - `ValuerPage.tsx` at `/valuer`, behind a new `valuer` role that is not staff.
  - The eligibility card shows "Property value used" with its basis.

**Design changes made during the build:**

| Planned | Built | Why |
|---|---|---|
| Search precision 6, widen to 5 when fewer than k results | **Start at precision 7 (about 150 m) and widen until the k-th neighbour is inside the radius the 3x3 block is guaranteed to cover** | Two reasons. Stopping as soon as k candidates exist is not guaranteed to be the exact k nearest. And dense city centres read thousands of rows at precision 6. Measured on 1 lakh sales: 52 ms became **30 ms** per valuation. A test checks the result against brute-force haversine top-k. |
| Confidence from the weighted IQR | **Robust log spread: 1.4826 × median absolute log deviation** of the adjusted rates. HIGH below 10 % (with at least 10 comparables, the nearest within 1.5 km); MEDIUM below 18 % | With 15 comparables, a weighted IQR jumps when two comparables carry most of the weight. A Powai case gave 25 % "spread" on data with 8 % noise. |
| Seed reference data at startup | **Lazy seeding on the first valuation**; size set by `NIRNAY_MARKET_SEED_PER_LOCALITY` (400 in dev, 150 in tests) | Every test gets a fresh database; most never touch property. |
| Calibration job | Computed lazily per (city, segment) on first use and stored in `avm_calibration`: leave-one-out on 120 sales | About 0.3 s once, then O(1). |
| Collateral = lower valuer value | Plus: **capped at the agreement value** for purchases. With three reports, the lower of the two closest values. Status PROVISIONAL (AVM only), FINAL, or REVIEW (valuer more than 20 % from the AVM) | Lenders never lend on more than the price paid. A third report settles a disagreement without letting one outlier decide. |
| Valuer reports via document upload | A **valuer portal** (role `valuer`) with a structured report: value, measured area, construction stage, remarks | The report comes in as structured data, not something to OCR. The valuer sees only property data: no income, credit or identity data (tested). |
| — | Floor read from the unit number ("Unit 1203" gives floor 12); staff can enter area and floor from the site visit | The Feature 1 form makes area optional. |

**Privacy and fraud signals:**
- Circle-rate under-reporting, over-valuation, CERSAI charges, valuer divergence and AVM gaps are **staff-only**.
- Borrowers see the stage, visit status, location, area, RERA and title results, and the accepted value.
- Valuers see only their own assignments. Anyone else filing a report on an assignment gets 404; borrowers get 403.

**Measured:**
- AVM on 1 lakh registered sales: **30 ms** per valuation, including the price index and calibration lookups.
- Seeding 5,200 sales: 0.2 s.
- Accuracy: within 6 % of the generating model for 4 localities.
- Calibrated 80 % band: ±10.7 % in Pune.
- Held-out coverage: 70–92 % required, about 80 % observed.

**Tests: 23**, in `tests/test_property.py`. They cover:
- Geohash: known vector, neighbours, cell size, distance.
- kNN: equals brute force for 12 random subjects.
- AVM: within 6 % of the truth for 4 localities; one 10× outlier moves the median by less than 5 % (a mean would move more than 30 %); conformal coverage; no estimate when comparables are too few; 1-lakh speed.
- RBI report counts (₹49 L, ₹60 L, ₹80 L, property ₹1.2 Cr); floor parsing.
- Full Green Meadows flow:
  - All checks pass.
  - The builder-linked valuer is excluded; one in-house and one independent valuer are assigned.
  - Valuers see only their assignments; a wrong valuer gets 404; a second report gets 409.
  - Final collateral is capped at the agreement value; realisable and distress values are set.
  - Eligibility recomputes on `property.valued`.
- A low valuation makes LTV bind (₹48 L PARTIAL) and flags AVM_GAP.
- Divergent reports order a third, independent report; the lower of the two closest values is used.
- An ₹80 L loan gets two independent valuers.
- Under-reported agreement is flagged and staff-only; inflated agreement is flagged.
- A lapsed RERA project with an existing CERSAI charge; promoter mismatch; unknown project.
- Missing area: no AVM, valuers still assigned.
- Rotation; access rules; idempotent re-run.

**Verified in the browser (NIR-2026-000001):**
1. Underwriter entered 1,000 sq ft and pressed Start valuation. Results:
   - AVM ₹99,17,230 (₹9,917/sq ft), HIGH confidence, range ₹89.1 L–₹1.10 Cr.
   - Located at the RERA project; floor 12 read from "Unit 1203".
   - RERA valid until 30 Jun 2029, 45 % built, approved for funding; title pre-verified.
   - No CERSAI charge; at or above the circle rate; consistent with the market.
   - One in-house valuer assigned (₹45 L loan).
   - Provisional collateral capped at the ₹75 L agreement value.
2. Eligibility recomputed with trigger "property valued".
3. Valuer `tech.patil` saw only the property and filed ₹96 L, 1,000 sq ft, 45 % built.
4. Collateral became FINAL; AVM_GAP passed.
5. Borrower: "Valuation complete", visit status, four neutral checks, accepted value ₹75,00,000.

**Not real yet:**
- Registered-sale data, circle rates, RERA, CERSAI and title search are simulators with fictional projects and valuers.
- Production needs state IGR / data-vendor feeds, the state ready-reckoner, RERA portal APIs, the CERSAI search API and a panel-advocate workflow.

**Hands over to later features:**
- Feature 7 (LGD): realisable and distress values.
- Feature 8: the staff-only valuation flags and valuer–builder links.
- Feature 9: moves `policy.py` into managed rules.
- Feature 14: construction stage for tranche disbursement.
