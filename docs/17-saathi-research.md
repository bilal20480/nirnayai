# Feature 17 — Saathi, the loan companion — research

Goal: a companion ("saathi") in the borrower's language that answers questions about *their*
application from live data.

* "What is my status?", "What do I need to do next?", "Which documents are pending?"
* "How much can I get?", "What will my EMI be for ₹40 lakh over 20 years?"
* "Why was I declined?", "How do I cancel?"

It also tells them when something happens: a query from the bank, an offer, a sanction letter
to sign. For staff, the same engine gives a one-line **case brief** and the next actions.

It must never invent a number, never reveal staff-only information (fraud signals, risk score,
bureau detail), and must hand over to a person when asked.

## 1. Requirements

| Need | Source | Design consequence |
|---|---|---|
| Fair, transparent communication in a language the borrower understands; KFS and sanction terms explained | RBI Fair Practices Code; KFS circular (2024) — "in a language understood by the borrower" | English and Hindi (Devanagari) answers for every borrower intent. Hinglish keywords are understood. Numbers are quoted from the system, never generated. |
| Grievance redressal: a way to reach a human; nodal officer details | RBI Integrated Ombudsman Scheme 2021; HFC grievance norms | A HUMAN intent creates a staff task with the question. The grievance intent returns the officer details from the KFS (Feature 14). |
| No misleading or unauthorised disclosure; fraud signals stay internal | Features 8/10 (staff-only); DPDP Act 2023 (purpose limitation) | Borrower answers are built **only** from the borrower views the APIs already serve (same code paths, same filters). Staff-only intents need a staff role. |
| Data minimisation if an AI model is used | DPDP Act; RBI outsourcing / IT guidance | The default engine runs locally and sends nothing outside. The optional LLM fallback receives only the same borrower-safe facts (no PAN, mobile or Aadhaar), and is off unless configured. |
| Auditability of advice given | RBI conduct expectations | Every exchange (question, intent, answer, the facts used) is logged per application, with 90-day retention. |

## 2. Options for understanding the question

| Option | Accuracy on this domain | Hallucination risk | Offline | Cost per message | Verdict |
|---|---|---|---|---|---|
| LLM answers free text | high fluency | **real**: numbers can drift; it may answer from general knowledge | no | API call | Not as the primary path for regulated figures |
| Retrieval + LLM (RAG) over the borrower's data | high | lower, but still generative | no | API call | Good as a *fallback* for questions outside the intents |
| **Intent engine + grounded answer functions** | high on the ~18 intents that cover >90% of borrower questions | **none**: answers are templates filled from live data | yes | **O(tokens)** | **Primary** |

**Chosen:** a hybrid.

1. A deterministic, weighted-keyword intent engine with fuzzy matching answers everything it
   recognises from live data.
2. Only an *unrecognised* question goes to an optional Claude call (`claude-opus-5-5`, low
   effort). That call gets the borrower-safe fact sheet and an instruction to answer only from
   it, or to say it doesn't know and offer a person.
3. Without the SDK or credentials, the fallback is a helpful menu of what Saathi can do.

## 3. Intent engine

**Tokenising:** lower-case Unicode words (Devanagari kept), O(n).

**Scoring:**

    score(intent) = Σ weight(token, intent)  +  phrase bonuses

* **Lookup:** an inverted index token → [(intent, weight)] gives O(1) per token.
* **Unknown tokens** (length ≥ 4) are snapped to the vocabulary with rapidfuzz
  (normalised edit-distance `ratio ≥ 85`; `WRatio` was rejected because its partial matching snapped "which" to "hi"). The vocabulary is small (V ≈ 300), so that's O(V) per token, and only for
  out-of-vocabulary words. It catches typos like "documnets" and "sanctoin".
* **Decision:** the argmax over intents, with a minimum score. A tie or a low score is UNKNOWN.
* **Language:** any Devanagari character → Hindi reply. Otherwise English, unless the user
  chose Hindi in the UI.
* **Entities for the EMI calculator, by regex:**
  * amount: "40 lakh", "1.2 crore", "₹45,00,000", "4500000";
  * tenure: "20 years", "240 months";
  * rate: "8.5%".
  * The EMI comes from the same annuity function as Features 1, 5, 13 and 14, and the APR from
    Feature 13. Missing pieces default to the application's own values, then the product rate.

## 4. Answers (grounded tools)

Each intent maps to a function that reads through the existing **borrower-facing** service
methods, called with the borrower's own principal. If a service would hide something from the
borrower's API, it's hidden here too.

| Intent | Source |
|---|---|
| STATUS, NEXT_STEPS | application status + checklist + open queries + offer/sanction state |
| DOCUMENTS | document checklist (Feature 2) |
| QUERIES | open workbench queries (Feature 11) |
| ELIGIBILITY | eligibility borrower view (Feature 5) |
| EMI | calculator (pure) |
| DECISION, DECLINE_REASONS | decision borrower view (Feature 10): reasons are already borrower-safe |
| OFFER | offer view (Feature 13) |
| SANCTION, SIGN, COOLING_OFF | sanction view (Feature 14) |
| RATE, CHARGES | KFS part A when issued, else the product's indicative rate |
| GRIEVANCE | KFS part B, or the lender contacts |
| HUMAN | creates a workbench TASK for the case owner (or a case note when the case is closed) |
| PRIVACY | consents and how to withdraw them (Feature 1) |
| Staff: BRIEF, NEXT_ACTIONS | workbench case view + rules + risk + fraud (staff only) |

Every answer returns `text`, cards (structured facts), deep-link actions, and follow-up
suggestions, so the UI never parses prose.

## 5. Notifications

* **Source:** borrower-facing events: submitted, query raised, decision, offer issued and
  expired, sanction issued and signed (with the cooling-off deadline), cooling-off exit.
* **Exactly once:** the outbox event id is unique per notification, so a redelivery is ignored.
* **Inbox:** indexed on (user, unread, created). The unread count is an index count.

## 6. Cost

| Operation | Cost |
|---|---|
| One message | O(tokens + fuzzy on unknown tokens) for classification, plus one to four indexed reads |
| Notifications | O(1) per event |
| Unread count | an index count |
| LLM fallback (only on unknown intents, only when enabled) | one request: about 2k input tokens of facts and the question, a few hundred output tokens |

## 7. As built

* **Code** (`app/saathi/`):
  * `nlu.py`:
    * keyword weights for 19 intents, with English, Hindi (Devanagari) and Hinglish words;
    * phrase bonuses, an inverted index, and rapidfuzz `ratio ≥ 85` for typos;
    * language detection, and entity extraction (amount in lakh/crore/₹/plain, tenure in
      years/months/साल, rate %).
  * `service.py`:
    * grounded answer functions that call the borrower-facing service methods with the
      user's own principal;
    * the staff brief;
    * hand-off: a WorkTask for the case owner on open cases, a CaseNote otherwise, plus a
      `saathi.handoff` event;
    * notifications: 8 topics, unique on event id;
    * a conversation log with 90-day purge in housekeeping;
    * the optional Claude fallback.
  * `models.py`: `saathi_notifications`, `saathi_messages`.
  * `router.py`.
* **Choosing the application:** the latest **live** one (sanctioned, approved, in review), so a
  fresh draft never hides a sanctioned loan. Otherwise the latest of any status. The case page
  passes its own id.
* **Optional Claude fallback:**
  * Enabled with `settings.saathi_llm_enabled = true`, plus `pip install anthropic` and
    credentials (`ant auth login`, or set `ANTHROPIC_API_KEY`).
  * Model `claude-opus-5-5`, effort `low`.
  * Server-side refusal fallback on (`betas=["server-side-fallback-2026-07-01"]`,
    `fallbacks="default"`). A refusal or API error falls back to the menu.
  * The fact sheet holds case number, status, product, amount, tenure, next steps, the
    borrower-view decision and offer status. No identifiers.
  * Not installed or enabled in this environment. It's tested with a stubbed call that checks
    exactly which facts would be sent.
* **Endpoints:**
  * `POST /saathi/ask` `{text, application_id?, lang?}` returns intent, lang, text, cards,
    actions, suggestions and source.
  * `GET /saathi/history`.
  * `GET /saathi/notifications`.
  * `POST /saathi/notifications/read`.
* **UI:**
  * A floating **Saathi** chat on every page for borrowers and staff (not valuers): EN/हिं
    toggle, starter and follow-up chips, fact cards, deep-link buttons, and an AI label when
    the fallback answered. It knows the current case from the URL.
  * A **notification bell** with unread count for borrowers.
* **Tests:** 41 new, 478 in total. They cover:
  * 23 intent cases (English, Hindi, Hinglish, typos, unknown);
  * staff-only intents hidden from borrowers; language detection; no spurious fuzzy snapping;
  * 5 entity cases;
  * no application yet; status, next steps and documents from live data; Hindi and forced
    English;
  * the EMI equal to the shared annuity function;
  * queries without internal tasks, and notifications end to end with mark-read;
  * exactly-once notifications;
  * the hand-off task;
  * no staff-only words leaking;
  * the staff brief and access;
  * the LLM path used only when enabled, with only safe facts;
  * the conversation log;
  * sanction and rate answers after acceptance;
  * a draft not hiding the live application.
* **Browser check:**
  * **Rahul:** "What is my status?" first picked his new empty draft. That's fixed: Saathi now
    prefers the live application, so it answered for the sanctioned NIR-2026-000001 with the
    cooling-off deadline of 10 Dec. "How can I cancel the loan" gave the exit route and date.
  * **Hindi:** "ब्याज दर क्या है" returned 8.55% floating, the fees, APR 8.59% and no
    foreclosure charge, from the KFS. "40 लाख 20 साल की EMI" returned ₹34,712, total interest
    ₹43,31,103 and APR 8.54%.
  * **Staff brief for Rahul:** sanctioned, readiness 9/10, early warning red (new delinquency,
    score drop).
  * **Notifications:** a staff query on the fictional Vikram case produced one bilingual
    notification in his inbox through the relay, and Saathi answered "1 question" for him.
  * Fixed during the check: the Vite watcher had missed the `App.tsx` edit, so the file was
    touched to reload it.
