# app/services/report_excel.py
"""
Single, shared Excel export service for the Reports module.

Every /export/excel path funnels through here — there is exactly ONE professional
sheet renderer and ONE workbook builder, so formatting never drifts and there are
no duplicate export code paths.

Design:
  • XlsxWriter in `constant_memory` mode — formats are created once and reused,
    rows stream to a temp buffer (low memory) even for hundreds of worksheets.
  • `build_workbook()` consumes a GENERATOR of sheet-specs. Each producer fetches
    one unit's data at a time and yields a spec, so only one sheet's rows are ever
    held in memory (req: stream rows directly into Excel).
  • Producers:
      - `iter_equipment_sheets`  → one worksheet per equipment (Inverter_01 …)
      - the String Combiner producer (smb_excel) → one worksheet per SMB
    both render through `write_report_sheet`, so the layout is identical.

Layout (per sheet): company header, report title, metadata block, bold/centered
unit-labelled headers, zebra data rows, borders, frozen header, auto-fit
columns, DD-MM-YYYY HH:MM:SS timestamps, 3-decimal numbers. No autofilter: a
dropdown on every heading can hide records from the next reader of the file.
"""

import io
import re
import os
import struct
import time
import logging
from datetime import date, datetime
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Callable, Dict, Iterable, List, Optional, Tuple

import xlsxwriter

from app.database.session import SessionLocal
from app.repositories.reports_repository import ReportsRepository
from app.services import intervals

logger = logging.getLogger(__name__)

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

# The title written at A1 of every worksheet: the plant's name and nothing else.
# Taken from the site identity rather than written out, so one installation
# cannot ship another plant's name on its reports - which is exactly what
# happened before this line.
from app import site as _site
COMPANY_TITLE = _site.SITE_NAME

_MAX_ROWS      = 10_000     # per-sheet row cap (bounds memory / matches preview export)
_FETCH_WORKERS = 5          # concurrent equipment fetches


# ── Faster .xlsx packaging ───────────────────────────────────────────────────
# XlsxWriter hard-codes the zip container to zlib's DEFAULT level (6). On the very
# large raw exports (hundreds of MB of worksheet XML) the final compression at
# wb.close() is a measurable slice of wall time. Measured on this machine for one
# full-width tracker sheet (20k rows × 750 cols): close() 7.8s @ L6 → 2.9s @ L2
# (~2.7× faster), and every UNZIPPED part — worksheet XML, styles, workbook, theme:
# all data, formatting and layout — stays byte-for-byte identical (verified by
# SHA-1 of every member). The workbook Excel opens is unchanged; only the container
# is slightly larger (~15%). Installed ONCE, process-wide (never toggled at runtime,
# so it is thread-safe) and inherited by ProcessPool export workers on re-import.
_XLSX_COMPRESSLEVEL = 2

def _install_fast_zip(level: int = _XLSX_COMPRESSLEVEL) -> None:
    import xlsxwriter.workbook as _wbmod
    from zipfile import ZipInfo as _ZipInfo
    if getattr(_wbmod.ZipFile, "_fast_zip_installed", False):
        return                                   # already installed in this process
    _Base = _wbmod.ZipFile

    class _FastZipFile(_Base):
        _fast_zip_installed = True

        def __init__(self, *args, **kwargs):
            # Disk path: XlsxWriter adds members with ZipFile.write(), which honours
            # the container-level compresslevel.
            kwargs.setdefault("compresslevel", level)
            super().__init__(*args, **kwargs)

        def writestr(self, zinfo_or_arcname, data, *args, **kwargs):
            # in_memory path: members are added with writestr() and an explicit
            # ZipInfo, which ignores the container compresslevel — so pin it on the
            # member itself. Never override a level a caller set deliberately.
            if isinstance(zinfo_or_arcname, _ZipInfo) and zinfo_or_arcname._compresslevel is None:
                zinfo_or_arcname._compresslevel = level
            return super().writestr(zinfo_or_arcname, data, *args, **kwargs)

    _wbmod.ZipFile = _FastZipFile

_install_fast_zip()

# ── Palette — clean white/black corporate theme (printer-friendly) ───────────
BLACK    = "#000000"     # every title, header and data value
WHITE    = "#FFFFFF"     # sheet / primary row background
GRAY_HDR = "#F2F2F2"     # section + table header fill
ROW_ALT  = "#FAFAFA"     # alternating data row
BORDER   = "#000000"     # thin black table borders

_INVALID_SHEET = set(r":\/?*[]")

# ── Dates read DD-MM-YYYY, everywhere ────────────────────────────────────────
# The header's date range, the timestamp column and the stamp under the table
# all come from here, so one worksheet cannot show a date one way and the next
# another. The Excel number formats are the same shapes in Excel's own
# notation, applied to real serial dates.
DATE_FORMAT     = "%d-%m-%Y"
TS_FORMAT       = "%d-%m-%Y %H:%M:%S"
DATE_NUM_FORMAT = "dd-mm-yyyy"
TS_NUM_FORMAT   = "dd-mm-yyyy hh:mm:ss"


# ── Formatting helpers ───────────────────────────────────────────────────────
def make_formats(wb) -> Dict:
    """Every cell format created once and reused across all sheets/cells."""
    base = {"border": 1, "border_color": BORDER}

    def data(align, bg, num=False, num_format=None):
        d = {"font_name": "Calibri", "font_size": 9, "font_color": BLACK,
             "align": align, "valign": "vcenter", "bg_color": bg, **base}
        if num:
            d["num_format"] = "#,##0.000"
        if num_format:
            d["num_format"] = num_format
        return wb.add_format(d)

    return {
        # Report title — bold 16pt black, LEFT-aligned at the top-left (Column A), no fill.
        # Left-aligned so it always starts at A1 and never drifts toward the middle/right no
        # matter how many columns the report has.
        "title": wb.add_format({"font_name": "Calibri", "font_size": 16, "bold": True,
                                "font_color": BLACK, "align": "left", "valign": "vcenter"}),
        "subtitle": wb.add_format({"font_name": "Calibri", "font_size": 11, "bold": True,
                                   "font_color": BLACK, "align": "left", "valign": "vcenter"}),
        # The three bordered header rows. The plant line is sized per sheet (see
        # `plant_line_format`), so only the fixed ones are built here.
        "logo_box": wb.add_format({"valign": "vcenter", "align": "center", **base}),
        "report_title": wb.add_format({"font_name": "Calibri", "font_size": 12, "bold": True,
                                       "font_color": BLACK, "align": "left",
                                       "valign": "vcenter", "indent": 1, **base}),
        "date_range": wb.add_format({"font_name": "Calibri", "font_size": 11, "bold": True,
                                     "font_color": BLACK, "align": "left",
                                     "valign": "vcenter", "indent": 1, **base}),
        # Section band (e.g. "SMB1") — light gray fill, bold black text.
        "section": wb.add_format({"font_name": "Calibri", "font_size": 11, "bold": True,
                                  "font_color": BLACK, "bg_color": GRAY_HDR,
                                  "align": "left", "valign": "vcenter", **base}),
        # The same band, right-aligned, for the FIGURES on a section/total row.
        # A total written with "section" sat at the left of a column whose data
        # is right-aligned, so the one number a reader goes looking for was the
        # one that did not line up with the column it totals.
        "section_num": wb.add_format({"font_name": "Calibri", "font_size": 11, "bold": True,
                                      "font_color": BLACK, "bg_color": GRAY_HDR,
                                      "align": "right", "valign": "vcenter", **base}),
        # Metadata — plain black label/value, left-aligned, no fill or border.
        "meta_lbl": wb.add_format({"font_name": "Calibri", "font_size": 9, "bold": True,
                                   "font_color": BLACK, "align": "left", "valign": "vcenter"}),
        "meta": wb.add_format({"font_name": "Calibri", "font_size": 9, "font_color": BLACK,
                               "align": "left", "valign": "vcenter"}),
        # Column headers — light gray fill, bold black, thin black border.
        "hdr": wb.add_format({"font_name": "Calibri", "bold": True, "font_color": BLACK,
                              "bg_color": GRAY_HDR, "align": "center", "valign": "vcenter",
                              "text_wrap": True, **base}),
        "foot": wb.add_format({"font_name": "Calibri", "font_size": 8, "font_color": BLACK,
                               "align": "left", "valign": "vcenter"}),
        # A note under the table - the export's own generation time. Bold and
        # at the data's size so it reads as a caption, not as a row.
        "under_table": wb.add_format({"font_name": "Calibri", "font_size": 10, "bold": True,
                                      "font_color": BLACK, "align": "left",
                                      "valign": "vcenter"}),
        "nodata": wb.add_format({"font_name": "Calibri", "bold": True, "font_color": BLACK,
                                 "bg_color": WHITE, "align": "left", "valign": "vcenter", **base}),
        # Data rows alternate white / #FAFAFA; numbers right, text left.
        # The timestamp column holds real dates, so it carries a DATE format
        # rather than being pre-rendered into a string.
        "ts_even": data("left", WHITE,   num_format=TS_NUM_FORMAT),
        "ts_odd":  data("left", ROW_ALT, num_format=TS_NUM_FORMAT),
        "num_even": data("right", WHITE, num=True), "num_odd": data("right", ROW_ALT, num=True),
        "int_even": data("right", WHITE), "int_odd": data("right", ROW_ALT),
        "txt_even": data("left", WHITE),  "txt_odd": data("left", ROW_ALT),
        # The em-dash stands in for a READING, and readings are right-aligned.
        # Centring it broke every column that had both: in a yearly sheet the
        # nine months with no data sat mid-cell while the three with data hugged
        # the right edge, so the column read as ragged rather than as a column
        # with gaps in it. Right-aligned, a dash falls exactly where its number
        # would have been.
        "na_even": data("right", WHITE), "na_odd": data("right", ROW_ALT),
    }


def _under_table_line(ws, row: int, last_col: int, text: str, cell_fmt) -> None:
    """The closing stamp, merged across the table's own width.

    Written into column A alone it overflowed into the neighbouring cells, so
    on a narrow first column it broke mid-phrase across the gridline.
    merge_range refuses a single cell, hence the fallback.
    """
    if last_col > 0:
        ws.merge_range(row, 0, row, last_col, text, cell_fmt)
    else:
        ws.write(row, 0, text, cell_fmt)


def as_datetime(val):
    """A real datetime, or None when the value is not one.

    None rather than a guess: a timestamp this cannot read is written as the
    text it already is, so a reading never turns into a date it was not.
    xlsxwriter has no timezone in a serial date, so an aware value is reduced
    to its own wall clock rather than silently shifted to UTC.
    """
    if not val:
        return None
    if isinstance(val, datetime):
        return val.replace(tzinfo=None) if val.tzinfo else val
    if isinstance(val, date):
        return datetime(val.year, val.month, val.day)
    s = str(val).replace("T", " ").replace("Z", "").strip().split(".")[0]
    for f in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d",
              "%d-%m-%Y %H:%M:%S", "%d-%m-%Y", "%d/%m/%Y %H:%M:%S", "%d/%m/%Y"):
        try:
            return datetime.strptime(s, f)
        except ValueError:
            continue
    return None


def fmt_ts(val) -> str:
    """Any timestamp → DD-MM-YYYY HH:MM:SS.

    This is the width-measuring and fallback form. A cell that holds a real
    date is written with `write_timestamp` and carries `TS_NUM_FORMAT`, so
    Excel renders it from the date itself.
    """
    if not val:
        return ""
    dt = as_datetime(val)
    return dt.strftime(TS_FORMAT) if dt else str(val)


def write_timestamp(ws, row: int, col: int, val, cell_fmt) -> str:
    """Write one timestamp as a REAL Excel datetime. Returns the text shown.

    Written as a serial date with a number format rather than as a string, so
    the column sorts and filters as time, re-formats for whoever opens it, and
    feeds a formula. The display is the same either way - DD-MM-YYYY HH:MM:SS -
    but a string only looks like a date.

    A value that cannot be read as one is written as the text it already is;
    an empty one as the dash the rest of the sheet uses for "no reading".
    """
    dt = as_datetime(val)
    if dt is not None:
        ws.write_datetime(row, col, dt, cell_fmt)
        return dt.strftime(TS_FORMAT)
    text = str(val) if val else "—"
    ws.write(row, col, text, cell_fmt)
    return text if val else ""


def safe_sheet_name(name: str, used: set) -> str:
    """Excel-legal (≤31 chars), unique worksheet name."""
    s = "".join("_" if ch in _INVALID_SHEET else ch for ch in str(name)).strip() or "Sheet"
    s = s[:31]
    base, i = s, 1
    while s.lower() in used:
        suffix = f"_{i}"
        s = base[:31 - len(suffix)] + suffix
        i += 1
    used.add(s.lower())
    return s


def _meta_upper(v) -> str:
    """
    Metadata VALUES are shown upper-cased (e.g. Inverter → INVERTER, Daily → DAILY,
    Average → AVERAGE). This is a display transform only: dates ("07/02/2024") and the
    Equipment ID ("INVERTER_01") contain no lower-case letters, so upper-casing leaves
    them byte-for-byte unchanged — no date/number/ID format is altered. Labels are NOT
    passed through here, so field names keep their exact mixed case.
    """
    return str(v).upper()


def _meta_fields(header: dict):
    """
    Ordered (label, value) metadata pairs shared by both sheet renderers.

    A caller may override the exact rows by putting a `meta_fields` list of
    (label, value) tuples on the header (e.g. to drop the Aggregation row for a
    specific report); when absent, the default six-row block is used, so every
    existing caller is unaffected. Values are upper-cased via `_meta_upper` in both
    branches so every export (default block and custom overrides) is consistent.
    """
    custom = header.get("meta_fields")
    if custom is not None:
        return [(k, _meta_upper(v)) for (k, v) in custom]
    return [
        ("Equipment Type", _meta_upper(header.get("equipment_type", ""))),
        ("Equipment ID",   _meta_upper(header.get("equipment_id", ""))),
        ("From",           _meta_upper(header.get("from", ""))),
        ("To",             _meta_upper(header.get("to", ""))),
        ("Interval",       _meta_upper(header.get("interval", ""))),
        ("Aggregation",    _meta_upper(header.get("agg", ""))),
    ]


# ── The one professional sheet renderer ──────────────────────────────────────
def _apply_wide_print_layout(ws, hdr_row: int, last_row: int, last_col: int,
                             sheet_name: str) -> None:
    """
    Print setup for a WIDE single-table sheet (e.g. the 336-column SMB export).

    No scale-to-fit is attempted: a few hundred columns cannot be squeezed onto one
    page at a legible size. Instead the sheet is made navigable across the pages it
    genuinely needs — the header row repeats down the pages and the timestamp column
    repeats across them, so no page is ever a block of numbers with no time
    reference. Opt-in only; narrow reports keep their existing print behaviour.
    """
    ws.set_landscape()
    ws.set_paper(_PAPER_A4)
    ws.set_margins(left=_MARGIN_LR, right=_MARGIN_LR, top=_MARGIN_TB, bottom=_MARGIN_TB)
    ws.print_area(0, 0, max(last_row, hdr_row), last_col)
    ws.repeat_rows(hdr_row, hdr_row)     # column headers on every page down
    ws.repeat_columns(0, 0)              # timestamp column on every page across
    ws.set_footer(f"&L&\"Calibri,Regular\"&8{sheet_name}"
                  f"&R&\"Calibri,Regular\"&8Page &P of &N")


# ── The three-row report header ──────────────────────────────────────────────
# Row band 0-2   [ACE logo] | 15 MW MEENAKSHI | SIVAGANGAI DISTRICT, TAMIL NADU | [Trinity]
# Row 3          INVERTER REPORT - HOURLY
# Row 4          DATE : 03-Dec-2026  TO  04-Dec-2026
# Row 5          (spacer)
# Rows 6-12      the seven metadata fields
#
# Both PNGs live beside the code so an export never depends on the frontend
# being deployed.
_ASSETS   = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets")
ACE_LOGO     = os.path.join(_ASSETS, "ace-renewtech-logo.png")
TRINITY_LOGO = os.path.join(_ASSETS, "trinity-touch-logo.png")

LOGO_ROWS  = 3                  # rows 0-2 form the plant band
TITLE_ROW  = LOGO_ROWS          # 3 - "<TYPE> REPORT - <INTERVAL>"
DATE_ROW   = LOGO_ROWS + 1      # 4 - "DATE : … TO …"
META_TOP   = LOGO_ROWS + 3      # 6 - the metadata block

HDR_ROW_PT      = 44            # tall enough for a three-line column header

# ONE height for both marks, and both centred on one axis.
#
# This only works because each PNG is trimmed to its artwork. The ACE file used
# to carry 78px of blank white above the mark and 50px below, so the drawing
# filled 59% of its box and sat 4.3% below the box's centre, while Trinity
# Touch's file is edge to edge and filled its box exactly. Placing the two BOXES
# on one axis therefore put the two MARKS on different ones - ACE small and
# riding high, Trinity larger and lower. The margin is gone from the asset, so a
# box centred in the band now centres the mark in the band.
#
# The two marks are not the same shape, so one height does not give them the
# same presence. ACE is a wide horizontal lockup, 2.93:1; Trinity Touch is a
# compact 2.15:1 block. At a shared 40px ACE read clearly and Trinity came out
# small. Each therefore gets its own height, and the band centres both on one
# axis, which is what has to match.
LOGO_HEIGHT_PX     = 40         # ACE: 117px wide, inside the 150px first column
TRINITY_HEIGHT_PX  = 56         # Trinity Touch: 120px wide, 8px clear of the band
LOGO_PAD_PX     = 6             # clear space inside a logo's own cell

# The header block has a WIDTH OF ITS OWN, and it is not the table's.
#
# The band used to span every column, with Trinity Touch flush to the far right
# of it. On a 33-column MFM sheet - 3,400px across - that put the mark 3,287px
# from the left, outside any window Excel opens, and moved it on every
# worksheet: 659px on an annunciator, 1,816px on another, 2,884px on a meter.
# The band is capped here instead. Both marks then land on the same pixel on
# every worksheet of every report, and both are on screen the moment the file
# opens. The table keeps its own full width; only the header stops early.
_BAND_W_PX      = 960
_SIDE_SHARE     = 0.22          # most of the band either logo cell may take
_SPARE_COL_PX   = 89            # width of a column added to reach the band width
_LOGO_ROW_PT    = 18            # 18pt x 3 rows = 72px of band, 16px clear of a mark
_BAND_PX        = int(_LOGO_ROW_PT * 3 * 4 / 3)
PLANT_LINE      = f"{_site.SITE_NAME.upper()} | {_site.SITE_LOCATION.upper()}"

# Calibri bold is about 0.56 x the font size per character. Used only to pick a
# size that keeps the plant line on ONE line inside whatever width the centre
# section has - Excel clips a merged cell rather than overflowing it, and
# shrink-to-fit is ignored on merged cells.
_CHAR_W_PER_PT  = 0.56
_PLANT_SLACK    = 0.90          # leave a tenth of the cell clear of the text
_PLANT_PT_MAX   = 14
_PLANT_PT_MIN   = 8


def _png_display_size(path: str) -> Tuple[float, float]:
    """The size in pixels Excel will give a PNG before any scaling.

    Excel works in 96 DPI pixels, so a PNG that declares a different density in
    its pHYs chunk is shown smaller or larger than its pixel dimensions. Reading
    that here is what keeps the two marks the same height: Trinity Touch is
    stored at ~150 DPI, so scaling by raw pixel height alone rendered it at just
    over half the intended size.
    """
    with open(path, "rb") as fh:
        data = fh.read()
    width, height = struct.unpack(">II", data[16:24])     # IHDR, always first
    x_dpi = y_dpi = 96.0
    pos = data.find(b"pHYs")
    if pos != -1:
        x_ppu, y_ppu, unit = struct.unpack(">IIB", data[pos + 4:pos + 13])
        if unit == 1 and x_ppu and y_ppu:                 # pixels per metre
            x_dpi, y_dpi = x_ppu * 0.0254, y_ppu * 0.0254
    return width * 96.0 / (x_dpi or 96.0), height * 96.0 / (y_dpi or 96.0)


def _logo_sizes() -> Dict[str, Tuple[float, float]]:
    """Each mark's 96-DPI display size, read once and cached."""
    global _LOGO_SIZES
    if _LOGO_SIZES is None:
        sizes = {}
        for path in (ACE_LOGO, TRINITY_LOGO):
            if os.path.isfile(path):
                sizes[path] = _png_display_size(path)
            else:
                logger.warning("Report logo missing: %s", path)
        _LOGO_SIZES = sizes
    return _LOGO_SIZES


_LOGO_SIZES: Optional[Dict[str, Tuple[float, float]]] = None


def col_pixels(widths_chars: Iterable[float]) -> List[int]:
    """Excel's own character widths -> pixels, the way it lays a column out."""
    return [int(w * 7 + 0.5) + 5 if w and w > 1 else int((w or 8.43) * 12)
            for w in widths_chars]


def logo_width(path: str, height: float = LOGO_HEIGHT_PX) -> float:
    """How wide a mark is when drawn `height` pixels tall, aspect ratio intact."""
    w, h = _logo_sizes().get(path, (86.0, 48.0))
    return w * height / max(h, 1.0)


def trinity_x(height: float = TRINITY_HEIGHT_PX) -> float:
    """Trinity Touch's left edge - the SAME pixel on every worksheet.

    Measured from the left edge of the sheet, not from the end of the table, so
    a 33-column MFM sheet and a 3-column SMB sheet put the mark in one place.
    """
    return max(_BAND_W_PX - logo_width(TRINITY_LOGO, height) - LOGO_PAD_PX, 0.0)


def _header_sections(widths_px: List[int]) -> Tuple[int, int, int]:
    """Split the band's columns into (left logo, centre heading, right logo).

    The split is by WIDTH, not column count, so a 6-column inverter sheet and a
    33-column MFM sheet both get a left cell wide enough for ACE and a right one
    that holds Trinity Touch at its fixed position, with everything between
    given to the plant line. Excel clips a merged cell rather than letting its
    text overflow, so the centre has to be the widest of the three.

    Returns the number of columns in each section; the centre is what is left.
    """
    n = len(widths_px)
    cap = (float(sum(widths_px)) or 1.0) * _SIDE_SHARE

    # ACE sits flush left, so its cell is the first columns that cover it. A
    # column is a whole step, so the cell takes one more rather than stopping
    # short and shrinking the mark.
    want = logo_width(ACE_LOGO, LOGO_HEIGHT_PX) + 2 * LOGO_PAD_PX
    left, used = 0, 0.0
    for w in widths_px:
        left += 1
        used += w
        if used >= want or used >= max(cap, want):
            break

    # Trinity sits at a fixed x, so its cell is whichever trailing columns begin
    # at or before that point - the heading then stops before the mark instead
    # of running under it.
    start = trinity_x() - LOGO_PAD_PX
    edge, first = 0.0, n - 1
    for i, w in enumerate(widths_px):
        if edge <= start:
            first = i
        edge += w
    right = max(n - first, 1)

    while n - left - right < 1:                 # always leave a centre column
        if right > 1:
            right -= 1
        else:
            left -= 1
    return left, n - left - right, right


def band_columns(widths_px: List[int]) -> List[int]:
    """The leading columns the header band covers, and nothing past them.

    The band stops at the first column boundary that reaches `_BAND_W_PX`, so
    its width is the same on a three-column combiner-box sheet as on a
    thirty-three-column meter sheet. Three columns minimum, so the three
    sections always exist.
    """
    out: List[int] = []
    used = 0
    for w in widths_px:
        out.append(w)
        used += w
        if used >= _BAND_W_PX and len(out) >= 3:
            break
    return out


def header_columns(widths_px: List[int]) -> List[int]:
    """The columns the header spans - the table's, widened if it is too narrow.

    A two-column export is only ~250px across, which cannot hold a logo at each
    end and the plant line between them without the three overlapping. The
    header then runs on past the last data column, over spare columns of a
    default width, so the band is `_BAND_W_PX` wide there too and both marks
    land where they do on every other worksheet. A table already that wide has
    nothing added; `band_columns` caps it instead.
    """
    widths = list(widths_px) or [_SPARE_COL_PX]
    while sum(widths) < _BAND_W_PX:
        widths.append(_SPARE_COL_PX)
    return widths


def plant_line_format(wb, centre_px: float):
    """A bold format sized so the plant line stays on ONE line.

    LEFT-aligned, so the heading begins immediately beside the ACE logo. It
    used to be centred in its section, which reads well on a three-column SMB
    sheet but pushes the heading into the middle distance on a 33-column MFM
    sheet - far from the logo it belongs next to.

    Excel clips a merged cell instead of overflowing it and ignores shrink-to-fit
    on merges, so the font size is chosen from the width actually available.
    """
    fits = (centre_px * _PLANT_SLACK / (len(PLANT_LINE) * _CHAR_W_PER_PT)
            if centre_px > 0 else _PLANT_PT_MIN)
    size = max(_PLANT_PT_MIN, min(_PLANT_PT_MAX, int(fits)))
    return wb.add_format({"font_name": "Calibri", "font_size": size, "bold": True,
                          "font_color": BLACK, "align": "left", "valign": "vcenter",
                          "indent": 1, "border": 1, "border_color": BORDER})


def logo_y(height: float = LOGO_HEIGHT_PX) -> float:
    """The top of a mark `height` tall, centred in the band.

    Both marks are given the same height and the same y, so they share one
    vertical axis - the band's own centre - which is also where the merged
    heading cell centres its text. One number, used for both, on every sheet.
    """
    return (_BAND_PX - height) / 2


def _place_logo(ws, path: str, x: float, height: float) -> None:
    """Drop one mark at `x` pixels from the left, `height` pixels tall.

    `x` and `y` are absolute - measured from the sheet's own top-left corner,
    not from a cell - so each mark lands on the same pixel on every worksheet
    however wide that sheet's columns happen to be. One scale drives both axes,
    so the aspect ratio is the PNG's own and neither mark is stretched, and
    both offsets are positive so neither is clipped by the band's edge.
    """
    sizes = _logo_sizes()
    if path not in sizes:
        return
    base_h = sizes[path][1]
    scale  = height / base_h                     # one factor for both axes
    try:
        ws.insert_image(0, 0, path, {
            "x_scale": scale, "y_scale": scale,
            "x_offset": int(round(x)),
            "y_offset": int(round(logo_y(height))),
            "object_position": 3,                # stay put when columns resize
        })
    except Exception as exc:                     # pragma: no cover
        logger.warning("Could not place %s: %s", os.path.basename(path), exc)


def _logo_heights(left_px: float, right_px: float) -> Tuple[float, float]:
    """(ACE, Trinity Touch) heights - each one's own, each shrunk only to fit.

    A mark is cut down only by its OWN cell, so a narrow left cell cannot
    shrink the right-hand mark or the other way round. On every report this
    plant produces both come out at their full size: the first column is
    150px and ACE needs 129, and the band leaves the right cell more than the
    132 Trinity Touch needs.
    """
    sizes = _logo_sizes()
    out = []
    for path, avail, want in ((ACE_LOGO, left_px, LOGO_HEIGHT_PX),
                              (TRINITY_LOGO, right_px, TRINITY_HEIGHT_PX)):
        height = float(want)
        if path in sizes and avail > 0:
            base_w, base_h = sizes[path]
            height = min(height, (avail - 2 * LOGO_PAD_PX) * base_h / base_w)
        height = min(height, float(_BAND_PX))       # never taller than the band
        out.append(max(height, 16.0))
    return out[0], out[1]


def write_report_banner(wb, ws, fmt, widths_px: List[int]) -> None:
    """The plant band: ACE left, the plant line beside it, Trinity Touch right.

    One bordered row three rows tall and `_BAND_W_PX` wide, identical on every
    worksheet of every report - this is the only place any of the four
    equipment types gets its header from.
    """
    widths_px = band_columns(header_columns(widths_px))
    n = len(widths_px)
    left, centre, right = _header_sections(widths_px)
    px = lambda a, b: float(sum(widths_px[a:b]))
    left_px, centre_px, right_px = px(0, left), px(left, left + centre), px(left + centre, n)

    for r in range(LOGO_ROWS):
        ws.set_row(r, _LOGO_ROW_PT)
    if left:
        ws.merge_range(0, 0, LOGO_ROWS - 1, left - 1, "", fmt["logo_box"])
    ws.merge_range(0, left, LOGO_ROWS - 1, left + centre - 1,
                   PLANT_LINE, plant_line_format(wb, centre_px))
    if right:
        ws.merge_range(0, left + centre, LOGO_ROWS - 1, n - 1, "", fmt["logo_box"])

    # One height for both, the largest their two cells hold - 48px on every
    # report this plant produces, since the timestamp column alone is 150px.
    ace_h, tri_h = _logo_heights(left_px, right_px)
    _place_logo(ws, ACE_LOGO, LOGO_PAD_PX, ace_h)
    _place_logo(ws, TRINITY_LOGO, trinity_x(tri_h), tri_h)


def interval_word(interval_label: str) -> str:
    """The client's wording for an interval: "HOUR", "15 MINUTE", "1 MINUTE".

    Hourly is "HOUR REPORT", never "HOURLY REPORT"; every other interval keeps
    its number and the singular "MINUTE". An interval this does not recognise
    (raw data, say) falls back to its own label, so a new one never silently
    produces a title that reads as another.
    """
    label = str(interval_label or "").strip()
    if not label:
        return ""
    if label.lower().startswith("hour"):
        return "HOUR"
    m = re.match(r"(\d+)\s*minute", label, re.I)
    return f"{m.group(1)} MINUTE" if m else label.upper()


def _report_title(header: dict) -> str:
    """The second header row - "ICR1 INV1 HOUR REPORT".

    `title_subject` names the control room and the equipment this worksheet
    holds, so the title identifies the sheet rather than only its report type.
    Without one it falls back to the equipment type, which is what a layout
    that has no single piece of equipment per sheet needs.
    """
    subject = str(header.get("title_subject") or "").strip().upper()
    kind = str(header.get("report_type") or "").strip().upper()
    every = interval_word(header.get("interval_label"))
    lead = subject or kind
    if not lead:
        return ""
    return f"{lead} {every} REPORT" if every else f"{lead} REPORT"


def _date_range(header: dict) -> str:
    """"DATE: 23-10-2026 TO 01-12-2026", from the dates actually selected."""
    def day(value):
        dt = as_datetime(value)
        return dt.strftime(DATE_FORMAT) if dt else str(value or "").strip()
    frm, to = header.get("from_dt"), header.get("to_dt")
    if frm is None and to is None:
        return ""
    return f"DATE: {day(frm)} TO {day(to)}"


def _write_report_header(wb, ws, fmt, widths_px: List[int], header: dict) -> int:
    """The whole report header. Returns the row the table header goes on.

    Both sheet renderers call this one helper, so their header blocks cannot
    drift apart, and all four equipment types share a single implementation.
    The table header row is derived from the metadata length rather than fixed,
    so a longer block can never collide with it (in constant_memory mode the
    later write would silently win and the metadata would be lost).
    """
    padded = header_columns(widths_px)
    # The title and the date range sit under the band and end where it ends. A
    # 33-column meter sheet used to merge them across all 3,400px, which put the
    # title row's right edge three screens away from the heading above it.
    span = band_columns(padded)
    last_col = len(span) - 1
    # Any column added to reach the band width needs a width of its own, or
    # Excel lays the band out narrower than it was measured.
    for ci in range(len(widths_px), len(padded)):
        ws.set_column(ci, ci, _SPARE_COL_PX / 7)
    write_report_banner(wb, ws, fmt, widths_px)

    ws.merge_range(TITLE_ROW, 0, TITLE_ROW, last_col,
                   _report_title(header), fmt["report_title"])
    ws.set_row(TITLE_ROW, 22)
    ws.merge_range(DATE_ROW, 0, DATE_ROW, last_col,
                   _date_range(header), fmt["date_range"])
    ws.set_row(DATE_ROW, 20)

    # With no metadata the table follows the date row directly - no gap, and no
    # band of empty rows where the block used to be. A layout that still passes
    # metadata keeps its block and the blank row that separates it.
    meta = _meta_fields(header)
    if not meta:
        return DATE_ROW + 1
    for i, (k, v) in enumerate(meta):
        r = META_TOP + i
        ws.write(r, 0, k, fmt["meta_lbl"])
        ws.write(r, 1, str(v), fmt["meta"])
        ws.set_row(r, 14)
    return META_TOP + len(meta) + 1


def write_report_sheet(wb, fmt, sheet_name: str, header: dict,
                       columns: List[str], rows: List[dict],
                       label_fn: Callable[[str], str],
                       wide_print_layout: bool = False,
                       nodata_message: str = "No Data Available",
                       under_table: str = "") -> None:
    """
    Render one worksheet. Empty rows → 'No Data Available' (never skipped).

    `wide_print_layout` opts into print settings tuned for very wide tables; it
    defaults off so every existing caller renders exactly as before.

    `nodata_message` replaces that text for a caller that can say something more
    useful - the four-sheet workbook distinguishes "this type held no records in
    the range" from "this type was not part of the report". It defaults to the
    long-standing wording, so existing callers are unchanged.

    `under_table` is a single line written below the table, with one blank row
    between it and the last measurement, so a copy of the table never picks it
    up. Empty by default, so a caller that does not ask for one gets nothing
    under its data.
    """
    ws = wb.add_worksheet(sheet_name)
    n = max(len(columns), 1)
    last_col = n - 1

    # Auto-fit widths (computed up front — constant_memory needs set_column early).
    widths = []
    for col in columns:
        w = max((len(x) for x in label_fn(col).split()), default=8) + 2
        for row in rows:
            v = row.get(col)
            if col == "timestamp":
                s = fmt_ts(v) if v else ""
            elif isinstance(v, float):
                s = f"{v:.3f}"
            elif v is not None:
                s = str(v)
            else:
                s = ""
            w = max(w, len(s))
        widths.append(min(max(w + 1, 12), 40))
    for ci, w in enumerate(widths):
        ws.set_column(ci, ci, w)

    # The three bordered header rows, then the metadata block.
    HDR = _write_report_header(wb, ws, fmt, col_pixels(widths), header)
    for ci, col in enumerate(columns):
        ws.write(HDR, ci, label_fn(col), fmt["hdr"])
    ws.set_row(HDR, HDR_ROW_PT)
    ws.freeze_panes(HDR + 1, 0)

    if not rows:
        ws.write(HDR + 1, 0, nodata_message, fmt["nodata"])
        if under_table:
            _under_table_line(ws, HDR + 3, last_col, under_table, fmt["under_table"])
        if wide_print_layout:
            _apply_wide_print_layout(ws, HDR, HDR + 1, last_col, sheet_name)
        return

    r = HDR + 1
    for i, row in enumerate(rows):
        even = (i % 2 == 0)
        for ci, col in enumerate(columns):
            v = row.get(col)
            if col == "timestamp":
                write_timestamp(ws, r, ci, v, fmt["ts_even" if even else "ts_odd"])
            elif v is None:
                ws.write(r, ci, "—", fmt["na_even" if even else "na_odd"])
            elif isinstance(v, bool):
                ws.write(r, ci, int(v), fmt["int_even" if even else "int_odd"])
            elif isinstance(v, (int, float)):
                ws.write_number(r, ci, float(v), fmt["num_even" if even else "num_odd"])
            else:
                ws.write(r, ci, str(v), fmt["txt_even" if even else "txt_odd"])
        r += 1

    # No autofilter. The client reads these workbooks as finished reports, and
    # a dropdown arrow on every heading both clutters the header and invites a
    # filter that silently hides records from whoever opens the file next.

    # One blank row, then the note - never adjoining the data.
    if under_table:
        _under_table_line(ws, r + 1, last_col, under_table, fmt["under_table"])

    if wide_print_layout:
        _apply_wide_print_layout(ws, HDR, r, last_col, sheet_name)


# ── Streaming sheet renderer (rows consumed lazily from a generator) ─────────
def write_report_sheet_streaming(wb, fmt, sheet_name: str, header: dict,
                                 columns: List[str], rows_iter,
                                 label_fn: Callable[[str], str],
                                 wide_print_layout: bool = False) -> int:
    """
    Byte-for-byte the SAME sheet as `write_report_sheet`, but `rows_iter` is an
    ITERATOR yielded lazily (e.g. a batched DB reader) instead of a materialised
    list — so a sheet of any size uses constant memory. Crucially it is also a
    SINGLE pass: `write_report_sheet` measures every cell once for auto-fit widths
    and then again to write it (two passes); this formats each cell once, growing
    the width as it writes — halving the per-cell Python work for the same output.

    Column auto-fit still matches exactly: widths are seeded from the header labels
    and grown per cell as rows stream by (O(columns) memory), then applied with
    `set_column` at the end. XlsxWriter serialises column info at close(), so a
    deferred set_column in constant_memory mode is honoured (verified).

    `wide_print_layout` mirrors the same option on `write_report_sheet` so callers
    that use it (e.g. the String Combiner export) get identical print setup.

    Returns the number of data rows written (for logging / progress).
    """
    ws = wb.add_worksheet(sheet_name)
    n = max(len(columns), 1)
    last_col = n - 1

    # Width seed = the header label (same as the batch renderer's starting point).
    widths = [max((len(x) for x in label_fn(col).split()), default=8) + 2 for col in columns]

    # Report header block — identical rows/heights to write_report_sheet. The
    # widths are only seeds here (they grow as rows stream by), so the header's
    # section split is computed from them; the merge is by column, so it stays
    # correct however the columns end up.
    HDR = _write_report_header(wb, ws, fmt, col_pixels(widths), header)
    for ci, col in enumerate(columns):
        ws.write(HDR, ci, label_fn(col), fmt["hdr"])
    ws.set_row(HDR, HDR_ROW_PT)
    ws.freeze_panes(HDR + 1, 0)

    # Hot-path locals: on a large export this loop runs millions of times, so binding
    # the two write methods and the (even, odd) format pairs to locals removes a
    # method-attribute lookup and a dict lookup from EVERY cell. Output is unchanged —
    # only the number of Python name lookups drops.
    _write, _write_number = ws.write, ws.write_number
    _ts  = (fmt["ts_even"],  fmt["ts_odd"])
    _na  = (fmt["na_even"],  fmt["na_odd"])
    _int = (fmt["int_even"], fmt["int_odd"])
    _num = (fmt["num_even"], fmt["num_odd"])
    _txt = (fmt["txt_even"], fmt["txt_odd"])

    r = HDR + 1
    count = 0
    for row in rows_iter:
        p = count & 1                 # even row → 0, odd row → 1 (indexes the fmt pair)
        f_ts, f_na, f_int, f_num, f_txt = _ts[p], _na[p], _int[p], _num[p], _txt[p]
        get = row.get
        for ci, col in enumerate(columns):
            v = get(col)
            # `s` is the width-measuring string — computed identically to the batch
            # renderer's auto-fit pass so column widths come out the same.
            if col == "timestamp":
                # Written as a real date; the text it will show is returned,
                # so the width measurement matches what the reader sees.
                s = write_timestamp(ws, r, ci, v, f_ts) if v else ""
            elif v is None:
                s = ""
                _write(r, ci, "—", f_na)
            elif isinstance(v, bool):
                s = str(v)
                _write(r, ci, int(v), f_int)
            elif isinstance(v, (int, float)):
                s = f"{v:.3f}" if isinstance(v, float) else str(v)
                _write_number(r, ci, float(v), f_num)
            else:
                s = str(v)
                _write(r, ci, str(v), f_txt)
            if len(s) > widths[ci]:
                widths[ci] = len(s)
        r += 1
        count += 1

    if count == 0:
        ws.write(HDR + 1, 0, "No Data Available", fmt["nodata"])
        if wide_print_layout:
            _apply_wide_print_layout(ws, HDR, HDR + 1, last_col, sheet_name)
    else:
        if wide_print_layout:
            _apply_wide_print_layout(ws, HDR, r, last_col, sheet_name)

    for ci, w in enumerate(widths):
        ws.set_column(ci, ci, min(max(w + 1, 12), 40))
    return count


def build_workbook_streaming(specs: Iterable, progress: Optional[Callable[[int, str], None]] = None,
                             total: int = 0, prog_lo: int = 0, prog_hi: int = 100,
                             wide_print_layout: bool = False) -> bytes:
    """
    Like `build_workbook`, but each spec's rows are an ITERATOR consumed lazily, so
    only one batch of rows is ever in memory across the whole workbook, and each
    sheet is written in a SINGLE pass (no separate auto-fit scan). Each spec is
    (sheet_name, header, columns, rows_iter, label_fn). `wide_print_layout` is
    forwarded to every sheet. Returns bytes.
    """
    buf = io.BytesIO()
    wb = xlsxwriter.Workbook(buf, {"constant_memory": True, "in_memory": True})
    fmt = make_formats(wb)
    used: set = set()
    i = 0
    for name, header, columns, rows_iter, label_fn in specs:
        write_report_sheet_streaming(wb, fmt, safe_sheet_name(name, used), header,
                                     columns, rows_iter, label_fn,
                                     wide_print_layout=wide_print_layout)
        i += 1
        if progress and total:
            pct = prog_lo + int(i / total * (prog_hi - prog_lo))
            progress(min(pct, prog_hi), f"Writing {name}… ({i}/{total})")
    if i == 0:
        write_report_sheet_streaming(wb, fmt, "Report", {"subtitle": "No data"},
                                     ["timestamp"], iter([]), lambda c: "Timestamp")
    wb.close()
    return buf.getvalue()


# ── Sectioned sheet renderer (many tables stacked on ONE worksheet) ──────────
# Excel's hard limit. A sectioned sheet stacks N tables, so the row budget is
# shared — we cap rows per section rather than let XlsxWriter overflow.
EXCEL_MAX_ROWS = 1_048_576
_BLANK_ROWS_BETWEEN = 3        # readability gap between sections
_SECTION_OVERHEAD = 1 + _BLANK_ROWS_BETWEEN   # header row + gap (no title band)

# Report header block - the logo band, the two heading lines and the metadata -
# occupies rows 0-12; the first section starts below it. These rows are ALSO the
# print titles repeated at the top of every printed page.
_HDR_BLOCK_LAST_ROW = META_TOP + 6
_SECTION_START_ROW  = META_TOP + 7


def _section_row_cap(sections: List[Tuple[str, List[str], List[dict]]]) -> int:
    """Max data rows each section may write so the sheet stays inside Excel's limit."""
    n = max(len(sections), 1)
    budget = EXCEL_MAX_ROWS - _SECTION_START_ROW - (_SECTION_OVERHEAD * n)
    return max(budget // n, 1)


# ── Print layout — one section (SMB) per printed page ────────────────────────
# A4 landscape. Every section starts on a fresh page, and the report title +
# equipment metadata reprint at the top of each page via Excel's print titles.
_PAPER_A4        = 9
_MARGIN_LR       = 0.3        # inches
_MARGIN_TB       = 0.4        # inches
_A4_LANDSCAPE_W  = 11.69      # inches
_A4_LANDSCAPE_H  = 8.27       # inches
_PT_PER_INCH     = 72.0
_DEFAULT_ROW_PT  = 15.0       # XlsxWriter default row height


def _table_width_inches(widths: List[int]) -> float:
    """
    Printed width of the table in inches.

    Excel column widths are in "characters"; the pixel conversion below is the
    standard Calibri-11 metric XlsxWriter itself documents (7px per character
    plus 5px of cell padding), and 96px == 1 inch.
    """
    px = 0.0
    for w in widths:
        px += (w * 7 + 5) if w >= 1 else (w * 12 + 0.5)
    return px / 96.0


def _fit_scale(widths: List[int]) -> int:
    """
    Print scale (%) that pulls the table onto ONE page wide.

    `fit_to_pages()` is deliberately NOT used here. XlsxWriter documents that the
    fit-to-page option overrides ALL manual page breaks, which would silently undo
    the one-section-per-page layout. `set_print_scale()` is Excel's "Adjust to N%"
    option, which is honoured alongside manual page breaks.
    """
    table_in = _table_width_inches(widths)
    printable = _A4_LANDSCAPE_W - (2 * _MARGIN_LR)
    if table_in <= printable:
        return 100
    return max(int(printable / table_in * 100), 10)   # Excel's floor is 10%


def _rows_per_page(scale: int) -> int:
    """
    Approx. data rows that fit below the repeated header on one A4 landscape page.

    Used only to warn when a section will overflow its page — a section longer
    than this still starts on a fresh page, but will continue onto further pages,
    so the SMB-number == page-number mapping no longer holds one-to-one.
    """
    printable_pt = (_A4_LANDSCAPE_H - 2 * _MARGIN_TB) * _PT_PER_INCH
    printable_pt -= 43                      # default header/footer allowance
    printable_pt -= 24 + 15 + 15 + (6 * 14) + 15   # repeated title/meta block
    printable_pt -= 32                      # column header row (no section band)
    row_pt = _DEFAULT_ROW_PT * (scale / 100.0)
    return max(int(printable_pt / row_pt), 1) if row_pt > 0 else 1


def write_sectioned_sheet(wb, fmt, sheet_name: str, header: dict,
                          sections: List[Tuple[str, List[str], List[dict]]],
                          label_fn: Callable[[str], str]) -> None:
    """
    Render ONE worksheet holding several titled tables stacked vertically.

    Used by the String Combiner export: one sheet per inverter, carrying SMB1…SMB21
    as sections separated by blank rows. Each section starts directly with its own
    column-header row — there is no "SMB1"/"SMB2" title band. Rows are written
    strictly top to bottom, so this stays compatible with XlsxWriter's
    constant_memory mode — memory stays flat no matter how many sections a sheet
    holds.

    The only title line is COMPANY_TITLE in A1; the per-sheet subtitle is not
    rendered.

    PRINT LAYOUT: every section begins on a new printed page (SMB1 → page 1,
    SMB2 → page 2, …) via a manual page break before each section after the first.
    The report title and equipment metadata are set as Excel print titles, so they
    reprint at the top of every page without being duplicated in the sheet data.
    """
    ws = wb.add_worksheet(sheet_name)

    n = max((len(cols) for _, cols, _ in sections), default=1) or 1
    last_col = n - 1

    # Auto-fit widths across EVERY section (constant_memory needs set_column up front).
    widths = [12] * n
    for _title, cols, rows in sections:
        for ci, col in enumerate(cols):
            w = max((len(x) for x in label_fn(col).split()), default=8) + 2
            for row in rows:
                v = row.get(col)
                if col == "timestamp":
                    s = fmt_ts(v) if v else ""
                elif isinstance(v, float):
                    s = f"{v:.3f}"
                elif v is not None:
                    s = str(v)
                else:
                    s = ""
                w = max(w, len(s))
            widths[ci] = max(widths[ci], min(max(w + 1, 12), 40))
    for ci, w in enumerate(widths):
        ws.set_column(ci, ci, w)

    # Report header block — no merged cells, and the same logos, heading and
    # metadata as every other sheet. The per-sheet subtitle ("String Combiner —
    # INV1 — 21 SMB sections") is deliberately not written.
    _write_report_header(wb, ws, fmt, col_pixels(widths), header)

    # Print scale is derived from the final column widths, so it must be computed
    # after auto-fit but before the sections are written (rows_per_page warns on
    # sections that will spill past their own page).
    scale = _fit_scale(widths)
    rows_per_page = _rows_per_page(scale)

    cap = _section_row_cap(sections)
    truncated = False
    r = _SECTION_START_ROW
    first_hdr_row = None
    section_starts: List[int] = []      # first row of each section → page breaks
    overflow: List[str] = []            # sections too tall for a single page

    for title, cols, rows in sections:
        # A section begins directly with its COLUMN HEADERS. The bold "SMB1" band
        # that used to sit above them is intentionally not written — each block is
        # identified by its own column names (SCB1 …, SCB2 …) and by starting on a
        # fresh printed page. `title` is still carried for logging and page-break
        # diagnostics.
        section_starts.append(r)

        # Column headers for this section.
        for ci, col in enumerate(cols):
            ws.write(r, ci, label_fn(col), fmt["hdr"])
        ws.set_row(r, 32)
        if first_hdr_row is None:
            first_hdr_row = r
        hdr_row = r
        r += 1

        if not rows:
            ws.write(r, 0, "No Data Available", fmt["nodata"])
            r += 1 + _BLANK_ROWS_BETWEEN
            continue

        body = rows
        if len(body) > cap:
            body = body[:cap]
            truncated = True

        for i, row in enumerate(body):
            even = (i % 2 == 0)
            for ci, col in enumerate(cols):
                v = row.get(col)
                if col == "timestamp":
                    write_timestamp(ws, r, ci, v, fmt["ts_even" if even else "ts_odd"])
                elif v is None:
                    ws.write(r, ci, "—", fmt["na_even" if even else "na_odd"])
                elif isinstance(v, bool):
                    ws.write(r, ci, int(v), fmt["int_even" if even else "int_odd"])
                elif isinstance(v, (int, float)):
                    ws.write_number(r, ci, float(v), fmt["num_even" if even else "num_odd"])
                else:
                    ws.write(r, ci, str(v), fmt["txt_even" if even else "txt_odd"])
            r += 1

        # The readability gap before the next section (no per-section footer -
        # a count line under the data read as data).
        r += 1 + _BLANK_ROWS_BETWEEN
        if len(body) > rows_per_page:
            overflow.append(f"{title} ({len(body)} rows)")

    if first_hdr_row is not None:
        ws.freeze_panes(first_hdr_row + 1, 0)

    # ── Print layout: one section per printed page ───────────────────────────
    # A4 landscape with narrow margins; the table is scaled (never fit_to_pages,
    # which would discard the manual breaks) so all columns land on one page wide.
    ws.set_landscape()
    ws.set_paper(_PAPER_A4)
    ws.set_margins(left=_MARGIN_LR, right=_MARGIN_LR, top=_MARGIN_TB, bottom=_MARGIN_TB)
    ws.set_print_scale(scale)
    ws.center_horizontally()
    ws.print_area(0, 0, max(r - 1, _SECTION_START_ROW), last_col)

    # Report title + equipment metadata reprint at the top of every page. Excel
    # prints these once on page 1 (they are the sheet's own first rows) and repeats
    # them on every page thereafter — no duplicated block in the data itself.
    ws.repeat_rows(0, _HDR_BLOCK_LAST_ROW)

    # A break BEFORE every section except the first: SMB1 → page 1, SMB2 → page 2 …
    if len(section_starts) > 1:
        ws.set_h_pagebreaks(section_starts[1:])

    ws.set_footer(f"&L&\"Calibri,Regular\"&8{sheet_name}"
                  f"&R&\"Calibri,Regular\"&8Page &P of &N")

    if overflow:
        logger.warning(
            "Sheet %s: %d section(s) hold more than ~%d rows and will continue onto "
            "additional pages, so section number no longer equals page number: %s",
            sheet_name, len(overflow), rows_per_page, ", ".join(overflow[:5]),
        )

    if truncated:
        logger.error(
            "Sheet %s: sections truncated to %d rows each — %d sections would exceed "
            "Excel's %d-row limit. Narrow the date range or widen the interval.",
            sheet_name, cap, len(sections), EXCEL_MAX_ROWS,
        )


# ── Workbook builder (streaming) ─────────────────────────────────────────────
SheetSpec = Tuple[str, dict, List[str], List[dict], Callable[[str], str]]
# (sheet_name, header, [(section_title, columns, rows), …], label_fn)
SectionedSheetSpec = Tuple[str, dict, List[Tuple[str, List[str], List[dict]]], Callable[[str], str]]


def build_sectioned_workbook(specs: Iterable[SectionedSheetSpec],
                             progress: Optional[Callable[[int, str], None]] = None,
                             total: int = 0, prog_lo: int = 0, prog_hi: int = 100) -> bytes:
    """One constant-memory workbook where each spec becomes ONE multi-section sheet."""
    buf = io.BytesIO()
    wb = xlsxwriter.Workbook(buf, {"constant_memory": True, "in_memory": True})
    fmt = make_formats(wb)
    used: set = set()
    i = 0
    for name, header, sections, label_fn in specs:
        write_sectioned_sheet(wb, fmt, safe_sheet_name(name, used), header, sections, label_fn)
        i += 1
        if progress and total:
            pct = prog_lo + int(i / total * (prog_hi - prog_lo))
            progress(min(pct, prog_hi), f"Writing {name}… ({i}/{total})")
    if i == 0:
        write_report_sheet(wb, fmt, "Report", {"subtitle": "No data"}, ["timestamp"], [], lambda c: "Timestamp")
    wb.close()
    return buf.getvalue()


def build_workbook(specs: Iterable[SheetSpec], progress: Optional[Callable[[int, str], None]] = None,
                   total: int = 0, prog_lo: int = 0, prog_hi: int = 100,
                   wide_print_layout: bool = False) -> bytes:
    """
    Write every sheet-spec into one constant-memory workbook. Returns bytes.

    `wide_print_layout` is forwarded to every sheet; it defaults off so the existing
    callers (equipment export, T1 isolation, single-sheet preview) are unaffected.
    """
    buf = io.BytesIO()
    wb = xlsxwriter.Workbook(buf, {"constant_memory": True, "in_memory": True})
    fmt = make_formats(wb)
    used: set = set()
    i = 0
    for name, header, columns, rows, label_fn in specs:
        write_report_sheet(wb, fmt, safe_sheet_name(name, used), header, columns, rows, label_fn,
                           wide_print_layout=wide_print_layout)
        i += 1
        if progress and total:
            pct = prog_lo + int(i / total * (prog_hi - prog_lo))
            progress(min(pct, prog_hi), f"Writing {name}… ({i}/{total})")
    if i == 0:
        # Never emit a zero-sheet workbook (invalid). Add an empty placeholder.
        write_report_sheet(wb, fmt, "Report", {"subtitle": "No data"}, ["timestamp"], [], lambda c: "Timestamp")
    wb.close()
    return buf.getvalue()


# ── Producer: one worksheet per equipment (Inverter_01, Inverter_02, …) ───────
def _equipment_label_fn():
    from app.routers.reports_v2 import col_header
    return col_header


def build_multi_equipment_workbook(req, equipment_ids, progress: Optional[Callable] = None):
    """
    Generic multi-equipment export: one worksheet per equipment, order preserved.

    Each worksheet is built from THAT equipment's OWN complete tag set — discovered
    per equipment from its live schema — never the frontend-selected `req.tags`
    array (which is shared across the whole request and would make every sheet show
    the same small subset). Fetches each equipment concurrently (bounded, own
    session) but writes sheets in the SELECTED order. Returns (bytes, filename).

    Opt-out: when `req.use_selected_tags` is set, the worksheet carries exactly
    `req.tags` in the order given instead. Only the Preconfigured Reports page sets
    it, where the chosen columns and their order are the point of the report.
    """
    ids = [e for e in (equipment_ids or [req.equipment_id]) if e and str(e).strip()]
    from_dt = req.from_datetime.strftime("%Y-%m-%d %H:%M:%S")
    to_dt   = req.to_datetime.strftime("%Y-%m-%d %H:%M:%S")
    interval_label = intervals.interval_label(req.interval)
    label_fn = _equipment_label_fn()
    t0 = time.perf_counter()

    def _fetch(eid):
        db = SessionLocal()
        try:
            # Complete tag set for THIS equipment (registry tags present in its
            # table, or auto-discovered) — resolved fresh every iteration so each
            # worksheet reflects its own columns, not a shared selection. When the
            # caller opted into its own selection, use it verbatim (order matters).
            tag_cols = (list(req.tags) if getattr(req, "use_selected_tags", False) and req.tags
                        else [t["column_name"]
                              for t in ReportsRepository.get_tags(db, req.equipment_type, eid)])
            r = ReportsRepository.get_report_data(
                db=db, equipment_type=req.equipment_type, equipment_id=eid,
                tags=tag_cols, from_datetime=from_dt, to_datetime=to_dt,
                interval=req.interval.value, agg_function=req.agg_function.value,
                page=1, page_size=_MAX_ROWS, compute_total=False,
            )
            return eid, r, None
        except Exception as e:  # noqa: BLE001
            logger.error("Excel export fetch failed for %s: %s", eid, e, exc_info=True)
            return eid, None, str(e)
        finally:
            db.close()

    total = len(ids)
    if progress:
        progress(2, f"Fetching {total} equipment ({_FETCH_WORKERS} in parallel)…")
    results: Dict[str, dict] = {}
    done = 0
    with ThreadPoolExecutor(max_workers=_FETCH_WORKERS) as ex:
        futures = {ex.submit(_fetch, eid): eid for eid in ids}
        for fut in as_completed(futures):
            eid, r, _err = fut.result()
            results[eid] = r
            done += 1
            if progress:
                progress(2 + int(done / total * 55), f"Fetched {done}/{total} equipment")

    def _specs():
        for eid in ids:                       # SELECTED ORDER preserved
            r = results.get(eid) or {}
            # Columns come from THIS equipment's own result (reset per sheet).
            columns = r.get("columns") or ["timestamp"]
            rows = r.get("rows", [])
            header = {
                "subtitle": f"{req.equipment_type}  —  {eid}  —  Data Report",
                "equipment_type": req.equipment_type, "equipment_id": eid,
                "from": _d(req.from_datetime), "to": _d(req.to_datetime),
                "interval": interval_label,
                "agg": intervals.agg_label(req.interval, req.agg_function),
            }
            yield (eid, header, columns, rows, label_fn)

    data = build_workbook(_specs(), progress, total=total, prog_lo=58, prog_hi=99)
    filename = (f"{ids[0]}_Report_{time.strftime('%d-%m-%Y')}.xlsx" if total == 1 else
                f"{_safe(req.equipment_type)}_{total}_Equipment_Report_{time.strftime('%d-%m-%Y')}.xlsx")
    empty = sum(1 for eid in ids if not (results.get(eid) or {}).get("rows"))
    logger.info("Equipment Excel | type=%s | sheets=%d | empty=%d | %.0fms | %d bytes",
                req.equipment_type, total, empty, (time.perf_counter() - t0) * 1000, len(data))
    if progress:
        progress(100, f"Workbook ready — {total} sheet(s).")
    return data, filename


def _d(dt) -> str:
    parsed = as_datetime(dt)
    return parsed.strftime(DATE_FORMAT) if parsed else str(dt)


def _safe(s: str) -> str:
    return "".join(ch if ch.isalnum() else "_" for ch in str(s))
