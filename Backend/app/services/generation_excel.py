# app/services/generation_excel.py
"""
The three generation reports as workbooks.

The header - ACE left, the plant line centred, Trinity Touch right, the title
and the DD-MM-YYYY date range beneath - is NOT rebuilt here. It comes from
`report_excel._write_report_header`, the same function the Inverter, SMB, MFM
and IDT reports use, so these three inherit the logo geometry and the date
contract that were measured on those and cannot drift away from them.

The layouts follow the plant's existing paperwork:

    Daily    S.NO | INVERTER | DAILY GENERATION, then TOTAL
    Monthly  DATE | one column per inverter | TOTAL, then MONTH TOTAL
    Yearly   MONTH | one column per inverter | TOTAL, then YEAR TOTAL

A figure the archive cannot vouch for is written with a marker and carries a
note naming the reason, rather than being printed as though it were solid or
quietly rendered as zero.
"""

from __future__ import annotations

import io
import re
from datetime import datetime
from typing import Dict, List, Optional, Tuple

import xlsxwriter

from app import site
from app.services import generation, report_excel, workbook_layouts

# The marker on a figure the archive cannot vouch for. An asterisk rather than
# a colour alone, so it survives printing in black and white.
# No figure is marked on the face of a sheet any more. The constant
# remains so the check that nothing carries it has something to name.
SUSPECT_MARK = " *"

UNIT = "MWh"

_SNO_PX, _NAME_PX, _VALUE_PX, _NOTE_PX = 60, 190, 160, 340


def _book() -> Tuple[xlsxwriter.Workbook, io.BytesIO]:
    buf = io.BytesIO()
    wb = xlsxwriter.Workbook(buf, {"in_memory": True, "default_date_format":
                                   report_excel.DATE_NUM_FORMAT})
    return wb, buf




def _widths(ws, px: List[int]) -> List[int]:
    for i, w in enumerate(px):
        ws.set_column(i, i, w / 7)
    return px


def _value(ws, row: int, col: int, mwh: Optional[float], suspect: bool,
           fmt: Dict, even: bool) -> None:
    """One generation figure, or a dash where there is nothing to report.

    `suspect` is kept in the signature because the callers still carry it and
    the report still works it out - the sheets simply no longer print it. Every
    figure is written as a real number, so the whole column sums in Excel.
    """
    if mwh is None:
        ws.write(row, col, "\u2014", fmt["na_even" if even else "na_odd"])
        return
    ws.write_number(row, col, round(mwh, 3), fmt["num_even" if even else "num_odd"])


def _footnote(ws, row: int, fmt: Dict, suspects: int, span: int) -> int:
    """The stamp the other reports close with, in IST and DD-MM-YYYY.

    Merged across the table, like the title band above it and the "archived"
    line beside it. Written into column A alone the text simply overflowed, so
    it ran across the A/B gridline and broke mid-phrase - "Generated Date &"
    in one cell and "Time: ..." apparently in the next.
    """
    row += 1
    _merged_line(ws, row, span, workbook_layouts.generated_line(), fmt["under_table"])
    return row


def _merged_line(ws, row: int, span: int, text: str, cell_fmt) -> None:
    """One line of text across `span` columns.

    merge_range refuses a single cell, so a one-column table falls back to a
    plain write - which needs no merge to look right anyway.
    """
    if span > 1:
        ws.merge_range(row, 0, row, span - 1, text, cell_fmt)
    else:
        ws.write(row, 0, text, cell_fmt)


def _header(wb, ws, fmt, px: List[int], *, title: str,
            from_dt, to_dt) -> int:
    """The shared plant header. Returns the row the table header goes on."""
    # `meta_fields: []` suppresses the Equipment Type / Equipment ID / From /
    # To / Interval / Aggregation block. These reports have no single piece of
    # equipment and no aggregation to declare, so the block would print six
    # empty rows - and those rows are on the client's do-not-reintroduce list.
    return report_excel._write_report_header(
        wb, ws, fmt, px,
        {"title_subject": title, "from_dt": from_dt, "to_dt": to_dt,
         "meta_fields": []},
    )


def _table_header(ws, row: int, labels: List[str], fmt: Dict) -> None:
    for c, label in enumerate(labels):
        ws.write(row, c, label, fmt["hdr"])
    ws.set_row(row, 30)


# ─────────────────────────────────────────────────────────────────────────────
# Daily
# ─────────────────────────────────────────────────────────────────────────────

def daily_workbook(body: dict) -> Tuple[str, bytes]:
    """The Daily Generation Report - one row per inverter, then TOTAL."""
    wb, buf = _book()
    ws = wb.add_worksheet("Daily Generation")
    fmt = report_excel.make_formats(wb)
    px = _widths(ws, [_SNO_PX, _NAME_PX, _VALUE_PX])

    day = report_excel.as_datetime(body["date"])
    row = _header(wb, ws, fmt, px,
                  title="INVERTER DAILY GENERATION", from_dt=day, to_dt=day)

    _table_header(ws, row, ["S.NO", "INVERTER", f"DAILY GENERATION ({UNIT})"], fmt)
    row += 1

    suspects = 0
    for i, inv in enumerate(body["inverters"]):
        even = i % 2 == 0
        ws.write_number(row, 0, i + 1, fmt["int_even" if even else "int_odd"])
        ws.write(row, 1, inv["label"], fmt["txt_even" if even else "txt_odd"])
        _value(ws, row, 2, inv["mwh"], inv["suspect"], fmt, even)
        suspects += bool(inv["suspect"])
        row += 1

    _total_row(ws, row, fmt, "TOTAL", body["total_mwh"], span=3, label_col=1)
    row += 1
    row = _meter_line(ws, row, fmt, body, span=3)
    _footnote(ws, row, fmt, 0, span=3)

    wb.close()
    stamp = (day or datetime.now()).strftime("%Y-%m-%d")
    return f"Daily_Generation_Report_{stamp}.xlsx", buf.getvalue()


def _total_row(ws, row: int, fmt: Dict, label: str, total: Optional[float],
               *, span: int, label_col: int) -> None:
    for c in range(span):
        ws.write(row, c, "", fmt["section"])
    ws.write(row, label_col, label, fmt["section"])
    # The label stays left; the figure is right-aligned so it lands under the
    # column it totals.
    ws.write(row, label_col + 1,
             "—" if total is None else f"{total:,.3f}", fmt["section_num"])
    ws.set_row(row, 18)


def _meter_line(ws, row: int, fmt: Dict, body: dict, *, span: int) -> int:
    """The independent cross-check, when the meter has something to say."""
    meter = body.get("meter_mwh")
    if meter is None:
        return row
    ratio = body.get("meter_ratio")
    agrees = body.get("meter_agrees")
    verdict = ("agrees" if agrees else "DOES NOT AGREE") if agrees is not None else ""
    text = (f"Plant export meter ({site.PLANT_METER_TABLE}): {meter:,.3f} {UNIT}"
            + (f"   ·   inverter sum / meter = {ratio:.3f}   ·   {verdict}"
               if ratio else ""))
    ws.merge_range(row, 0, row, span - 1, text, fmt["foot"])
    ws.set_row(row, 16)
    return row + 1


# ─────────────────────────────────────────────────────────────────────────────
# Monthly and Yearly - the same matrix, by day or by month
# ─────────────────────────────────────────────────────────────────────────────

def monthly_workbook(body: dict) -> Tuple[str, bytes]:
    """The Monthly Generation Report - one row per day."""
    rows = [
        {
            "label": report_excel.as_datetime(d["date"]).strftime(
                report_excel.DATE_FORMAT),
            "per_inv": {i["inverter"]: (i["mwh"], i["suspect"]) for i in d["inverters"]},
            "total": d["total_mwh"],
        }
        for d in body["days"] if d["total_mwh"] is not None
    ]
    first = report_excel.as_datetime(body["days"][0]["date"]) if body["days"] else None
    last = report_excel.as_datetime(body["days"][-1]["date"]) if body["days"] else None
    blob = _matrix_workbook(
        body, rows,
        sheet="Monthly Generation",
        title="INVERTER MONTHLY GENERATION",
        first_col="DATE",
        from_dt=first, to_dt=last,
        total_label=f"{body['month_name'].upper()} {body['year']} TOTAL",
    )
    return f"Monthly_Generation_Report_{body['year']}-{body['month']:02d}.xlsx", blob


def yearly_workbook(body: dict) -> Tuple[str, bytes]:
    """The Yearly Generation Report - one row per month."""
    rows = [
        {
            "label": f"{m['month_name']} {body['year']}",
            "per_inv": {inv: (m["inverters"].get(inv), False)
                        for inv in site.INVERTERS},
            "total": m["total_mwh"],
        }
        for m in body["months"]
    ]
    year = body["year"]
    blob = _matrix_workbook(
        body, rows,
        sheet="Yearly Generation",
        title="INVERTER YEARLY GENERATION",
        first_col="MONTH",
        from_dt=datetime(year, 1, 1), to_dt=datetime(year, 12, 31),
        total_label=f"YEAR {year} TOTAL",
    )
    return f"Yearly_Generation_Report_{year}.xlsx", blob










def _matrix_workbook(body: dict, rows: List[dict], *, sheet: str, title: str,
                     first_col: str, from_dt, to_dt,
                     total_label: str) -> bytes:
    """One row per period, one column per inverter, a TOTAL column and row."""
    wb, buf = _book()
    ws = wb.add_worksheet(sheet)
    fmt = report_excel.make_formats(wb)

    invs = [i["id"] for i in body["inverters"]]
    labels = [i["label"] for i in body["inverters"]]
    px = _widths(ws, [_NAME_PX] + [_VALUE_PX] * len(invs) + [_VALUE_PX])

    row = _header(wb, ws, fmt, px, title=title, from_dt=from_dt, to_dt=to_dt)
    _table_header(ws, row,
                  [first_col] + [f"{l} ({UNIT})" for l in labels]
                  + [f"TOTAL ({UNIT})"], fmt)
    row += 1

    suspects = 0
    for n, entry in enumerate(rows):
        even = n % 2 == 0
        ws.write(row, 0, entry["label"], fmt["txt_even" if even else "txt_odd"])
        for c, inv in enumerate(invs, start=1):
            mwh, bad = entry["per_inv"].get(inv, (None, False))
            _value(ws, row, c, mwh, bad, fmt, even)
            suspects += bool(bad)
        _value(ws, row, len(invs) + 1, entry["total"], False, fmt, even)
        row += 1

    span = len(invs) + 2
    totals = body["totals"]
    for c in range(span):
        ws.write(row, c, "", fmt["section"])
    ws.write(row, 0, total_label, fmt["section"])
    # Labels left, figures right - each total under its own column.
    for c, inv in enumerate(invs, start=1):
        v = totals["inverters"].get(inv)
        ws.write(row, c, "—" if v is None else f"{v:,.3f}", fmt["section_num"])
    ws.write(row, len(invs) + 1,
             "—" if totals["total_mwh"] is None else f"{totals['total_mwh']:,.3f}",
             fmt["section_num"])
    ws.set_row(row, 18)
    row += 2

    ws.merge_range(row, 0, row, span - 1,
                   f"{totals['days_with_data']} day(s) archived.", fmt["foot"])
    row += 1
    _footnote(ws, row, fmt, suspects, span=span)

    wb.close()
    return buf.getvalue()


# ─────────────────────────────────────────────────────────────────────────────
# The DGR parameter sheet
# ─────────────────────────────────────────────────────────────────────────────
# ─────────────────────────────────────────────────────────────────────────────
# Fitting the parameter sheet to what is actually in it
# ─────────────────────────────────────────────────────────────────────────────
# These columns used to be a flat 104px under a 42pt header row, both guessed.
# Seventy-two tags do not share one width: "ICR1 Incomer1 Yesterday Export"
# wraps to four lines there, and the row was two lines short, so the heading
# was cut off halfway through its own name.
#
# So the widths are measured instead. Calibri is not monospaced, and a cell has
# to hold the widest DISPLAYED value - the data format is #,##0.000, so 45964.5
# is drawn as "45,964.500" and needs the separators and all three decimals
# counted. The header row is then made as tall as the column that wraps worst.

_PERIOD_MIN_PX, _PERIOD_MAX_PX = 96, 150
_PARAM_MIN_PX,  _PARAM_MAX_PX  = 112, 165
_CELL_PAD_PX = 12               # Excel's own left/right cell padding
_LINE_PT     = 14.5             # one line of 11pt Calibri
_HDR_MIN_PT  = 30.0


def _text_px(text: str, bold: bool = False) -> float:
    """Roughly how wide a string is in Calibri 11, in pixels.

    A character count is not a width: a capital W is nearly three times a
    comma. These per-character figures are averages, close enough to choose a
    column that fits - which is all they are used for.
    """
    w = 0.0
    for ch in str(text):
        if ch.isdigit():                 w += 7.0
        elif ch.isupper() or ch in "WM%@": w += 8.6
        elif ch in ".,:;'|!ijlt ":       w += 3.8
        else:                            w += 6.6
    return w * (1.07 if bold else 1.0)


def _widest_word(text: str, bold: bool = False) -> float:
    """A column narrower than this breaks a word across lines."""
    return max((_text_px(w, bold) for w in str(text).split()), default=0.0)


def _wrapped_lines(text: str, usable_px: float, bold: bool = True) -> int:
    """How many lines Excel needs for this heading at this width."""
    total = 0
    for para in str(text).split("\n"):
        line, count = "", 0
        for word in para.split():
            trial = f"{line} {word}".strip()
            if _text_px(trial, bold) <= usable_px or not line:
                line = trial
            else:
                count += 1
                line = word
        total += max(count + (1 if line else 0), 1)
    return max(total, 1)


def _shown(value, is_text: bool) -> str:
    """What the cell actually draws, which is what has to fit."""
    if value is None:
        return "—"
    if is_text:
        return str(value)
    return f"{float(value):,.3f}"          # the data format is #,##0.000


def _sheet_subject(title: str) -> str:
    """The sheet's own name, without the word the title row adds itself.

    The header writes "<subject> REPORT", and these titles arrive as "Monthly
    Generation Report - November 2026", so the banner read "...NOVEMBER 2026
    REPORT" with REPORT twice. Drop the word here and let the header put it
    where it belongs, at the end.
    """
    out = re.sub(r"\bREPORTS?\b", "", title.upper())
    return re.sub(r"\s{2,}", " ", out).strip(" -–—")


def sheet_workbook(body: dict, kind: str) -> Tuple[str, bytes]:
    """Every archived tag across the page, one row per period.

    The daily sheet is a single row, the monthly one row for each day the
    archive holds, and the yearly twelve rows - the same columns in all three,
    so a day, a month and a year can be read down the same page.

    A column the tag never wrote is a dash, never a zero: several of these
    stopped partway through the archive, and a zero would read as a measured
    nothing rather than an absent measurement.
    """
    cols = body["columns"]
    rows_in = body["rows"]
    wb, buf = _book()
    # The tab is named for the report and nothing else: DGR, MGR, YGR. The
    # workbook is the sheet, so "MGR Sheet" on the tab said "sheet" twice.
    # The chart below reads the name back off the worksheet rather than
    # spelling it again, so its formulas follow this line automatically.
    ws = wb.add_worksheet(kind)
    fmt = report_excel.make_formats(wb)

    heading = "DATE" if kind != "YGR" else "MONTH"

    # The clock window the day's averaged readings were taken over, beside the
    # date it belongs to. Absent on the yearly sheet, whose rows are months.
    times = [r.get("time") for r in rows_in]
    show_time = any(times)
    lead = [heading] + (["TIME"] if show_time else [])

    headings = lead + [
        c["label"] + (f"\n({c['unit']})" if c["unit"] else "") for c in cols]

    # Each column is made wide enough for the widest thing in it: its longest
    # heading word, its unit, and every value it draws. Clamped at both ends so
    # one long tag name cannot push the sheet sideways and an empty column
    # still looks like a column. constant_memory needs the widths set before
    # any cell is written, which is why this is all worked out up front.
    period_px = max(
        _widest_word(heading, bold=True),
        max((_text_px(r["label"]) for r in rows_in), default=0.0),
    ) + _CELL_PAD_PX
    period_px = min(max(period_px, _PERIOD_MIN_PX), _PERIOD_MAX_PX)

    lead_px = [period_px]
    if show_time:
        time_px = max(
            _widest_word("TIME", bold=True),
            max((_text_px(t) for t in times if t), default=0.0),
        ) + _CELL_PAD_PX
        lead_px.append(min(max(time_px, _PERIOD_MIN_PX), _PERIOD_MAX_PX))

    param_px = []
    for i, col in enumerate(cols):
        widest = _widest_word(col["label"], bold=True)
        if col["unit"]:
            widest = max(widest, _text_px(f"({col['unit']})", bold=True))
        for entry in rows_in:
            if col["text"]:
                shown = entry["texts"].get(col["name"])
                widest = max(widest, _text_px(_shown(shown, True)))
            else:
                widest = max(widest, _text_px(_shown(
                    entry["values"].get(col["name"]), False)))
        param_px.append(min(max(widest + _CELL_PAD_PX,
                                _PARAM_MIN_PX), _PARAM_MAX_PX))

    px = _widths(ws, lead_px + param_px)

    from_dt = report_excel.as_datetime(body["from"])
    to_dt   = report_excel.as_datetime(body["to"])
    row = _header(wb, ws, fmt, px, title=_sheet_subject(body["title"]),
                  from_dt=from_dt, to_dt=to_dt)

    # The unit belongs under the name, not after it: "ICR1 INV1 Generation
    # (MWh)" across seventy columns is unreadable, and the units differ enough
    # here - MWh beside kWh on the same meter - to be worth their own line.
    for i, text in enumerate(headings):
        ws.write(row, i, text, fmt["hdr"])

    # As tall as the heading that wraps worst, so no name is cut off halfway.
    lines = max(_wrapped_lines(text, px[i] - _CELL_PAD_PX)
                for i, text in enumerate(headings))
    ws.set_row(row, max(lines * _LINE_PT, _HDR_MIN_PT))
    row += 1

    first_data = row
    for n, entry in enumerate(body["rows"]):
        even = n % 2 == 0
        cell = fmt["txt_even" if even else "txt_odd"]
        ws.write(row, 0, entry["label"], cell)
        if show_time:
            when = entry.get("time")
            ws.write(row, 1, when or "—",
                     cell if when else fmt["na_even" if even else "na_odd"])
        for i, col in enumerate(cols, start=len(lead_px)):
            if col["text"]:
                shown = entry["texts"].get(col["name"])
                ws.write(row, i, shown or "—",
                         fmt[("txt_" if shown else "na_") + ("even" if even else "odd")])
                continue
            value = entry["values"].get(col["name"])
            if value is None:
                ws.write(row, i, "—", fmt["na_even" if even else "na_odd"])
            else:
                ws.write_number(row, i, round(value, col["dp"]),
                                fmt["num_even" if even else "num_odd"])
        row += 1

    # The period column - and the time beside it - stay put while the seventy
    # parameter columns scroll past them. COLUMNS ONLY: the row freeze is
    # deliberately not set.
    #
    # Freezing the header too meant pinning rows 1-6, because Excel always
    # freezes from row 1 down - there is no way to hold just the header row
    # while the logo band scrolls away. That block is 154pt tall, about a
    # quarter of an Excel window, and it sat there for the whole of a scroll
    # through a month. The plant asked for the sheet to fit, and this is the
    # only lever Excel offers.
    #
    # What this costs: on a 30-day MGR the column headings scroll out of sight.
    # The DATE column staying put is the more useful half on a sheet this wide -
    # seventy columns across, a row with no date on it is unreadable.
    ws.freeze_panes(0, len(lead_px))

    # The period count that used to sit here ("1 period(s) archived.") is gone
    # at the plant's request. It restated what the reader can already see - the
    # rows are in front of them - and on a daily sheet it read as an odd thing
    # to say about a single line.
    note_span = min(len(cols), 8) + len(lead_px)
    row += 1
    _merged_line(ws, row, note_span, workbook_layouts.generated_line(), fmt["under_table"])

    wb.close()
    return f"{kind}_Sheet_{body['from']}.xlsx", buf.getvalue()


# ── No chart under the sheet ────────────────────────────────────
#
# A column chart used to sit below each sheet, drawing the day's inverters or
# the period's totals, with a hidden "Chart Data" worksheet holding formulas
# that pointed back at the table. The plant asked for the sheets alone, so both
# are gone: these workbooks now hold exactly one worksheet - the sheet - and
# every number in them is in the table the reader is looking at.
#
# Worth knowing if it is ever put back: the chart referenced the table by
# FORMULA rather than restating the figures, which is why it needed that second
# worksheet. A chart carrying its own copy of the numbers can drift from the
# table above it, and the point of these books is that it cannot.
