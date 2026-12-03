# app/routers/reports_v2.py

from fastapi import APIRouter, Depends, Query, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session
from typing import Optional, List
import io
import os
import re
import json
import time
import asyncio
import logging
import threading
from datetime import datetime

from openpyxl.styles import PatternFill, Font, Alignment, Border, Side

from app import site
from app.services import dedup, schema_cache, units
from app.services import report_store, workbook_layouts
from app.database.session import get_db
from app.schemas.reports_schema import ReportDataRequest, MultiReportRequest
from app.services.reports_service import ReportsService
from app.services.report_files import build_report_csv, PROJECT_NAME
from app.services import intervals

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/reports-v2", tags=["Reports v2"])

# ── Unit map ──────────────────────────────────────────────────────────────────
UNIT_MAP = {
    "DC_VOLTAGE": "V", "DC_CURRENT": "A", "DC_POWER": "kW",
    "ACTIVE_POWER": "kW", "REACTIVE_POWER": "kVAR", "APPARENT_POWER": "kVA",
    "DAILY_ENERGY": "kWh", "MONTHLY_ENERGY": "kWh", "YEARLY_ENERGY": "kWh",
    "LIFETIME_ENERGY": "kWh", "DAILY_REACT_ENERGY": "kVARh",
    "GRID_CURRENT_PHASE1": "A", "GRID_CURRENT_PHASE2": "A",
    "GRID_CURRENT_PHASE3": "A", "GRID_LINE_VOLT_UV": "V",
    "GRID_LINE_VOLT_VW": "V", "GRID_LINE_VOLT_WU": "V",
    "GRID_FREQUENCY_MEASURED": "Hz", "GRID_PF_MEASURED": "",
    "GRID_ACTIVE_POWER_MEASURED": "kW", "GRID_REACTIVE_POWER_MEASURED": "kVAR",
    "GRID_VOLTAGE_L_L_MEASURED": "V", "INVERTER_TOTAL_ACTIVE_POWER": "kW",
    "INVERTER_TOTAL_REACTIVE_POWER": "kVAR", "PLANT_DAILY_PRODUCTION": "kWh",
    "PLANT_MONTHLY_PRODUCTION": "kWh", "PLANT_YEARLY_PRODUCTION": "kWh",
    "PLANT_LIFETIME_PRODUCTION": "kWh", "AVG_GHI_IRRADIATION": "W/m2",
    "AVG_GTI_IRRADIATION": "W/m2", "TOTAL_IRRADIANCE": "W/m2",
    "AVG_AIR_TEMP": "C", "AVG_WIND_SPEED": "m/s",
    "AVG_RELATIVE_HUMIDITY": "%", "AVG_IR_SOILING_RATIO1": "%",
    "AVG_IR_SOILING_RATIO2": "%", "ALL_WMS_AVG_MODULE_TEMP": "C",
    "AVG_AIR_PRESSURE": "hPa", "PRIMEPACK_IGBT_HEATSINK_TEMP": "C",
    "MV_TRAFO_TEMP": "C", "DAILY_OPERATING_TIME": "min",
    "INVERTER_RUNNING": "", "STRING_CURRENT1": "A", "STRING_CURRENT2": "A",
    "STRING_CURRENT3": "A", "STRING_CURRENT4": "A", "STRING_CURRENT5": "A",
    "STRING_CURRENT6": "A", "STRING_CURRENT7": "A", "STRING_CURRENT8": "A",
    "STRING_CURRENT9": "A", "STRING_CURRENT10": "A",
    "DAILY_RUN_MIN": "min", "DOWN_TIME_MIN": "min", "OK_TIME_MIN": "min",
    "SLEEP_TIME_MIN": "min", "GRID_OUTAGE_TIME_MIN": "min",
    "GRID_CURRENT_Ia": "A", "GRID_CURRENT_Ib": "A", "GRID_CURRENT_Ic": "A",
    "ACTIVE_POWER_SET_POINT": "kW", "VOLTAGE_SET_POINT": "V",
    "VAR_SET_POINT": "kVAR", "POWER_FACTOR_SET_POINT": "",
    "SCB1_DC_POWER": "kW", "SCB1_DC_VOLTAGE": "V",
    "SCB1_INTERNAL_TEMP": "C", "SCB1_TOTAL_CURRENT": "A",
    "SCB2_DC_POWER": "kW", "SCB2_DC_VOLTAGE": "V",
    "SCB3_DC_POWER": "kW", "SCB4_DC_POWER": "kW", "SCB5_DC_POWER": "kW",
    "DurCol": "s", "POWER_GENERATION": "kW",
    "AVG_GHI_CUMM_IRRADIATION": "Wh/m2", "AVG_GTI_CUMM_IRRADIATION": "Wh/m2",
    "AVG_ALBEDO_UP_IRRADIATION": "W/m2", "MONTHLY_RUN_HR": "hr",
    "YEARLY_RUN_HR": "hr", "LIFETIME_RUN_HR": "hr",
}


def fmt_ts(val) -> str:
    """Convert any timestamp value to DD/MM/YYYY HH:MM:SS."""
    if not val:
        return ""
    if isinstance(val, datetime):
        return val.strftime("%d/%m/%Y %H:%M:%S")
    # Strip T separator, timezone suffix, and microseconds before parsing
    s = str(val).replace("T", " ").replace("Z", "").strip().split(".")[0]
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).strftime("%d/%m/%Y %H:%M:%S")
        except Exception:
            continue
    return s


def fmt_date(val) -> str:
    """Convert any date to DD/MM/YYYY."""
    raw = fmt_ts(val)
    return raw.split(" ")[0] if raw else ""


def fmt_num(val) -> str:
    """Format number to exactly 3 decimal places."""
    if val is None:
        return ""
    if isinstance(val, (int, float)):
        return f"{val:.3f}"
    return str(val)


def col_header(col: str) -> str:
    """Build column header: 'Total Active Power (kW)'.

    Delegates to app/services/units.py, which carries this plant's own tag
    vocabulary. UNIT_MAP above is the previous plant's and resolved only 14 of
    this archive's 79 tags; units.py resolves all 79 and is consulted first, with
    UNIT_MAP kept as a fallback for any tag it does not know.
    """
    if col in ("timestamp", "TimeCol"):
        return "Timestamp (DD/MM/YYYY HH:MM:SS)"
    unit = units.unit_of(col) or UNIT_MAP.get(col, "")
    label = units.label_of(col)
    return f"{label} ({unit})" if unit else label


def display_equipment_id(equipment_type: str, equipment_id) -> str:
    """
    PRESENTATION-only equipment name for user-facing text (CSV metadata, filenames).
    The merged "Tracker" type shows the client identifier IS{nn} (IS01, IS02, … IS24 —
    two digits, leading zero); every other type is unchanged. The real equipment_id (the
    table name) is never modified — this only affects what is shown.
    """
    if equipment_type == "Tracker":
        m = re.match(r"^T\d+_IS0*(\d+)$", str(equipment_id or ""), re.IGNORECASE)
        if m:
            return f"IS{int(m.group(1)):02d}"
    return equipment_id


def _safe_part(value) -> str:
    """A filename-safe fragment of an equipment name."""
    return re.sub(r"[^A-Za-z0-9]+", "_", str(value or "")).strip("_") or "Report"


def today_dmy() -> str:
    return datetime.now().strftime("%d-%m-%Y")


def now_dmy() -> str:
    return datetime.now().strftime("%d/%m/%Y %H:%M:%S")


def _export_meta(req: ReportDataRequest, result: dict) -> dict:
    """Requested / exported / skipped tag breakdown for an export."""
    exported = [c for c in result.get("columns", []) if c != "timestamp"]
    return {
        "equipment":     req.equipment_id,
        "requested":     list(req.tags or []),
        "exported":      exported,
        "skipped":       list(result.get("skipped_tags", []) or []),
    }


def _csv_metadata(req: ReportDataRequest):
    """Standard CSV metadata block (ordered label/value pairs) for any report type.

    Instant intervals report no aggregation — the export must not claim the data was
    averaged when it is raw telemetry.
    """
    return [
        ("Project Name",          PROJECT_NAME),
        ("Report Name",           f"{req.equipment_type} Report"),
        ("Equipment",             display_equipment_id(req.equipment_type, req.equipment_id) or ""),
        ("Generated Date & Time", now_dmy()),
        ("From Date",             fmt_ts(req.from_datetime)),
        ("To Date",               fmt_ts(req.to_datetime)),
        ("Time Interval",         intervals.interval_label(req.interval)),
        ("Aggregation",           intervals.agg_label(req.interval, req.agg_function)),
    ]


def _log_export(kind: str, meta: dict, query_ms: float, gen_ms: float, total_ms: float) -> None:
    """Structured, single-line log for every export."""
    logger.info(
        "Export[%s] | equipment=%s | requested=%d %s | valid=%d %s | skipped=%d %s | "
        "query=%.0fms | generate=%.0fms | total=%.0fms",
        kind, meta["equipment"],
        len(meta["requested"]), meta["requested"],
        len(meta["exported"]), meta["exported"],
        len(meta["skipped"]), meta["skipped"],
        query_ms, gen_ms, total_ms,
    )


def _add_export_summary_sheet(wb, meta: dict, report_range: str, interval: str,
                              record_count: int, palette: dict) -> None:
    """Append an 'Export Summary' worksheet documenting the export."""
    P = palette
    ws = wb.create_sheet("Export Summary")
    ws.sheet_view.showGridLines = False
    ws.column_dimensions["A"].width = 22
    ws.column_dimensions["B"].width = 90

    title = ws.cell(row=1, column=1, value="Export Summary")
    title.font = Font(color=P["ACCENT"], size=14, bold=True, name="Calibri")
    title.fill = PatternFill("solid", fgColor=P["NAVY"])
    ws.merge_cells("A1:B1")
    ws.cell(row=1, column=2).fill = PatternFill("solid", fgColor=P["NAVY"])
    ws.row_dimensions[1].height = 26

    fields = [
        ("Equipment",       meta["equipment"]),
        ("Export time",     now_dmy()),
        ("Report range",    report_range),
        ("Interval",        interval),
        ("Records",         f"{record_count:,}"),
        ("Selected tags",   ", ".join(meta["requested"]) or "(none)"),
        ("Exported tags",   ", ".join(meta["exported"]) or "(none)"),
        ("Skipped tags",    ", ".join(meta["skipped"]) or "(none)"),
    ]
    label_font = Font(color=P["TEXT2"], size=10, bold=True, name="Calibri")
    value_font = Font(color=P["TEXT1"], size=10, name="Calibri")
    skip_font  = Font(color="FFB020", size=10, bold=True, name="Calibri")
    border     = Border(bottom=Side(style="thin", color=P["BORDER"]))

    for i, (label, value) in enumerate(fields, start=2):
        lc = ws.cell(row=i, column=1, value=label)
        vc = ws.cell(row=i, column=2, value=value)
        lc.font = label_font
        vc.font = skip_font if (label == "Skipped tags" and meta["skipped"]) else value_font
        lc.alignment = Alignment(horizontal="left", vertical="top")
        vc.alignment = Alignment(horizontal="left", vertical="top", wrap_text=True)
        lc.border = vc.border = border
        ws.row_dimensions[i].height = 20
    ws.sheet_properties.tabColor = P["TEXT3"]


# ── Endpoints ─────────────────────────────────────────────────────────────────

@router.get("/data-range", summary="The window the historian actually holds")
def get_data_range(db: Session = Depends(get_db)):
    """First and last timestamp in the plant's telemetry.

    The report page used to open on a date window written into the front-end.
    That is a constant which is wrong the day after it is written, and on a new
    site it is wrong immediately. This reports what the archive holds, so the
    page opens on real data and the "data available" line is a fact rather than
    a claim.

    Read from the outgoing meter, which records whenever the plant is energised.
    """
    from app import site
    try:
        row = db.execute(text(
            "SELECT MIN(TimeCol), MAX(TimeCol) FROM [ICR1_OG_MFM]")).first()
        if not row or row[0] is None:
            return {"from": None, "to": None}
        return {
            "from": row[0].isoformat(timespec="minutes"),
            "to":   row[1].isoformat(timespec="minutes"),
            "site": site.SITE_NAME,
        }
    except Exception as exc:                       # noqa: BLE001
        logger.error("Data range failed: %s", exc, exc_info=True)
        return {"from": None, "to": None}


@router.get("/equipment-types")
def get_equipment_types(db: Session = Depends(get_db)):
    return ReportsService.get_equipment_types(db)


@router.get("/equipment-list")
def get_equipment_list(type: str = Query(...), db: Session = Depends(get_db)):
    return ReportsService.get_equipment_list(db, type)


@router.get("/wms-columns", summary="WMS table columns in exact database (ordinal) order")
def get_wms_columns(db: Session = Depends(get_db)):
    """
    Return every WMS column name in the EXACT database order (ORDINAL_POSITION), so the
    DGR page's WMS table is data-driven from the real schema — the client's SQL SELECT
    list is the source of truth for names and order. Read-only metadata lookup; it does
    not touch or change any existing report query or values.
    """
    from sqlalchemy import text
    rows = db.execute(text(
        "SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS "
        "WHERE TABLE_NAME = 'WMS' ORDER BY ORDINAL_POSITION"
    )).fetchall()
    return {"columns": [r[0] for r in rows]}


# ── Multi-equipment report (Preconfigured Reports) ────────────────────────────
@router.post("/multi/data", summary="One timestamp-aligned page across several equipment")
def get_multi_report_data(req: MultiReportRequest, db: Session = Depends(get_db)):
    """Preview page for a report spanning several equipment types at once."""
    from app.services import multi_report_service
    return multi_report_service.get_page(db, req)


@router.post("/multi/export/excel", summary="Multi-equipment report as one worksheet")
def export_multi_report_excel(req: MultiReportRequest, db: Session = Depends(get_db)):
    """
    The whole merged dataset as a single worksheet — Timestamp first, then every
    selected column in the order the user picked them. Excel only, by design.
    """
    from app.services import multi_report_service, report_excel

    data    = multi_report_service.build_dataset(db, req)
    labels  = data["labels"]
    ids     = [s["equipment_id"] for s in data["sources"]]
    header  = {
        "subtitle":       "Preconfigured Multi-Equipment Report",
        "equipment_type": ", ".join(sorted({s["equipment_type"] for s in data["sources"]})),
        "equipment_id":   ", ".join(ids),
        "from":           req.from_datetime.strftime("%d/%m/%Y %H:%M"),
        "to":             req.to_datetime.strftime("%d/%m/%Y %H:%M"),
        "interval":       intervals.interval_label(req.interval),
        "agg":            intervals.agg_label(req.interval, req.agg_function),
    }

    def label_fn(col: str) -> str:
        return "Timestamp (DD/MM/YYYY HH:MM:SS)" if col == "timestamp" else labels.get(col, col)

    spec = ("Multi-Equipment Report", header, data["columns"], data["rows"], label_fn)
    payload = report_excel.build_workbook([spec])

    filename = f"Multi_Equipment_Report_{datetime.now().strftime('%d-%m-%Y')}.xlsx"
    logger.info("Multi-report Excel | sources=%d | columns=%d | rows=%d | %d bytes",
                len(ids), len(data["columns"]), len(data["rows"]), len(payload))
    return StreamingResponse(
        io.BytesIO(payload),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f"attachment; filename={filename}",
            "Access-Control-Expose-Headers": "Content-Disposition",
        },
    )


@router.get("/tags")
def get_tags(
    equipment_type: str = Query(...),
    equipment_id: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
):
    return ReportsService.get_tags(db, equipment_type, equipment_id)


class TagAvailabilityRequest(BaseModel):
    equipment_type: str
    equipment_ids:  List[str] = Field(default_factory=list)


@router.post("/tags/availability")
def get_tag_availability(req: TagAvailabilityRequest, db: Session = Depends(get_db)):
    """Tag availability across the selected equipment (cache-backed).

    Each tag reports `available_in`/`total` and an `available` flag so the UI can
    offer common tags and clearly mark partially-available ones.
    """
    return ReportsService.get_tag_availability(db, req.equipment_type, req.equipment_ids)


@router.post("/schema/refresh", summary="Explicitly refresh the schema cache")
def refresh_schema(table: Optional[str] = Query(default=None), db: Session = Depends(get_db)):
    """Reload the in-memory column cache (whole DB, or a single table)."""
    from app.services import schema_cache
    count = schema_cache.refresh(db, table)
    return {"refreshed": table or "all", "count": count, "stats": schema_cache.stats()}


@router.post("/data")
def get_report_data(req: ReportDataRequest, db: Session = Depends(get_db)):
    return ReportsService.get_report_data(db, req)


# ── Batch multi-equipment data load (async job + SSE progress) ─────────────────
@router.post("/data/batch/async")
def get_report_data_batch_async(req: ReportDataRequest):
    """
    Load a paginated preview for many equipment concurrently in the background.
    Returns a job id immediately; the client watches /export/progress/{job_id}
    (SSE) and fetches the merged result from /data/batch/result/{job_id}.
    """
    from app.services import export_jobs

    ids = req.equipment_ids or [req.equipment_id]
    job_id = export_jobs.create_job()

    def run():
        try:
            def prog(pct, msg):
                export_jobs.update(job_id, status="running", progress=pct, message=msg)
            result = ReportsService.get_report_data_batch(req, ids, prog)
            export_jobs.set_json_result(job_id, result,
                                        message=f"Loaded {result['equipment_count']} equipment.")
        except Exception as e:  # noqa: BLE001
            logger.error("Batch data job %s failed: %s", job_id, e, exc_info=True)
            export_jobs.set_error(job_id, f"{type(e).__name__}: {e}")

    threading.Thread(target=run, name=f"batch-{job_id}", daemon=True).start()
    logger.info("Batch data job %s created -> %d equipment (%s)",
                job_id, len(ids), req.equipment_type)
    return {"job_id": job_id, "count": len(ids)}


@router.get("/data/batch/result/{job_id}")
def get_report_data_batch_result(job_id: str):
    """Fetch (and clean up) the merged result for a completed batch data job."""
    from app.services import export_jobs

    result = export_jobs.get_json_result(job_id)
    if result is None:
        raise HTTPException(404, detail="Result not ready or job expired")
    export_jobs.cleanup(job_id)
    return result


# ── Server-side paginated merged view (infinite scroll) ────────────────────────
@router.post("/data/merged/first")
def get_merged_first_page(req: ReportDataRequest):
    """
    Start loading the first page of the merged multi-equipment view in the
    background (so per-equipment count preparation can report progress over SSE).
    Returns a job id; the client watches /export/progress/{job_id} and fetches the
    page from /data/batch/result/{job_id}.
    """
    from app.services import export_jobs

    ids = req.equipment_ids or [req.equipment_id]
    page_size = req.page_size or 200
    job_id = export_jobs.create_job()

    def run():
        try:
            def prog(pct, msg):
                export_jobs.update(job_id, status="running", progress=pct, message=msg)
            result = ReportsService.get_merged_page(req, ids, page=1, page_size=page_size, progress=prog)
            export_jobs.set_json_result(job_id, result,
                                        message=f"Loaded {result['total_records']} rows.")
        except Exception as e:  # noqa: BLE001
            logger.error("Merged first-page job %s failed: %s", job_id, e, exc_info=True)
            export_jobs.set_error(job_id, f"{type(e).__name__}: {e}")

    threading.Thread(target=run, name=f"merged-{job_id}", daemon=True).start()
    logger.info("Merged first-page job %s created -> %d equipment (%s)",
                job_id, len(ids), req.equipment_type)
    return {"job_id": job_id, "count": len(ids)}


@router.post("/data/merged/page")
def get_merged_page(req: ReportDataRequest):
    """
    Return one page of the merged view synchronously (counts are cached from the
    first-page load, so this is a single windowed query — fast). Used for
    infinite-scroll page fetches as the user scrolls the virtualized table.
    """
    ids = req.equipment_ids or [req.equipment_id]
    return ReportsService.get_merged_page(req, ids, page=req.page, page_size=req.page_size or 200)


# ── Export CSV ────────────────────────────────────────────────────────────────
@router.post("/export/csv")
def export_csv(req: ReportDataRequest,
               save_only: bool = Query(
                   default=False,
                   description="Store the CSV and return JSON about it instead of "
                               "streaming the file back. Used by the Reports page, "
                               "which no longer downloads a copy to the browser."),
               db: Session = Depends(get_db)):
    t0 = time.perf_counter()
    if not (req.tags or []):
        raise HTTPException(400, detail="Select at least one measurement tag.")
    req.page      = 1
    req.page_size = 10000

    tq = time.perf_counter()
    result = ReportsService.get_report_data(db, req)   # never fails on missing tags
    query_ms = (time.perf_counter() - tq) * 1000

    rows   = result.get("rows", [])
    cols   = result.get("columns", [])
    meta   = _export_meta(req, result)

    tg = time.perf_counter()
    csv_bytes = build_report_csv(
        cols, rows,
        metadata=_csv_metadata(req),   # standard 8-field metadata block + blank row
        header_fn=col_header,          # user-friendly, unit-labelled headers
    )
    gen_ms   = (time.perf_counter() - tg) * 1000
    filename = f"{display_equipment_id(req.equipment_type, req.equipment_id)}_Report_{today_dmy()}.csv"
    _log_export("CSV", meta, query_ms, gen_ms, (time.perf_counter() - t0) * 1000)

    # Keep a copy on the backend filesystem under reports/csv/, so the export can
    # be fetched again after a restart. A storage failure is reported in a header
    # rather than failing the download the user is waiting for.
    saved_path, saved_name, store_error = "", "", ""
    try:
        stored = report_store.build_name(
            f"Meenakshi_{_safe_part(display_equipment_id(req.equipment_type, req.equipment_id))}_Report",
            "csv")
        saved_path = report_store.save(report_store.KIND_CSV, stored, csv_bytes)
        saved_name = os.path.basename(saved_path)
        report_store.record(saved_name, {
            "category": req.equipment_type or "",
            "period":   f"{fmt_ts(req.from_datetime)} to {fmt_ts(req.to_datetime)}",
            "rows":     len(rows),
            "sheets":   [],
        })
    except report_store.ReportStorageError as exc:
        store_error = str(exc)
        logger.error("CSV export could not be stored: %s", exc)

    if save_only:
        # Nothing is streamed back. A copy that could not be stored is a failure
        # here, not a warning: with no download either, there would be no file at
        # all, and the caller must not report success.
        if store_error:
            raise HTTPException(507, detail=store_error)
        return {
            "filename":  saved_name,
            "path":      saved_path,
            "folder":    os.path.basename(os.path.dirname(saved_path)),
            "directory": os.path.dirname(saved_path),
            "bytes":     len(csv_bytes),
            "rows":      len(rows),
        }

    headers = {
        "Content-Disposition": f"attachment; filename={filename}",
        "Access-Control-Expose-Headers":
            "Content-Disposition, X-Report-Filename, X-Report-Path, X-Report-Store-Error",
    }
    if saved_name:
        headers["X-Report-Filename"] = saved_name
        headers["X-Report-Path"] = saved_path
    if store_error:
        headers["X-Report-Store-Error"] = store_error

    return StreamingResponse(
        iter([csv_bytes]),
        media_type="text/csv; charset=utf-8",
        headers=headers,
    )


# ── Export Excel ──────────────────────────────────────────────────────────────
@router.post("/export/excel")
def export_excel(req: ReportDataRequest, db: Session = Depends(get_db)):
    """Synchronous Excel export — funnels through the shared report_excel service.

    One worksheet per equipment (ICR1_INVERTER1, ICR1_INVERTER1_SMB1, …).
    """
    ids = req.equipment_ids or [req.equipment_id]
    logger.info("Excel export request | type=%s | equipment=%d | tags_received=%d",
                req.equipment_type, len(ids), len(req.tags or []))
    xlsx_ctype = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    from app.services import report_excel
    data, filename = report_excel.build_multi_equipment_workbook(req, ids)
    output, ctype = io.BytesIO(data), xlsx_ctype
    return StreamingResponse(
        output,
        media_type=ctype,
        headers={
            "Content-Disposition": f"attachment; filename={filename}",
            "Access-Control-Expose-Headers": "Content-Disposition",
        },
    )


# ── Async batch export (job + SSE progress + download) ─────────────────────────
@router.post("/export/excel/async")
def export_excel_async(req: ReportDataRequest):
    """
    Start a background Excel export and return a job id immediately.
    Used for large batch exports (String Combiner multi-inverter, T1 Isolation) so
    the HTTP request never blocks / times out. Single-equipment exports for other
    types keep using the synchronous /export/excel endpoint.
    """
    from app.services import export_jobs

    ids = req.equipment_ids or [req.equipment_id]
    job_id = export_jobs.create_job()

    # Diagnostic: log EXACTLY what the client sent so a "only one file exported"
    # report can be traced to whether the browser sent one id or all of them.
    logger.info(
        "Async export request | type=%s | equipment_ids(%d)=%s | equipment_id=%r | tags=%d",
        req.equipment_type, len(ids), ids, req.equipment_id, len(req.tags or []),
    )

    def run():
        try:
            def prog(pct, msg):
                export_jobs.update(job_id, status="running", progress=pct, message=msg)

            ctype = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            # One worksheet per equipment, whatever the type. The per-combiner-box
            # and per-tracker workbook layouts belong to a plant that has those
            # units; here every device is a sheet.
            from app.services import report_excel
            data, filename = report_excel.build_multi_equipment_workbook(req, ids, prog)

            export_jobs.set_result(job_id, data, filename, ctype)
        except Exception as e:  # noqa: BLE001 — surface failure to the client
            logger.error("Async export job %s failed: %s", job_id, e, exc_info=True)
            export_jobs.set_error(job_id, f"{type(e).__name__}: {e}")

    threading.Thread(target=run, name=f"export-{job_id}", daemon=True).start()
    logger.info("Async export job %s created -> %d equipment (%s)", job_id, len(ids), req.equipment_type)
    return {"job_id": job_id, "count": len(ids)}


@router.get("/export/progress/{job_id}")
async def export_progress(job_id: str):
    """Server-Sent Events stream of a job's progress until done/error."""
    from app.services import export_jobs

    async def event_gen():
        last = None
        while True:
            snap = export_jobs.status(job_id)
            if snap is None:
                yield f"data: {json.dumps({'status': 'error', 'message': 'Job not found', 'progress': 0})}\n\n"
                return
            key = (snap["progress"], snap["message"], snap["status"])
            if key != last:
                yield f"data: {json.dumps(snap)}\n\n"
                last = key
            if snap["status"] in ("done", "error"):
                return
            await asyncio.sleep(0.4)

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/export/download/{job_id}")
def export_download(job_id: str):
    """Download the finished workbook for a completed job."""
    from app.services import export_jobs

    data, filename, content_type = export_jobs.get_result(job_id)
    if data is None:
        raise HTTPException(404, detail="Export not ready or job expired")

    def stream_and_cleanup():
        yield data
        export_jobs.cleanup(job_id)

    return StreamingResponse(
        stream_and_cleanup(),
        media_type=content_type or "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f"attachment; filename={filename}",
            "Access-Control-Expose-Headers": "Content-Disposition",
        }
    )


# ── Four-sheet workbook (built, stored, then downloaded) ──────────────────────
@router.post("/export/workbook", summary="One workbook, four worksheets")
def export_workbook(req: ReportDataRequest, db: Session = Depends(get_db)):
    """Build the workbook, store it in the project's reports folder, describe it.

    Two layouts, chosen by the equipment type:

      · Inverter  -> one worksheet per inverter: ICR1_Inverter_1, ICR1_Inverter_2,
                     ICR2_Inverter_1, ICR2_Inverter_2.
      · otherwise -> one worksheet per equipment category: Inverter, SMB, MFM, IDT.

    Either way it is exactly four worksheets, and the selection decides which of
    them carry rows rather than which exist.

    This returns JSON, not the file. The workbook is written to disk FIRST and the
    response carries its absolute path, its name and a download URL, so the
    frontend only reports success for a file that exists - and the same bytes can
    be fetched again later, including after a restart.
    """
    t0 = time.perf_counter()
    if not (req.tags or []):
        raise HTTPException(400, detail="Select at least one measurement tag.")

    # An equipment type the registry does not know would otherwise produce a
    # workbook of four empty worksheets and report it as a success.
    eq_type = (req.equipment_type or "").strip()
    from app.repositories.reports_repository import EQUIPMENT_REGISTRY
    if eq_type not in EQUIPMENT_REGISTRY:
        raise HTTPException(
            400, detail=f"Unknown equipment type: {eq_type!r}. "
                        f"Available: {', '.join(sorted(EQUIPMENT_REGISTRY))}.")

    # Every identifier unrecognised means nothing could be reported. Saving a
    # workbook of empty worksheets and calling it done would be a false success;
    # the caller is told which identifiers were not recognised instead.
    def _require_known(known: set, what: str) -> None:
        asked = [e for e in (req.equipment_ids or [req.equipment_id]) if e and str(e).strip()]
        if asked and not any(e in known for e in asked):
            shown = ", ".join(sorted(known)[:6]) + ("…" if len(known) > 6 else "")
            raise HTTPException(
                400,
                detail=(f"None of the selected equipment is one of this plant's "
                        f"{what} ({shown}). Requested: {', '.join(asked)}."))

    if eq_type == "Inverter":
        _require_known({tbl for _, tbl in site.INVERTER_SHEETS}, "four inverters")
        built = [workbook_layouts.build_inverters(req)]
    elif eq_type == "SMB":
        _require_known(set(EQUIPMENT_REGISTRY["SMB"].get("tables") or []),
                       "combiner boxes")
        # One workbook per CONTROL ROOM: ICR1_Report.xlsx and ICR2_Report.xlsx.
        # Selecting boxes from one room gives one file, from both gives two, and
        # neither can hold a row from the other because they are built from
        # disjoint table lists.
        built = workbook_layouts.build_smbs_by_room(req)
    elif site.is_grouped_type(eq_type):
        # The identifier is a control room, so the check is against those (a bay
        # table is still accepted and maps back to the room that owns it).
        _require_known(set(site.groups_for(eq_type))
                       | {t for pairs in site.BAYS[eq_type].values() for _, t in pairs},
                       "control rooms")
        built = [workbook_layouts.build_bays(req)]
    else:
        built = [workbook_layouts.build(req, bool(req.include_all_types))]

    period = f"{fmt_ts(req.from_datetime)} to {fmt_ts(req.to_datetime)}"

    def _store(one_data: bytes, one_name: str, one_report: dict) -> dict:
        """Write one workbook and describe it. Never reports a file it cannot verify."""
        try:
            stored_path = report_store.save(report_store.KIND_EXCEL, one_name, one_data)
        except report_store.ReportStorageError as exc:
            # The workbook built but could not be kept. That is a real failure
            # for a feature whose point is durable storage, so it is reported as
            # one, and the caller must not show a success message.
            logger.error("Workbook could not be stored: %s", exc)
            raise HTTPException(507, detail=str(exc)) from exc
        # Only claim success for a file on disk with the right size.
        try:
            size = os.path.getsize(stored_path)
        except OSError as exc:
            raise HTTPException(507, detail=f"Workbook vanished after writing: {exc}") from exc
        if size != len(one_data):
            raise HTTPException(
                507, detail=f"Workbook was written short: {size} of {len(one_data)} "
                            f"bytes at {stored_path}")
        name = os.path.basename(stored_path)
        report_store.record(name, {
            "category": eq_type,
            "period":   period,
            "rows":     sum(x["records"] for x in one_report["sheets"]),
            "sheets":   [{"name": x["name"], "records": x["records"]}
                         for x in one_report["sheets"]],
        })
        return {
            "filename":     name,
            "path":         stored_path,
            "folder":       os.path.basename(os.path.dirname(stored_path)),
            "directory":    os.path.dirname(stored_path),
            "bytes":        size,
            "group":        one_report.get("group", ""),
            "download_url": f"/api/v1/reports-v2/export/file/excel/{name}",
            "sheets":       one_report["sheets"],
            "quality":      one_report["quality"],
        }

    files = [_store(d, f, r) for d, f, r in built]
    data, filename, report = built[0]
    primary = files[0]
    path, written, stored_name = primary["path"], primary["bytes"], primary["filename"]

    logger.info("Workbook export | layout=%s | %d file(s) | %s | %.0f ms",
                report.get("layout") or
                ("all four types" if req.include_all_types else req.equipment_type),
                len(files), ", ".join(f["filename"] for f in files),
                (time.perf_counter() - t0) * 1000)
    return {
        # Every workbook this export produced. SMB splits by control room, so a
        # selection spanning both gives two; every other report gives one. The
        # single-file fields below describe files[0] and are kept so a caller
        # that predates the split still works.
        "files":        files,
        "file_count":   len(files),
        "filename":     stored_name,
        "path":         path,
        # The folder's own name, so a message about where the report went can be
        # built from what actually happened rather than written out in the UI and
        # left to drift when the folder is renamed.
        "folder":       os.path.basename(os.path.dirname(path)),
        "directory":    os.path.dirname(path),
        "bytes":        written,
        "layout":       report.get("layout", "category"),
        "category":     eq_type,
        "period":       period,
        "download_url": f"/api/v1/reports-v2/export/file/excel/{stored_name}",
        "sheets":       report["sheets"],
        "quality":      report["quality"],
        "errors":       report["errors"],
        "truncated":    report["truncated"],
        "row_budget_per_sheet": report["row_budget_per_sheet"],
        "include_all_types":    report.get("include_all_types", False),
        "generated_at":         report["generated_at"],
    }


@router.get("/export/file/{kind}/{filename}", summary="Download a stored report")
def export_stored_file(kind: str, filename: str):
    """Stream a previously generated report straight off disk.

    Workbooks and CSVs share one folder, so `kind` only decides which extension
    is expected and which media type the response carries.
    """
    if kind not in report_store.KINDS:
        raise HTTPException(404, detail="Unknown report kind")
    try:
        path = report_store.resolve(kind, filename)
    except FileNotFoundError as exc:
        raise HTTPException(404, detail=str(exc)) from exc
    except report_store.ReportStorageError as exc:
        raise HTTPException(507, detail=str(exc)) from exc

    media = ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
             if kind == report_store.KIND_EXCEL else "text/csv; charset=utf-8")
    name = os.path.basename(path)

    def _stream():
        with open(path, "rb") as fh:
            while True:
                chunk = fh.read(64 * 1024)
                if not chunk:
                    return
                yield chunk

    return StreamingResponse(
        _stream(), media_type=media,
        headers={
            "Content-Disposition": f'attachment; filename="{name}"',
            "Access-Control-Expose-Headers": "Content-Disposition",
        },
    )


@router.get("/export/files", summary="Reports already generated and kept on disk")
def export_files(kind: str = Query(default=report_store.KIND_EXCEL),
                 limit: int = Query(default=50, ge=1, le=500)):
    if kind not in report_store.KINDS:
        raise HTTPException(404, detail="Unknown report kind")
    files = report_store.listing(kind, limit)
    for f in files:
        f["download_url"] = f"/api/v1/reports-v2/export/file/{kind}/{f['filename']}"
    return {
        "kind":      kind,
        "directory": report_store.subdir(kind),
        "count":     len(files),
        "files":     files,
    }


# ── Summary ───────────────────────────────────────────────────────────────────
@router.post("/summary")
def get_summary(req: ReportDataRequest, db: Session = Depends(get_db)):
    from app.repositories.reports_repository import EQUIPMENT_REGISTRY, _safe_name
    from sqlalchemy import text

    config   = EQUIPMENT_REGISTRY.get(req.equipment_type, {})
    tag_meta = config.get("tags", {})

    column_names = []
    for tag in req.tags:
        if tag in tag_meta:
            column_names.append(tag)
        else:
            found = next(
                (col for col, m in tag_meta.items() if m["label"] == tag),
                tag
            )
            column_names.append(found)

    for col in column_names:
        if not _safe_name(col):
            raise HTTPException(400, detail=f"Invalid tag: {col}")

    table     = req.equipment_id
    agg_parts = []
    for col in column_names:
        agg_parts.extend([
            f"AVG(CAST([{col}] AS FLOAT)) AS [{col}_avg]",
            f"MIN(CAST([{col}] AS FLOAT)) AS [{col}_min]",
            f"MAX(CAST([{col}] AS FLOAT)) AS [{col}_max]",
            f"SUM(CAST([{col}] AS FLOAT)) AS [{col}_sum]",
        ])

    # record_count and the per-tag SUM both counted a retransmitted poll twice;
    # the AVG was weighted by it. See services/dedup.
    _stats_src = dedup.source(table, column_names,
                              schema_cache.get_columns(db, table) or {},
                              where="TimeCol BETWEEN :from_dt AND :to_dt")
    sql = text(f"""
        SELECT COUNT(*) AS record_count, {', '.join(agg_parts)}
        FROM {_stats_src}
        WHERE TimeCol BETWEEN :from_dt AND :to_dt
    """)
    try:
        row = db.execute(sql, {
            "from_dt": req.from_datetime.strftime("%Y-%m-%d %H:%M:%S"),
            "to_dt":   req.to_datetime.strftime("%Y-%m-%d %H:%M:%S"),
        }).fetchone()
        if not row:
            return {"record_count": 0, "stats": {}}
        stats = {"record_count": row[0]}
        idx   = 1
        for col in column_names:
            label = tag_meta.get(col, {}).get("label", col)
            stats[label] = {
                "avg": round(float(row[idx]),   3) if row[idx]   is not None else None,
                "min": round(float(row[idx+1]), 3) if row[idx+1] is not None else None,
                "max": round(float(row[idx+2]), 3) if row[idx+2] is not None else None,
                "sum": round(float(row[idx+3]), 3) if row[idx+3] is not None else None,
            }
            idx += 4
        return stats
    except Exception as e:
        logger.error(f"Summary error: {e}", exc_info=True)
        raise HTTPException(500, detail=str(e))
