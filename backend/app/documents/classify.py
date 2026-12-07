"""Which document is this? One Aho-Corasick pass over the text finds every anchor phrase of
every document type at once: O(text + matches), instead of O(types × text) with one regex
per type. The automaton is built once at import."""

from __future__ import annotations

import re
from dataclasses import dataclass

import ahocorasick

from app.documents.enums import DocType

# (phrase, weight). Phrases are matched on lower-cased, whitespace-collapsed text.
ANCHORS: dict[DocType, tuple[tuple[str, int], ...]] = {
    DocType.PAN_CARD: (("income tax department", 2), ("permanent account number", 3), ("govt. of india", 1),
                       ("govt of india", 1), ("e - permanent account number", 3)),
    DocType.AADHAAR: (("unique identification authority", 3), ("aadhaar", 2), ("aadhar", 2), ("enrolment no", 2),
                      ("mera aadhaar", 2), ("government of india", 1), ("vid :", 1), ("vid:", 1)),
    DocType.PASSPORT: (("republic of india", 2), ("passport no", 3), ("p<ind", 3), ("date of expiry", 1),
                       ("place of issue", 1)),
    DocType.VOTER_ID: (("election commission of india", 3), ("elector", 2), ("epic", 1), ("identity card", 1)),
    DocType.DRIVING_LICENCE: (("driving licence", 3), ("driving license", 3), ("transport department", 2),
                              ("dl no", 2), ("union of india", 1), ("cov", 1)),
    DocType.SALARY_SLIP: (("payslip", 3), ("pay slip", 3), ("salary slip", 3), ("net pay", 2), ("net salary", 2),
                          ("gross earnings", 2), ("total deductions", 1), ("earnings", 1), ("basic", 1), ("take home", 2)),
    DocType.FORM_16: (("form no. 16", 3), ("form no.16", 3), ("form no 16", 3), ("form 16", 2),
                      ("certificate under section 203", 3), ("tan of the deductor", 2), ("tan of deductor", 2),
                      ("traces", 1)),
    DocType.ITR: (("indian income tax return", 3), ("itr-v", 3), ("acknowledgement number", 2), ("itr-1", 2),
                  ("itr-2", 2), ("itr-3", 2), ("itr-4", 2), ("gross total income", 2), ("assessment year", 1)),
    DocType.BANK_STATEMENT: (("statement of account", 3), ("account statement", 3), ("opening balance", 2),
                             ("closing balance", 2), ("narration", 2), ("withdrawal", 1), ("deposit", 1),
                             ("value date", 1), ("chq", 1), ("ifsc", 1)),
    DocType.LOAN_STATEMENT: (("loan statement", 3), ("loan account", 2), ("principal outstanding", 3),
                             ("outstanding principal", 3), ("repayment schedule", 2), ("emi amount", 2)),
    DocType.GST_RETURN: (("gstr", 3), ("goods and services tax", 2), ("taxable value", 2), ("gstin", 1)),
    DocType.PROPERTY_DOC: (("sale deed", 3), ("agreement for sale", 3), ("allotment letter", 3), ("encumbrance", 3),
                           ("sub-registrar", 2), ("sub registrar", 2), ("khata", 2), ("property tax", 2),
                           ("occupancy certificate", 3), ("completion certificate", 3), ("building plan", 2),
                           ("survey no", 2), ("conveyance", 2), ("foreclosure", 2), ("sanction letter", 2),
                           ("purchaser", 1), ("vendor", 1)),
}
MIN_SCORE = 3


def _build() -> ahocorasick.Automaton:
    a = ahocorasick.Automaton()
    for doc_type, phrases in ANCHORS.items():
        for phrase, weight in phrases:
            existing = a.get(phrase, [])
            a.add_word(phrase, [*existing, (doc_type, weight, phrase)])
    a.make_automaton()
    return a


_AUTOMATON = _build()


@dataclass(slots=True)
class Classification:
    doc_type: DocType
    score: int
    runner_up: DocType | None
    anchors: list[str]


def normalise(text: str) -> str:
    return re.sub(r"\s+", " ", text.lower())


def classify(text: str, *, printable_chars: int) -> Classification:
    if printable_chars < 15:
        return Classification(DocType.PHOTO, 0, None, [])
    scores: dict[DocType, int] = {}
    seen: set[tuple[DocType, str]] = set()
    for _, hits in _AUTOMATON.iter(normalise(text)):
        for doc_type, weight, phrase in hits:
            if (doc_type, phrase) not in seen:  # each anchor counts once
                seen.add((doc_type, phrase))
                scores[doc_type] = scores.get(doc_type, 0) + weight
    if not scores:
        return Classification(DocType.OTHER, 0, None, [])
    ranked = sorted(scores.items(), key=lambda kv: -kv[1])
    best, score = ranked[0]
    runner = ranked[1][0] if len(ranked) > 1 else None
    if score < MIN_SCORE:
        return Classification(DocType.OTHER, score, best, [p for t, p in seen if t == best])
    return Classification(best, score, runner, sorted(p for t, p in seen if t == best))
