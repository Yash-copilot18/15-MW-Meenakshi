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
from datetime import datetime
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

    Seven fields and no more. The plant is already named in the title at A1, so
    Plant and Location would repeat it; record counts and duplicate statistics
    are not part of the report an engineer reads and travel in the API response
    instead. Every layout calls this, so the four report types cannot drift
    apart - they had, with the inverter sheets on seven fields and the rest on
    nine or fourteen.
    """
    return [
        ("Equipment Group", group),
        ("Equipment",       equipment),
        ("From",            _fmt_dt(req.from_datetime)),
        ("To",              _fmt_dt(req.to_datetime)),
        ("Interval",        interval_label),
        ("Aggregation",     agg_label),
        ("Generated",       generated_at.strftime("%d/%m/%Y %H:%M:%S")),
    ]


def _header(subtitle: str, report_type: str, meta_fields, req, interval_label: str) -> dict:
    """The header every worksheet is rendered from.

    `report_type` and `interval_label` drive the second header row ("SMB REPORT
    - 15 MINUTE") and the selected dates drive the third, so both follow what
    the client actually asked for rather than anything hard-coded. The shared
    renderer composes the text - no equipment type has a header of its own.
    """
    return {
        "subtitle": subtitle,
        "meta_fields": meta_fields,
        "report_type": report_type,
        "interval_label": interval_label,
        "from_dt": req.from_datetime,
        "to_dt": req.to_datetime,
    }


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
    """One workbook, one worksheet per inverter. Returns (bytes, filename, report)."""
    import io

    t0 = time.perf_counter()
    from_dt  = req.from_datetime.strftime("%Y-%m-%d %H:%M:%S")
    to_dt    = req.to_datetime.strftime("%Y-%m-%d %H:%M:%S")
    interval = req.interval.value if hasattr(req.interval, "value") else str(req.interval)
    agg      = req.agg_function.value if hasattr(req.agg_function, "value") else str(req.agg_function)
    interval_label = intervals.interval_label(req.interval)
    agg_label      = intervals.agg_label(req.interval, req.agg_function)
    generated_at   = datetime.now()

    known    = {tbl for _, tbl in site.INVERTER_SHEETS}
    # Only the identifiers the user actually chose, and only ones that are real
    # inverter tables — an unknown identifier is reported, never silently mapped
    # onto some other device.
    asked    = [e for e in (req.equipment_ids or [req.equipment_id]) if e and str(e).strip()]
    selected = [e for e in asked if e in known]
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

    report = {
        "layout": "inverter",
        "sheets": [], "errors": [], "truncated": [],
        "unknown_equipment": unknown,
        "generated_at": generated_at.isoformat(timespec="seconds"),
    }
    if unknown:
        report["errors"].append({
            "sheet": "", "equipment": ", ".join(unknown),
            "error": ("Not one of this plant's four inverter tables; left out of "
                      "the workbook rather than mapped onto another device."),
        })

    all_quality: List[dict] = []

    for idx, (sheet_name, table) in enumerate(site.INVERTER_SHEETS):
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

        # The worksheet's metadata block: these seven fields and nothing else.
        #
        # Plant and Location are deliberately absent — the plant is already named
        # in the title at A1, so repeating it here was duplication. Record counts
        # and the duplicate statistics are absent too: they are not part of the
        # report an engineer reads, and they still travel in full in the API
        # response (`quality`, per sheet and in total), which is what the frontend
        # reports and what the stored report index records. Nothing is merely
        # hidden; these rows are never written.
        #
        # `report_excel.write_report_sheet` derives the header row from the length
        # of this list, so shortening it moves the table up rather than leaving a
        # gap.
        meta_fields = _meta_block("Inverter", table, req, interval_label,
                                  agg_label, generated_at)

        message = (INVERTER_NO_RECORDS if is_selected else INVERTER_NOT_SELECTED).format(
            sheet=sheet_name, frm=_fmt_dt(req.from_datetime), to=_fmt_dt(req.to_datetime))

        report_excel.write_report_sheet(
            wb, fmt, report_excel.safe_sheet_name(sheet_name, used),
            _header(f"{sheet_name} — Inverter Data Report", "Inverter",
                    meta_fields, req, interval_label),
            columns, rows, units.header_of, nodata_message=message,
        )
        report["sheets"].append({
            "name": sheet_name, "equipment": table, "selected": is_selected,
            "records": len(rows), "truncated": truncated,
            "columns": [c for c in columns if c != "timestamp"],
            "quality": quality,
        })
        if progress:
            progress(74 + int((idx + 1) / len(site.INVERTER_SHEETS) * 24),
                     f"Wrote {sheet_name} ({len(rows):,} records)")

    wb.close()
    data = buf.getvalue()

    report["quality"] = data_quality.combine(all_quality) if all_quality else None
    report["row_budget_per_sheet"] = SHEET_ROW_BUDGET
    filename = f"Meenakshi_Inverter_Report_{generated_at.strftime('%Y-%m-%d_%H-%M-%S')}.xlsx"

    logger.info("Inverter workbook | sheets=%s | %d bytes | %.0f ms",
                {s["name"]: s["records"] for s in report["sheets"]},
                len(data), (time.perf_counter() - t0) * 1000)
    if progress:
        progress(100, "Workbook ready.")
    return data, filename, report


# ── The SMB report: one worksheet per INVERTER ─────────────────────────────
#
# One workbook, four worksheets, one per inverter group:
#
#     ICR1_INV1 · ICR1_INV2 · ICR2_INV1 · ICR2_INV2
#
# A worksheet holds EVERY selected combiner box that hangs off that inverter —
# ICR1's seventeen, ICR2's thirteen — stacked into one table, each row naming
# its own box in the Equipment column. Not one worksheet per box: a box is a
# group of rows, not a sheet.
#
# Always all four, in plant order. An inverter with nothing selected keeps its
# worksheet and says so, so the workbook's shape never depends on the choice.
#
# Rows are ordered by box and then by timestamp, so each box reads as one
# continuous block rather than interleaved with its neighbours.
#
# A LAYOUT, not an implementation: rows come from `_fetch_one`, the sheet from
# `report_excel`, the columns from `units`, the duplicate counts from
# `data_quality`, exactly as every other report here.

SMB_NOT_SELECTED = "No data available \u2014 no {sheet} combiner box was selected."
SMB_NO_RECORDS   = ("No data available \u2014 {sheet} returned no records for "
                    "{frm} to {to}.")

# A worksheet now stacks a whole inverter's boxes, so its budget is the sheet's,
# not one box's: seventeen boxes over a day at one-minute cadence is ~24,500
# rows. Excel's own limit is 1,048,576.
SMB_SHEET_ROW_BUDGET = 200_000


def build_smbs(req, progress: Optional[Callable[[int, str], None]] = None):
    """One workbook, one worksheet per inverter. Returns (bytes, filename, report)."""
    import io

    t0 = time.perf_counter()
    from_dt  = req.from_datetime.strftime("%Y-%m-%d %H:%M:%S")
    to_dt    = req.to_datetime.strftime("%Y-%m-%d %H:%M:%S")
    interval = req.interval.value if hasattr(req.interval, "value") else str(req.interval)
    agg      = req.agg_function.value if hasattr(req.agg_function, "value") else str(req.agg_function)
    interval_label = intervals.interval_label(req.interval)
    agg_label      = intervals.agg_label(req.interval, req.agg_function)
    generated_at   = datetime.now()

    registry = EQUIPMENT_REGISTRY.get("SMB") or {}
    known    = set(registry.get("tables") or [])

    asked    = [e for e in (req.equipment_ids or [req.equipment_id]) if e and str(e).strip()]
    selected = [e for e in asked if e in known]
    unknown  = [e for e in asked if e not in known]
    if not selected and not unknown:
        selected = sorted(known, key=site._natural)

    # Each box on the worksheet of the inverter it hangs off. A box the user did
    # not select is simply absent; nothing is added back.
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

    buf = io.BytesIO()
    wb  = xlsxwriter.Workbook(buf, {"constant_memory": True, "in_memory": True})
    fmt = report_excel.make_formats(wb)
    used: set = set()

    report = {
        "layout": "smb", "sheets": [], "errors": [], "truncated": [],
        "unknown_equipment": unknown,
        "generated_at": generated_at.isoformat(timespec="seconds"),
    }
    if unknown:
        report["errors"].append({
            "sheet": "", "equipment": ", ".join(unknown),
            "error": ("Not one of this plant's combiner box tables; left out of the "
                      "workbook rather than mapped onto another box."),
        })

    all_quality: List[dict] = []
    registry_tags = list(registry.get("tags") or {})

    for idx, (sheet_name, inverter) in enumerate(site.SMB_GROUPS):
        boxes = per_group.get(sheet_name) or []
        columns = ["timestamp", "_equipment"]
        rows: List[dict] = []
        qualities: List[dict] = []
        truncated = False

        # Box by box, in order, so each reads as one continuous block.
        for table in boxes:
            got = fetched.get(table) or {}
            if got.get("error"):
                report["errors"].append({"sheet": sheet_name, "equipment": table,
                                         "error": got["error"]})
                continue
            result = got.get("result") or {}
            if got.get("quality"):
                qualities.append(got["quality"])
            for col in result.get("columns", []):
                if col != "timestamp" and col not in columns:
                    columns.append(col)
            for row in result.get("rows", []):
                if len(rows) >= SMB_SHEET_ROW_BUDGET:
                    truncated = True
                    break
                # NULL stays NULL — a missing reading must not become 0.
                rows.append({"_equipment": table, **row})
            if truncated:
                break

        if truncated:
            report["truncated"].append(sheet_name)
        if len(columns) == 2:
            columns += [t for t in (req.tags or []) if t in registry_tags]

        all_quality.extend(qualities)
        q = data_quality.combine(qualities) if qualities else None

        meta_fields = _meta_block("SMB", inverter, req, interval_label,
                                  agg_label, generated_at)
        message = (SMB_NO_RECORDS if boxes else SMB_NOT_SELECTED).format(
            sheet=sheet_name, frm=_fmt_dt(req.from_datetime), to=_fmt_dt(req.to_datetime))

        report_excel.write_report_sheet(
            wb, fmt, report_excel.safe_sheet_name(sheet_name, used),
            _header(f"{sheet_name} — Combiner Box Data Report", "SMB",
                    meta_fields, req, interval_label),
            columns, rows, units.header_of, nodata_message=message,
        )
        report["sheets"].append({
            "name": sheet_name, "equipment": inverter, "selected": bool(boxes),
            "boxes": boxes, "box_count": len(boxes),
            "records": len(rows), "truncated": truncated,
            "columns": [c for c in columns if c != "timestamp"],
            "quality": q,
        })
        if progress:
            progress(74 + int((idx + 1) / len(site.SMB_GROUPS) * 24),
                     f"Wrote {sheet_name} ({len(rows):,} records)")

    wb.close()
    data = buf.getvalue()

    report["quality"] = data_quality.combine(all_quality) if all_quality else None
    report["row_budget_per_sheet"] = SMB_SHEET_ROW_BUDGET
    filename = f"Meenakshi_SMB_Report_{generated_at.strftime('%Y-%m-%d_%H-%M-%S')}.xlsx"

    logger.info("SMB workbook | sheets=%s | boxes=%d | rows=%d | %d bytes | %.0f ms",
                {x["name"]: x["box_count"] for x in report["sheets"]},
                len(selected), sum(x["records"] for x in report["sheets"]),
                len(data), (time.perf_counter() - t0) * 1000)
    if progress:
        progress(100, "Workbook ready.")
    return data, filename, report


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
    """One workbook, one worksheet per inverter. Returns (bytes, filename, report)."""
    import io

    t0 = time.perf_counter()
    from_dt  = req.from_datetime.strftime("%Y-%m-%d %H:%M:%S")
    to_dt    = req.to_datetime.strftime("%Y-%m-%d %H:%M:%S")
    interval = req.interval.value if hasattr(req.interval, "value") else str(req.interval)
    agg      = req.agg_function.value if hasattr(req.agg_function, "value") else str(req.agg_function)
    interval_label = intervals.interval_label(req.interval)
    agg_label      = intervals.agg_label(req.interval, req.agg_function)
    generated_at   = datetime.now()

    known    = {tbl for _, tbl in site.INVERTER_SHEETS}
    # Only the identifiers the user actually chose, and only ones that are real
    # inverter tables — an unknown identifier is reported, never silently mapped
    # onto some other device.
    asked    = [e for e in (req.equipment_ids or [req.equipment_id]) if e and str(e).strip()]
    selected = [e for e in asked if e in known]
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

    report = {
        "layout": "inverter",
        "sheets": [], "errors": [], "truncated": [],
        "unknown_equipment": unknown,
        "generated_at": generated_at.isoformat(timespec="seconds"),
    }
    if unknown:
        report["errors"].append({
            "sheet": "", "equipment": ", ".join(unknown),
            "error": ("Not one of this plant's four inverter tables; left out of "
                      "the workbook rather than mapped onto another device."),
        })

    all_quality: List[dict] = []

    for idx, (sheet_name, table) in enumerate(site.INVERTER_SHEETS):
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

        # The worksheet's metadata block: these seven fields and nothing else.
        #
        # Plant and Location are deliberately absent — the plant is already named
        # in the title at A1, so repeating it here was duplication. Record counts
        # and the duplicate statistics are absent too: they are not part of the
        # report an engineer reads, and they still travel in full in the API
        # response (`quality`, per sheet and in total), which is what the frontend
        # reports and what the stored report index records. Nothing is merely
        # hidden; these rows are never written.
        #
        # `report_excel.write_report_sheet` derives the header row from the length
        # of this list, so shortening it moves the table up rather than leaving a
        # gap.
        meta_fields = _meta_block("Inverter", table, req, interval_label,
                                  agg_label, generated_at)

        message = (INVERTER_NO_RECORDS if is_selected else INVERTER_NOT_SELECTED).format(
            sheet=sheet_name, frm=_fmt_dt(req.from_datetime), to=_fmt_dt(req.to_datetime))

        report_excel.write_report_sheet(
            wb, fmt, report_excel.safe_sheet_name(sheet_name, used),
            _header(f"{sheet_name} — Inverter Data Report", "Inverter",
                    meta_fields, req, interval_label),
            columns, rows, units.header_of, nodata_message=message,
        )
        report["sheets"].append({
            "name": sheet_name, "equipment": table, "selected": is_selected,
            "records": len(rows), "truncated": truncated,
            "columns": [c for c in columns if c != "timestamp"],
            "quality": quality,
        })
        if progress:
            progress(74 + int((idx + 1) / len(site.INVERTER_SHEETS) * 24),
                     f"Wrote {sheet_name} ({len(rows):,} records)")

    wb.close()
    data = buf.getvalue()

    report["quality"] = data_quality.combine(all_quality) if all_quality else None
    report["row_budget_per_sheet"] = SHEET_ROW_BUDGET
    filename = f"Meenakshi_Inverter_Report_{generated_at.strftime('%Y-%m-%d_%H-%M-%S')}.xlsx"

    logger.info("Inverter workbook | sheets=%s | %d bytes | %.0f ms",
                {s["name"]: s["records"] for s in report["sheets"]},
                len(data), (time.perf_counter() - t0) * 1000)
    if progress:
        progress(100, "Workbook ready.")
    return data, filename, report


# ── The SMB report: one worksheet per combiner box ──────────────────────────
#
# Sixty worksheets in one workbook, named for the whole hierarchy so a sheet
# cannot be mistaken for a box on another inverter:
#
#     ICR1_INV1_SMB1 … SMB17 | ICR1_INV2_SMB1 … SMB17
#     ICR2_INV1_SMB1 … SMB13 | ICR2_INV2_SMB1 … SMB13
#
# The names and their order come from `site.smb_sheets`, which reads them off the
# schema, so a box added in the field appears without an edit here. Always all
# sixty: a box the report does not cover keeps its worksheet and says why.
#
# A third LAYOUT, not a third implementation. The rows still come from
# `_fetch_one`, the sheet is still rendered by `report_excel`, the columns are
# still named by `units` and the duplicates still measured by `data_quality`.
#
# One worksheet is one table, so no row can reach the wrong sheet: ICR1 and ICR2
# data cannot mix, and nor can two inverters' boxes.

def _safe_name(value: str) -> str:
    """A filename-safe fragment of an equipment type."""
    return re.sub(r"[^A-Za-z0-9]+", "_", str(value or "")).strip("_") or "Report"


SMB_NOT_SELECTED = "No data available — {sheet} was not selected for this report."
SMB_NO_RECORDS   = ("No data available — {sheet} returned no records for "
                    "{frm} to {to}.")

# Sixty sheets at once, so the per-sheet share of the budget is smaller than the
# inverter report's. A day at one-minute cadence is 1,440 rows, well inside this.
SMB_SHEET_ROW_BUDGET = 20_000


BAY_NOT_SELECTED = "No data available — {sheet} was not selected for this report."
BAY_NO_RECORDS   = ("No data available — {sheet} returned no records for "
                    "{frm} to {to}.")


def build_bays(req, progress: Optional[Callable[[int, str], None]] = None):
    """One workbook, one worksheet per item of the selected control rooms.

    Serves every equipment type whose picker offers rooms (MFM, IDT). Returns
    (bytes, filename, report).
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

    # The rooms asked for. An identifier that is a bay TABLE rather than a room
    # is mapped back to the room that owns it, so a saved report naming a meter
    # directly still produces that meter's bay.
    eq_type = (req.equipment_type or "").strip()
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

        columns = ["timestamp", "_equipment"]
        for col in (result.get("columns") or []):
            if col != "timestamp" and col not in columns:
                columns.append(col)
        if len(columns) == 2:
            # This equipment's own columns, in schema order. No tag selection is
            # offered for an MFM report, so a sheet with no rows still shows
            # everything that equipment measures.
            columns += list(own_columns.get(table) or ())
        rows = [{"_equipment": table, **r} for r in rows]

        if quality:
            all_quality.append(quality)

        # MFM names the control room here; every other bay type keeps naming its
        # table, so IDT's sheets are unchanged.
        equipment_label = (sheet_room.get(table) or table) if eq_type == "MFM" else table
        meta_fields = _meta_block(eq_type, equipment_label, req, interval_label,
                                  agg_label, generated_at)

        message = (BAY_NO_RECORDS if is_selected else BAY_NOT_SELECTED).format(
            sheet=sheet_name, frm=_fmt_dt(req.from_datetime), to=_fmt_dt(req.to_datetime))

        report_excel.write_report_sheet(
            wb, fmt, report_excel.safe_sheet_name(sheet_name, used),
            _header(f"{sheet_name} — {eq_type} Data Report", eq_type,
                    meta_fields, req, interval_label),
            columns, rows, units.header_of, nodata_message=message,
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
    filename = (f"Meenakshi_{_safe_name(eq_type)}_Report_"
                f"{generated_at.strftime('%Y-%m-%d_%H-%M-%S')}.xlsx")

    report["rooms"] = rooms
    logger.info("%s workbook | rooms=%s | sheets=%d | filled=%d | rows=%d | %d bytes | %.0f ms",
                eq_type, rooms, len(report["sheets"]),
                sum(1 for s in report["sheets"] if s["records"]),
                sum(s["records"] for s in report["sheets"]),
                len(data), (time.perf_counter() - t0) * 1000)
    if progress:
        progress(100, "Workbook ready.")
    return data, filename, report
