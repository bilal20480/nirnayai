"""Valuation policy (docs/06 §2). Values from RBI or a statute are marked as such; the rest
are lender assumptions for the demo. Versioned, so every valuation records which rules produced it."""

from decimal import Decimal

POLICY_VERSION = "valuation-2026.12.1"

# RBI HFC Master Direction 2021: number of valuation reports (amounts in paise)
TWO_REPORTS_LOAN = 50_00_000 * 100            # loan >= Rs 50 L: two reports, at least one independent
TWO_INDEPENDENT_LOAN = 75_00_000 * 100        # loan >= Rs 75 L: two independent reports
TWO_INDEPENDENT_PROPERTY = 1_00_00_000 * 100  # property >= Rs 1 Cr: two independent reports

# Income-tax Act ss. 43CA / 50C / 56(2)(x): agreement may be up to 10 % below the stamp-duty value
CIRCLE_TOLERANCE = Decimal("0.10")

# Lender assumptions
INFLATION_TOLERANCE = Decimal("0.15")   # agreement above AVM P90 by more than this -> flag
VALUER_GAP_TOLERANCE = Decimal("0.15")  # two reports differ by more than this -> third report
AVM_GAP_TOLERANCE = Decimal("0.20")     # lower valuer value differs from AVM by more than this -> review
K_COMPARABLES = 15
MIN_COMPARABLES = 5
MAX_COMPARABLE_AGE_MONTHS = 36
MAX_COMPARABLE_DISTANCE_M = 5_000
DISTANCE_SCALE_M = 500
RECENCY_HALF_LIFE_MONTHS = 12
SIZE_ELASTICITY = -0.043   # about -3 % per sqft rate per doubling of area (2 ** -0.043 = 0.97)
AGE_DEPRECIATION = 0.01    # per year
AGE_DEPRECIATION_CAP = 0.30
FLOOR_PREMIUM = 0.005      # per floor
FLOOR_PREMIUM_CAP = 0.10
VALUER_ROTATION_WINDOW = 5  # a valuer may do at most 2 of the last 5 valuations on the same project
VALUER_ROTATION_MAX = 2

REALISABLE = {"RESIDENTIAL": Decimal("0.90"), "COMMERCIAL": Decimal("0.80"), "INDUSTRIAL": Decimal("0.75")}
DISTRESS = {"RESIDENTIAL": Decimal("0.75"), "COMMERCIAL": Decimal("0.65"), "INDUSTRIAL": Decimal("0.60")}

CLASS_OF = {"APARTMENT": "RESIDENTIAL", "INDEPENDENT_HOUSE": "RESIDENTIAL", "VILLA": "RESIDENTIAL", "PLOT": "RESIDENTIAL",
            "COMMERCIAL_SHOP": "COMMERCIAL", "COMMERCIAL_OFFICE": "COMMERCIAL", "INDUSTRIAL": "INDUSTRIAL"}
# comparables are searched within the same market segment
SEGMENT_OF = {"APARTMENT": "APARTMENT", "INDEPENDENT_HOUSE": "HOUSE", "VILLA": "HOUSE", "PLOT": "PLOT",
              "COMMERCIAL_SHOP": "COMMERCIAL", "COMMERCIAL_OFFICE": "COMMERCIAL", "INDUSTRIAL": "INDUSTRIAL"}
