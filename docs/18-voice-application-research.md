# Feature 18 — Apply by voice (Saathi voice assistant) — research

The voice flow, in order:

1. Ask whether the user wants voice assistance at all.
2. Ask which loan they want.
3. Fill the application by voice, preferring a document upload: read the details from the
   document, and ask out loud only for what the document didn't contain.
4. It must feel instant and be accurate.

## 1. What "no lag" can and cannot mean

A spoken turn has these stages. The goal is to remove every avoidable delay and to hide the
unavoidable ones.

| Stage | Typical cost | Our design |
|---|---|---|
| Speech → text (recogniser) | interim words in 100–300 ms; the *final* result waits for the end-of-speech timeout (≈ 1–2 s of silence in Chrome) | `interimResults = true`, so words appear as you speak. **Speculative endpointing**: when the interim text already parses to a valid answer and has been stable for 700 ms, we stop the recogniser ourselves instead of waiting for Chrome's 1–2 s timeout. |
| Network for recognition | Chrome's default engine is server-side (an extra round trip, and the audio leaves the device) | **On-device recognition** (Chrome / Edge 139+, `processLocally = true`) when the language pack is available. We offer to install it; otherwise we fall back to the cloud engine and **tell the user before the microphone starts**. |
| Understanding the answer | — | Parsed **in the browser**: numbers, dates, PAN, mobile, email, choices, yes/no. No server round trip. |
| Saving the answer | one PATCH, ~10–30 ms locally | Fire-and-await while the next question is already being spoken. On a server validation error we say the server's own message and ask again. |
| Reading a document (OCR) | 1–3 s (unavoidable compute) | Spoken progress ("reading your PAN card…") so the wait isn't silent. Runs in-request on the API, so there's no queue wait. |
| Text → speech | starts in under 50 ms with a local voice | Prefer `voice.localService` voices. Text is split into sentences (Chrome stops utterances longer than ~15 s). The recogniser starts **on the utterance's `end` event**, not on a timer. |

Measured per turn and shown in a debug strip: the time from the end of the user's speech to
Saathi starting to speak. The target is ≤ 300 ms excluding OCR.

## 2. Browser capabilities and fallbacks

| Capability | Chrome / Edge | Safari | Firefox |
|---|---|---|---|
| `SpeechRecognition` (or `webkitSpeechRecognition`) | yes | yes (webkit prefix, server-based) | no |
| On-device (`processLocally`, `available()`, `install()`) | 139+ | no | no |
| `speechSynthesis` | yes | yes | yes |

* **Without recognition (Firefox):** the same guided flow still runs. Saathi speaks every
  question and the user types the answer, so nobody is locked out.
* **Permissions:** the microphone permission is requested only after the user says yes to voice
  assistance.
* **Recognition languages:** `en-IN` and `hi-IN`.
* **Dialogue languages:** the prompts are written in English and Hindi. Other Indian
  languages (mr, ta, te, bn, gu, kn, ml) are supported by the recogniser, but the dialogue isn't
  translated yet. Adding a language means adding one prompt table; the parsers already accept
  digits in any language.

## 3. Flow (a state machine, resumable)

    OFFER → (no: normal form) / (yes) PRIVACY → LANGUAGE → PRODUCT → PURPOSE → CREATE
          → DOCUMENTS (PAN card → Aadhaar → salary slip / ITR; each: read → read back → confirm → apply)
          → ASK MISSING (driven by the server's completeness list: one question per missing field)
          → CONSENTS (each notice read; "I agree" is required) → REVIEW (summary read out) → SUBMIT (spoken confirmation of the declaration)

* **The server is the source of truth for what's still needed.** After every save we re-read
  `GET /applications/{id}/completeness` (the same `completeness_errors` used at submit), so the
  assistant never asks for something already filled. It also asks for co-applicant or LAP
  fields exactly when the rules say they're needed.
* **The question catalogue** maps field paths (`applicants/0/personal/date_of_birth`,
  `loan/amount`, …) to a prompt (EN/HI), a parser, the PATCH body, and whether to **read back**
  the value. Read-back is used for PAN, amounts, date of birth, mobile and email: accuracy over
  speed for anything that would be costly to get wrong.
* **Documents first.** One upload of a PAN card fills name, father's name, date of birth and
  PAN. An Aadhaar fills gender, address and PIN code. A salary slip fills employer, net pay and
  gross pay. Each value is read back ("I read your date of birth as 15 May 1990 — is that
  right?") before it's saved.

## 4. Document prefill — stateless and private

`POST /applications/{id}/prefill/document` (draft only, owner only, rate-limited):

* **Processing:** the file is sniffed, sanitised, quality-checked, OCR'd, classified and
  extracted with the Feature 2 pipeline functions. All of it happens **in memory: nothing is
  stored**. Supporting documents are uploaded properly after submission, as before.
* **Response:** suggestions per form field, with confidence and a display value.
* **Aadhaar:** the number is **never returned to the browser**. The response carries only
  `XXXX XXXX 1234` and an `aadhaar_token`: the number encrypted with AES-GCM, bound to the
  application and applicant, valid for 15 minutes. Confirming it calls
  `POST …/prefill/aadhaar`, which decrypts it server-side and stores it through the normal
  personal-section path (the vault from Feature 1).
* **Spoken values:** PAN and account numbers are spoken masked (the full value is shown on screen
  for the user to check). The Aadhaar number is never spoken beyond its last 4 digits.

## 5. Understanding spoken answers (browser, pure functions, unit-tested)

| Kind | Examples handled |
|---|---|
| Amount | "45 lakh", "forty five lakh", "₹45,00,000", "1.2 crore", "पैंतालीस लाख", "चालीस लाख पचास हज़ार", "1 lakh 80 thousand" |
| Duration | "20 years", "240 months", "4 years 6 months", "बीस साल", "six months" |
| Date of birth | "15 May 1990", "15/05/1990", "15th of May 1990", "fifteen May nineteen ninety", "15 मई 1990" |
| PAN | "ABCPS1234K", "A B C P S 1 2 3 4 K", "a b c p s one two three four k" |
| Mobile / PIN | spoken digits ("nine eight seven six…", "double five"), with or without +91 |
| Email | "rahul dot sharma at gmail dot com", "… at the rate …" |
| Yes / no | yes, yeah, correct, haan, हाँ, ji, sahi; no, nahi, नहीं, galat, wrong |
| Choice | label or synonym matching per enum (EN/HI): "married" / "शादीशुदा", "salaried" / "नौकरी", "self employed" / "व्यापार" … |
| Name / free text | trimmed; names in title case |

Each parser returns a value, or nothing so the question is asked again with an example. It also
returns whether the parse was **complete**, which drives speculative endpointing.

## 6. Consent and submission

* **Consents:** each required consent notice is read in full. An explicit answer to the direct question
  ("मैं सहमत हूँ") records it, through the same consent API as the form, with the IP and
  user agent recorded.
* **Submission:** the declaration is read aloud, and the application is submitted only after a
  spoken "yes, submit" that the screen also shows. Submit keeps its idempotency key and version
  check.
* **Channel:** voice applications are created with channel `SAATHI` (already in the enum), so
  they can be told apart in reporting.

## 7. As built

* **Backend** (`app/voice/`):
  * `prefill.py` (pure): maps each document type to PATCH-ready suggestions.
    * PAN card: PAN, first/middle/last name in title case, father's name, date of birth.
    * Aadhaar, passport, voter ID or driving licence: name, date of birth, gender, and a best-effort address split (PIN, state, city, line).
    * Salary slip: employment type, employer, take-home and gross pay.
    * Form 16 and ITR: monthly income, marked approximate (annual ÷ 12).
    * Values the form would reject are dropped (for example a company PAN).
  * `service.py`:
    * `completeness` uses the same `completeness_errors` as submit.
    * `prefill` runs sniff → sanitise → quality → OCR → classify → extract **in memory**, rate-limited to 30 per user per hour.
    * The Aadhaar token is AES-GCM with its own associated-data label, bound to user, application and applicant, and valid for 15 minutes.
    * `apply_aadhaar` stores the number through the normal personal-section path (vault).
  * `router.py` endpoints:
    * `GET /applications/{id}/completeness`
    * `POST /applications/{id}/prefill/document` (raw body, size-capped while streaming)
    * `POST /applications/{id}/prefill/aadhaar`
* **Frontend** (`src/lib/voice/`):
  * `parse.ts`: amounts (lakh, crore, Hindi number words, साढ़े/डेढ़/ढाई), durations, dates in every spoken form, PAN (letters, digit words, "A for Apple", look-alikes fixed by position), mobile, PIN, email dictation, yes/no/agree, fuzzy choices with English/Hindi synonyms and ordinals, names with Devanagari→Latin transliteration.
  * `dialogue.ts`: a question for every field the server can report, in English and Hindi. It handles the conversation order, PIN→state inference (always confirmed), and four-part addresses.
  * `speech.ts`:
    * Recognition: on-device when available, otherwise cloud; up to 3 alternatives; speculative endpointing after 650 ms of a stable, complete parse.
    * Text-to-speech: local voice, one sentence at a time with a watchdog. If no utterance starts within 1.5 s, output is treated as unavailable and the conversation continues as text.
  * `assistant.ts`: the conversation (loan → documents → missing fields → consents → review → submit). Every question can be answered by voice, tap or typing.
    * Critical values are read back.
    * Typing mode switches on automatically when the microphone is blocked or the speech service fails.
    * Spoken commands: "repeat" / "दोबारा", "skip" / "छोड़ो", "type".
  * `pages/VoicePage.tsx` (`/voice`):
    * Opens by asking whether you want voice assistance, with a language choice and a privacy notice (on-device vs cloud), plus an offer to download the on-device pack.
    * Shows the conversation, tap options, document upload, a progress panel, and live response time (last and average, and how many answers ended early).
    * Entry points: a banner on My applications, and "Continue by voice" on each draft. A reload resumes from `?app=`.
* **Decisions made during the build:**
  * A document fills only fields that are **still empty** on the application. It never overwrites an answer. The server's missing list wasn't enough, because employer and income only become "missing" after the employment type is set.
  * A plain "yes" / "हाँ" to the direct question "Do you agree?" counts as consent. "I agree" and "मैं सहमत हूँ" also work, and any negation means no.
  * In Hindi mode, names, PAN, email and street addresses are heard with the `en-IN` recogniser, so they come back in Latin letters that match the documents.
* **Tests:**
  * 12 backend tests:
    * completeness equals submit's errors;
    * privacy;
    * PAN, salary slip, Form 16, ITR and property prefill, with nothing stored;
    * the Aadhaar number never appears in any response, the token is bound and checked for tampering and expiry, and the value is stored in the vault;
    * bad files, a blurred photo, draft-only access, and the rate limit.
  * 14 frontend test groups (about 100 spoken phrasings) via `npm test` (`node --test`).
  * Totals: 490 backend tests and 14 frontend test groups, all passing.
* **Browser check** (Rahul, borrower). The in-app pane blocks the microphone and its speech engine never finishes an utterance, which exercised both fallbacks:
  * The assistant said it couldn't use the microphone and switched to typing, and the text-to-speech watchdog kept the conversation moving.
  * Created NIR-2026-000004 through the SAATHI channel from "I want a home loan" / "buying a new flat from a builder".
  * The PAN photo read PAN, name, father's name and date of birth, all correct. The Aadhaar gave gender and `XXXX XXXX 0124` only. The salary slip gave INFOSYS LIMITED, ₹1,50,000 and ₹1,80,000.
  * Hindi answers were understood: "पैंतालीस लाख", "बीस साल", spoken-digit mobile, dictated email, "शादीशुदा", PIN "four one one zero zero one" → "Maharashtra, right?", "किराए का", "एमएनसी", "3 साल".
  * Consents were recorded from "I agree", "yes" and "मैं सहमत हूँ". The review read the summary, "yes submit it" submitted, and the server shows SUBMITTED with every value correct and no stored documents.
  * Fixed during the check:
    * the speech watchdog;
    * Devanagari voice commands (`\b` doesn't work after Devanagari);
    * salary-slip fields being dropped;
    * Hindi labels in the read-back;
    * the floating chat being hidden on `/voice`.
* **Not verifiable here:** real microphone recognition latency, which needs Chrome or Edge with a microphone. Open `/voice` and the response-time panel shows the measured figures.
