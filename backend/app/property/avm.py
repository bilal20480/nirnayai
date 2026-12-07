"""Automated valuation from comparable sales (docs/06 §3.1–3.3).

search  : geohash cell + 8 neighbours as index range scans; widen precision 6 -> 5 if fewer than k.
          Exact haversine only on the candidates; top-k with a heap: O(9 log n + m log k).
adjust  : time (city price index), size, age, floor; closed-form, O(1) per comparable.
estimate: similarity-weighted median of adjusted Rs/sqft x area (robust to one bad sale).
range   : estimate x exp(+/- q80) from split-conformal leave-one-out residuals per (city, segment).
"""

from __future__ import annotations

import heapq
import math
import random
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.core.time import utcnow
from app.property import geo
from app.property import policy as PP
from app.property.models import AvmCalibration, MarketTransaction, PriceIndex
from app.property.seed import month_add

DEFAULT_Q80, DEFAULT_Q90 = 0.12, 0.18
_COLS = (MarketTransaction.id, MarketTransaction.lat, MarketTransaction.lon, MarketTransaction.area_sqft, MarketTransaction.floor,
         MarketTransaction.age_years, MarketTransaction.price_paise, MarketTransaction.sale_date, MarketTransaction.locality)


@dataclass
class Subject:
    lat: float
    lon: float
    city: str
    segment: str
    area_sqft: int
    floor: int | None = None
    age_years: int = 0
    as_of: date = field(default_factory=date.today)


def candidates(s: Session, subj: Subject, k: int = PP.K_COMPARABLES, exclude=None) -> list[tuple[float, tuple]]:
    """The k nearest sales of the same segment within the age/distance limits, as (metres, row).

    Exact: start with fine cells (precision 7, ~150 m) and widen (6, then 5) until the k-th
    neighbour lies inside the radius the 3x3 block is guaranteed to cover (the distance from
    the subject to the nearest edge of its own cell plus one cell). A dense city stops at small
    cells (few rows read); a sparse one widens."""
    cutoff = month_add(subj.as_of.replace(day=1), -PP.MAX_COMPARABLE_AGE_MONTHS)
    found: list[tuple[float, tuple]] = []
    for precision in (7, 6, 5):
        gh = geo.encode(subj.lat, subj.lon, precision)
        lat_lo, lat_hi, lon_lo, lon_hi = geo.bounds(gh)
        m_lat = math.pi / 180 * geo.EARTH_M
        m_lon = m_lat * math.cos(math.radians(subj.lat))
        covered = min((subj.lat - lat_lo + (lat_hi - lat_lo)) * m_lat, (lat_hi - subj.lat + (lat_hi - lat_lo)) * m_lat,
                      (subj.lon - lon_lo + (lon_hi - lon_lo)) * m_lon, (lon_hi - subj.lon + (lon_hi - lon_lo)) * m_lon)
        cells = geo.neighbours(gh)
        ranges = or_(*[and_(MarketTransaction.geohash >= c, MarketTransaction.geohash < c + "~") for c in cells])
        q = select(*_COLS).where(MarketTransaction.segment == subj.segment, ranges, MarketTransaction.sale_date >= cutoff,
                                 MarketTransaction.sale_date <= subj.as_of)
        if exclude is not None:
            q = q.where(MarketTransaction.id != exclude)
        found = []
        for row in s.execute(q):
            d = geo.haversine_m(subj.lat, subj.lon, row[1], row[2])
            if d <= PP.MAX_COMPARABLE_DISTANCE_M:
                found.append((d, tuple(row)))
        top = heapq.nsmallest(k, found, key=lambda x: x[0])
        if len(top) >= k and top[-1][0] <= covered:
            return top  # nothing outside the searched block can be closer
        if covered >= PP.MAX_COMPARABLE_DISTANCE_M:
            return top  # the block already covers the whole allowed radius
    return heapq.nsmallest(k, found, key=lambda x: x[0])


def _months_between(a: date, b: date) -> int:
    return (b.year - a.year) * 12 + (b.month - a.month)


def _age_factor(age: int) -> float:
    return 1 - min(PP.AGE_DEPRECIATION_CAP, PP.AGE_DEPRECIATION * age)


def _floor_factor(floor: int | None) -> float:
    return 1 + min(PP.FLOOR_PREMIUM_CAP, PP.FLOOR_PREMIUM * (floor or 0))


def weighted_quantile(pairs: list[tuple[float, float]], q: float) -> float:
    """pairs = (value, weight). The first value whose cumulative weight reaches q of the total."""
    pairs = sorted(pairs)
    total = sum(w for _, w in pairs)
    acc = 0.0
    for v, w in pairs:
        acc += w
        if acc >= q * total:
            return v
    return pairs[-1][0]


def hpi(s: Session, city: str) -> dict[str, float]:
    return dict(s.execute(select(PriceIndex.month, PriceIndex.value).where(PriceIndex.city == city)).all())


def estimate(s: Session, subj: Subject, *, exclude=None, index: dict[str, float] | None = None, calibrate: bool = True) -> dict:
    comps = candidates(s, subj, exclude=exclude)
    index = index if index is not None else hpi(s, subj.city)
    now_key = subj.as_of.strftime("%Y-%m")
    now_idx = index.get(now_key) or (index[max(index)] if index else 100.0)
    adjusted = []
    for dist, (cid, _la, _lo, area, floor, age, price, sale_date, locality) in comps:
        rate = price / area
        t = now_idx / index.get(sale_date.strftime("%Y-%m"), now_idx)
        size = (subj.area_sqft / area) ** PP.SIZE_ELASTICITY
        ag = _age_factor(subj.age_years) / _age_factor(age)
        fl = _floor_factor(subj.floor) / _floor_factor(floor)
        adj = rate * t * size * ag * fl
        months_ago = max(0, _months_between(sale_date, subj.as_of))
        w = (1 / (1 + dist / PP.DISTANCE_SCALE_M)) * 0.5 ** (months_ago / PP.RECENCY_HALF_LIFE_MONTHS) * math.exp(-abs(math.log(subj.area_sqft / area)))
        adjusted.append({"id": str(cid), "distance_m": round(dist), "locality": locality, "sale_date": sale_date.isoformat(), "area_sqft": area,
                         "floor": floor, "age_years": age, "price": price, "rate": round(rate), "adjusted_rate": round(adj),
                         "adjustments": {"time": round(t, 4), "size": round(size, 4), "age": round(ag, 4), "floor": round(fl, 4)},
                         "weight": round(w, 5)})
    if len(adjusted) < PP.MIN_COMPARABLES:
        return {"value": None, "confidence": "NONE", "comparables": adjusted, "reason": f"only {len(adjusted)} comparable sales within 5 km"}
    pairs = [(c["adjusted_rate"], c["weight"]) for c in adjusted]
    med = weighted_quantile(pairs, 0.5)
    # robust spread of the adjusted rates: 1.4826 x median |log deviation| estimates the log-sd
    # without letting two heavily weighted comparables decide it (a weighted IQR of 15 points is too jumpy)
    devs = sorted(abs(math.log(c["adjusted_rate"] / med)) for c in adjusted)
    dispersion = 1.4826 * devs[len(devs) // 2]
    nearest = adjusted[0]["distance_m"]
    if len(adjusted) >= 10 and dispersion < 0.10 and nearest <= 1_500:
        conf = "HIGH"
    elif dispersion < 0.18:
        conf = "MEDIUM"
    else:
        conf = "LOW"
    value = int(med * subj.area_sqft)
    q80, q90 = calibration(s, subj.city, subj.segment) if calibrate else (DEFAULT_Q80, DEFAULT_Q90)
    return {"value": value, "rate_per_sqft": int(med), "low": int(value * math.exp(-q80)), "high": int(value * math.exp(q80)),
            "low90": int(value * math.exp(-q90)), "high90": int(value * math.exp(q90)), "confidence": conf,
            "dispersion": round(dispersion, 4), "q80": round(q80, 4), "comparables": adjusted}


def calibration(s: Session, city: str, segment: str, sample: int = 120) -> tuple[float, float]:
    """Split-conformal error band: leave-one-out |log error| quantiles, computed once per
    (city, segment) and stored (docs/06 §3.3). Default band when there is too little data."""
    row = s.get(AvmCalibration, (city, segment))
    if row is not None:
        return row.q80, row.q90
    ids = s.execute(select(MarketTransaction.id, MarketTransaction.lat, MarketTransaction.lon, MarketTransaction.area_sqft, MarketTransaction.floor,
                           MarketTransaction.age_years, MarketTransaction.price_paise, MarketTransaction.sale_date)
                    .where(MarketTransaction.city == city, MarketTransaction.segment == segment)).all()
    rnd = random.Random(f"{city}|{segment}")
    picked = rnd.sample(ids, min(sample, len(ids)))
    index = hpi(s, city)
    errors = []
    for tid, la, lo, area, floor, age, price, sale in picked:
        r = estimate(s, Subject(la, lo, city, segment, area, floor, age, sale), exclude=tid, index=index, calibrate=False)
        if r["value"]:
            errors.append(abs(math.log(r["value"] / price)))
    if len(errors) < 30:
        return DEFAULT_Q80, DEFAULT_Q90
    errors.sort()
    q80 = errors[min(len(errors) - 1, math.ceil(0.8 * (len(errors) + 1)) - 1)]
    q90 = errors[min(len(errors) - 1, math.ceil(0.9 * (len(errors) + 1)) - 1)]
    s.add(AvmCalibration(city=city, segment=segment, q80=q80, q90=q90, n=len(errors), built_at=utcnow()))
    s.flush()
    return q80, q90
