"""How old the plant's data is.

A dashboard that polls every eight seconds looks alive whether or not the
plant is still reporting. If the SCADA link drops, every query still returns
the last row the historian wrote, and the page redraws it as confidently as it
redrew the real thing a minute earlier - "Today's Energy 28.67 MWh" for a day
that ended a fortnight ago, with nothing on screen to say so.

So every live endpoint reports when the plant last wrote, and the page shows
it. This is about the age of the DATA, not the age of the REQUEST: the browser
knowing it fetched two seconds ago is exactly the thing that makes stale
readings look current.

Read-only: one `SELECT TOP 1 ... ORDER BY TimeCol DESC` against the table the
caller names, with (NOLOCK), like every other query here.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Optional

from sqlalchemy import text
from sqlalchemy.orm import Session

from app import site
from app.services import report_excel

logger = logging.getLogger(__name__)

# The historian writes every minute. Five of them missing is a feed that has
# stopped rather than a sample that ran late.
STALE_AFTER_S = 300


def last_written(db: Session, table: Optional[str] = None) -> Optional[datetime]:
    """When the newest row in `table` was stamped, or None if it is empty."""
    name = table or site.DGR_TABLE
    try:
        return db.execute(text(
            f"SELECT TOP 1 [LocalCol] FROM [dbo].[{name}] WITH (NOLOCK) "
            f"ORDER BY [LocalCol] DESC"
        )).scalar()
    except Exception:                                   # noqa: BLE001
        logger.warning("Could not read the age of %s.", name, exc_info=True)
        return None


def report(db: Session, table: Optional[str] = None) -> dict:
    """The freshness block every live endpoint carries.

    `live` is False when the feed has stopped, and `age_seconds` says by how
    much, so the page can say "no data for 3 hours" rather than drawing an
    hours-old figure as though it had just arrived.
    """
    newest = last_written(db, table)
    if newest is None:
        return {"as_of": None, "as_of_display": None,
                "age_seconds": None, "live": False}

    age = max((datetime.now() - newest).total_seconds(), 0.0)
    return {
        "as_of":         newest.isoformat(timespec="seconds"),
        "as_of_display": newest.strftime(report_excel.TS_FORMAT),
        "age_seconds":   round(age),
        "live":          age <= STALE_AFTER_S,
    }
