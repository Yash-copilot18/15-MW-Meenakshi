# app/services/data_quality.py
"""
Duplicate-measurement statistics for a report's own equipment and date range.

This module only *measures*. It does not deduplicate: the single approved
implementation in `app/services/dedup.py` already does that inside the query
layer, and the retained-value column below is read back out of that very query
rather than recomputed, so there is exactly one rule in the codebase for which
record survives.

Access is strictly read-only — SELECT and GROUP BY. Nothing here writes, updates
or deletes a historian record.

What is counted, per equipment table and range
----------------------------------------------
source_records
    Rows physically present. COUNT(*).
unique_records
    Distinct (equipment, tag, second) keys — the number of measurements, and the
    number of rows a report actually returns.
duplicate_records
    source_records - unique_records: retransmitted polls.
exact_duplicate_records
    Rows beyond the first that share an identical `LocalCol` to the millisecond.
    Separated from the above because they are a different fault: a byte-identical
    re-insert rather than a re-poll a few milliseconds later.
conflicting_groups
    Duplicated seconds where two rows disagree on a selected tag and neither
    value is NULL. These are the ones worth a human's attention, so each is
    reported with its timestamp, the tag, the competing values, and the value the
    approved rule retained.
"""

import logging
from typing import Dict, List, Optional, Sequence

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.services import dedup, schema_cache

logger = logging.getLogger(__name__)

# How many conflicting groups to describe in full. A report's metadata needs
# evidence, not a transcript; the count is always exact even when samples are cut.
MAX_CONFLICT_SAMPLES = 20


def _rng(from_dt: str, to_dt: str) -> str:
    return f"LocalCol >= '{from_dt}' AND LocalCol <= '{to_dt}'"


def _differs(a, b) -> bool:
    """True when two readings of the same tag genuinely disagree.

    A NULL against a value is absence, not disagreement — the deduplication rule
    already prefers the populated row — so it is not reported as a conflict.
    Floats are compared with a relative tolerance so that the 4th-to-6th
    significant-digit drift between two polls milliseconds apart is not dressed up
    as a contradiction.
    """
    if a is None or b is None:
        return False
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) \
            and not isinstance(a, bool) and not isinstance(b, bool):
        scale = max(abs(float(a)), abs(float(b)), 1e-9)
        return abs(float(a) - float(b)) / scale > 1e-6
    return a != b


def for_equipment(db: Session, table: str, tags: Sequence[str],
                  from_dt: str, to_dt: str) -> dict:
    """Duplicate statistics for one equipment table over one range."""
    stats = {
        "equipment":               table,
        "source_records":          0,
        "unique_records":          0,
        "duplicate_records":       0,
        "exact_duplicate_records": 0,
        "duplicate_pct":           0.0,
        "conflicting_groups":      0,
        "conflicts":               [],
        "deduplicated":            False,
        "note":                    "",
    }

    col_types = schema_cache.get_columns(db, table) or {}
    if not col_types:
        stats["note"] = "Schema unavailable; no duplicate statistics computed."
        return stats

    applies = dedup.applies_to(table, col_types)
    stats["deduplicated"] = applies
    rng = _rng(from_dt, to_dt)

    src = db.execute(text(f"SELECT COUNT(*) FROM [{table}] WHERE {rng}")).scalar() or 0
    stats["source_records"] = int(src)

    if not applies:
        # No MSecCol, or an event log: every row is its own measurement.
        stats["unique_records"] = int(src)
        stats["note"] = ("This table is not deduplicated (no sub-second sequence "
                         "column), so every record is reported as unique.")
        return stats

    uniq = db.execute(text(
        f"SELECT COUNT(*) FROM {dedup.count_source(table, col_types, where=rng)}"
    )).scalar() or 0
    exact = db.execute(text(
        f"SELECT ISNULL(SUM(c - 1), 0) FROM (SELECT COUNT(*) AS c FROM [{table}] "
        f"WHERE {rng} GROUP BY LocalCol HAVING COUNT(*) > 1) AS x"
    )).scalar() or 0

    stats["unique_records"]          = int(uniq)
    stats["duplicate_records"]       = max(int(src) - int(uniq), 0)
    stats["exact_duplicate_records"] = int(exact)
    stats["duplicate_pct"]           = round(100.0 * stats["duplicate_records"] / src, 4) if src else 0.0

    if stats["duplicate_records"]:
        try:
            stats["conflicts"] = _conflicts(db, table, tags, col_types, rng)
            stats["conflicting_groups"] = len(stats["conflicts"])
            if stats["conflicting_groups"] > MAX_CONFLICT_SAMPLES:
                stats["conflicts"] = stats["conflicts"][:MAX_CONFLICT_SAMPLES]
        except Exception as exc:                        # noqa: BLE001
            # A failed conflict scan must not fail the export; say so instead of
            # reporting zero conflicts, which would be a false all-clear.
            logger.warning("Conflict scan failed for %s: %s", table, exc)
            stats["note"] = f"Duplicate counts are exact; conflict scan unavailable ({exc})."
    return stats


def _conflicts(db: Session, table: str, tags: Sequence[str],
               col_types: Dict[str, str], rng: str) -> List[dict]:
    """Describe every duplicated second where two rows disagree on a tag."""
    wanted = [t for t in dedup.tag_columns(tags) if t in col_types] \
        or [c for c in dedup.tag_columns(col_types.keys())][:40]
    if not wanted:
        return []

    cols = ", ".join(f"[{c}]" for c in wanted)
    key  = dedup.SECOND_KEY

    # Only the rows that sit in a duplicated second — in this archive a handful.
    rows = db.execute(text(
        f"SELECT {key} AS _k, LocalCol, MSecCol, {cols} FROM [{table}] "
        f"WHERE {rng} AND {key} IN ("
        f"  SELECT {key} FROM [{table}] WHERE {rng} "
        f"  GROUP BY {key} HAVING COUNT(*) > 1) "
        f"ORDER BY LocalCol, MSecCol"
    )).mappings().all()
    if not rows:
        return []

    # The record the approved rule keeps, straight out of dedup.source() — not
    # recomputed here.
    kept = {
        r["LocalCol"]: r
        for r in db.execute(text(
            f"SELECT LocalCol, MSecCol, {cols} FROM "
            f"{dedup.source(table, wanted, col_types, where=rng)} "
            f"WHERE {key} IN (SELECT {key} FROM [{table}] WHERE {rng} "
            f"GROUP BY {key} HAVING COUNT(*) > 1)"
        )).mappings().all()
    }
    kept_by_second = {str(r["LocalCol"])[:19]: r for r in kept.values()}

    groups: Dict[str, list] = {}
    for r in rows:
        groups.setdefault(str(r["_k"]), []).append(r)

    out: List[dict] = []
    for second, members in sorted(groups.items()):
        if len(members) < 2:
            continue
        keeper = kept_by_second.get(second[:19])
        differing = []
        for tag in wanted:
            values = [m[tag] for m in members]
            if any(_differs(values[0], v) for v in values[1:]):
                differing.append({
                    "tag": tag,
                    "values": [
                        {"recorded_at": str(m["LocalCol"]), "msec": m["MSecCol"], "value": m[tag]}
                        for m in members
                    ],
                    "retained": (keeper[tag] if keeper is not None else None),
                })
        if differing:
            out.append({
                "timestamp":    second,
                "record_count": len(members),
                "retained_at":  str(keeper["LocalCol"]) if keeper is not None else None,
                "tags":         differing,
            })
    return out


def combine(per_equipment: List[dict]) -> dict:
    """Roll per-equipment statistics into one summary for a whole export."""
    src = sum(s["source_records"] for s in per_equipment)
    uniq = sum(s["unique_records"] for s in per_equipment)
    return {
        "equipment_count":         len(per_equipment),
        "source_records":          src,
        "unique_records":          uniq,
        "duplicate_records":       sum(s["duplicate_records"] for s in per_equipment),
        "exact_duplicate_records": sum(s["exact_duplicate_records"] for s in per_equipment),
        "conflicting_groups":      sum(s["conflicting_groups"] for s in per_equipment),
        "duplicate_pct":           round(100.0 * (src - uniq) / src, 4) if src else 0.0,
        "deduplication":           "(equipment, tag, second) — app/services/dedup.py",
        "historian_access":        "read-only",
    }
