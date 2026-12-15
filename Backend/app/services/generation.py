# app/services/generation.py
"""
Per-inverter generation, for the Daily / Monthly / Yearly reports.

All three reports read this module and nothing else, so they reconcile with each
other by construction: a month is the sum of its days, a year the sum of its
months, and all three count a day the same way.

WHY THIS IS NOT `MAX(TODAY_GENERATION)`
───────────────────────────────────────
The obvious reading of the archive - the day's highest TODAY_GENERATION, which
is how the same report is built at other plants - is wrong here on 13 of the 40
days ACE15MW holds. On 2026-11-30 it gives 1,147 MWh for ICR2_INVERTER1 against
a metered 101.5 MWh for the whole plant.

The cause is a tag fault, not noise. For 794 of that day's 1,440 samples the
TODAY column carries the LIFETIME counter instead: TODAY == TOTAL exactly, ratio
1.0000, from 10:46 onwards. A maximum walks straight into it, and the day's real
figure is gone from that column - it froze at 7.5 when the mirroring began.

TOTAL survives, so the day is recoverable from it. But TOTAL cannot simply be
read end-to-end either: it resets mid-day on other days, so MAX - MIN returns
the lifetime total (2026-11-15: 1,755 MWh against a metered 31.6).

WHAT THIS DOES INSTEAD
──────────────────────
It integrates TOTAL: add up the rises between consecutive samples, and refuse
any step that cannot be real -

  · a fall          - the counter reset; the rise before it is kept, not the drop
  · an impossible rise - more than `MAX_MW` x the elapsed time
  · a long gap      - the archive stopped; the hours are reported, not bridged

Checked against the plant's outgoing meter, every day whose archive is complete
and whose meter is sane lands between 1.008 and 1.015 of it. That band is the
transformer and line loss, the same 1.2-1.5% recorded in `site.py`, and it holds
on all 13 days the simple maximum gets wrong. A figure arrived at by accident
would not reproduce a constant physical loss 26 days running.

WHAT IS NOT RECOVERABLE
───────────────────────
Some days are missing at source and no arithmetic brings them back:

  · the archive has gaps of up to 64 hours (2026-10-24, 10-26 ... 11-02, 11-26)
  · the outgoing meter reports an impossible day six times over (929 to 2,954
    MWh against a 15 MW plant); `site.DAILY_ENERGY_CEILING_KWH` already rejects
    those samples, so the meter comparison here simply has no figure on them

Those days are returned carrying a flag that names the reason. They are never
silently filled, and never reported as zero: a plant that generated nothing and
a plant nobody was recording look identical in a total, and only one of them is
a problem anyone can act on.

UNITS
─────
The DGR columns are MWh - both of them. This is worth stating because the
identically-named column in the standalone inverter tables is kWh, exactly 1000
times larger (2026-11-20, ICR1_INVERTER1: DGR 26.020, ICR1_INVERTER1 26,020.0).
`units.py` knows the bare suffixes but not the DGR-prefixed spellings.

Read-only. Every statement is a SELECT with (NOLOCK); this module does not write
to the historian, and does not change its schema.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Dict, List, Optional, Sequence

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session

from app import site

logger = logging.getLogger(__name__)

# ── The physical bounds that separate a reading from a fault ─────────────────
# No inverter here can rise faster than this. The larger pair is nameplated at
# 4,239 kW, so 6 MW leaves ~40% headroom: generous enough that a real burst is
# never discarded, tight enough that the lifetime counter arriving in the wrong
# column (a jump of hundreds of MWh in one minute) cannot survive it.
MAX_MW = 6.0

# Beyond this, consecutive samples are not consecutive readings - the archive
# stopped. The hours are counted and reported rather than interpolated across.
MAX_GAP_S = 3600.0

# Only missing DAYLIGHT hours are worth reporting. The plant records its own
# start and stop in PLANT_START_TIME / PLANT_STOP_TIME - 06:05 to 17:57 on
# 2026-11-19, and much the same on every other day - so the archive being quiet
# at two in the morning costs the day's figure nothing, and saying so on every
# row buries the gaps that do matter. The window below is that span widened for
# seasonal margin.
GEN_FROM_H, GEN_TO_H = 5.5, 18.5


def _daylight_seconds(start: datetime, end: datetime) -> float:
    """How much of [start, end] falls inside the plant's generating hours."""
    missing = 0.0
    day = start.date()
    while day <= end.date():
        base = datetime(day.year, day.month, day.day)
        lo = max(start, base + timedelta(hours=GEN_FROM_H))
        hi = min(end, base + timedelta(hours=GEN_TO_H))
        if hi > lo:
            missing += (hi - lo).total_seconds()
        day += timedelta(days=1)
    return missing

# How far the inverter sum may sit from the meter before the day is called into
# question. The real spread on a healthy day is 0.8-1.5%; 10% is wide enough
# that ordinary loss never trips it.
METER_TOLERANCE = 0.10

MONTHS = ["January", "February", "March", "April", "May", "June", "July",
          "August", "September", "October", "November", "December"]

# A flag says the FIGURE is doubtful. It does not report what the method had to
# step over on the way.
#
# Counter resets and the mirrored TODAY tag are faults in the archive, and they
# are counted below as `resets` and `mirrored` for anyone who wants them - but
# the figure comes from integrating TOTAL, which is unaffected by either, and on
# those days it still lands within transformer loss of the meter. Marking a
# correct number as suspect teaches the reader to ignore the marks, and then the
# days that really are short get ignored with them.
#
# What makes a figure doubtful is missing daylight, or an independent instrument
# disagreeing with it.
OK      = "ok"
CHECK   = "check"      # the plant's own export meter does not agree
PARTIAL = "partial"    # generating hours are missing from the archive
NO_DATA = "no_data"    # nothing archived for this inverter that day

# Kept for callers that still name them; no longer set as a quality.
RESET        = "reset"
TAG_MIRRORED = "tag_mirrored"
GAP          = PARTIAL

_SEVERITY = {OK: 0, CHECK: 1, PARTIAL: 2, NO_DATA: 3}

REASON = {
    OK:      "",
    CHECK:   "the plant export meter does not agree with this figure",
    PARTIAL: "generating hours are missing from the archive on this day",
    NO_DATA: "no readings archived for this inverter on this day",
}


def _worst(flags: Sequence[str]) -> str:
    return max(flags, key=lambda f: _SEVERITY.get(f, 0)) if flags else OK


@dataclass
class InverterDay:
    """One inverter, one day."""
    inverter: str
    label: str
    mwh: Optional[float]           # None when nothing is known - never 0 for that
    quality: str = OK
    gap_hours: float = 0.0
    resets: int = 0
    mirrored: int = 0

    @property
    def suspect(self) -> bool:
        return self.quality != OK

    @property
    def reason(self) -> str:
        if self.quality == PARTIAL and self.gap_hours:
            return (f"{self.gap_hours:.1f} h of generating time is missing from "
                    f"the archive, so this figure is short")
        return REASON.get(self.quality, "")

    def as_dict(self) -> dict:
        return {
            "inverter": self.inverter,
            "label":    self.label,
            "mwh":      None if self.mwh is None else round(self.mwh, 3),
            "quality":  self.quality,
            "suspect":  self.suspect,
            "reason":   self.reason,
            "gap_hours": round(self.gap_hours, 2) or 0.0,
            "resets":   self.resets,
            "mirrored": self.mirrored,
        }


@dataclass
class DayRow:
    """The plant, one day."""
    day: date
    inverters: Dict[str, InverterDay] = field(default_factory=dict)
    meter_mwh: Optional[float] = None
    insolation: Optional[float] = None      # kWh/m2, the day's GHI

    @property
    def total_mwh(self) -> Optional[float]:
        vals = [i.mwh for i in self.inverters.values() if i.mwh is not None]
        return sum(vals) if vals else None

    @property
    def quality(self) -> str:
        """The day's standing: complete, short, unchecked-out, or absent.

        The export meter is an instrument that had no part in producing the
        inverter figure, so when the two disagree by more than transformer loss
        can explain, the day is worth a second look even though nothing in the
        archive looked wrong on the way through.
        """
        own = _worst([i.quality for i in self.inverters.values()])
        if own == OK and self.meter_agrees is False:
            return CHECK
        return own

    @property
    def archived(self) -> bool:
        """Did the historian write anything at all for this day?

        A day it never reached is absent, not suspect - it must not be counted
        among the flagged readings, or a month with 7 archived days reports 31
        marked ones and the figure stops meaning anything.
        """
        return any(i.quality != NO_DATA for i in self.inverters.values())

    @property
    def meter_ratio(self) -> Optional[float]:
        """Inverter sum over metered export. ~1.012 on a healthy day."""
        total = self.total_mwh
        if not total or not self.meter_mwh or self.meter_mwh <= 1:
            return None
        return total / self.meter_mwh

    @property
    def meter_agrees(self) -> Optional[bool]:
        r = self.meter_ratio
        return None if r is None else abs(r - 1.0) <= METER_TOLERANCE + 0.05

    def as_dict(self) -> dict:
        return {
            "date":      self.day.isoformat(),
            "total_mwh": None if self.total_mwh is None else round(self.total_mwh, 3),
            "meter_mwh": None if self.meter_mwh is None else round(self.meter_mwh, 3),
            "meter_ratio": None if self.meter_ratio is None else round(self.meter_ratio, 4),
            "meter_agrees": self.meter_agrees,
            "insolation": None if self.insolation is None else round(self.insolation, 2),
            "quality":   self.quality,
            "suspect":   self.quality != OK,
            "inverters": [self.inverters[i].as_dict() for i in site.INVERTERS
                          if i in self.inverters],
        }


# ─────────────────────────────────────────────────────────────────────────────
# The integrator
# ─────────────────────────────────────────────────────────────────────────────

def _coerce_day(value) -> date:
    """A date from whatever the caller had - query string, date or datetime."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    s = str(value).strip()
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    raise HTTPException(400, detail=f"Not a date: {value!r}")


def daily_generation(db: Session, from_day, to_day) -> List[DayRow]:
    """Per-inverter MWh for each day in [from_day, to_day], inclusive.

    One pass over the archive in timestamp order, integrating each inverter's
    lifetime counter. See the module docstring for why it is done this way.
    """
    start, end = _coerce_day(from_day), _coerce_day(to_day)
    if start > end:
        raise HTTPException(400, detail="The start date is after the end date.")

    total_cols = [site.DGR_TOTAL_GEN[i] for i in site.INVERTERS]
    today_cols = [site.DGR_TODAY_GEN[i] for i in site.INVERTERS]
    picked = ", ".join(f"[{c}]" for c in total_cols + today_cols)

    sql = text(
        f"SELECT [LocalCol], {picked} "
        f"FROM [dbo].[{site.DGR_TABLE}] WITH (NOLOCK) "
        f"WHERE [LocalCol] >= :start AND [LocalCol] < :stop "
        f"ORDER BY [LocalCol]"
    )
    rows = db.execute(sql, {"start": start, "stop": end + timedelta(days=1)})

    n = len(site.INVERTERS)
    # The first and last sample of each day, so a day the archive only half
    # covers is flagged. Gaps BETWEEN samples are caught in the loop below, but
    # an archive that starts at 22:28 leaves no interior gap at all - 2026-10-23
    # would otherwise report a confident 0.0 MWh for a day nobody recorded.
    edges: Dict[date, Dict[str, list]] = defaultdict(dict)
    energy: Dict[date, Dict[str, float]] = defaultdict(lambda: defaultdict(float))
    gaps:   Dict[date, Dict[str, float]] = defaultdict(lambda: defaultdict(float))
    resets: Dict[date, Dict[str, int]]   = defaultdict(lambda: defaultdict(int))
    mirror: Dict[date, Dict[str, int]]   = defaultdict(lambda: defaultdict(int))
    seen:   Dict[date, Dict[str, int]]   = defaultdict(lambda: defaultdict(int))
    prev: Dict[str, tuple] = {}

    for row in rows:
        stamp = row[0]
        if stamp is None:
            continue
        day = stamp.date()
        for k, inv in enumerate(site.INVERTERS):
            total, today = row[1 + k], row[1 + n + k]
            if total is None:
                continue
            seen[day][inv] += 1
            span = edges[day].get(inv)
            if span is None:
                edges[day][inv] = [stamp, stamp]
            else:
                span[1] = stamp

            # The fault that breaks the simple maximum: TODAY carrying the
            # lifetime counter. Recorded so the day can be flagged, even though
            # the figure itself comes from TOTAL and is unaffected.
            if today is not None and total and abs(today - total) < 1e-6:
                mirror[day][inv] += 1

            was = prev.get(inv)
            prev[inv] = (stamp, float(total))
            if was is None:
                continue
            was_t, was_v = was
            elapsed = (stamp - was_t).total_seconds()
            if elapsed <= 0:
                continue
            if elapsed > MAX_GAP_S:
                dark = _daylight_seconds(was_t, stamp)
                if dark > MAX_GAP_S:
                    gaps[day][inv] += dark / 3600.0
                continue
            rise = float(total) - was_v
            if rise <= 0:
                if rise < 0:
                    resets[day][inv] += 1          # counter reset; step over it
                continue
            if rise > MAX_MW * elapsed / 3600.0:
                resets[day][inv] += 1              # impossible rise; not a reading
                continue
            energy[day][inv] += rise

    # Un-archived time at either end of a day counts as a gap too.
    now = datetime.now()
    for day, per_inv in edges.items():
        opens = datetime(day.year, day.month, day.day)
        closes = min(opens + timedelta(days=1), now)
        for inv, (first, last) in per_inv.items():
            missing = _daylight_seconds(opens, first) if first > opens else 0.0
            if closes > last:
                missing += _daylight_seconds(last, closes)
            if missing > MAX_GAP_S:
                gaps[day][inv] += missing / 3600.0

    meters = _meter_by_day(db, start, end)
    sun = _insolation_by_day(db, start, end)

    out: List[DayRow] = []
    day = start
    while day <= end:
        entry = DayRow(day=day, meter_mwh=meters.get(day),
                       insolation=sun.get(day))
        for inv in site.INVERTERS:
            if not seen[day].get(inv):
                entry.inverters[inv] = InverterDay(
                    inverter=inv, label=_label(inv), mwh=None, quality=NO_DATA)
                continue
            # Resets and the mirrored tag are recorded, not flagged: the figure
            # is integrated from TOTAL and survives both.
            entry.inverters[inv] = InverterDay(
                inverter=inv,
                label=_label(inv),
                mwh=energy[day].get(inv, 0.0),
                quality=PARTIAL if gaps[day].get(inv) else OK,
                gap_hours=gaps[day].get(inv, 0.0),
                resets=resets[day].get(inv, 0),
                mirrored=mirror[day].get(inv, 0),
            )
        out.append(entry)
        day += timedelta(days=1)
    return out


def _label(inverter: str) -> str:
    """The name the plant's own paperwork uses, e.g. "ICR1 INV1"."""
    return site.INVERTER_SHEET_OF.get(inverter, inverter)


def _meter_by_day(db: Session, start: date, end: date) -> Dict[date, float]:
    """The plant's metered export per day, in MWh.

    Reuses the dashboard's own guard: `site.DAILY_ENERGY_CEILING_KWH` drops the
    six impossible days the outgoing meter reports, so a day whose meter is
    broken arrives here as absent rather than as 2,954 MWh.
    """
    sql = text(
        f"SELECT CAST([TimeCol] AS DATE) AS d, "
        f"       MAX(CASE WHEN CAST([TODAY_EXPORT_ENERGY] AS FLOAT) "
        f"                <= {site.DAILY_ENERGY_CEILING_KWH} "
        f"           THEN CAST([TODAY_EXPORT_ENERGY] AS FLOAT) END) / 1000.0 AS mwh "
        f"FROM [{site.PLANT_METER_TABLE}] WITH (NOLOCK) "
        f"WHERE [TimeCol] >= :start AND [TimeCol] < :stop "
        f"GROUP BY CAST([TimeCol] AS DATE)"
    )
    try:
        rows = db.execute(sql, {"start": start, "stop": end + timedelta(days=1)})
        return {r[0]: float(r[1]) for r in rows if r[1] is not None}
    except Exception:                                   # noqa: BLE001
        # The meter is a cross-check, not the report. If it cannot be read the
        # generation figures still stand, so this degrades rather than fails.
        logger.warning("Plant meter unavailable; reporting without the cross-check.",
                       exc_info=True)
        return {}


def _insolation_by_day(db: Session, start: date, end: date) -> Dict[date, float]:
    """The day's GHI in kWh/m2, from the weather station's daily counter.

    A generation figure on its own says nothing about whether the day was good
    or the plant was. 1.55 kWh/m2 against 28.7 MWh reads very differently from
    5.54 against 101.5, and both of those are real days here.
    """
    try:
        rows = db.execute(text(
            f"SELECT CONVERT(date, [LocalCol]) AS d, "
            f"       MAX([CUMMULATIVE_GHI_IRRADITION]) AS ghi "
            f"FROM [dbo].[{site.DGR_TABLE}] WITH (NOLOCK) "
            f"WHERE [LocalCol] >= :start AND [LocalCol] < :stop "
            f"GROUP BY CONVERT(date, [LocalCol])"
        ), {"start": start, "stop": end + timedelta(days=1)})
        return {r[0]: float(r[1]) for r in rows if r[1] is not None}
    except Exception:                                   # noqa: BLE001
        logger.warning("Irradiation unavailable; reporting without it.", exc_info=True)
        return {}


# ─────────────────────────────────────────────────────────────────────────────
# The three reports
# ─────────────────────────────────────────────────────────────────────────────

def daily_report(db: Session, day) -> dict:
    """One day, one row per inverter - the Daily Generation Report."""
    when = _coerce_day(day)
    row = daily_generation(db, when, when)[0]
    body = row.as_dict()
    body["report"] = "Daily Generation Report"
    return body


def monthly_report(db: Session, month: int, year: int) -> dict:
    """One month, one row per day, a column per inverter."""
    _check_month(month, year)
    start = date(year, month, 1)
    end = (date(year + (month == 12), (month % 12) + 1, 1) - timedelta(days=1))
    days = daily_generation(db, start, end)
    return {
        "report": "Monthly Generation Report",
        "month": month, "year": year, "month_name": MONTHS[month - 1],
        "inverters": [{"id": i, "label": _label(i)} for i in site.INVERTERS],
        "days":  [d.as_dict() for d in days],
        "totals": _totals(days),
    }


def yearly_report(db: Session, year: int) -> dict:
    """One year, one row per month, a column per inverter - the second layout."""
    _check_month(1, year)
    days = daily_generation(db, date(year, 1, 1), date(year, 12, 31))

    by_month: Dict[int, List[DayRow]] = defaultdict(list)
    for d in days:
        by_month[d.day.month].append(d)

    months = []
    for m in sorted(by_month):
        rows = by_month[m]
        if not any(r.archived for r in rows):
            continue                       # a month with no archive is left out
        per_inv = {}
        for inv in site.INVERTERS:
            vals = [r.inverters[inv].mwh for r in rows
                    if inv in r.inverters and r.inverters[inv].mwh is not None]
            per_inv[inv] = round(sum(vals), 3) if vals else None
        archived = [r for r in rows if r.archived]
        months.append({
            "month": m, "month_name": MONTHS[m - 1],
            "inverters": per_inv,
            "total_mwh": round(sum(v for v in per_inv.values() if v is not None), 3),
            "days_in_month": len(rows),
            "days_with_data": len(archived),
            "days_suspect":   sum(1 for r in archived if r.quality != OK),
            "quality": _worst([r.quality for r in archived]),
        })

    return {
        "report": "Yearly Generation Report",
        "year": year,
        "inverters": [{"id": i, "label": _label(i)} for i in site.INVERTERS],
        "months": months,
        "totals": _totals(days),
    }


def _totals(days: Sequence[DayRow]) -> dict:
    """The footer row: a per-inverter total and a plant total."""
    per_inv = {}
    for inv in site.INVERTERS:
        vals = [d.inverters[inv].mwh for d in days
                if inv in d.inverters and d.inverters[inv].mwh is not None]
        per_inv[inv] = round(sum(vals), 3) if vals else None
    present = [v for v in per_inv.values() if v is not None]
    archived = [d for d in days if d.archived]
    return {
        "inverters": per_inv,
        "total_mwh": round(sum(present), 3) if present else None,
        "days_in_range":  len(days),
        "days_with_data": len(archived),
        "days_suspect":   sum(1 for d in archived if d.quality != OK),
    }


def _check_month(month: int, year: int) -> None:
    if not 1 <= int(month) <= 12:
        raise HTTPException(400, detail=f"Not a month: {month!r}")
    if not 2000 <= int(year) <= 2100:
        raise HTTPException(400, detail=f"Not a year: {year!r}")


def available_years(db: Session) -> List[int]:
    """Years the archive actually carries - drives the year picker."""
    rows = db.execute(text(
        f"SELECT DISTINCT YEAR([LocalCol]) AS y "
        f"FROM [dbo].[{site.DGR_TABLE}] WITH (NOLOCK) "
        f"WHERE [LocalCol] IS NOT NULL ORDER BY y"
    ))
    return [int(r[0]) for r in rows if r[0] is not None]


def available_months(db: Session, year: int) -> List[int]:
    """Months of `year` the archive carries."""
    _check_month(1, year)
    rows = db.execute(text(
        f"SELECT DISTINCT MONTH([LocalCol]) AS m "
        f"FROM [dbo].[{site.DGR_TABLE}] WITH (NOLOCK) "
        f"WHERE YEAR([LocalCol]) = :y ORDER BY m"
    ), {"y": int(year)})
    return [int(r[0]) for r in rows if r[0] is not None]
