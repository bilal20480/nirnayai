"""Compile a rule set once; evaluate it against a fact dict with a full trace (docs/09 §3–4)."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any

from app.rules import facts as F
from app.rules.lang import BOOL, U, Fn, RuleSyntaxError, compile_expr

OUTCOMES = ("KNOCKOUT", "DEVIATION", "REFER", "CONDITION")
CATEGORIES = ("KYC", "APPLICANT", "BUREAU", "ELIGIBILITY", "PROPERTY", "RISK", "FRAUD", "DOCUMENTS", "OTHER")
AUTHORITY = {"UNDERWRITER": 1, "CREDIT_MANAGER": 2, "CREDIT_HEAD": 3}
ROLE_LEVEL = {"underwriter": 1, "credit_manager": 2, "admin": 3}
_CODE = re.compile(r"^[A-Z][A-Z0-9_]{2,47}$")
_PLACEHOLDER = re.compile(r"\{([a-z_][a-z0-9_.]*)\}")
MONEY_FACTS = {k for k, (_t, d) in F.SCHEMA.items() if "₹" in d}


@dataclass
class CompiledRule:
    code: str
    title: str
    category: str
    outcome: str
    authority: str | None
    message: str
    basis: str
    when: Fn | None
    fires: Fn
    facts: set[str] = field(default_factory=set)
    source: dict = field(default_factory=dict)


@dataclass
class CompiledSet:
    version: str
    rules: list[CompiledRule]
    digest: str


class RuleSetInvalid(ValueError):
    def __init__(self, errors: list[dict]) -> None:
        super().__init__(f"{len(errors)} error(s) in the rule set")
        self.errors = errors


def digest(rules: list[dict]) -> str:
    return hashlib.sha256(json.dumps(rules, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def validate(rules: list[dict], schema: dict[str, str] | None = None) -> tuple[list[CompiledRule], list[dict]]:
    """Static checks: shape, unique codes, parse, types, known facts in messages. O(total length)."""
    schema = schema or F.TYPES
    out, errors, seen = [], [], set()
    if not rules:
        errors.append({"code": None, "field": "rules", "message": "A rule set needs at least one rule."})
    for i, r in enumerate(rules):
        code = r.get("code") or f"#{i + 1}"

        def err(fld: str, msg: str) -> None:
            errors.append({"code": code, "field": fld, "message": msg})

        if not isinstance(r.get("code"), str) or not _CODE.match(r["code"]):
            err("code", "Codes are 3–48 capital letters, digits or underscores, starting with a letter.")
        elif r["code"] in seen:
            err("code", "Duplicate rule code.")
        seen.add(code)
        if r.get("outcome") not in OUTCOMES:
            err("outcome", f"Outcome must be one of {', '.join(OUTCOMES)}.")
        if r.get("category", "OTHER") not in CATEGORIES:
            err("category", f"Category must be one of {', '.join(CATEGORIES)}.")
        if r.get("outcome") == "DEVIATION" and r.get("authority") not in AUTHORITY:
            err("authority", f"A deviation needs an approving authority: {', '.join(AUTHORITY)}.")
        if r.get("outcome") != "DEVIATION" and r.get("authority"):
            err("authority", "Only deviations have an approving authority.")
        for fld, limit in (("title", 120), ("message", 300), ("basis", 200)):
            v = r.get(fld)
            if fld != "basis" and (not isinstance(v, str) or not v.strip()):
                err(fld, f"Enter a {fld}.")
            elif v is not None and len(v) > limit:
                err(fld, f"Keep the {fld} under {limit} characters.")
        for ph in _PLACEHOLDER.findall(r.get("message") or ""):
            if ph not in schema:
                err("message", f"Unknown fact {{{ph}}} in the message.")
        when = fires = None
        used: set[str] = set()
        try:
            if r.get("when"):
                when, fw = compile_expr(r["when"], schema, BOOL)
                used |= fw
        except RuleSyntaxError as e:
            err("when", str(e))
        try:
            fires, ff = compile_expr(r.get("fires_if") or "", schema, BOOL)
            used |= ff
        except RuleSyntaxError as e:
            err("fires_if", str(e))
        if fires is not None and not any(x["code"] == code for x in errors):
            out.append(CompiledRule(r["code"], r["title"], r.get("category", "OTHER"), r["outcome"], r.get("authority"), r["message"],
                                    r.get("basis") or "", when, fires, used, r))
    return out, errors


def compile_set(version: str, rules: list[dict]) -> CompiledSet:
    compiled, errors = validate(rules)
    if errors:
        raise RuleSetInvalid(errors)
    return CompiledSet(version, compiled, digest(rules))


def _fmt(name: str, v: Any) -> str:
    if v is None:
        return "unknown"
    if name in MONEY_FACTS and isinstance(v, (int, float)):
        s = str(int(v))
        head, tail = s[:-3], s[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        return ",".join(([head] if head else []) + parts + [tail]) if len(s) > 3 else s
    if isinstance(v, float):
        return f"{v:g}"
    return str(v).replace("_", " ").lower() if isinstance(v, str) and v.isupper() and len(v) > 2 else str(v)


def render(message: str, facts: dict[str, Any]) -> str:
    return _PLACEHOLDER.sub(lambda m: _fmt(m.group(1), facts.get(m.group(1))), message)


def facts_digest(rule: CompiledRule, facts: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps({k: facts.get(k) for k in sorted(rule.facts)}, default=str).encode()).hexdigest()


def evaluate(cs: CompiledSet, facts: dict[str, Any], approvals: dict[str, dict] | None = None) -> dict[str, Any]:
    """approvals: {rule code: {"facts_digest", "by", "role", "at", "note"}} for deviations."""
    approvals = approvals or {}
    trace, fired = [], {o: [] for o in OUTCOMES}
    pending_blocking = []
    for r in cs.rules:
        applies = True if r.when is None else r.when(facts)
        if applies is False:
            status = "NOT_APPLICABLE"
        elif applies is U:
            status = "PENDING"
        else:
            v = r.fires(facts)
            status = "PENDING" if v is U else ("FIRED" if v else "PASSED")
        item = {"code": r.code, "title": r.title, "category": r.category, "outcome": r.outcome, "authority": r.authority, "status": status,
                "basis": r.basis, "facts": {k: facts.get(k) for k in sorted(r.facts)}}
        if status == "PENDING":
            item["missing"] = sorted(k for k in r.facts if facts.get(k) is None)
            if r.outcome != "CONDITION":
                pending_blocking.append(item)
        if status == "FIRED":
            item["message"] = render(r.message, facts)
            if r.outcome == "DEVIATION":
                a = approvals.get(r.code)
                d = facts_digest(r, facts)
                if a and a.get("facts_digest") == d:
                    item["approval"] = {k: a[k] for k in ("by", "role", "at", "note") if k in a}
                elif a:
                    item["approval_lapsed"] = {"by": a.get("by"), "at": a.get("at"), "reason": "the facts behind this deviation changed"}
            fired[r.outcome].append(item)
        trace.append(item)

    open_devs = [d for d in fired["DEVIATION"] if "approval" not in d]
    if fired["KNOCKOUT"]:
        result = "DECLINE"
    elif pending_blocking:
        result = "INCOMPLETE"
    elif fired["REFER"]:
        result = "REFER"
    elif open_devs:
        result = "APPROVE_WITH_DEVIATIONS"
    else:
        result = "APPROVE"
    need = max((AUTHORITY[d["authority"]] for d in open_devs), default=0)
    return {
        "result": result, "rule_set": cs.version, "rule_set_digest": cs.digest,
        "knockouts": fired["KNOCKOUT"], "refers": fired["REFER"], "deviations": fired["DEVIATION"], "conditions": fired["CONDITION"],
        "pending": pending_blocking, "required_authority": next((k for k, v in AUTHORITY.items() if v == need), None),
        "counts": {"rules": len(cs.rules), "fired": sum(len(v) for v in fired.values()), "pending": sum(1 for t in trace if t["status"] == "PENDING"),
                   "passed": sum(1 for t in trace if t["status"] == "PASSED"), "not_applicable": sum(1 for t in trace if t["status"] == "NOT_APPLICABLE")},
        "trace": trace,
    }
