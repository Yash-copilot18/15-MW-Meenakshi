# app/routers/dashboard.py
"""
Dashboard endpoints for 15 MW Meenakshi.

The response shapes are the same as the other sites, so the front-end is
unchanged code. What is different is where the numbers come from, because this
plant has no PPC block:

  plant power      DASHBORAD_TREND."ACTIVE POWER"      kW, one sample a minute
  plant energy     ICR1_OG_MFM.TODAY_EXPORT_ENERGY     kWh, resets at midnight
  lifetime energy  ICR1_OG_MFM.TOTAL_EXPORT_ENERGY     MWh, monotonic
  weather          WMS                                 W/m2, kWh/m2, C, %, m/s
  per-inverter     ICR1/ICR2_INVERTER1/2               kW, kWh, C

Two things about the units are worth stating, because they are not uniform and
getting them wrong would silently scale the whole dashboard by a thousand.
`TODAY_*` energy columns are kWh; `TOTAL_*` columns are MWh. That is not a
guess: on 2026-12-01 the outgoing meter read TODAY_EXPORT_ENERGY 28,666 while
TOTAL_EXPORT_ENERGY rose by exactly 28.666 over the same day, and the same
relationship holds on every other day in the archive.

Plant energy is taken from the outgoing meter rather than from DGR's
per-inverter columns. ICR2 feeds through ICR1's outgoing feeder, so
ICR1_OG_MFM is the whole plant's export - its 28,666 kWh against the four
inverters' 28.99 MWh on the same day is the transformer and line loss. The DGR
columns were the obvious alternative and are not used because they carry
spikes: 2,340 MWh on 2026-11-30 for a 15 MW plant, where the meter says 101.5.
"""

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session
from sqlalchemy import text
from typing import Optional
from datetime import date, timedelta
import logging
import re

from app.database.session import get_db
from app import site
from app.services import freshness

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/dashboard", tags=["Dashboard"])

# The outgoing feeder that carries the whole plant. Named in `site` so the
# dashboard and the generation reports cannot drift onto different meters.
PLANT_METER = site.PLANT_METER_TABLE

# The day's export, with impossible meter samples rejected. See
# site.DAILY_ENERGY_CEILING_KWH for why this guard exists and how it was checked.
TODAY_KWH = (f"CASE WHEN CAST(TODAY_EXPORT_ENERGY AS FLOAT) "
             f"<= {site.DAILY_ENERGY_CEILING_KWH} "
             f"THEN CAST(TODAY_EXPORT_ENERGY AS FLOAT) END")
_INV_RE = re.compile(r"^ICR\d+_INVERTER\d+$")

# Inverter cabinet temperature bands, used for the status chip.
_TEMP_WARN, _TEMP_CRIT = 60.0, 75.0


def _f(v, default=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _pct_change(current: float, previous: float):
    """Percent change against a prior reading; (None, True) with no baseline."""
    if not previous or previous <= 0:
        return None, True
    pct = (current - previous) / previous * 100
    return f"{pct:+.1f}%", pct >= 0


# ── Performance ratio ─────────────────────────────────────────────────────────
#
# Energy out cannot exceed energy in. A ratio above 100% is therefore never a
# plant condition - it is a wrong denominator or a broken sensor - so this
# returns no figure rather than a capped one. Showing a flat 100 would read as
# a perfect plant to anyone looking at the tile, which is the opposite of true.
MAX_PLAUSIBLE_PR = 100.0

# Below this the day has barely started: H is near zero and the quotient is
# meaningless, not small. 0.05 kWh/m2 is roughly the first three minutes of
# first light at this site.
MIN_INSOLATION_KWH_M2 = 0.05


def performance_ratio(today_mwh: float, gti_cumm: float) -> Optional[float]:
    """PR as a percentage, or None when the inputs cannot support one.

    IEC 61724 energy form:

        PR = (E / P0) / (H_poa / G_stc)

    with G_stc = 1 kW/m2, so the reference yield is numerically H_poa in
    kWh/m2 and the expression reduces to (E / P0) / H_poa. Both E and H are
    counters accumulating to the same instant, so a part-finished day gives a
    valid ratio - the tile is live from first light, not only at midnight.

    P0 is `site.PLANT_DC_CAPACITY_MWP`, the DC array nameplate, and NOT the
    15 MW AC rating. This is the whole of the fix for the ratio reading above
    100: the array clips at its AC rating for hours on a clear day, so
    referencing energy to 15 MW divides by a capacity the plant does not have
    and lands near 113% on an ordinary day. Against the measured 19.8 MWp the
    same 33 clean days in the archive come out at 42.6-99.0%, mean 83.4%, which
    is this plant's actual ratio. See app/config.py for how 19.8 was measured.

    Returns None in two cases, both of which the dashboard renders as "--":

      * Before there is enough irradiation to divide by.
      * When the arithmetic still exceeds 100%. Six days in the archive carry
        an export meter that read 929-2,954 MWh against a 15 MW plant; those
        are a meter fault, and the honest tile is empty.
    """
    if gti_cumm <= MIN_INSOLATION_KWH_M2 or today_mwh <= 0:
        return None
    if site.PLANT_DC_CAPACITY_MWP <= 0:
        return None
    ratio = (today_mwh / site.PLANT_DC_CAPACITY_MWP) / gti_cumm * 100
    return round(ratio, 1) if ratio <= MAX_PLAUSIBLE_PR else None


# ── KPIs ──────────────────────────────────────────────────────────────────────
@router.get("/kpis", summary="Live plant KPIs")
def get_kpis(db: Session = Depends(get_db)):
    try:
        # Latest plant power and irradiance, from the dashboard trend series.
        trend = db.execute(text(f"""
            SELECT TOP 1 TimeCol, [{site.TREND_POWER}], [{site.TREND_GHI}], [{site.TREND_GTI}]
            FROM [{site.TREND_TABLE}]
            ORDER BY TimeCol DESC, MSecCol DESC
        """)).fetchone()

        # Energy, from the outgoing meter. TODAY_ is kWh, TOTAL_ is MWh.
        meter = db.execute(text(f"""
            SELECT TOP 1 TimeCol, {TODAY_KWH}, TOTAL_EXPORT_ENERGY,
                   YESTERDAY_EXPORT_ENERGY, TOTAL_ACTIVE_POWER, FREQUENCY,
                   POWER_FACTOR, AVERAGE_LINE_VOLTAGE
            FROM [{PLANT_METER}]
            ORDER BY TimeCol DESC, MSecCol DESC
        """)).fetchone()

        wms = db.execute(text(f"""
            SELECT TOP 1 GHI_IRRADIATION, CUMMULATIVE_GHI_IRRADIATION,
                   GTI_IRRADIATION, CUMMULATIVE_GTI_IRRADIATION,
                   MODULE_TEMPERATURE, AMBIENT_TEMPERATURE, WIND_SPEED, HUMIDITY
            FROM [{site.WMS_TABLE}]
            ORDER BY TimeCol DESC, MSecCol DESC
        """)).fetchone()

        # Power 15 minutes ago, for an honest change figure rather than a made-up one.
        prior = db.execute(text(f"""
            SELECT TOP 1 [{site.TREND_POWER}] FROM [{site.TREND_TABLE}]
            WHERE TimeCol <= DATEADD(MINUTE, -15, (SELECT MAX(TimeCol) FROM [{site.TREND_TABLE}]))
            ORDER BY TimeCol DESC, MSecCol DESC
        """)).scalar()

        current_mw = round(_f(trend[1] if trend else 0) / 1000.0, 3)
        today_mwh  = round(_f(meter[1] if meter else 0) / 1000.0, 2)
        yday_mwh   = round(_f(meter[3] if meter else 0) / 1000.0, 2)
        lifetime   = round(_f(meter[2] if meter else 0), 1)          # already MWh

        # Month and year to date: the day's own meter reading, summed.
        md = db.execute(text(f"""
            SELECT
              SUM(CASE WHEN d >= DATEFROMPARTS(YEAR(mx), MONTH(mx), 1) THEN e ELSE 0 END) AS month_,
              SUM(CASE WHEN d >= DATEFROMPARTS(YEAR(mx), 1, 1)        THEN e ELSE 0 END) AS year_
            FROM (SELECT CAST(TimeCol AS DATE) d,
                         MAX({TODAY_KWH})/1000.0 e,
                         (SELECT MAX(TimeCol) FROM [{PLANT_METER}]) mx
                  FROM [{PLANT_METER}] GROUP BY CAST(TimeCol AS DATE)) x
        """)).fetchone()
        monthly_mwh = round(_f(md[0] if md else 0), 2)
        yearly_mwh  = round(_f(md[1] if md else 0), 2)

        # How many inverters are actually producing right now.
        running = 0
        for inv in site.INVERTERS:
            p = db.execute(text(f"""
                SELECT TOP 1 [{site.INVERTER_POWER_COL}] FROM [{inv}]
                ORDER BY TimeCol DESC, MSecCol DESC
            """)).scalar()
            if _f(p) > 0:
                running += 1

        ghi         = _f(wms[0] if wms else 0)
        gti_cumm    = _f(wms[3] if wms else 0)      # kWh/m2, resets daily
        module_temp = _f(wms[4] if wms else 0)
        air_temp    = _f(wms[5] if wms else 0)
        wind_speed  = _f(wms[6] if wms else 0)
        humidity    = _f(wms[7] if wms else 0)

        pr = performance_ratio(today_mwh, gti_cumm)

        # Grid availability as the SCADA reports it, not inferred.
        avail = db.execute(text(f"""
            SELECT TOP 1 GRID_AVAILABILITY FROM [{site.DGR_TABLE}]
            ORDER BY TimeCol DESC, MSecCol DESC
        """)).scalar()

        power_change,  power_up  = _pct_change(current_mw, round(_f(prior) / 1000.0, 3))
        energy_change, energy_up = _pct_change(today_mwh, yday_mwh)

        return {
            # When the PLANT last wrote - not when the browser last asked. The
            # page polls every eight seconds and would otherwise redraw a dead
            # feed's last reading as a live one.
            "freshness": freshness.report(db, PLANT_METER),
            "today_energy":      {"value": today_mwh,  "unit": "MWh", "label": "Today's Energy",    "change": energy_change, "up": energy_up},
            "current_power":     {"value": current_mw, "unit": "MW",  "label": "Current Power",     "change": power_change,  "up": power_up},
            "performance_ratio": {"value": pr, "unit": "%", "label": "Performance Ratio", "change": None, "up": True},
            "availability":      {"value": round(_f(avail), 1), "unit": "%", "label": "Availability", "change": None, "up": True},
            "monthly_energy":    {"value": monthly_mwh, "unit": "MWh", "label": "Monthly Energy"},
            "yearly_energy":     {"value": yearly_mwh,  "unit": "MWh", "label": "Yearly Energy"},
            "lifetime_energy":   {"value": lifetime,    "unit": "MWh", "label": "Lifetime Energy"},
            "inverters_running": {"value": running,     "unit": "",    "label": "Inverters Running"},
            "grid_frequency":    {"value": round(_f(meter[5] if meter else 0), 3), "unit": "Hz", "label": "Grid Frequency"},
            "grid_voltage":      {"value": round(_f(meter[7] if meter else 0), 3), "unit": "kV", "label": "Grid Voltage"},
            "power_factor":      {"value": round(abs(_f(meter[6] if meter else 0)), 3), "unit": "", "label": "Power Factor"},
            "ghi_irradiation":   {"value": round(ghi, 1),         "unit": "W/m2", "label": "GHI Irradiation"},
            "module_temp":       {"value": round(module_temp, 1), "unit": "C",    "label": "Module Temp"},
            "wind_speed":        {"value": round(wind_speed, 1),  "unit": "m/s",  "label": "Wind Speed"},
            "air_temp":          {"value": round(air_temp, 1),    "unit": "C",    "label": "Air Temperature"},
            "humidity":          {"value": round(humidity, 1),    "unit": "%",    "label": "Humidity"},
        }
    except Exception as e:
        logger.error("Dashboard KPI error: %s", e, exc_info=True)
        return _fallback_kpis()


def _fallback_kpis():
    """Labels kept, values null so the UI renders em-dashes.

    Never a fabricated number: an empty tile says 'no reading', which is the
    truth when the query failed. The freshness block says the feed is not live
    for the same reason - a query that failed is not evidence that the plant
    is reporting.
    """
    keys = [
        ("today_energy", "MWh", "Today's Energy"), ("current_power", "MW", "Current Power"),
        ("performance_ratio", "%", "Performance Ratio"), ("availability", "%", "Availability"),
        ("monthly_energy", "MWh", "Monthly Energy"), ("yearly_energy", "MWh", "Yearly Energy"),
        ("lifetime_energy", "MWh", "Lifetime Energy"), ("inverters_running", "", "Inverters Running"),
        ("grid_frequency", "Hz", "Grid Frequency"), ("grid_voltage", "kV", "Grid Voltage"),
        ("power_factor", "", "Power Factor"), ("ghi_irradiation", "W/m2", "GHI Irradiation"),
        ("module_temp", "C", "Module Temp"), ("wind_speed", "m/s", "Wind Speed"),
        ("air_temp", "C", "Air Temperature"), ("humidity", "%", "Humidity"),
    ]
    out = {k: {"value": None, "unit": u, "label": l, "change": None, "up": True}
           for k, u, l in keys}
    out["freshness"] = {"as_of": None, "as_of_display": None,
                        "age_seconds": None, "live": False}
    return out


# ── Power trend ───────────────────────────────────────────────────────────────
#
# The generating day, in plant-local time. Generation at Sivagangai starts a
# little after first light and is over before 19:00, so the chart draws that
# window and nothing else: a solar curve plotted across a full 24 hours is
# mostly flat zero, and the shape that matters is squeezed into the middle.
#
# These are clock bounds for the axis, not a filter on what the plant reported.
# A reading outside them would still be real, and the archive is not edited to
# remove it - it is simply off the left or right edge of this one chart.
TREND_START_MIN = 5 * 60 + 30     # 05:30
TREND_END_MIN   = 19 * 60 + 30    # 19:30
TREND_STEP_MIN  = 1               # one point a minute, matching the historian


@router.get("/power-trend", summary="Per-minute power and irradiance for a day")
def get_power_trend(
    date_: Optional[str] = Query(default=None, alias="date", description="YYYY-MM-DD"),
    db: Session = Depends(get_db),
):
    """Per-minute averages for one day, 05:30 to 19:30 plant-local time.

    One point a minute, which is the historian's own cadence, so the line moves
    as the plant does instead of stepping once every half hour.

    The day defaults to the latest the telemetry actually holds, not the wall
    clock, so the chart is never blank just because the archive stops yesterday.

    Time is read from `LocalCol`, not `TimeCol`. `TimeCol` is UTC: on
    2026-12-01 it runs 00:00 to 04:59 for readings that `LocalCol` stamps
    05:30 to 10:29. Plotted against `TimeCol` the chart put the plant's
    sunrise at midnight and its peak at 4 a.m., which is what the client saw.

    Every minute in the window is returned, in order. A minute the archive has
    no reading for carries `power: null` - never 0.0, which would draw a plant
    sitting idle at a time when nothing is actually known.
    """
    def _slots():
        m = TREND_START_MIN
        while m <= TREND_END_MIN:
            yield m
            m += TREND_STEP_MIN

    try:
        # Which day the chart is for, settled first so the label below and the
        # rows below are certain to be the same day.
        day = db.execute(text(f"""
            SELECT CONVERT(VARCHAR(10), COALESCE(TRY_CONVERT(DATE, :d),
                (SELECT CAST(MAX(LocalCol) AS DATE) FROM [{site.TREND_TABLE}])), 23)
        """), {"d": date_}).scalar()

        rows = db.execute(text(f"""
            DECLARE @d DATE = TRY_CONVERT(DATE, :d);
            SELECT DATEDIFF(MINUTE, CAST(@d AS DATETIME), LocalCol)
                     / {TREND_STEP_MIN} * {TREND_STEP_MIN}      AS slot_min,
                   AVG(CAST([{site.TREND_POWER}] AS FLOAT))     AS avg_kw,
                   MAX(CAST([{site.TREND_POWER}] AS FLOAT))     AS max_kw,
                   AVG(CAST([{site.TREND_GHI}]   AS FLOAT))     AS ghi
            FROM [{site.TREND_TABLE}] WITH (NOLOCK)
            WHERE CAST(LocalCol AS DATE) = @d
            GROUP BY DATEDIFF(MINUTE, CAST(@d AS DATETIME), LocalCol)
                       / {TREND_STEP_MIN} * {TREND_STEP_MIN}
            ORDER BY slot_min
        """), {"d": day}).fetchall()

        by_slot = {int(r[0]): r for r in rows if r[0] is not None}

        out = []
        for m in _slots():
            r = by_slot.get(m)
            label = f"{m // 60:02d}:{m % 60:02d}"
            if r is None:
                # No reading this minute. Null, so the line breaks here rather
                # than dropping to the floor and back.
                out.append({"hour": label, "power": None, "max_power": None,
                            "grid_power": None, "ghi": None})
                continue
            out.append({
                "hour":       label,
                "power":      round(_f(r[1]) / 1000.0, 3),
                "max_power":  round(_f(r[2]) / 1000.0, 3),
                "grid_power": round(_f(r[1]) / 1000.0, 3),
                "ghi":        round(_f(r[3]), 1),
            })

        return {"date": day, "data": out}
    except Exception as e:
        logger.error("Power trend error: %s", e, exc_info=True)
        return {"date": date_, "data": []}


# ── Daily energy ──────────────────────────────────────────────────────────────
@router.get("/daily-energy", summary="Daily export for the last N days")
def get_daily_energy(days: int = Query(default=7, ge=1, le=90), db: Session = Depends(get_db)):
    """Every day in the window, including days with no telemetry, which come back
    as 0 rather than being skipped - a gap in the bars is a real gap."""
    try:
        max_date = db.execute(text(
            f"SELECT CAST(MAX(TimeCol) AS DATE) FROM [{PLANT_METER}]")).scalar()
        if max_date is None:
            return {"days": days, "unit": "MWh", "data": []}
        start = max_date - timedelta(days=days - 1)

        rows = db.execute(text(f"""
            ;WITH cal AS (
                SELECT CAST(:start AS DATE) AS d
                UNION ALL SELECT DATEADD(DAY, 1, d) FROM cal WHERE d < :maxd
            ),
            agg AS (
                SELECT CAST(TimeCol AS DATE) AS d,
                       MAX({TODAY_KWH}) / 1000.0 AS e
                FROM [{PLANT_METER}]
                WHERE TimeCol >= :start AND TimeCol < DATEADD(DAY, 1, :maxd)
                GROUP BY CAST(TimeCol AS DATE)
            )
            SELECT cal.d, COALESCE(agg.e, 0) FROM cal
            LEFT JOIN agg ON agg.d = cal.d ORDER BY cal.d
            OPTION (MAXRECURSION 366);
        """), {"start": start, "maxd": max_date}).fetchall()

        return {
            "days": days, "unit": "MWh",
            "data": [{"date": str(r[0]),
                      "label": r[0].strftime("%d/%m") if r[0] else "--/--",
                      "energy": round(_f(r[1]), 2)} for r in rows],
        }
    except Exception as e:
        logger.error("Daily energy error: %s", e, exc_info=True)
        return {"days": days, "unit": "MWh", "data": []}


# ── Monthly energy ────────────────────────────────────────────────────────────
_MONTHS = ["", "Jan", "Feb", "Mar", "Apr", "May", "Jun",
           "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


@router.get("/monthly-energy", summary="Monthly export, Jan-Dec, for a year")
def get_monthly_energy(year: Optional[int] = Query(default=None), db: Session = Depends(get_db)):
    try:
        latest = db.execute(text(
            f"SELECT MAX(TimeCol) FROM [{PLANT_METER}]")).scalar()
        if latest is None:
            return {"year": year, "unit": "MWh", "years": [], "current_month": 0, "data": []}
        years = [int(r[0]) for r in db.execute(text(
            f"SELECT DISTINCT YEAR(TimeCol) FROM [{PLANT_METER}] ORDER BY 1")).fetchall()]
        target = year or latest.year

        rows = db.execute(text(f"""
            SELECT MONTH(d) m, SUM(e) e FROM (
                SELECT CAST(TimeCol AS DATE) d,
                       MAX({TODAY_KWH})/1000.0 e
                FROM [{PLANT_METER}] WHERE YEAR(TimeCol) = :y
                GROUP BY CAST(TimeCol AS DATE)) x
            GROUP BY MONTH(d) ORDER BY MONTH(d)
        """), {"y": target}).fetchall()

        by_month = {int(r[0]): round(_f(r[1]), 2) for r in rows}
        return {
            "year": target, "unit": "MWh", "years": years,
            "current_month": latest.month if target == latest.year else 0,
            "data": [{"month": m, "label": _MONTHS[m], "energy": by_month.get(m, 0)}
                     for m in range(1, 13)],
        }
    except Exception as e:
        logger.error("Monthly energy error: %s", e, exc_info=True)
        return {"year": year, "unit": "MWh", "years": [], "current_month": 0, "data": []}


# ── Irradiance vs power ───────────────────────────────────────────────────────
@router.get("/irradiance-power", summary="Each inverter's power against irradiance")
def get_irradiance_power(
    date_: Optional[str] = Query(default=None, alias="date"),
    db: Session = Depends(get_db),
):
    try:
        irr_row = db.execute(text(f"""
            SELECT TOP 1 TimeCol, GHI_IRRADIATION FROM [{site.WMS_TABLE}]
            WHERE GHI_IRRADIATION IS NOT NULL
            ORDER BY TimeCol DESC, MSecCol DESC
        """)).fetchone()
        if not irr_row:
            return {"data": [], "irradiance": None, "timestamp": None, "count": 0}

        points, ts = [], irr_row[0]
        for inv in site.INVERTERS:
            r = db.execute(text(f"""
                SELECT TOP 1 TimeCol, [{site.INVERTER_POWER_COL}] FROM [{inv}]
                ORDER BY TimeCol DESC, MSecCol DESC
            """)).fetchone()
            if r and r[1] is not None:
                points.append({"name": inv.replace("_", " "),
                               "irr": round(_f(irr_row[1]), 1),
                               "pwr": round(_f(r[1]) / 1000.0, 3)})
                ts = r[0] or ts

        if not points:
            return {"data": [], "irradiance": None, "timestamp": None, "count": 0}
        return {
            "data": points, "irradiance": round(_f(irr_row[1]), 1),
            "unit_x": "W/m²", "unit_y": "MW", "count": len(points),
            "timestamp": ts.strftime("%d/%m/%Y %H:%M:%S") if ts else None,
        }
    except Exception as e:
        logger.error("Irradiance power error: %s", e, exc_info=True)
        return {"data": [], "irradiance": None, "timestamp": None, "count": 0}


# ── Active alarms ─────────────────────────────────────────────────────────────
@router.get("/alarms", summary="Conditions standing now, from the trip flags")
def get_dashboard_alarms(limit: int = Query(default=6, ge=1, le=50),
                         db: Session = Depends(get_db)):
    """There is no alarm log in this database.

    What there is, is a set of boolean trip and status flags on the
    annunciators, protection relays and breakers. A flag that reads true is a
    condition standing right now, so that is what this reports - the live state,
    not a history. Healthy-state flags (CB in service, spring charged, remote
    position) are never reported as alarms; see site.ALARM_IGNORE_TAGS.
    """
    from app.services import schema_cache
    try:
        tables = [t for t in schema_cache.all_tables(db)
                  if any(t.endswith("_" + s) for s in site.ALARM_SOURCES)]
        out = []
        for t in sorted(tables):
            cols = schema_cache.get_columns(db, t) or {}
            flags = [c for c in cols
                     if c not in ("TimeCol", "MSecCol", "LocalCol", "UserCol", "ReasonCol")
                     and c not in site.ALARM_IGNORE_TAGS]
            if not flags:
                continue
            sel = ", ".join(f"[{c}]" for c in flags)
            row = db.execute(text(
                f"SELECT TOP 1 TimeCol, {sel} FROM [{t}] ORDER BY TimeCol DESC, MSecCol DESC"
            )).fetchone()
            if not row:
                continue
            kind = next((v for k, v in site.ALARM_SOURCES.items() if t.endswith("_" + k)), "Device")
            for i, c in enumerate(flags):
                v = row[i + 1]
                active = (str(v).strip().lower() in ("1", "true")) if v is not None else False
                if not active:
                    continue
                sev = "Critical" if "TRIP" in c.upper() or "FAIL" in c.upper() else "Warning"
                out.append({
                    "id":   f"{t}-{c}",
                    "eq":   t.replace("_", " "),
                    "type": kind,
                    "sev":  sev,
                    "msg":  site.label_for(c),
                    "time": row[0].strftime("%H:%M:%S") if row[0] else "---",
                    "ack":  False,
                })
        out.sort(key=lambda a: (a["sev"] != "Critical", a["eq"]))
        return {"total": len(out), "alarms": out[:limit]}
    except Exception as e:
        logger.error("Dashboard alarms error: %s", e, exc_info=True)
        return {"total": 0, "alarms": []}


# ── Inverter temperatures ─────────────────────────────────────────────────────
@router.get("/inverter-temps", summary="Live cabinet temperature per inverter")
def get_inverter_temps(db: Session = Depends(get_db)):
    try:
        union = " UNION ALL ".join(
            f"SELECT '{inv}' AS name, (SELECT TOP 1 CAST([{site.INVERTER_TEMP_COL}] AS FLOAT) "
            f"FROM [{inv}] ORDER BY TimeCol DESC, MSecCol DESC) AS temp"
            for inv in site.INVERTERS
        )
        rows = db.execute(text(union)).fetchall()
        inverters = [{"id": r[0], "name": r[0].replace("_", " "), "temp": round(_f(r[1]), 1)}
                     for r in rows if r[1] is not None]
        if not inverters:
            return {"inverters": [], "count": 0, "timestamp": None,
                    "min": None, "max": None, "avg": None, "hottest": None, "coolest": None}

        temps = [i["temp"] for i in inverters]
        hot = max(inverters, key=lambda x: x["temp"])
        cold = min(inverters, key=lambda x: x["temp"])
        ts = db.execute(text(f"SELECT MAX(TimeCol) FROM [{site.INVERTERS[0]}]")).scalar()
        return {
            "inverters": inverters, "count": len(inverters), "unit": "°C",
            "min": round(min(temps), 1), "max": round(max(temps), 1),
            "avg": round(sum(temps) / len(temps), 1),
            "hottest": {"id": hot["id"], "name": hot["name"], "temp": hot["temp"]},
            "coolest": {"id": cold["id"], "name": cold["name"], "temp": cold["temp"]},
            "timestamp": ts.strftime("%d/%m/%Y %H:%M:%S") if ts else None,
        }
    except Exception as e:
        logger.error("Inverter temps error: %s", e, exc_info=True)
        return {"inverters": [], "count": 0, "timestamp": None,
                "min": None, "max": None, "avg": None, "hottest": None, "coolest": None}


@router.get("/inverter-temp-history", summary="Cabinet temperature trend for one inverter")
def get_inverter_temp_history(
    inverter: str = Query(..., description="e.g. ICR1_INVERTER1"),
    range: str = Query("24h", pattern="^(1h|24h|7d)$"),
    db: Session = Depends(get_db),
):
    if not _INV_RE.match(inverter) or inverter not in site.INVERTERS:
        return {"inverter": inverter, "range": range, "unit": "°C", "data": []}
    unit, amount, bucket = {
        "1h":  ("MINUTE", 60, "DATEADD(MINUTE, DATEDIFF(MINUTE, 0, TimeCol), 0)"),
        "24h": ("HOUR",   24, "DATEADD(HOUR,   DATEDIFF(HOUR,   0, TimeCol), 0)"),
        "7d":  ("DAY",     7, "DATEADD(HOUR,   DATEDIFF(HOUR,   0, TimeCol), 0)"),
    }[range]
    try:
        latest = db.execute(text(f"SELECT MAX(TimeCol) FROM [{inverter}]")).scalar()
        if latest is None:
            return {"inverter": inverter, "range": range, "unit": "°C", "data": []}
        rows = db.execute(text(f"""
            SELECT {bucket} AS ts, AVG(CAST([{site.INVERTER_TEMP_COL}] AS FLOAT)) AS temp
            FROM [{inverter}]
            WHERE TimeCol >= DATEADD({unit}, -{amount}, :latest) AND TimeCol <= :latest
              AND [{site.INVERTER_TEMP_COL}] IS NOT NULL
            GROUP BY {bucket} ORDER BY ts
        """), {"latest": latest}).fetchall()
        return {"inverter": inverter, "range": range, "unit": "°C",
                "data": [{"timestamp": r[0].isoformat() if r[0] else None,
                          "temp": round(_f(r[1]), 1)} for r in rows]}
    except Exception as e:
        logger.error("Inverter temp history error: %s", e, exc_info=True)
        return {"inverter": inverter, "range": range, "unit": "°C", "data": []}


# ── Equipment summary ─────────────────────────────────────────────────────────
@router.get("/equipment-summary", summary="Inverter counts and plant capacity")
def get_equipment_summary(db: Session = Depends(get_db)):
    try:
        running, power_kw = 0, 0.0
        for inv in site.INVERTERS:
            p = db.execute(text(f"""
                SELECT TOP 1 [{site.INVERTER_POWER_COL}] FROM [{inv}]
                ORDER BY TimeCol DESC, MSecCol DESC
            """)).scalar()
            kw = _f(p)
            power_kw += kw
            if kw > 0:
                running += 1
        total = len(site.INVERTERS)
        return {
            "total_inverters":   total,
            "inverters_running": running,
            "inverters_stopped": total - running,
            "total_capacity_mw": site.PLANT_CAPACITY_MW,
            "active_power_mw":   round(power_kw / 1000.0, 2),
        }
    except Exception as e:
        logger.error("Equipment summary error: %s", e, exc_info=True)
        return {"total_inverters": len(site.INVERTERS), "inverters_running": 0,
                "inverters_stopped": len(site.INVERTERS),
                "total_capacity_mw": site.PLANT_CAPACITY_MW, "active_power_mw": 0}
