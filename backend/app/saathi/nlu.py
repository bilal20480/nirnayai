"""Saathi intent engine: weighted keywords (English, Hindi, Hinglish) in an inverted index, phrase bonuses,
rapidfuzz snapping for typos, entity extraction for the EMI calculator (docs/17 §3). Pure."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal

from rapidfuzz import fuzz, process

MIN_SCORE = 2.0
FUZZY_CUTOFF = 85  # plain edit-distance similarity (WRatio partial-matched "which" to "hi")

# intent -> {token: weight}; weights ~ how specific the word is for the intent
KEYWORDS: dict[str, dict[str, float]] = {
    "GREETING": {"hi": 2, "hello": 2, "hey": 2, "namaste": 2, "namaskar": 2, "नमस्ते": 2, "हेलो": 2, "thanks": 1.5, "thank": 1.5, "shukriya": 1.5, "धन्यवाद": 1.5},
    "HELP": {"help": 2, "madad": 2, "मदद": 2, "can": 0.5, "you": 0.3, "menu": 2, "options": 0.6},
    "STATUS": {"status": 3, "stage": 2, "where": 1.2, "update": 1.5, "progress": 2, "sthiti": 3, "स्थिति": 3, "kya": 0.5, "hua": 1.5, "हुआ": 1.5, "application": 0.8, "aavedan": 1, "आवेदन": 1},
    "NEXT_STEPS": {"next": 3, "aage": 3, "आगे": 3, "todo": 2, "pending": 1.2, "should": 0.8, "करना": 1.5, "karna": 1.5, "step": 1.5, "steps": 1.5},
    "DOCUMENTS": {"document": 3, "documents": 3, "docs": 3, "upload": 2, "dastavez": 3, "दस्तावेज़": 3, "दस्तावेज": 3, "kagaz": 3, "कागज": 3, "papers": 2.5, "slip": 2, "slips": 2,
                  "statement": 1.5, "proof": 2},
    "QUERIES": {"query": 3, "queries": 3, "question": 1.5, "questions": 1.5, "ask": 1, "bank": 0.5, "sawal": 2.5, "सवाल": 2.5, "asked": 1.5, "reply": 2, "jawab": 2, "जवाब": 2},
    "ELIGIBILITY": {"eligible": 3, "eligibility": 3, "much": 1, "kitna": 2.5, "कितना": 2.5, "maximum": 1.5, "max": 1.2, "qualify": 2.5, "yogyata": 3, "योग्यता": 3, "afford": 2},
    "EMI": {"emi": 3, "installment": 2.5, "instalment": 2.5, "kisht": 3, "किस्त": 3, "monthly": 1.5, "calculate": 1.5, "calculator": 2, "per": 0.3},
    "DECISION": {"decision": 3, "approved": 2.5, "approve": 2, "result": 2, "faisla": 3, "फैसला": 3, "manjoor": 3, "मंजूर": 3, "sanctioned": 1},
    "DECLINE_REASONS": {"why": 1.5, "declined": 3, "rejected": 3, "reject": 2.5, "decline": 2.5, "kyun": 2, "क्यों": 2, "reason": 2.5, "reasons": 2.5, "nahi": 0.8, "नामंजूर": 3},
    "OFFER": {"offer": 3, "offers": 3, "option": 1.5, "lower": 1, "counter": 2.5, "choose": 1.5, "tenure": 1.2, "prastav": 3, "प्रस्ताव": 3},
    "SANCTION": {"sanction": 3, "letter": 2, "kfs": 3, "sign": 2.5, "signature": 2.5, "esign": 3, "hastakshar": 3, "हस्ताक्षर": 3, "swikriti": 2, "स्वीकृति": 2, "otp": 1},
    "COOLING_OFF": {"cancel": 3, "exit": 3, "cooling": 3, "withdraw": 2.5, "radd": 3, "रद्द": 3, "back": 0.5, "out": 0.5},
    "RATE": {"rate": 2.5, "interest": 2.5, "byaj": 3, "ब्याज": 3, "apr": 3, "charges": 2, "fee": 2, "fees": 2, "processing": 1.5, "shulk": 2.5, "शुल्क": 2.5, "penal": 2},
    "GRIEVANCE": {"complaint": 3, "complain": 3, "grievance": 3, "shikayat": 3, "शिकायत": 3, "ombudsman": 3, "unhappy": 2, "escalate": 2},
    "HUMAN": {"human": 3, "person": 2.5, "agent": 2, "officer": 2, "call": 1.5, "callback": 3, "talk": 2, "speak": 2, "baat": 2, "बात": 2, "insaan": 3, "इंसान": 3, "manager": 1.5},
    "PRIVACY": {"privacy": 3, "data": 1.5, "consent": 3, "sahmati": 3, "सहमति": 3, "delete": 1.5, "personal": 1, "aadhaar": 1.5},
    "BRIEF": {"brief": 3, "summary": 3, "summarise": 3, "summarize": 3, "overview": 2.5, "case": 1},
    "NEXT_ACTIONS": {"actions": 3, "action": 2, "blockers": 3, "blocking": 2.5, "pending": 1, "remaining": 1.5},
}
PHRASES: dict[str, list[tuple[str, float]]] = {
    "QUERIES": [("ask me", 1.5), ("asked me", 1.5)],
    "STATUS": [("where is my", 2), ("what happened", 2), ("kya hua", 2.5), ("क्या हुआ", 2.5)],
    "NEXT_STEPS": [("what next", 2.5), ("what should i do", 2.5), ("aage kya", 2.5), ("आगे क्या", 2.5), ("what do i need", 2)],
    "ELIGIBILITY": [("how much loan", 3), ("how much can i", 3), ("kitna loan", 3), ("कितना लोन", 3)],
    "DECLINE_REASONS": [("why was", 1.5), ("why did", 1.5)],
    "HUMAN": [("talk to", 2), ("call me", 2.5), ("real person", 3)],
    "COOLING_OFF": [("don't want", 2), ("do not want", 2), ("nahi chahiye", 3), ("नहीं चाहिए", 3)],
    "RATE": [("interest rate", 2), ("rate of interest", 2)],
    "SANCTION": [("sanction letter", 2), ("key facts", 3)],
}
STAFF_INTENTS = frozenset({"BRIEF", "NEXT_ACTIONS"})

INDEX: dict[str, list[tuple[str, float]]] = {}
for _intent, _words in KEYWORDS.items():
    for _w, _wt in _words.items():
        INDEX.setdefault(_w, []).append((_intent, _wt))
VOCAB = list(INDEX)

_WORD = re.compile(r"[\wऀ-ॿ]+", re.UNICODE)
_DEVANAGARI = re.compile(r"[ऀ-ॿ]")
_HINGLISH = {"kya", "mera", "meri", "mujhe", "kitna", "kab", "kaise", "kyun", "hai", "hain", "hoga", "chahiye", "batao", "aage", "nahi", "karni", "karna", "karo", "mein", "kaun", "kahan"}


@dataclass
class Parsed:
    intent: str
    score: float
    lang: str
    scores: dict[str, float] = field(default_factory=dict)
    corrected: dict[str, str] = field(default_factory=dict)
    entities: dict[str, object] = field(default_factory=dict)


def tokens(text: str) -> list[str]:
    return [t.lower() for t in _WORD.findall(text or "")]


def language(text: str, toks: list[str]) -> str:
    if _DEVANAGARI.search(text or ""):
        return "hi"
    return "hi" if sum(t in _HINGLISH for t in toks) >= 2 else "en"


def classify(text: str, staff: bool = False) -> Parsed:
    toks = tokens(text)
    scores: dict[str, float] = {}
    corrected: dict[str, str] = {}
    for t in toks:
        hits = INDEX.get(t)
        if hits is None and len(t) >= 4 and not t.isdigit():
            m = process.extractOne(t, VOCAB, scorer=fuzz.ratio, score_cutoff=FUZZY_CUTOFF)
            if m is not None:
                corrected[t] = m[0]
                hits = INDEX[m[0]]
        for intent, w in hits or ():
            scores[intent] = scores.get(intent, 0.0) + w
    low = " " + " ".join(toks) + " "
    raw = (text or "").lower()
    for intent, phrases in PHRASES.items():
        for ph, bonus in phrases:
            if ph in low or ph in raw:
                scores[intent] = scores.get(intent, 0.0) + bonus
    ents = entities(text)
    if ents.get("amount") and ("EMI" in scores or ents.get("tenure_months")):
        scores["EMI"] = scores.get("EMI", 0.0) + 2
    if not staff:
        for s in STAFF_INTENTS:
            scores.pop(s, None)
    ranked = sorted(scores.items(), key=lambda kv: -kv[1])
    if not ranked or ranked[0][1] < MIN_SCORE or (len(ranked) > 1 and ranked[0][1] == ranked[1][1] and ranked[0][0] != "GREETING"):
        intent, score = "UNKNOWN", ranked[0][1] if ranked else 0.0
    else:
        intent, score = ranked[0]
    return Parsed(intent, round(score, 2), language(text, toks), {k: round(v, 2) for k, v in ranked[:4]}, corrected, ents)


_AMOUNT = re.compile(r"(?:₹|rs\.?|inr)?\s*([\d][\d,]*(?:\.\d+)?)\s*(lakh|lakhs|lac|lacs|l|crore|crores|cr|k|thousand|लाख|करोड़)?\b", re.I)
_TENURE = re.compile(r"(\d{1,3})\s*(years?|yrs?|y|months?|mo|saal|साल|महीने|mahine)\b", re.I)
_RATE = re.compile(r"(\d{1,2}(?:\.\d{1,2})?)\s*(%|percent|प्रतिशत)", re.I)
_UNIT = {"lakh": 1_00_000, "lakhs": 1_00_000, "lac": 1_00_000, "lacs": 1_00_000, "l": 1_00_000, "लाख": 1_00_000, "crore": 1_00_00_000,
         "crores": 1_00_00_000, "cr": 1_00_00_000, "करोड़": 1_00_00_000, "k": 1_000, "thousand": 1_000}


def entities(text: str) -> dict[str, object]:
    """Loan amount (rupees), tenure (months), rate (% p.a.) from free text."""
    out: dict[str, object] = {}
    t = text or ""
    rate = _RATE.search(t)
    if rate:
        out["rate_pa"] = Decimal(rate.group(1))
        t = t[: rate.start()] + " " + t[rate.end():]
    ten = _TENURE.search(t)
    if ten:
        n = int(ten.group(1))
        unit = ten.group(2).lower()
        out["tenure_months"] = n if unit.startswith(("mo", "म", "mah")) else n * 12
        t = t[: ten.start()] + " " + t[ten.end():]
    best = None
    for m in _AMOUNT.finditer(t):
        num = Decimal(m.group(1).replace(",", ""))
        unit = (m.group(2) or "").lower()
        value = int(num * _UNIT.get(unit, 1))
        if (unit or value >= 10_000) and (best is None or value > best):
            best = value
    if best:
        out["amount"] = best
    return out
