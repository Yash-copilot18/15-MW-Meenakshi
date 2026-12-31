"""Performance ratio: the figure the client reads off the dashboard tile.

The tile used to be capped at 100, which meant that on an ordinary clear day it
showed a flat 100 regardless of how the plant had actually done. The cap was
hiding a wrong denominator: energy was referenced to the 15 MW AC rating while
the array clips at that rating for hours, so the arithmetic ran near 113%.

These checks assert the measurement behind the fix, not just the code. The
reference capacity has to be large enough that no day in the archive can exceed
100% on its own, and the ratios it produces have to be plant-plausible rather
than merely under the line.

Run:  ./venv/Scripts/python.exe tests/test_performance_ratio.py
"""

import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app import site                                            # noqa: E402
from app.routers.dashboard import (                             # noqa: E402
    MAX_PLAUSIBLE_PR,
    MIN_INSOLATION_KWH_M2,
    performance_ratio as pr,
)

PASS = FAIL = SKIP = 0
_FAILED = []


def check(label, got, want):
    global PASS, FAIL
    if got == want:
        PASS += 1
    else:
        FAIL += 1
        _FAILED.append(label)
        print(f"  FAIL  {label}\n        got  {got!r}\n        want {want!r}")


def near(label, got, want, tol):
    global PASS, FAIL
    if got is not None and abs(got - want) <= tol:
        PASS += 1
    else:
        FAIL += 1
        _FAILED.append(label)
        print(f"  FAIL  {label}\n        got  {got!r}\n        want {want!r} +/- {tol}")


def section(name):
    print(f"\n{name}\n" + "-" * len(name))


# ─────────────────────────────────────────────────────────────────────────────
section("What the ratio is referenced against")
# ─────────────────────────────────────────────────────────────────────────────
check("the PR denominator is the DC array, not the AC rating",
      site.PLANT_DC_CAPACITY_MWP > site.PLANT_CAPACITY_MW, True)
near("and the array is oversized by about a third, as the clipping implies",
     site.PLANT_DC_CAPACITY_MWP / site.PLANT_CAPACITY_MW, 1.32, 0.12)
check("the plant keeps its AC rating for everything else",
      site.PLANT_CAPACITY_MW, 15.0)

# ─────────────────────────────────────────────────────────────────────────────
section("The formula")
# ─────────────────────────────────────────────────────────────────────────────
# A day that generated exactly the array's nameplate for one full-sun hour:
# E = P0 x 1 h, H = 1 kWh/m2, so PR is 100% by construction.
check("nameplate output under one full sun is 100%",
      pr(site.PLANT_DC_CAPACITY_MWP, 1.0), 100.0)
check("half of that is 50%",
      pr(site.PLANT_DC_CAPACITY_MWP / 2, 1.0), 50.0)
near("and the ratio is independent of how long the sun was out",
     pr(site.PLANT_DC_CAPACITY_MWP * 5 * 0.8, 5.0), 80.0, 0.05)

# A real day from the archive, worked by hand:
#   2026-11-13: 107.24 MWh exported against 6.47 kWh/m2 plane-of-array.
#   (107.24 / 19.8) / 6.47 x 100 = 83.7%
near("2026-11-13 reports the ratio the meter and the pyranometer imply",
     pr(107.24, 6.47), 83.7, 0.2)

# ─────────────────────────────────────────────────────────────────────────────
section("What it refuses to report")
# ─────────────────────────────────────────────────────────────────────────────
check("before first light there is no ratio, not a zero",
      pr(0.0, 0.0), None)
check("a trickle of irradiation is still not enough to divide by",
      pr(0.4, MIN_INSOLATION_KWH_M2), None)
check("nor is energy without irradiation - that is a dead pyranometer",
      pr(40.0, 0.0), None)

# The six corrupt-meter days. Each read hundreds or thousands of MWh against a
# 15 MW plant; the arithmetic lands at 942-4,489%.
check("a meter reading 929 MWh against a 15 MW plant reports nothing",
      pr(929.34, 4.98), None)
check("and so does the worst of them at 2,954 MWh",
      pr(2954.64, 3.32), None)
check("the ceiling is an impossibility check, not a cap",
      pr(site.PLANT_DC_CAPACITY_MWP * 1.0001, 1.0), None)
check("a ratio exactly at the ceiling is still reported",
      pr(site.PLANT_DC_CAPACITY_MWP, 1.0), MAX_PLAUSIBLE_PR)

# ─────────────────────────────────────────────────────────────────────────────
section("Live archive")
# ─────────────────────────────────────────────────────────────────────────────
# The assertion the cap was standing in for: across every day the plant has
# recorded, nothing the tile shows may exceed 100%, and the figures it does
# show have to look like a solar plant rather than like arithmetic that merely
# squeaked under the line.
try:
    from dotenv import load_dotenv
    load_dotenv()
    from sqlalchemy import text
    from app.database.session import SessionLocal
    db = SessionLocal()
    rows = db.execute(text("""
        WITH e AS (SELECT CAST([LocalCol] AS DATE) d,
                          MAX([TODAY_EXPORT_ENERGY])/1000.0 mwh
                   FROM [ICR1_OG_MFM] WITH (NOLOCK)
                   GROUP BY CAST([LocalCol] AS DATE)),
             h AS (SELECT CAST([LocalCol] AS DATE) d,
                          MAX([CUMMULATIVE_GTI_IRRADIATION]) gti
                   FROM [WMS] WITH (NOLOCK)
                   GROUP BY CAST([LocalCol] AS DATE))
        SELECT e.d, e.mwh, h.gti FROM e JOIN h ON h.d = e.d ORDER BY e.d
    """)).fetchall()
except Exception as e:                                    # noqa: BLE001
    SKIP += 1
    print(f"  SKIP  live archive unreachable: {e}")
    rows = []

if rows:
    ratios = [(d, pr(float(m or 0), float(g or 0))) for d, m, g in rows]
    shown  = [(d, p) for d, p in ratios if p is not None]

    check("the archive still covers the days these figures were measured on",
          len(rows) >= 40, True)
    check("no day the tile would show exceeds 100%",
          [(str(d), p) for d, p in shown if p > MAX_PLAUSIBLE_PR], [])
    check("and the tile is not pinned at 100 either - that was the old cap",
          [(str(d), p) for d, p in shown if p == MAX_PLAUSIBLE_PR], [])
    check("most days do report a ratio", len(shown) >= 30, True)
    check("the days it refuses are the corrupt meter plus the dark day",
          len(ratios) - len(shown), 7)

    vals = [p for _, p in shown]
    check("every reported ratio is a plant-plausible figure",
          [(str(d), p) for d, p in shown if not 30.0 <= p <= 100.0], [])
    near("and the mean sits where a tropical plant's does",
         sum(vals) / len(vals), 83.4, 3.0)

    # The point of the whole change: against the AC rating these same days
    # would have run over, which is what the cap was flattening.
    over_ac = [d for d, m, g in rows
               if float(g or 0) > MIN_INSOLATION_KWH_M2 and float(m or 0) > 0
               and (float(m) / site.PLANT_CAPACITY_MW) / float(g) * 100 > 100]
    check("against the AC rating most days would have broken 100%",
          len(over_ac) >= 25, True)
    db.close()

print("\n" + "-" * 13 + f"\n\n{PASS} passed, {FAIL} failed, {SKIP} skipped")
if _FAILED:
    print("\nFailed:")
    for f in _FAILED:
        print("  -", f)
sys.exit(1 if FAIL else 0)
