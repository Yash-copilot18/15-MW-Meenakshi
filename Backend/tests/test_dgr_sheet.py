"""The DGR parameter sheet: the column registry, the rules, and the workbooks.

The sheet is mostly a set of decisions about how each tag turns into a number,
and every one of those decisions was taken from a measurement of this archive.
So the checks below assert the measurement, not the code: that YESTERDAY really
does hold the previous day's figure at the first sample, that the plant's own
start time survives a mid-day restart, that a meter reading seven times the
plant's capacity does not reach a month total.

Run:  ./venv/Scripts/python.exe tests/test_dgr_sheet.py
"""

import os
import re
import sys
from datetime import date

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app import site                                            # noqa: E402
from app.services import dgr_sheet as sheet                     # noqa: E402
from app.services import generation as gen                      # noqa: E402
from app.services import generation_excel                       # noqa: E402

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
section("The column registry")
# ─────────────────────────────────────────────────────────────────────────────
check("every column the plant asked for is declared", len(sheet.COLUMNS), 72)
check("and none is declared twice",
      len({c.name for c in sheet.COLUMNS}), len(sheet.COLUMNS))
check("every column has a rule",
      sorted({c.rule for c in sheet.COLUMNS}),
      sorted([sheet.DAY_MAX, sheet.ENERGY, sheet.FIRST, sheet.LAST,
              sheet.MEAN, sheet.TEXT]))
check("and a way to roll up into a month",
      sorted({c.period for c in sheet.COLUMNS}),
      sorted([sheet.AVG, sheet.PEAK, sheet.SUM]))
check("the four inverter generation columns are the validated figure, "
      "not the TODAY tag",
      sorted(c.name for c in sheet.COLUMNS if c.rule == sheet.ENERGY),
      sorted(f"{i}_TODAY_GENERATION" for i in site.INVERTERS))
check("every energy meter carries a plausibility ceiling",
      [c.name for c in sheet.COLUMNS
       if re.search(r"_(TODAY|YESTERDAY)_(EXPORT|IMPORT)", c.name)
       and c.ceiling is None], [])
check("and it is the plant's own, not a number picked here",
      {c.ceiling for c in sheet.COLUMNS if c.ceiling},
      {site.DAILY_ENERGY_CEILING_KWH})

# ─────────────────────────────────────────────────────────────────────────────
section("A reading the plant cannot have produced")
# ─────────────────────────────────────────────────────────────────────────────
meter = sheet.BY_NAME["ICR1_OG_MFM_TODAY_EXPORT"]
check("a sane day passes through", sheet._plausible(meter, 90_540.75), 90_540.75)
check("a day at the ceiling still passes",
      sheet._plausible(meter, site.DAILY_ENERGY_CEILING_KWH),
      site.DAILY_ENERGY_CEILING_KWH)
check("2,238 MWh through a 15 MW plant does not",
      sheet._plausible(meter, 2_238_009.0), None)
check("and it is dropped, never turned into a zero",
      sheet._plausible(meter, 2_238_009.0) == 0, False)
check("a column with no ceiling is left alone",
      sheet._plausible(sheet.BY_NAME["ICR1_OG_MFM_TOTAL_EXPORT"], 9e9), 9e9)

# ─────────────────────────────────────────────────────────────────────────────
section("Reading the plant's clock")
# ─────────────────────────────────────────────────────────────────────────────
check("a DT# stamp becomes a time",
      sheet._clock("DT#2026-11-19-06:05:00.00"), "06:05")
check("a single-digit hour is padded",
      sheet._clock("DT#2026-11-19-6:05:00.00"), "06:05")
check("nothing is not a time", sheet._clock(None), None)
check("and neither is a tag that wrote something else",
      sheet._clock("BAD"), None)

# ─────────────────────────────────────────────────────────────────────────────
section("Live archive")
# ─────────────────────────────────────────────────────────────────────────────
try:
    from app.database.session import SessionLocal                # noqa: E402
    db = SessionLocal()
except Exception as exc:                                         # noqa: BLE001
    print(f"  SKIP  no database ({exc})")
    SKIP += 1
    db = None

if db is not None:
    try:
        days = sheet.day_rows(db, "2026-11-27", "2026-12-01")
        check("a row per day", len(days), 5)
        check("labelled DD-MM-YYYY",
              [bool(re.fullmatch(r"\d{2}-\d{2}-\d{4}", d.label)) for d in days],
              [True] * 5)

        # The YESTERDAY tags are only worth carrying if they mean yesterday.
        today = [d.values.get("ICR1_OG_MFM_TODAY_EXPORT") for d in days]
        yday  = [d.values.get("ICR1_OG_MFM_YESTERDAY_EXPORT") for d in days]
        check("each day's YESTERDAY export is the day before's TODAY",
              yday[1:], today[:-1])

        # 2026-11-30 records a restart at 10:44; the day began at 06:09.
        nov30 = next(d for d in days if d.label == "30-11-2026")
        check("the plant's start survives a mid-day restart",
              nov30.texts["PLANT_START_TIME"], "06:09")
        check("and its stop is the day's last",
              nov30.texts["PLANT_STOP_TIME"], "17:57")

        # The archive stops at 10:29 on 2026-12-01, so there is no stop to give.
        dec1 = next(d for d in days if d.label == "01-12-2026")
        check("a day the archive did not see out has no stop time",
              dec1.texts["PLANT_STOP_TIME"], None)

        # The ICR2 meter mirrors its lifetime counter on 2026-11-30.
        check("a mirrored meter is dropped rather than reported",
              nov30.values["ICR2_ICOG_MFM_TODAY_EXPORT"], None)

        # The sheet and the per-inverter report must not disagree. The report
        # publishes 3 decimals and the sheet carries the figure whole, so they
        # are compared at the precision the report actually states.
        day_gen = gen.daily_report(db, "2026-11-30")
        for inv in site.INVERTERS:
            want = next(i["mwh"] for i in day_gen["inverters"] if i["inverter"] == inv)
            near(f"{inv} matches the per-inverter report",
                 nov30.values[f"{inv}_TODAY_GENERATION"], want, 5e-4)

        months = sheet.month_rows(db, 11, 2026)
        check("the monthly sheet is the days the archive holds", len(months), 30)
        check("and every one of them is archived",
              [m.archived for m in months], [True] * 30)

        exports = [m.values.get("ICR1_OG_MFM_TODAY_EXPORT") for m in months]
        check("the two corrupt meter days are dropped from the month",
              sum(1 for e in exports if e is None), 2)
        near("so the month's export is a plant-sized figure, not 8,185 MWh",
             sum(e for e in exports if e) / 1000.0, 2_280.0, 50.0)

        years = sheet.year_rows(db, 2026)
        check("the yearly sheet is twelve rows", len(years), 12)
        check("whether or not the archive reaches them",
              [y.archived for y in years],
              [False] * 9 + [True] * 3)
        check("a month with nothing behind it says so",
              years[0].values["ICR1_INVERTER1_TODAY_GENERATION"], None)

        # A year is the sum of its months, which are the sums of their days.
        inv1_year = years[10].values["ICR1_INVERTER1_TODAY_GENERATION"]
        inv1_days = sum(m.values["ICR1_INVERTER1_TODAY_GENERATION"]
                        for m in months
                        if m.values.get("ICR1_INVERTER1_TODAY_GENERATION"))
        near("November rolls up from its own days", inv1_year, inv1_days, 1e-6)

        # A lifetime counter ends the month where it ends the last day.
        check("a lifetime counter carries, it does not add",
              years[10].values["ICR1_INVERTER1_TOTAL_GENERATION"],
              months[-1].values["ICR1_INVERTER1_TOTAL_GENERATION"])

        # ── The workbooks ────────────────────────────────────────────────────
        # show_time mirrors the routers: the daily sheet names its clock
        # window, the other two do not. Passed here rather than assumed, so
        # this exercises the same payload shape the endpoints serve.
        for kind, rows, a, b, show_time in (
                ("DGR", days[-1:], date(2026, 12, 1), date(2026, 12, 1), True),
                ("MGR", months, date(2026, 11, 1), date(2026, 11, 30), False),
                ("YGR", years, date(2026, 1, 1), date(2026, 12, 31), False)):
            body = sheet.sheet(rows, f"{kind} Report", a, b, show_time=show_time)
            check(f"{kind}: the body carries every column",
                  len(body["columns"]), 72)
            name, blob = generation_excel.sheet_workbook(body, kind)
            check(f"{kind}: a workbook is produced", blob[:2], b"PK")
            check(f"{kind}: named for the period",
                  bool(re.fullmatch(rf"{kind}_Sheet_\d{{2}}-\d{{2}}-\d{{4}}\.xlsx",
                                    name)), True)

            import io, zipfile
            from openpyxl import load_workbook
            ws = load_workbook(io.BytesIO(blob)).worksheets[0]
            # Only the DGR carries a TIME column. Its one row names the clock
            # window the averaged readings came from. An MGR would repeat that
            # same window on every day of the month and a YGR's rows are months
            # with no window at all, so both keep a single lead column.
            lead = 2 if kind == "DGR" else 1
            check(f"{kind}: a column for each period field and one per tag",
                  ws.max_column, lead + 72)
            # Columns only - row 1, not row 7. Freezing the header as well
            # meant pinning rows 1-6 (Excel freezes from row 1 down), a 154pt
            # block that stayed on screen for a whole month's scroll. The DATE
            # column staying put is the half worth keeping on a 70-column
            # sheet; the header scrolling away is the accepted cost.
            check(f"{kind}: the period columns are frozen, and only them",
                  ws.freeze_panes, f"{chr(ord('A') + lead)}1")
            if lead == 2:
                check(f"{kind}: the time column names the window",
                      ws.cell(6, 2).value, "TIME")
                check(f"{kind}: every row carries the window",
                      {ws.cell(r, 2).value
                       for r in range(7, 7 + len(body["rows"]))},
                      {"05:30"})
            else:
                # Stated rather than left to the column count: a change that
                # puts the window back would otherwise pass here unnoticed.
                check(f"{kind}: no time column",
                      ws.cell(6, 2).value == "TIME", False)
                check(f"{kind}: no row carries a window",
                      any(r.get("time") for r in body["rows"]), False)
            text = " ".join(str(c.value) for r in ws.iter_rows()
                            for c in r if isinstance(c.value, str))
            for banned in ("Equipment Type", "Equipment ID", "Aggregation", "SPARE"):
                check(f"{kind}: {banned} stays out", banned in text, False)
            check(f"{kind}: no autofilter", ws.auto_filter.ref, None)

            # Both marks, at the sizes the export fix settled on.
            with zipfile.ZipFile(io.BytesIO(blob)) as z:
                draw = "".join(z.read(n).decode() for n in z.namelist()
                               if n.startswith("xl/drawings/drawing"))
            for logo in ("ace-renewtech-logo.png", "trinity-touch-logo.png"):
                check(f"{kind}: {logo} is placed", logo in draw, True)
    except Exception as exc:                                     # noqa: BLE001
        FAIL += 1
        _FAILED.append(f"live archive raised {exc!r}")
        print(f"  FAIL  live archive raised {exc!r}")

# ─────────────────────────────────────────────────────────────────────────────
section("Re-reading only what changed")
# ─────────────────────────────────────────────────────────────────────────────
# The page polls, so a year must not cost a full pass over the archive every
# minute. What matters is that the saving changes nothing: a cached answer has
# to equal the one built from scratch, including when only part of the range
# was warmed.
#
# WHY THE FLOATS ARE COMPARED WITH A TOLERANCE AND EVERYTHING ELSE IS NOT
#
# The averaged columns - ambient temperature, humidity, pressure, wind - are
# SQL Server's own AVG(), and we do nothing to them but cast to float. That
# AVG is not bit-stable: the same day's 841 rows, with the same filter, come
# back as 993.8328188870386 when the scan covers 01-11 to 30-11 and
# 993.8328188870387 when it covers 06-11 to 30-11. Summing in a different
# order gives a different last bit, and the order follows the query plan.
#
# So a 1-ulp difference here is the database, not the cache, and asserting
# exact equality tests the engine's floating-point associativity rather than
# anything this module does. The tolerance below is 1e-9 relative - about
# four million times wider than the drift observed, and still tight enough
# that a cache genuinely serving the wrong day's figure cannot slip through.
# Labels, archived, quality, the text columns and every None stay exact.
if db is not None:
    try:
        def snapshot(rows):
            return [(r.label, r.archived, r.quality,
                     tuple(sorted(r.values.items())),
                     tuple(sorted(r.texts.items()))) for r in rows]

        def same(a, b, rel=1e-9):
            """Equal, allowing an averaged column its last bit."""
            if isinstance(a, float) and isinstance(b, float):
                return a == b or abs(a - b) <= rel * max(abs(a), abs(b), 1.0)
            if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
                return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
            return a == b

        def check_same(label, got, want):
            """`check`, but floats need only agree to within `same`."""
            global PASS, FAIL
            if same(got, want):
                PASS += 1
            else:
                FAIL += 1
                _FAILED.append(label)
                # Report the first row that actually differs, not 30 of them.
                for g, w in zip(got, want):
                    if not same(g, w):
                        print(f"  FAIL  {label}\n        row  {w[0]}"
                              f"\n        got  {g!r}\n        want {w!r}")
                        break
                else:
                    print(f"  FAIL  {label}: {len(got)} rows, want {len(want)}")

        for name, build in (
                ("a single day", lambda: sheet.day_rows(db, "2026-11-30", "2026-11-30")),
                ("a month",      lambda: sheet.month_rows(db, 11, 2026)),
                ("a year",       lambda: sheet.year_rows(db, 2026)),
                ("a range that outruns the archive",
                 lambda: sheet.day_rows(db, "2026-10-20", "2026-12-05"))):
            sheet.forget_cached_days()
            cold = snapshot(build())
            warm = snapshot(build())
            # Nothing was re-read between these two, so this one IS exact.
            check(f"{name}: a kept day reads the same as a rebuilt one", warm, cold)

            sheet.forget_cached_days()
            sheet.day_rows(db, "2026-11-01", "2026-11-05")      # warm part of it
            check_same(f"{name}: and so does a half-warm range", snapshot(build()), cold)

            # The tolerance must not be a blanket pass: a row that really is
            # the wrong day has to fail. Shift one row and confirm it does.
            if len(cold) > 2:
                shifted = cold[1:] + cold[:1]
                check(f"{name}: and a shifted row would still be caught",
                      same(shifted, cold), False)

        # A day whose fingerprint moves must be rebuilt, not served from memory.
        sheet.forget_cached_days()
        sheet.day_rows(db, "2026-11-30", "2026-11-30")
        day = date(2026, 11, 30)
        check("a built day is kept", day in sheet._DAY_CACHE, True)
        stamp, row = sheet._DAY_CACHE[day]
        sheet._DAY_CACHE[day] = ((stamp[0] - 1, stamp[1]), row)   # pretend it moved
        again = sheet.day_rows(db, "2026-11-30", "2026-11-30")[0]
        check("a day that moved is read again, not served stale",
              sheet._DAY_CACHE[day][0], stamp)
        check("and the rebuilt figure is the real one",
              round(again.values["ICR1_INVERTER1_TODAY_GENERATION"], 3), 28.880)

        check("dropping the cache empties it",
              (sheet.forget_cached_days() >= 0, len(sheet._DAY_CACHE)), (True, 0))
    finally:
        pass


# ─────────────────────────────────────────────────────────────────────────────
section("How old the plant's data is")
# ─────────────────────────────────────────────────────────────────────────────
if db is not None:
    from app.services import freshness                            # noqa: E402

    newest = freshness.last_written(db)
    check("the archive reports when it was last written", newest is not None, True)

    state = freshness.report(db)
    check("the block carries everything the page needs",
          sorted(state), ["age_seconds", "as_of", "as_of_display", "live"])
    check("the stamp is DD-MM-YYYY HH:MM:SS",
          bool(re.fullmatch(r"\d{2}-\d{2}-\d{4} \d{2}:\d{2}:\d{2}",
                            state["as_of_display"])), True)
    check("age is never negative", state["age_seconds"] >= 0, True)
    # This archive stopped on 2026-12-01, so it must NOT claim to be live.
    check("a feed that stopped is not reported as live", state["live"], False)
    check("and the age says so in days",
          state["age_seconds"] > freshness.STALE_AFTER_S, True)

    empty = freshness.report(db, "NO_SUCH_TABLE_HERE")
    check("an unreadable table is not reported as live", empty["live"], False)
    check("and invents no stamp", empty["as_of"], None)

# ─────────────────────────────────────────────────────────────────────────────
section("A month and a year the caller did not give")
# ─────────────────────────────────────────────────────────────────────────────
# Both used to be required, so a page whose dropdowns had not loaded yet asked
# for year=null, got a 422, and showed an empty sheet with no error on it. The
# dropdowns are filled now; these make sure the endpoints no longer depend on
# that, so the same mistake cannot empty the page a second time.
if db is not None:
    from app.services import generation                           # noqa: E402
    from app.routers.generation import (_default_period,          # noqa: E402
                                        sheet_monthly, sheet_yearly)

    m, y = _default_period(db, None, None)
    # This archive's newest day is 2026-12-01.
    check("nothing given falls back to the newest archived period", (m, y), (12, 2026))
    check("a month given is kept", _default_period(db, 7, None), (7, 2026))
    check("a year given is kept", _default_period(db, None, 2025), (12, 2025))
    check("both given are left alone", _default_period(db, 3, 2024), (3, 2024))

    bare_m = sheet_monthly(None, None, db)
    check("the monthly sheet answers with no parameters at all",
          (bare_m["title"], len(bare_m["columns"])),
          ("Monthly Generation Report - December 2026", 72))
    # The monthly sheet is the shape of the month, not the shape of the data:
    # every day of December that has happened, archived or not, up to today.
    from datetime import date as _date
    _expected = (_date.today().day if _date.today().year == 2026
                 and _date.today().month == 12 else 31)
    check("and carries every day of December so far", len(bare_m["rows"]), _expected)
    check("including the days the feed never covered",
          sum(1 for r in bare_m["rows"] if r["archived"]), 1)

    bare_y = sheet_yearly(None, db)
    check("the yearly sheet answers with no parameters at all",
          (bare_y["title"], len(bare_y["rows"])),
          ("Yearly Generation Report - 2026", 12))

    # The dropdowns the page builds itself from.
    years = generation.available_years(db)
    check("the archive offers the years it holds", years, [2026])
    check("and the months of one", generation.available_months(db, 2026), [10, 11, 12])
    check("a year with nothing in it offers no months",
          generation.available_months(db, 2019), [])

# ─────────────────────────────────────────────────────────────────────────────
section("The workbook fits what is in it")
# ─────────────────────────────────────────────────────────────────────────────
# The widths and the header height used to be two guessed constants, 104px and
# 42pt. Seventy-two tags do not share one width: the longest heading wrapped to
# four lines in a row two lines too short, so it was cut off mid-name. These
# check the rendered file, not the code that wrote it.
if db is not None:
    import re as _re, zipfile                                     # noqa: E402
    from openpyxl import load_workbook                            # noqa: E402
    from openpyxl.utils import get_column_letter                  # noqa: E402
    from app.services import generation_excel as gx               # noqa: E402

    def _true_widths(path, n):
        """XlsxWriter writes equal widths as one <col> range, and openpyxl
        reports only its first letter - read the ranges themselves."""
        x = zipfile.ZipFile(path).read("xl/worksheets/sheet1.xml").decode()
        block = _re.search(r"<cols>(.*?)</cols>", x)
        w = {c: 8.43 for c in range(1, n + 1)}
        if block:
            for lo, hi, width in _re.findall(
                    r'<col min="(\d+)" max="(\d+)" width="([\d.]+)"', block.group(1)):
                for c in range(int(lo), min(int(hi), n) + 1):
                    w[c] = float(width)
        return {c: round(v * 7) for c, v in w.items()}

    section("Asking for a month does not change what a day says")
    # The Time column was first taken off the monthly sheet by clearing
    # SheetRow.time on its rows. The rows are cached objects handed to every
    # caller (_DAY_CACHE), so that cleared the field on the shared row and the
    # DAILY sheet lost its window too - but only after someone had asked for a
    # month, which is why it survived a direct check of the daily endpoint.
    #
    # The order below is the whole test: month first, then the day.
    day = "2026-11-30"
    sheet.month_rows(db, 11, 2026)
    after = sheet.day_rows(db, day, day)
    check("a day still names its window after a month was built",
          after[0].time, sheet.WINDOW_LABEL)
    check("and its payload carries it", 
          sheet.sheet(after, "Daily", date(2026, 11, 30), date(2026, 11, 30))
          ["rows"][0]["time"], sheet.WINDOW_LABEL)
    check("while the month's payload carries none",
          any(r["time"] for r in sheet.sheet(
              sheet.month_rows(db, 11, 2026), "Monthly",
              date(2026, 11, 1), date(2026, 11, 30), show_time=False)["rows"]),
          False)

    import tempfile                                               # noqa: E402
    tmp = tempfile.mkdtemp(prefix="dgr_fit_")
    for kind, rows, title, a, b in (
            ("DGR", sheet.day_rows(db, "2026-11-30", "2026-11-30"),
             "Daily Generation Report", date(2026, 11, 30), date(2026, 11, 30)),
            ("MGR", sheet.month_rows(db, 11, 2026),
             "Monthly Generation Report - November 2026", date(2026, 11, 1), date(2026, 11, 30)),
            ("YGR", sheet.year_rows(db, 2026),
             "Yearly Generation Report - 2026", date(2026, 1, 1), date(2026, 12, 31))):
        body = sheet.sheet(rows, title, a, b, db)
        name, blob = gx.sheet_workbook(body, kind)
        path = os.path.join(tmp, f"{kind}.xlsx")
        with open(path, "wb") as fh:
            fh.write(blob)
        ws = load_workbook(path).active
        widths = _true_widths(path, ws.max_column)

        # The title row adds the word REPORT itself.
        shown_title = str(ws["A4"].value)
        check(f"{kind}: the title says REPORT once",
              shown_title.upper().count("REPORT"), 1)
        check(f"{kind}: and still names the plant's report",
              shown_title.endswith("REPORT"), True)

        # Every heading fits the row it is on.
        need = max(gx._wrapped_lines(ws.cell(6, c).value, widths[c] - gx._CELL_PAD_PX)
                   for c in range(1, ws.max_column + 1) if ws.cell(6, c).value)
        check(f"{kind}: the header row holds its tallest heading",
              ws.row_dimensions[6].height >= need * gx._LINE_PT - 0.01, True)

        # Every figure fits its column, so none renders as ####.
        wide = []
        for c in range(2, ws.max_column + 1):
            for r in range(7, 6 + len(body["rows"]) + 1):
                v = ws.cell(r, c).value
                if v is None:
                    continue
                drawn = f"{float(v):,.3f}" if isinstance(v, (int, float)) else str(v)
                if gx._text_px(drawn) > widths[c] - gx._CELL_PAD_PX:
                    wide.append(f"{get_column_letter(c)}{r}={drawn}")
        check(f"{kind}: no figure is too wide for its column", wide[:4], [])

        # And every period label fits the first column.
        over = [str(ws.cell(r, 1).value)
                for r in range(7, 6 + len(body["rows"]) + 1)
                if ws.cell(r, 1).value
                and gx._text_px(str(ws.cell(r, 1).value)) > widths[1] - gx._CELL_PAD_PX]
        check(f"{kind}: no date or month is too wide for its column", over, [])

        # The parameter columns only: the lead columns (the period, and the
        # time beside it on a day sheet) are sized to their own bounds.
        lead = 2 if kind in ("DGR", "MGR") else 1
        check(f"{kind}: the columns stay within their bounds",
              all(gx._PARAM_MIN_PX - 8 <= widths[c] <= gx._PARAM_MAX_PX + 8
                  for c in range(lead + 1, ws.max_column + 1)), True)
        check(f"{kind}: the lead columns stay within their bounds",
              all(gx._PERIOD_MIN_PX - 8 <= widths[c] <= gx._PERIOD_MAX_PX + 8
                  for c in range(1, lead + 1)), True)

    # The word the header adds is dropped wherever it already appears.
    check("a subject keeps its own words",
          gx._sheet_subject("Monthly Generation Report - November 2026"),
          "MONTHLY GENERATION - NOVEMBER 2026")
    check("a trailing REPORT goes too",
          gx._sheet_subject("Daily Generation Report"), "DAILY GENERATION")
    check("a subject without the word is untouched",
          gx._sheet_subject("Yearly Generation - 2026"), "YEARLY GENERATION - 2026")

    db.close()

print("\n" + "-" * 13 + f"\n\n{PASS} passed, {FAIL} failed, {SKIP} skipped")
if _FAILED:
    print("\nFailed:")
    for f in _FAILED:
        print("  -", f)
sys.exit(1 if FAIL else 0)
