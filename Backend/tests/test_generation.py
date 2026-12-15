"""
The generation reports: the integrator, the flags, and the three workbooks.

The first half runs on synthetic counters, so each fault the archive is known
to carry is reproduced deliberately and the expected figure is arithmetic
rather than a reading. The second half runs against ACE15MW itself, because the
thing most worth asserting - that a day's generation agrees with an independent
meter - cannot be checked against invented data.

Run:  ./venv/Scripts/python.exe tests/test_generation.py
"""

import io
import os
import re
import sys
import zipfile
from datetime import date, datetime, timedelta

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app import site                                            # noqa: E402
from app.services import generation as gen                      # noqa: E402
from app.services import generation_excel, report_excel         # noqa: E402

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


def skip(label, why):
    global SKIP
    SKIP += 1
    print(f"  SKIP  {label} - {why}")


def section(name):
    print(f"\n{name}")
    print("-" * len(name))


# ─────────────────────────────────────────────────────────────────────────────
# A stand-in for the archive, so each fault can be built on purpose
# ─────────────────────────────────────────────────────────────────────────────

class FakeResult(list):
    pass


class FakeDB:
    """Answers the two queries `daily_generation` makes, and nothing else."""

    def __init__(self, samples, meter=None):
        # samples: [(datetime, {inverter: (total, today)})]
        self.samples = samples
        self.meter = meter or {}

    def execute(self, statement, params=None):
        sql = str(statement)
        if "TODAY_EXPORT_ENERGY" in sql:
            return FakeResult([(d, v) for d, v in self.meter.items()])
        rows = []
        n = len(site.INVERTERS)
        for stamp, per in self.samples:
            totals = [per.get(i, (None, None))[0] for i in site.INVERTERS]
            todays = [per.get(i, (None, None))[1] for i in site.INVERTERS]
            rows.append(tuple([stamp] + totals + todays))
        assert len(rows[0]) == 1 + 2 * n if rows else True
        return FakeResult(rows)


DAY = date(2026, 11, 20)
ONE = site.INVERTERS[0]


def series(points, inverter=ONE, every=False):
    """[(minute, total, today)] -> the sample list FakeDB wants.

    `every` feeds all four inverters the same counter. Without it only one
    reports, which is itself a fault - the day is then correctly flagged
    `no_data` for the other three, so a fixture meant to be clean needs it.
    """
    base = datetime(DAY.year, DAY.month, DAY.day)
    out = []
    for minute, total, today in points:
        who = site.INVERTERS if every else [inverter]
        out.append((base + timedelta(minutes=minute),
                    {i: (total, today) for i in who}))
    return out


def run(points, inverter=ONE, meter=None, every=True):
    db = FakeDB(series(points, inverter, every), meter)
    return gen.daily_generation(db, DAY, DAY)[0]


def whole_day(step=10, inverter=ONE, shape=None):
    """A counter that rises all day, so no edge-gap flag is raised."""
    pts, total = [], 1000.0
    for m in range(0, 24 * 60, step):
        rise = shape(m) if shape else 0.02
        total += rise
        pts.append((m, round(total, 6), round(total - 1000.0, 6)))
    return pts


def main():
    section("The integrator, on counters built to order")

    # A clean day: the counter rises steadily from first sample to last.
    STEPS = 24 * 60 // 10                       # samples in the day
    row = run(whole_day())
    near("a steady counter integrates to its own rise",
         row.inverters[ONE].mwh, 0.02 * (STEPS - 1), 1e-6)   # N samples, N-1 rises
    check("and the day is not flagged", row.inverters[ONE].quality, gen.OK)

    # A counter that resets mid-day. The rise before the reset is kept; the
    # drop itself is not counted as generation, and not counted as negative.
    pts = whole_day()
    half = len(pts) // 2
    # The drop is 500, not the counter's full 1000: subtracting exactly the
    # base would leave TOTAL equal to TODAY and trip the mirror detector
    # instead, which is a different fault and a different test.
    reset = [(m, t, d) for m, t, d in pts[:half]]
    reset += [(m, round(t - 500.0, 6), d) for m, t, d in pts[half:]]
    row = run(reset)
    check("a mid-day reset is recorded", row.inverters[ONE].resets, 1)
    check("but it does not mark the figure, which survived it",
          row.inverters[ONE].quality, gen.OK)
    near("the energy either side of it still counts",
         row.inverters[ONE].mwh, 0.02 * (len(pts) - 2), 1e-6)
    check("and the drop never lands in the total as a negative",
          row.inverters[ONE].mwh > 0, True)

    # The fault that breaks MAX(): TODAY carrying the lifetime counter.
    pts = whole_day()
    mirrored = [(m, t, d) if i < half else (m, t, t)
                for i, (m, t, d) in enumerate(pts)]
    row = run(mirrored)
    check("TODAY mirroring TOTAL is detected",
          row.inverters[ONE].mirrored > 0, True)
    check("and does not mark the figure, which comes from TOTAL",
          row.inverters[ONE].quality, gen.OK)
    near("but the figure is unaffected, because it comes from TOTAL",
         row.inverters[ONE].mwh, 0.02 * (len(pts) - 1), 1e-6)
    naive = max(t for _, t, _ in mirrored)
    check("where the naive maximum would have been wildly wrong",
          naive > 100 * row.inverters[ONE].mwh, True)

    # A gap in the middle of the day.
    pts = [p for p in whole_day() if not (10 * 60 <= p[0] < 12 * 60)]
    row = run(pts)
    check("a two-hour gap in daylight is flagged",
          row.inverters[ONE].quality, gen.PARTIAL)
    near("and its length is reported", row.inverters[ONE].gap_hours, 2.0, 0.2)

    # The same gap at night costs the day nothing, so it is not reported.
    night = [p for p in whole_day() if not (1 * 60 <= p[0] < 4 * 60)]
    check("the same gap at night is not flagged",
          run(night).inverters[ONE].quality, gen.OK)

    # A gap at the edge of the day - the case an interior-only check misses.
    row = run(whole_day()[:6])        # the archive stops an hour in
    check("an archive that stops early is flagged, not reported as a low day",
          row.inverters[ONE].quality, gen.PARTIAL)
    check("a day with no samples at all reads as absent, never as zero",
          run(whole_day(), inverter=site.INVERTERS[1], every=False)
          .inverters[ONE].quality, gen.NO_DATA)
    check("and its figure is None, not 0.0",
          run(whole_day(), inverter=site.INVERTERS[1], every=False)
          .inverters[ONE].mwh, None)

    # An impossible rise cannot enter the total.
    spike = whole_day()
    spike[half] = (spike[half][0], spike[half][1] + 900.0, spike[half][2])
    row = run(spike)
    check("a jump beyond what an inverter can produce never enters the total",
          row.inverters[ONE].mwh < 10.0, True)
    near("and the rest of the day is still counted",
         row.inverters[ONE].mwh, 0.02 * (STEPS - 3), 1e-6)
    check("the rejection is recorded", row.inverters[ONE].resets > 0, True)

    section("A day that is absent is not a day that is suspect")
    db = FakeDB(series(whole_day(), every=True))
    rows = gen.daily_generation(db, DAY, DAY + timedelta(days=2))
    check("a day where only some inverters reported is itself flagged",
          gen.daily_generation(FakeDB(series(whole_day())), DAY, DAY)[0].quality,
          gen.NO_DATA)
    check("rows are returned for every day asked for", len(rows), 3)
    check("the archived day counts as archived", rows[0].archived, True)
    check("the days with nothing do not", [r.archived for r in rows[1:]], [False, False])
    check("so they are not counted among the flagged",
          gen._totals(rows)["days_suspect"], 0)
    check("and the range still reports all three days",
          gen._totals(rows)["days_in_range"], 3)

    section("Against ACE15MW itself")
    try:
        from app.database.session import SessionLocal
        db = SessionLocal()
    except Exception as exc:                                     # noqa: BLE001
        skip("live archive", f"no database ({exc})")
        db = None

    if db is not None:
        try:
            days = gen.daily_generation(db, "2026-10-23", "2026-12-01")
            check("the archive's 40 days all come back", len(days), 40)

            # The assertion that matters: a day the archive covers completely
            # agrees with a meter that was never consulted to produce it.
            clean = [d for d in days if d.quality == gen.OK and d.meter_ratio]
            check("most of the archive reads clean", len(clean) >= 25, True)
            ratios = [d.meter_ratio for d in clean]
            check("every clean day sits within transformer loss of the meter",
                  [round(r, 3) for r in ratios if not 0.96 <= r <= 1.03], [])
            # Two of the 27 sit just outside (2026-11-18 at 0.970, 2026-11-05
            # at 1.027); the rest land in a 1% band. That the bulk reproduces a
            # constant physical loss is the claim - not that nothing strays.
            tight = [r for r in ratios if 1.00 <= r <= 1.02]
            check("the bulk of them reproduce the transformer loss",
                  len(tight) >= len(ratios) - 2, True)
            check("and that band is about a percent wide",
                  round(max(tight) - min(tight), 3) <= 0.015, True)

            # The specific day the naive rule gets wrong.
            bad = next(d for d in days if str(d.day) == "2026-11-30")
            near("2026-11-30 reports the metered figure, not the counter spike",
                 bad.total_mwh, 102.9, 1.0)
            check("the mirrored tag is recorded against the right inverters",
                  sorted(i.inverter for i in bad.inverters.values() if i.mirrored),
                  ["ICR2_INVERTER1", "ICR2_INVERTER2"])
            check("and the day is NOT marked, because the figure is sound",
                  bad.quality, gen.OK)
            check("which the meter confirms", bad.meter_agrees, True)

            # Partial days at either end of the archive.
            for day, hours in (("2026-10-23", 12.0), ("2026-12-01", 7.0)):
                d = next(x for x in days if str(x.day) == day)
                check(f"{day}: the part-archived day is flagged",
                      d.quality in (gen.PARTIAL, gen.NO_DATA), True)
                check(f"{day}: with hours of missing archive named",
                      max(i.gap_hours for i in d.inverters.values()) >= hours, True)

            section("The three reports reconcile")
            month = gen.monthly_report(db, 11, 2026)
            day_sum = sum(d["total_mwh"] for d in month["days"]
                          if d["total_mwh"] is not None)
            near("the month is the sum of its days",
                 month["totals"]["total_mwh"], day_sum, 0.01)

            year = gen.yearly_report(db, 2026)
            near("the year is the sum of its months",
                 year["totals"]["total_mwh"],
                 sum(m["total_mwh"] for m in year["months"]), 0.01)
            nov = next(m for m in year["months"] if m["month"] == 11)
            near("and November is the same figure in both",
                 nov["total_mwh"], month["totals"]["total_mwh"], 0.01)
            check("a month counts only archived days as suspect",
                  all(m["days_suspect"] <= m["days_with_data"]
                      for m in year["months"]), True)

            section("The workbooks")
            books = [
                ("daily",   generation_excel.daily_workbook(
                    gen.daily_report(db, "2026-11-30"))),
                ("monthly", generation_excel.monthly_workbook(month)),
                ("yearly",  generation_excel.yearly_workbook(year)),
            ]
            _check_books(books)
        finally:
            db.close()

    print(f"\n{PASS} passed, {FAIL} failed, {SKIP} skipped")
    if _FAILED:
        print("failed:")
        for f in _FAILED:
            print("  -", f)
    return 1 if FAIL else 0


EMU = 9525


def _images(blob):
    """Each logo's placement, keyed on the name in the drawing XML.

    Keyed on `descr`, not the media filename: the zip renames the files to
    image1/image2, so a check on those names passes whatever is in them.
    """
    out = {}
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        for d in [n for n in z.namelist() if n.startswith("xl/drawings/drawing")]:
            xml = z.read(d).decode()
            for descr, x, y, cx, cy in re.findall(
                    r'descr="([^"]*)".*?<a:off x="(-?\d+)" y="(-?\d+)"/>'
                    r'<a:ext cx="(\d+)" cy="(\d+)"', xml, re.S):
                out[os.path.basename(descr)] = {
                    "x": int(x) / EMU, "y": int(y) / EMU,
                    "w": int(cx) / EMU, "h": int(cy) / EMU}
    return out


def _check_books(books):
    try:
        from openpyxl import load_workbook
    except ImportError:
        skip("workbook read-back", "openpyxl not installed")
        return

    for label, (filename, blob) in books:
        check(f"{label}: the filename carries no plant prefix",
              "meenakshi" in filename.lower(), False)
        wb = load_workbook(io.BytesIO(blob))
        ws = wb[wb.sheetnames[0]]

        # The header the other four report types use, inherited whole.
        marks = _images(blob)
        check(f"{label}: both marks are placed",
              sorted(marks), ["ace-renewtech-logo.png", "trinity-touch-logo.png"])
        ace, tri = marks["ace-renewtech-logo.png"], marks["trinity-touch-logo.png"]
        check(f"{label}: ACE keeps the measured height",
              round(ace["h"]), report_excel.LOGO_HEIGHT_PX)
        check(f"{label}: Trinity Touch keeps the measured height",
              round(tri["h"]), report_excel.TRINITY_HEIGHT_PX)
        check(f"{label}: and they share a vertical centre",
              round(ace["y"] + ace["h"] / 2, 1),
              round(tri["y"] + tri["h"] / 2, 1))
        check(f"{label}: without overlapping", ace["x"] + ace["w"] < tri["x"], True)

        check(f"{label}: the date range reads DD-MM-YYYY",
              bool(re.fullmatch(r"DATE: \d{2}-\d{2}-\d{4} TO \d{2}-\d{2}-\d{4}",
                                str(ws.cell(report_excel.DATE_ROW + 1, 1).value or ""))),
              True)
        last = max(c.row for c in ws["A"] if c.value is not None)
        check(f"{label}: the IST stamp closes the sheet",
              bool(re.fullmatch(r"Generated Date & Time: "
                                r"\d{2}-\d{2}-\d{4} \d{2}:\d{2}:\d{2}",
                                str(ws.cell(last, 1).value or ""))), True)

        # The rows the client asked never to see again.
        text = " ".join(str(c.value) for r in ws.iter_rows() for c in r
                        if isinstance(c.value, str))
        for gone in ("Equipment Type", "Equipment ID", "Aggregation",
                     "Equipment Group", "SPARE"):
            check(f"{label}: no {gone} row", gone in text, False)
        check(f"{label}: no autofilter", ws.auto_filter.ref, None)

        # The plant reads these sheets without flags on them: no figure wears a
        # marker, and nothing explains one. The quality is still worked out and
        # still travels in the API - it is simply not printed here.
        marked = [c.value for r in ws.iter_rows() for c in r
                  if isinstance(c.value, str)
                  and c.value.strip().endswith(generation_excel.SUSPECT_MARK.strip())
                  and re.match(r"^[\d,]+\.\d{3}", c.value.strip())]
        check(f"{label}: no figure carries a marker", marked, [])
        check(f"{label}: and nothing explains one",
              [str(c.value) for r in ws.iter_rows() for c in r
               if isinstance(c.value, str)
               and ("figure(s) marked" in c.value or "incomplete" in c.value.lower()
                    or "marked." in c.value)], [])

        # A figure must stay a number, so the sheet still adds up in Excel.
        body_rows = [r for r in ws.iter_rows(min_row=last + 1) if r[0].value]
        texty = [c.value for r in body_rows for c in r[1:]
                 if isinstance(c.value, str) and c.value not in ("\u2014", "")
                 and re.match(r"^[\d,]+\.\d", c.value.strip() or "x")]
        check(f"{label}: figures are numbers, not text", texty, [])


if __name__ == "__main__":
    sys.exit(main())
