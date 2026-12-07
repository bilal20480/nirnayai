"""WoE logistic scorecard: training (once) and scoring (per case) — docs/07 §3.

train()  bins -> monotone WoE (pool adjacent violators) -> IRLS logistic fit -> integer points
         -> hold-out validation (AUC/Gini, KS, deciles, Brier) -> JSON artefact.
score()  one bin lookup per characteristic (binary search over <= 6 edges) and a sum: O(c log b).
"""

from __future__ import annotations

import bisect
import hashlib
import json
import math
from dataclasses import asdict
from typing import Any

import numpy as np

from app.risk import policy as RP
from app.risk.policy import CHARACTERISTICS, Char

FACTOR = RP.PDO / math.log(2)
OFFSET = RP.BASE_SCORE - FACTOR * math.log(RP.BASE_ODDS)


# ---------------------------------------------------------------------------- bins
def bin_keys(c: Char) -> list[str]:
    if c.kind == "cat":
        return list(c.categories)
    keys = [f"b{i}" for i in range(len(c.edges) + 1)]
    return keys + (["MISSING"] if c.missing else [])


def bin_label(c: Char, key: str) -> str:
    if key == "MISSING":
        return c.missing_label
    if c.kind == "cat":
        return c.bin_labels[c.categories.index(key)]
    return c.bin_labels[int(key[1:])]


def bin_of(c: Char, value: Any) -> str:
    """The bin key of one raw value (None / NaN = missing)."""
    if c.kind == "cat":
        return value if value in c.categories else c.categories[-1]
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return "MISSING" if c.missing else "b0"
    return f"b{bisect.bisect_right(c.edges, float(value))}"


def _bin_index(c: Char, values: np.ndarray) -> np.ndarray:
    """Vectorised bin index into bin_keys(c)."""
    if c.kind == "cat":
        lookup = {k: i for i, k in enumerate(c.categories)}
        return np.array([lookup.get(v, len(c.categories) - 1) for v in values], dtype=np.int16)
    v = values.astype(float)
    idx = np.searchsorted(np.asarray(c.edges, dtype=float), np.nan_to_num(v, nan=0.0), side="right").astype(np.int16)
    if c.missing:
        idx[np.isnan(v)] = len(c.edges) + 1
    return idx


def _woe(good: np.ndarray, bad: np.ndarray, groups: list[list[int]], n_bins: int) -> list[float]:
    g_tot, b_tot = good.sum(), bad.sum()
    out = []
    for grp in groups:
        g, b = good[grp].sum(), bad[grp].sum()
        out.append(math.log((g + 0.5) / (g_tot + 0.5 * n_bins)) - math.log((b + 0.5) / (b_tot + 0.5 * n_bins)))
    return out


def monotone_groups(c: Char, good: np.ndarray, bad: np.ndarray) -> list[list[int]]:
    """Groups of bin indices with WoE monotone in the expected direction (missing bin kept apart).
    Pool adjacent violators: merge the first violating neighbours, recompute, repeat — O(b^2)."""
    keys = bin_keys(c)
    ordinal = [i for i, k in enumerate(keys) if k != "MISSING"]
    groups = [[i] for i in ordinal]
    if c.direction != 0:
        while True:
            w = _woe(good, bad, groups, len(keys))
            # direction +1: risk rises with index -> WoE must not increase
            bad_pair = next((i for i in range(len(groups) - 1) if (w[i + 1] - w[i]) * c.direction > 0), None)
            if bad_pair is None:
                break
            groups[bad_pair:bad_pair + 2] = [groups[bad_pair] + groups[bad_pair + 1]]
    if "MISSING" in keys:
        groups.append([keys.index("MISSING")])
    return groups


# ---------------------------------------------------------------------------- fit
def irls(x: np.ndarray, y: np.ndarray, ridge: float = 1e-6, max_iter: int = 30) -> tuple[np.ndarray, int]:
    """Logistic regression by Newton-Raphson; x already has the intercept column."""
    beta = np.zeros(x.shape[1])
    for it in range(1, max_iter + 1):
        p = 1 / (1 + np.exp(-(x @ beta)))
        w = p * (1 - p)
        h = x.T @ (x * w[:, None]) + ridge * np.eye(x.shape[1])
        step = np.linalg.solve(h, x.T @ (y - p))
        beta += step
        if np.max(np.abs(step)) < 1e-9:
            return beta, it
    return beta, max_iter


def auc(pd_: np.ndarray, bad: np.ndarray) -> float:
    """Mann-Whitney AUC with mid-ranks for ties: O(n log n)."""
    uniq, inv, counts = np.unique(pd_, return_inverse=True, return_counts=True)
    cum = np.cumsum(counts)
    midrank = cum - (counts - 1) / 2
    ranks = midrank[inv]
    nb, ng = int(bad.sum()), int(len(bad) - bad.sum())
    return float((ranks[bad == 1].sum() - nb * (nb + 1) / 2) / (nb * ng))


def ks(score: np.ndarray, bad: np.ndarray) -> float:
    order = np.argsort(score, kind="stable")
    s, b = score[order], bad[order]
    cb, cg = np.cumsum(b) / b.sum(), np.cumsum(1 - b) / (len(b) - b.sum())
    last = np.r_[s[1:] != s[:-1], True]  # evaluate only at the end of each tied run
    return float(np.max(np.abs(cb[last] - cg[last])))


def pd_of(score: float) -> float:
    return 1 / (1 + math.exp((score - OFFSET) / FACTOR))


def spec_hash() -> str:
    spec = {"chars": [asdict(c) for c in CHARACTERISTICS], "seed": RP.SEED, "n": RP.PORTFOLIO_SIZE, "bad": RP.TARGET_BAD_RATE,
            "scale": [RP.BASE_SCORE, RP.BASE_ODDS, RP.PDO], "test": RP.TEST_SHARE, "version": RP.MODEL_VERSION}
    return hashlib.sha256(json.dumps(spec, sort_keys=True, default=str).encode()).hexdigest()


def train(x: dict[str, np.ndarray] | None = None, y: np.ndarray | None = None) -> dict[str, Any]:
    if x is None or y is None:
        from app.risk.synth import portfolio
        x, y = portfolio()
    n = len(y)
    rng = np.random.default_rng(RP.SEED + 1)
    test = rng.random(n) < RP.TEST_SHARE
    tr = ~test
    te = test
    y_tr, y_te = y[tr].astype(float), y[te].astype(float)

    idx = {c.key: _bin_index(c, x[c.key]) for c in CHARACTERISTICS}
    cards, woe_cols_tr, woe_cols_te = [], [], []
    for c in CHARACTERISTICS:
        keys = bin_keys(c)
        i_tr = idx[c.key][tr]
        bad = np.bincount(i_tr, weights=y_tr, minlength=len(keys))
        tot = np.bincount(i_tr, minlength=len(keys)).astype(float)
        good = tot - bad
        groups = monotone_groups(c, good, bad)
        w = _woe(good, bad, groups, len(keys))
        woe_bin = np.zeros(len(keys))
        for grp, wv in zip(groups, w):
            woe_bin[grp] = wv
        g_tot, b_tot = good.sum(), bad.sum()
        iv = float(sum((good[g].sum() / g_tot - bad[g].sum() / b_tot) * wv for g, wv in zip(groups, w)))
        cards.append({"key": c.key, "label": c.label, "kind": c.kind, "iv": round(iv, 4), "woe": woe_bin, "n": tot, "bad": bad,
                      "merged": [[keys[i] for i in g] for g in groups if len(g) > 1]})
        woe_cols_tr.append(woe_bin[i_tr])
        woe_cols_te.append(woe_bin[idx[c.key][te]])

    xt = np.column_stack([np.ones(int(tr.sum()))] + woe_cols_tr)
    beta, iters = irls(xt, y_tr)
    alpha, betas = float(beta[0]), beta[1:]
    k = len(CHARACTERISTICS)

    def points(j: int, woe: np.ndarray) -> np.ndarray:
        return np.round((-betas[j] * woe - alpha / k) * FACTOR + OFFSET / k).astype(int)

    score_tr = sum(points(j, col) for j, col in enumerate(woe_cols_tr))
    score_te = sum(points(j, col) for j, col in enumerate(woe_cols_te))
    pd_te = 1 / (1 + np.exp((score_te - OFFSET) / FACTOR))
    a = auc(pd_te, y_te)
    order = np.argsort(pd_te, kind="stable")
    deciles = [{"n": int(len(part)), "predicted": round(float(pd_te[part].mean()), 5), "observed": round(float(y_te[part].mean()), 5)}
               for part in np.array_split(order, 10)]

    out_chars = []
    for j, (c, card) in enumerate(zip(CHARACTERISTICS, cards)):
        keys = bin_keys(c)
        pts = points(j, card["woe"])
        out_chars.append({
            "key": c.key, "label": c.label, "kind": c.kind, "beta": round(float(betas[j]), 5), "iv": card["iv"], "merged": card["merged"],
            "max_points": int(pts.max()), "min_points": int(pts.min()),
            "bins": [{"key": kk, "label": bin_label(c, kk), "n": int(card["n"][i]), "bad_rate": round(float(card["bad"][i] / card["n"][i]), 5) if card["n"][i] else None,
                      "woe": round(float(card["woe"][i]), 5), "points": int(pts[i])} for i, kk in enumerate(keys)],
        })
    return {
        "version": RP.MODEL_VERSION, "spec_hash": spec_hash(), "seed": RP.SEED, "kind": "WoE logistic scorecard",
        "target": "90+ days past due within 12 months of disbursal",
        "sample": {"n": n, "train": int(tr.sum()), "test": int(te.sum()), "bad_rate_train": round(float(y_tr.mean()), 5),
                   "bad_rate_test": round(float(y_te.mean()), 5), "source": "seeded synthetic portfolio (docs/07 §3.1)"},
        "scaling": {"base_score": RP.BASE_SCORE, "base_odds": RP.BASE_ODDS, "pdo": RP.PDO, "factor": FACTOR, "offset": OFFSET},
        "intercept": round(alpha, 6), "iterations": iters,
        "metrics": {"auc": round(a, 4), "gini": round(2 * a - 1, 4), "ks": round(ks(score_te.astype(float), y_te), 4),
                    "brier": round(float(np.mean((pd_te - y_te) ** 2)), 5), "mean_pd_test": round(float(pd_te.mean()), 5),
                    "observed_test": round(float(y_te.mean()), 5), "deciles": deciles},
        "score_baseline": {"deciles": [round(float(q), 1) for q in np.quantile(score_tr, np.linspace(0.1, 0.9, 9))],
                           "min": int(score_tr.min()), "max": int(score_tr.max())},
        "characteristics": out_chars,
    }


# ---------------------------------------------------------------------------- score
def grade_of(pd_: float) -> str:
    return RP.GRADES[bisect.bisect_right(RP.GRADE_EDGES, pd_)]


def score(model: dict[str, Any], values: dict[str, Any]) -> dict[str, Any]:
    """Score one case. values: {characteristic key: raw value or None}."""
    by_key = {ch["key"]: ch for ch in model["characteristics"]}
    lines, total = [], 0
    for c in CHARACTERISTICS:
        ch = by_key[c.key]
        bk = bin_of(c, values.get(c.key))
        b = next(x for x in ch["bins"] if x["key"] == bk)
        v = values.get(c.key)
        if bk == "MISSING" or v is None:
            display = b["label"]
        elif c.kind == "cat":
            display = b["label"]
        else:
            display = c.fmt.format(v)
        total += b["points"]
        reason = (c.missing_reason if bk == "MISSING" else c.reason.format(bin=b["label"]))
        lines.append({"key": c.key, "label": c.label, "value": v, "display": display, "bin": bk, "bin_label": b["label"],
                      "points": b["points"], "max_points": ch["max_points"], "lost": ch["max_points"] - b["points"],
                      "missing": bk == "MISSING", "reason": reason})
    pd_ = pd_of(total)
    grade = grade_of(pd_)
    gi = RP.GRADES.index(grade)
    to_next = None
    if gi > 0:  # points needed for the PD to fall below the better grade's upper edge
        edge = RP.GRADE_EDGES[gi - 1]
        need = OFFSET + FACTOR * math.log((1 - edge) / edge)
        to_next = math.floor(need) + 1 - total
    ranked = sorted((ln for ln in lines if ln["lost"] > 0), key=lambda ln: -ln["lost"])
    reasons = [{"key": ln["key"], "message": ln["reason"], "points_lost": ln["lost"]} for ln in ranked[:RP.REASONS_SHOWN]]
    return {"score": total, "pd": pd_, "grade": grade, "grade_label": RP.GRADE_LABEL[grade], "points_to_next_grade": to_next,
            "lines": lines, "reasons": reasons, "missing": [ln["key"] for ln in lines if ln["missing"]]}
