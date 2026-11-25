"""A plain CSV copy of every permit, kept in git: data/permits.csv.

Why it exists:

* It is how data gets from the nightly GitHub Actions run to the PostgreSQL
  database on your PC. Actions commits the file; your PC pulls it and loads it.
* It is the durable record. The SQLite database on GitHub lives in a cache
  that GitHub can throw away; if that happens, the next run rebuilds the
  database from this file instead of losing history.
* It is readable and diffable: each night's commit shows exactly which
  permits were added or changed.

Rows are sorted by county and permit number so that a night with no changes
produces an identical file (and no commit).
"""

from __future__ import annotations

import csv
import os

from . import db

COLUMNS = ("county", "permit_no") + db.PERMIT_FIELDS + ("first_seen_at", "updated_at")


def write(conn, path):
    """Write every permit to ``path``. Returns the row count."""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    rows = conn.execute(
        f"SELECT {', '.join(COLUMNS)} FROM permits ORDER BY county, permit_no"
    ).fetchall()
    tmp = path + ".tmp"
    with open(tmp, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(COLUMNS)
        for row in rows:
            writer.writerow(["" if value is None else value for value in row])
    os.replace(tmp, path)
    return len(rows)


def read(path):
    """Yield one dict per permit. Blank cells come back as None."""
    with open(path, newline="", encoding="utf-8") as handle:
        for record in csv.DictReader(handle):
            yield {key: (value if value != "" else None)
                   for key, value in record.items()}


def restore(conn, path):
    """Fill an EMPTY SQLite permits table from the snapshot.

    Refuses to touch a table that already has rows, so it can never overwrite
    newer data. Keeps the original first_seen_at / updated_at times.
    Returns the number of rows restored.
    """
    existing = conn.execute("SELECT COUNT(*) FROM permits").fetchone()[0]
    if existing:
        return 0
    count = 0
    for record in read(path):
        values = [record.get(column) for column in COLUMNS]
        conn.execute(
            f"INSERT INTO permits ({', '.join(COLUMNS)})"
            f" VALUES ({', '.join('?' for _ in COLUMNS)})",
            values,
        )
        count += 1
    conn.commit()
    return count
