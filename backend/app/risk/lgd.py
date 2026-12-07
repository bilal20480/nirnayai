"""Loss given default and expected loss for a secured home loan (docs/07 §4). Pure, O(1)."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from app.risk import policy as RP


def _pct(x: Decimal) -> str:
    return str((x * 100).quantize(Decimal("0.01"), ROUND_HALF_UP))


def lgd(ead: int, rate_pa: Decimal, distress: int | None, basis: str) -> dict:
    """ead, distress in paise; rate_pa as a fraction (0.0875). distress=None means no collateral value."""
    r = rate_pa
    claim = Decimal(ead) * (1 + r * RP.ARREARS_YEARS)
    if ead <= 0:
        return {"ead": 0, "lgd": "0.00", "lgd_fraction": 0.0, "basis": basis, "distress": distress, "downturn_ltv": None,
                "recovery_pv": 0, "lgd_sale": "0.00", "claim": 0}
    if distress:
        net = Decimal(distress) * (1 - RP.RECOVERY_COSTS)
        recovery = min(claim, net) / (1 + r) ** RP.RECOVERY_YEARS
    else:
        recovery = Decimal(0)
    lgd_sale = max(Decimal(0), 1 - recovery / Decimal(ead))
    value = max(RP.LGD_FLOOR, (1 - RP.CURE_RATE) * lgd_sale + RP.CURE_RATE * RP.CURE_LOSS)
    return {"ead": ead, "lgd": _pct(value), "lgd_fraction": float(value), "lgd_sale": _pct(lgd_sale), "floored": value == RP.LGD_FLOOR,
            "claim": int(claim), "distress": distress, "recovery_pv": int(recovery), "basis": basis,
            "downturn_ltv": _pct(Decimal(ead) / Decimal(distress)) if distress else None,
            "assumptions": {"recovery_costs": _pct(RP.RECOVERY_COSTS), "recovery_years": str(RP.RECOVERY_YEARS), "cure_rate": _pct(RP.CURE_RATE),
                            "cure_loss": _pct(RP.CURE_LOSS), "floor": _pct(RP.LGD_FLOOR), "discount_rate": _pct(r)}}


def expected_loss(pd_: float, lgd_fraction: float, ead: int) -> dict:
    el = round(pd_ * lgd_fraction * ead)
    return {"el": el, "el_bps": round(pd_ * lgd_fraction * 10_000, 1)}
