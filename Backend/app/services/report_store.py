# app/services/report_store.py
"""
On-disk storage for generated reports.

Every workbook and CSV the Reports module produces is written under one root and
kept there, so a report survives a backend restart and can be downloaded again
later:

    <root>/excel/Meenakshi_Report_2026-12-01_16-45-30.xlsx
    <root>/csv/Meenakshi_Report_2026-12-01_16-45-30.csv

The root is `REPORT_STORAGE_DIR` when set, otherwise `<repo>/reports`. It is
never a temp directory: a temp path would be cleared by the OS, which is exactly
the failure this module exists to prevent.

Nothing here ever overwrites. `unique_path` stamps the name to the second and, if
that name is somehow taken (two exports inside the same second), appends `_2`,
`_3`, … until the name is free; the file is then created with O_EXCL so two
threads racing on the same name cannot both win.
"""

import os
import re
import logging
from datetime import datetime
from typing import List, Optional

logger = logging.getLogger(__name__)

EXCEL_DIR = "excel"
CSV_DIR   = "csv"

# <repo>/Backend/app/services/report_store.py -> <repo>
_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))

# A stored name is only ever one path segment of safe characters. Enforced on the
# way in (when a name is built) and on the way out (when one is requested for
# download), so a crafted filename cannot walk out of the store.
_SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,180}$")


class ReportStorageError(RuntimeError):
    """Raised when the store cannot be created or written. Never swallowed."""


def root() -> str:
    """Absolute path of the report storage root."""
    configured = (os.getenv("REPORT_STORAGE_DIR") or "").strip()
    return os.path.abspath(configured) if configured else os.path.join(_REPO_ROOT, "reports")


def subdir(kind: str) -> str:
    """Absolute path of the excel/ or csv/ directory, created if missing."""
    if kind not in (EXCEL_DIR, CSV_DIR):
        raise ValueError(f"Unknown report kind: {kind!r}")
    path = os.path.join(root(), kind)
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
        raise FileNotFoundError(f"No stored report named {name}")
    return path


def listing(kind: str, limit: int = 100) -> List[dict]:
    """Stored reports in `kind`, newest first."""
    directory = subdir(kind)
    out: List[dict] = []
    try:
        names = os.listdir(directory)
    except OSError as exc:
        logger.warning("Cannot list %s: %s", directory, exc)
        return out
    for name in names:
        path = os.path.join(directory, name)
        if not os.path.isfile(path):
            continue
        try:
            st = os.stat(path)
        except OSError:
            continue
        out.append({
            "filename":   name,
            "bytes":      st.st_size,
            "created_at": datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"),
        })
    out.sort(key=lambda r: r["created_at"], reverse=True)
    return out[:limit]
