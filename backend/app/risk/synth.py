"""Seeded synthetic home-loan portfolio with a known default process (docs/07 §3.1).

Every characteristic is driven by one latent credit-quality factor z plus noise, so they are
correlated the way real bureau, affordability and collateral data are. The true 12-month 90+ DPD
log-odds are non-linear in the characteristics, plus z itself and independent noise (risk no
data can see — what keeps a real scorecard's Gini near 0.6–0.75), and the intercept is solved so
the portfolio bad rate equals the target.
"""

from __future__ import annotations

import numpy as np

from app.risk import policy as RP

EMPLOYMENT = ("SALARIED", "SELF_EMPLOYED_PROFESSIONAL", "SELF_EMPLOYED_BUSINESS", "OTHER")
CONFIDENCE = ("HIGH", "MEDIUM", "LOW", "NONE")
OBSERVED_WEIGHT, LATENT_WEIGHT, NOISE_SD = 0.75, 0.6, 1.2  # tuned: hold-out Gini ~0.71, KS ~0.55


def _sigmoid(x):
    return 1 / (1 + np.exp(-x))


def portfolio(n: int = RP.PORTFOLIO_SIZE, seed: int = RP.SEED, bad_rate: float = RP.TARGET_BAD_RATE) -> tuple[dict[str, np.ndarray], np.ndarray]:
    """Returns ({characteristic key: values (float, NaN = missing; or category strings)}, bad 0/1)."""
    rng = np.random.default_rng(seed)
    z = rng.standard_normal(n)
    emp = rng.choice(len(EMPLOYMENT), n, p=[0.72, 0.08, 0.15, 0.05])
    ntc = rng.random(n) < 0.12

    score = np.clip(740 + 45 * (0.7 * z + 0.71 * rng.standard_normal(n)), 300, 900)
    sev = -1.3 * z + rng.standard_normal(n)
    dpd = np.select([sev < 1.6, sev < 2.0, sev < 2.4, sev < 2.7], [0, 15, 45, 75], 120).astype(float)
    enq = rng.poisson(np.exp(0.3 - 0.35 * z)).astype(float)
    has_card = rng.random(n) < 0.6
    util = np.clip(_sigmoid(-0.6 - 0.9 * z + 0.8 * rng.standard_normal(n)) * 1.1, 0, 1.2)
    vintage = np.maximum(1, 70 * np.exp(0.2 * z + 0.6 * rng.standard_normal(n)))
    foir = np.clip(0.45 - 0.04 * z + 0.10 * rng.standard_normal(n), 0.10, 0.85)
    ltv = np.clip(0.72 - 0.02 * z + 0.10 * rng.standard_normal(n), 0.30, 0.90)
    salaried = emp == 0
    conf_p = np.where(salaried[:, None], [0.70, 0.20, 0.08, 0.02], [0.35, 0.35, 0.20, 0.10])
    conf = (rng.random(n)[:, None] > np.cumsum(conf_p, axis=1)).sum(axis=1).clip(0, 3)
    bounces = np.minimum(rng.poisson(np.exp(-2.3 - 0.8 * z)), 5).astype(float)

    # true default process (log-odds, before the intercept)
    obs = (-0.012 * (score - 740) + 0.4 * ntc
          + np.select([dpd == 0, dpd == 15, dpd == 45, dpd == 75], [0, 0.5, 1.1, 1.6], 2.3)
          + 0.15 * enq
          + np.where(has_card, np.select([util < 0.3, util < 0.6, util < 0.9], [0, 0.2, 0.5], 1.1), 0.15)
          - 0.25 * np.log(vintage / 36)
          + 2.5 * np.maximum(0, foir - 0.45) + 6 * np.maximum(0, foir - 0.60)
          + 3 * np.maximum(0, ltv - 0.70)
          + np.array([0, 0.25, 0.6, 0.9])[conf]
          + 0.45 * np.minimum(bounces, 3)
          + np.array([0, 0.1, 0.45, 0.2])[emp])
    lo = OBSERVED_WEIGHT * obs - LATENT_WEIGHT * z + NOISE_SD * rng.standard_normal(n)
    # intercept so that the mean default probability is the target (bisection, 60 steps)
    lo_a, hi_a = -20.0, 5.0
    for _ in range(60):
        mid = (lo_a + hi_a) / 2
        if _sigmoid(mid + lo).mean() > bad_rate:
            hi_a = mid
        else:
            lo_a = mid
    bad = (rng.random(n) < _sigmoid(lo_a + lo)).astype(np.int8)

    nan = np.nan
    x = {
        "BUREAU_SCORE": np.where(ntc, nan, score),
        "WORST_DPD_24M": np.where(ntc, nan, dpd),
        "ENQUIRIES_6M": np.where(ntc, nan, enq),
        "CARD_UTILISATION": np.where(ntc | ~has_card, nan, util),
        "CREDIT_VINTAGE": np.where(ntc, nan, vintage),
        "FOIR": np.where(rng.random(n) < 0.03, nan, foir),
        "LTV": np.where(rng.random(n) < 0.02, nan, ltv),
        "INCOME_CONFIDENCE": np.array(CONFIDENCE, dtype=object)[conf],
        "BOUNCES_6M": bounces,
        "EMPLOYMENT": np.array(EMPLOYMENT, dtype=object)[emp],
    }
    return x, bad
