# app/services/units.py
"""
Engineering units for the 15 MW Meenakshi tag vocabulary.

Why this module exists
----------------------
The reports module arrived from a plant whose historian used a different tag
vocabulary (GRID_ACTIVE_POWER_MEASURED, AVG_GHI_IRRADIATION, SCB1_DC_POWER …).
Against this plant's 79 distinct tags that map resolved 14 and left 65 unitless,
so most exported columns carried a bare name and the reader had to guess whether
a figure was watts or kilowatts.

How the units below were established
------------------------------------
Every scale here was read off the live ACE15MW archive, not inferred from the
name. Where a name was ambiguous the column was checked against an independent
quantity in the same rows:

  · Inverter DC_POWER — the name suggests nothing about scale, and the maximum
    (3,643,555) suggests watts. The MEDIAN of DC_POWER / AC_POWER over daylight
    rows is 1.0205, so it is kW; the millions are corrupt spikes, not a unit.
  · SMB DC_POWER — DC_POWER / (DC_VOLTAGE x STRING_TOTAL_CURRENT) = 0.000989,
    i.e. 1/1000 of volt-amperes, so kW.
  · SMB DC_GENERATION — the counter's daily rise on 2026-11-10..13 was
    1662.7 / 1743.6 / 1664.2 / 1868.5 against a SUM(DC_POWER)/60 integral of
    1647.2 / 1726.1 / 1647.3 / 1860.0, agreeing within 1%, so kWh.
  · Inverter TODAY_GENERATION — 27,314 kWh against an AC_POWER integral of
    26,807 kWh on the same day, so kWh.
  · Inverter TOTAL_GENERATION — rose 27.314 on the day TODAY_GENERATION read
    27,314: exactly 1000x, so MWh.
  · MFM TOTAL_EXPORT_ENERGY — rose 95.8 / 100.3 / 107.2 on days whose
    TODAY_EXPORT_ENERGY peaked at 95,844 / 100,322 / 107,243 kWh: again 1000x,
    so MWh.
  · MFM TOTAL_ACTIVE_POWER — 8,473 against 8,713 for the summed AC_POWER of all
    four inverters at the same minute, so kW.

The plant's convention therefore is: TODAY_* and YESTERDAY_* counters are kWh,
TOTAL_* counters are MWh.

Deliberately unitless
---------------------
POWER_FACTOR is a dimensionless ratio. ISOLATOR, SPD_STATUS and SPARE are
status/placeholder columns with no engineering quantity behind them — they are
left blank rather than given an invented unit.

Resolution order: exact tag, then suffix rule, then unitless.
"""

import re
from typing import Dict, List, Tuple

# ── Units, written once ───────────────────────────────────────────────────────
V, A, KW, KVAR, KVA, HZ, C, PCT, OHM, KWH, MWH = (
    "V", "A", "kW", "kVAr", "kVA", "Hz", "°C", "%", "Ω", "kWh", "MWh")


# ── Exact overrides ───────────────────────────────────────────────────────────
# A tag whose unit the suffix rules would get wrong, or could not reach at all.
OVERRIDES: Dict[str, str] = {
    # Energy counters. The suffix rules cannot distinguish these from each other,
    # because the scale lives in the TODAY_/TOTAL_ prefix, not the suffix.
    "TODAY_GENERATION":         KWH,
    "YESTERDAY_GENERATION":     KWH,
    "TOTAL_GENERATION":         MWH,
    "TODAY_EXPORT_ENERGY":      KWH,
    "YESTERDAY_EXPORT_ENERGY":  KWH,
    "TOTAL_EXPORT_ENERGY":      MWH,
    "TODAY_IMPORT_ENERGY":      KWH,
    "YESTERDAY_IMPORT_ENERGY":  KWH,
    "TOTAL_IMPORT_ENERGY":      MWH,
    "DC_GENERATION":            KWH,

    # Measured quantities whose names carry no unit-bearing suffix.
    "HUMIDITY":              PCT,
    "GROUNDING_RESISTANCE":  OHM,
    "TEMPERATURE":           C,

    # Transformer oil (OTI) and winding (WTI) temperature indicators.
    "IDT_OTI":      C,
    "IDT_HV_WTI":   C,
    "IDT_LV_WTI1":  C,
    "IDT_LV_WTI2":  C,

    # Dimensionless or non-engineering. Present so the resolver reports them as
    # deliberately unitless rather than merely unmatched.
    "POWER_FACTOR": "",
    "ISOLATOR":     "",
    "SPD_STATUS":   "",
    "SPARE":        "",
}


# ── Suffix rules ──────────────────────────────────────────────────────────────
# Checked in order; the first whose suffix matches wins. Every rule below was
# confirmed against the archive for each tag it claims (see the module docstring).
#
# Order matters: APPARANT_POWER and REACTIVE_POWER must be tested before the
# bare _POWER rule, or a kVA column would be labelled kW.
SUFFIX_RULES: List[Tuple[str, str]] = [
    ("_APPARANT_POWER", KVA),     # the historian's spelling, kept verbatim
    ("_APPARENT_POWER", KVA),     # in case a later table spells it correctly
    ("_REACTIVE_POWER", KVAR),
    ("REACTIVE_POWER",  KVAR),    # bare REACTIVE_POWER on the inverter
    ("_ACTIVE_POWER",   KW),
    ("_DC_POWER",       KW),      # PEAK_DC_POWER
    ("DC_POWER",        KW),
    ("AC_POWER",        KW),
    ("_VOLTAGE",        V),
    ("_CURRENT",        A),
    ("FREQUENCY",       HZ),
    ("TEMPRETURE",      C),       # the historian's spelling: AMBIENT_TEMPRETURE
    ("TEMPERATURE",     C),       # IGBT_1_TEMPERATURE
]

# STRING_CURRENT1 … STRING_CURRENT18 end in a digit, so "_CURRENT" alone does not
# reach them. Stripping a trailing run of digits before the suffix test does,
# and costs nothing for every other tag.


def _strip_trailing_digits(tag: str) -> str:
    i = len(tag)
    while i > 1 and tag[i - 1].isdigit():
        i -= 1
    return tag[:i]


def unit_of(tag: str) -> str:
    """The engineering unit for a tag, or '' when it genuinely has none."""
    if not tag:
        return ""
    key = str(tag).strip().upper()
    if key in OVERRIDES:
        return OVERRIDES[key]
    base = _strip_trailing_digits(key)
    for suffix, unit in SUFFIX_RULES:
        if key.endswith(suffix) or base.endswith(suffix):
            return unit
    return ""


# Words that must not be title-cased. Without this, str.title() turns the
# historian's acronyms into "Ac Power", "Igbt 1 Temperature" and "Idt Oti" —
# wrong on a report an engineer reads.
ACRONYMS = frozenset({
    "AC", "DC", "IGBT", "IDT", "SPD", "SMB", "MFM", "HV", "LV", "OTI", "WTI",
    "R", "Y", "B", "RY", "YB", "BR", "PF", "KWH", "MWH", "ICR", "OG", "ACDB",
    "VCB", "EMR", "GHI", "GTI", "UV", "OV", "OC", "EF", "WMS", "IC", "FTP",
})

# The historian misspells some words. They are corrected for display only — the
# column is still selected, queried and exported under its real name. Without
# this the report table said "Ambient Temperature" (the tag picker corrected it)
# while the Excel and CSV headers said "Ambient Tempreture", so the same column
# had two names depending on where you read it.
SPELLING = {
    "TEMPRETURE":  "Temperature",
    "APPARANT":    "Apparent",
    "AVALABILITY": "Availability",
    "PRESURE":     "Pressure",
    "CUMMULATIVE": "Cumulative",
    "IRRADITION":  "Irradiation",
    "REALY":       "Relay",
}


def label_of(tag: str) -> str:
    """Readable tag name: STRING_TOTAL_CURRENT -> 'String Total Current'.

    Acronyms keep their case and the trailing digits of a numbered tag are split
    off, so STRING_CURRENT18 reads "String Current 18" and IGBT_1_TEMPERATURE
    reads "IGBT 1 Temperature". Repeated underscores (IGBT_4__TEMPERATURE is in
    the schema) collapse to one space.
    """
    if tag == "timestamp":
        return "Timestamp"
    if tag == "_equipment":
        return "Equipment"
    words = []
    for raw in str(tag).split("_"):
        if not raw:
            continue
        # Split a trailing number away from its word: CURRENT18 -> CURRENT, 18.
        m = re.match(r"^(.*?)(\d+)$", raw)
        parts = [m.group(1), m.group(2)] if m and m.group(1) else [raw]
        for part in parts:
            if not part:
                continue
            up = part.upper()
            if part.isdigit():
                words.append(part)
            elif up in SPELLING:
                words.append(SPELLING[up])
            elif up in ACRONYMS:
                words.append(part)
            else:
                words.append(part.capitalize())
    return " ".join(words)


def header_of(tag: str) -> str:
    """Column header for a report table or worksheet, unit included when known."""
    if tag in ("timestamp", "TimeCol"):
        return "Timestamp (DD-MM-YYYY HH:MM:SS)"
    unit = unit_of(tag)
    label = label_of(tag)
    return f"{label} ({unit})" if unit else label
