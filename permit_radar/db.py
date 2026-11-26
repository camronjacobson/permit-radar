"""SQLite storage: raw documents plus a normalised, multi-county permit table.

Two layers on purpose. ``raw_documents`` keeps every page and API response
exactly as fetched, so a parser bug is repairable months later without going
back to the county. ``permits`` holds the normalised rows that the CSV export
reads from.

Dedupe key is (county, permit_no). Re-fetching a permit updates the row and
bumps ``updated_at`` rather than inserting a duplicate, so a permit that moves
from ISSUED to FINALED is corrected in place.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import sqlite3
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS raw_documents (
    id            INTEGER PRIMARY KEY,
    county        TEXT    NOT NULL,
    kind          TEXT    NOT NULL,      -- 'issued_index' | 'permit_detail' | 'permit_print' | ...
    url           TEXT    NOT NULL,
    request_body  TEXT,
    sha256        TEXT    NOT NULL,      -- hash of the *uncompressed* content
    fetched_at    TEXT    NOT NULL,
    -- gzipped UTF-8. An eTRAKiT detail page is ~105 KB of mostly VIEWSTATE and
    -- Telerik markup and compresses about 10:1, which is the difference
    -- between a 9 MB and an 82 MB database for a single 30-day pull.
    content       BLOB    NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_raw_county_kind ON raw_documents (county, kind);
CREATE UNIQUE INDEX IF NOT EXISTS ux_raw_sha ON raw_documents (county, sha256);

CREATE TABLE IF NOT EXISTS permits (
    id                INTEGER PRIMARY KEY,
    county            TEXT NOT NULL,
    permit_no         TEXT NOT NULL,

    permit_type       TEXT,
    permit_subtype    TEXT,
    status            TEXT,

    applied_date      TEXT,              -- ISO-8601 date, or NULL
    approved_date     TEXT,
    issued_date       TEXT,
    finaled_date      TEXT,
    expiration_date   TEXT,

    description       TEXT,
    notes             TEXT,              -- staff log; often the richest scope detail

    site_address      TEXT,
    site_city         TEXT,
    site_state        TEXT,
    site_zip          TEXT,
    site_apn          TEXT,
    subdivision       TEXT,
    tract             TEXT,
    block             TEXT,
    lot               TEXT,
    section_twp_rng   TEXT,
    lot_sq_ft         TEXT,
    total_sq_ft       TEXT,

    -- Job value and contractor. El Dorado shows them only on its public
    -- printable permit (since Nov 2026); see README, "The printable permit".
    valuation         REAL,
    contractor_name   TEXT,
    contractor_address TEXT,             -- business mailing address, one line
    -- State contractor license (California: CSLB), matched by
    -- match-licenses from contractor name and address. See README.
    cslb_license      TEXT,              -- license number
    contractor_phone  TEXT,              -- business phone on the license
    license_status    TEXT,              -- e.g. CLEAR, Work Comp Susp
    license_classes   TEXT,              -- e.g. "B, C-10"
    license_expires   TEXT,              -- ISO date
    license_match     TEXT,              -- how it was matched: name+zip, name, ...

    source_url        TEXT,
    -- How complete the row is: 'detail' = read from the permit's own page;
    -- 'print' = read from the public printable permit (job value and
    -- contractor, but no status or staff notes); 'index' = only what the
    -- public issued-permits list gives (number, type, issue date, address,
    -- APN). See README, "Detail pages".
    data_level        TEXT,
    first_seen_at     TEXT NOT NULL,
    updated_at        TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_permit ON permits (county, permit_no);
CREATE INDEX IF NOT EXISTS ix_permit_issued ON permits (county, issued_date);
CREATE INDEX IF NOT EXISTS ix_permit_type   ON permits (county, permit_type);

CREATE TABLE IF NOT EXISTS permit_types (
    county        TEXT NOT NULL,
    permit_type   TEXT NOT NULL,
    truncated     INTEGER NOT NULL DEFAULT 0,
    discovered_at TEXT NOT NULL,
    PRIMARY KEY (county, permit_type)
);

CREATE TABLE IF NOT EXISTS fetch_runs (
    id            INTEGER PRIMARY KEY,
    county        TEXT NOT NULL,
    started_at    TEXT NOT NULL,
    finished_at   TEXT,
    window_start  TEXT,
    window_end    TEXT,
    found         INTEGER DEFAULT 0,
    inserted      INTEGER DEFAULT 0,
    updated       INTEGER DEFAULT 0,
    status        TEXT,
    detail        TEXT
);
"""

# Columns the upsert manages, in a fixed order.
PERMIT_FIELDS = (
    "permit_type", "permit_subtype", "status",
    "applied_date", "approved_date", "issued_date", "finaled_date",
    "expiration_date", "description", "notes",
    "site_address", "site_city", "site_state", "site_zip", "site_apn",
    "subdivision", "tract", "block", "lot", "section_twp_rng",
    "lot_sq_ft", "total_sq_ft",
    "valuation", "contractor_name", "contractor_address", "cslb_license",
    "contractor_phone", "license_status", "license_classes", "license_expires",
    "license_match", "source_url", "data_level",
)

# Columns the license matcher fills in (see match-licenses in cli.py).
LICENSE_FIELDS = ("cslb_license", "contractor_phone", "license_status",
                  "license_classes", "license_expires", "license_match")

# How complete a row is, least to most. A refetch can move a row up this
# list but never down: an index-only pass must not erase what a printable
# permit or a full detail page told us.
DATA_LEVELS = ("index", "print", "detail")


def _level_rank(level):
    return DATA_LEVELS.index(level) if level in DATA_LEVELS else -1


def _now():
    """Current time in UTC, e.g. 2026-11-24T23:15:00Z.

    UTC because the scraper runs both on a Pacific-time PC and on GitHub's
    UTC servers. (Rows written before Nov 24, 2026 have no "Z" and are
    Pacific time; load-postgres knows this.)
    """
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def connect(path):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init(path):
    conn = connect(path)
    conn.executescript(SCHEMA)
    _migrate(conn)
    conn.commit()
    return conn


def _migrate(conn):
    """Bring a database made by an older version up to the current schema.

    Adds ``data_level`` to databases created before Nov 2026. Rows that have a
    subtype were read from a detail page; the rest only came from the index.
    Adds ``contractor_address`` and the license columns (Nov 26, 2026).
    """
    columns = {row[1] for row in conn.execute("PRAGMA table_info(permits)")}
    for column in ("contractor_address", "contractor_phone", "license_status",
                   "license_classes", "license_expires", "license_match"):
        if column not in columns:
            conn.execute(f"ALTER TABLE permits ADD COLUMN {column} TEXT")
    if "data_level" not in columns:
        conn.execute("ALTER TABLE permits ADD COLUMN data_level TEXT")
        conn.execute(
            "UPDATE permits SET data_level = CASE WHEN COALESCE(permit_subtype,'') <> ''"
            " THEN 'detail' ELSE 'index' END"
        )


def store_raw(conn, county, kind, url, content, request_body=None):
    """Persist a raw response, gzipped. Returns True if newly stored.

    Deduplicated on content hash so cached refetches do not grow the table.
    """
    raw = content.encode("utf-8", "replace")
    sha = hashlib.sha256(raw).hexdigest()
    try:
        conn.execute(
            "INSERT INTO raw_documents (county, kind, url, request_body, sha256,"
            " fetched_at, content) VALUES (?,?,?,?,?,?,?)",
            (county, kind, url,
             request_body.decode("utf-8", "replace") if isinstance(request_body, bytes) else request_body,
             sha, _now(), gzip.compress(raw, 6)),
        )
        return True
    except sqlite3.IntegrityError:
        return False


def read_raw(row):
    """Decompress a raw_documents row's content back to text."""
    blob = row["content"] if isinstance(row, sqlite3.Row) else row
    if isinstance(blob, str):          # tolerate pre-compression rows
        return blob
    return gzip.decompress(blob).decode("utf-8", "replace")


def upsert_permit(conn, county, permit_no, values):
    """Insert or update one permit. Returns 'inserted' | 'updated' | 'unchanged'.

    Only non-empty incoming values overwrite existing ones, so a sparse
    re-fetch never blanks out a field we already have.
    """
    now = _now()
    row = conn.execute(
        "SELECT * FROM permits WHERE county=? AND permit_no=?", (county, permit_no)
    ).fetchone()

    if row is None:
        cols = ", ".join(PERMIT_FIELDS)
        marks = ", ".join("?" for _ in PERMIT_FIELDS)
        conn.execute(
            f"INSERT INTO permits (county, permit_no, {cols}, first_seen_at, updated_at)"
            f" VALUES (?, ?, {marks}, ?, ?)",
            (county, permit_no, *[values.get(f) for f in PERMIT_FIELDS], now, now),
        )
        return "inserted"

    changes = {}
    for field in PERMIT_FIELDS:
        new = values.get(field)
        if new in (None, ""):
            continue
        # Never downgrade: an index-only refetch must not relabel a row that
        # already has more (see DATA_LEVELS).
        if field == "data_level" and _level_rank(new) <= _level_rank(row[field]):
            continue
        if row[field] != new:
            changes[field] = new
    if not changes:
        return "unchanged"

    assignments = ", ".join(f"{k}=?" for k in changes)
    conn.execute(
        f"UPDATE permits SET {assignments}, updated_at=? WHERE county=? AND permit_no=?",
        (*changes.values(), now, county, permit_no),
    )
    return "updated"


def set_license(conn, county, permit_no, values):
    """Write the license columns for one permit, blanks included.

    Unlike upsert_permit this does overwrite with blanks: when a contractor
    no longer matches a license (or the permit's contractor changed), the
    old phone number must not stay attached to it. Returns True if changed.
    """
    row = conn.execute(
        f"SELECT {', '.join(LICENSE_FIELDS)} FROM permits WHERE county=? AND permit_no=?",
        (county, permit_no)).fetchone()
    new = tuple(values.get(f) or None for f in LICENSE_FIELDS)
    if row is None or tuple(row) == new:
        return False
    conn.execute(
        f"UPDATE permits SET {', '.join(f + '=?' for f in LICENSE_FIELDS)}, updated_at=?"
        " WHERE county=? AND permit_no=?",
        (*new, _now(), county, permit_no))
    return True


def save_types(conn, county, types):
    """Record discovered permit type names. ``types`` is an iterable of str."""
    now = _now()
    for name in types:
        conn.execute(
            "INSERT OR IGNORE INTO permit_types (county, permit_type, truncated,"
            " discovered_at) VALUES (?,?,?,?)",
            (county, name, 1 if name.endswith("...") else 0, now),
        )


def load_types(conn, county, include_truncated=False):
    sql = "SELECT permit_type FROM permit_types WHERE county=?"
    if not include_truncated:
        sql += " AND truncated=0"
    return [r[0] for r in conn.execute(sql + " ORDER BY permit_type", (county,))]


def start_run(conn, county, window_start, window_end):
    cur = conn.execute(
        "INSERT INTO fetch_runs (county, started_at, window_start, window_end,"
        " status) VALUES (?,?,?,?,'running')",
        (county, _now(), window_start, window_end),
    )
    conn.commit()
    return cur.lastrowid


def finish_run(conn, run_id, found, inserted, updated, status, detail=None):
    conn.execute(
        "UPDATE fetch_runs SET finished_at=?, found=?, inserted=?, updated=?,"
        " status=?, detail=? WHERE id=?",
        (_now(), found, inserted, updated, status,
         detail if isinstance(detail, str) or detail is None else json.dumps(detail),
         run_id),
    )
    conn.commit()
