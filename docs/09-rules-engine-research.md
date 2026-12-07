# Feature 9 — Credit policy rules engine — research

Goal: turn the lender's credit policy into versioned, testable rules evaluated against the
verified facts from Features 1–8. Each rule gives one of four outcomes:

* **Knock-out:** a policy decline.
* **Deviation:** allowed only with approval at a named authority level.
* **Refer:** a person must look at it.
* **Condition:** a pre-disbursal condition.

Every result carries a trace that explains it. Credit staff can change policy without a code
release, but only through maker-checker approval, after seeing a back-test of the change.

## 1. Requirements

| Need | Source | Design consequence |
|---|---|---|
| Board-approved credit policy, applied consistently; deviations approved by delegated authority and recorded | RBI Master Direction NBFC-HFC 2021 (credit policy); NHB/RBI inspection practice | Rules carry a delegated authority level. Deviation approvals are recorded with who approved, when and why, and they lapse if the facts change. |
| LTV ceilings and risk-weight bands for housing loans | RBI MD-HFC para 62 / circulars | The LTV rule is a knock-out, using the eligibility LTV cap (Feature 5). |
| Stage-linked disbursal for under-construction property | RBI/NHB directions on disbursal against construction stages | A CONDITION rule. |
| Explainable decisions and reasons for rejection | RBI Fair Practices Code | Each fired rule has a plain-language message with the actual values filled in. |
| Change control | Model and policy risk management | Rule sets are immutable versions: DRAFT → PENDING_APPROVAL → ACTIVE → RETIRED. The approver must differ from the author. A back-test runs before approval. |
| Unknown is not pass | Prudence | **Three-valued logic.** A rule whose facts are missing is PENDING, not PASSED, so a case cannot be approved on missing data. |

## 2. Options considered

| Option | Authoring by credit staff | Safety | Evaluation cost | Verdict |
|---|---|---|---|---|
| Hard-coded `if` statements | no, needs a release | safe | O(r) | No: policy changes need developers. |
| Python `eval` of stored strings | yes | **unsafe** (code injection) | O(r·e) with parse per call | Rejected. |
| Rete network (Drools-style) | via DSL | safe | incremental; O(r·f) memory for the network | Overkill: one case is evaluated against ~30 rules over ~60 facts, so incremental matching buys nothing. |
| Decision tables (DMN) | yes | safe | O(r) | Too rigid for "score < 700 and DPD > 30". |
| **Small expression language, parsed once and compiled to closures** | yes | safe: closed grammar, no attribute access, no calls except whitelisted functions | **parse O(e) once per version; evaluate O(Σ nodes)**, about 0.13 ms per case for 38 rules with a full trace | **Chosen.** |

`r` = rules, `e` = expression length, `f` = facts.

## 3. The language

```
expr    := or
or      := and ("or" and)*
and     := not ("and" not)*
not     := "not" not | cmp
cmp     := sum (("=="|"!="|"<"|"<="|">"|">="|"in"|"not in") sum)?
sum     := term (("+"|"-") term)*
term    := unary (("*"|"/") unary)*
unary   := "-" unary | atom
atom    := NUMBER | STRING | true | false | FACT | FUNC "(" args ")" | "(" expr ")" | "[" items "]"
FACT    := name("." name)*            e.g. bureau.score, risk.grade
FUNC    := min | max | abs | known | missing | coalesce
```

* A recursive-descent parser builds a tree once. The tree is compiled to nested Python
  closures, so there's no interpretation overhead per node beyond one call.
* **Abuse guards:** at most 600 characters, depth at most 40, and only known facts and functions.
* **Static checks at save time:**
  * every fact exists in the fact schema;
  * operand types are compatible (number against number, a string compared with a string list);
  * messages only reference known facts;
  * codes are unique.
  * A rule set with errors cannot be saved. The errors give the rule code and character position.

### Three-valued (Kleene) logic

A missing fact is UNKNOWN (U). Comparisons and arithmetic involving U give U.

| Expression | Result |
|---|---|
| `false and U` | false |
| `true and U` | U |
| `true or U` | true |
| `false or U` | U |
| `not U` | U |

`known(x)` and `missing(x)` are always definite, so a rule can test for absence on purpose.
`coalesce(a, b)` returns the first known value.

### Rule outcome

| `when` (applicability) | `fires_if` | Rule status |
|---|---|---|
| false | — | NOT_APPLICABLE |
| U | — | PENDING (lists the missing facts) |
| true | true | FIRED |
| true | false | PASSED |
| true | U | PENDING |

## 4. Aggregation

Precedence, first match wins:

1. Any **knock-out** FIRED → `DECLINE`. Pending items don't matter: the policy already says no.
2. Any knock-out, refer or deviation rule PENDING → `INCOMPLETE`, with what's missing.
3. Any **refer** FIRED → `REFER`.
4. Any **deviation** FIRED without a valid approval → `APPROVE_WITH_DEVIATIONS`, needing the
   highest authority among the unapproved deviations.
5. Otherwise → `APPROVE`. All approved deviations and every condition are listed.

**Authority ladder.**

| Level | Name | Who can approve |
|---|---|---|
| 1 | UNDERWRITER | underwriter or admin |
| 2 | CREDIT_MANAGER | admin only in this prototype |
| 3 | CREDIT_HEAD | admin only in this prototype |

**Lapsing approvals.** A deviation approval stores a digest of the facts the rule referenced.
If any of them changes (a new bureau pull, a revalued property), the approval lapses
automatically and the deviation needs approval again.

## 5. Facts

The flat fact dictionary, about 60 keys, is assembled once per evaluation from the latest
snapshots:

| Source | Facts |
|---|---|
| Feature 1 | product, loan amount, tenure, property type and occupancy; primary applicant's age, employment type and job and business vintage |
| Feature 2 | documents still not verified |
| Feature 3 | KYC status of every applicant, worst sanctions screening |
| Feature 4 | bureau score, DPD, write-offs, settlements, enquiries, card utilisation, no-hit |
| Feature 5 | eligibility outcome, FOIR and cap, LTV and cap, income confidence, bounces |
| Feature 6 | each technical and legal check result, collateral status and value, construction stage |
| Feature 7 | grade, PD, LGD, EL |
| Feature 8 | fraud band, score, review status |

* **Money** is in rupees, so rule authors read `loan.amount > 7500000`, not paise.
* **Fact schema:** each fact has a type and a description. The schema drives the static checks
  and the authoring reference in the UI.
* **Gathering cost:** one indexed read per source. The underlying features are hash-cached, so
  this is O(1) when nothing has changed.
* **Snapshots:** `rule_evaluations` holds a SHA-256 of the facts plus the rule set version. An
  unchanged hash returns the stored row.

## 6. Back-test

Before approval, `simulate` evaluates a draft against the stored latest facts of up to 5,000
applications, without regathering anything. It costs O(n · Σ nodes), about 50 ms for 5,000
cases. It reports:

* outcome counts for the draft and for the active set;
* every application whose outcome would change;
* how often each rule would fire.

## 7. Default policy (credit-policy-2026.12.1)

About 30 rules across eight areas:

* **KYC:** sanctions match, KYC not verified.
* **Age.**
* **Bureau:** score bands, DPD bands, written-off or settled, enquiry velocity, no-hit.
* **Eligibility:** not eligible, partial, FOIR, LTV ceiling, weak income evidence, bounces, job vintage.
* **Property:** RERA, title, CERSAI charge, circle rate, inflated price, collateral under
  review, under-construction stage disbursal.
* **Risk grade:** D and E.
* **Fraud:** HIGH or MEDIUM not cleared, confirmed fraud.
* **Documents:** pending documents.

Each rule cites its policy or regulatory basis. The values are a credible illustration and
must be replaced by the lender's board-approved policy.

## 8. Access

* **Staff** see evaluations.
* **Admins** author, submit and approve rule sets. Maker-checker: the approver can't be the author.
* **Deviations** are approved by staff at their level.
* **Borrowers** get nothing; conditions reach them through the sanction letter (Feature 14).

## 9. As built

* **Code** (`app/rules/`):
  * `lang.py`: tokenizer, recursive-descent parser, type checker, closure compiler with Kleene logic.
  * `facts.py`: 62 typed facts and how they're gathered.
  * `default_policy.py`: 38 rules, each citing its basis.
  * `engine.py`: validation, evaluation, aggregation, message rendering, fact digests.
  * `models.py`: `rule_sets`, `rule_evaluations`, `deviation_approvals`.
  * `service.py`, `router.py`.
* **Cost:** compiled sets are cached by digest. One evaluation of 38 rules with a full trace
  takes about 0.13 ms; gathering the facts reuses the hash-cached Features 5, 7 and 8.
* **Endpoints:**

  | Endpoint | Who |
  |---|---|
  | `GET /applications/{id}/rules`, `/rules/history` | staff |
  | `POST /applications/{id}/rules/deviations/{code}/approve` `{note}` | staff with enough authority: underwriter level 1, admin level 3 |
  | `GET /rules/facts`, `GET /rules/sets`, `GET /rules/sets/{v}` | staff |
  | `POST /rules/validate`, `POST /rules/sets/{v}/simulate` | staff |
  | `POST /rules/sets`, `…/submit`, `…/approve`, `…/reject` | admin; the approver can't be the author |

* **Events:**
  * Subscribes to submission, risk, fraud, property, document, data, KYC and screening events.
  * Its flush runs last in each relay batch.
  * Emits `rules.evaluated`, `rules.deviation_approved` and `rules.activated`.
* **UI:**
  * `RulesCard` on the case page (staff): outcome badge, required authority, knock-outs,
    referrals, deviations with inline approval, conditions, waiting-for-data, and a full trace
    with the facts used and the basis.
  * `/policy` page: versions, rule table, back-test, submit/approve/reject, and a JSON draft
    editor that is validated before saving.
* **Tests:** 34 new, 334 in total. They cover:
  * precedence, three-valued truth tables, membership with unknowns, division by zero;
  * 15 kinds of static error, injection attempts and error positions;
  * the default policy's validity, aggregation precedence, authority, approvals lapsing;
  * Indian-grouped messages, conditions never blocking, a 500-case fuzz, speed under 1 ms;
  * staff-only access, event-driven evaluation, deviation approval by authority;
  * the full maker-checker lifecycle with a back-test, and rejection needing a reason.
* **Browser check (Rahul, NIR-2026-000001):**
  * Result REFER: fraud score 61 is open, and 7 of 10 documents are unverified.
  * One underwriter deviation (a 30-day delay 13–24 months ago) was approved inline with a note.
  * One condition: stage-linked disbursal at 45% built.
  * Policy page: admin.meera drafted 2026.12.2 (enquiry referral 6 → 5), back-tested it
    (0 of 1 cases change) and submitted it.
  * Her own approval was refused (maker-checker). admin.arjun approved it, and 2026.12.1 retired.
  * The case was re-evaluated under the new set with trigger `rules.changed`. The deviation
    approval still holds, because the facts behind it didn't change.
  * Fixed during the check: the back-test result and a newly saved draft were being
    overwritten by a stale page refresh.
