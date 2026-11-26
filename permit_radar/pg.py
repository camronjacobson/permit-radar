"""Load the permit snapshot into PostgreSQL.

    python -m permit_radar load-postgres

Steps, in order:

1. Create the tables and view from sql/schema.sql (does nothing if they exist).
2. Write the reference data: counties, categories, and the type -> category map.
3. Read data/permits.csv, convert each text value to its proper type (dates,
   numbers, timestamps), and "upsert" it: insert new permits, update permits
   that changed, leave identical ones alone.

All of step 3 happens in one transaction, so a failure halfway leaves the
database exactly as it was.

Needs the psycopg package (in requirements.txt). The scraper itself does not,
which keeps the nightly GitHub job dependency-free.
"""

from __future__ import annotations

import datetime as _dt
import os
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from . import categories, snapshot

DEFAULT_DSN = "postgresql://postgres@localhost:5432/permit_radar"
SCHEMA_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                           "sql", "schema.sql")

# Timestamps written before Nov 24, 2026 carry no time zone; they were all
# recorded on the project PC, which runs on Pacific time. (Looked up when
# first needed: on Windows the time-zone data comes from the tzdata package.)
_LEGACY_TZ_NAME = "America/Los_Angeles"

# Postgres column -> snapshot column, where the names differ.
_RENAMED = {"county_id": "county", "lot_acres": "lot_sq_ft"}

PG_COLUMNS = (
    "county_id", "permit_no", "permit_type", "permit_subtype", "status",
    "applied_date", "approved_date", "issued_date", "finaled_date",
    "expiration_date", "description", "notes",
    "site_address", "site_city", "site_state", "site_zip", "site_apn",
    "subdivision", "tract", "block", "lot", "section_twp_rng",
    "lot_acres", "total_sq_ft", "valuation", "contractor_name",
    "contractor_address", "cslb_license", "contractor_phone", "license_status",
    "license_classes", "license_expires", "license_match", "data_level", "source_url", "first_seen_at", "updated_at",
)
_DATE_COLUMNS = {"applied_date", "approved_date", "issued_date",
                 "finaled_date", "expiration_date", "license_expires"}
_NUMBER_COLUMNS = {"lot_acres", "total_sq_ft", "valuation"}
_TIME_COLUMNS = {"first_seen_at", "updated_at"}


def _connect(dsn):
    try:
        import psycopg
    except ImportError:
        raise SystemExit(
            "load-postgres needs the psycopg package. Run it with the project's\n"
            "virtual environment:  .venv\\Scripts\\python -m permit_radar load-postgres\n"
            "(set it up with:  python -m venv .venv  then\n"
            " .venv\\Scripts\\python -m pip install -r requirements.txt)"
        )
    return psycopg.connect(dsn)


# -- converting text to proper types ----------------------------------------

def to_date(text):
    return _dt.date.fromisoformat(text) if text else None


def to_number(text):
    if not text:
        return None
    try:
        return Decimal(text)
    except InvalidOperation:
        return None          # e.g. a stray "N/A"; better NULL than a crash


def to_timestamp(text):
    """ISO text -> timezone-aware datetime. No zone given means Pacific."""
    if not text:
        return None
    value = _dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    if value.tzinfo is None:
        value = value.replace(tzinfo=ZoneInfo(_LEGACY_TZ_NAME))
    return value


def convert(record):
    """One snapshot row (all text) -> a tuple in PG_COLUMNS order."""
    out = []
    for column in PG_COLUMNS:
        text = record.get(_RENAMED.get(column, column))
        if column in _DATE_COLUMNS:
            out.append(to_date(text))
        elif column in _NUMBER_COLUMNS:
            out.append(to_number(text))
        elif column in _TIME_COLUMNS:
            out.append(to_timestamp(text))
        elif column == "data_level":
            # Rows from before the data_level column existed had full detail.
            out.append(text or "detail")
        else:
            out.append(text)
    return tuple(out)


# -- the load ---------------------------------------------------------------

def _upsert_sql():
    cols = ", ".join(PG_COLUMNS)
    marks = ", ".join(["%s"] * len(PG_COLUMNS))
    updatable = [c for c in PG_COLUMNS if c not in ("county_id", "permit_no", "first_seen_at")]
    sets = ", ".join(f"{c} = EXCLUDED.{c}" for c in updatable)
    # Only rewrite a row when something actually differs, so loaded_at shows
    # when a permit last really changed, and re-running the load is cheap.
    # "xmax = 0" is a standard Postgres idiom: it is true for a row that was
    # just inserted and false for one that was updated, which is how we count.
    changed = " OR ".join(f"permits.{c} IS DISTINCT FROM EXCLUDED.{c}" for c in updatable)
    return (
        f"INSERT INTO permits ({cols}) VALUES ({marks}) "
        f"ON CONFLICT (county_id, permit_no) DO UPDATE SET {sets}, loaded_at = now() "
        f"WHERE {changed} "
        f"RETURNING (xmax = 0) AS inserted"
    )


def load(snapshot_path, dsn=None, log=print):
    """Load the snapshot into Postgres. Returns (inserted, updated, unchanged)."""
    dsn = dsn or os.environ.get("DATABASE_URL") or DEFAULT_DSN
    with _connect(dsn) as conn:
        with open(SCHEMA_PATH, encoding="utf-8") as handle:
            conn.execute(handle.read())
        _load_reference_data(conn)

        inserted = updated = total = 0
        sql = _upsert_sql()
        with conn.cursor() as cur:
            for record in snapshot.read(snapshot_path):
                total += 1
                cur.execute(sql, convert(record))
                result = cur.fetchone()
                if result is None:
                    continue                    # identical row: nothing written
                if result[0]:
                    inserted += 1
                else:
                    updated += 1

        unmapped = conn.execute(
            "SELECT DISTINCT p.county_id, p.permit_type FROM permits p"
            " LEFT JOIN permit_type_map m USING (county_id, permit_type)"
            " WHERE m.category IS NULL ORDER BY 1, 2"
        ).fetchall()
        conn.commit()

    for county, ptype in unmapped:
        log(f"  WARNING: {county} type {ptype!r} has no category; "
            f"add it to permit_radar/categories.py")
    return inserted, updated, total - inserted - updated


def _load_reference_data(conn):
    for county_id, info in categories.COUNTIES.items():
        conn.execute(
            "INSERT INTO counties (county_id, county_name, state, portal_url,"
            " portal_software, publishes_valuation, publishes_contractor)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s)"
            " ON CONFLICT (county_id) DO UPDATE SET county_name = EXCLUDED.county_name,"
            " state = EXCLUDED.state, portal_url = EXCLUDED.portal_url,"
            " portal_software = EXCLUDED.portal_software,"
            " publishes_valuation = EXCLUDED.publishes_valuation,"
            " publishes_contractor = EXCLUDED.publishes_contractor",
            (county_id, info["county_name"], info["state"], info["portal_url"],
             info["portal_software"], info["publishes_valuation"],
             info["publishes_contractor"]),
        )
    for name, description in categories.CATEGORIES.items():
        conn.execute(
            "INSERT INTO permit_categories (category, description) VALUES (%s, %s)"
            " ON CONFLICT (category) DO UPDATE SET description = EXCLUDED.description",
            (name, description),
        )
    for county_id, types in categories.TYPE_MAP.items():
        for ptype, (category, sector) in types.items():
            conn.execute(
                "INSERT INTO permit_type_map (county_id, permit_type, category, sector)"
                " VALUES (%s, %s, %s, %s) ON CONFLICT (county_id, permit_type)"
                " DO UPDATE SET category = EXCLUDED.category, sector = EXCLUDED.sector",
                (county_id, ptype, category, sector),
            )
