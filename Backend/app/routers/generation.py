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
from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.services import generation, report_excel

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


def _book(filename: str, blob: bytes) -> Response:
    return Response(
        content=blob,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"',
                 "X-Report-Filename": filename},
    )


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
