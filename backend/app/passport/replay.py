"""Re-run each pure engine on the stored inputs of the decision's own snapshots (docs/12 §3)."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from app.decision import engine as DE
from app.decision.models import CreditDecision
from app.eligibility import engine as EE
from app.eligibility import policy as EP
from app.passport.sections import evidence_rows
from app.risk import lgd as L
from app.risk import scorecard as SC
from app.risk.models import RiskModel
from app.rules import engine as RE
from app.rules.models import RuleSet


def _cmp(name: str, expected: dict, actual: dict, engine_changed: bool = False) -> dict[str, Any]:
    diffs = {k: {"stored": expected[k], "replayed": actual.get(k)} for k in expected if expected[k] != actual.get(k)}
    status = "MATCH" if not diffs else ("ENGINE_CHANGED" if engine_changed else "MISMATCH")
    return {"engine": name, "status": status, "compared": sorted(expected), "differences": diffs}


def replay(s, dec: CreditDecision) -> list[dict[str, Any]]:
    ev = evidence_rows(s, dec)
    out: list[dict[str, Any]] = []
    elig, risk, rules = ev["eligibility"], ev["risk"], ev["rules"]

    if elig is not None:
        inp = elig.inputs
        case = EE.CaseFacts(**inp["case"])
        people = []
        for a in inp["applicants"]:
            a = dict(a)
            a["itr_incomes"] = [tuple(x) for x in a.get("itr_incomes") or []]
            people.append(EE.ApplicantFacts(**a))
        r = EE.eligibility(case, people)
        keys = ("outcome", "eligible", "offer", "emi_at_offer", "binding_constraint")
        out.append(_cmp("eligibility", {k: elig.result.get(k) for k in keys}, {k: r.get(k) for k in keys},
                        engine_changed=elig.policy_version != EP.POLICY_VERSION))
    else:
        out.append({"engine": "eligibility", "status": "NOT_AVAILABLE", "compared": [], "differences": {}})

    if risk is not None:
        model = s.get(RiskModel, risk.model_version)
        if model is None:
            out.append({"engine": "risk", "status": "ENGINE_CHANGED", "compared": [], "differences": {"model": "model artefact not found"}})
        else:
            sc = SC.score(model.artifact, risk.inputs["values"])
            inp = risk.inputs
            loss = L.lgd(inp["ead"], Decimal(inp["rate_pa"] or "0") / 100, inp["distress"], inp["lgd_basis"])
            stored = risk.result
            out.append(_cmp("risk", {"score": stored["score"], "grade": stored["grade"], "pd": stored["pd"], "lgd": stored["lgd"]["lgd"]},
                            {"score": sc["score"], "grade": sc["grade"], "pd": round(sc["pd"], 6), "lgd": loss["lgd"]}))
    else:
        out.append({"engine": "risk", "status": "NOT_AVAILABLE", "compared": [], "differences": {}})

    if rules is not None:
        rs = s.get(RuleSet, rules.rule_set)
        if rs is None:
            out.append({"engine": "rules", "status": "ENGINE_CHANGED", "compared": [], "differences": {"rule_set": "rule set not found"}})
        else:
            cs = RE.compile_set(rs.version, rs.rules)
            by_code = {r.code: r for r in cs.rules}
            approvals = {d["code"]: {**d["approval"], "facts_digest": RE.facts_digest(by_code[d["code"]], rules.facts)}
                         for d in rules.outcome.get("deviations", []) if "approval" in d and d["code"] in by_code}
            r = RE.evaluate(cs, rules.facts, approvals)
            fired = lambda o: sorted(t["code"] for t in o["trace"] if t["status"] == "FIRED")  # noqa: E731
            out.append(_cmp("rules", {"result": rules.result, "fired": fired(rules.outcome), "digest": rules.outcome.get("rule_set_digest")},
                            {"result": r["result"], "fired": fired(r), "digest": r["rule_set_digest"]}))
        rec = DE.recommend(rules.outcome, rules.facts, elig.result if elig else {})
        stored = {"recommendation": dec.recommendation}
        actual = {"recommendation": rec["recommendation"]}
        if dec.outcome == "APPROVED":
            stored.update({"amount": dec.amount_paise, "rate_pa": dec.rate_pa, "emi": dec.emi_paise, "authority": dec.authority})
            t = rec["terms"]
            actual.update({"amount": t["amount"], "rate_pa": t["rate_pa"], "emi": t["emi"], "authority": rec["required_authority"]})
        out.append(_cmp("decision", stored, actual))
    else:
        out.append({"engine": "rules", "status": "NOT_AVAILABLE", "compared": [], "differences": {}})
    return out
