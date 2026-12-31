# app/site.py
"""
Who this installation is, and what the plant is made of.

Everything site-specific lives here so the rest of the application stays the
same code as the other sites. Nothing below is copied from another plant: the
equipment registry is built from THIS database's own schema at startup, so a
combiner box added in the field appears in the reports without an edit here.

Plant topology, read from ACE15MW
---------------------------------
Two inverter control rooms, two inverters each:

    ICR1_INVERTER1   ICR1_INVERTER2   ICR2_INVERTER1   ICR2_INVERTER2

Each inverter carries its own string combiner boxes (ICR1 has 17 per inverter,
ICR2 has 13), one weather station serves the plant, and the switchgear is
metered by MFMs with VCBs, protection relays and annunciators beside them.

There is no plant controller table here. Plant power comes from
DASHBORAD_TREND."ACTIVE POWER", and the day's energy from DGR, which the SCADA
writes as a daily summary - a different arrangement from a site that exports a
PPC block, and the reason the dashboard queries in this project are its own.
"""

from typing import Dict, List, Optional
import re

from app.config import get_installed_capacity_mw, get_dc_capacity_mwp

# ── Identity ─────────────────────────────────────────────────────────────────
SITE_NAME      = "15 MW Meenakshi"
SITE_LOCATION  = "Sivagangai District, Tamil Nadu"
SITE_SHORT     = "Meenakshi"
# The AC rating: what the inverters and the export meter are limited to, and
# the figure the plant is named and sold by. Overridable with
# INSTALLED_CAPACITY_MW so a re-rating does not need a code change.
PLANT_CAPACITY_MW = get_installed_capacity_mw()

# The DC array nameplate, which is larger - this plant clips at its AC rating
# for hours on a clear day. Performance ratio references energy to THIS, not to
# PLANT_CAPACITY_MW; see the measurement in app/config.py for where it comes
# from. Everything else about the plant (its name, its capacity tiles, its
# energy ceilings) stays on the AC rating.
PLANT_DC_CAPACITY_MWP = get_dc_capacity_mwp()

# Latitude/longitude of Sivagangai, used only for sunrise/sunset context.
SITE_LAT = 9.8433
SITE_LON = 78.4809

# ── Tables that are not equipment ────────────────────────────────────────────
# DGR is the SCADA's own daily summary and DASHBORAD_TREND is the dashboard
# series; both are read directly by the dashboard rather than offered as
# selectable equipment. FTP is the file-transfer snapshot the SCADA writes for
# the off-site uploader - the same values, already covered elsewhere.
NON_EQUIPMENT_TABLES = frozenset({"DGR", "DASHBORAD_TREND", "FTP"})

# The dashboard's own sources.
TREND_TABLE   = "DASHBORAD_TREND"
TREND_POWER   = "ACTIVE POWER"      # kW, 1-minute. Note the space in the name.
TREND_GHI     = "GHI"
TREND_GTI     = "GTI"
DGR_TABLE     = "DGR"
WMS_TABLE     = "WMS"

# The four inverters, in display order.
INVERTERS = ["ICR1_INVERTER1", "ICR1_INVERTER2", "ICR2_INVERTER1", "ICR2_INVERTER2"]

# Per-inverter daily and lifetime generation columns in DGR. BOTH are MWh -
# the DGR copies are already scaled, unlike the identically-named column in
# the standalone inverter tables, which is kWh and so reads 1000x larger
# (2026-11-20, ICR1_INVERTER1: DGR 26.020 against ICR1_INVERTER1 26,020.0).
# ── Inverter report sheet names ──────────────────────────────────────────────
# The Inverter Excel report carries one worksheet per inverter, under the names
# the plant's own paperwork uses. The mapping is explicit rather than derived
# from the table name, because a display label is not evidence of which device a
# table holds - so each pairing below was checked against ACE15MW on 2026-12-02:
#
#   · There are exactly four inverter tables. Every other table matching
#     '%INVERTER%' is a string combiner box (ICR1_INVERTER1_SMB1 … ), 60 of them.
#   · All four carry the same 28 columns. Only the ORDER differs: in
#     ICR1_INVERTER1 the RY/YB/BR voltages sit at the end, in the other three
#     they sit before TODAY_GENERATION. Reports select by column NAME, so this
#     changes nothing - but a positional read of these tables would be wrong.
#   · The four tables hold genuinely different readings at the same minute
#     (13/11 10:01: 1133 / 928 / 1716 / 1110 kW), so none is a mirror of another.
#   · Their TODAY_GENERATION counters sum to 98.5-98.7% of the plant's outgoing
#     meter on three sample days (96,940 vs 95,604 kWh; 108,836 vs 107,243;
#     91,755 vs 90,541) - the expected transformer and line loss, which is what
#     confirms these four ARE the plant's inverters.
#   · The ICR1 pair is the larger one (~30,560 kWh/day each against ~23,879 for
#     ICR2), matching their 4,239 kW and 3,300 kW nameplates.
#
# Ordered: the workbook's worksheets appear in this order.
# The client names these tabs "ICR1 INV1" - the control room, then the
# inverter, spaced rather than underscored. The room stays in the tab name, so
# the four names are unique even though the export still writes one workbook
# per room.
INVERTER_SHEETS: List[tuple] = [
    ("ICR1 INV1", "ICR1_INVERTER1"),
    ("ICR1 INV2", "ICR1_INVERTER2"),
    ("ICR2 INV1", "ICR2_INVERTER1"),
    ("ICR2 INV2", "ICR2_INVERTER2"),
]

# table -> worksheet name
INVERTER_SHEET_OF: Dict[str, str] = {tbl: sheet for sheet, tbl in INVERTER_SHEETS}


def _inverter_rooms() -> List[tuple]:
    """[(room, [(worksheet name, table)])] - the inverters of each control room.

    Derived from INVERTER_SHEETS by reading the room off the front of each
    name, so the two stay in step: "ICR1 INV1" belongs to ICR1. The tab keeps
    its full name; the room is what decides which workbook it lands in.
    """
    rooms: Dict[str, List[tuple]] = {}
    for sheet, tbl in INVERTER_SHEETS:
        rooms.setdefault(sheet.split(" ")[0], []).append((sheet, tbl))
    return list(rooms.items())


INVERTER_ROOMS: List[tuple] = _inverter_rooms()

# table -> the control room that holds it
INVERTER_ROOM_OF: Dict[str, str] = {
    tbl: room for room, pairs in INVERTER_ROOMS for _, tbl in pairs
}


# ── Combiner box (SMB) report sheet names ────────────────────────────────────
# The SMB report carries one worksheet per box, named for the whole hierarchy so
# a sheet cannot be mistaken for a box on another inverter:
#
#     ICR1_INV1_SMB1 … ICR1_INV1_SMB17
#     ICR1_INV2_SMB1 … ICR1_INV2_SMB17
#     ICR2_INV1_SMB1 … ICR2_INV1_SMB13
#     ICR2_INV2_SMB1 … ICR2_INV2_SMB13
#
# Derived from the tables the schema actually holds, not written out, so a box
# added or removed in the field appears or disappears without an edit here.
# Checked against ACE15MW on 2026-12-02: 60 tables matching '%SMB%', every one
# named ICR{n}_INVERTER{m}_SMB{k}, numbered contiguously 17/17/13/13 with no
# gaps, and all 60 carrying the same 32 columns (the SMB1 tables list them in a
# different ORDER from SMB2 upward - immaterial, because reports select by name).
#
# The longest name is 15 characters, well inside Excel's 31-character limit, and
# `report_excel.safe_sheet_name` enforces that limit anyway.
_SMB_PATTERN = re.compile(r"^(ICR\d+)_INVERTER(\d+)_SMB(\d+)$", re.IGNORECASE)


def smb_sheet_name(table: str) -> str:
    """ICR1_INVERTER1_SMB1 -> 'ICR1_INV1_SMB1'. '' when not an SMB table.

    The fully qualified form, used when more than one inverter's boxes share a
    workbook and a bare SMB1 would mean four different boxes.
    """
    m = _SMB_PATTERN.match(str(table or ""))
    if not m:
        return ""
    return f"{m.group(1).upper()}_INV{int(m.group(2))}_SMB{int(m.group(3))}"


def smb_box_name(table: str) -> str:
    """ICR1_INVERTER1_SMB1 -> 'SMB1'. The box on its own, without its parent."""
    m = _SMB_PATTERN.match(str(table or ""))
    return f"SMB{int(m.group(3))}" if m else ""


def smb_parent(table: str) -> str:
    """ICR1_INVERTER1_SMB1 -> 'ICR1_INVERTER1'. '' when not an SMB table.

    The inverter a combiner box hangs off, read from the table's own name, so
    nothing has to be listed or kept in step with the schema.
    """
    m = _SMB_PATTERN.match(str(table or ""))
    return f"{m.group(1).upper()}_INVERTER{int(m.group(2))}" if m else ""


# ── Energy meter (MFM) report sheet names ────────────────────────────────────
# One worksheet per meter, named by its own table: the names are already short,
# unique and exactly what the equipment picker shows, so inventing a label would
# only put a second name on the same thing.
#
# Checked against ACE15MW on 2026-12-02: seven tables match '%MFM%' and there is
# no eighth meter hiding under another name - the only other non-inverter,
# non-combiner tables are the switchgear beside them (4 VCB, 4 relays, 4
# annunciators), the two transformers, the weather station, DGR, FTP and
# DASHBORAD_TREND. Longest name is 17 characters, inside Excel's 31.
#
# Ordered by control room, so ICR1's meters come before ICR2's and the plant's
# own 1.5 MW ACDB meter leads.
_MFM_ORDER = ["1_5MW_ACDB_MFM", "ICR1_ACDB_MFM", "ICR1_INCOMER1_MFM",
              "ICR1_INCOMER2_MFM", "ICR1_OG_MFM", "ICR2_ACDB_MFM", "ICR2_ICOG_MFM"]


def mfm_sheets(tables: List[str]) -> List[tuple]:
    """[(worksheet name, table)] for every energy meter, in plant order.

    Meters named above keep that order; any the schema gains later are appended
    in natural order rather than dropped.
    """
    known = [t for t in _MFM_ORDER if t in (tables or [])]
    extra = sorted((t for t in (tables or []) if t not in _MFM_ORDER), key=_natural)
    return [(t, t) for t in known + extra]


# ── MFM report: the switchgear bay of a control room ─────────────────────────
# An MFM report covers a control room's whole metering bay, not just its energy
# meters: the ACDB and incomer/outgoing meters together with the annunciator,
# protection relay and breaker beside each of them. The equipment picker offers
# the control rooms, ICR1 and ICR2, and each becomes its bay's worksheets.
#
# Every pairing below was checked against ACE15MW on 2026-12-02; all 18 tables
# exist and none was substituted or invented.
#
# The two bays are NOT symmetrical, and that is the plant, not an omission:
# ICR1 has two incomers (IC1, IC2) each with its own annunciator, relay and VCB
# plus a separate outgoing feeder - 13 tables. ICR2 has a single combined
# incoming-outgoing feeder, ICOG, so its bay is 5 tables. There is no
# ICR2_INCOMER1/2 and no ICR2_IC1/IC2 switchgear in the database.
MFM_BAYS: Dict[str, List[tuple]] = {
    # Ordered the way the bay is wired and the way an engineer reads it: the
    # ACDB first, then each feeder as a block - its meter, annunciator,
    # protection relay and breaker together - incomer 1, incomer 2, outgoing.
    # ICR2 below already reads this way; before, ICR1 listed all four meters,
    # then the outgoing feeder's switchgear, then the two incomers' interleaved
    # (IC1_ANNUNCIATOR, IC2_ANNUNCIATOR, IC1_RELAY, IC2_RELAY, …), so following
    # one feeder through the workbook meant jumping between distant tabs.
    # Worksheet names and their tables are untouched; only the order changed.
    "ICR1": [
        ("ACDB",            "ICR1_ACDB_MFM"),
        ("INC1_MFM",        "ICR1_INCOMER1_MFM"),
        ("IC1_ANNUNCIATOR", "ICR1_IC1_ANNUNCIATOR"),
        ("IC1_RELAY",       "ICR1_IC1_RELAY"),
        ("IC1_VCB",         "ICR1_IC1_VCB"),
        ("INC2_MFM",        "ICR1_INCOMER2_MFM"),
        ("IC2_ANNUNCIATOR", "ICR1_IC2_ANNUNCIATOR"),
        ("IC2_RELAY",       "ICR1_IC2_RELAY"),
        ("IC2_VCB",         "ICR1_IC2_VCB"),
        ("OG_MFM",          "ICR1_OG_MFM"),
        ("OG_ANNUNCIATOR",  "ICR1_OG_ANNUNCIATOR"),
        ("OG_RELAY",        "ICR1_OG_RELAY"),
        ("OG_VCB",          "ICR1_OG_VCB"),
    ],
    "ICR2": [
        ("ACDB",             "ICR2_ACDB_MFM"),
        ("ICOG_MFM",         "ICR2_ICOG_MFM"),
        ("ICOG_ANNUNCIATOR", "ICR2_ICOG_ANNUNCIATOR"),
        ("ICOG_RELAY",       "ICR2_ICOG_RELAY"),
        ("ICOG_VCB",         "ICR2_ICOG_VCB"),
    ],
}

# ── Transformer (IDT) bays ───────────────────────────────────────────────────
# One inverter duty transformer per control room, each with the same four
# temperature indicators (oil, HV winding, both LV windings). Checked against
# ACE15MW on 2026-12-02: ICR1_IDT and ICR2_IDT are the only transformer tables.
IDT_BAYS: Dict[str, List[tuple]] = {
    "ICR1": [("IDT", "ICR1_IDT")],
    "ICR2": [("IDT", "ICR2_IDT")],
}

# Equipment types whose picker offers CONTROL ROOMS rather than tables. Each
# room stands for its own set of equipment, and one selection becomes that
# set's worksheets. Every type not listed here keeps naming its tables
# directly, which is right where the table IS the equipment - an inverter, a
# combiner box.
BAYS: Dict[str, Dict[str, List[tuple]]] = {"MFM": MFM_BAYS, "IDT": IDT_BAYS}


def is_grouped_type(equipment_type: str) -> bool:
    """True when this type's picker offers control rooms."""
    return equipment_type in BAYS


def groups_for(equipment_type: str) -> List[str]:
    """The control rooms this type offers, in order."""
    return list(BAYS.get(equipment_type) or {})


def is_group(equipment_type: str, identifier: str) -> bool:
    """True when the identifier names a control room rather than a table."""
    return str(identifier or "").upper() in (BAYS.get(equipment_type) or {})


def bay_sheets(equipment_type: str, groups: List[str]) -> List[tuple]:
    """[(worksheet name, table)] for the selected rooms, in bay order.

    A worksheet is named for its own equipment - ACDB, OG_MFM, OG_VCB,
    IC1_RELAY - because that is what the tab has to identify; which room it
    belongs to is in the sheet's own Equipment row.

    A name is prefixed with its room ONLY when two selected rooms both use it,
    and then for both of them, because Excel cannot hold two sheets of one
    name. For IDT both rooms call it IDT, so one room gives "IDT" and both give
    ICR1_IDT/ICR2_IDT. MFM never reaches that case: its export writes one
    workbook per control room, so each workbook's names are the short ones and
    ICR1's and ICR2's data cannot be mixed in a single file.
    """
    bays = BAYS.get(equipment_type) or {}
    wanted = {str(x).upper() for x in (groups or [])}
    chosen = [g for g in bays if g in wanted]

    seen: Dict[str, int] = {}
    for room in chosen:
        for sheet, _ in bays[room]:
            seen[sheet] = seen.get(sheet, 0) + 1
    shared = {name for name, n in seen.items() if n > 1}

    out: List[tuple] = []
    for room in chosen:
        for sheet, table in bays[room]:
            out.append((f"{room}_{sheet}" if sheet in shared else sheet, table))
    return out


def expand_bay(equipment_type: str, identifiers: List[str]) -> List[str]:
    """Replace any control-room identifier with its tables, order preserved.

    An identifier that is already a table passes through, so a saved report
    naming one directly keeps working.
    """
    bays = BAYS.get(equipment_type) or {}
    if not bays:
        return list(identifiers or [])
    out: List[str] = []
    for ident in identifiers or []:
        key = str(ident or "").upper()
        if key in bays:
            out.extend(t for _, t in bays[key])
        elif ident:
            out.append(ident)
    seen, unique = set(), []
    for t in out:
        if t not in seen:
            seen.add(t)
            unique.append(t)
    return unique


def room_of(equipment_type: str, table: str) -> Optional[str]:
    """Which room owns a bay table, or None when it is not one."""
    for room, pairs in (BAYS.get(equipment_type) or {}).items():
        if any(t == table for _, t in pairs):
            return room
    return None


# The identifiers the picker offers for MFM.
MFM_GROUPS: List[str] = list(MFM_BAYS)

# The plant's 1.5 MW ACDB meter belongs to no control room, so it is not in a
# bay. It is still a real meter and still exported, under its own worksheet,
# whenever a bay is selected on its own would leave it out - see mfm_bay_sheets.
MFM_UNGROUPED: List[tuple] = [("1_5MW_ACDB", "1_5MW_ACDB_MFM")]


def is_mfm_group(identifier: str) -> bool:
    """True when the identifier names a control room rather than a table."""
    return is_group("MFM", identifier)


def mfm_bay_sheets(groups: List[str]) -> List[tuple]:
    """[(worksheet name, table)] for the selected control rooms, in bay order.

    Each room gives that bay's own short names - ACDB, INC1_MFM, OG_VCB and so
    on - because an MFM export writes one workbook per room and so can never
    put two rooms' sheets in one file.
    """
    return bay_sheets("MFM", groups)


def expand_mfm(identifiers: List[str]) -> List[str]:
    """Replace any control-room identifier with its bay's tables, order kept.

    An identifier that is already a table is passed through, so a caller that
    still names a meter directly keeps working.
    """
    return expand_bay("MFM", identifiers)


# The four inverter groups an SMB report is organised by, in plant order. Each
# worksheet of the SMB workbook is one of these, holding every combiner box
# that hangs off that inverter. Derived from INVERTERS so a plant with more
# inverters needs no edit here.
SMB_GROUPS: List[tuple] = [
    (f"{inv.split('_')[0]}_INV{inv.split('INVERTER')[1]}", inv) for inv in INVERTERS
]


def smb_group_name(table: str) -> str:
    """ICR1_INVERTER2_SMB5 -> 'ICR1_INV2'. The worksheet its box belongs on."""
    parent = smb_parent(table)
    if not parent:
        return ""
    room, _, num = parent.partition("_INVERTER")
    return f"{room}_INV{num}"


def smb_sheets(tables: List[str]) -> List[tuple]:
    """[(worksheet name, table)] for every SMB table, in equipment order.

    A tab is named for its box and nothing else: SMB1, SMB2, SMB17. No control
    room, no inverter, no suffix. ICR1_INVERTER2_SMB5 gives a worksheet titled
    SMB5.

    Ordered by control room, then inverter, then box number, so the workbook
    reads ICR1 Inverter 1's boxes, then ICR1 Inverter 2's, and SMB10 follows
    SMB9 rather than SMB1.

    How many boxes there are is never assumed: the list is whatever the selected
    tables are, so an inverter with 17 gives 17 sheets and one with 13 gives 13.

    Numbers repeat across inverters - all four have an SMB1 - so a workbook
    holding boxes from more than one inverter has names that collide, and Excel
    cannot hold two sheets of one name. `report_excel.safe_sheet_name` settles
    that the only way left, by appending a counter: SMB5, then SMB5_1. Which
    inverter each belongs to is in the sheet's own Equipment row and in the
    Equipment column of every data row. Selecting one inverter - the usual case
    - never collides, so its tabs are SMB1 … SMB17 exactly.
    """
    out = []
    for table in tables or []:
        m = _SMB_PATTERN.match(str(table))
        if m:
            out.append((m.group(1).upper(), int(m.group(2)), int(m.group(3)), table))
    out.sort(key=lambda r: (r[0], r[1], r[2]))
    return [(f"SMB{box}", table) for _, _, box, table in out]


DGR_TODAY_GEN = {inv: f"{inv}_TODAY_GENERATION" for inv in INVERTERS}
DGR_TOTAL_GEN = {inv: f"{inv}_TOTAL_GENERATION" for inv in INVERTERS}
DGR_YDAY_GEN  = {inv: f"{inv}_YESTERDAY_GENERATION" for inv in INVERTERS}

# The outgoing meter occasionally reports an impossible day: 2,154,172 kWh on
# 2026-10-27, and five more like it, against a plant that cannot physically
# export more than its nameplate times 24 hours. Those samples are rejected
# before anything is summed. The ceiling carries 10% headroom so a genuine
# record day is never discarded, and it is a sanity bound rather than a
# calibration - on every day where the archive is complete, the surviving meter
# reading and an independent integral of the power channel agree to within
# 0.25 MWh.
DAILY_ENERGY_CEILING_KWH = PLANT_CAPACITY_MW * 24.0 * 1000.0 * 1.1

# Export metering. The outgoing feeders are what the grid actually receives.
EXPORT_METERS = ["ICR1_OG_MFM", "ICR2_ICOG_MFM"]

# The one feeder that carries the whole plant. ICR2 reaches the grid through
# ICR1's outgoing bay, so this meter - not the pair above - is the plant's
# export: on 2026-11-20 it read 90.5 MWh against 39.2 at ICR2's own ICOG and a
# 91.8 MWh inverter sum. The dashboard and the generation reports both read it,
# so it is named once here rather than spelled out in each.
PLANT_METER_TABLE = "ICR1_OG_MFM"

# Inverter temperature shown on the dashboard. Each inverter reports four IGBT
# sensors; the cabinet reading is the one that represents the machine.
INVERTER_TEMP_COL = "CABINET_TEMPRETURE"      # the SCADA's spelling
INVERTER_POWER_COL = "AC_POWER"
INVERTER_TODAY_GEN = "TODAY_GENERATION"

# Annunciators, relays and breakers carry the plant's trip flags. There is no
# alarm log in this database, so the dashboard's alarm panel reads these
# instead: a flag that is true is a condition standing right now.
ALARM_SOURCES = {
    "ANNUNCIATOR": "Annunciator",
    "RELAY":       "Protection relay",
    "VCB":         "Breaker",
}
# Flags that mean "healthy" rather than "in alarm", so they are never reported.
ALARM_IGNORE_TAGS = frozenset({
    "SPARE", "CB_IN_SERVICE", "LOCAL_POSITION", "REMOTE_POSITION",
    "SPRING_CHARGING", "BREAKER_ON", "RELAY_OUT_OF_SERVICE",
})


# Not selectable as equipment, by decision rather than by omission: the
# switchgear tables (*_VCB, *_RELAY, *_ANNUNCIATOR) and the weather station.
# They are still read elsewhere - the dashboard's alarm panel reads the trip
# flags straight from the switchgear tables, and WMS supplies irradiance and
# temperature to the KPI and performance-ratio calculations. Dropping them from
# the registry removes them from the Equipment Type dropdown only; no table is
# touched and no query that already uses them changes.

# ── Equipment grouping ───────────────────────────────────────────────────────
# Each rule claims the tables whose name matches, in order: the first match
# wins, so the combiner-box rule has to be tried before the inverter rule.
# The four equipment types this plant reports on, named as the site names them.
# SMB is the string monitoring box, MFM the multi-function meter, IDT the
# inverter duty transformer.
#
# The order is the order the dropdown shows: the generating equipment first,
# then what measures and carries its output.
_GROUPS = [
    ("Inverter", re.compile(r"^ICR\d+_INVERTER\d+$")),
    ("SMB",      re.compile(r"^ICR\d+_INVERTER\d+_SMB\d+$")),
    ("MFM",      re.compile(r"_MFM$")),
    ("IDT",      re.compile(r"_IDT$")),
]

# ── Units, inferred from the tag name ────────────────────────────────────────
# The historian stores no unit metadata, so it is read off the name. Ordered:
# the first pattern that matches wins, which is why ENERGY precedes POWER.
_UNITS = [
    (re.compile(r"(ENERGY|GENERATION|EXPORT|IMPORT)$"), "kWh"),
    (re.compile(r"CUMMULATIVE_(GHI|GTI)"),              "kWh/m2"),
    (re.compile(r"APPARANT_POWER"),                     "kVA"),
    (re.compile(r"REACTIVE_POWER"),                     "kVAR"),
    (re.compile(r"POWER_FACTOR"),                       ""),
    (re.compile(r"POWER"),                              "kW"),
    (re.compile(r"VOLTAGE"),                            "V"),
    (re.compile(r"CURRENT"),                            "A"),
    (re.compile(r"FREQUENCY"),                          "Hz"),
    (re.compile(r"(GHI|GTI|IRRADI)"),                   "W/m2"),
    (re.compile(r"(TEMP|TEMPRETURE|TEMPERATURE|WTI|OTI)"), "C"),
    (re.compile(r"HUMIDITY"),                           "%"),
    (re.compile(r"WIND_SPEED"),                         "m/s"),
    (re.compile(r"WIND_DIRECTION"),                     "deg"),
    (re.compile(r"PRES+URE"),                           "hPa"),
    (re.compile(r"RAIN"),                               "mm"),
    (re.compile(r"RESISTANCE"),                         "ohm"),
    (re.compile(r"AVALABILITY|AVAILABILITY"),           "%"),
    (re.compile(r"YIELD"),                              "kWh/kWp"),
]

_LABEL_FIXES = {
    "TEMPRETURE": "Temperature", "APPARANT": "Apparent", "AVALABILITY": "Availability",
    "PRESURE": "Pressure", "CUMMULATIVE": "Cumulative", "IRRADITION": "Irradiation",
    "REALY": "Relay", "MFM": "MFM", "SMB": "SMB", "VCB": "VCB", "IDT": "IDT",
    "GHI": "GHI", "GTI": "GTI", "DC": "DC", "AC": "AC", "IGBT": "IGBT",
    "ICR": "ICR", "OG": "OG", "IC": "IC", "SPD": "SPD", "UV": "UV", "OV": "OV",
    "OC": "OC", "EF": "EF", "EMR": "EMR", "WTI": "WTI", "OTI": "OTI",
    "RY": "RY", "YB": "YB", "BR": "BR", "FTP": "FTP",
}

_META = {"TimeCol", "MSecCol", "LocalCol", "UserCol", "ReasonCol", "UniID", "TraID"}

# ── Columns the plant records but nobody reports on ──────────────────────────
# Spare channels: wiring the panel builder left free. They exist on 60 combiner
# boxes (SPARE) and on the annunciators (SPARE, SPARE1 … SPARE4), they hold no
# measurement anybody reads, and the client does not want them offered as tags
# or printed as columns. Checked against ACE15MW on 2026-12-04: these are the
# only SPARE-family columns in the database, and no inverter, energy meter or
# transformer table has one.
#
# This is a REPORTING exclusion. The columns stay in the database untouched;
# they are simply never offered, never queried and never printed.
EXCLUDED_COLUMNS = frozenset({"SPARE", "SPARE1", "SPARE2", "SPARE3", "SPARE4"})


def is_excluded(column: str) -> bool:
    """True for a column that must never reach a tag list, a query or a sheet."""
    return str(column or "").strip().upper() in EXCLUDED_COLUMNS


def unit_for(tag: str) -> str:
    """The unit a tag is measured in.

    `app/services/units.py` answers first. It carries the units that were checked
    against the archive itself, and it corrects this module's rules in one
    important place: the `(ENERGY|GENERATION|EXPORT|IMPORT)$ -> kWh` pattern below
    also catches TOTAL_GENERATION and TOTAL_EXPORT_ENERGY, which are MWh - their
    daily rise is exactly 1/1000 of the matching TODAY_ counter. The patterns
    remain as a fallback for tags units.py does not know, such as the weather
    station's irradiance and wind channels.
    """
    from app.services.units import unit_of           # local: avoids an import cycle
    resolved = unit_of(tag)
    if resolved:
        return resolved
    up = tag.upper()
    # A tag units.py deliberately leaves blank (POWER_FACTOR, ISOLATOR, SPD_STATUS,
    # SPARE) must stay blank rather than fall through to a pattern.
    from app.services.units import OVERRIDES
    if up in OVERRIDES:
        return OVERRIDES[up]
    for pat, unit in _UNITS:
        if pat.search(up):
            return unit
    return ""


def label_for(tag: str) -> str:
    """A readable label: AMBIENT_TEMPRETURE -> 'Ambient Temperature'.

    Delegates to `app/services/units.py` so a column has ONE display name
    wherever it is read - the tag picker, the report table, the Excel header and
    the CSV header. They disagreed before this: the picker corrected the
    historian's "TEMPRETURE" and the exports did not.
    """
    from app.services.units import label_of         # local: avoids an import cycle
    return label_of(tag)


def group_of(table: str) -> str:
    """Which equipment type a table belongs to, or '' when it is not selectable.

    A table that matches no rule is NOT selectable. It used to fall into an
    "Other" bucket, which would now quietly re-admit every switchgear table the
    moment its rule was removed - the opposite of what dropping it was for.
    """
    if table in NON_EQUIPMENT_TABLES:
        return ""
    for name, pat in _GROUPS:
        if pat.search(table):
            return name
    return ""


def build_registry(schema: Dict[str, Dict[str, str]]) -> Dict[str, dict]:
    """The equipment registry for THIS plant, from the live schema.

    `schema` is {table: {column: sql_type}}, as the schema cache holds it. Each
    equipment type gets the tables that match its pattern and the union of their
    measurement columns, so a type whose devices differ slightly - ICR1 has 17
    combiner boxes per inverter and ICR2 has 13 - still offers every tag, and the
    report layer skips the ones a given device does not have.
    """
    out: Dict[str, dict] = {}
    for table, cols in sorted(schema.items()):
        if "TimeCol" not in cols:
            continue
        g = group_of(table)
        if not g:
            continue
        entry = out.setdefault(g, {"tables": [], "time_col": "TimeCol", "tags": {}})
        entry["tables"].append(table)
        for c in cols:
            if c in _META or is_excluded(c) or c in entry["tags"]:
                continue
            entry["tags"][c] = {"unit": unit_for(c), "label": label_for(c)}
    for entry in out.values():
        entry["tables"].sort(key=_natural)
    return out


def _natural(name: str) -> List:
    """Sort SMB10 after SMB9, not after SMB1."""
    return [int(p) if p.isdigit() else p for p in re.split(r"(\d+)", name)]
