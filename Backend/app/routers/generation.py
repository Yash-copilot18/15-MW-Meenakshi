# app/routers/generation.py
"""
Generation reports - daily, monthly and yearly, per inverter.

Every figure comes from `app.services.generation`, which is the one place the
archive is counted; see that module for why a day is integrated rather than
read off the TODAY_GENERATION maximum.

Dates leave here in the same shape they take in the workbooks and the CSV -
DD-MM-YYYY - by going through `report_excel`, so the page, the export and the
API cannot disagree about what a date looks like.
"""

import logging
import os
from calendar import monthrange
from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.services import dgr_sheet, generation, report_excel, report_store

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/generation", tags=["Generation Reports"])


def _stamp(value) -> str:
    """A date as the reports write it."""
    parsed = report_excel.as_datetime(value)
    return parsed.strftime(report_excel.DATE_FORMAT) if parsed else ""


@router.get("/years", summary="Years the archive carries")
def get_years(db: Session = Depends(get_db)):
    return {"years": generation.available_years(db)}


@router.get("/months", summary="Months of a year the archive carries")
def get_months(year: int = Query(..., ge=2000, le=2100),
               db: Session = Depends(get_db)):
    months = generation.available_months(db, year)
    return {
        "year": year,
        "months": [{"month": m, "name": generation.MONTHS[m - 1]} for m in months],
    }


@router.get("/daily", summary="Daily Generation Report")
def get_daily(date_: str = Query(None, alias="date",
                                 description="YYYY-MM-DD or DD-MM-YYYY; "
                                             "defaults to the newest archived day"),
              db: Session = Depends(get_db)):
    when = date_ or _latest_day(db)
    body = generation.daily_report(db, when)
    body["date_display"] = _stamp(body["date"])
    return body


@router.get("/monthly", summary="Monthly Generation Report")
def get_monthly(month: int = Query(..., ge=1, le=12),
                year: int = Query(..., ge=2000, le=2100),
                db: Session = Depends(get_db)):
    body = generation.monthly_report(db, month, year)
    for row in body["days"]:
        row["date_display"] = _stamp(row["date"])
    return body


@router.get("/yearly", summary="Yearly Generation Report")
def get_yearly(year: int = Query(..., ge=2000, le=2100),
               db: Session = Depends(get_db)):
    return generation.yearly_report(db, year)


# ── Excel ────────────────────────────────────────────────────────────────────

@router.get("/daily/excel", summary="Daily Generation Report as a workbook")
def daily_excel(date_: str = Query(None, alias="date"),
                db: Session = Depends(get_db)):
    from app.services import generation_excel
    when = date_ or _latest_day(db)
    body = generation.daily_report(db, when)
    return _book(*generation_excel.daily_workbook(body))


@router.get("/monthly/excel", summary="Monthly Generation Report as a workbook")
def monthly_excel(month: int = Query(..., ge=1, le=12),
                  year: int = Query(..., ge=2000, le=2100),
                  db: Session = Depends(get_db)):
    from app.services import generation_excel
    body = generation.monthly_report(db, month, year)
    return _book(*generation_excel.monthly_workbook(body))


@router.get("/yearly/excel", summary="Yearly Generation Report as a workbook")
def yearly_excel(year: int = Query(..., ge=2000, le=2100),
                 db: Session = Depends(get_db)):
    from app.services import generation_excel
    body = generation.yearly_report(db, year)
    return _book(*generation_excel.yearly_workbook(body))


# ─────────────────────────────────────────────────────────────────────────────
# The parameter sheet: every archived tag, one row per period
# ─────────────────────────────────────────────────────────────────────────────
@router.get("/sheet/daily", summary="DGR parameter sheet - one row, one day")
def sheet_daily(date_: str = Query(None, alias="date"),
                db: Session = Depends(get_db)):
    when = report_excel.as_datetime(date_ or _latest_day(db))
    if when is None:
        raise HTTPException(400, "Unreadable date.")
    day = when.date()
    return dgr_sheet.sheet(dgr_sheet.day_rows(db, day, day),
                           "Daily Generation Report", day, day, db)


@router.get("/sheet/monthly", summary="DGR parameter sheet - a row for each day")
def sheet_monthly(month: Optional[int] = Query(None, ge=1, le=12),
                  year: Optional[int] = Query(None, ge=2000, le=2100),
                  db: Session = Depends(get_db)):
    month, year = _default_period(db, month, year)
    rows = dgr_sheet.month_rows(db, month, year)
    last = monthrange(year, month)[1]
    return dgr_sheet.sheet(rows, f"Monthly Generation Report - "
                                 f"{generation.MONTHS[month - 1]} {year}",
                           date(year, month, 1), date(year, month, last), db,
                           show_time=False)


@router.get("/sheet/yearly", summary="DGR parameter sheet - twelve rows")
def sheet_yearly(year: Optional[int] = Query(None, ge=2000, le=2100),
                 db: Session = Depends(get_db)):
    _, year = _default_period(db, None, year)
    return dgr_sheet.sheet(dgr_sheet.year_rows(db, year),
                           f"Yearly Generation Report - {year}",
                           date(year, 1, 1), date(year, 12, 31), db)


@router.get("/sheet/daily/excel", summary="Parameter sheet for a day as a workbook")
def sheet_daily_excel(date_: str = Query(None, alias="date"),
                      save_only: bool = Query(
                          False,
                          description="File the workbook in the plant's reports folder and answer with its path, instead of downloading it."),
                      db: Session = Depends(get_db)):
    from app.services import generation_excel
    body = sheet_daily(date_, db)
    return _book(*generation_excel.sheet_workbook(body, "DGR"),
                 meta=_sheet_meta(body, "DGR"), group="DGR", save_only=save_only)


@router.get("/sheet/monthly/excel", summary="Parameter sheet for a month as a workbook")
def sheet_monthly_excel(month: Optional[int] = Query(None, ge=1, le=12),
                      save_only: bool = Query(
                          False,
                          description="File the workbook in the plant's reports folder and answer with its path, instead of downloading it."),
                        year: Optional[int] = Query(None, ge=2000, le=2100),
                        db: Session = Depends(get_db)):
    from app.services import generation_excel
    body = sheet_monthly(month, year, db)
    return _book(*generation_excel.sheet_workbook(body, "MGR"),
                 meta=_sheet_meta(body, "MGR"), group="MGR", save_only=save_only)


@router.get("/sheet/yearly/excel", summary="Parameter sheet for a year as a workbook")
def sheet_yearly_excel(year: Optional[int] = Query(None, ge=2000, le=2100),
                      save_only: bool = Query(
                          False,
                          description="File the workbook in the plant's reports folder and answer with its path, instead of downloading it."),
                       db: Session = Depends(get_db)):
    from app.services import generation_excel
    body = sheet_yearly(year, db)
    return _book(*generation_excel.sheet_workbook(body, "YGR"),
                 meta=_sheet_meta(body, "YGR"), group="YGR", save_only=save_only)


def _book(filename: str, blob: bytes, meta: Optional[dict] = None,
          group: str = "", save_only: bool = False):
    """Send the workbook to the browser, and keep a copy in the plant's folder.

    These exports used to stream and nothing more, so the only copy was whatever
    the browser dropped loose in Downloads, mixed in with everything else the
    machine had downloaded. They now land beside every other report this plant
    produces, in `Downloads/15 MW Meenakshi Reports/` - the same folder the
    Reports module writes to, not a second one of their own.

    Each report gets its own subfolder - `DGR`, `MGR`, `YGR` - beside the
    equipment ones, because a plant produces a DGR every day and they are hard
    to pick out of a folder holding every other export too. The folders are
    created on startup, so they are there before the first export.

    A workbook with no `group` still goes in the reports folder itself. The
    fallback in `report_store.equipment_dir` is silent, so a group it does not
    recognise files the report one level up rather than failing - which is why
    `report_store.SHEET_FOLDERS` and the `kind` passed here have to agree.

    A failure to store does NOT fail the download. The Reports module answers
    507 when it cannot keep a workbook, because durable storage is the whole
    point of that endpoint; here the point is the file in the operator's hands,
    and refusing to hand it over because the server could not also file a copy
    would be the worse failure. It is logged, and `X-Report-Stored` says plainly
    whether the copy was kept, so nothing has to assume it was.

    By default the workbook is also sent to the browser. `save_only` files it
    and answers with WHERE it went instead of the bytes, so the browser never
    starts a download and never leaves its own copy loose in Downloads beside
    the filed one. That second copy was the whole complaint: two identical
    workbooks, and the untidy one is the one the operator opens.

    The cost of `save_only` is worth stating: the file is written on the machine
    running this backend. Someone opening the dashboard from a DIFFERENT
    computer gets the confirmation but no file of their own - they have to reach
    the plant folder over the network or on the machine itself. For the plant PC
    this is exactly right; for a remote operator it is not.
    """
    stored = ""
    why = ""
    try:
        # replace=True: one file per report. Re-exporting a date replaces that
        # date's workbook instead of adding `_2`, `_3` beside it.
        stored = report_store.save(report_store.KIND_EXCEL, filename, blob,
                                   group=group, replace=bool(group))
        if meta:
            report_store.record(os.path.basename(stored), meta)
    except report_store.ReportStorageError as exc:
        why = str(exc)
        logger.error("Generation workbook %s could not be stored: %s", filename, exc)

    if save_only:
        if not stored:
            # Nothing was downloaded and nothing was kept: there is no copy of
            # this report anywhere. That is a failure, and saying "saved" would
            # be a lie, so it is reported as one.
            # The reason reaches the screen. "See the server log" is no use to
            # an operator who cannot read it, and the commonest cause here -
            # the workbook being open in Excel - is something only they can fix.
            raise HTTPException(
                507, detail=why or f"{filename} could not be saved.")
        return JSONResponse({
            "filename":  os.path.basename(stored),
            "directory": os.path.dirname(stored),
            "path":      stored,
            "bytes":     len(blob),
        })

    return Response(
        content=blob,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"',
                 "X-Report-Filename": filename,
                 "X-Report-Stored": os.path.basename(stored) if stored else "",
                 "X-Report-Directory": os.path.dirname(stored) if stored else ""},
    )


def _sheet_meta(body: dict, kind: str) -> dict:
    """What the Reports listing shows about a stored parameter sheet."""
    rows = body.get("rows") or []
    return {
        "category": kind,
        "period":   f"{body.get('from', '')} to {body.get('to', '')}",
        "rows":     len(rows),
        "sheets":   [{"name": f"{kind} Sheet", "records": len(rows)}],
    }


def _default_period(db: Session, month: Optional[int], year: Optional[int]):
    """Fill in a month and a year the caller did not give.

    Both used to be required, so a page that had not yet loaded its dropdowns
    sent `year=null` and got a 422 with an empty sheet behind it. The newest
    archived period is the same answer the daily sheet already defaults to,
    and it is the one a plant wants on opening: this month, this year.
    """
    if month and year:
        return month, year
    newest = report_excel.as_datetime(_latest_day(db))
    if newest is None:                      # nothing archived at all
        today = date.today()
        return month or today.month, year or today.year
    return month or newest.month, year or newest.year


def _latest_day(db: Session) -> str:
    """The newest day the archive holds - what the page opens on.

    Today's date is not a safe default: this historian last wrote on
    2026-12-01, so opening on the calendar's today would show an empty report
    and read as a plant that stopped.
    """
    from sqlalchemy import text
    from app import site
    newest = db.execute(text(
        f"SELECT CAST(MAX([LocalCol]) AS DATE) "
        f"FROM [dbo].[{site.DGR_TABLE}] WITH (NOLOCK)"
    )).scalar()
    if newest is None:
        raise HTTPException(404, detail="The archive holds no generation data.")
    return (newest if isinstance(newest, date) else newest).isoformat()
