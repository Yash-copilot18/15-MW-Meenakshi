# app/repositories/reports_repository.py

from sqlalchemy.orm import Session
from sqlalchemy import text
from typing import List, Dict, Optional
from fastapi import HTTPException
from datetime import timedelta
import logging
import time
import re

from app.services import schema_cache, intervals, dedup

logger = logging.getLogger(__name__)

# Bucket width per interval (minutes) — used to window the aggregation to just
# the requested page's time span. None => irregular/large bucket (no windowing).
_INTERVAL_STEP_MIN = {
    "1min": 1, "5min": 5, "15min": 15, "30min": 30, "hourly": 60, "daily": 1440,
}


# ── Equipment registry ────────────────────────────────────────────────────────
# Built from this database's own schema at startup rather than written out here,
# because the plant has 89 historian tables and 60 of them are combiner boxes.
# `app/site.py` holds the grouping rules and the unit/label inference; this stays
# empty until `init_registry` runs, which `main.py` does on the startup event
# right after the schema cache is loaded.
#
# Shape, unchanged from the other sites so the report layer is the same code:
#     {equipment_type: {"tables": [...], "time_col": "LocalCol",
#                       "tags": {TAG: {"unit": ..., "label": ...}}}}

EQUIPMENT_REGISTRY: Dict[str, dict] = {}


def init_registry(db: Session) -> int:
    """Fill EQUIPMENT_REGISTRY from the live schema. Returns the type count."""
    from app import site
    EQUIPMENT_REGISTRY.clear()
    EQUIPMENT_REGISTRY.update(site.build_registry(schema_cache.all_tables(db)))
    logger.info(
        "Equipment registry: %s",
        ", ".join(f"{k} x{len(v['tables'])}" for k, v in sorted(EQUIPMENT_REGISTRY.items())),
    )
    return len(EQUIPMENT_REGISTRY)



# Report types kept in the registry for INTERNAL routing/data access but never offered
# as a selectable type in the Reports Equipment-Type dropdown. The isolation sections
# are surfaced only through the merged "Tracker" type; the MBOX status report is retired.
HIDDEN_EQUIPMENT_TYPES = frozenset({"T1 Isolation", "T2 Isolation", "Tracker MBOX Status"})


# ── Validation helpers ────────────────────────────────────────────────────────

def _safe_name(name: str) -> bool:
    """Allow only alphanumeric and underscore — prevents SQL injection."""
    return bool(re.match(r'^[A-Za-z0-9_]+$', name))


def _build_interval_expr(interval: str) -> str:
    mapping = {
        "1min":    "DATEADD(MINUTE, DATEDIFF(MINUTE,  0, LocalCol),     0)",
        "5min":    "DATEADD(MINUTE, DATEDIFF(MINUTE,  0, LocalCol)/5*5,   0)",
        "15min":   "DATEADD(MINUTE, DATEDIFF(MINUTE,  0, LocalCol)/15*15, 0)",
        "30min":   "DATEADD(MINUTE, DATEDIFF(MINUTE,  0, LocalCol)/30*30, 0)",
        "hourly":  "DATEADD(HOUR,   DATEDIFF(HOUR,    0, LocalCol),     0)",
        "daily":   "DATEADD(DAY,    DATEDIFF(DAY,     0, LocalCol),     0)",
        "monthly": "DATEADD(MONTH,  DATEDIFF(MONTH,   0, LocalCol),     0)",
    }
    return mapping.get(interval, "LocalCol")


def _build_agg_expr(col: str, fn: str, data_type: str = "float") -> str:
    """Build aggregation SQL — text columns use MIN/MAX, numeric use AVG/SUM."""
    text_types = {"nvarchar", "varchar", "char", "nchar", "text", "ntext"}

    if data_type.lower() in text_types:
        # Text columns — only MIN or MAX make sense
        return f"MIN([{col}])"
    else:
        fn_map = {
            "avg": f"AVG(CAST([{col}] AS FLOAT))",
            "min": f"MIN(CAST([{col}] AS FLOAT))",
            "max": f"MAX(CAST([{col}] AS FLOAT))",
            "sum": f"SUM(CAST([{col}] AS FLOAT))",
        }
        return fn_map.get(fn, f"AVG(CAST([{col}] AS FLOAT))")


# ── Repository class ──────────────────────────────────────────────────────────

class ReportsRepository:

    @staticmethod
    def get_equipment_types(db: Session) -> List[Dict]:
        # `equipment_count` lets the UI decide whether equipment selection is
        # meaningful. Single-table report types (Temperature Report, Alarms,
        # Tracker, WMS, PPC …) map to exactly one fixed data source, so the
        # frontend hides the Equipment Identifier picker and auto-selects it.
        return [
            {
                "equipment_type": eq_type,
                "table_name":     config["tables"][0],
                "equipment_count": len(config["tables"]),
            }
            for eq_type, config in EQUIPMENT_REGISTRY.items()
            if eq_type not in HIDDEN_EQUIPMENT_TYPES
        ]

    @staticmethod
    def get_equipment_list(db: Session, equipment_type: str) -> List[Dict]:
        config = EQUIPMENT_REGISTRY.get(equipment_type)
        if not config:
            raise HTTPException(400, detail=f"Unknown type: {equipment_type}")

        # An MFM report covers a control room's whole metering bay - its ACDB and
        # incomer/outgoing meters with the annunciator, relay and breaker beside
        # each. So the picker offers the rooms, and each expands to its tables
        # wherever equipment is resolved (see site.expand_mfm).
        from app import site
        if site.is_grouped_type(equipment_type):
            # MFM and IDT are reported per control room, so the picker offers the
            # rooms and each expands to its own equipment (see site.expand_bay).
            #
            # Same keys every other type returns. `display_name` is what the picker
            # renders; naming it `equipment_name` left that field undefined and the
            # list fell back to the row number, so the checkboxes read "1" and "2"
            # instead of ICR1 and ICR2.
            return [{"equipment_id":    room,
                     "display_name":    room,
                     "table_name":      site.BAYS[equipment_type][room][0][1],
                     "equipment_count": len(site.BAYS[equipment_type][room])}
                    for room in site.groups_for(equipment_type)]

        def _display(table: str) -> str:
            # The merged "Tracker" type shows its devices as IS<nn> (IS01…IS24, the
            # zero-padded isolation index from T1_IS1…T1_IS12 / T2_IS13…T2_IS24); the
            # legacy T1/T2 Isolation types (internal only) still show ISO<n>. The
            # underlying tables are NEVER renamed — equipment_id stays the real table
            # name, so selection / tags / preview / export / report generation route on
            # the actual T{g}_IS{n} tables; only this label changes.
            m = re.match(r"T\d+_IS0*(\d+)", table, re.IGNORECASE)
            if equipment_type == "Tracker" and m:
                return f"IS{int(m.group(1)):02d}"
            if equipment_type in ("T1 Isolation", "T2 Isolation") and m:
                return f"ISO{m.group(1)}"
            return table.replace("_", " ")

        return [
            {
                "equipment_id": table,
                "display_name": _display(table),
                "table_name":   table,
            }
            for table in config["tables"]
            if _safe_name(table)
        ]
 
    @staticmethod
    def get_tags(
        db: Session,
        equipment_type: str,
        equipment_id: Optional[str] = None
    ) -> List[Dict]:
        """Return tags — from registry first, auto-discover if registry empty."""
        config = EQUIPMENT_REGISTRY.get(equipment_type)
        if not config:
            raise HTTPException(400, detail=f"Unknown type: {equipment_type}")

        from app import site
        if site.is_group(equipment_type, equipment_id):
            # The room's union, so "all available columns" means every measurement
            # it reports across its equipment.
            return ReportsRepository.get_tag_availability(
                db, equipment_type, site.expand_bay(equipment_type, [equipment_id]))["tags"]

        table     = equipment_id or config["tables"][0]
        reg_tags  = config.get("tags", {})

        # Columns come from the in-memory schema cache (no per-request query).
        # `get_data_columns` already drops the system/metadata columns
        # (LocalCol, MSecCol, LocalCol, UserCol, ReasonCol) and preserves SQL order.
        db_cols = schema_cache.get_data_columns(db, table)

        # Return EVERY telemetry column in SQL order — never a curated subset.
        # Registry metadata (friendly label + unit) is applied where the column is
        # known; unknown columns fall back to a derived label. This guarantees no
        # column is dropped while keeping curated units/labels.
        tags = []
        for col, dtype in db_cols.items():
            if not _safe_name(col):
                continue
            meta = reg_tags.get(col)
            tags.append({
                "tag":         meta["label"] if meta else col.replace("_", " ").title(),
                "unit":        meta["unit"] if meta else "",
                "column_name": col,
                "data_type":   dtype,
            })

        return tags

    @staticmethod
    def get_tag_availability(
        db: Session,
        equipment_type: str,
        equipment_ids: List[str],
    ) -> Dict:
        """
        Tag availability across a set of equipment (uses the schema cache).

        Returns every tag that exists in at least one selected equipment,
        annotated with how many of them expose it, so the UI can offer common
        tags and clearly flag partially-available ones. No DB round trips when
        the cache is warm.
        """
        config = EQUIPMENT_REGISTRY.get(equipment_type)
        if not config:
            raise HTTPException(400, detail=f"Unknown type: {equipment_type}")

        reg_tags = config.get("tags", {})
        from app import site
        equipment_ids = site.expand_bay(equipment_type, equipment_ids or [])
        ids = [e for e in (equipment_ids or []) if e and _safe_name(e.replace(".", "_"))]
        if not ids:
            ids = [config["tables"][0]]
        total = len(ids)

        # One cache lookup per equipment (O(1) when warm).
        per_eq_cols = {eid: schema_cache.get_data_columns(db, eid) for eid in ids}

        # Ordered union of EVERY telemetry column across the selected equipment,
        # preserving SQL order (first equipment first, extras appended). Registry
        # metadata (label + unit) is applied where the column is known; unknown
        # columns fall back to a derived label. No column is ever filtered out.
        seen = {}
        for eid in ids:
            for col, dtype in per_eq_cols[eid].items():
                if _safe_name(col):
                    seen.setdefault(col, dtype)

        tags = []
        for col, dtype in seen.items():
            cnt = sum(1 for eid in ids if col in per_eq_cols[eid])
            meta = reg_tags.get(col)
            tags.append({
                "tag": meta["label"] if meta else col.replace("_", " ").title(),
                "unit": meta["unit"] if meta else "",
                "column_name": col, "data_type": dtype,
                "available_in": cnt, "total": total, "available": cnt == total,
            })

        logger.info(
            "Tag availability | type=%s | equipment=%d | tags=%d | partial=%d",
            equipment_type, total, len(tags),
            sum(1 for t in tags if not t["available"]),
        )
        return {"total_equipment": total, "tags": tags}

    @staticmethod
    def data_window(db: Session, table: str):
        """
        The first and last timestamp actually stored for a device, as
        (min, max) - (None, None) when the table is empty.

        Used for diagnostics: when a report comes back with no rows, the log and the
        error can say which range WAS requested and which range the device actually
        holds, instead of just "No Data Available". Cheap (MIN/MAX over an indexed
        column) and read-only. The table name is whitelisted exactly as every other
        query here does; no value is interpolated.
        """
        if not _safe_name(table):
            raise HTTPException(400, detail=f"Invalid table: {table!r}")
        row = db.execute(text(f"SELECT MIN(LocalCol), MAX(LocalCol) FROM [{table}]")).first()
        return (row[0], row[1]) if row else (None, None)

    @staticmethod
    def count_report_rows(
        db: Session, table: str, from_datetime: str, to_datetime: str, interval: str
    ) -> int:
        """
        Fast row/bucket count for a device over a range — the number of rows
        `get_report_data` would return across all pages. Groups on the interval
        KEY only (no per-column aggregation), so it is cheap (~tens of ms) and is
        used by the merged pager to size the virtual scrollbar. Never SELECT *.
        """
        if not _safe_name(table):
            raise HTTPException(400, detail=f"Invalid table: {table!r}")
        params = {"from_dt": from_datetime, "to_dt": to_datetime}
        col_types = schema_cache.get_columns(db, table) or {}
        rng = "LocalCol BETWEEN :from_dt AND :to_dt"
        if intervals.is_instant(interval):
            # Counts the records the instant page will actually return, which is
            # one per (device, tag, second) - not the raw row count, which on a
            # retransmitted day reported 2,880 records for 1,440 minutes.
            src = dedup.count_source(table, col_types, where=rng)
            sql = f"SELECT COUNT(*) FROM {src} WHERE {rng}"
        else:
            grp = _build_interval_expr(interval)
            sql = (f"SELECT COUNT(*) FROM (SELECT {grp} AS ts FROM [{table}] "
                   f"WHERE {rng} GROUP BY {grp}) x")
        return int(db.execute(text(sql), params).scalar() or 0)

    @staticmethod
    def get_report_data(
        db:             Session,
        equipment_type: str,
        equipment_id:   str,
        tags:           List[str],
        from_datetime:  str,
        to_datetime:    str,
        interval:       str,
        agg_function:   str,
        page:           int,
        page_size:      int,
        compute_total:  bool = True,
        row_offset:     Optional[int] = None,
    ) -> Dict:
        """Execute report query against SQL Server and return paginated results.

        `row_offset`, when given, is the absolute row offset to read (used by the
        merged multi-equipment pager to fetch an arbitrary slice of one device);
        otherwise the offset is derived from `page`/`page_size`.
        """

        # Validate all inputs
        if not equipment_id or not _safe_name(equipment_id.replace(".", "_")):
            logger.warning(
                "Rejected /data: invalid equipment_id=%r (type=%r, tags=%s)",
                equipment_id, equipment_type, tags,
            )
            raise HTTPException(400, detail=f"Invalid equipment_id: {equipment_id!r}")

        table = equipment_id

        # Column schema comes from the in-memory cache (no per-request
        # INFORMATION_SCHEMA round trip). col_types is reused below for the
        # aggregated path, avoiding a second schema lookup.
        col_types  = schema_cache.get_columns(db, table)
        if not col_types:
            raise HTTPException(404, detail=f"Table '{table}' not found")
        valid_cols = set(col_types)

        # Partition requested tags into usable vs. skipped. A tag is skipped when
        # it is unsafe (SQL-injection guard) or does not exist in THIS table.
        # Missing columns are expected when the same tag set is applied across
        # multiple equipment whose schemas differ (e.g. per-device _ID suffixes) —
        # we skip the missing ones and still return every available column rather
        # than failing the whole report.
        from app import site
        # An excluded column is dropped here too, not only from the tag list: a
        # report saved or scheduled before the exclusion still names it, and
        # that must not put the column back into the output.
        valid_tags   = [t for t in tags
                        if _safe_name(t) and t in valid_cols and not site.is_excluded(t)]
        skipped_tags = [t for t in tags if t not in valid_tags]

        warning = (
            f"Skipped {len(skipped_tags)} unavailable tag(s): {', '.join(skipped_tags)}"
            if skipped_tags else None
        )

        logger.info(
            "Report data | equipment=%s | requested=%d %s | valid=%d %s | skipped=%d %s",
            table, len(tags), tags, len(valid_tags), valid_tags,
            len(skipped_tags), skipped_tags,
        )

        # No usable tags at all → return an empty but successful result carrying
        # the warning, instead of a 400 that would break multi-equipment loads.
        if not valid_tags:
            logger.warning(
                "Report data | equipment=%s produced NO valid tags (all skipped: %s)",
                table, skipped_tags,
            )
            return {
                "equipment_type": equipment_type,
                "equipment_id":   equipment_id,
                "table_name":     table,
                "from_datetime":  from_datetime,
                "to_datetime":    to_datetime,
                "interval":       interval,
                "agg_function":   agg_function,
                "total_records":  0,
                "page":           page,
                "page_size":      page_size,
                "columns":        ["timestamp"],
                "rows":           [],
                "skipped_tags":   skipped_tags,
                "warning":        warning,
            }

        # From here on, operate only on the validated tag set.
        tags = valid_tags

        base_params = {"from_dt": from_datetime, "to_dt": to_datetime}
        offset = row_offset if row_offset is not None else (page - 1) * page_size
        page_params = {
            **base_params,
            "offset": offset,
            "limit":  page_size,
        }

        t_query0 = time.perf_counter()

        rng = "LocalCol BETWEEN :from_dt AND :to_dt"

        if intervals.is_instant(interval):  # instant SCADA data, no aggregation
            # Raw rows: only this page's rows are read (index seek on LocalCol),
            # and only the selected columns are projected.
            #
            # Instant means "every measurement the plant recorded", not "every row
            # the historian wrote". A retransmitted poll is the same measurement
            # arriving twice, and at the second precision this page displays the
            # two rows are indistinguishable, so one is kept - see services/dedup.
            col_select = ", ".join([f"[{t}]" for t in tags])
            src = dedup.source(table, tags, col_types, where=rng)
            total = (db.execute(text(f"""
                SELECT COUNT(*) FROM {dedup.count_source(table, col_types, where=rng)}
                WHERE {rng}
            """), base_params).scalar() or 0) if compute_total else 0
            rows = db.execute(text(f"""
                SELECT LocalCol AS TimeCol, {col_select}
                FROM {src}
                WHERE {rng}
                ORDER BY {dedup.order_by()}
                OFFSET :offset ROWS FETCH NEXT :limit ROWS ONLY
            """), page_params).fetchall()
        else:
            grp        = _build_interval_expr(interval)
            text_types = {"nvarchar","varchar","char","nchar","text","ntext"}

            # Total bucket count (cheap — groups on the key only, no per-column work).
            # Skipped for batch previews that don't paginate per equipment.
            total = (db.execute(text(f"""
                SELECT COUNT(*) FROM (
                    SELECT {grp} AS ts FROM [{table}]
                    WHERE LocalCol BETWEEN :from_dt AND :to_dt
                    GROUP BY {grp}
                ) x
            """), base_params).scalar() or 0) if compute_total else 0

            # Step 1 — fetch ONLY this page's bucket keys (no 744-column aggregation).
            bucket_rows = db.execute(text(f"""
                SELECT {grp} AS ts FROM [{table}]
                WHERE LocalCol BETWEEN :from_dt AND :to_dt
                GROUP BY {grp} ORDER BY {grp}
                OFFSET :offset ROWS FETCH NEXT :limit ROWS ONLY
            """), page_params).fetchall()

            if not bucket_rows:
                rows = []
            else:
                # Step 2 — aggregate ONLY the raw rows inside this page's narrow time
                # window. This is the key optimisation: the expensive per-column
                # aggregation now scans ~page_size buckets instead of the entire
                # range (root cause of the 30s timeout for 700+ tags).
                bucket_ts = [b[0] for b in bucket_rows]
                step_min  = _INTERVAL_STEP_MIN.get(interval)
                if step_min is not None:
                    win_clause = "LocalCol >= :w_start AND LocalCol < :w_end"
                    win_params = {
                        "w_start": bucket_ts[0],
                        "w_end":   bucket_ts[-1] + timedelta(minutes=step_min),
                    }
                else:
                    # monthly / irregular: few buckets, windowing unnecessary.
                    win_clause, win_params = "LocalCol BETWEEN :from_dt AND :to_dt", base_params

                agg_parts = []
                for t in tags:
                    if col_types.get(t, "float") in text_types:
                        agg_parts.append(f"MIN([{t}]) AS [{t}]")
                    else:
                        fn = {
                            "avg": f"AVG(CAST([{t}] AS FLOAT))",
                            "min": f"MIN(CAST([{t}] AS FLOAT))",
                            "max": f"MAX(CAST([{t}] AS FLOAT))",
                            "sum": f"SUM(CAST([{t}] AS FLOAT))",
                        }.get(agg_function, f"AVG(CAST([{t}] AS FLOAT))")
                        agg_parts.append(f"{fn} AS [{t}]")

                # EVERY aggregation reads the deduplicated source.
                #
                # This used to apply to SUM alone, on the reasoning that SUM is the
                # one aggregation a retransmitted poll corrupts while "AVG/MIN/MAX
                # cannot double-count". That is true of MIN and MAX - a repeated
                # value cannot move either - but false of AVG, which is pulled
                # toward whichever reading is duplicated.
                #
                # Measured on ICR1_INVERTER1, AC_POWER, 14/11/2026 06:45-07:00,
                # which holds the plant-wide retransmission at 06:53: fifteen rows
                # physically, fourteen measurements. The duplicate is a blank
                # reconnect snapshot reading 0, so averaging all fifteen gave
                # 3,642.73 kW against the true 3,902.93 - the 15-minute block
                # understated by 6.7%. Every averaged report carried that error.
                #
                # The cost is small because `where` is pushed inside the derived
                # table and the window here is already one page wide, so the
                # ROW_NUMBER ranks a page of rows rather than the archive.
                agg_src = dedup.source(table, tags, col_types, where=win_clause)
                rows = db.execute(text(f"""
                    SELECT {grp} AS TimeCol, {', '.join(agg_parts)}
                    FROM {agg_src}
                    WHERE {win_clause}
                    GROUP BY {grp}
                    ORDER BY {grp}
                """), win_params).fetchall()

        query_ms = (time.perf_counter() - t_query0) * 1000

        t_ser0 = time.perf_counter()
        result_rows = []
        for row in rows:
            d = {
                "timestamp": (
                    row[0].isoformat()
                    if row[0] and hasattr(row[0], "isoformat")
                    else str(row[0] or "")
                )
            }
            for i, tag in enumerate(tags):
                val = row[i + 1]
                if val is None:
                    d[tag] = None
                elif isinstance(val, float):
                    d[tag] = round(val, 4)
                elif isinstance(val, int):
                    d[tag] = val
                else:
                    d[tag] = str(val)
            result_rows.append(d)

        serialize_ms = (time.perf_counter() - t_ser0) * 1000
        logger.info(
            "Report timings | equipment=%s | tags=%d | rows=%d | total_buckets=%d | "
            "query=%.0fms | serialize=%.0fms",
            table, len(tags), len(result_rows), total, query_ms, serialize_ms,
        )

        return {
            "equipment_type": equipment_type,
            "equipment_id":   equipment_id,
            "table_name":     table,
            "from_datetime":  from_datetime,
            "to_datetime":    to_datetime,
            "interval":       interval,
            "agg_function":   agg_function,
            "total_records":  total,
            "page":           page,
            "page_size":      page_size,
            "columns":        ["timestamp"] + tags,
            "rows":           result_rows,
            "skipped_tags":   skipped_tags,
            "warning":        warning,
        }