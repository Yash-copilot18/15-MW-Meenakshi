"""Pre-flight check for a live historian.

Confirms a client database can serve the generation reports, BEFORE the
dashboard is pointed at it. Read-only: every statement is a SELECT, most with
(NOLOCK). Writes nothing, creates nothing, changes no setting.

    ./venv/Scripts/python.exe tools/preflight_live.py
"""
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import text                      # noqa: E402
from app import site                             # noqa: E402
from app.database.session import SessionLocal    # noqa: E402

OK, BAD, WARN = "  [ok]  ", "  [FAIL]", "  [warn]"
faults = []


def fail(msg):
    faults.append(msg)
    print(BAD, msg)


def main():
    db = SessionLocal()
    try:
        # 1 ── connection ----------------------------------------------------
        row = db.execute(text(
            "SELECT @@SERVERNAME AS s, DB_NAME() AS d, SUSER_SNAME() AS u"
        )).one()
        print(f"\n1. Connection")
        print(OK, f"server {row.s} / database {row.d} / as {row.u}")

        # 2 ── tables exist --------------------------------------------------
        print(f"\n2. Tables")
        present = {r[0] for r in db.execute(text(
            "SELECT TABLE_NAME FROM INFORMATION_SCHEMA.TABLES"
        ))}
        for tbl in (site.DGR_TABLE, site.PLANT_METER_TABLE):
            if tbl in present:
                print(OK, f"[{tbl}]")
            else:
                fail(f"table [{tbl}] not found - reports will return nothing")

        if site.DGR_TABLE not in present:
            return

        # 3 ── the tags the integrator reads ---------------------------------
        print(f"\n3. Generation tags in [{site.DGR_TABLE}]")
        cols = {r[0] for r in db.execute(text(
            "SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS "
            "WHERE TABLE_NAME = :t"), {"t": site.DGR_TABLE})}

        if "LocalCol" not in cols:
            fail("timestamp column [LocalCol] not found - every query keys on it")
        else:
            print(OK, "[LocalCol]")

        for inv in site.INVERTERS:
            for col in (site.DGR_TOTAL_GEN[inv], site.DGR_TODAY_GEN[inv]):
                if col in cols:
                    print(OK, f"[{col}]")
                else:
                    fail(f"column [{col}] not found")

        if site.PLANT_METER_TABLE in present:
            mcols = {r[0] for r in db.execute(text(
                "SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS "
                "WHERE TABLE_NAME = :t"), {"t": site.PLANT_METER_TABLE})}
            if "TODAY_EXPORT_ENERGY" in mcols:
                print(OK, "[TODAY_EXPORT_ENERGY] (export meter)")
            else:
                fail("column [TODAY_EXPORT_ENERGY] not found - no meter cross-check")

        if faults:
            return

        # 4 ── is it live? ---------------------------------------------------
        print(f"\n4. Freshness")
        newest, oldest, rows = db.execute(text(
            f"SELECT MAX([LocalCol]), MIN([LocalCol]), COUNT(*) "
            f"FROM [dbo].[{site.DGR_TABLE}] WITH (NOLOCK)"
        )).one()
        if newest is None:
            fail("table is empty")
            return
        age_min = db.execute(text(
            "SELECT DATEDIFF(minute, :n, GETDATE())"), {"n": newest}).scalar()
        print(OK, f"{rows:,} rows, {oldest} -> {newest}")
        if age_min is None:
            pass
        elif age_min <= 15:
            print(OK, f"newest row is {age_min} min old - the feed is live")
        elif age_min <= 24 * 60:
            print(WARN, f"newest row is {age_min // 60} h old - feed may be stalled")
        else:
            print(WARN, f"newest row is {age_min // 1440} days old - this is an "
                        f"archive, not a live feed")

        # 5 ── units, via the meter ------------------------------------------
        # Same-named tags do NOT guarantee same scaling. The code treats the
        # inverter counters as MWh and divides TODAY_EXPORT_ENERGY by 1000.
        # If either assumption is wrong at this site, the ratio below comes out
        # near 1000 or 0.001 instead of ~1.01.
        print(f"\n5. Units (inverter sum vs export meter)")
        from app.services.generation import daily_generation
        end = (newest.date() if hasattr(newest, "date") else newest) - timedelta(days=1)
        checked = 0
        for d in (end - timedelta(days=i) for i in range(10)):
            for r in daily_generation(db, d, d):
                if r.total_mwh and r.meter_mwh and r.archived:
                    ratio = r.total_mwh / r.meter_mwh
                    if 0.95 <= ratio <= 1.20:
                        print(OK, f"{d}: inverters {r.total_mwh:.1f} MWh / meter "
                                  f"{r.meter_mwh:.1f} MWh = {ratio:.3f}")
                    else:
                        fail(f"{d}: ratio {ratio:.4f} - expected ~1.01. "
                             f"A ratio near 1000 or 0.001 means this site scales "
                             f"these tags differently (kWh vs MWh)")
                    checked += 1
                    break
            if checked >= 3:
                break
        if not checked:
            print(WARN, "no day in the last 10 had both a generation figure and a "
                        "sane meter reading - units unverified")
    finally:
        db.close()


if __name__ == "__main__":
    main()
    print("\n" + "=" * 68)
    if faults:
        print(f"NOT READY - {len(faults)} fault(s) above must be resolved first.")
        sys.exit(1)
    print("READY - this database can serve the generation reports.")
