# app/routers/saved_reports.py
"""
The Save action on Report Automation: store a report *configuration* so it can be
re-opened and re-run later.

Persistence is a single JSON file in the report store
(`<root>/saved_reports.json`), not a database table — no schema change was
approved, and a handful of saved selections does not need one. The file survives a
restart for the same reason the generated workbooks do: it is on disk, under the
project, never in a temp directory.

What is stored is the configuration only — name, equipment type, identifiers,
tags, date range, interval, aggregation and the creation timestamp. No readings
are copied, so a saved report always re-runs against current historian data.

Writes are serialised with a lock and committed by atomic replace, so two
simultaneous saves cannot leave a half-written file behind.
"""

import json
import logging
import os
import threading
import uuid
from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field

from app.services import report_store

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/saved-reports", tags=["Saved Reports"])

# How many configurations may be kept. The page reads this from the API rather
# than hardcoding it, and refuses the Save button once the limit is reached.
MAX_SAVED = int(os.getenv("MAX_SAVED_REPORTS", "50"))

_LOCK = threading.Lock()
_FILE = report_store.SAVED_FILE


class SavedReportIn(BaseModel):
    name:           str = Field(..., min_length=1, max_length=120)
    equipment_type: str = Field(..., min_length=1)
    equipment_ids:  List[str] = Field(default_factory=list)
    tags:           List[str] = Field(default_factory=list)
    from_date:      Optional[str] = None
    to_date:        Optional[str] = None
    interval:       Optional[str] = None
    agg_function:   Optional[str] = None
    page_size:      Optional[int] = None


def _path() -> str:
    # Beside the generated reports, in the same configurable folder. Going
    # through report_store.subdir means the folder is created and the sidecar is
    # carried over from a previous storage location by the same code the exports
    # use — there is no second notion of where reports live.
    return os.path.join(report_store.subdir(report_store.KIND_EXCEL), _FILE)


def _load() -> List[dict]:
    try:
        with open(_path(), "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, list) else []
    except FileNotFoundError:
        return []
    except (OSError, json.JSONDecodeError) as exc:
        # A corrupt file must not look like "no saved reports" and then be
        # overwritten; refuse instead, so the file can be inspected.
        logger.error("Saved reports file unreadable: %s", exc)
        raise HTTPException(500, detail=f"Saved reports file unreadable: {exc}") from exc


def _store(items: List[dict]) -> None:
    path = _path()
    tmp = f"{path}.{os.getpid()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(items, fh, indent=2, ensure_ascii=False)
        os.replace(tmp, path)            # atomic on Windows and POSIX alike
    except OSError as exc:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise HTTPException(507, detail=f"Cannot write saved reports: {exc}") from exc


@router.get("", summary="Every saved report configuration")
def list_saved():
    return _load()


@router.get("/count", summary="How many configurations are saved, and the allowance")
def saved_count():
    n = len(_load())
    remaining = max(MAX_SAVED - n, 0)
    return {
        "count": n,
        "max": MAX_SAVED,
        "remaining": remaining,
        "limit_reached": remaining == 0,
        "message": (f"Maximum limit of {MAX_SAVED} saved reports reached. "
                    f"Delete one before saving another." if remaining == 0 else ""),
    }


@router.post("", status_code=status.HTTP_201_CREATED, summary="Save the current configuration")
def create_saved(payload: SavedReportIn):
    with _LOCK:
        items = _load()
        if len(items) >= MAX_SAVED:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                detail=f"Maximum limit of {MAX_SAVED} saved reports reached. "
                       f"Delete one before saving another.")
        name = payload.name.strip()
        if any(str(i.get("name", "")).strip().lower() == name.lower() for i in items):
            raise HTTPException(status.HTTP_409_CONFLICT,
                                detail=f"A saved report named “{name}” already exists.")
        record = {
            "id": uuid.uuid4().hex,
            **payload.model_dump(),
            "name": name,
            "created_at": datetime.now().isoformat(timespec="seconds"),
        }
        items.append(record)
        _store(items)
    logger.info("Saved report configuration %s (%s, %d equipment, %d tags)",
                record["id"], record["equipment_type"],
                len(record["equipment_ids"]), len(record["tags"]))
    return record


@router.get("/{report_id}", summary="One saved report configuration")
def get_saved(report_id: str):
    for item in _load():
        if item.get("id") == report_id:
            return item
    raise HTTPException(404, detail="No saved report with that id")


@router.put("/{report_id}", summary="Replace a saved report configuration")
def update_saved(report_id: str, payload: SavedReportIn):
    with _LOCK:
        items = _load()
        for i, item in enumerate(items):
            if item.get("id") == report_id:
                items[i] = {**item, **payload.model_dump(), "name": payload.name.strip(),
                            "updated_at": datetime.now().isoformat(timespec="seconds")}
                _store(items)
                return items[i]
    raise HTTPException(404, detail="No saved report with that id")


@router.delete("/{report_id}", summary="Delete a saved report configuration")
def delete_saved(report_id: str):
    with _LOCK:
        items = _load()
        kept = [i for i in items if i.get("id") != report_id]
        if len(kept) == len(items):
            raise HTTPException(404, detail="No saved report with that id")
        _store(kept)
    return {"deleted": report_id}
