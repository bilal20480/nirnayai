# Feature 3 — KYC and Identity Verification: Research and Design

Status: **built and tested** (see §8).
Builds on Feature 1 (applicants, PAN blind index, Aadhaar vault, consents) and Feature 2
(document pages, extracted fields, masked Aadhaar images).

---

## 1. What this feature does

| # | Capability |
|---|---|
| 3.1 | **Mobile OTP verification** for every applicant. This also proves each co-applicant's own consent (Feature 1 recorded consent on the primary applicant's device). |
| 3.2 | **PAN verification** in the Protean (NSDL) Online PAN Verification format. Returns PAN status, name match Y/N, DOB match Y/N and Aadhaar-PAN link status (operative/inoperative). |
| 3.3 | **Aadhaar e-KYC** (OTP based, through a licensed KYC provider). Returns name, DOB, gender, address and photo. Only the last 4 digits and the vault reference are kept. |
| 3.4 | **DigiLocker pull** of issued PAN / Aadhaar documents. These are "equivalent e-documents" under RBI KYC rules and need the `DIGILOCKER` consent from Feature 1. |
| 3.5 | **CKYC search and download** (CKYCRR API v1.3). Search by PAN gives a masked CKYC number; download needs the customer's OTP (CERSAI communique 2025/02). |
| 3.6 | **Face match**: a live selfie compared with the photo from e-KYC / DigiLocker / CKYC, or the ID document uploaded in Feature 2. |
| 3.7 | **Liveness check**: an active challenge (random head-pose sequence, bound to a one-time nonce). This defends against photos and replayed video. |
| 3.8 | **Identity consistency**: name, DOB, gender and address compared across application, PAN, e-KYC, CKYC and documents, with a score per source. |
| 3.9 | **Sanctions screening** against the UNSC consolidated list (UAPA s.51A) and the MHA UAPA schedules, plus a PEP self-declaration. |
| 3.10 | **KYC risk category** (low / medium / high) and the periodic re-KYC due date (2 / 8 / 10 years). |
| 3.11 | **KYC status per applicant and per case**, a staff review queue for edge cases, and events for later features (risk, fraud, decision). |

**Out of scope:** V-CIP video KYC with a live officer (it needs a staffed video desk and recording infrastructure). The design leaves a `VCIP` method slot for it.

---

## 2. Rules that shape the design

| Source | Requirement | Design response |
|---|---|---|
| Protean Online PAN Verification (API v1.2) | Response gives `pan_status` (E / N / …), `name` Y/N, `dob` Y/N, `seeding_status` (Aadhaar link). It does **not** return the holder's name. | We send the name and DOB from the application and store the Y/N answers. An **inoperative PAN** (not linked to Aadhaar) is a HIGH finding. |
| CKYCRR communique CKYC/2025/02 (Apr 2025) | Individual record download needs an OTP sent to the CKYC-registered mobile (API v1.3, v1.2 switched off 31 May 2025). Search output masks the 14-digit KYC number. | Two-step download: initiate, then submit the OTP. If the borrower doesn't get the OTP (changed mobile), fall back to Aadhaar e-KYC or DigiLocker. |
| RBI KYC Directions 2025 (entity-specific, replaced the 2016 MD on 28 Nov 2025) | Risk categorisation low/medium/high, reviewed at least every 6 months. Periodic KYC update every 2 / 8 / 10 years (high / medium / low). | `kyc_profiles.risk_category` + `rekyc_due_on`, computed by a rules table and recalculated on every KYC event. |
| RBI V-CIP FAQ Q20 | Liveness is required for video KYC, but **specific gestures (blink, smile) are not mandatory**. Customer needs must be accommodated. | The active head-turn challenge is one liveness method. An **assisted path** (staff review of the capture) exists for customers who cannot do it. |
| UAPA s.51A + UAPA Order (2021, amended 2024) + KYC Directions para 51 | No account for anyone on UNSC lists circulated by MEA/RBI. Also screen against MHA UAPA schedules. Update **on every circular**, not on a calendar. | Versioned watchlists. A list update triggers **delta screening** (new entries × all customers) instead of re-screening everything. A true match freezes the case and needs a compliance officer. |
| Aadhaar Act / UIDAI Circular 14 of 2025 | Full Aadhaar numbers only in the vault; e-KYC XML is "connected data". | The e-KYC response is reduced to the fields we need. The raw XML/photo is encrypted in the blob store under the vault rules; the loan database keeps the last 4 digits + vault reference. |
| DPDP Act | Biometric data is personal data; collect only what the stated purpose needs. | Face **embeddings are never stored**, only the match score and the encrypted selfie under KYC retention. Embeddings are recomputed on demand (15 ms). |

---

## 3. Efficiency research: choices and costs

### 3.1 Provider calls: cached and safe to retry
- Every external check (PAN, e-KYC, CKYC, DigiLocker) goes through a `Provider` interface with a **timeout (5 s)**, **2 retries with jitter** on network errors only, and an **idempotency key** per request.
- **Result cache keyed by blind index.** PAN verification results are cached for 30 days by `HMAC(PAN) + HMAC(name) + DOB`. A second application by the same person, or a page reload, costs **O(log n) and ₹0** instead of another paid API call (vendors charge per call).
- **Circuit breaker:** after 5 consecutive failures, a provider is short-circuited for 60 s and the UI offers the next method (e.g. DigiLocker instead of CKYC). Cost O(1).
- **Simulators** are the default in dev and test. They are deterministic and behave like the real APIs (statuses, OTP steps, failures) using the documented response formats. Real vendor adapters (Protean, a KUA/KYC partner, DigiLocker partner, CKYCRR) plug in by config.

### 3.2 OTP
- A 6-digit code from `secrets`. Only **HMAC-SHA256(code, per-challenge salt)** is stored, never the code. Comparison is constant-time.
- TTL 5 min, max 5 attempts, 30 s resend cooldown, max 5 sends per mobile per hour (fixed-window counter row: O(1) per check).
- Challenge rows are indexed by `(purpose, subject, created_at)`: O(log n).

### 3.3 Face match: OpenCV YuNet + SFace (measured)
| Option | Licence | Verdict |
|---|---|---|
| InsightFace buffalo_l / ArcFace weights | **Non-commercial research only** | ❌ Cannot be used by a lender |
| DeepFace (wraps several models) | Inherits model licences; needs TensorFlow (no 3.14 path) | ❌ |
| **YuNet (MIT) + SFace (Apache-2.0)** via `cv2.FaceDetectorYN` / `cv2.FaceRecognizerSF` | Commercial-safe; ships with OpenCV 5.1 already installed | ✅ |

Benchmark on this laptop (public-domain official portraits, `_bench/face_bench.py`):

| Pair | Cosine similarity | Result at 0.363 |
|---|---|---|
| Same person, portraits years apart | 0.75 – 0.78 | match |
| Same person, **simulated ID-card photo** (120×150 px, greyscale, JPEG q35, re-photographed) vs portrait | **0.59** | match |
| Different people | 0.04 – 0.25 | no match |
| Speed | detect **7.9 ms** + embed **6.8 ms** per face | |

OpenCV's published SFace threshold is 0.363 (LFW 99.60 %). Policy bands:
- **≥ 0.45** → match.
- **0.363–0.45** → staff review.
- **< 0.363** → no match.

Each comparison is O(1) (128-d vector). No gallery search is needed: KYC is 1:1 verification, never 1:N.

### 3.4 Liveness: active challenge (no extra model)
- The server issues a **nonce + random sequence** of 2 poses out of {left, right, up, down}. The browser captures one frame per prompt (plus a neutral frame) within 30 s and sends them with the nonce (single use, 2 min TTL).
- The server checks:
  1. A face is present in every frame (YuNet).
  2. The **same identity** across frames (SFace ≥ 0.55).
  3. Each frame's **head pose matches the prompt**. Yaw and pitch are estimated from YuNet's 5 landmarks (nose offset relative to the eye-midpoint, normalised by inter-ocular distance): O(1).
  4. The frames differ: a static photo held up cannot turn its head.
- This defeats printed photos and pre-recorded video that doesn't know the random sequence.
- Passive anti-spoofing (MiniFASNet, Apache-2.0) is a later add-on. The published weights' training-data terms are unstated, so they need legal review before use (noted by several projects).

### 3.5 Sanctions screening: blocked fuzzy matching (measured)
- Names are normalised: lower-case, punctuation removed, common transliteration variants folded (Mohammed / Mohammad / Muhammad → muhammad, …), honorifics dropped.
- **Blocking index:** each token's 3-letter prefix + a consonant skeleton (catches Saeed / Sayeed) → list of watchlist entries. Very common keys (> 2 % of the list) are ignored when rarer keys exist (IDF-style).
- Scoring: `rapidfuzz` token-sort ratio + Jaro-Winkler on the best token alignment. **DOB / nationality / year of birth** decide between a potential match and a false positive.

| Watchlist of 1 lakh names | Blocked index | Brute force (rapidfuzz, C-optimised) |
|---|---|---|
| "Hafiz Mohammed Saeed" (listed) | **8 candidates, 0.6 ms**, score 100 | 171 ms |
| Reordered / respelled | 8 candidates, 0.1 ms, score 100 | 164–176 ms |
| Very common name "Rahul Sharma" | 5,224 candidates, 17 ms | 178 ms |

The real UNSC list is about 1,000 entries (+ aliases), so a check is effectively instant. Index build is O(L·t), about 0.3 s for 1 lakh names.

**Delta re-screening:** when a list update adds k entries, those k entries are screened against an index of **customer names** (same structure). Cost O(k·c), instead of re-screening every customer against the whole list, O(N·L).

### 3.6 Identity consistency
- Names from up to 6 sources are compared pairwise with the Feature 2 `name_score` (token-sort/set + initials). DOB is exact; YOB is used for older Aadhaar records; gender is exact.
- With s ≤ 6 sources this is O(s²) ≤ 15 comparisons, effectively constant. The result is a single **identity confidence** plus the list of disagreeing fields.

### 3.7 Storage
| Table | Purpose | Key index |
|---|---|---|
| `kyc_profiles` | One per applicant: status, method used, risk category, re-KYC due date, identity confidence, summary | UNIQUE(applicant_id); (status) |
| `kyc_checks` | Append-only log of each check (type, provider, request id, outcome, result JSON with PII encrypted or omitted, latency) | (applicant_id, check_type, created_at) |
| `otp_challenges` | Purpose, subject hash, code HMAC, salt, attempts, expires_at, consumed_at | (purpose, subject_hmac, created_at) |
| `rate_counters` | key, window_start, count | PK(key, window_start) |
| `provider_cache` | cache_key (blind), provider, result JSON, expires_at | PK(cache_key); (expires_at) |
| `liveness_sessions` | nonce, applicant, sequence, expires_at, used_at | PK(nonce) |
| `watchlist_entries` | list (UNSC / MHA), external ref, names (primary + aliases), DOB/YOB, nationality, list_version, active | (list, external_ref); (active) |
| `screening_results` | applicant, list_version, best score, candidates JSON, decision (CLEAR / POTENTIAL / CONFIRMED / FALSE_POSITIVE), reviewer | (applicant_id); (decision) |

---

## 4. KYC flow and status

```
NOT_STARTED → IN_PROGRESS → VERIFIED
                      ├──► NEEDS_REVIEW → VERIFIED | REJECTED     (staff)
                      └──► FAILED (retry another method)
```

**An applicant is VERIFIED when all of these hold:**
1. Mobile OTP verified.
2. PAN verified, status valid, name and DOB match.
3. At least one **proof of identity and address** verified: Aadhaar e-KYC, **or** DigiLocker-issued Aadhaar, **or** CKYC download, **or** an uploaded OVD verified in Feature 2 plus face match. The path is recorded as `kyc_method`.
4. Face match ≥ 0.45 against the method's photo, plus liveness passed.
5. Sanctions screening CLEAR.
6. Identity consistency ≥ 0.9.

**NEEDS_REVIEW when:**
- Face score 0.363–0.45.
- Name mismatch only on initials or order.
- A potential sanctions hit (it never auto-clears).
- PAN DOB mismatch with everything else consistent.
- The applicant was assisted on liveness.

**Hard fails:**
- PAN invalid, fake or deleted.
- A confirmed sanctions match: the case is frozen and a compliance alert is raised (UAPA freeze-and-report).
- Face score < 0.363 on two attempts.

**Risk category rules (data-driven):**
- **HIGH:** PEP, potential sanctions hit resolved as false positive, non-face-to-face KYC with review overrides, or high-risk geography.
- **MEDIUM:** self-employed with cash-intensive business, or NRI.
- **LOW:** everyone else.

`rekyc_due_on` = verified date + 10 / 8 / 2 years.

---

## 5. API (new)

| Method | Path | Purpose |
|---|---|---|
| GET | `/applications/{id}/kyc` | KYC status per applicant, next steps |
| POST | `/applicants/{aid}/kyc/mobile/otp` · `/mobile/verify` | Send / verify mobile OTP |
| POST | `/applicants/{aid}/kyc/pan` | Run PAN verification (cached) |
| POST | `/applicants/{aid}/kyc/aadhaar/otp` · `/aadhaar/verify` | Aadhaar e-KYC (provider OTP) |
| POST | `/applicants/{aid}/kyc/digilocker` | DigiLocker pull (consent required) |
| POST | `/applicants/{aid}/kyc/ckyc/search` · `/ckyc/download` · `/ckyc/verify` | CKYC v1.3 with OTP consent |
| POST | `/applicants/{aid}/kyc/liveness/start` | Nonce + pose sequence |
| POST | `/applicants/{aid}/kyc/liveness/complete` | Frames (images) → liveness + face match |
| POST | `/applicants/{aid}/kyc/screen` | Sanctions screening (also automatic) |
| POST | `/applicants/{aid}/kyc/review` | Staff decision on NEEDS_REVIEW with a reason |
| POST | `/admin/watchlists/{list}/import` | Load the UNSC XML / MHA CSV (staff admin); triggers delta screening |
| GET | `/dev/otp/{purpose}/{subject}` | **Dev/test only**: last OTP (replaces the SMS gateway); disabled when `env=prod` |

---

## 6. UI
- A **"Verify identity" step** on submitted cases, one card per applicant, guided in order:
  1. Mobile OTP.
  2. PAN check (automatic).
  3. Choose Aadhaar OTP / DigiLocker / CKYC.
  4. Selfie liveness with the camera, prompting "turn your head left…".
- Shows progress ticks, plain-language failures and the alternative method when a provider is down or the OTP doesn't arrive.
- Staff: a KYC review panel with source-by-source comparison (application vs PAN vs e-KYC vs CKYC), the face match score and both photos (masked as needed), screening candidates with "false positive / confirm" actions and a mandatory reason.

---

## 7. Tests (planned)
| Area | Tests |
|---|---|
| OTP | Wrong code, expiry, attempt limit, resend cooldown, hourly cap, code never stored in plain text |
| PAN | Valid, name mismatch, DOB mismatch, inoperative, fake; cache hit makes no provider call; circuit breaker opens and recovers |
| e-KYC / DigiLocker / CKYC | Happy paths, OTP failure, missing consent (403), masked CKYC id, Aadhaar last 4 vs vault |
| Face | Same person (incl. degraded ID photo) matches; different people don't; no face → clear error |
| Liveness | Correct sequence passes; static photo repeated fails; wrong order fails; reused or expired nonce fails; frames of two different people fail |
| Screening | Listed name, transliteration and reorder variants found; DOB disambiguates; delta screening after a list import finds an existing customer; blocked results equal brute force on a sample |
| Status | Each rule in §4; risk category and re-KYC date; staff review with reason; confirmed hit freezes the case |
| Performance | Screening 1 lakh entries, OTP and cache lookups at volume |

---

## Sources
- Protean Online PAN Verification API v1.2: https://tinpan.proteantech.in/downloads/online-pan-verification/downloads/PAN%20Verification%20API%20Integration%20document%20V1.2.pdf · https://tinpan.proteantech.in/services/online-pan-verification/pan-verification-overview.html
- CKYC OTP consent and API v1.3: https://complinity.com/legal-update/otp-based-consent-mechanism-in-ckyc-download-and-ckyc-api-version-upgrade--18028/ · https://think360.ai/in/blogs/ckyc-rolls-out-otp-based-kyc-access/ · https://www.billmart.com/blog/inside-ckycrr-2.0-search-consent-confidence-scores-and-the-new-api-architecture
- KYC Directions 2025, risk categories and re-KYC: https://www.kychub.com/blog/rbi-kyc-guidelines-compliance-checklist · https://www.befisc.com/fintechsherlock/re-kyc-periodic-kyc-updation/ · https://hyperverge.co/blog/rbi-kyc-guidelines/
- Face models: https://docs.opencv.org/4.13.0/d0/dd4/tutorial_dnn_face.html · https://www.insightface.ai/solutions/face-recognition-licensing · https://localai.io/docs/features/face-recognition/index.html
- Anti-spoofing: https://github.com/yakhyo/face-anti-spoofing · https://github.com/imam-db/facecheck/releases/tag/models-minifasnet-v1
- Sanctions: https://trackwizz.com/knowledge-hub/sanctions-screening-india-law-requirements/ · https://www.opensanctions.org/datasets/un_sc_sanctions/ · https://taxguru.in/rbi/rbi-updates-unsc-sanctions-list-entries-uapa.html
- Name screening: https://dev.to/quantumbreakz/fuzzy-name-matching-for-sanctions-screening-normalisation-transliteration-and-jaro-winkler-10gl · https://grimoire.fintechengineer.io/chapters/compliance-engineering/sanctions-screening-latency.html · https://github.com/Prafful-Vyas/sanctions-screening-engine


---

## 8. As built (December 2026)

**Code:** `backend/app/kyc/` contains:

| Module | Purpose |
|---|---|
| models | Database tables |
| otp | OTP, rate limiter, SMS gateway |
| providers | Simulators, cache, retry, circuit breaker; registry in `sim_registry.json` |
| face | YuNet + SFace |
| liveness | Active challenge |
| screening | Normalise / block / score; UN XML and CSV loaders |
| service, router | Logic and API |

Also: migration `2234e83a3fd7`; models in `backend/models/` (see its README; `scripts/fetch_models.py`).

**Changes from the plan, and why**

| Plan | Built | Why |
|---|---|---|
| Skip common blocking keys whenever rarer ones exist | Skip common keys only when **at least two** distinctive keys remain; otherwise use all keys. | A test showed recall loss for names made only of very common tokens. A test now asserts blocked ⊇ brute force. Still 0.1–0.3 ms per query at 1 lakh names. |
| `ON_HOLD` not in the Feature 1 lifecycle | Added `hold` / `release` actions (staff/system) to the state machine. | Needed for UAPA freeze-and-report on a confirmed match. |
| Liveness by camera only | Camera **plus** a photo-upload fallback (assisted path). Failure goes to officer review, never auto-reject. | RBI V-CIP FAQ: gestures not mandatory; accommodate customer needs. The browser pane here blocks cameras, which also exercised the fallback. |
| Risk category | HIGH when an officer overrides a review or a screening false positive exists, MEDIUM for self-employed business, LOW otherwise. Re-KYC 2 / 8 / 10 years. | Simple, explainable starting rules; Feature 9 will version them. |

**Measured**

| What | Result |
|---|---|
| Face | Detect 7.9 ms + embed 6.8 ms. Same person 0.75–0.78; degraded ID-photo pair 0.59; different people ≤ 0.25. |
| Screening | 1 lakh names: index build 0.72 s, queries 0.1–0.3 ms. Spelling and word-order variants found. Namesake with a different DOB not flagged. |

**Tests:** 26 KYC tests + 1 load test. The full suite is 187 passing. They cover:
- OTP cooldown, attempts, expiry, single use, never stored in clear.
- PAN: valid, inoperative, not found; 30-day cache (no second provider call); circuit breaker opens and recovers.
- Consent gates for KYC and DigiLocker.
- Aadhaar e-KYC, DigiLocker, CKYC with masked number.
- Full flow to VERIFIED with a real face match.
- Selfie of another person → review → reject.
- Static photo, mixed people, reused nonce, no face.
- Pose classifier; random challenges.
- UN XML parsing with variants; XML bomb refused; blocked ⊇ brute force.
- List update flags an existing customer (delta screening) → borrower can't decide → compliance confirms → case **ON_HOLD**; false positive clears and raises risk.

**Verified in the browser** (borrower then underwriter):
1. Mobile OTP with the dev code helper.
2. PAN check.
3. Aadhaar e-KYC with OTP.
4. Screening clear.
5. Selfie fallback upload, correctly sent to review ("head did not move").
6. Underwriter view: face match 0.775 (MATCH), source table (PAN Y/Y/linked, e-KYC data), approval with reason → VERIFIED, risk HIGH, re-KYC due 2028-12-06.

**Not real yet:** all four providers are simulators against a fictional registry. Real adapters need contracts and credentials (Protean OPV, a KUA/KYC partner, DigiLocker partner, CKYCRR).
