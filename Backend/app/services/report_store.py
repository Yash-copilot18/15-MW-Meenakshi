# app/services/report_store.py
"""
On-disk storage for generated reports.

Everything the Reports module produces is written to ONE flat folder inside the
user's Downloads folder, where they can find it without opening the project:

    %USERPROFILE%/Downloads/15 MW Meenakshi Reports/
        Meenakshi_Inverter_Report_2026-12-02_11-08-38.xlsx
        Meenakshi_ICR1_INVERTER1_Report_2026-12-02_11-08-45.csv
        report_index.json
        saved_reports.json

Workbooks and CSVs sit side by side; there are no per-format and no
per-equipment subfolders. `REPORT_STORAGE_DIR` overrides the location, and the
default is derived from this file's own path, so it resolves the same whatever
directory the backend was started from.

It is never a temp directory: a temp path would be cleared by the OS, which is
the failure this module exists to prevent.

Downloads is resolved through the Shell Known Folder API, so a redirected or
OneDrive-backed Downloads folder is honoured rather than assumed to sit under
the profile. If that call fails, %USERPROFILE%/Downloads is used instead.

This resolves the folder of the account the BACKEND runs as. That is the right
answer while the backend runs as the person using the app, which is how this
installation is started. If it is ever run as a service account, set
REPORT_STORAGE_DIR to an explicit path - otherwise the reports would land in the
service account's profile, where nobody would look for them.

Nothing here ever overwrites. `unique_path` stamps the name to the second and,
if that name is somehow taken, appends `_2`, `_3`, … until it is free; the file
is then created with O_EXCL so two threads racing on one name cannot both win.

Reports written before this layout are still found. `legacy_dirs()` lists the
folders earlier versions wrote to - the project's own `15 MW Meenakshi Reports`,
`reports/`, `reports/excel/` and `reports/csv/` - and they are searched when
listing and downloading. They are READ only; nothing new is ever written there,
and nothing in them is deleted.
"""

import json
import os
import re
import logging
import shutil
import threading
from datetime import datetime
from typing import List, Optional, Tuple

logger = logging.getLogger(__name__)

# The folder reports go in, under the project root.
STORAGE_DIRNAME = "15 MW Meenakshi Reports"

# Logical kinds, as the API names them. Both land in the SAME directory; the kind
# only says which extension a listing filters on and which media type a download
# is served as.
KIND_EXCEL = "excel"
KIND_CSV   = "csv"
KINDS = (KIND_EXCEL, KIND_CSV)

# Kept as aliases so existing callers and tests keep working after the move.
EXCEL_DIR = KIND_EXCEL
CSV_DIR   = KIND_CSV

# A workbook is filed under the equipment it reports on, so the client opens
# one folder and finds that equipment's exports together. Created on startup,
# whether or not anything has been exported yet, so the four are always there.
EQUIPMENT_FOLDERS = ("Inverter", "MFM", "IDT", "SMB")

_EXTENSIONS = {KIND_EXCEL: (".xlsx",), KIND_CSV: (".csv",)}

# Sidecar state, beside the reports it describes.
INDEX_FILE = "report_index.json"
SAVED_FILE = "saved_reports.json"

# <repo>/Backend/app/services/report_store.py -> <repo>
_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))

# A stored name is only ever one path segment of safe characters. Enforced on the
# way in (when a name is built) and on the way out (when one is requested for
# download), so a crafted filename cannot walk out of the store.
_SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,180}$")

_INDEX_LOCK = threading.Lock()
_MIGRATED = False
_MIGRATE_LOCK = threading.Lock()


class ReportStorageError(RuntimeError):
    """Raised when the store cannot be created or written. Never swallowed."""


def _downloads_dir() -> str:
    """The account's Downloads folder, redirection and OneDrive aware."""
    try:
        import ctypes
        from ctypes import wintypes

        class _GUID(ctypes.Structure):
            _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                        ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]

        # FOLDERID_Downloads {374DE290-123F-4565-9164-39C4925E467B}
        fid = _GUID(0x374DE290, 0x123F, 0x4565,
                    (ctypes.c_ubyte * 8)(0x91, 0x64, 0x39, 0xC4, 0x92, 0x5E, 0x46, 0x7B))
        ptr = ctypes.c_wchar_p()
        rc = ctypes.windll.shell32.SHGetKnownFolderPath(
            ctypes.byref(fid), 0, None, ctypes.byref(ptr))
        if rc == 0 and ptr.value:
            path = ptr.value
            ctypes.windll.ole32.CoTaskMemFree(ptr)
            return path
        logger.debug("SHGetKnownFolderPath(Downloads) returned %s", rc)
    except Exception as exc:                                  # noqa: BLE001
        logger.debug("Known-folder Downloads lookup unavailable: %s", exc)

    profile = os.environ.get("USERPROFILE") or os.path.expanduser("~")
    return os.path.join(profile, "Downloads")


def root() -> str:
    """Absolute path of the report storage folder."""
    configured = (os.getenv("REPORT_STORAGE_DIR") or "").strip()
    if configured:
        return os.path.abspath(configured)
    return os.path.abspath(os.path.join(_downloads_dir(), STORAGE_DIRNAME))


def legacy_dirs() -> List[str]:
    """Folders earlier versions wrote to. Searched for reads, never written.

    Empty when REPORT_STORAGE_DIR is set: an explicit storage directory is taken
    to mean exactly that one directory, so an override is self-contained and does
    not quietly list files from the project's own folders.
    """
    if (os.getenv("REPORT_STORAGE_DIR") or "").strip():
        return []
    old = os.path.join(_REPO_ROOT, "reports")
    return [os.path.abspath(p) for p in (
        os.path.join(_REPO_ROOT, STORAGE_DIRNAME),   # when it lived in the project
        old, os.path.join(old, "excel"), os.path.join(old, "csv"),
    )]


def _check_kind(kind: str) -> str:
    if kind not in KINDS:
        raise ValueError(f"Unknown report kind: {kind!r}")
    return kind


def equipment_dir(group: str) -> str:
    """The folder a given equipment type's workbooks are filed in.

    An unknown group falls back to the reports folder itself rather than
    inventing a directory for it.
    """
    name = next((f for f in EQUIPMENT_FOLDERS
                 if f.lower() == str(group or "").strip().lower()), "")
    return os.path.join(root(), name) if name else root()


def ensure_equipment_folders() -> List[str]:
    """Create the four equipment folders if they are missing. Returns their paths."""
    made = []
    for name in EQUIPMENT_FOLDERS:
        path = os.path.join(root(), name)
        try:
            os.makedirs(path, exist_ok=True)
            made.append(path)
        except OSError as exc:
            logger.warning("Could not create %s: %s", path, exc)
    return made


def subdir(kind: str = KIND_EXCEL, group: str = "") -> str:
    """The directory a kind is stored in.

    A workbook goes in its equipment's folder when `group` names one. Every
    other report, CSVs included, stays in the reports folder itself - no
    folders beyond the four equipment ones.
    """
    _check_kind(kind)
    base = root()
    path = equipment_dir(group) if (kind == KIND_EXCEL and group) else base
    for target in ({base, path} if path != base else {base}):
        try:
            os.makedirs(target, exist_ok=True)
        except OSError as exc:
            # A missing drive, a read-only volume or a denied ACL — the caller
            # must hear about it rather than report a successful export of
            # nothing.
            raise ReportStorageError(
                f"Cannot create the report directory {target}: {exc.strerror or exc}. "
                f"Set REPORT_STORAGE_DIR to a writable location."
            ) from exc
    # The sidecars live beside the folders, in the reports root, never inside an
    # equipment folder.
    _migrate_sidecars(base)
    return path


def _migrate_sidecars(new_root: str) -> None:
    """Carry the two sidecar JSON files over from the previous reports folder.

    `saved_reports.json` holds the user's saved report configurations and
    `report_index.json` what each generated report covers. Both used to live in
    the old folder; without this, moving the storage folder would make the Save
    list look empty. They are MOVED, not copied, so the two copies cannot drift
    apart, and only when the new folder does not already have one. Report files
    themselves are left exactly where they are.
    """
    global _MIGRATED
    if _MIGRATED:
        return
    with _MIGRATE_LOCK:
        if _MIGRATED:
            return
        _MIGRATED = True
        previous = [os.path.join(_REPO_ROOT, STORAGE_DIRNAME),
                    os.path.join(_REPO_ROOT, "reports")]
        for old_root in previous:
            if os.path.abspath(old_root) == os.path.abspath(new_root):
                continue
            for name in (SAVED_FILE, INDEX_FILE):
                src, dst = os.path.join(old_root, name), os.path.join(new_root, name)
                if os.path.isfile(src) and not os.path.exists(dst):
                    try:
                        shutil.move(src, dst)
                        logger.info("Moved %s into %s", name, new_root)
                    except OSError as exc:
                        logger.warning("Could not move %s: %s", name, exc)


def stamp(when: Optional[datetime] = None) -> str:
    """YYYY-MM-DD_HH-MM-SS — filename-safe and sorts chronologically."""
    return (when or datetime.now()).strftime("%Y-%m-%d_%H-%M-%S")


def build_name(prefix: str, ext: str, when: Optional[datetime] = None) -> str:
    """`Meenakshi_Report_2026-12-02_11-08-38.xlsx` from ('Meenakshi_Report', 'xlsx')."""
    safe_prefix = re.sub(r"[^A-Za-z0-9._-]", "_", str(prefix)).strip("_") or "Report"
    return f"{safe_prefix}_{stamp(when)}.{ext.lstrip('.')}"


def unique_path(kind: str, filename: str, group: str = "") -> str:
    """An absolute path in the store that does not yet exist.

    The caller's filename is kept when it is free. Otherwise a counter is
    inserted before the extension, so an earlier report is never replaced.
    """
    directory = subdir(kind, group)
    stem, ext = os.path.splitext(filename)
    candidate = os.path.join(directory, filename)
    i = 2
    while os.path.exists(candidate):
        candidate = os.path.join(directory, f"{stem}_{i}{ext}")
        i += 1
    return candidate


def save(kind: str, filename: str, data: bytes, group: str = "") -> str:
    """Write `data` to a fresh file in the store. Returns the absolute path.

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
        path = unique_path(kind, filename, group)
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
        f"Could not find a free filename for {filename} in {subdir(kind, group)}: {last}"
    )


def _safe_basename(filename: str) -> str:
    """One path segment of safe characters, or raise.

    '..\\..\\.env' and an absolute path are both refused before the filesystem is
    touched.
    """
    raw = str(filename or "").strip()
    name = os.path.basename(raw)
    if name != raw or not _SAFE_NAME.match(name):
        raise FileNotFoundError(f"Invalid report filename: {filename!r}")
    return name


def resolve(kind: str, filename: str) -> str:
    """Absolute path of a stored file, for download. Raises if it is not there.

    The store is searched first, then the folders earlier versions wrote to, so a
    report generated before the move still downloads.
    """
    _check_kind(kind)
    name = _safe_basename(filename)
    for directory in _search_dirs(kind):
        path = os.path.abspath(os.path.join(directory, name))
        if os.path.dirname(path) != os.path.abspath(directory):
            continue
        if os.path.isfile(path):
            return path
    raise FileNotFoundError(f"No stored report named {name}")


def _search_dirs(kind: str) -> List[str]:
    """Every directory a stored report of this kind may be in, newest layout first.

    A workbook now lives in its equipment's folder, but earlier ones sit in the
    reports folder itself and older ones still in the project. All are searched,
    so nothing that was ever exported becomes unreachable.
    """
    base = subdir(kind)
    if kind != KIND_EXCEL:
        return [base] + legacy_dirs()
    return ([base]
            + [os.path.join(root(), name) for name in EQUIPMENT_FOLDERS]
            + legacy_dirs())


def index_path() -> str:
    return os.path.join(subdir(KIND_EXCEL), INDEX_FILE)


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
    """Note what a generated report covers, for a listing to show later."""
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

    The store and the legacy folders are all searched. Only files with the right
    extension are listed, so the two sidecar JSON files — and a CSV when the kind
    is Excel — are left out even though they share the folder.
    """
    _check_kind(kind)
    wanted = _EXTENSIONS[kind]
    index = _read_index()
    seen: set = set()
    out: List[dict] = []

    for directory in _search_dirs(kind):
        try:
            names = os.listdir(directory)
        except OSError:
            continue                      # a legacy folder that no longer exists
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
