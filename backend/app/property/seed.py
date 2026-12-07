"""Synthetic reference data for the valuation simulator.

Production replaces these with feeds: registered-sale data (state IGR / data vendors), the
state ready-reckoner (circle rates), the RERA registry and the lender's valuer panel.

The market is generated from a known model (base rate x city price index x size / age /
floor effects x log-normal noise), so tests can check that the AVM recovers the truth.
Coordinates are approximate PIN-code centroids. All projects, promoters and valuers are
fictional.
"""

from __future__ import annotations

import math
import random
import re
from datetime import date

from sqlalchemy import func, insert, select
from sqlalchemy.orm import Session

from app.property import geo
from app.property import policy as PP
from app.property.models import CircleRate, Locality, MarketTransaction, PriceIndex, Project, Valuer

# pincode, city, state, locality, lat, lon, apartment Rs/sqft (today)
LOCALITIES = [
    ("411045", "Pune", "Maharashtra", "Baner", 18.5590, 73.7868, 9_500),
    ("411038", "Pune", "Maharashtra", "Kothrud", 18.5074, 73.8077, 11_500),
    ("411057", "Pune", "Maharashtra", "Hinjewadi", 18.5913, 73.7389, 7_200),
    ("411028", "Pune", "Maharashtra", "Hadapsar", 18.5089, 73.9260, 7_800),
    ("411014", "Pune", "Maharashtra", "Viman Nagar", 18.5679, 73.9143, 10_500),
    ("400058", "Mumbai", "Maharashtra", "Andheri West", 19.1364, 72.8296, 28_000),
    ("400076", "Mumbai", "Maharashtra", "Powai", 19.1176, 72.9060, 24_000),
    ("400601", "Thane", "Maharashtra", "Thane West", 19.2183, 72.9781, 15_000),
    ("560066", "Bengaluru", "Karnataka", "Whitefield", 12.9698, 77.7500, 8_200),
    ("560102", "Bengaluru", "Karnataka", "HSR Layout", 12.9116, 77.6389, 11_500),
    ("560024", "Bengaluru", "Karnataka", "Hebbal", 13.0358, 77.5970, 10_500),
    ("500032", "Hyderabad", "Telangana", "Gachibowli", 17.4401, 78.3489, 9_800),
    ("500084", "Hyderabad", "Telangana", "Kondapur", 17.4622, 78.3568, 8_800),
]
SEGMENT_FACTOR = {"APARTMENT": 1.0, "HOUSE": 1.15, "PLOT": 0.75, "COMMERCIAL": 1.6}
SEGMENT_MIX = (("APARTMENT", 0.70), ("HOUSE", 0.12), ("PLOT", 0.08), ("COMMERCIAL", 0.10))
CIRCLE_SHARE = 0.65  # ready-reckoner rates typically lag the market
MONTHLY_GROWTH = 0.005
HISTORY_MONTHS = 36
NOISE_SIGMA = 0.08

PROJECTS = [
    # rera_no, name, promoter, pincode, d_lat, d_lon, status, valid_until, APF, progress, units, floors
    ("P52100047711", "Green Meadows", "Kolte Patil Developers Ltd", "411045", 0.004, -0.003, "REGISTERED", date(2029, 6, 30), True, 45, 320, 22),
    ("P52100031177", "Skyline Residency", "Skyline Infra Pvt Ltd", "411057", -0.006, 0.004, "LAPSED", date(2025, 3, 31), False, 30, 180, 14),
    ("P52100029090", "Lakeview Towers", "Lakeview Habitat LLP", "411014", 0.003, 0.002, "REGISTERED", date(2028, 12, 31), False, 70, 240, 18),
    ("P51800055123", "Harbour Heights", "Seaview Realty Ltd", "400076", 0.002, -0.004, "REGISTERED", date(2028, 3, 31), True, 85, 410, 35),
    ("PRM/KA/RERA/1251/446/PR/180922/005123", "Palm Grove", "Prestige Palms Ltd", "560066", -0.003, 0.002, "REVOKED", date(2027, 1, 31), False, 20, 150, 12),
    ("P02400004455", "Cyber Vista", "Vista Homes Pvt Ltd", "500032", 0.002, 0.003, "COMPLETED", date(2026, 6, 30), True, 100, 280, 20),
]
# addresses with a registered charge in the (simulated) CERSAI search, by normalised key
CERSAI_CHARGES = {"skyline residency": {"lender": "Sunrise Housing Finance", "created": "2024-02-14", "type": "Equitable mortgage"}}

VALUERS = [
    ("val.mehta", "Anil Mehta", "Mehta & Associates (IBBI RV)", True, ["Pune", "Mumbai", "Thane"], []),
    ("val.iyer", "Lakshmi Iyer", "Iyer Valuers LLP (IBBI RV)", True, ["Pune", "Bengaluru"], []),
    ("val.khan", "Farhan Khan", "Khan Technical Services (IBBI RV)", True, ["Pune", "Mumbai", "Hyderabad"], []),
    ("val.desai", "Rohan Desai", "Desai Valuation Co. (IBBI RV)", True, ["Pune"], ["Kolte Patil Developers Ltd"]),
    ("tech.patil", "Sneha Patil", "NIRNAY in-house technical team", False, ["Pune", "Mumbai", "Thane", "Bengaluru", "Hyderabad"], []),
    ("val.rao", "Venkat Rao", "Rao & Reddy Valuers (IBBI RV)", True, ["Hyderabad", "Bengaluru"], []),
]


def name_key(s: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def month_add(d: date, months: int) -> date:
    y, m = divmod(d.year * 12 + d.month - 1 + months, 12)
    return date(y, m + 1, 1)


def hpi_series(today: date) -> list[tuple[str, float]]:
    start = month_add(today.replace(day=1), -HISTORY_MONTHS)
    return [(month_add(start, i).strftime("%Y-%m"), round(100 * (1 + MONTHLY_GROWTH) ** i, 4)) for i in range(HISTORY_MONTHS + 1)]


def true_rate(base: int, segment: str, area: int, age: int, floor: int | None, hpi_ratio: float) -> float:
    """The generating model (the AVM never sees it; tests compare against it)."""
    size = (area / 1000) ** PP.SIZE_ELASTICITY
    aged = 1 - min(PP.AGE_DEPRECIATION_CAP, PP.AGE_DEPRECIATION * age)
    fl = 1 + min(PP.FLOOR_PREMIUM_CAP, PP.FLOOR_PREMIUM * (floor or 0))
    return base * SEGMENT_FACTOR[segment] * size * aged * fl * hpi_ratio


def seeded(s: Session) -> bool:
    return bool(s.scalar(select(func.count()).select_from(Locality)))


def seed(s: Session, today: date, per_locality: int = 400, rng_seed: int = 2026) -> int:
    """Idempotent: does nothing if the reference data already exists."""
    if seeded(s):
        return 0
    rnd = random.Random(rng_seed)
    hpi = hpi_series(today)
    cities = sorted({c for _, c, *_ in LOCALITIES})
    s.execute(insert(PriceIndex), [{"city": c, "month": m, "value": v} for c in cities for m, v in hpi])
    s.execute(insert(Locality), [{"pincode": p, "city": c, "state": st, "name": n, "lat": la, "lon": lo} for p, c, st, n, la, lo, _ in LOCALITIES])
    s.execute(insert(CircleRate), [{"pincode": p, "segment": seg, "city": c, "locality": n,
                                    "rate_per_sqft_paise": int(base * SEGMENT_FACTOR[seg] * CIRCLE_SHARE) * 100, "effective_from": date(today.year, 4, 1)}
                                   for p, c, _, n, _, _, base in LOCALITIES for seg in SEGMENT_FACTOR])
    loc = {p: (c, la, lo) for p, c, _, _, la, lo, _ in LOCALITIES}
    s.execute(insert(Project), [{"rera_no": r, "name": n, "name_key": name_key(n), "promoter": pr, "city": loc[p][0], "pincode": p,
                                 "lat": loc[p][1] + dla, "lon": loc[p][2] + dlo, "status": st, "valid_until": vu, "approved_for_funding": apf,
                                 "progress_pct": pg, "units": u, "floors": f}
                                for r, n, pr, p, dla, dlo, st, vu, apf, pg, u, f in PROJECTS])
    s.execute(insert(Valuer), [{"id": i, "name": n, "firm": f, "independent": ind, "cities": cs, "linked_parties": lp, "active": True}
                               for i, n, f, ind, cs, lp in VALUERS])
    rows = []
    last = len(hpi) - 1
    for pincode, city, _, name, lat, lon, base in LOCALITIES:
        for _ in range(per_locality):
            r = rnd.random()
            segment = next((seg for seg, cum in _cumulative(SEGMENT_MIX) if r <= cum), "APARTMENT")
            # within ~2 km of the centroid
            dist = abs(rnd.gauss(0, 1_000))
            bearing = rnd.uniform(0, 2 * math.pi)
            la = lat + dist * math.cos(bearing) / 111_320
            lo = lon + dist * math.sin(bearing) / (111_320 * math.cos(math.radians(lat)))
            area = int(rnd.lognormvariate(math.log({"APARTMENT": 1050, "HOUSE": 1900, "PLOT": 2400, "COMMERCIAL": 700}[segment]), 0.35))
            area = max(250, min(area, 8000))
            floor = rnd.randint(0, 30) if segment in ("APARTMENT", "COMMERCIAL") else None
            age = rnd.choice([0, 0, 1, 2, 3, 5, 8, 10, 12, 15, 20, 25]) if segment != "PLOT" else 0
            mi = rnd.randint(0, last - 1)
            month, idx = hpi[mi]
            rate = true_rate(base, segment, area, age, floor, idx / hpi[last][1]) * math.exp(rnd.gauss(0, NOISE_SIGMA))
            sale = date(int(month[:4]), int(month[5:]), rnd.randint(1, 28))
            rows.append({"city": city, "locality": name, "pincode": pincode, "lat": la, "lon": lo, "geohash": geo.encode(la, lo, 9),
                         "segment": segment, "area_sqft": area, "floor": floor, "age_years": age, "price_paise": int(rate * area) * 100,
                         "sale_date": sale, "project": None})
    s.execute(insert(MarketTransaction), rows)
    return len(rows)


def _cumulative(mix):
    total = 0.0
    for seg, share in mix:
        total += share
        yield seg, total
