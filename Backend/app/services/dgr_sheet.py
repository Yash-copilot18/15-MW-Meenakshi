"""The plant's DGR parameter sheet: every archived tag, one row per period.

This is the report the plant asked for alongside the per-inverter breakdown:
the `dbo.DGR` columns laid out across the page, with

  * the daily sheet  - one row, the day;
  * the monthly sheet - one row for each day the archive holds that month;
  * the yearly sheet  - twelve rows, one for each month.

The same columns appear in all three, so a day, a month and a year can be read
down the same page.

Every column needs its own rule, and the rules below were measured against the
archive rather than assumed. Four kinds of tag live in this table and they do
not aggregate alike:

  LAST       a lifetime counter (TOTAL_GENERATION, MFM TOTAL_EXPORT). The
             period's value is where the counter stood at the end of it.
  DAY_MAX    a tag that resets at midnight and climbs through the day
             (TODAY_EXPORT, CUMMULATIVE_GHI, PEAK_AC_POWER, SP_YIELD). The
             day's value is its highest point; over a month those daily
             figures are summed, or carried to the month's own peak, by the
             `period` rule beside it.
  MEAN       an instantaneous reading (AMBIENT_TEMPERATURE, HUMIDITY, GHI).
             Averaged over the period.
  ENERGY     the four inverter TODAY_GENERATION tags, which are NOT read from
             the tag at all - see below.

The inverter generation figures come from `generation.daily_generation`, not
from MAX(TODAY_GENERATION). That tag mirrors the lifetime counter on 13 of the
40 archived days and reads 1,147 MWh against a metered 101.5 on 2026-11-30.
The integrated figure lands within transformer loss of the export meter on
every clean day, so the sheet and the per-inverter report agree by construction
rather than by coincidence.

Nothing here writes to the historian: every query is a SELECT WITH (NOLOCK).
"""

from __future__ import annotations

import logging
import re
from calendar import monthrange
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Callable, Dict, List, Optional, Sequence

from sqlalchemy import text
from sqlalchemy.orm import Session

from app import site
from app.services import freshness, generation, report_excel

logger = logging.getLogger(__name__)

# ─────────────────────────────────────────────────────────────────────────────
# How a tag becomes a number
# ─────────────────────────────────────────────────────────────────────────────
# ─────────────────────────────────────────────────────────────────────────────
# The reporting window
# ─────────────────────────────────────────────────────────────────────────────
# The plant's generating day, 05:30 to 19:30 plant-local - the same window the
# dashboard's power trend plots, so the two agree about what "the day" means.
#
# Only the averaged and peak readings are taken from inside it. That is where
# the window makes a difference: an ambient temperature or humidity averaged
# across midnight to midnight is half a measurement of the night, which is not
# what a generation report is reporting on. Peaks are unaffected in practice
# because they occur in daylight, and the window is wide enough to hold the
# whole of it at this latitude.
#
# The lifetime counters, the plant's own start and stop stamps, and the row
# census are deliberately NOT clipped: a counter's closing value and the
# question of whether a day carries data at all are facts about the day, not
# about daylight.
WINDOW_START_MIN = 5 * 60 + 30        # 05:30
WINDOW_END_MIN   = 19 * 60 + 30       # 19:30
# What the Time cell shows. The start of the generating day only - the window
# itself is still 05:30 to 19:30 and every clipped figure is still measured
# over all of it. This is a label, not a bound: changing it moves no data.
WINDOW_LABEL     = "05:30"

# Minutes past midnight for a LocalCol stamp, so the window can be applied in
# the WHERE clause. The date range already bounds the scan, so this costs a
# predicate on an already narrow set of rows.
_MINUTE_OF_DAY = ("(DATEPART(HOUR, [LocalCol]) * 60 "
                  "+ DATEPART(MINUTE, [LocalCol]))")
_IN_WINDOW = f"AND {_MINUTE_OF_DAY} BETWEEN :w_from AND :w_to"


LAST    = "last"      # lifetime counter: where it stood at the end
FIRST   = "first"     # a yesterday tag, read before the day overwrites it
DAY_MAX = "day_max"   # resets at midnight, climbs through the day
MEAN    = "mean"      # instantaneous reading, averaged
ENERGY  = "energy"    # the validated inverter day energy (not from the tag)
TEXT    = "text"      # PLANT_START_TIME / PLANT_STOP_TIME

# How a column's DAILY figures combine into a month or a year.
SUM  = "sum"    # energies, insolation, yield - they add up
PEAK = "peak"   # peaks and counters - the highest, or the latest
AVG  = "avg"    # averages and availabilities


@dataclass(frozen=True)
class Column:
    name: str                   # the column in dbo.DGR
    label: str                  # what the sheet calls it
    unit: str
    rule: str                   # LAST | DAY_MAX | MEAN | ENERGY | TEXT
    period: str = SUM           # SUM | PEAK | AVG
    dp: int = 2                 # decimal places
    ceiling: Optional[float] = None   # above this it is a fault, not a reading


# More than a 15 MW plant can pass in a day, with margin - the ceiling the
# dashboard already applies to the same meters. Six days in this archive carry
# export readings of 929 to 2,954 MWh, seven times what the plant can produce,
# and they are identical in the ICR1_OG_MFM source table, so it is the meter
# that is wrong rather than the DGR mirror. A number that large is not a
# measurement, and letting it into a month total would hide thirty good days
# behind one bad one.
_METER_CEILING = site.DAILY_ENERGY_CEILING_KWH


def _mfm(meter: str, short: str, flow: str) -> List[Column]:
    """One flow - export or import - for one meter.

    TOTAL is MWh and TODAY/YESTERDAY are kWh on the same meter - measured, not
    assumed: on 2026-11-20 ICR1_OG read TOTAL 4,174.46 against TODAY 90,540.75
    for a day the inverters made 91.8 MWh.

    Export and import are separated in the sheet rather than interleaved per
    meter: export is what the plant is paid for and import is auxiliary draw,
    two different questions, and a reader comparing the four meters' exports
    should not have to step over an import column between each pair.
    """
    f = flow.title()
    return [
        Column(f"{meter}_TOTAL_{flow}",     f"{short} Total {f}",     "MWh", LAST,    PEAK),
        Column(f"{meter}_TODAY_{flow}",     f"{short} Today {f}",     "kWh", DAY_MAX, SUM,  ceiling=_METER_CEILING),
        Column(f"{meter}_YESTERDAY_{flow}", f"{short} Yesterday {f}", "kWh", FIRST,   PEAK, ceiling=_METER_CEILING),
    ]


# Which meters hang off which control room. The plant's two ICRs are not
# symmetric: ICR1 carries both incomers and the outgoing feeder, ICR2 carries
# only its interconnect, so the blocks below are 29 and 17 columns rather than
# an even split.
_METERS = {
    "ICR1": [
        ("ICR1_INCOMER1_MFM", "ICR1 Incomer1"),
        ("ICR1_INCOMER2_MFM", "ICR1 Incomer2"),
        ("ICR1_OG_MFM",       "ICR1 OG"),
    ],
    "ICR2": [
        ("ICR2_ICOG_MFM",     "ICR2 ICOG"),
    ],
}


def _icr_block(icr: str) -> List[Column]:
    """Every column belonging to one control room, in reading order.

    The sheet is blocked by ICR: all of ICR1's generation, metering, power and
    yield, then all of ICR2's. A control room is the unit an operator actually
    works in and reports on, so its figures sit together rather than being
    split across six category groups that each step from one ICR to the other
    and back.

    Both halves are derived - inverters from site.INVERTERS, meters from
    _METERS - so adding a device to the site definition puts it in the sheet
    in the right block without editing this function.
    """
    invs = [i for i in site.INVERTERS if i.startswith(icr)]
    out: List[Column] = []

    # Generation, grouped by device: a machine's day, its lifetime counter and
    # its yesterday figure side by side.
    for inv in invs:
        lab = generation._label(inv)
        out += [
            Column(f"{inv}_TODAY_GENERATION",     f"{lab} Generation",       "MWh", ENERGY, SUM,  3),
            Column(f"{inv}_TOTAL_GENERATION",     f"{lab} Total Generation", "MWh", LAST,   PEAK, 3),
            Column(f"{inv}_YESTERDAY_GENERATION", f"{lab} Yesterday Gen",    "MWh", FIRST,  PEAK, 3),
        ]

    # Export - what the plant is paid for.
    for meter, short in _METERS[icr]:
        out += _mfm(meter, short, "EXPORT")

    # Peak power. Grouped by tag rather than by device: within one ICR the
    # point of the column is the comparison between its machines.
    #
    # A real daily peak, not a rating: on the dull 2026-11-25 ICR1 INV1 reached
    # 3,166 kW against 4,240 the day before. The plant clips at nameplate on
    # most days, which is what makes the column look constant at a glance.
    out += [Column(f"{inv}_PEAK_AC_POWER", f"{generation._label(inv)} Peak AC",
                   "kW", DAY_MAX, PEAK, 0) for inv in invs]
    out += [Column(f"{inv}_PEAK_DC_POWER", f"{generation._label(inv)} Peak DC",
                   "kW", DAY_MAX, PEAK, 0) for inv in invs]

    # Import - auxiliary draw, a different question from export, so it follows
    # rather than interleaving with it.
    for meter, short in _METERS[icr]:
        out += _mfm(meter, short, "IMPORT")

    out.append(Column(f"{icr}_SP_YIELD", f"{icr} Specific Yield",
                      "kWh/kWp", DAY_MAX, SUM))
    return out


# ── Column order ─────────────────────────────────────────────────────────────
# One list, read left to right by the UI table and by every Excel sheet, so the
# screen and the workbook can never disagree about what sits where.
#
# Blocked by control room - everything ICR1, then everything ICR2, then what
# belongs to neither: the IC1 meter, the plant-wide block and weather. Within
# weather the grouping is by family rather than by the physical column order of
# dbo.DGR, which interleaves humidity and wind between GHI and its own
# cumulative and peak.
COLUMNS: List[Column] = [
    # ── ICR1 ─────────────────────────────────────────────────────────────────
    *_icr_block("ICR1"),

    # ── ICR2 ─────────────────────────────────────────────────────────────────
    *_icr_block("ICR2"),

    # ── Plant-wide ───────────────────────────────────────────────────────────
    # IC1 is named for neither control room and the tag spelling differs from
    # the ICR meters above (IMPORT_ENERGY, not TOTAL_IMPORT), so it sits here
    # rather than being forced into one of the two blocks. Move it into ICR1
    # if the plant's own paperwork puts it there.
    Column("IC1_MFM_IMPORT_ENERGY",           "IC1 Total Import",     "kWh", LAST,    PEAK),
    Column("IC1_MFM_TODAY_IMPORT_ENERGY",     "IC1 Today Import",     "kWh", DAY_MAX, SUM,  ceiling=_METER_CEILING),
    Column("IC1_MFM_YESTERDAY_IMPORT_ENERGY", "IC1 Yesterday Import", "kWh", FIRST,   PEAK, ceiling=_METER_CEILING),

    Column("PLANT_START_TIME",   "Plant Start",         "",  TEXT,    PEAK, 0),
    Column("PLANT_STOP_TIME",    "Plant Stop",          "",  TEXT,    PEAK, 0),
    Column("GRID_AVAILABILITY",  "Grid Availability",   "%", DAY_MAX, AVG, 1),
    # Not in the plant's tag list, and the name is misspelt in the table
    # itself. Kept because it carries readings and dropping a column that
    # holds data is not a reordering. Parked next to the correctly spelt
    # availability column, where the two can be compared.
    Column("GRID_AVALABILITY",   "Grid Status",         "",  DAY_MAX, AVG, 1),
    Column("PLANT_AVAILABILITY", "Plant Availability",  "%", DAY_MAX, AVG, 1),

    # ── Weather ──────────────────────────────────────────────────────────────
    Column("MODULE_TEMPERATURE",          "Module Temp",       "°C", MEAN,    AVG, 1),
    Column("AVERAGE_MODULE_TEMPERATURE",  "Avg Module Temp",   "°C", DAY_MAX, AVG, 1),
    Column("PEAK_MODULE_TEMPERATURE",     "Peak Module Temp",  "°C", DAY_MAX, PEAK, 1),
    Column("AMBIENT_TEMPERATURE",         "Ambient Temp",      "°C", MEAN,    AVG, 1),
    Column("AVERAGE_AMBIENT_TEMPERATURE", "Avg Ambient Temp",  "°C", DAY_MAX, AVG, 1),
    Column("PEAK_AMBIENT_TEMPERATURE",    "Peak Ambient Temp", "°C", DAY_MAX, PEAK, 1),
    Column("AIR_TEMPERATURE",             "Air Temp",          "°C", MEAN,    AVG, 1),

    Column("GHI_IRRADITION",              "GHI",             "W/m²",   MEAN,    AVG, 1),
    Column("CUMMULATIVE_GHI_IRRADITION",  "GHI Insolation",  "kWh/m²", DAY_MAX, SUM),
    Column("PEAK_GHI",                    "Peak GHI",        "W/m²",   DAY_MAX, PEAK, 1),
    Column("GTI_IRRADITION",              "GTI",             "W/m²",   MEAN,    AVG, 1),
    Column("CUMMULATIVE_GTI_IRRADITION",  "GTI Insolation",  "kWh/m²", DAY_MAX, SUM),
    Column("PEAK_GTI",                    "Peak GTI",        "W/m²",   DAY_MAX, PEAK, 1),

    Column("HUMIDITY",       "Humidity",       "%",   MEAN,    AVG, 1),
    Column("RAIN",           "Rain",           "mm",  DAY_MAX, SUM, 1),
    Column("WIND_SPEED",     "Wind Speed",     "m/s", MEAN,    AVG, 1),
    Column("WIND_DIRECTION", "Wind Direction", "°",   MEAN,    AVG, 0),
    Column("AIR_PRESSURE",   "Air Pressure",   "hPa", MEAN,    AVG, 1),
]


BY_NAME: Dict[str, Column] = {c.name: c for c in COLUMNS}


# ─────────────────────────────────────────────────────────────────────────────
# Reading the archive
# ─────────────────────────────────────────────────────────────────────────────
_DT = re.compile(r"DT#(\d{4})-(\d{1,2})-(\d{1,2})-(\d{1,2}):(\d{2}):(\d{2})")


def _clock(raw) -> Optional[str]:
    """`DT#2026-11-19-06:05:00.00` as `06:05`, or None if it is not a time."""
    if not raw:
        return None
    m = _DT.search(str(raw))
    return f"{int(m.group(4)):02d}:{m.group(5)}" if m else None


@dataclass
class SheetRow:
    """One period - a day in the daily and monthly sheets, a month in the yearly."""
    label: str
    # The clock window the averaged readings came from, shown beside the date.
    # None on the yearly sheet, whose rows are months rather than days.
    time: Optional[str] = None
    values: Dict[str, Optional[float]] = field(default_factory=dict)
    texts: Dict[str, Optional[str]] = field(default_factory=dict)
    quality: str = generation.OK
    note: str = ""
    archived: bool = True

    def as_dict(self) -> dict:
        return {
            "label":    self.label,
            "time":     self.time,
            "values":   self.values,
            "texts":    self.texts,
            "quality":  self.quality,
            "note":     self.note,
            "archived": self.archived,
        }


def _day_values(db: Session, start: date, end: date) -> Dict[date, Dict[str, object]]:
    """One grouped pass over dbo.DGR: every column's daily figure.

    A column is NULL for a day when the tag wrote nothing - and it stays None
    all the way to the sheet. Several tags here stopped partway through the
    archive (IC1_MFM_* on 2026-11-04, the DC peaks in late October) and a zero
    in their place would read as a real measurement of nothing.
    """
    picks: List[str] = []
    for col in COLUMNS:
        if col.rule == ENERGY:
            continue                       # comes from generation, not the tag
        if col.rule in (LAST, FIRST):
            continue                       # read at an edge of the day, below
        if col.rule == TEXT:
            picks.append(f"MAX([{col.name}]) AS [{col.name}]")
        elif col.rule == MEAN:
            picks.append(f"AVG([{col.name}]) AS [{col.name}]")
        else:                              # LAST and DAY_MAX
            picks.append(f"MAX([{col.name}]) AS [{col.name}]")

    rows = db.execute(text(
        f"SELECT CONVERT(date, [LocalCol]) AS d, {', '.join(picks)} "
        f"FROM [dbo].[{site.DGR_TABLE}] WITH (NOLOCK) "
        f"WHERE [LocalCol] >= :start AND [LocalCol] < :stop "
        f"{_IN_WINDOW} "
        f"GROUP BY CONVERT(date, [LocalCol])"
    ), {"start": start, "stop": end + timedelta(days=1),
        "w_from": WINDOW_START_MIN, "w_to": WINDOW_END_MIN})

    out: Dict[date, Dict[str, object]] = {}
    for row in rows:
        m = row._mapping
        out[m["d"]] = {k: m[k] for k in m.keys() if k != "d"}
    return out


def _edge_values(db: Session, start: date, end: date,
                 rule: str) -> Dict[date, Dict[str, object]]:
    """Each column of `rule` as it stood at one edge of the day.

    LAST is for a lifetime counter. MAX would do for one that only climbs, but
    these reset: ICR2's TOTAL_GENERATION falls back mid-day on several days,
    and MAX would report a figure the counter had already left behind.

    FIRST is for the YESTERDAY tags, which hold the previous day's figure only
    until the plant overwrites them. Read at the first sample of the day,
    ICR1_OG's yesterday export is 67,309 then 89,060 then 101,457 kWh on three
    consecutive days - exactly each previous day's export. Read at the last, it
    is the current day's, and the column tells you nothing you do not already
    have in the next one along.
    """
    picks = [c.name for c in COLUMNS if c.rule == rule]
    if not picks:
        return {}
    cols = ", ".join(f"[{n}]" for n in picks)
    order = "DESC" if rule == LAST else "ASC"
    rows = db.execute(text(
        f"SELECT d, {cols} FROM ("
        f"  SELECT CONVERT(date, [LocalCol]) AS d, {cols}, "
        f"         ROW_NUMBER() OVER (PARTITION BY CONVERT(date, [LocalCol]) "
        f"                            ORDER BY [LocalCol] {order}) AS rn "
        f"  FROM [dbo].[{site.DGR_TABLE}] WITH (NOLOCK) "
        f"  WHERE [LocalCol] >= :start AND [LocalCol] < :stop"
        f") t WHERE rn = 1"
    ), {"start": start, "stop": end + timedelta(days=1)})

    out: Dict[date, Dict[str, object]] = {}
    for row in rows:
        m = row._mapping
        out[m["d"]] = {k: m[k] for k in m.keys() if k != "d"}
    return out


def _plausible(col: Column, value: Optional[float]) -> Optional[float]:
    """Drop a reading the plant cannot physically have produced.

    None, not zero: the meter failed to report, and nothing was measured. A
    zero here would read as a day the plant stood still.
    """
    if value is None or col.ceiling is None or value <= col.ceiling:
        return value
    logger.debug("%s above the plant ceiling at %.0f; not a reading.",
                 col.name, value)
    return None


def _plant_hours(db: Session, start: date,
                 end: date) -> Dict[date, tuple]:
    """When the plant actually ran each day, as (start, stop).

    PLANT_START_TIME carries yesterday's window until the plant starts, then
    the day's own - and it is rewritten if the plant restarts. On 2026-11-30 it
    records 06:09, then 10:44 after a restart, so the last value it holds is
    not when the plant started. The date inside each `DT#` stamp says which day
    it belongs to, so the day's own stamps are selected and the earliest start
    and latest stop taken from those.
    """
    rows = db.execute(text(
        f"SELECT DISTINCT CONVERT(date, [LocalCol]) AS d, "
        f"       [PLANT_START_TIME] AS a, [PLANT_STOP_TIME] AS b "
        f"FROM [dbo].[{site.DGR_TABLE}] WITH (NOLOCK) "
        f"WHERE [LocalCol] >= :start AND [LocalCol] < :stop"
    ), {"start": start, "stop": end + timedelta(days=1)})

    seen: Dict[date, Dict[str, List[str]]] = {}
    for day, raw_a, raw_b in rows:
        slot = seen.setdefault(day, {"a": [], "b": []})
        for key, raw in (("a", raw_a), ("b", raw_b)):
            m = _DT.search(str(raw)) if raw else None
            if not m:
                continue
            stamped = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            if stamped == day:                 # not yesterday's leftover
                slot[key].append(f"{int(m.group(4)):02d}:{m.group(5)}")

    return {day: (min(v["a"]) if v["a"] else None,
                  max(v["b"]) if v["b"] else None)
            for day, v in seen.items()}


def _num(v) -> Optional[float]:
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


# ─────────────────────────────────────────────────────────────────────────────
# Only re-read the days that changed
# ─────────────────────────────────────────────────────────────────────────────
# Building a day costs a pass over its samples across all 72 columns: about
# 1.5 s for the 40 days this archive holds, so roughly 19 s for a live year.
# The page polls, and re-reading a January that has not moved since January in
# order to show today is most of that cost for none of the benefit.
#
# A day that is over does not change, so each one is kept and re-used. What
# makes that safe is checking rather than assuming: one grouped query returns
# the row count and newest stamp per day - 0.03 s against 0.13 s for even a
# four-column pull of the same range - and a day whose fingerprint has moved is
# rebuilt. Today's fingerprint moves every minute, so today rebuilds every
# minute without being special-cased.
#
# The one thing this would miss is a historian rewriting a row in place without
# adding one. These append; if that ever changes, drop the cache rather than
# trusting it.
_DAY_CACHE: Dict[date, tuple] = {}
_CACHE_LIMIT = 1200                      # a few years of days, bounded


def _census(db: Session, start: date, end: date) -> Dict[date, tuple]:
    """(rows, newest stamp) per day - what tells us which days moved."""
    rows = db.execute(text(
        f"SELECT CONVERT(date, [LocalCol]) AS d, COUNT(*) AS n, "
        f"       MAX([LocalCol]) AS newest "
        f"FROM [dbo].[{site.DGR_TABLE}] WITH (NOLOCK) "
        f"WHERE [LocalCol] >= :start AND [LocalCol] < :stop "
        f"GROUP BY CONVERT(date, [LocalCol])"
    ), {"start": start, "stop": end + timedelta(days=1)})
    return {r[0]: (r[1], r[2]) for r in rows}


def forget_cached_days() -> int:
    """Drop every kept day. Returns how many went."""
    n = len(_DAY_CACHE)
    _DAY_CACHE.clear()
    return n


def day_rows(db: Session, from_day, to_day) -> List[SheetRow]:
    """The sheet, one row per day, oldest first.

    Days that have not moved since they were last built are re-used; see the
    note above the cache for why that is checked rather than assumed.
    """
    start = generation._coerce_day(from_day)
    end   = generation._coerce_day(to_day)
    if start > end:
        start, end = end, start

    stamps = _census(db, start, end)
    wanted = []
    day = start
    while day <= end:
        wanted.append(day)
        day += timedelta(days=1)

    stale = [d for d in wanted
             if stamps.get(d) and _DAY_CACHE.get(d, (None,))[0] != stamps[d]]
    if stale:
        for row, built in zip(_build_days(db, min(stale), max(stale)),
                              _span(min(stale), max(stale))):
            if stamps.get(built):
                _DAY_CACHE[built] = (stamps[built], row)
        if len(_DAY_CACHE) > _CACHE_LIMIT:               # oldest days go first
            for old_day in sorted(_DAY_CACHE)[:len(_DAY_CACHE) - _CACHE_LIMIT]:
                _DAY_CACHE.pop(old_day, None)

    out: List[SheetRow] = []
    for d in wanted:
        kept = _DAY_CACHE.get(d)
        if kept and stamps.get(d) == kept[0]:
            out.append(kept[1])
        else:
            # Nothing archived for this day: an empty row, every column a dash.
            blank = SheetRow(label=d.strftime(report_excel.DATE_FORMAT),
                             archived=False, quality=generation.NO_DATA)
            for col in COLUMNS:
                if col.rule == TEXT:
                    blank.texts[col.name] = None
                else:
                    blank.values[col.name] = None
            out.append(blank)
    return out


def _span(start: date, end: date) -> List[date]:
    out, day = [], start
    while day <= end:
        out.append(day)
        day += timedelta(days=1)
    return out


def _build_days(db: Session, from_day, to_day) -> List[SheetRow]:
    """Read the archive and build a row for every day in the range."""
    start = generation._coerce_day(from_day)
    end   = generation._coerce_day(to_day)
    if start > end:
        start, end = end, start

    per_day = _day_values(db, start, end)
    closing = _edge_values(db, start, end, LAST)
    opening = _edge_values(db, start, end, FIRST)
    hours   = _plant_hours(db, start, end)
    energy  = {d.day: d for d in generation.daily_generation(db, start, end)}

    rows: List[SheetRow] = []
    day = start
    while day <= end:
        raw  = per_day.get(day, {})
        shut = closing.get(day, {})
        open_ = opening.get(day, {})
        gen  = energy.get(day)
        row = SheetRow(label=day.strftime(report_excel.DATE_FORMAT),
                       time=WINDOW_LABEL,
                       archived=bool(raw))
        if gen is not None:
            row.quality, row.archived = gen.quality, gen.archived
            row.note = next((i.reason for i in gen.inverters.values() if i.reason),
                            generation.REASON.get(gen.quality, ""))

        for col in COLUMNS:
            if col.rule == ENERGY:
                inv = col.name[: -len("_TODAY_GENERATION")]
                day_inv = gen.inverters.get(inv) if gen else None
                row.values[col.name] = day_inv.mwh if day_inv else None
            elif col.rule == TEXT:
                began, ended = hours.get(day, (None, None))
                row.texts[col.name] = (began if col.name == "PLANT_START_TIME"
                                       else ended)
            elif col.rule == LAST:
                row.values[col.name] = _num(shut.get(col.name))
            elif col.rule == FIRST:
                row.values[col.name] = _plausible(col, _num(open_.get(col.name)))
            else:
                row.values[col.name] = _plausible(col, _num(raw.get(col.name)))
        rows.append(row)
        day += timedelta(days=1)
    return rows


# ─────────────────────────────────────────────────────────────────────────────
# Rolling days up into months
# ─────────────────────────────────────────────────────────────────────────────
def _roll(col: Column, days: Sequence[SheetRow]) -> Optional[float]:
    """One column's figure for a whole month, from its daily figures.

    A column with nothing behind it stays None. Averaging or summing over the
    days that happen to have a reading would quietly change what the figure
    means when part of the month is missing, so the row carries its own count
    of archived days and the reader can see what the figure covers.
    """
    seen = [d.values.get(col.name) for d in days]
    have = [v for v in seen if v is not None]
    if not have:
        return None
    if col.period == SUM:
        return sum(have)
    if col.period == AVG:
        return sum(have) / len(have)
    # PEAK: a lifetime counter ends the month where it ends the last day that
    # carried one; everything else takes its highest point.
    if col.rule in (LAST, FIRST):
        for day in reversed(days):
            v = day.values.get(col.name)
            if v is not None:
                return v
        return None
    return max(have)


def month_rows(db: Session, month: int, year: int) -> List[SheetRow]:
    """The monthly sheet: a row for every day of the month that has happened.

    The sheet is the shape of the month, not the shape of the data. A month
    that the archive only partly covers still lists all of its days, so a gap
    in the feed is visible as the gap it is instead of silently shortening the
    report to the days that happen to have readings.

    The current month stops at today - there is nothing to say about a day that
    has not arrived. Today itself is a day in progress: see `_in_progress`.
    """
    generation._check_month(month, year)
    first = date(year, month, 1)
    last  = date(year, month, monthrange(year, month)[1])
    today = date.today()
    if first > today:                       # a month still entirely ahead of us
        return []
    rows = day_rows(db, first, min(last, today))
    if rows and not rows[-1].archived and min(last, today) == today:
        rows[-1] = _in_progress(rows[-1])

    return rows


def _in_progress(row: SheetRow) -> SheetRow:
    """Today, before the first reading of the day has been archived.

    Energy columns are counters that start the day at nothing, so zero is the
    plant's actual generation so far and the row climbs from it as the feed
    writes. Every other column stays blank: an irradiance or a temperature of
    zero would be a reading, and we have not taken one. The moment the archive
    carries the day this row is rebuilt from it in the ordinary way, so the
    zero only ever stands for the stretch between midnight and first light.
    """
    row.time    = WINDOW_LABEL
    row.quality = generation.OK
    row.note    = "day in progress - figures build as the feed writes"
    for col in COLUMNS:
        if col.rule == ENERGY:
            row.values[col.name] = 0.0
    return row


def year_rows(db: Session, year: int) -> List[SheetRow]:
    """The yearly sheet: twelve rows, one for each month.

    All twelve are present whether or not the archive reaches them, so the
    sheet is the shape of the year rather than the shape of the data; a month
    with nothing behind it reads blank and says so.
    """
    days = day_rows(db, date(year, 1, 1), date(year, 12, 31))
    by_month: Dict[int, List[SheetRow]] = {m: [] for m in range(1, 13)}
    for row, day in zip(days, _dates(year)):
        if row.archived:
            by_month[day.month].append(row)

    out: List[SheetRow] = []
    for m in range(1, 13):
        got = by_month[m]
        row = SheetRow(label=f"{generation.MONTHS[m - 1]} {year}",
                       archived=bool(got))
        if not got:
            row.quality, row.note = generation.NO_DATA, "nothing archived"
        else:
            short = [d for d in got if d.quality != generation.OK]
            row.quality = (generation.PARTIAL
                           if len(short) / len(got) > _INCOMPLETE_SHARE
                           else generation.OK)
            row.note = (f"{len(got)} day(s) archived"
                        + (f", {len(short)} incomplete" if short else ""))
        for col in COLUMNS:
            if col.rule == TEXT:
                stamps = [d.texts.get(col.name) for d in got]
                stamps = [x for x in stamps if x]
                row.texts[col.name] = (
                    (min(stamps) if col.name == "PLANT_START_TIME" else max(stamps))
                    if stamps else None)
            else:
                row.values[col.name] = _roll(col, got)
        out.append(row)
    return out


# A month is only called incomplete when enough of it is missing to move the
# figures; the same share the per-inverter yearly report uses.
_INCOMPLETE_SHARE = 0.25


def _dates(year: int) -> List[date]:
    day, out = date(year, 1, 1), []
    while day <= date(year, 12, 31):
        out.append(day)
        day += timedelta(days=1)
    return out


def sheet(rows: Sequence[SheetRow], title: str, from_dt: date,
          to_dt: date, db: Optional[Session] = None,
          show_time: bool = True) -> dict:
    """What the endpoints and the workbook builder both read.

    `show_time` drops the Time column. Only the DAILY sheet wants it: its one
    row names the clock window the averaged readings came from. A month would
    repeat that same window on thirty rows, a column that never varies on a
    sheet that is already seventy-two wide.

    It is applied HERE, to the payload, and not by clearing `SheetRow.time` on
    the rows themselves - the rows are cached objects (see `_DAY_CACHE`) handed
    out to every caller, so clearing a field on them took the Time column off
    the daily sheet too, as soon as anyone had asked for a month. A report's
    shape is a property of the report, not of the day.

    The UI drops the column when no row carries a time (DGRReports.jsx,
    `showTime`) and the workbook drops its lead column the same way, both
    reading this one payload, so the screen and the file cannot disagree.
    """
    return {
        # Carried so a page left open on a plant whose feed has stopped says
        # so, rather than redrawing the last good day indefinitely.
        "freshness": freshness.report(db) if db is not None else None,
        "title":   title,
        "from":    from_dt.strftime(report_excel.DATE_FORMAT),
        "to":      to_dt.strftime(report_excel.DATE_FORMAT),
        # The daily sheet defaults to the newest archived day when no date is
        # asked for, so the page needs the day it actually got back in the form
        # a date input understands.
        "from_iso": from_dt.isoformat(),
        "to_iso":   to_dt.isoformat(),
        "columns": [{"name": c.name, "label": c.label, "unit": c.unit,
                     "dp": c.dp, "text": c.rule == TEXT} for c in COLUMNS],
        "rows":    [{**r.as_dict(), **({} if show_time else {"time": None})}
                    for r in rows],
        "archived": sum(1 for r in rows if r.archived),
    }
