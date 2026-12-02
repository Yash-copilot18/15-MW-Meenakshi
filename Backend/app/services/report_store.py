# app/services/report_store.py
"""
On-disk storage for generated reports.

Every workbook and CSV the Reports module produces is written under one root and
kept there, so a report survives a backend restart and can be downloaded again
later:

    <root>/Meenakshi_Inverter_Report_2026-12-02_10-15-00.xlsx
    <root>/csv/Meenakshi_Inverter_Report_2026-12-02_10-15-00.csv

Workbooks sit directly in the reports folder, so opening the project in File
Explorer shows them without a further click. CSVs keep their own subfolder.
`LEGACY_EXCEL_DIR` is still searched when listing and downloading, so workbooks
written before that layout are not orphaned.

The root is `REPORT_STORAGE_DIR` when set, otherwise `<repo>/reports`. It is
never a temp directory: a temp path would be cleared by the OS, which is exactly
the failure this module exists to prevent.

Nothing here ever overwrites. `unique_path` stamps the name to the second and, if
that name is somehow taken (two exports inside the same second), appends `_2`,
`_3`, … until the name is free; the file is then created with O_EXCL so two
threads racing on the same name cannot both win.
"""

import json
import os
import re
import logging
import threading
from datetime import datetime
from typing import List, Optional

logger = logging.getLogger(__name__)

# The "kind" of a stored report, as the API names it. EXCEL_DIR is "." because a
# workbook sits in the reports folder itself; CSVs go one level down.
EXCEL_DIR = "."
CSV_DIR   = "csv"

# Where workbooks used to go. Read, never written: a report generated before the
# layout changed must still appear in the listing and still download.
LEGACY_EXCEL_DIR = "excel"

# Sidecar index: what a filename alone cannot say - the equipment category, the
# reporting period and the row count. Written when a report is generated, read
# when the listing is built. A file with no entry is still listed, from the
# filesystem, with those fields left empty; nothing is invented for it.
INDEX_FILE = "report_index.json"

# <repo>/Backend/app/services/report_store.py -> <repo>
_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))

# A stored name is only ever one path segment of safe characters. Enforced on the
# way in (when a name is built) and on the way out (when one is requested for
# download), so a crafted filename cannot walk out of the store.
_SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,180}$")

_INDEX_LOCK = threading.Lock()


class ReportStorageError(RuntimeError):
    """Raised when the store cannot be created or written. Never swallowed."""


def root() -> str:
    """Absolute path of the report storage root."""
    configured = (os.getenv("REPORT_STORAGE_DIR") or "").strip()
    return os.path.abspath(configured) if configured else os.path.join(_REPO_ROOT, "reports")


def subdir(kind: str) -> str:
    """Absolute path of the directory a kind is stored in, created if missing."""
    if kind not in (EXCEL_DIR, CSV_DIR, LEGACY_EXCEL_DIR):
        raise ValueError(f"Unknown report kind: {kind!r}")
    path = os.path.abspath(os.path.join(root(), kind))
    try:
        os.makedirs(path, exist_ok=True)
    except OSError as exc:
        # A missing drive, a read-only volume or a denied ACL — the caller must
        # hear about it rather than report a successful export of nothing.
        raise ReportStorageError(
            f"Cannot create the report directory {path}: {exc.strerror or exc}. "
            f"Set REPORT_STORAGE_DIR to a writable location."
        ) from exc
    return path


def stamp(when: Optional[datetime] = None) -> str:
    """YYYY-MM-DD_HH-MM-SS — filename-safe and sorts chronologically."""
    return (when or datetime.now()).strftime("%Y-%m-%d_%H-%M-%S")


def build_name(prefix: str, ext: str, when: Optional[datetime] = None) -> str:
    """`Meenakshi_Report_2026-12-01_16-45-30.xlsx` from ('Meenakshi_Report', 'xlsx')."""
    safe_prefix = re.sub(r"[^A-Za-z0-9._-]", "_", str(prefix)).strip("_") or "Report"
    return f"{safe_prefix}_{stamp(when)}.{ext.lstrip('.')}"


def unique_path(kind: str, filename: str) -> str:
    """An absolute path in `kind` that does not yet exist.

    The caller's filename is kept when it is free. Otherwise a counter is
    inserted before the extension, so an earlier report is never replaced.
    """
    directory = subdir(kind)
    stem, ext = os.path.splitext(filename)
    candidate = os.path.join(directory, filename)
    i = 2
    while os.path.exists(candidate):
        candidate = os.path.join(directory, f"{stem}_{i}{ext}")
        i += 1
    return candidate


def save(kind: str, filename: str, data: bytes) -> str:
    """Write `data` to a fresh file in `kind`. Returns the absolute path.

    O_CREAT | O_EXCL fails rather than truncates, so if another thread created
    the same name between `unique_path` and here, the write is retried on the
    next free name instead of destroying that thread's report.

    O_BINARY matters: without it, Windows opens the descriptor in text mode and
    translates every 0x0A byte to 0x0D 0x0A. An .xlsx is a zip, so that silently
    produced a workbook Excel refused to open ("Bad magic number for central
    directory"). The flag is absent on POSIX, hence the getattr.
    """
    binary = getattr(os, "O_BINARY", 0)
    last: Optional[OSError] = None
    for _ in range(5):
        path = unique_path(kind, filename)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | binary, 0o644)
            try:
                os.write(fd, data)
            finally:
                os.close(fd)
            logger.info("Report saved -> %s (%d bytes)", path, len(data))
            return path
        except FileExistsError as exc:       # lost a race; take the next name
            last = exc
            continue
        except OSError as exc:
            raise ReportStorageError(
                f"Cannot write the report to {path}: {exc.strerror or exc}"
            ) from exc
    raise ReportStorageError(
        f"Could not find a free filename for {filename} in {subdir(kind)}: {last}"
    )


def resolve(kind: str, filename: str) -> str:
    """Absolute path of a stored file, for download. Raises if it is not there.

    The name is checked against `_SAFE_NAME` and the resolved path is required to
    sit directly inside the store, so '..\\..\\.env' and an absolute path are both
    refused before the filesystem is touched.
    """
    name = os.path.basename(str(filename or "").strip())
    if name != str(filename or "").strip() or not _SAFE_NAME.match(name):
        raise FileNotFoundError(f"Invalid report filename: {filename!r}")
    directory = subdir(kind)
    path = os.path.abspath(os.path.join(directory, name))
    if os.path.dirname(path) != os.path.abspath(directory):
        raise FileNotFoundError(f"Invalid report filename: {filename!r}")
    if not os.path.isfile(path):
        # A workbook written under the previous layout still has to download.
        if kind == EXCEL_DIR:
            legacy = os.path.abspath(os.path.join(subdir(LEGACY_EXCEL_DIR), name))
            if os.path.isfile(legacy):
                return legacy
        raise FileNotFoundError(f"No stored report named {name}")
    return path


_EXTENSIONS = {EXCEL_DIR: (".xlsx",), LEGACY_EXCEL_DIR: (".xlsx",), CSV_DIR: (".csv",)}


def index_path() -> str:
    return os.path.join(root(), INDEX_FILE)


def _read_index() -> dict:
    try:
        with open(index_path(), "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except (OSError, json.JSONDecodeError) as exc:
        # The index is a convenience. If it is unreadable the listing still
        # works off the filesystem, which is the authority for what exists.
        logger.warning("Report index unreadable, listing without it: %s", exc)
        return {}


def record(filename: str, meta: dict) -> None:
    """Note what a generated report covers, for the listing to show later."""
    with _INDEX_LOCK:
        data = _read_index()
        data[filename] = meta
        path = index_path()
        tmp = f"{path}.{os.getpid()}.tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2, ensure_ascii=False)
            os.replace(tmp, path)
        except OSError as exc:
            # Losing the sidecar must not lose the report, which is already on
            # disk by this point.
            logger.warning("Could not update the report index: %s", exc)
            try:
                os.remove(tmp)
            except OSError:
                pass


def listing(kind: str, limit: int = 100) -> List[dict]:
    """Stored reports of one kind, newest first.

    Excel spans two directories: the reports folder itself and the `excel/`
    folder earlier reports were written to. Only files with the right extension
    are listed, so the sidecar index and anything else in the folder is ignored.
    """
    directories = ([subdir(EXCEL_DIR), subdir(LEGACY_EXCEL_DIR)]
                   if kind == EXCEL_DIR else [subdir(kind)])
    wanted = _EXTENSIONS.get(kind, ())
    index = _read_index()
    seen: set = set()
    out: List[dict] = []

    for directory in directories:
        try:
            names = os.listdir(directory)
        except OSError as exc:
            logger.warning("Cannot list %s: %s", directory, exc)
            continue
        for name in names:
            if name in seen or not name.lower().endswith(wanted):
                continue
            path = os.path.join(directory, name)
            if not os.path.isfile(path):
                continue
            try:
                st = os.stat(path)
            except OSError:
                continue
            seen.add(name)
            row = {
                "filename":   name,
                "bytes":      st.st_size,
                "created_at": datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"),
                "directory":  directory,
                # Left empty for a report generated before the index existed —
                # the listing says it is unknown rather than guessing.
                "category":   "",
                "period":     "",
                "rows":       None,
                "sheets":     [],
            }
            row.update({k: v for k, v in (index.get(name) or {}).items() if k in row})
            out.append(row)

    out.sort(key=lambda r: r["created_at"], reverse=True)
    return out[:limit]
