"""
Checks for the Report Automation export path: the unit map, the report store and
the four-sheet workbook.

Run from the Backend folder:

    venv\\Scripts\\python tests\\test_reports_export.py

The unit and store checks are offline. The workbook and data-quality checks need
ACE15MW and are skipped with a message when it cannot be reached, so the file is
still useful without a database.
"""

import io
import os
import re
import sys
import tempfile
import zipfile

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

from app.services import intervals, report_excel, report_store, units  # noqa: E402

# One helper places the whole header, so the tests read its row numbers rather
# than repeating them (1-indexed for openpyxl).
TITLE_ROW = report_excel.TITLE_ROW + 1      # "<TYPE> REPORT - <INTERVAL>"
DATE_ROW  = report_excel.DATE_ROW + 1       # "DATE : … TO …"
PLANT_LINE = report_excel.PLANT_LINE


def plant_line(ws):
    """The plant line, wherever in the band its merged cell begins.

    The centre section starts at whichever column follows the ACE cell, which
    depends on the sheet's own column widths - so the text is looked up rather
    than read from a fixed cell.
    """
    return [ws.cell(r, c).value
            for r in range(1, report_excel.LOGO_ROWS + 1)
            for c in range(1, (ws.max_column or 1) + 1)
            if isinstance(ws.cell(r, c).value, str) and ws.cell(r, c).value.strip()]

_EMU_PER_PX = 9525.0


def _sheet_images(blob):
    """{worksheet: [{file, x, y, w, h}]} straight out of a workbook's drawing XML.

    This is the geometry Excel itself draws from: the picture's own offset and
    extent in EMUs, 9,525 to the 96-DPI pixel. The zip renames the media
    image1.png / image2.png, so each mark is identified by the `descr`
    attribute, which keeps the file it was inserted from.
    """
    z = zipfile.ZipFile(io.BytesIO(blob))
    book = z.read("xl/workbook.xml").decode("utf-8")
    rels = dict(re.findall(r'Id="(rId\d+)"[^>]*Target="([^"]+)"',
                           z.read("xl/_rels/workbook.xml.rels").decode("utf-8")))
    out = {}
    for name, rid in re.findall(r'<sheet name="([^"]+)"[^>]*r:id="(rId\d+)"', book):
        path = "xl/" + rels[rid].lstrip("/")
        srel = path.replace("worksheets/", "worksheets/_rels/") + ".rels"
        drel = (dict(re.findall(r'Id="(rId\d+)"[^>]*Target="([^"]+)"',
                                z.read(srel).decode("utf-8")))
                if srel in z.namelist() else {})
        ref = re.search(r'<drawing r:id="(rId\d+)"', z.read(path).decode("utf-8"))
        found = []
        if ref and ref.group(1) in drel:
            dpath = os.path.normpath(
                os.path.join("xl/worksheets", drel[ref.group(1)])).replace("\\", "/")
            for pic in re.findall(r"<xdr:pic>.*?</xdr:pic>",
                                  z.read(dpath).decode("utf-8"), re.S):
                who = re.search(r'descr="([^"]+)"', pic)
                off = re.search(r'<a:off x="(-?\d+)" y="(-?\d+)"\s*/>', pic)
                ext = re.search(r'<a:ext cx="(\d+)" cy="(\d+)"\s*/>', pic)
                if who and off and ext:
                    found.append({
                        "file": os.path.basename(who.group(1)),
                        "x": int(off.group(1)) / _EMU_PER_PX,
                        "y": int(off.group(2)) / _EMU_PER_PX,
                        "w": int(ext.group(1)) / _EMU_PER_PX,
                        "h": int(ext.group(2)) / _EMU_PER_PX,
                    })
        out[name] = found
    return out


PASS = FAIL = SKIP = 0


def check(label, got, want):
    global PASS, FAIL
    if got == want:
        PASS += 1
    else:
        FAIL += 1
        print(f"  FAIL  {label}\n        got  {got!r}\n        want {want!r}")


def skip(label, why):
    global SKIP
    SKIP += 1
    print(f"  SKIP  {label} — {why}")


# ── Units ────────────────────────────────────────────────────────────────────
# Every expectation here was checked against the live archive; see the docstring
# of app/services/units.py for the measurement behind each one.
def test_units():
    print("Units")
    for tag, want in [
        # The scale lives in the prefix, which no suffix rule can see.
        ("TODAY_GENERATION",        "kWh"),
        ("YESTERDAY_GENERATION",    "kWh"),
        ("TOTAL_GENERATION",        "MWh"),
        ("TODAY_EXPORT_ENERGY",     "kWh"),
        ("TOTAL_EXPORT_ENERGY",     "MWh"),
        ("TOTAL_IMPORT_ENERGY",     "MWh"),
        ("DC_GENERATION",           "kWh"),
        # Power, and the orderings that matter: apparent and reactive must be
        # tested before the bare _POWER rule.
        ("AC_POWER",                "kW"),
        ("DC_POWER",                "kW"),
        ("PEAK_DC_POWER",           "kW"),
        ("TOTAL_ACTIVE_POWER",      "kW"),
        ("B_APPARANT_POWER",        "kVA"),
        ("R_REACTIVE_POWER",        "kVAr"),
        ("REACTIVE_POWER",          "kVAr"),
        # A numbered tag: "_CURRENT" alone cannot reach STRING_CURRENT18.
        ("STRING_CURRENT1",         "A"),
        ("STRING_CURRENT18",        "A"),
        ("STRING_TOTAL_CURRENT",    "A"),
        ("AVERAGE_LINE_VOLTAGE",    "V"),
        ("FREQUENCY",               "Hz"),
        ("HUMIDITY",                "%"),
        ("GROUNDING_RESISTANCE",    "Ω"),
        ("AMBIENT_TEMPRETURE",      "°C"),   # the historian's spelling
        ("IGBT_4__TEMPERATURE",     "°C"),   # double underscore is in the schema
        ("IDT_OTI",                 "°C"),
        ("IDT_LV_WTI1",             "°C"),
        # Deliberately unitless — never given an invented unit.
        ("POWER_FACTOR",            ""),
        ("ISOLATOR",                ""),
        ("SPD_STATUS",              ""),
        ("SPARE",                   ""),
    ]:
        check(f"unit_of({tag})", units.unit_of(tag), want)

    # Headers: acronyms keep their case, numbers are split off, units appended.
    for tag, want in [
        ("AC_POWER",             "AC Power (kW)"),
        ("STRING_CURRENT18",     "String Current 18 (A)"),
        ("IGBT_1_TEMPERATURE",   "IGBT 1 Temperature (°C)"),
        ("IDT_OTI",              "IDT OTI (°C)"),
        ("POWER_FACTOR",         "Power Factor"),
        ("timestamp",            "Timestamp (DD-MM-YYYY HH:MM:SS)"),
    ]:
        check(f"header_of({tag})", units.header_of(tag), want)


# ── Report store ─────────────────────────────────────────────────────────────
def test_store():
    print("Report store")
    with tempfile.TemporaryDirectory() as tmp:
        previous = os.environ.get("REPORT_STORAGE_DIR")
        os.environ["REPORT_STORAGE_DIR"] = tmp
        try:
            check("root honours REPORT_STORAGE_DIR", report_store.root(), os.path.abspath(tmp))

            name = report_store.build_name("IDT_Report", "xlsx")
            check("name ends .xlsx", name.endswith(".xlsx"), True)
            check("name carries a second-resolution stamp", len(name.split("_")), 4)

            # Two saves under one name must produce two files, both intact.
            p1 = report_store.save(report_store.EXCEL_DIR, name, b"first")
            p2 = report_store.save(report_store.EXCEL_DIR, name, b"second")
            check("second save takes a new path", p1 != p2, True)
            check("first file untouched", open(p1, "rb").read(), b"first")
            check("second file written", open(p2, "rb").read(), b"second")

            # Binary round-trip: a 0x0A byte must survive, or every .xlsx is corrupt.
            raw = bytes(range(256))
            p3 = report_store.save(report_store.EXCEL_DIR, report_store.build_name("Bin", "xlsx"), raw)
            check("bytes survive unchanged (no newline translation)", open(p3, "rb").read(), raw)

            check("resolve finds a stored file",
                  report_store.resolve(report_store.EXCEL_DIR, os.path.basename(p1)), p1)

            for bad in ("../../.env", "a/b.xlsx", "..\\x.xlsx", "/etc/passwd", "", "missing.xlsx"):
                try:
                    report_store.resolve(report_store.EXCEL_DIR, bad)
                    check(f"resolve refuses {bad!r}", "accepted", "refused")
                except FileNotFoundError:
                    check(f"resolve refuses {bad!r}", "refused", "refused")

            check("listing sees all three", len(report_store.listing(report_store.KIND_EXCEL)), 3)
            check("excel and csv share one folder",
                  report_store.subdir(report_store.KIND_EXCEL),
                  report_store.subdir(report_store.KIND_CSV))
            check("a CSV is not listed as a workbook",
                  [r["filename"] for r in report_store.listing(report_store.KIND_CSV)], [])
        finally:
            if previous is None:
                os.environ.pop("REPORT_STORAGE_DIR", None)
            else:
                os.environ["REPORT_STORAGE_DIR"] = previous


# ── Against the live archive ─────────────────────────────────────────────────
def _session():
    from app.database.session import SessionLocal
    db = SessionLocal()
    db.execute(__import__("sqlalchemy").text("SELECT 1")).scalar()
    return db


def test_live():
    print("Live archive")
    try:
        db = _session()
    except Exception as exc:                                    # noqa: BLE001
        skip("live checks", f"ACE15MW unreachable ({type(exc).__name__})")
        return

    try:
        from app.repositories.reports_repository import init_registry, EQUIPMENT_REGISTRY
        from app.schemas.reports_schema import ReportDataRequest
        from sqlalchemy import text as _text
        from app.services import data_quality, dedup, schema_cache, workbook_layouts as w4

        schema_cache.load_all(db)
        check("four equipment types", init_registry(db), 4)

        # Every tag this plant reports on resolves to a unit or is one of the four
        # deliberately unitless ones. A new column added to the historian that
        # this map does not know will fail here.
        from app import site
        unresolved = []
        for info in site.build_registry(schema_cache.all_tables(db)).values():
            for tag in info["tags"]:
                if not units.unit_of(tag) and tag.upper() not in units.OVERRIDES:
                    unresolved.append(tag)
        check("every tag has a unit or is deliberately unitless", sorted(set(unresolved)), [])

        # The 2026-11-14 12:23 retransmission (06:53 UTC): one duplicate, one conflict, and the
        # populated reading retained rather than the blank reconnect snapshot.
        stats = data_quality.for_equipment(
            db, "1_5MW_ACDB_MFM", ["AVERAGE_LINE_VOLTAGE"],
            "2026-11-14 12:20:00", "2026-11-14 12:26:00")
        check("duplicate counted", stats["duplicate_records"], 1)
        check("not an exact-timestamp duplicate", stats["exact_duplicate_records"], 0)
        check("conflict flagged, not discarded", stats["conflicting_groups"], 1)
        if stats["conflicts"]:
            tag = stats["conflicts"][0]["tags"][0]
            check("competing values both reported",
                  sorted(round(float(v["value"]), 6) for v in tag["values"]),
                  [0.0, 243.080505])
            check("the populated reading is retained", round(float(tag["retained"]), 6), 243.080505)
        else:
            check("conflict sample present", "missing", "present")

        # The workbook: always four sheets, in order, and only the selected type
        # carries rows by default.
        req = ReportDataRequest(
            equipment_type="IDT", equipment_id="ICR1_IDT", equipment_ids=["ICR1_IDT"],
            tags=["IDT_OTI"], from_datetime="2026-11-14T06:00:00",
            to_datetime="2026-11-14T07:00:00", interval="raw", agg_function="avg")
        data, filename, report = w4.build(req, include_all_types=False)
        names = [s["name"] for s in report["sheets"]]
        check("sheet order", names, ["Inverter", "SMB", "MFM", "IDT"])
        check("filename shape", filename.startswith("All_Equipment_Report_") and filename.endswith(".xlsx"), True)
        by = {s["name"]: s for s in report["sheets"]}
        check("selected type carries rows", by["IDT"]["records"] > 0, True)
        check("other three are empty", [by[n]["records"] for n in ("Inverter", "SMB", "MFM")], [0, 0, 0])
        check("other three marked not selected", [by[n]["selected"] for n in ("Inverter", "SMB", "MFM")],
              [False, False, False])

        # ── The Inverter report ───────────────────────────────────────────────
        # Exactly four worksheets, named as the plant names them, mapped onto the
        # four verified tables, always all four whatever was selected.
        check("four inverter sheets declared", len(site.INVERTER_SHEETS), 4)
        check("sheet names", [n for n, _ in site.INVERTER_SHEETS],
              ["ICR1 INV1", "ICR1 INV2", "ICR2 INV1", "ICR2 INV2"])
        check("mapped tables", [t for _, t in site.INVERTER_SHEETS],
              ["ICR1_INVERTER1", "ICR1_INVERTER2", "ICR2_INVERTER1", "ICR2_INVERTER2"])

        # Every mapped table exists, and no OTHER table is an inverter: anything
        # else matching '%INVERTER%' is a combiner box.
        matching = {r[0] for r in db.execute(_text(
            "SELECT name FROM sys.tables WHERE name LIKE '%INVERTER%'")).fetchall()}
        check("all four tables present", 
              sorted(t for _, t in site.INVERTER_SHEETS if t in matching),
              ["ICR1_INVERTER1", "ICR1_INVERTER2", "ICR2_INVERTER1", "ICR2_INVERTER2"])
        check("nothing else is an inverter table",
              sorted(t for t in matching
                     if "SMB" not in t and t not in site.INVERTER_SHEET_OF),
              [])
        # All four carry the same column set, so one tag selection fits every sheet.
        sets = {t: frozenset(schema_cache.get_data_columns(db, t))
                for _, t in site.INVERTER_SHEETS}
        check("identical column sets", len(set(sets.values())), 1)

        # Each control room's inverters, under tab names of their own - the
        # export writes one workbook per room, so the two cannot collide.
        check("two rooms, two inverters each",
              [(room, [n for n, _ in pairs]) for room, pairs in site.INVERTER_ROOMS],
              [("ICR1", ["ICR1 INV1", "ICR1 INV2"]),
               ("ICR2", ["ICR2 INV1", "ICR2 INV2"])])
        check("each tab names its own room",
              [n for _, pairs in site.INVERTER_ROOMS for n, _ in pairs
               if not n.startswith(site.INVERTER_ROOM_OF[dict(pairs)[n]])], [])
        check("each table maps back to its own room",
              site.INVERTER_ROOM_OF,
              {"ICR1_INVERTER1": "ICR1", "ICR1_INVERTER2": "ICR1",
               "ICR2_INVERTER1": "ICR2", "ICR2_INVERTER2": "ICR2"})

        # One inverter selected: its own room's workbook, its sheet filled and
        # its room-mate saying it was not selected. ICR2 is not written at all.
        ireq = ReportDataRequest(
            equipment_type="Inverter", equipment_id="ICR1_INVERTER1",
            equipment_ids=["ICR1_INVERTER1"], tags=["AC_POWER", "TODAY_GENERATION"],
            from_datetime="2026-11-14T00:00:00", to_datetime="2026-11-14T23:59:59",
            interval="raw", agg_function="avg")
        ibuilt = w4.build_inverters(ireq)
        check("ONE inverter workbook, whatever was selected", len(ibuilt), 1)
        idata, ifilename, ireport = ibuilt[0]
        isheets = {s["name"]: s for s in ireport["sheets"]}
        # All FOUR worksheets, in plant order, even though one inverter was
        # selected: a missing tab reads as an inverter that does not exist.
        check("inverter workbook sheet order", [s["name"] for s in ireport["sheets"]],
              ["ICR1 INV1", "ICR1 INV2", "ICR2 INV1", "ICR2 INV2"])
        check("inverter filename", ifilename.startswith("Inverter_Report_")
              and ifilename.endswith(".xlsx"), True)
        check("each sheet reads its own inverter",
              [(x["name"], x["equipment"]) for x in ireport["sheets"]],
              list(site.INVERTER_SHEETS))
        check("selected inverter has rows", isheets["ICR1 INV1"]["records"] > 0, True)
        check("the three unselected ones are empty",
              [isheets[n]["records"] for n in
               ("ICR1 INV2", "ICR2 INV1", "ICR2 INV2")], [0, 0, 0])

        # Both rooms selected: TWO workbooks, two sheets each, neither holding
        # the other room's tables.
        allreq = ReportDataRequest(
            equipment_type="Inverter", equipment_id="ICR1_INVERTER1",
            equipment_ids=list(site.INVERTERS), tags=["AC_POWER"],
            from_datetime="2026-11-13T00:00:00", to_datetime="2026-11-13T02:00:00",
            interval="hourly", agg_function="avg")
        abuilt = w4.build_inverters(allreq)
        check("the whole plant is still ONE workbook", len(abuilt), 1)
        check("with all four worksheets in order",
              [x["name"] for x in abuilt[0][2]["sheets"]], ["ICR1 INV1", "ICR1 INV2", "ICR2 INV1", "ICR2 INV2"])
        check("each tab reads only its own inverter",
              [(x["name"], x["equipment"]) for x in abuilt[0][2]["sheets"]],
              list(site.INVERTER_SHEETS))
        check("every inverter filled",
              [x["records"] for x in abuilt[0][2]["sheets"]], [2, 2, 2, 2])

        # 2026-11-14 holds one retransmitted poll per table. The sheet must carry
        # 1,439 of the 1,440 source rows — the duplicate counted once.
        q1 = isheets["ICR1 INV1"]["quality"]
        check("source rows on the retransmission day", q1["source_records"], 1440)
        check("duplicate removed", q1["duplicate_records"], 1)
        check("rows exported", isheets["ICR1 INV1"]["records"], 1439)

        # An identifier that is not one of the four is reported, never mapped onto
        # another device.
        breq = ReportDataRequest(
            equipment_type="Inverter", equipment_id="ICR9_INVERTER7",
            equipment_ids=["ICR9_INVERTER7"], tags=["AC_POWER"],
            from_datetime="2026-11-14T00:00:00", to_datetime="2026-11-14T01:00:00",
            interval="raw", agg_function="avg")
        [(_, _, breport)] = w4.build_inverters(breq)
        check("unknown identifier reported", breport["unknown_equipment"], ["ICR9_INVERTER7"])
        check("unknown identifier produced no rows",
              sum(s["records"] for s in breport["sheets"]), 0)

        # The metadata band: two fields, in order, and none of the ones that
        # were removed — checked in the WORKBOOK's own cells, because the point
        # of this assertion is what Excel shows, not what the list says. The
        # equipment, interval and dates live in the three header rows above, so
        # repeating them here only made the reader read the same facts twice.
        try:
            from openpyxl import load_workbook as _lw0
            import io as _io0, re as _re0
            mwb = _lw0(_io0.BytesIO(idata))
            # NO metadata block at all now - not even these three. The title
            # row names the room and the equipment, the row below it the dates.
            want: list = []
            gone = {"Plant", "Location", "Records", "Source Records",
                    "Unique Measurements", "Duplicates Removed", "Conflicts Flagged",
                    "Equipment", "Equipment Group", "Aggregation",
                    "From", "To", "Interval", "Generated"}
            for sheet_name in mwb.sheetnames:
                ms = mwb[sheet_name]
                hdr = int(ms.freeze_panes[1:]) - 1
                pairs = [(ms.cell(r, 1).value, ms.cell(r, 2).value)
                         for r in range(report_excel.DATE_ROW + 2, hdr)
                         if ms.cell(r, 1).value not in (None, "")
                         and ms.cell(r, 2).value not in (None, "")]
                check(f"{sheet_name}: no metadata rows at all",
                      [str(k) for k, _ in pairs], want)
                # The table starts immediately under the date row.
                check(f"{sheet_name}: the table follows the date row",
                      hdr, report_excel.DATE_ROW + 2)
                stray = sorted({str(ms.cell(r, c).value).strip()
                                for r in range(report_excel.DATE_ROW + 2, hdr + 1)
                                for c in range(1, (ms.max_column or 1) + 1)
                                if isinstance(ms.cell(r, c).value, str)
                                and ms.cell(r, c).value.strip() in gone})
                check(f"{sheet_name}: removed fields absent", stray, [])
                # One blank row, then the export's own IST time, and nothing
                # else: no record count, no second stamp.
                last = max((c.row for c in ms["A"] if c.value is not None), default=0)
                stamp = str(ms.cell(last, 1).value or "")
                check(f"{sheet_name}: the IST stamp closes the sheet",
                      bool(_re0.fullmatch(
                          r"Generated Date & Time: \d{2}-\d{2}-\d{4} "
                          r"\d{2}:\d{2}:\d{2}", stamp)), True)
                check(f"{sheet_name}: and it is bold", ms.cell(last, 1).font.bold, True)
                check(f"{sheet_name}: one blank row above it",
                      ms.cell(last - 1, 1).value in (None, ""), True)
                check(f"{sheet_name}: no record count anywhere under the table",
                      [r for r in range(hdr + 1, last + 1)
                       if "records" in str(ms.cell(r, 1).value or "").lower()
                       and not str(ms.cell(r, 1).value).startswith("No data")], [])
                check(f"{sheet_name}: exactly one stamp",
                      sum(1 for r in range(hdr + 1, last + 1)
                          if str(ms.cell(r, 1).value or "")
                          .startswith("Generated Date & Time:")), 1)
                check(f"{sheet_name}: Timestamp leads the table",
                      ms.cell(hdr, 1).value, "Timestamp (DD-MM-YYYY HH:MM:SS)")
                check(f"{sheet_name}: no Equipment column",
                      [c.value for c in ms[hdr] if c.value == "Equipment"], [])
            # Plant name and location on ONE line, in ONE cell, on every sheet.
            check("plant and location on a single line",
                  plant_line(mwb["ICR1 INV1"]),
                  [f"{site.SITE_NAME.upper()} | {site.SITE_LOCATION.upper()}"])
            check("on EVERY sheet, not just the first",
                  sorted({tuple(plant_line(mwb[n])) for n in mwb.sheetnames}),
                  [(PLANT_LINE,)])
            check("the line is merged across the centre of the band",
                  any(str(m).endswith(f"{report_excel.LOGO_ROWS}")
                      and mwb["ICR1 INV1"][str(m).split(":")[0]].value == PLANT_LINE
                      for m in mwb["ICR1 INV1"].merged_cells.ranges), True)
            # Row 4 names the report, row 5 the dates - both from the selection.
            # The title names THIS worksheet - room, inverter, interval.
            _word = report_excel.interval_word(intervals.interval_label(ireq.interval))
            check("the title names the room and the inverter",
                  mwb["ICR1 INV1"].cell(TITLE_ROW, 1).value,
                  f"ICR1 INV1 {_word} REPORT")
            check("and differs per sheet",
                  [mwb[n].cell(TITLE_ROW, 1).value for n in mwb.sheetnames],
                  [f"{n} {_word} REPORT" for n, _ in site.INVERTER_SHEETS])
            check("Hourly reads HOUR, never HOURLY",
                  report_excel.interval_word("Hourly"), "HOUR")
            check("the minute intervals keep their number",
                  [report_excel.interval_word(x) for x in
                   ("1 Minute", "5 Minutes", "15 Minutes", "30 Minutes")],
                  ["1 MINUTE", "5 MINUTE", "15 MINUTE", "30 MINUTE"])
            check("the date row carries the selected range, DD-MM-YYYY",
                  mwb["ICR1 INV1"].cell(DATE_ROW, 1).value,
                  f"DATE: {ireq.from_datetime.strftime('%d-%m-%Y')}"
                  f" TO {ireq.to_datetime.strftime('%d-%m-%Y')}")
            check("and only once in the sheet",
                  sum(1 for r in range(1, 40)
                      for c in range(1, 4)
                      if isinstance(mwb["ICR1 INV1"].cell(r, c).value, str)
                      and mwb["ICR1 INV1"].cell(r, c).value.startswith("DATE:")), 1)
            # Both marks ride above the heading on every worksheet: ACE RenewTech
            # on the left, Trinity Touch at the right-hand end. Read from the
            # package itself - openpyxl drops images when Pillow is absent, so
            # its _images list would say nothing about what the client receives.
            import re as _re, zipfile as _zip
            with _zip.ZipFile(_io0.BytesIO(idata)) as _z:
                _names = _z.namelist()
                check("both logos embedded in the workbook",
                      len([n for n in _names if n.startswith("xl/media/")]), 2)
                check("a drawing per worksheet, so every sheet carries them",
                      len([n for n in _names
                           if n.startswith("xl/drawings/drawing")]), len(mwb.sheetnames))
                # An absolutely-anchored picture carries its own pixel box in the
                # drawing, so the geometry can be read without a column-width
                # model. The header spans the sheet, so the right-hand mark
                # lands further out on a wide sheet - but both marks keep one
                # height and one top edge, and ACE stays at the same left edge.
                EMU, boxes = 9525, []
                for _d in sorted(n for n in _names
                                 if _re.match(r"xl/drawings/drawing\d+\.xml$", n)):
                    _xml = _z.read(_d).decode()
                    _found = [tuple(round(int(v) / EMU) for v in m)
                              for m in _re.findall(
                                  r'<a:off x="(-?\d+)" y="(-?\d+)"/>'
                                  r'<a:ext cx="(\d+)" cy="(\d+)"', _xml)]
                    boxes.append(tuple(sorted(_found)))
                check("ACE in the same place on every worksheet",
                      len({b[0] for b in boxes}), 1)
                # Each mark has a height of its own - ACE is a wide lockup,
                # Trinity Touch a compact block, so one height left Trinity
                # looking small - but both are centred on the band's own axis,
                # and THAT is what has to be the same everywhere.
                check("each mark keeps one height across the workbook",
                      (len({b[0][3] for b in boxes}), len({b[1][3] for b in boxes})),
                      (1, 1))
                check("both marks centred on one axis on every worksheet",
                      {b[0][1] + b[0][3] / 2 for b in boxes}
                      | {b[1][1] + b[1][3] / 2 for b in boxes},
                      {report_excel._BAND_PX / 2})
                check("never overlapping, on any worksheet",
                      all(b[0][0] + b[0][2] < b[1][0] for b in boxes), True)
                left, right = sorted(boxes[0])
                check("ACE on the left, Trinity to its right", left[0] < right[0], True)
                check("the heights are the two the layout asks for",
                      (left[3], right[3]),
                      (report_excel.LOGO_HEIGHT_PX, report_excel.TRINITY_HEIGHT_PX))
                check("and they share a vertical centre",
                      left[1] + left[3] / 2, right[1] + right[3] / 2)
                check("clear of each other", left[0] + left[2] < right[0], True)
                check("inside the band, clear of the heading",
                      right[1] + right[3] <= report_excel._BAND_PX, True)
                for _name, _box in (("ACE", left), ("Trinity", right)):
                    _native = report_excel._png_display_size(
                        report_excel.ACE_LOGO if _name == "ACE"
                        else report_excel.TRINITY_LOGO)
                    # Within 2%: the box is whole pixels, the native ratio is not.
                    check(f"{_name} keeps its aspect ratio (not stretched)",
                          abs(_box[2] / _box[3] - _native[0] / _native[1])
                          / (_native[0] / _native[1]) < 0.02, True)
        except ImportError:
            skip("metadata band", "openpyxl not installed")

        # ── A tag only SOME selected equipment carries ────────────────────────
        # The seven MFM meters do not all have the export-energy counters: they are
        # on the four incomer/outgoing meters and absent from the three ACDB ones.
        # A merged table must take the UNION of what the equipment returned, or
        # those columns vanish from the report however they were selected.
        from app.services.reports_service import ReportsService
        from app.repositories.reports_repository import ReportsRepository
        mfm = list((EQUIPMENT_REGISTRY.get("MFM") or {}).get("tables") or [])
        check("seven energy meters", len(mfm), 7)
        has = [t for t in mfm if "TOTAL_EXPORT_ENERGY" in schema_cache.get_data_columns(db, t)]
        lacks = [t for t in mfm if t not in has]
        check("some meters have the export counters and some do not",
              (len(has) > 0, len(lacks) > 0), (True, True))

        energy = ["TODAY_EXPORT_ENERGY", "YESTERDAY_EXPORT_ENERGY", "TOTAL_EXPORT_ENERGY"]
        all_tags = sorted({c for t in mfm for c in schema_cache.get_data_columns(db, t)})
        # Ordered so a meter WITHOUT the counters comes first — the old code took
        # the first equipment's column set and so dropped them.
        ordered = lacks + has
        mreq = ReportDataRequest(
            equipment_type="MFM", equipment_id=ordered[0], equipment_ids=ordered,
            tags=all_tags, from_datetime="2026-11-13T10:00:00",
            to_datetime="2026-11-13T12:00:00", interval="hourly", agg_function="avg",
            page=1, page_size=10000)
        batch = ReportsService.get_report_data_batch(mreq, ordered)
        check("every energy column survives the merge",
              [c for c in energy if c in batch["columns"]], energy)
        check("the merged table keeps the requested tag order",
              [c for c in batch["columns"] if c in all_tags],
              [c for c in all_tags if c in batch["columns"]])
        check("the meters without them are reported as skipped, not silently dropped",
              sorted(g["id"] for g in batch.get("skipped_groups") or []), sorted(lacks))
        # A meter that lacks the column must read as missing, never as zero.
        no_counter = {r["TOTAL_EXPORT_ENERGY"] for r in batch["rows"]
                      if r["_equipment"] in lacks}
        check("a meter without the column reports it as missing", no_counter, {None})
        has_counter = [r["TOTAL_EXPORT_ENERGY"] for r in batch["rows"]
                       if r["_equipment"] in has]
        check("the meters that have it report numbers",
              all(isinstance(v, (int, float)) for v in has_counter) and bool(has_counter),
              True)

        # ── The MFM report: a control room's switchgear bay ───────────────────
        # ICR1 has two incomers each with its own annunciator, relay and breaker
        # plus a separate outgoing feeder — 13 tables. ICR2 has one combined
        # incoming-outgoing feeder, so 5. The asymmetry is the plant's.
        check("the picker offers the two control rooms", site.MFM_GROUPS, ["ICR1", "ICR2"])
        # MFM_BAYS holds the equipment names; bay_sheets prefixes them with the
        # room, which is what reaches the tab.
        # Ordered by FEEDER: the ACDB, then each feeder's meter, annunciator,
        # relay and breaker together, incomer 1 then incomer 2 then outgoing.
        # ICR2 below reads the same way, so one workbook does not follow a
        # different order from the other.
        check("ICR1 is the thirteen worksheets, grouped by feeder",
              [n for n, _ in site.MFM_BAYS["ICR1"]],
              ["ACDB",
               "INC1_MFM", "IC1_ANNUNCIATOR", "IC1_RELAY", "IC1_VCB",
               "INC2_MFM", "IC2_ANNUNCIATOR", "IC2_RELAY", "IC2_VCB",
               "OG_MFM", "OG_ANNUNCIATOR", "OG_RELAY", "OG_VCB"])
        check("ICR2's bay", [n for n, _ in site.MFM_BAYS["ICR2"]],
              ["ACDB", "ICOG_MFM", "ICOG_ANNUNCIATOR", "ICOG_RELAY", "ICOG_VCB"])
        # Every mapped table exists; none was invented or substituted.
        every = [t for pairs in site.MFM_BAYS.values() for _, t in pairs]
        real = {r[0] for r in db.execute(_text("SELECT name FROM sys.tables")).fetchall()}
        check("every bay table exists in the database",
              sorted(t for t in every if t not in real), [])
        check("no table serves two sheets", len(set(every)), len(every))
        check("a room expands to its own tables",
              site.expand_mfm(["ICR1"]), [t for _, t in site.MFM_BAYS["ICR1"]])

        # A tab is named for its own equipment ALONE - ACDB, INC1_MFM, ICOG_VCB
        # - because an MFM export writes one workbook per control room, so two
        # rooms' sheets are never in one file and cannot collide.
        both = site.mfm_bay_sheets(["ICR1", "ICR2"])
        check("both rooms give 18 worksheets", len(both), 18)
        check("one room gives its own short names",
              [n for n, _ in site.mfm_bay_sheets(["ICR1"])][:5],
              ["ACDB", "INC1_MFM", "IC1_ANNUNCIATOR", "IC1_RELAY", "IC1_VCB"])
        check("ICR2's names are its own equipment too",
              [n for n, _ in site.mfm_bay_sheets(["ICR2"])],
              ["ACDB", "ICOG_MFM", "ICOG_ANNUNCIATOR", "ICOG_RELAY", "ICOG_VCB"])
        check("no tab carries an ICR prefix",
              [n for n, _ in site.mfm_bay_sheets(["ICR1"])
               + site.mfm_bay_sheets(["ICR2"]) if n.startswith("ICR")], [])
        check("every name is inside Excel's 31-char limit",
              max(len(n) for n, _ in both) <= 31, True)

        # Both rooms selected: TWO workbooks, each holding one room, each
        # worksheet naming its own equipment and its own room's identifier.
        mboth = ReportDataRequest(
            equipment_type="MFM", equipment_id="ICR1", equipment_ids=["ICR1", "ICR2"],
            tags=["AVERAGE_LINE_VOLTAGE"], from_datetime="2026-11-13T10:00:00",
            to_datetime="2026-11-13T11:00:00", interval="hourly",
            agg_function="avg", page=1, page_size=10000)
        mbuilt = w4.build_bays(mboth)
        check("two rooms give two workbooks", len(mbuilt), 2)
        check("each filename names its room",
              [f.split("_Report_")[0] for _, f, _ in mbuilt],
              ["MFM_ICR1", "MFM_ICR2"])
        check("thirteen sheets then five", [len(r["sheets"]) for _, _, r in mbuilt], [13, 5])
        check("every sheet reads a table of its own room",
              [(r["rooms"][0], x["equipment"]) for _, _, r in mbuilt
               for x in r["sheets"]
               if site.room_of("MFM", x["equipment"]) != r["rooms"][0]], [])
        try:
            from openpyxl import load_workbook as _lw3
            import io as _io3
            mword = report_excel.interval_word(intervals.interval_label(mboth.interval))
            seen_meta, stamp_counts, firsts, equip_cols = [], [], set(), []
            seen_titles: list = []
            for mdata2, _, mrep2 in mbuilt:
                room = mrep2["rooms"][0]
                mwb2 = _lw3(_io3.BytesIO(mdata2))
                check(f"{room}: tabs name the equipment alone",
                      mwb2.sheetnames,
                      [n for n, _ in site.mfm_bay_sheets([room])])
                for n in mwb2.sheetnames:
                    ws2 = mwb2[n]
                    h2 = int(ws2.freeze_panes[1:]) - 1
                    seen_meta.append([(ws2.cell(r, 1).value, ws2.cell(r, 2).value)
                                      for r in range(report_excel.DATE_ROW + 2, h2)
                                      if ws2.cell(r, 1).value])
                    seen_titles.append(ws2.cell(report_excel.TITLE_ROW + 1, 1).value)
                    heads2 = [c.value for c in ws2[h2] if c.value]
                    firsts.add(heads2[0])
                    equip_cols += [h for h in heads2 if h == "Equipment"]
                    stamp_counts.append(sum(
                        1 for row in ws2.iter_rows(min_row=h2 + 1, max_col=1, values_only=True)
                        if isinstance(row[0], str)
                        and row[0].startswith("Generated Date & Time:")))
            # No metadata rows at all - the title row carries the room and
            # the equipment instead.
            check("no sheet carries a metadata block",
                  sorted({tuple(m) for m in seen_meta}), [()])
            check("the title names the room and the equipment",
                  sorted(seen_titles),
                  sorted(f"{room} {n} {mword} REPORT"
                         for room in ("ICR1", "ICR2")
                         for n, _ in site.mfm_bay_sheets([room])))
            check("Timestamp leads every measurement table",
                  firsts, {"Timestamp (DD-MM-YYYY HH:MM:SS)"})
            check("no sheet carries an Equipment column", equip_cols, [])
            check("one generation stamp per sheet", set(stamp_counts), {1})
        except ImportError:
            skip("mfm equipment row", "openpyxl not installed")

        # IDT is untouched: its sheets still name their own table.
        iwb_req = ReportDataRequest(
            equipment_type="IDT", equipment_id="ICR1", equipment_ids=["ICR1", "ICR2"],
            tags=["IDT_OTI"], from_datetime="2026-11-13T10:00:00",
            to_datetime="2026-11-13T11:00:00", interval="hourly",
            agg_function="avg", page=1, page_size=10000)
        [(_, _, irep3)] = w4.build_bays(iwb_req)
        check("IDT still names its tables",
              [x["equipment"] for x in irep3["sheets"]], ["ICR1_IDT", "ICR2_IDT"])

        # The picker's rows must carry the same keys every other type returns:
        # `display_name` is what it renders, and naming it anything else left the
        # field undefined and the list fell back to the row number.
        listing = ReportsRepository.get_equipment_list(db, "MFM")
        check("the picker lists the two rooms",
              [e["equipment_id"] for e in listing], ["ICR1", "ICR2"])
        check("each row carries a display name, not a number",
              [e.get("display_name") for e in listing], ["ICR1", "ICR2"])
        check("the rows have the same keys as every other type",
              all({"equipment_id", "display_name", "table_name"} <= set(e)
                  for e in listing), True)

        breq = ReportDataRequest(
            equipment_type="MFM", equipment_id="ICR1", equipment_ids=["ICR1"],
            tags=["AVERAGE_LINE_VOLTAGE"], from_datetime="2026-11-13T10:00:00",
            to_datetime="2026-11-13T12:00:00", interval="hourly",
            agg_function="avg", page=1, page_size=10000)
        [(bdata, bfilename, breport)] = w4.build_bays(breq)
        check("mfm filename names the room",
              bfilename.startswith("MFM_ICR1_Report_")
              and bfilename.endswith(".xlsx"), True)
        check("thirteen worksheets for ICR1", len(breport["sheets"]), 13)
        check("MFM only — no category sheet",
              {"Inverter", "SMB", "IDT"} & {x["name"] for x in breport["sheets"]}, set())
        check("each worksheet reads its own table",
              [x["equipment"] for x in breport["sheets"]],
              [t for _, t in site.MFM_BAYS["ICR1"]])
        check("and its tab names the equipment alone",
              [x["name"] for x in breport["sheets"]],
              [n for n, _ in site.MFM_BAYS["ICR1"]])
        # No tag selection: a sheet shows everything its equipment measures, and a
        # relay's six contacts are not a meter's thirty-two channels.
        cols = {x["name"]: set(x["columns"]) - {"_equipment"} for x in breport["sheets"]}
        check("the outgoing meter carries its full channel set",
              len(cols["OG_MFM"]) >= 30, True)
        check("a relay carries only its own contacts", len(cols["IC1_RELAY"]), 6)
        check("a breaker carries only its own contacts", len(cols["IC1_VCB"]), 9)
        check("a meter's channels are not on a relay sheet",
              "AVERAGE_LINE_VOLTAGE" in cols["IC1_RELAY"], False)

        try:
            from openpyxl import load_workbook as _lw2
            import io as _io2
            bwb = _lw2(_io2.BytesIO(bdata), read_only=True)
            check("the workbook opens with those thirteen sheets, in order",
                  bwb.sheetnames, [n for n, _ in site.MFM_BAYS["ICR1"]])
        except ImportError:
            skip("mfm workbook read-back", "openpyxl not installed")

        # ── The IDT report: one transformer per control room ──────────────────
        check("IDT is reported per control room", site.groups_for("IDT"), ["ICR1", "ICR2"])
        check("one transformer per room",
              {r: [t for _, t in p] for r, p in site.IDT_BAYS.items()},
              {"ICR1": ["ICR1_IDT"], "ICR2": ["ICR2_IDT"]})
        check("both transformer tables exist",
              sorted(t for t in ("ICR1_IDT", "ICR2_IDT") if t not in real), [])
        check("one room keeps the short sheet name",
              [n for n, _ in site.bay_sheets("IDT", ["ICR1"])], ["IDT"])
        check("both rooms prefix, so the two cannot be confused",
              [n for n, _ in site.bay_sheets("IDT", ["ICR1", "ICR2"])],
              ["ICR1_IDT", "ICR2_IDT"])

        ilist = ReportsRepository.get_equipment_list(db, "IDT")
        check("the IDT picker lists the rooms by name",
              [(e["equipment_id"], e.get("display_name")) for e in ilist],
              [("ICR1", "ICR1"), ("ICR2", "ICR2")])

        ireq2 = ReportDataRequest(
            equipment_type="IDT", equipment_id="ICR1", equipment_ids=["ICR1", "ICR2"],
            tags=["IDT_OTI"], from_datetime="2026-11-13T10:00:00",
            to_datetime="2026-11-13T12:00:00", interval="hourly",
            agg_function="avg", page=1, page_size=10000)
        [(idt_data, ifilename2, ireport2)] = w4.build_bays(ireq2)
        check("idt filename", ifilename2.startswith("IDT_Report_"), True)
        check("two worksheets, one per transformer", len(ireport2["sheets"]), 2)
        check("IDT only — no other category sheet",
              {"Inverter", "SMB", "MFM"} & {x["name"] for x in ireport2["sheets"]}, set())
        check("each names its own transformer",
              [(x["name"], x["equipment"]) for x in ireport2["sheets"]],
              [("ICR1_IDT", "ICR1_IDT"), ("ICR2_IDT", "ICR2_IDT")])
        check("each carries the four temperature indicators",
              [len(set(x["columns"]) - {"_equipment"}) for x in ireport2["sheets"]], [4, 4])
        check("both transformers returned rows",
              all(x["records"] > 0 for x in ireport2["sheets"]), True)

        # IDT now reads like every other export: the control room alone in the
        # Equipment row, Timestamp leading the table, and the IST stamp under it.
        try:
            from openpyxl import load_workbook as _lw4
            import io as _io4, re as _re4
            dwb = _lw4(_io4.BytesIO(idt_data))
            iword = report_excel.interval_word(intervals.interval_label(ireq2.interval))
            check("the two transformers keep their own worksheets",
                  dwb.sheetnames, ["ICR1_IDT", "ICR2_IDT"])
            for n in dwb.sheetnames:
                dws = dwb[n]
                dh = int(dws.freeze_panes[1:]) - 1
                dmeta = [(dws.cell(r, 1).value, dws.cell(r, 2).value)
                         for r in range(report_excel.DATE_ROW + 2, dh)
                         if dws.cell(r, 1).value]
                check(f"{n}: no metadata rows", dmeta, [])
                check(f"{n}: the title names the room and the transformer",
                      dws.cell(report_excel.TITLE_ROW + 1, 1).value,
                      f"{n.split('_')[0]} IDT {iword} REPORT")
                dhead = [c.value for c in dws[dh] if c.value]
                check(f"{n}: Timestamp leads the table",
                      dhead[0], "Timestamp (DD-MM-YYYY HH:MM:SS)")
                check(f"{n}: no Equipment column", "Equipment" in dhead, False)
                check(f"{n}: the four temperature indicators are all there",
                      len(dhead) - 1, 4)
                dlast = max((c.row for c in dws["A"] if c.value is not None), default=0)
                check(f"{n}: the IST stamp closes the sheet",
                      bool(_re4.fullmatch(r"Generated Date & Time: \d{2}-\d{2}-\d{4} "
                                          r"\d{2}:\d{2}:\d{2}",
                                          str(dws.cell(dlast, 1).value or ""))), True)
                check(f"{n}: one blank row above it",
                      dws.cell(dlast - 1, 1).value in (None, ""), True)
                check(f"{n}: exactly one stamp",
                      sum(1 for r in range(dh + 1, dlast + 1)
                          if str(dws.cell(r, 1).value or "")
                          .startswith("Generated Date & Time:")), 1)
        except ImportError:
            skip("idt workbook read-back", "openpyxl not installed")

        # ── The spare channels are never reported ────────────────────────────
        # SPARE / SPARE1…4 are wiring the panel builder left free. They stay in
        # the database and are simply never offered, queried or printed.
        spare_tables = [r[0] for r in db.execute(_text(
            "SELECT DISTINCT TABLE_NAME FROM INFORMATION_SCHEMA.COLUMNS "
            "WHERE COLUMN_NAME LIKE 'SPARE%'")).fetchall()]
        check("the database still has its spare columns", len(spare_tables) > 0, True)
        check("no spare column is a selectable measurement",
              sorted({c for t in spare_tables
                      for c in schema_cache.get_data_columns(db, t)
                      if c.upper().startswith("SPARE")}), [])
        check("but the raw schema still shows them",
              any(c.upper().startswith("SPARE")
                  for c in schema_cache.get_columns(db, spare_tables[0])), True)
        check("the registry offers no spare tag",
              sorted({t for cfg in EQUIPMENT_REGISTRY.values()
                      for t in (cfg.get("tags") or {})
                      if t.upper().startswith("SPARE")}), [])
        # Only SPARE goes: its neighbours in the SMB table stay.
        _smb_cols = schema_cache.get_data_columns(db, "ICR1_INVERTER1_SMB1")
        check("the combiner box keeps its real channels",
              [c for c in ("STRING_CURRENT18", "STRING_TOTAL_CURRENT",
                           "DC_VOLTAGE", "DC_POWER") if c not in _smb_cols], [])
        check("and only SPARE was dropped from it",
              sorted(set(schema_cache.get_columns(db, "ICR1_INVERTER1_SMB1"))
                     - set(_smb_cols) - {"TimeCol", "MSecCol", "LocalCol",
                                         "UserCol", "ReasonCol"}), ["SPARE"])
        # A saved report that still names SPARE must not put it back.
        _asked = ReportsRepository.get_report_data(
            db=db, equipment_type="SMB", equipment_id="ICR1_INVERTER1_SMB1",
            tags=["SPARE", "DC_POWER"], from_datetime="2026-11-13T00:00:00",
            to_datetime="2026-11-13T02:00:00", interval="hourly",
            agg_function="avg", page=1, page_size=100)
        check("a request naming SPARE does not bring it back",
              [c for c in _asked["columns"] if c.upper().startswith("SPARE")], [])
        check("and the tag asked for alongside it still works",
              "DC_POWER" in _asked["columns"], True)

        # ── Intervals ─────────────────────────────────────────────────────────
        from app.services import intervals as iv
        from app.repositories.reports_repository import ReportsRepository
        import datetime as _dt

        check("the five offered intervals are labelled plainly",
              [iv.interval_label(k) for k in ("1min", "5min", "15min", "30min", "hourly")],
              ["1 Minute", "5 Minutes", "15 Minutes", "30 Minutes", "Hourly"])
        # A label goes into a CSV metadata cell written as "label: value", so a
        # comma there makes the cell quoted and the line stop starting with its
        # own label.
        for k in ("1min", "5min", "15min", "30min", "hourly"):
            check(f"{k} label has no comma", "," in iv.interval_label(k), False)
        check("1 Minute is instant, the rest are aggregated",
              [iv.is_instant(k) for k in ("1min", "5min", "15min", "30min", "hourly")],
              [True, False, False, False, False])
        check("1 Minute reports no aggregation",
              iv.agg_label("1min", "avg"), "Not applicable (instant data)")

        def _fetch(interval, frm, to, tag="AC_POWER", table="ICR1_INVERTER1"):
            return ReportsRepository.get_report_data(
                db=db, equipment_type="Inverter", equipment_id=table, tags=[tag],
                from_datetime=frm, to_datetime=to, interval=interval,
                agg_function="avg", page=1, page_size=10000, compute_total=False,
            )["rows"]

        # 1 Minute returns the minute records themselves: the stored timestamps
        # keep their milliseconds, which an aggregated bucket cannot do.
        one = _fetch("1min", "2026-11-13 10:00:00", "2026-11-13 11:00:00")
        check("1 Minute returns a row per minute", len(one), 60)
        check("1 Minute keeps the recorded timestamp, not a bucket",
              any(not r["timestamp"].endswith(":00") for r in one), True)

        # 15 minutes: four blocks starting on :00 :15 :30 :45, each the average of
        # the deduplicated minutes inside it, and no timestamp repeated.
        q15 = _fetch("15min", "2026-11-13 10:00:00", "2026-11-13 11:00:00")
        check("15 Minutes returns four blocks for an hour", len(q15), 4)
        check("blocks start on :00 :15 :30 :45",
              [int(r["timestamp"][14:16]) for r in q15], [0, 15, 30, 45])
        check("no timestamp repeats", len({r["timestamp"] for r in q15}), len(q15))

        src = dedup.source("ICR1_INVERTER1", ["AC_POWER"],
                           schema_cache.get_columns(db, "ICR1_INVERTER1"),
                           where="LocalCol BETWEEN '2026-11-13 10:00:00' AND '2026-11-13 11:00:00'")
        mins = db.execute(_text(f"SELECT LocalCol, CAST(AC_POWER AS FLOAT) FROM {src}")).fetchall()
        blocks = {}
        for ts, v in mins:
            if v is None:
                continue
            blocks.setdefault(ts.replace(minute=(ts.minute // 15) * 15, second=0,
                                         microsecond=0), []).append(v)
        for r in q15:
            key = _dt.datetime.fromisoformat(r["timestamp"].replace("T", " ")[:19])
            vals = blocks.get(key, [])
            check(f"{key:%H:%M} is the average of its {len(vals)} minutes",
                  round(sum(vals) / len(vals), 4) if vals else None, r["AC_POWER"])

        q5 = _fetch("5min", "2026-11-13 10:00:00", "2026-11-13 11:00:00")
        check("5 Minutes returns twelve blocks for an hour", len(q5), 12)
        check("blocks start on multiples of five",
              [int(r["timestamp"][14:16]) % 5 for r in q5], [0] * 12)
        blocks5 = {}
        for ts, v in mins:
            if v is None:
                continue
            blocks5.setdefault(ts.replace(minute=(ts.minute // 5) * 5, second=0,
                                          microsecond=0), []).append(v)
        bad5 = [r["timestamp"] for r in q5
                if round(sum(blocks5[_dt.datetime.fromisoformat(
                    r["timestamp"].replace("T", " ")[:19])]) /
                    len(blocks5[_dt.datetime.fromisoformat(
                        r["timestamp"].replace("T", " ")[:19])]), 4) != r["AC_POWER"]]
        check("every 5-minute row is the average of its block", bad5, [])

        # Deduplication must come BEFORE the average, not only before a SUM. On
        # 14/11 12:15-12:30 local the retransmitted poll at 12:23 is a blank snapshot
        # reading 0; counting it pulled the block average down 6.7%.
        blk = _fetch("15min", "2026-11-14 12:15:00", "2026-11-14 12:29:59")
        physical = db.execute(_text(
            "SELECT AVG(CAST(AC_POWER AS FLOAT)) FROM ICR1_INVERTER1 "
            "WHERE LocalCol >= '2026-11-14 12:15:00' AND LocalCol < '2026-11-14 12:30:00'"
        )).scalar()
        dsrc = dedup.source("ICR1_INVERTER1", ["AC_POWER"],
                            schema_cache.get_columns(db, "ICR1_INVERTER1"),
                            where="LocalCol >= '2026-11-14 12:15:00' AND LocalCol < '2026-11-14 12:30:00'")
        deduped = db.execute(_text(f"SELECT AVG(CAST(AC_POWER AS FLOAT)) FROM {dsrc}")).scalar()
        check("the duplicate really does move the average",
              round(float(physical), 4) != round(float(deduped), 4), True)
        check("the average is the deduplicated one",
              blk[0]["AC_POWER"], round(float(deduped), 4))

        # 30 minutes and hourly keep bucketing as they did: two blocks and one,
        # and the hour is the mean of its two halves.
        q30 = _fetch("30min", "2026-11-13 10:00:00", "2026-11-13 11:00:00")
        q60 = _fetch("hourly", "2026-11-13 10:00:00", "2026-11-13 11:00:00")
        check("30 Minutes returns two blocks", len(q30), 2)
        check("blocks start on :00 :30", [int(r["timestamp"][14:16]) for r in q30], [0, 30])
        check("Hourly returns one block", len(q60), 1)
        check("the hour is the mean of its two halves",
              round(sum(r["AC_POWER"] for r in q30) / 2, 3),
              round(q60[0]["AC_POWER"], 3))
        check("the hour is also the mean of its twelve 5-minute blocks",
              round(sum(r["AC_POWER"] for r in q5) / len(q5), 3),
              round(q60[0]["AC_POWER"], 3))

        # ── The SMB report: sixty worksheets, one per combiner box ────────────
        smb_tables = list((EQUIPMENT_REGISTRY.get("SMB") or {}).get("tables") or [])
        sheets = site.smb_sheets(smb_tables)
        check("sixty combiner boxes", len(sheets), 60)
        # The NAME is the box and nothing else, so the sixty raw names are not
        # unique — four boxes are SMB1. safe_sheet_name settles that when the
        # sheets are written; see the workbook check further down.
        check("a name is the box alone, never an identifier",
              [n for n, _ in sheets if "ICR" in n or "INV" in n], [])
        check("inside Excel's 31-char limit", max(len(n) for n, _ in sheets) <= 31, True)
        check("first and last sheet", [sheets[0][0], sheets[-1][0]],
              ["SMB1", "SMB13"])
        # 17 boxes on each ICR1 inverter, 13 on each ICR2 inverter, numbered
        # contiguously and ordered SMB9 -> SMB10 rather than SMB1 -> SMB10.
        # Grouped by the TABLE each sheet reads, not by parsing its tab name:
        # the tab is a label, the table is the fact.
        from collections import Counter
        import re as _re
        per_group = Counter(site.smb_parent(t) for _, t in sheets)
        check("boxes per inverter", dict(sorted(per_group.items())),
              {"ICR1_INVERTER1": 17, "ICR1_INVERTER2": 17,
               "ICR2_INVERTER1": 13, "ICR2_INVERTER2": 13})
        for group in sorted(per_group):
            nums = [int(_re.search(r"_SMB(\d+)$", t).group(1))
                    for _, t in sheets if site.smb_parent(t) == group]
            check(f"{group} numbered contiguously in order", nums,
                  list(range(1, per_group[group] + 1)))
        # Each sheet maps to its OWN table — no box may point at another's.
        check("sheet -> table mapping is one to one",
              len({t for _, t in sheets}), 60)
        check("every mapped table is a real SMB table",
              sorted(t for _, t in sheets if t not in set(smb_tables)), [])

        # One worksheet per SELECTED box, never a fixed sixty: an inverter with
        # 17 boxes gives 17 sheets and one with 13 gives 13, counted from the
        # schema rather than assumed.
        per_inv = {}
        for t in smb_tables:
            per_inv.setdefault(site.smb_parent(t), []).append(t)
        check("the plant's boxes per inverter",
              {k: len(v) for k, v in sorted(per_inv.items())},
              {"ICR1_INVERTER1": 17, "ICR1_INVERTER2": 17,
               "ICR2_INVERTER1": 13, "ICR2_INVERTER2": 13})

        # ── One workbook, four worksheets, one per inverter ───────────────────
        check("the four inverter groups", [n for n, _ in site.SMB_GROUPS],
              ["ICR1_INV1", "ICR1_INV2", "ICR2_INV1", "ICR2_INV2"])
        check("each names a real inverter",
              [t for _, t in site.SMB_GROUPS], site.INVERTERS)
        check("a box maps to its inverter's worksheet",
              [site.smb_group_name(t) for t in
               ("ICR1_INVERTER1_SMB1", "ICR1_INVERTER2_SMB17", "ICR2_INVERTER2_SMB13")],
              ["ICR1_INV1", "ICR1_INV2", "ICR2_INV2"])

        def smb_book(tables):
            r = ReportDataRequest(
                equipment_type="SMB", equipment_id=tables[0], equipment_ids=tables,
                tags=["DC_POWER"], from_datetime="2026-11-13T10:00:00",
                to_datetime="2026-11-13T12:00:00", interval="hourly",
                agg_function="avg", page=1, page_size=200000)
            return w4.build_smbs(r)

        books = smb_book(smb_tables)
        check("one workbook per inverter", len(books), 4)
        check("named for the inverter group they carry",
              [n.split("_SMB_Report_")[0] for _, n, _ in books],
              ["ICR1_INV1", "ICR1_INV2",
               "ICR2_INV1", "ICR2_INV2"])
        check("17 / 17 / 13 / 13 worksheets",
              [len(r["sheets"]) for _, _, r in books], [17, 17, 13, 13])
        check("sixty combiner boxes across the four",
              sum(len(r["sheets"]) for _, _, r in books), 60)
        check("a tab is named for its box alone",
              sorted({x["name"] for _, _, r in books for x in r["sheets"]},
                     key=lambda n: int(n[3:]))[:4], ["SMB1", "SMB2", "SMB3", "SMB4"])
        check("no workbook carries a box from another inverter",
              [r["group"] for _, _, r in books
               if any(site.smb_group_name(x["equipment"]) != r["group"]
                      for x in r["sheets"])], [])
        check("every sheet maps to its own database table",
              [x["equipment"] for _, _, r in books for x in r["sheets"]
               if site.smb_box_name(x["equipment"]) != x["name"]], [])
        check("each box appears exactly once in the whole export",
              len({x["equipment"] for _, _, r in books for x in r["sheets"]}), 60)

        # A partial selection carries only what was chosen; an inverter with
        # nothing selected produces no workbook rather than an empty one.
        part = smb_book(["ICR1_INVERTER1_SMB1", "ICR1_INVERTER1_SMB2",
                         "ICR2_INVERTER2_SMB5"])
        check("only the inverters with a selection get a workbook", len(part), 2)
        check("holding only the chosen boxes",
              sorted(x["equipment"] for _, _, r in part for x in r["sheets"]),
              ["ICR1_INVERTER1_SMB1", "ICR1_INVERTER1_SMB2", "ICR2_INVERTER2_SMB5"])
        check("and the untouched inverters are named as skipped",
              part[0][2]["skipped_groups"], ["ICR1_INV2", "ICR2_INV1"])

        # One inverter selected: one workbook, its 17 boxes.
        one = smb_book(per_inv["ICR1_INVERTER1"])
        check("one inverter gives one workbook of 17 sheets",
              [len(r["sheets"]) for _, _, r in one], [17])

        sreq = ReportDataRequest(
            equipment_type="SMB", equipment_id=sheets[0][1],
            equipment_ids=[sheets[0][1], sheets[-1][1]],
            tags=["STRING_CURRENT1", "DC_POWER", "DC_GENERATION"],
            from_datetime="2026-11-14T00:00:00", to_datetime="2026-11-14T23:59:59",
            interval="raw", agg_function="avg")
        sbooks = w4.build_smbs(sreq)
        check("two boxes on two inverters give two workbooks", len(sbooks), 2)
        sdata, sfilename, sreport = sbooks[0]
        check("smb filename names its inverter",
              sfilename.startswith("ICR1_INV1_SMB_Report_")
              and sfilename.endswith(".xlsx"), True)
        # 2026-11-14 holds one retransmitted poll per table, so each of the two
        # selected boxes contributes 1,440 source rows and exports 1,439.
        totals = [r["quality"] for _, _, r in sbooks]
        check("each box's source rows", [q["source_records"] for q in totals], [1440, 1440])
        check("one duplicate removed from each",
              [q["duplicate_records"] for q in totals], [1, 1])
        check("rows exported across the export",
              sum(x["records"] for _, _, r in sbooks for x in r["sheets"]), 2878)

        try:
            from openpyxl import load_workbook as _lw1
            import io as _io1
            swb = _lw1(_io1.BytesIO(sdata))
            check("the workbook opens at its box's own tab", swb.sheetnames, ["SMB1"])
            # The same one-line heading on every SMB sheet too.
            check("heading on every SMB sheet",
                  sorted({tuple(plant_line(swb[n])) for n in swb.sheetnames}),
                  [(PLANT_LINE,)])
            # The table starts at Timestamp and carries no Equipment column -
            # the worksheet IS one box, so its name on every row said nothing.
            _ws = swb["SMB1"]
            _h = int(_ws.freeze_panes[1:]) - 1
            _head = [c.value for c in _ws[_h] if c.value]
            check("Timestamp is the first measurement column",
                  _head[0], "Timestamp (DD-MM-YYYY HH:MM:SS)")
            check("no Equipment column in the table", "Equipment" in _head, False)
            # No metadata block: the title row carries all of it.
            _meta = [(_ws.cell(r, 1).value, _ws.cell(r, 2).value)
                     for r in range(report_excel.DATE_ROW + 2, _h)
                     if _ws.cell(r, 1).value]
            check("no metadata rows", _meta, [])
            check("the title names the room, the inverter group and the box",
                  _ws.cell(report_excel.TITLE_ROW + 1, 1).value,
                  f"{site.smb_group_name(sheets[0][1]).replace('_', ' ')} SMB1 "
                  f"{report_excel.interval_word(intervals.interval_label(sreq.interval))}"
                  f" REPORT")
            # The generation stamp sits under the data, one blank row below it,
            # and nowhere else on the sheet.
            _rows = [r for r in _ws.iter_rows(min_row=_h + 1, values_only=True)
                     if any(v not in (None, "") for v in r)
                     and not str(r[0] or "").startswith("Generated Date & Time:")]
            _stamps = [(c.row, c.value) for col in _ws.iter_cols() for c in col
                       if isinstance(c.value, str)
                       and c.value.startswith("Generated Date & Time:")]
            check("one generation stamp per sheet", len(_stamps), 1)
            check("below the last measurement row, after a blank one",
                  _stamps[0][0], _h + len(_rows) + 2)
            check("in IST, DD-MM-YYYY HH:MM:SS",
                  bool(_re.fullmatch(r"Generated Date & Time: "
                                     r"\d{2}-\d{2}-\d{4} \d{2}:\d{2}:\d{2}",
                                     _stamps[0][1])), True)
        except ImportError:
            skip("smb workbook read-back", "openpyxl not installed")

        # Read the inverter workbook back.
        try:
            from openpyxl import load_workbook as _lw
            import io as _io2
            iwb = _lw(_io2.BytesIO(idata), read_only=True)
            check("the workbook opens with all four sheets, in order",
                  iwb.sheetnames, ["ICR1 INV1", "ICR1 INV2", "ICR2 INV1", "ICR2 INV2"])
        except ImportError:
            skip("inverter workbook read-back", "openpyxl not installed")

        # ── The plant name is not a filename prefix ──────────────────────────
        # The client files these by equipment, not by plant: every report they
        # hold is from this plant, so "Meenakshi_" on the front of each name
        # only pushes the part they read off the edge of the column. It stays
        # in the heading INSIDE the workbook and on the storage folder.
        from app.routers import reports_v2
        all_names = ([filename, ifilename, ifilename2]
                     + [n for _, n, _ in abuilt]
                     + [n for _, n, _ in sbooks]
                     + [n for _, n, _ in mbuilt]
                     + [report_store.build_name(
                           f"{reports_v2._safe_part('ICR1_INVERTER1')}_Report", "csv")])
        check("no generated filename carries the plant name, in any case",
              [n for n in all_names if "meenakshi" in n.lower()], [])
        stamped = re.compile(r"^(.+)_Report_\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}\.(xlsx|csv)$")
        shapes  = [stamped.match(n) for n in all_names]
        check("every name is <what it holds>_Report_<stamp>.<ext>",
              [n for n, m in zip(all_names, shapes) if not m], [])
        check("and the part that says what it holds survived",
              sorted({m.group(1) for m in shapes if m}),
              ["All_Equipment", "ICR1_INV1_SMB", "ICR1_INVERTER1",
               "ICR2_INV2_SMB", "IDT", "Inverter", "MFM_ICR1", "MFM_ICR2"])

        # Read it back: four worksheets, a frozen header, a filter, NULL as an em dash.
        try:
            from openpyxl import load_workbook
            import io as _io
            wb = load_workbook(_io.BytesIO(data), read_only=True)
            check("workbook opens with four sheets", wb.sheetnames, ["Inverter", "SMB", "MFM", "IDT"])

            # NO FILTER DROPDOWNS anywhere. A heading with an autofilter arrow
            # invites a filter that silently hides records from whoever opens
            # the file next, so no worksheet of any equipment type carries one -
            # nor an Excel table, which brings its own dropdowns.
            every = ([("all types", data)]
                     + [("inverter", d) for d, _, _ in abuilt]
                     + [("smb", d) for d, _, _ in sbooks]
                     + [("mfm", d) for d, _, _ in mbuilt]
                     + [("idt", idt_data)])
            filtered, tabled = [], []
            for label, blob in every:
                fwb = load_workbook(_io.BytesIO(blob))
                for n in fwb.sheetnames:
                    fws = fwb[n]
                    if fws.auto_filter.ref:
                        filtered.append((label, n, fws.auto_filter.ref))
                    if getattr(fws, "tables", None):
                        tabled.append((label, n, list(fws.tables)))
            check("no worksheet of any type carries an autofilter", filtered, [])
            check("and no Excel table brings its own dropdowns", tabled, [])
            check("every equipment type was checked",
                  sorted({l for l, _ in every}),
                  ["all types", "idt", "inverter", "mfm", "smb"])

            # ── BOTH MARKS, IN ONE PLACE, ON EVERY WORKSHEET ─────────────────
            # The band used to span the whole table with Trinity Touch flush to
            # its far right, so on a 33-column meter sheet the mark sat 3,287px
            # from the left - off screen when the file opens - and moved from
            # sheet to sheet (659px, 1,816px, 2,884px). Both marks now land on
            # one pixel, at one height, on every worksheet of every type. Read
            # from the drawing XML, which is what Excel itself draws from.
            native = {os.path.basename(k): v
                      for k, v in report_excel._logo_sizes().items()}
            ace, tri = "ace-renewtech-logo.png", "trinity-touch-logo.png"
            seen, placed = [], 0
            for label, blob in every:
                for sheet, marks in _sheet_images(blob).items():
                    where = f"{label}/{sheet}"
                    got = {m["file"]: m for m in marks}
                    if sorted(got) != [ace, tri]:
                        seen.append((where, "missing", sorted(got)))
                        continue
                    placed += 1
                    for f, m in got.items():
                        nw, nh = native[f]
                        if abs(m["w"] / m["h"] - nw / nh) / (nw / nh) > 0.005:
                            seen.append((where, f + " stretched", m["w"] / m["h"]))
                        if m["x"] < 0 or m["y"] < 0:
                            seen.append((where, f + " cropped", (m["x"], m["y"])))
                        if m["y"] + m["h"] > report_excel._BAND_PX + 0.5:
                            seen.append((where, f + " taller than the band", m["h"]))
                    # ONE axis for both marks, and it is the band's own centre
                    # - which is where the merged heading cell centres its text.
                    mid = {f: m["y"] + m["h"] / 2 for f, m in got.items()}
                    if abs(mid[ace] - mid[tri]) > 0.5:
                        seen.append((where, "vertical centres differ",
                                     (round(mid[ace], 1), round(mid[tri], 1))))
                    if abs(mid[ace] - report_excel._BAND_PX / 2) > 0.5:
                        seen.append((where, "not centred in the band",
                                     round(mid[ace], 1)))
                    for who, mark, want in ((ace, got[ace], report_excel.LOGO_HEIGHT_PX),
                                            (tri, got[tri], report_excel.TRINITY_HEIGHT_PX)):
                        if abs(mark["h"] - want) > 0.5:
                            seen.append((where, who + " is the wrong height",
                                         (mark["h"], want)))
                    if got[ace]["x"] + got[ace]["w"] > got[tri]["x"]:
                        seen.append((where, "marks overlap", None))
                    if got[tri]["x"] + got[tri]["w"] > report_excel._BAND_W_PX + 0.5:
                        seen.append((where, "past the band's right edge",
                                     got[tri]["x"] + got[tri]["w"]))
            check("every worksheet carries both marks, whole and unstretched",
                  seen, [])
            # ── DATES ARE REAL DATES, AND THEY READ DD-MM-YYYY ──────────────
            # A timestamp written as text looks right and behaves wrong: it
            # cannot be sorted as time, filtered by date, re-formatted by
            # whoever opens the file, or fed to a formula. Every timestamp cell
            # of every worksheet is checked, not the first of each.
            import datetime as _dt
            wrong_type, wrong_fmt, wrong_range, cells_seen = [], [], [], 0
            for label, blob in every:
                xwb = load_workbook(_io.BytesIO(blob))
                for n in xwb.sheetnames:
                    xws = xwb[n]
                    line = str(xws.cell(report_excel.DATE_ROW + 1, 1).value or "")
                    if line and not re.fullmatch(
                            r"DATE: \d{2}-\d{2}-\d{4} TO \d{2}-\d{2}-\d{4}", line):
                        wrong_range.append((label, n, line))
                    top = int(xws.freeze_panes[1:]) - 1
                    for row in xws.iter_rows(min_row=top + 1, min_col=1, max_col=1):
                        v = row[0].value
                        if v is None or (isinstance(v, str)
                                         and (v.startswith("Generated Date & Time:")
                                              or not v.strip() or v == "—"
                                              or v.startswith("No "))):
                            continue
                        cells_seen += 1
                        if not isinstance(v, (_dt.datetime, _dt.date)):
                            wrong_type.append((label, n, type(v).__name__, v))
                        if row[0].number_format != report_excel.TS_NUM_FORMAT:
                            wrong_fmt.append((label, n, row[0].number_format))
            check("every timestamp cell holds a real date, not text",
                  wrong_type[:5], [])
            check("and every one carries the DD-MM-YYYY HH:MM:SS format",
                  wrong_fmt[:5], [])
            check("the date range reads DD-MM-YYYY on every worksheet",
                  wrong_range[:5], [])
            check("timestamp cells were actually found", cells_seen > 100, True)
            check("the column header says which way round the date is",
                  units.header_of("timestamp"), "Timestamp (DD-MM-YYYY HH:MM:SS)")

            check("no worksheet of any type was skipped", placed,
                  sum(len(_sheet_images(b)) for _, b in every))
            # Equal heights and one axis only hold while each PNG is trimmed
            # to its artwork. ACE used to carry 78px of blank white above the
            # mark and 50px below: its box centred in the band put the MARK
            # 4.3% low and 41% short, beside a Trinity Touch file that is edge
            # to edge. If a logo is ever replaced with a padded one, this is
            # what says so, instead of the drift reappearing in the reports.
            try:
                from PIL import Image
                padded = []
                for path in (report_excel.ACE_LOGO, report_excel.TRINITY_LOGO):
                    art = Image.open(path).convert("RGBA")
                    w_, h_ = art.size
                    grid = art.load()
                    ink = [(x, y) for y in range(h_) for x in range(w_)
                           if grid[x, y][3] > 24
                           and not all(c > 243 for c in grid[x, y][:3])]
                    xs_, ys_ = [p_[0] for p_ in ink], [p_[1] for p_ in ink]
                    fill = ((max(xs_) - min(xs_) + 1) / w_,
                            (max(ys_) - min(ys_) + 1) / h_)
                    if min(fill) < 0.98:
                        padded.append((os.path.basename(path),
                                       round(fill[0], 3), round(fill[1], 3)))
                check("each logo file is trimmed to its artwork", padded, [])
            except ImportError:
                skip("logo trim", "Pillow not installed")

            check("ACE lands on one pixel, at one height, everywhere",
                  sorted({(round(m["x"], 1), round(m["h"], 1))
                          for _, b in every for ms in _sheet_images(b).values()
                          for m in ms if m["file"] == ace}),
                  [(float(report_excel.LOGO_PAD_PX), float(report_excel.LOGO_HEIGHT_PX))])
            check("and so does Trinity Touch",
                  sorted({(round(m["x"], 1), round(m["h"], 1))
                          for _, b in every for ms in _sheet_images(b).values()
                          for m in ms if m["file"] == tri}),
                  [(float(round(report_excel.trinity_x())),
                    float(report_excel.TRINITY_HEIGHT_PX))])

            # Natural numeric order, per workbook, with the four inverter
            # groups kept apart - SMB10 follows SMB9, never SMB1.
            def _nat(name):
                return [int(x) if x.isdigit() else x
                        for x in re.split(r"(\d+)", name)]
            smb_order = []
            for data_, name_, _r in books:
                names = load_workbook(_io.BytesIO(data_), read_only=True).sheetnames
                smb_order.append((name_.split("_SMB_Report_")[0], names))
            check("each SMB workbook is one inverter group, numbered in order",
                  [(g, ns == sorted(ns, key=_nat)) for g, ns in smb_order],
                  [("ICR1_INV1", True), ("ICR1_INV2", True),
                   ("ICR2_INV1", True), ("ICR2_INV2", True)])
            check("17 / 17 / 13 / 13 worksheets, SMB1 first and SMB17 last",
                  [(len(ns), ns[0], ns[-1]) for _, ns in smb_order],
                  [(17, "SMB1", "SMB17"), (17, "SMB1", "SMB17"),
                   (13, "SMB1", "SMB13"), (13, "SMB1", "SMB13")])
        except ImportError:
            skip("workbook read-back", "openpyxl not installed")
    finally:
        db.close()


if __name__ == "__main__":
    test_units()
    test_store()
    test_live()
    print(f"\n{PASS} passed, {FAIL} failed, {SKIP} skipped")
    sys.exit(1 if FAIL else 0)
