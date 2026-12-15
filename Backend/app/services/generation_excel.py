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
    """The stamp the other reports close with, in IST and DD-MM-YYYY."""
    row += 1
    ws.write(row, 0, workbook_layouts.generated_line(), fmt["under_table"])
    return row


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
    ws.write(row, label_col + 1,
             "—" if total is None else f"{total:,.3f}", fmt["section"])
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
    for c, inv in enumerate(invs, start=1):
        v = totals["inverters"].get(inv)
        ws.write(row, c, "—" if v is None else f"{v:,.3f}", fmt["section"])
    ws.write(row, len(invs) + 1,
             "—" if totals["total_mwh"] is None else f"{totals['total_mwh']:,.3f}",
             fmt["section"])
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
_PERIOD_PX = 150        # the first column: a date, or a month and year
_PARAM_PX  = 104        # wide enough for "90,540.75" under a two-line heading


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
    wb, buf = _book()
    ws = wb.add_worksheet(f"{kind} Sheet")
    fmt = report_excel.make_formats(wb)
    px = _widths(ws, [_PERIOD_PX] + [_PARAM_PX] * len(cols))

    from_dt = report_excel.as_datetime(body["from"])
    to_dt   = report_excel.as_datetime(body["to"])
    row = _header(wb, ws, fmt, px, title=body["title"].upper(),
                  from_dt=from_dt, to_dt=to_dt)

    # The unit belongs under the name, not after it: "ICR1 INV1 Generation
    # (MWh)" across seventy columns is unreadable, and the units differ enough
    # here - MWh beside kWh on the same meter - to be worth their own line.
    heading = "DATE" if kind != "YGR" else "MONTH"
    ws.write(row, 0, heading, fmt["hdr"])
    for i, col in enumerate(cols, start=1):
        ws.write(row, i,
                 col["label"] + (f"\n({col['unit']})" if col["unit"] else ""),
                 fmt["hdr"])
    ws.set_row(row, 42)
    row += 1

    first_data = row
    for n, entry in enumerate(body["rows"]):
        even = n % 2 == 0
        ws.write(row, 0, entry["label"], fmt["txt_even" if even else "txt_odd"])
        for i, col in enumerate(cols, start=1):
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

    # The period column stays put while the parameters scroll past it.
    ws.freeze_panes(first_data, 1)

    row += 1
    ws.merge_range(row, 0, row, min(len(cols), 8),
                   f"{body['archived']} period(s) archived.", fmt["foot"])
    ws.set_row(row, 16)
    row += 2
    ws.write(row, 0, workbook_layouts.generated_line(), fmt["under_table"])

    wb.close()
    return f"{kind}_Sheet_{body['from']}.xlsx", buf.getvalue()
