# app/services/workbook_layouts.py
"""
The Report Automation Excel export: ONE workbook, EXACTLY FOUR worksheets.

    Inverter | SMB | MFM | IDT

in that fixed order, always all four, whatever was selected. A worksheet the
report does not cover is kept and says so rather than being dropped, so the
workbook's shape never depends on the selection.

What fills them
---------------
The equipment type selected on the page fills its own worksheet from the chosen
identifiers, tags, date range, interval and aggregation.

With `include_all_types`, the other three are filled as well. Their identifiers
are the tables the live schema actually holds for that type and their tags are
those tables' own measurement columns, both read from the equipment registry at
request time - nothing is invented, and a type the schema does not have simply
stays empty.

The four types map onto disjoint sets of tables, so no record can appear on two
worksheets.

Deduplication
-------------
None happens here. Rows arrive through `ReportsRepository.get_report_data`, which
applies the approved (equipment, tag, second) rule inside the SQL, so the
worksheet, the CSV and the report table are the same records by construction.
`app/services/data_quality.py` measures what that removed; the counts travel in
the API response and in each worksheet's metadata block.
"""

import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from typing import Callable, Dict, List, Optional, Sequence

import xlsxwriter

from app import site
from app.database.session import SessionLocal
from app.repositories.reports_repository import EQUIPMENT_REGISTRY, ReportsRepository
from app.services import data_quality, intervals, report_excel, units

logger = logging.getLogger(__name__)

# The four worksheets, in the order they appear in the workbook.
SHEETS: tuple = ("Inverter", "SMB", "MFM", "IDT")

# Rows per worksheet. A worksheet is a merge of every selected device of its type,
# so the cap is on the sheet, not the device. Excel's own limit is 1,048,576; this
# is set well below it to bound memory and request time, and a sheet that hits it
# says so in its footer and in the API response instead of silently losing rows.
SHEET_ROW_BUDGET = 60_000
_FETCH_WORKERS   = 5

NOT_SELECTED = ("No data available — {type} was not part of this report. "
                "Tick “All four equipment types” to include it.")
NO_RECORDS   = ("No data available — {type} returned no records for "
                "{frm} to {to}.")


def _meta_block(group, equipment, req, interval_label, agg_label, generated_at):
    """The metadata rows at the top of EVERY worksheet, in this order.

    Two fields and no more. The equipment, the interval and the dates are all
    in the three header rows directly above, so repeating them here only made
    the reader scroll past the same facts twice; the plant is in the heading,
    and record counts and duplicate statistics travel in the API response
    instead of the sheet. Aggregation stays because nothing else shows it.

    The arguments the rows no longer use are still accepted, so every caller
    reads the same and the dropped fields are visible in one place.
    """
    return [
        ("Equipment Group", group),
        ("Aggregation",     agg_label),
    ]


def _header(subtitle: str, report_type: str, meta_fields, req, interval_label: str,
            title_subject: str = "") -> dict:
    """The header every worksheet is rendered from.

    `report_type` and `interval_label` drive the second header row ("SMB REPORT
    - 15 MINUTE") and the selected dates drive the third, so both follow what
    the client actually asked for rather than anything hard-coded. The shared
    renderer composes the text - no equipment type has a header of its own.
    """
    return {
        "subtitle": subtitle,
        "meta_fields": meta_fields,
        # The control room and equipment this worksheet holds - "ICR1 INV1" -
        # which the shared renderer turns into "ICR1 INV1 HOUR REPORT".
        "title_subject": title_subject,
        "report_type": report_type,
        "interval_label": interval_label,
        "from_dt": req.from_datetime,
        "to_dt": req.to_datetime,
    }


# The plant runs on Indian Standard Time and the client reads these reports
# there, so the generation stamp is IST whatever the server's own clock is set
# to - a fixed +05:30 offset, since India keeps no daylight saving.
IST = timezone(timedelta(hours=5, minutes=30))


def generated_line(when: Optional[datetime] = None) -> str:
    """"Generated Date & Time: 04/12/2026 10:30:45" - the export's own IST time."""
    moment = (when or datetime.now(timezone.utc)).astimezone(IST)
    return f"Generated Date & Time: {moment.strftime('%d/%m/%Y %H:%M:%S')}"


def _fmt_dt(dt) -> str:
    try:
        return dt.strftime("%d/%m/%Y %H:%M:%S")
    except AttributeError:
        return str(dt)


def _selection(req, include_all_types: bool) -> Dict[str, dict]:
    """What each of the four worksheets should carry.

    Returns {type: {"ids": [...], "tags": [...], "selected": bool}}. Identifiers
    and tags for a type the user did not pick come from the registry the schema
    built, never from a literal list.
    """
    chosen_type = (req.equipment_type or "").strip()
    chosen_ids  = [e for e in (req.equipment_ids or [req.equipment_id]) if e and str(e).strip()]

    out: Dict[str, dict] = {}
    for sheet in SHEETS:
        config = EQUIPMENT_REGISTRY.get(sheet) or {}
        tables = list(config.get("tables") or [])
        if sheet == chosen_type:
            # The user's own selection, exactly as sent — including tag order.
            ids  = [e for e in chosen_ids if e in tables] or chosen_ids
            tags = [t for t in (req.tags or [])]
            out[sheet] = {"ids": ids, "tags": tags, "selected": True}
        elif include_all_types and tables:
            out[sheet] = {"ids": tables, "tags": list(config.get("tags") or {}),
                          "selected": True}
        else:
            out[sheet] = {"ids": [], "tags": [], "selected": False}
    return out


def _fetch_one(equipment_type: str, table: str, tags: Sequence[str],
               from_dt: str, to_dt: str, interval: str, agg: str,
               page_size: int) -> dict:
    """One device's rows plus its duplicate statistics. Own session, read-only."""
    db = SessionLocal()
    try:
        # Only the tags this device's own table actually has. A type whose devices
        # differ (ICR1 has 17 combiner boxes per inverter, ICR2 has 13) would
        # otherwise ask one table for another's column.
        own = {t["column_name"] for t in ReportsRepository.get_tags(db, equipment_type, table)}
        use = [t for t in tags if t in own] or sorted(own)
        result = ReportsRepository.get_report_data(
            db=db, equipment_type=equipment_type, equipment_id=table, tags=use,
            from_datetime=from_dt, to_datetime=to_dt, interval=interval,
            agg_function=agg, page=1, page_size=page_size, compute_total=False,
        )
        quality = data_quality.for_equipment(db, table, use, from_dt, to_dt)
        return {"table": table, "result": result, "quality": quality, "error": None}
    except Exception as exc:                                       # noqa: BLE001
        logger.error("Four-sheet export: %s failed: %s", table, exc, exc_info=True)
        return {"table": table, "result": None, "quality": None, "error": str(exc)}
    finally:
        db.close()


def build(req, include_all_types: bool = False,
          progress: Optional[Callable[[int, str], None]] = None):
    """Build the workbook.

    Returns (bytes, filename, report) where `report` carries the per-sheet record
    counts, the data-quality summary and anything that went wrong — everything the
    API response and the frontend toast need.
    """
    t0 = time.perf_counter()
    from_dt = req.from_datetime.strftime("%Y-%m-%d %H:%M:%S")
    to_dt   = req.to_datetime.strftime("%Y-%m-%d %H:%M:%S")
    interval = req.interval.value if hasattr(req.interval, "value") else str(req.interval)
    agg      = req.agg_function.value if hasattr(req.agg_function, "value") else str(req.agg_function)
    interval_label = intervals.interval_label(req.interval)
    agg_label      = intervals.agg_label(req.interval, req.agg_function)
    generated_at   = datetime.now()

    selection = _selection(req, include_all_types)
    jobs = [(sheet, table) for sheet in SHEETS for table in selection[sheet]["ids"]]
    total_jobs = len(jobs)
    if progress:
        progress(2, f"Reading {total_jobs} equipment…")

    # A device's share of its sheet's budget. Floor of 500 so a 60-combiner sheet
    # still shows a usable slice of each box rather than a dozen rows.
    budget: Dict[str, int] = {}
    for sheet in SHEETS:
        n = max(len(selection[sheet]["ids"]), 1)
        budget[sheet] = max(SHEET_ROW_BUDGET // n, 500)

    fetched: Dict[str, dict] = {}
    done = 0
    if jobs:
        with ThreadPoolExecutor(max_workers=_FETCH_WORKERS) as pool:
            futures = {
                pool.submit(_fetch_one, sheet, table, selection[sheet]["tags"],
                            from_dt, to_dt, interval, agg, budget[sheet]): (sheet, table)
                for sheet, table in jobs
            }
            for fut in as_completed(futures):
                sheet, table = futures[fut]
                fetched[f"{sheet}|{table}"] = fut.result()
                done += 1
                if progress:
                    progress(2 + int(done / total_jobs * 70), f"Read {done}/{total_jobs} equipment")

    # ── Assemble and write ────────────────────────────────────────────────────
    import io
    buf = io.BytesIO()
    wb = xlsxwriter.Workbook(buf, {"constant_memory": True, "in_memory": True})
    fmt = report_excel.make_formats(wb)
    used: set = set()

    report = {
        "sheets": [], "errors": [], "truncated": [],
        "include_all_types": bool(include_all_types),
        "generated_at": generated_at.isoformat(timespec="seconds"),
    }
    all_quality: List[dict] = []

    for idx, sheet in enumerate(SHEETS):
        sel = selection[sheet]
        rows: List[dict] = []
        columns: List[str] = ["timestamp", "_equipment"]
        qualities: List[dict] = []
        truncated = False

        for table in sel["ids"]:
            got = fetched.get(f"{sheet}|{table}") or {}
            if got.get("error"):
                report["errors"].append({"sheet": sheet, "equipment": table,
                                         "error": got["error"]})
                continue
            result = got.get("result") or {}
            if got.get("quality"):
                qualities.append(got["quality"])
            for col in result.get("columns", []):
                if col != "timestamp" and col not in columns:
                    columns.append(col)
            for row in result.get("rows", []):
                if len(rows) >= SHEET_ROW_BUDGET:
                    truncated = True
                    break
                # NULL stays NULL: a missing reading must not become 0. The sheet
                # renderer writes an em dash for None.
                rows.append({"_equipment": table, **row})
            if truncated:
                break

        if truncated:
            report["truncated"].append(sheet)

        all_quality.extend(qualities)
        q = data_quality.combine(qualities) if qualities else None

        meta_fields = _meta_block(
            sheet, ", ".join(sel["ids"]) if sel["ids"] else "Not selected",
            req, interval_label, agg_label, generated_at)

        header = _header(f"{sheet} — Data Report", sheet, meta_fields, req, interval_label)
        if not sel["selected"]:
            message = NOT_SELECTED.format(type=sheet)
        else:
            message = NO_RECORDS.format(type=sheet, frm=_fmt_dt(req.from_datetime),
                                        to=_fmt_dt(req.to_datetime))

        report_excel.write_report_sheet(
            wb, fmt, report_excel.safe_sheet_name(sheet, used), header,
            columns, rows, units.header_of, nodata_message=message,
        )
        report["sheets"].append({
            "name": sheet, "selected": sel["selected"],
            "equipment": list(sel["ids"]), "records": len(rows),
            "columns": [c for c in columns if c != "timestamp"],
            "truncated": truncated, "quality": q,
        })
        if progress:
            progress(74 + int((idx + 1) / len(SHEETS) * 24),
                     f"Wrote {sheet} ({len(rows):,} records)")

    wb.close()
    data = buf.getvalue()

    report["quality"] = data_quality.combine(all_quality) if all_quality else None
    report["row_budget_per_sheet"] = SHEET_ROW_BUDGET
    filename = f"Meenakshi_Report_{generated_at.strftime('%Y-%m-%d_%H-%M-%S')}.xlsx"

    logger.info(
        "Four-sheet workbook | %s | sheets=%s | rows=%s | %d bytes | %.0f ms",
        "all four types" if include_all_types else req.equipment_type,
        {s["name"]: s["records"] for s in report["sheets"]},
        sum(s["records"] for s in report["sheets"]), len(data),
        (time.perf_counter() - t0) * 1000,
    )
    if progress:
        progress(100, "Workbook ready.")
    return data, filename, report


# ── The SMB report: one workbook per inverter, one worksheet per box ─────────
#
# Four workbooks, not one:
#
#     Meenakshi_ICR1_INV1_SMB_Report_<stamp>.xlsx   SMB1 … SMB17
#     Meenakshi_ICR1_INV2_SMB_Report_<stamp>.xlsx   SMB1 … SMB17
#     Meenakshi_ICR2_INV1_SMB_Report_<stamp>.xlsx   SMB1 … SMB13
#     Meenakshi_ICR2_INV2_SMB_Report_<stamp>.xlsx   SMB1 … SMB13
#
# A tab is named for its box alone - SMB1, SMB17 - because the workbook's own
# name says which inverter those boxes hang off. All four inverters have an
# SMB1 and they are four different tables, so each sheet still carries its
# box's full identifier in the Equipment column: the tab says which box, the
# column says which table it was read from.
#
# How many boxes an inverter has is read from the schema, never assumed, and a
# box the user did not select simply has no sheet. An inverter with nothing
# selected produces no workbook rather than an empty one, and is named in
# `skipped_groups` so the caller can say which.
#
# A LAYOUT, not an implementation: rows come from `_fetch_one`, the sheet from
# `report_excel`, the columns from `units`, the duplicate counts from
# `data_quality`, exactly as every other report here.
#
# One worksheet is one table, so no row can reach the wrong sheet: two
# inverters' boxes cannot mix, and nor can two boxes of one inverter.

SMB_NOT_SELECTED = "No data available \u2014 no {sheet} combiner box was selected."
SMB_NO_RECORDS   = ("No data available \u2014 {sheet} returned no records for "
                    "{frm} to {to}.")

# One worksheet is now one box: a day at one-minute cadence is 1,440 rows, so
# this covers a range of years. Excel's own limit is 1,048,576.
SMB_SHEET_ROW_BUDGET = 200_000


def build_smbs(req, progress: Optional[Callable[[int, str], None]] = None):
    """One WORKBOOK per inverter, one WORKSHEET per combiner box.

    Returns a LIST of (bytes, filename, report) - four workbooks when the whole
    plant is selected, 17 / 17 / 13 / 13 worksheets. See the section comment
    above for the shape and why the tabs are named as they are.
    """
    import io

    t0 = time.perf_counter()
    from_dt  = req.from_datetime.strftime("%Y-%m-%d %H:%M:%S")
    to_dt    = req.to_datetime.strftime("%Y-%m-%d %H:%M:%S")
    interval = req.interval.value if hasattr(req.interval, "value") else str(req.interval)
    agg      = req.agg_function.value if hasattr(req.agg_function, "value") else str(req.agg_function)
    interval_label = intervals.interval_label(req.interval)
    agg_label      = intervals.agg_label(req.interval, req.agg_function)
    generated_at   = datetime.now()
    stamp          = generated_at.strftime("%Y-%m-%d_%H-%M-%S")
    # One stamp for the whole export, so all sixty sheets agree on when it ran.
    generated_stamp = generated_line()

    registry = EQUIPMENT_REGISTRY.get("SMB") or {}
    known    = set(registry.get("tables") or [])

    asked    = [e for e in (req.equipment_ids or [req.equipment_id]) if e and str(e).strip()]
    selected = [e for e in asked if e in known]
    unknown  = [e for e in asked if e not in known]
    if not selected and not unknown:
        selected = sorted(known, key=site._natural)

    # Each box against the inverter it hangs off, read from its own table name.
    per_group: Dict[str, List[str]] = {name: [] for name, _ in site.SMB_GROUPS}
    for table in sorted(selected, key=site._natural):
        group = site.smb_group_name(table)
        if group in per_group:
            per_group[group].append(table)

    if progress:
        progress(2, f"Reading {len(selected)} combiner box(es)…")

    fetched: Dict[str, dict] = {}
    if selected:
        with ThreadPoolExecutor(max_workers=_FETCH_WORKERS) as pool:
            futures = {
                pool.submit(_fetch_one, "SMB", table, list(req.tags or []),
                            from_dt, to_dt, interval, agg, SMB_SHEET_ROW_BUDGET): table
                for table in selected
            }
            done = 0
            for fut in as_completed(futures):
                table = futures[fut]
                fetched[table] = fut.result()
                done += 1
                if progress:
                    progress(2 + int(done / len(selected) * 70), f"Read {done}/{len(selected)}")

    registry_tags = list(registry.get("tags") or {})
    skipped = [name for name, _ in site.SMB_GROUPS if not per_group.get(name)]
    groups  = [(name, inv) for name, inv in site.SMB_GROUPS if per_group.get(name)]
    built: List[tuple] = []

    for gi, (group_name, inverter) in enumerate(groups):
        buf = io.BytesIO()
        wb  = xlsxwriter.Workbook(buf, {"constant_memory": True, "in_memory": True})
        fmt = report_excel.make_formats(wb)
        used: set = set()
        report = {
            "layout": "smb", "group": group_name, "inverter": inverter,
            "generated_line": generated_stamp,
            "sheets": [], "errors": [], "truncated": [],
            "unknown_equipment": unknown, "skipped_groups": skipped,
            "generated_at": generated_at.isoformat(timespec="seconds"),
            "row_budget_per_sheet": SMB_SHEET_ROW_BUDGET,
        }
        if unknown:
            report["errors"].append({
                "sheet": "", "equipment": ", ".join(unknown),
                "error": ("Not one of this plant's combiner box tables; left out of the "
                          "workbook rather than mapped onto another box."),
            })
        qualities: List[dict] = []

        for table in per_group[group_name]:
            sheet_name = site.smb_box_name(table)      # ICR1_INVERTER1_SMB7 -> SMB7
            got = fetched.get(table) or {}
            if got.get("error"):
                report["errors"].append({"sheet": sheet_name, "equipment": table,
                                         "error": got["error"]})
            result = got.get("result") or {}
            if got.get("quality"):
                qualities.append(got["quality"])

            # Timestamp first, then the measurements. No Equipment column: a
            # worksheet IS one box, so repeating its name on all 1,440 rows said
            # nothing the tab and the metadata do not already say.
            columns = ["timestamp"]
            for col in result.get("columns", []):
                if col != "timestamp" and col not in columns:
                    columns.append(col)
            if len(columns) == 1:
                columns += [t for t in (req.tags or []) if t in registry_tags]

            # Only this box's rows. NULL stays NULL - a missing reading must not
            # become 0.
            source = result.get("rows", [])
            rows = list(source[:SMB_SHEET_ROW_BUDGET])
            truncated = len(source) > SMB_SHEET_ROW_BUDGET
            if truncated:
                report["truncated"].append(sheet_name)

            report_excel.write_report_sheet(
                wb, fmt, report_excel.safe_sheet_name(sheet_name, used),
                _header(f"{table} — Combiner Box Data Report", "SMB",
                        # No metadata block: the title row names the room, the
                        # inverter group and the box itself.
                        [], req, interval_label,
                        title_subject=f"{group_name.replace('_', ' ')} {sheet_name}"),
                columns, rows, units.header_of,
                nodata_message=SMB_NO_RECORDS.format(
                    sheet=table, frm=_fmt_dt(req.from_datetime),
                    to=_fmt_dt(req.to_datetime)),
                under_table=generated_stamp,
            )
            report["sheets"].append({
                "name": sheet_name, "equipment": table, "selected": True,
                "boxes": [table], "box_count": 1,
                "records": len(rows), "truncated": truncated,
                "columns": [c for c in columns if c != "timestamp"],
                "quality": got.get("quality"),
            })

        wb.close()
        data = buf.getvalue()
        report["quality"] = data_quality.combine(qualities) if qualities else None
        filename = f"Meenakshi_{group_name}_SMB_Report_{stamp}.xlsx"
        built.append((data, filename, report))

        logger.info("SMB workbook %s | %d sheet(s) | rows=%d | %d bytes",
                    group_name, len(report["sheets"]),
                    sum(x["records"] for x in report["sheets"]), len(data))
        if progress:
            progress(74 + int((gi + 1) / max(len(groups), 1) * 24),
                     f"Wrote {group_name} ({len(report['sheets'])} sheets)")

    if not built:
        # Nothing selected at all: one workbook saying so, rather than no file
        # and no explanation of why.
        buf = io.BytesIO()
        wb  = xlsxwriter.Workbook(buf, {"constant_memory": True, "in_memory": True})
        fmt = report_excel.make_formats(wb)
        report_excel.write_report_sheet(
            wb, fmt, "SMB",
            _header("Combiner Box Data Report", "SMB", [], req, interval_label),
            ["timestamp"], [], units.header_of,
            nodata_message=SMB_NOT_SELECTED.format(sheet="SMB"),
            under_table=generated_stamp,
        )
        wb.close()
        built.append((buf.getvalue(), f"Meenakshi_SMB_Report_{stamp}.xlsx", {
            "layout": "smb", "group": "", "sheets": [], "errors": [], "truncated": [],
            "unknown_equipment": unknown, "skipped_groups": skipped, "quality": None,
            "row_budget_per_sheet": SMB_SHEET_ROW_BUDGET,
            "generated_at": generated_at.isoformat(timespec="seconds"),
        }))

    logger.info("SMB export | %d workbook(s) | boxes=%d | %.0f ms",
                len(built), len(selected), (time.perf_counter() - t0) * 1000)
    if progress:
        progress(100, "Workbooks ready.")
    return built


# ── The Inverter report: one worksheet per inverter ──────────────────────────
#
# A different layout from `build` above, and deliberately so. `build` puts one
# worksheet per equipment CATEGORY; the Inverter report puts one worksheet per
# INVERTER, named as the plant's own paperwork names them:
#
#     ICR1_Inverter_1 | ICR1_Inverter_2 | ICR2_Inverter_1 | ICR2_Inverter_2
#
# Always all four, in that order, whatever was selected. An inverter the report
# does not cover keeps its worksheet and says why it is empty.
#
# It is a second LAYOUT, not a second implementation: the rows still come from
# `_fetch_one` below, the sheet is still rendered by `report_excel`, the units
# still come from `units.py` and the duplicate statistics still from
# `data_quality.py`. Nothing about reading or deduplicating the data is repeated
# here.

INVERTER_NOT_SELECTED = ("No data available — {sheet} was not selected for this "
                         "report.")
INVERTER_NO_RECORDS   = ("No data available — {sheet} returned no records for "
                         "{frm} to {to}.")


def build_inverters(req, progress: Optional[Callable[[int, str], None]] = None):
    """The inverter workbooks. Returns [(bytes, filename, report)].

    ONE WORKBOOK PER CONTROL ROOM, so a worksheet tab is named for the inverter
    alone - Inverter_1, Inverter_2 - without ICR1's and ICR2's sheets colliding,
    and neither file can hold the other room's data. A room with none of its
    inverters selected is not written at all; it is listed in `skipped_rooms`.
    """
    asked = {e for e in (req.equipment_ids or [req.equipment_id]) if e and str(e).strip()}
    rooms = [room for room, pairs in site.INVERTER_ROOMS
             if any(tbl in asked for _, tbl in pairs)]
    skipped = [room for room, _ in site.INVERTER_ROOMS if room not in rooms]
    if not rooms:
        # Nothing recognisable was selected. One workbook still goes out, so the
        # reader sees which identifiers were rejected rather than no file at all.
        return [_build_inverter_workbook(req, None, [], progress=progress)]

    # One stamp for the whole export, so both files say when the export ran.
    stamp = generated_line()
    out, n = [], len(rooms)
    for i, room in enumerate(rooms):
        def step(pct: int, msg: str, i=i, room=room) -> None:
            if progress:
                progress(int((i + pct / 100) / n * 100), f"{room}: {msg}")
        out.append(_build_inverter_workbook(
            req, room, skipped, generated_stamp=stamp, progress=step))
    return out


def _build_inverter_workbook(req, room: Optional[str], skipped_rooms,
                             generated_stamp: Optional[str] = None,
                             progress: Optional[Callable[[int, str], None]] = None):
    """One control room's inverter workbook. Returns (bytes, filename, report)."""
    import io

    t0 = time.perf_counter()
    from_dt  = req.from_datetime.strftime("%Y-%m-%d %H:%M:%S")
    to_dt    = req.to_datetime.strftime("%Y-%m-%d %H:%M:%S")
    interval = req.interval.value if hasattr(req.interval, "value") else str(req.interval)
    agg      = req.agg_function.value if hasattr(req.agg_function, "value") else str(req.agg_function)
    interval_label = intervals.interval_label(req.interval)
    agg_label      = intervals.agg_label(req.interval, req.agg_function)
    generated_at   = datetime.now()

    # This room's inverters, under their own short names. With no room (nothing
    # recognisable selected) every inverter is listed, so the rejected
    # identifiers are reported against the full set.
    sheets   = (dict(site.INVERTER_ROOMS).get(room) if room
                else [(n.partition("_")[2] or n, t) for n, t in site.INVERTER_SHEETS])
    known    = {tbl for _, tbl in site.INVERTER_SHEETS}
    # Only the identifiers the user actually chose, and only ones that are real
    # inverter tables — an unknown identifier is reported, never silently mapped
    # onto some other device.
    asked    = [e for e in (req.equipment_ids or [req.equipment_id]) if e and str(e).strip()]
    mine     = {tbl for _, tbl in sheets}
    selected = [e for e in asked if e in mine]
    unknown  = [e for e in asked if e not in known]

    if progress:
        progress(2, f"Reading {len(selected)} inverter(s)…")

    fetched: Dict[str, dict] = {}
    if selected:
        with ThreadPoolExecutor(max_workers=min(_FETCH_WORKERS, len(selected))) as pool:
            futures = {
                pool.submit(_fetch_one, "Inverter", table, list(req.tags or []),
                            from_dt, to_dt, interval, agg, SHEET_ROW_BUDGET): table
                for table in selected
            }
            done = 0
            for fut in as_completed(futures):
                table = futures[fut]
                fetched[table] = fut.result()
                done += 1
                if progress:
                    progress(2 + int(done / len(selected) * 70), f"Read {done}/{len(selected)}")

    buf = io.BytesIO()
    wb  = xlsxwriter.Workbook(buf, {"constant_memory": True, "in_memory": True})
    fmt = report_excel.make_formats(wb)
    used: set = set()

    # Each worksheet closes with the export's own IST time; the stamp is shared
    # across a two-room export so both files agree.
    under_table = generated_stamp or generated_line()

    report = {
        "layout": "inverter",
        "sheets": [], "errors": [], "truncated": [],
        "unknown_equipment": unknown,
        "room": room or "", "group": room or "",
        "skipped_rooms": list(skipped_rooms or []),
        "generated_line": under_table,
        "generated_at": generated_at.isoformat(timespec="seconds"),
    }
    if unknown:
        report["errors"].append({
            "sheet": "", "equipment": ", ".join(unknown),
            "error": ("Not one of this plant's four inverter tables; left out of "
                      "the workbook rather than mapped onto another device."),
        })

    all_quality: List[dict] = []

    for idx, (sheet_name, table) in enumerate(sheets):
        is_selected = table in selected
        got     = fetched.get(table) or {}
        result  = got.get("result") or {}
        quality = got.get("quality")
        rows    = list(result.get("rows", []))
        truncated = False
        if len(rows) > SHEET_ROW_BUDGET:
            rows = rows[:SHEET_ROW_BUDGET]
            truncated = True
            report["truncated"].append(sheet_name)

        if got.get("error"):
            report["errors"].append({"sheet": sheet_name, "equipment": table,
                                     "error": got["error"]})

        # One worksheet, one inverter — so the equipment is named in the metadata
        # and does not need a column of its own.
        #
        # A worksheet with no rows still carries the header row for the tags that
        # were asked for, rather than a lone Timestamp column: the reader can then
        # see what the report covered. The tags are narrowed to columns this
        # inverter's table actually has, from the registry the schema built, so no
        # column is shown that does not exist.
        columns = [c for c in (result.get("columns") or [])]
        if not columns:
            real = set((EQUIPMENT_REGISTRY.get("Inverter") or {}).get("tags") or {})
            columns = ["timestamp"] + [t for t in (req.tags or []) if t in real]
        if quality:
            all_quality.append(quality)

        # The worksheet's metadata block: these three fields and nothing else.
        #
        # Equipment is the CONTROL ROOM alone - "ICR1", never "ICR1_INVERTER1" -
        # because which inverter it is, is the tab's job. The plant, the interval
        # and the dates are in the three header rows above. Record counts and the
        # duplicate statistics travel in the API response (`quality`, per sheet
        # and in total), which is what the frontend reports and what the stored
        # report index records; they are never written here.
        #
        # `report_excel.write_report_sheet` derives the header row from the length
        # of this list, so shortening it moves the table up rather than leaving a
        # gap.
        # No metadata block at all: the room, the equipment and the interval
        # are in the title row, and the dates in the row below it, so the three
        # rows that used to sit here only repeated what the header already said.
        meta_fields: List[tuple] = []

        message = (INVERTER_NO_RECORDS if is_selected else INVERTER_NOT_SELECTED).format(
            sheet=sheet_name, frm=_fmt_dt(req.from_datetime), to=_fmt_dt(req.to_datetime))

        report_excel.write_report_sheet(
            wb, fmt, report_excel.safe_sheet_name(sheet_name, used),
            _header(f"{sheet_name} — Inverter Data Report", "Inverter",
                    meta_fields, req, interval_label, title_subject=sheet_name),
            columns, rows, units.header_of, nodata_message=message,
            under_table=under_table,
        )
        report["sheets"].append({
            "name": sheet_name, "equipment": table, "selected": is_selected,
            "records": len(rows), "truncated": truncated,
            "columns": [c for c in columns if c != "timestamp"],
            "quality": quality,
        })
        if progress:
            progress(74 + int((idx + 1) / max(len(sheets), 1) * 24),
                     f"Wrote {sheet_name} ({len(rows):,} records)")

    wb.close()
    data = buf.getvalue()

    report["quality"] = data_quality.combine(all_quality) if all_quality else None
    report["row_budget_per_sheet"] = SHEET_ROW_BUDGET
    # A per-room export writes both files in the same second, so the room goes
    # in the name - and it tells the reader which ICR the workbook holds.
    room_part = f"_{_safe_name(room)}" if room else ""
    filename = (f"Meenakshi_Inverter{room_part}_Report_"
                f"{generated_at.strftime('%Y-%m-%d_%H-%M-%S')}.xlsx")

    logger.info("Inverter workbook | sheets=%s | %d bytes | %.0f ms",
                {s["name"]: s["records"] for s in report["sheets"]},
                len(data), (time.perf_counter() - t0) * 1000)
    if progress:
        progress(100, "Workbook ready.")
    return data, filename, report


def _safe_name(value: str) -> str:
    """A filename-safe fragment of an equipment type."""
    return re.sub(r"[^A-Za-z0-9]+", "_", str(value or "")).strip("_") or "Report"


BAY_NOT_SELECTED = "No data available — {sheet} was not selected for this report."
BAY_NO_RECORDS   = ("No data available — {sheet} returned no records for "
                    "{frm} to {to}.")


def _rooms_asked(req, eq_type: str):
    """(rooms, unknown) for this request.

    An identifier that is a bay TABLE rather than a room is mapped back to the
    room that owns it, so a saved report naming a meter directly still produces
    that meter's bay. Nothing selected means the whole plant.
    """
    asked = [e for e in (req.equipment_ids or [req.equipment_id]) if e and str(e).strip()]
    rooms, unknown = [], []
    for ident in asked:
        room = (str(ident).upper() if site.is_group(eq_type, ident)
                else site.room_of(eq_type, str(ident)))
        if room is None:
            unknown.append(ident)
        elif room not in rooms:
            rooms.append(room)
    if not rooms and not unknown:
        rooms = site.groups_for(eq_type)
    return rooms, unknown


def build_bays(req, progress: Optional[Callable[[int, str], None]] = None):
    """The workbooks for a bay report. Returns [(bytes, filename, report)].

    MFM gets ONE WORKBOOK PER CONTROL ROOM, so a worksheet tab can be named for
    its equipment alone - ACDB, INC1_MFM, ICOG_VCB - without ICR1's and ICR2's
    sheets colliding or reading as one undifferentiated set. Two rooms selected
    therefore give two files, and neither can hold the other's data.

    Every other bay type (IDT) keeps its single workbook, unchanged.
    """
    eq_type = (req.equipment_type or "").strip()
    rooms, unknown = _rooms_asked(req, eq_type)
    if eq_type != "MFM" or len(rooms) < 2:
        return [_build_bay_workbook(req, eq_type, rooms, unknown, progress=progress)]

    # One stamp for the whole export, so both files say when the export ran
    # rather than when each workbook happened to finish.
    stamp = generated_line()
    out, n = [], len(rooms)
    for i, room in enumerate(rooms):
        def step(pct: int, msg: str, i=i, room=room) -> None:
            if progress:
                progress(int((i + pct / 100) / n * 100), f"{room}: {msg}")
        out.append(_build_bay_workbook(
            req, eq_type, [room], unknown if i == 0 else [],
            generated_stamp=stamp, progress=step))
    return out


def _build_bay_workbook(req, eq_type: str, rooms, unknown,
                        generated_stamp: Optional[str] = None,
                        progress: Optional[Callable[[int, str], None]] = None):
    """One workbook for the given rooms. Returns (bytes, filename, report)."""
    import io

    t0 = time.perf_counter()
    from_dt  = req.from_datetime.strftime("%Y-%m-%d %H:%M:%S")
    to_dt    = req.to_datetime.strftime("%Y-%m-%d %H:%M:%S")
    interval = req.interval.value if hasattr(req.interval, "value") else str(req.interval)
    agg      = req.agg_function.value if hasattr(req.agg_function, "value") else str(req.agg_function)
    interval_label = intervals.interval_label(req.interval)
    agg_label      = intervals.agg_label(req.interval, req.agg_function)
    generated_at   = datetime.now()

    # Only MFM splits into one workbook per room; IDT keeps its single file,
    # where ICR1_IDT and ICR2_IDT are already separate worksheets. Everything
    # else below - the metadata, the dropped Equipment column, the stamp - is
    # the same for every bay type.
    is_mfm       = eq_type == "MFM"
    # Each worksheet closes with the export's own IST time; the stamp is shared
    # across a two-room export so both files agree.
    under_table  = generated_stamp or generated_line()

    all_sheets = site.bay_sheets(eq_type, rooms)
    selected   = [t for _, t in all_sheets]
    # Which room each worksheet belongs to — the Equipment row names the room,
    # not the table, so the sheet reads "ICR1" rather than "ICR1_OG_VCB". Which
    # equipment it is, is the tab's job.
    sheet_room = {table: site.room_of(eq_type, table) for _, table in all_sheets}

    # Each table's OWN columns, so an empty sheet's header shows what that
    # equipment measures rather than a shared union — a relay has six contacts,
    # a meter thirty-two channels. Read from the warm schema cache, so this is a
    # dictionary lookup, not a query.
    own_columns: Dict[str, set] = {}
    _db = SessionLocal()
    try:
        from app.services import schema_cache
        for _, table in all_sheets:
            own_columns[table] = set(schema_cache.get_data_columns(_db, table) or {})
    except Exception as exc:                                      # noqa: BLE001
        logger.warning("%s column lookup failed: %s", eq_type, exc)
    finally:
        _db.close()

    if progress:
        progress(2, f"Reading {len(selected)} item(s) across {len(rooms)} control room(s)…")

    fetched: Dict[str, dict] = {}
    if selected:
        with ThreadPoolExecutor(max_workers=min(_FETCH_WORKERS, len(selected))) as pool:
            # Each item is read with its OWN columns: the bay's tables measure
            # different things, so a shared tag list would ask a relay for a
            # meter's channels. `_fetch_one` falls back to the table's full set
            # when the request's tags do not apply, which is what [] means here.
            futures = {
                pool.submit(_fetch_one, eq_type, table, [],
                            from_dt, to_dt, interval, agg, SHEET_ROW_BUDGET): table
                for table in selected
            }
            done = 0
            for fut in as_completed(futures):
                table = futures[fut]
                fetched[table] = fut.result()
                done += 1
                if progress:
                    progress(2 + int(done / len(selected) * 70), f"Read {done}/{len(selected)}")

    buf = io.BytesIO()
    wb  = xlsxwriter.Workbook(buf, {"constant_memory": True, "in_memory": True})
    fmt = report_excel.make_formats(wb)
    used: set = set()

    report = {
        "layout": eq_type.lower(),
        "sheets": [], "errors": [], "truncated": [],
        "unknown_equipment": unknown,
        "generated_at": generated_at.isoformat(timespec="seconds"),
    }
    if unknown:
        report["errors"].append({
            "sheet": "", "equipment": ", ".join(unknown),
            "error": (f"Not one of this plant's control rooms or {eq_type} tables; "
                      f"left out of the workbook rather than mapped onto another."),
        })

    all_quality: List[dict] = []

    for idx, (sheet_name, table) in enumerate(all_sheets):
        is_selected = True            # every sheet in a selected bay is covered
        got     = fetched.get(table) or {}
        result  = got.get("result") or {}
        quality = got.get("quality")
        rows    = list(result.get("rows", []))
        truncated = False
        if len(rows) > SHEET_ROW_BUDGET:
            rows = rows[:SHEET_ROW_BUDGET]
            truncated = True
            report["truncated"].append(sheet_name)

        if got.get("error"):
            report["errors"].append({"sheet": sheet_name, "equipment": table,
                                     "error": got["error"]})

        # No Equipment column: the tab names the equipment and the metadata
        # block names its control room, so repeating the identifier on every
        # one of 866 rows told the reader nothing new. Timestamp leads.
        columns = ["timestamp"]
        for col in (result.get("columns") or []):
            if col != "timestamp" and col not in columns:
                columns.append(col)
        if len(columns) == 1:
            # This equipment's own columns, in schema order. No tag selection is
            # offered for a bay report, so a sheet with no rows still shows
            # everything that equipment measures.
            columns += list(own_columns.get(table) or ())

        if quality:
            all_quality.append(quality)

        # No metadata block: the title row below carries the room and the
        # equipment, so repeating them here said nothing new.
        meta_fields: List[tuple] = []
        # "ICR1 ACDB", "ICR2 IDT" - the room, then this sheet's own equipment
        # with any room prefix taken off, so the title never reads "ICR1
        # ICR1_IDT".
        room_here = sheet_room.get(table) or ""
        short = sheet_name[len(room_here) + 1:] if (
            room_here and sheet_name.startswith(room_here + "_")) else sheet_name
        subject = f"{room_here} {short}".strip()

        message = (BAY_NO_RECORDS if is_selected else BAY_NOT_SELECTED).format(
            sheet=sheet_name, frm=_fmt_dt(req.from_datetime), to=_fmt_dt(req.to_datetime))

        report_excel.write_report_sheet(
            wb, fmt, report_excel.safe_sheet_name(sheet_name, used),
            _header(f"{sheet_name} — {eq_type} Data Report", eq_type,
                    meta_fields, req, interval_label, title_subject=subject),
            columns, rows, units.header_of, nodata_message=message,
            under_table=under_table,
        )
        report["sheets"].append({
            "name": sheet_name, "equipment": table, "selected": is_selected,
            "records": len(rows), "truncated": truncated,
            "columns": [c for c in columns if c != "timestamp"],
            "quality": quality,
        })
        if progress:
            progress(74 + int((idx + 1) / max(len(all_sheets), 1) * 24),
                     f"Wrote {sheet_name} ({len(rows):,} records)")

    wb.close()
    data = buf.getvalue()

    report["quality"] = data_quality.combine(all_quality) if all_quality else None
    report["row_budget_per_sheet"] = SHEET_ROW_BUDGET
    # A per-room MFM export writes more than one file in the same second, so
    # the room goes in the name - and it tells the reader which ICR it holds.
    room_part = f"_{_safe_name(rooms[0])}" if is_mfm and len(rooms) == 1 else ""
    filename = (f"Meenakshi_{_safe_name(eq_type)}{room_part}_Report_"
                f"{generated_at.strftime('%Y-%m-%d_%H-%M-%S')}.xlsx")

    report["rooms"] = rooms
    report["group"] = rooms[0] if is_mfm and len(rooms) == 1 else ""
    logger.info("%s workbook | rooms=%s | sheets=%d | filled=%d | rows=%d | %d bytes | %.0f ms",
                eq_type, rooms, len(report["sheets"]),
                sum(1 for s in report["sheets"] if s["records"]),
                sum(s["records"] for s in report["sheets"]),
                len(data), (time.perf_counter() - t0) * 1000)
    if progress:
        progress(100, "Workbook ready.")
    return data, filename, report
