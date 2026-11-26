"""Command line entry point.

    python -m permit_radar discover-types --county el_dorado
    python -m permit_radar fetch --county el_dorado --days 30
    python -m permit_radar enrich --county el_dorado --limit 500
    python -m permit_radar match-licenses --county el_dorado
    python -m permit_radar export --preset reroof --days 7 --out leads.csv
"""

from __future__ import annotations

import argparse
import datetime as _dt
import os
import sys
import time

from . import db, export
from .cache import Cache
from .errors import BlockedError, DetailUnavailableError, PermitRadarError
from .http_client import Session
from .sources import REGISTRY, get_source

DEFAULT_DB = "permits.db"
DEFAULT_CACHE = "cache"
DEFAULT_SNAPSHOT = os.path.join("data", "permits.csv")


def _log(message):
    print(message, flush=True)


def _build(args):
    """Create the session, database connection and source adapter."""
    conn = db.init(args.database)
    cache = Cache(args.cache_dir, enabled=not args.no_cache)
    session = Session(cache=cache, rate_limit=args.rate_limit, log=_log)
    source_cls = get_source(args.county)
    return conn, cache, source_cls(session, conn, log=_log)


# -- commands ---------------------------------------------------------------

def cmd_init_db(args):
    conn = db.init(args.database)
    conn.close()
    _log(f"initialised {args.database}")
    return 0


def cmd_discover_types(args):
    conn, cache, source = _build(args)
    _log(f"discovering permit types for {source.display_name} "
         f"({args.lookback} day lookback)...")
    types = source.discover_types(lookback_days=args.lookback,
                                  step_days=args.step)
    _log(f"\n{len(types)} permit types recorded:")
    for name in types:
        _log(f"  {name}")
    _log(f"\ncache: {cache.stats()}")
    conn.close()
    return 0


def cmd_fetch(args):
    conn, cache, source = _build(args)

    if args.since:
        start = _dt.date.fromisoformat(args.since)
    else:
        start = _dt.date.today() - _dt.timedelta(days=args.days)
    end = _dt.date.fromisoformat(args.until) if args.until else _dt.date.today()

    applied = args.stage == "applied"
    _log(f"{source.display_name}: "
         f"{'big projects applied for' if applied else 'permits issued'} "
         f"{start} .. {end}")
    run_id = db.start_run(conn, source.county, start.isoformat(), end.isoformat())

    found = inserted = updated = 0
    # Detail pages give the full record but may need a login (El Dorado,
    # since Nov 2026). We try them unless told not to, and stop asking the
    # first time a login screen comes back. The applied stage never asks
    # for them: a permit that is only applied for has little on its page
    # yet, and it is fetched again once it is issued.
    want_detail = not (args.index_only or applied)
    # The printable permit (El Dorado) is public and carries job value and
    # contractor. It is worth asking for applied permits too: the county
    # often records the contractor before the permit is approved.
    want_print = source.supports_print and not (args.index_only or args.no_print)
    try:
        lister = source.list_applied if applied else source.list_issued
        records = list(lister(start, end))
        found = len(records)
        pages = [name for name, wanted in (("detail", want_detail),
                                           ("printable permit", want_print))
                 if wanted]
        doing = ("fetching " + " and ".join(pages)) if pages else "saving index fields only"
        _log(f"\n{found} permits in the {args.stage} index; {doing}...")

        for index, record in enumerate(records, 1):
            if args.limit and index > args.limit:
                _log(f"stopping at --limit {args.limit}")
                break

            detail = printed = None
            if want_detail:
                try:
                    detail = source.fetch_detail(record.permit_no)
                except DetailUnavailableError as exc:
                    want_detail = False
                    _log(f"\nNOTE: {exc}")
                    _log("No longer asking for detail pages this run. No login "
                         "is attempted.\n")
            if want_print:
                try:
                    printed = source.fetch_print(record.permit_no)
                except DetailUnavailableError as exc:
                    want_print = False
                    _log(f"\nNOTE: {exc}")
                    _log("No longer asking for printable permits this run; "
                         "the index fields are still saved.\n")

            values = merge_pages(detail, printed)
            if values is None:
                values = record.index_values(
                    source_url=source.detail_url(record.permit_no))

            # The index is the authority on APN; the detail page loads it by
            # AJAX and so never carries it in the served HTML.
            if record.apn:
                values["site_apn"] = record.apn
            if not values.get("site_address") and record.address:
                values["site_address"] = record.address
            if not values.get("issued_date") and record.issued_date:
                values["issued_date"] = record.issued_date
            if not values.get("applied_date") and record.applied_date:
                values["applied_date"] = record.applied_date
            if not values.get("permit_type") and record.permit_type:
                values["permit_type"] = record.permit_type

            outcome = db.upsert_permit(conn, source.county, record.permit_no, values)
            if outcome == "inserted":
                inserted += 1
            elif outcome == "updated":
                updated += 1

            if index % 25 == 0 or index == found:
                conn.commit()
                _log(f"  {index}/{found} ({inserted} new, {updated} updated)")

        conn.commit()
        db.finish_run(conn, run_id, found, inserted, updated, "ok",
                      "detail" if want_detail else
                      "print" if want_print else "index-only")

    except BlockedError as exc:
        conn.commit()
        db.finish_run(conn, run_id, found, inserted, updated, "blocked", str(exc))
        _log("\nBLOCKED — stopping without attempting to bypass.")
        _log(f"  {exc}")
        _log("\nFallback options:")
        _log("  1. Re-run later; the cache means completed work is not repeated.")
        _log("  2. Lower --rate-limit (e.g. --rate-limit 3) and retry.")
        _log("  3. Request the data directly from the county under the")
        _log("     California Public Records Act (BuildingResearch@edcgov.us;")
        _log("     see docs/records-request-el-dorado.md).")
        conn.close()
        return 2

    except KeyboardInterrupt:
        conn.commit()
        db.finish_run(conn, run_id, found, inserted, updated, "interrupted")
        _log("\ninterrupted; progress saved")
        conn.close()
        return 130

    _log(f"\ndone: {found} found, {inserted} new, {updated} updated")
    _log(f"cache: {cache.stats()}")
    conn.close()
    return 0


def merge_pages(detail, printed):
    """Combine a detail page and a printable permit into one set of values.

    Either may be None. The detail page wins where both have a value (it is
    the fuller record); the printable permit fills in what the detail page
    lacks, which is job value and contractor. Returns None if both are None.
    """
    if detail is None and printed is None:
        return None
    if detail is None:
        return dict(printed)
    values = dict(detail)
    for field, value in (printed or {}).items():
        if field in ("data_level", "source_url"):
            continue
        if values.get(field) in (None, "") and value not in (None, ""):
            values[field] = value
    return values


def cmd_enrich(args):
    """Fetch the printable permit for stored permits that lack it.

    Used once to backfill job value and contractor onto permits collected
    before the printable permit was found, and nightly as a catch-up for
    anything a fetch missed. Newest permits first, so the leads that matter
    most are filled in first if --limit cuts the run short.
    """
    conn, cache, source = _build(args)
    if not source.supports_print:
        _log(f"{source.display_name} has no printable permit; nothing to do")
        conn.close()
        return 0

    printed_urls = {r[0] for r in conn.execute(
        "SELECT url FROM raw_documents WHERE county=? AND kind='permit_print'",
        (source.county,))}
    rows = conn.execute(
        "SELECT permit_no, data_level, valuation, contractor_name FROM permits"
        " WHERE county=?"
        " ORDER BY COALESCE(issued_date, applied_date) DESC, permit_no DESC",
        (source.county,),
    ).fetchall()
    # Index rows always need it. Detail rows need it unless they already
    # have value or contractor, or their printable permit was already read.
    todo = [r["permit_no"] for r in rows
            if (r["data_level"] or "index") == "index"
            or (r["valuation"] is None and not r["contractor_name"]
                and source.print_url(r["permit_no"]) not in printed_urls)]
    needed = len(todo)
    if args.limit:
        todo = todo[:args.limit]
    minutes = len(todo) * max(args.rate_limit, 0.5) / 60
    _log(f"{source.display_name}: {needed} permits need their printable "
         f"permit; doing {len(todo)} now (about {minutes:.0f} min)")

    updated = missing = 0
    try:
        for index, permit_no in enumerate(todo, 1):
            try:
                values = source.fetch_print(permit_no)
            except DetailUnavailableError as exc:
                _log(f"\nNOTE: {exc}\nStopping; nothing is lost, the next run "
                     "picks up where this one stopped.")
                break
            if values is None:
                missing += 1
            elif db.upsert_permit(conn, source.county, permit_no, values) != "unchanged":
                updated += 1
            if index % 25 == 0 or index == len(todo):
                conn.commit()
                _log(f"  {index}/{len(todo)} ({updated} updated, "
                     f"{missing} not found)")
    except BlockedError as exc:
        conn.commit()
        _log(f"\nBLOCKED; stopping without attempting to bypass.\n  {exc}")
        conn.close()
        return 2
    except KeyboardInterrupt:
        conn.commit()
        _log("\ninterrupted; progress saved")
        conn.close()
        return 130

    conn.commit()
    _log(f"\ndone: {updated} updated, {missing} not found")
    conn.close()
    return 0


def cmd_match_licenses(args):
    """Attach state contractor-license details to permits.

    Uses the county's state (Source.state) to pick the license source, keeps
    the downloaded statewide file for up to a week, and re-matches every
    permit that names a contractor, so a license that is suspended or renewed
    shows up within a week.
    """
    from . import licenses
    from .licenses.match import Matcher

    conn = db.init(args.database)
    source_cls = get_source(args.county)
    if not source_cls.state:
        _log(f"{source_cls.display_name} does not say which state it is in; "
             "set `state` on its Source class")
        conn.close()
        return 1
    registry = licenses.get_license_source(source_cls.state)

    path = args.license_file or os.path.join(
        args.cache_dir, "licenses", f"{registry.state}.csv")
    age_days = ((time.time() - os.path.getmtime(path)) / 86400
                if os.path.exists(path) else None)
    if args.refresh or age_days is None or age_days > registry.max_age_days:
        _log(f"downloading the {registry.display_name} license file...")
        session = Session(cache=None, rate_limit=args.rate_limit, timeout=600, log=_log)
        try:
            registry.download(session, path)
        except (BlockedError, ValueError, OSError) as exc:
            if age_days is None:
                _log(f"could not download it and there is no earlier copy: {exc}")
                conn.close()
                return 2
            _log(f"could not download a new copy ({exc}); using the one from "
                 f"{age_days:.0f} days ago")
    else:
        _log(f"using the license file from {age_days:.1f} days ago ({path})")

    matcher = Matcher(registry.read(path))
    _log(f"{matcher.count:,} licenses loaded")

    rows = conn.execute(
        "SELECT permit_no, contractor_name, contractor_address FROM permits"
        " WHERE county=?", (source_cls.county,)).fetchall()
    methods = {}
    changed = named = 0
    for row in rows:
        values = {}
        if row["contractor_name"]:
            named += 1
            found = matcher.match(row["contractor_name"], row["contractor_address"])
            if found:
                rec = found.record
                values = {
                    "cslb_license": rec.license_no,
                    "contractor_phone": rec.phone,
                    "license_status": rec.status,
                    "license_classes": rec.classifications,
                    "license_expires": rec.expires,
                    "license_match": found.method,
                }
                methods[found.method] = methods.get(found.method, 0) + 1
        if db.set_license(conn, source_cls.county, row["permit_no"], values):
            changed += 1
    conn.commit()

    matched = sum(methods.values())
    _log(f"\n{named} permits name a contractor; {matched} matched to a license"
         + (f" ({100 * matched / named:.0f}%)" if named else ""))
    for method, count in sorted(methods.items(), key=lambda kv: -kv[1]):
        _log(f"  {count:6}  {method}")
    _log(f"{changed} permits changed")
    conn.close()
    return 0


def cmd_export(args):
    conn = db.init(args.database)

    issued_from, issued_to = (args.since, args.until)
    if not issued_from and args.days:
        issued_from, default_to = export.default_window(args.days)
        issued_to = issued_to or default_to

    overrides = {
        "counties": [args.county] if args.county else None,
        "issued_from": issued_from,
        "issued_to": issued_to,
        "keywords": args.keyword,
        "statuses": args.status,
        "exclude_types": args.exclude_type,
        "min_valuation": args.min_valuation,
    }

    if args.preset:
        filt = export.Filter.from_preset(args.preset, **overrides)
    else:
        filt = export.Filter(type_contains=args.type_contains,
                             subtype_contains=args.subtype_contains,
                             any_contains=args.any_contains,
                             **overrides)

    rows = export.query(conn, filt)
    count = export.write_csv(rows, args.out)

    label = f"preset={args.preset}" if args.preset else "custom filter"
    _log(f"{count} permits -> {args.out}  ({label}, issued {issued_from or 'any'} .. {issued_to or 'any'})")

    if filt.valuation_skipped:
        _log(f"note: --min-valuation could not be applied to "
             f"{filt.valuation_skipped} rows that have no job value on record "
             f"(index-only rows, or $0 on the county's page); those rows were kept.")
    conn.close()
    return 0


def cmd_export_all(args):
    """Write one CSV per trade preset into a directory, plus a manifest.

    This is what the nightly job runs: the manifest gives each delivery a
    provenance record without anyone having to open the database.
    """
    import json

    conn = db.init(args.database)
    outdir = args.outdir
    if args.dated:
        outdir = os.path.join(outdir, _dt.date.today().isoformat())
    os.makedirs(outdir, exist_ok=True)

    issued_from, issued_to = export.default_window(args.days)
    manifest = {
        "generated_at": _dt.datetime.now().isoformat(timespec="seconds"),
        "issued_from": issued_from,
        "issued_to": issued_to,
        "county": args.county or "all",
        "files": {},
    }

    counties = [args.county] if args.county else None
    for name in sorted(export.PRESETS):
        filt = export.Filter.from_preset(
            name, counties=counties, issued_from=issued_from, issued_to=issued_to
        )
        rows = export.query(conn, filt)
        path = os.path.join(outdir, f"{name}.csv")
        export.write_csv(rows, path)
        manifest["files"][f"{name}.csv"] = len(rows)
        _log(f"  {len(rows):5}  {name}.csv")

    total = conn.execute(
        "SELECT COUNT(*) FROM permits WHERE issued_date BETWEEN ? AND ?",
        (issued_from, issued_to),
    ).fetchone()[0]
    manifest["permits_in_window"] = total

    with open(os.path.join(outdir, "manifest.json"), "w", encoding="utf-8") as handle:
        json.dump(manifest, handle, indent=2)

    _log(f"\n{total} permits issued {issued_from} .. {issued_to} -> {outdir}")
    conn.close()
    return 0


def cmd_viewer(args):
    """Build a single self-contained HTML file for browsing and sharing.

    Everything is inlined, so the file can be emailed, dropped on a static
    host, or published as an Artifact without a server or a build step.
    """
    import json

    conn = db.init(args.database)
    issued_from, issued_to = export.default_window(args.days)

    base = export.Filter(
        counties=[args.county] if args.county else None,
        issued_from=issued_from, issued_to=issued_to,
    )
    rows = export.query(conn, base)

    # Early-stage leads: big projects applied for in the same window and not
    # issued yet. They are the most valuable rows, and the issued filter
    # above cannot see them.
    early = export.Filter.from_preset(
        "major-projects", counties=[args.county] if args.county else None,
        issued_from=issued_from, issued_to=issued_to)
    seen = {(r["county"], r["permit_no"]) for r in rows}
    rows += [r for r in export.query(conn, early)
             if not r["issued_date"] and (r["county"], r["permit_no"]) not in seen]

    # Tag each permit with the trade presets it belongs to, reusing the exact
    # filters the CSVs use so the viewer and the delivered files never disagree.
    preset_filters = {name: export.Filter.from_preset(name)
                      for name in export.PRESETS}

    permits, counts = [], {name: 0 for name in export.PRESETS}
    for row in rows:
        trades = [name for name, filt in preset_filters.items()
                  if filt.matches(row)]
        for name in trades:
            counts[name] += 1
        permits.append({
            "n": row["permit_no"],
            "d": row["issued_date"] or "",
            "ad": row["applied_date"] or "",
            "t": row["permit_type"] or "",
            "s": row["permit_subtype"] or "",
            # Stage: the county's status where we have it (detail rows);
            # otherwise ISSUED or APPLIED (applied, not approved yet).
            "st": row["status"] or ("ISSUED" if row["issued_date"] else "APPLIED"),
            "a": row["site_address"] or "",
            "c": row["site_city"] or "",
            "z": row["site_zip"] or "",
            "apn": row["site_apn"] or "",
            "desc": (row["description"] or "")[:240],
            "v": row["valuation"],
            "k": row["contractor_name"] or "",
            "ka": row["contractor_address"] or "",
            "ph": row["contractor_phone"] or "",
            "lic": row["cslb_license"] or "",
            "lc": row["license_classes"] or "",
            "ls": row["license_status"] or "",
            "lm": row["license_match"] or "",
            # Big project with no contractor named: the "Find projects" view.
            "nb": export.needs_builder(row),
            "u": row["source_url"] or "",
            "tr": trades,
        })

    counties = sorted({row["county"] for row in rows})

    # Plain-English names for the license classifications on the page, from
    # each county's state license source (e.g. C-39 -> Roofing).
    from . import licenses
    class_names = {}
    for county in counties:
        state = getattr(REGISTRY.get(county), "state", None)
        if state not in licenses.REGISTRY:
            continue
        registry = licenses.get_license_source(state)
        for p in permits:
            for code in filter(None, (c.strip() for c in p["lc"].split(","))):
                class_names.setdefault(code, registry.describe_class(code))
    display = ", ".join(
        REGISTRY[c].display_name if c in REGISTRY else c for c in counties
    ) or "No county data"

    payload = {
        "county": display,
        "issued_from": issued_from,
        "issued_to": issued_to,
        "generated_at": _dt.datetime.now().strftime("%d %b %Y, %H:%M"),
        "note": (
            "APPLIED rows are big projects (new homes, ADUs, pools, "
            "commercial) still in plan review: the county has not approved "
            "them yet, so subcontractors and suppliers still have a shot. "
            "ISSUED means the permit was issued; on newer permits the county "
            "does not show whether it has since been finaled. Job value is "
            "the value declared on the permit. Contractor and job value come "
            "from the county's public printable permit; phone, license number "
            "and license type come from the state contractor license board, "
            "matched by business name and address."
        ),
        "class_names": class_names,
        "trades": [
            {"slug": name,
             "label": name.replace("-", " "),
             "count": counts[name]}
            # needs-builder has its own view, so it is not a trade chip.
            for name in sorted(export.PRESETS, key=lambda n: -counts[n])
            if name != "needs-builder"
        ],
        "permits": permits,
    }

    template_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                 "viewer_template.html")
    with open(template_path, encoding="utf-8") as handle:
        template = handle.read()

    # Guard the closing-tag sequence so the JSON cannot break out of <script>.
    blob = json.dumps(payload, separators=(",", ":")).replace("</", "<\\/")
    html = template.replace("__DATA__", blob)

    with open(args.out, "w", encoding="utf-8") as handle:
        handle.write(html)

    size = os.path.getsize(args.out) / 1024
    _log(f"{len(permits)} permits -> {args.out} ({size:.0f} KB, self-contained)")
    conn.close()
    return 0


def cmd_reparse(args):
    """Rebuild normalised permits from stored raw pages, with no network use.

    This is the payoff for keeping raw_documents: when the parser is fixed or
    extended, existing pages are re-read instead of re-scraped.
    """
    conn = db.init(args.database)
    source_cls = get_source(args.county)
    source = source_cls(session=None, conn=conn, log=_log)

    rows = conn.execute(
        "SELECT url, content FROM raw_documents WHERE county=? AND kind='permit_detail'"
        " ORDER BY id",
        (args.county,),
    ).fetchall()
    _log(f"re-parsing {len(rows)} stored detail pages for {source.display_name}...")

    # Reparse repairs permits we already collected; it never adds new ones.
    # (Some stored pages were fetched for other reasons, e.g. to look up a
    # permit type name, and are not part of any issued-permits window.)
    known = {r[0] for r in conn.execute(
        "SELECT permit_no FROM permits WHERE county=?", (args.county,))}

    updated = unchanged = skipped = 0
    for index, row in enumerate(rows, 1):
        html_text = db.read_raw(row)
        permit_no = row["url"].rsplit("activityNo=", 1)[-1].strip()
        if not permit_no or permit_no not in known:
            skipped += 1
            continue
        try:
            values = source.parse_detail(html_text, url=row["url"])
        except DetailUnavailableError:
            skipped += 1
            continue
        outcome = db.upsert_permit(conn, args.county, permit_no, values)
        if outcome == "unchanged":
            unchanged += 1
        else:
            updated += 1
        if index % 200 == 0:
            conn.commit()
    conn.commit()

    _log(f"done: {updated} changed, {unchanged} unchanged, {skipped} skipped")
    conn.close()
    return 0


def cmd_stats(args):
    conn = db.init(args.database)
    _log("permits by county:")
    for row in conn.execute(
        "SELECT county, COUNT(*) n, MIN(issued_date) lo, MAX(issued_date) hi"
        " FROM permits WHERE issued_date IS NOT NULL GROUP BY county"
    ):
        _log(f"  {row['county']:12} {row['n']:6}  issued {row['lo']} .. {row['hi']}")

    _log("\nhow complete the rows are (detail = full page, index = basics only):")
    for row in conn.execute(
        "SELECT county, COALESCE(data_level,'?') lvl, COUNT(*) n FROM permits"
        " GROUP BY county, lvl ORDER BY county, lvl"
    ):
        _log(f"  {row['county']:12} {row['lvl']:7} {row['n']:6}")

    _log("\ntop permit types (issued):")
    for row in conn.execute(
        "SELECT permit_type, COUNT(*) n FROM permits WHERE issued_date IS NOT NULL"
        " GROUP BY permit_type ORDER BY n DESC LIMIT 15"
    ):
        _log(f"  {row['n']:5}  {row['permit_type']}")

    _log("\nrecent runs:")
    for row in conn.execute(
        "SELECT * FROM fetch_runs ORDER BY id DESC LIMIT 5"
    ):
        _log(f"  {row['started_at']}  {row['county']:12} {row['status']:11}"
             f" found={row['found']} new={row['inserted']} upd={row['updated']}"
             f"  {row['detail'] or ''}")

    raw = conn.execute("SELECT COUNT(*) FROM raw_documents").fetchone()[0]
    _log(f"\nraw documents stored: {raw}")
    conn.close()
    return 0


def cmd_snapshot(args):
    """Write every permit to the CSV snapshot that is kept in git."""
    from . import snapshot
    conn = db.init(args.database)
    count = snapshot.write(conn, args.out)
    _log(f"{count} permits -> {args.out}")
    conn.close()
    return 0


def cmd_restore_snapshot(args):
    """Rebuild an empty database from the snapshot (used after a cache miss)."""
    from . import snapshot
    if not os.path.exists(args.snapshot):
        _log(f"no snapshot at {args.snapshot}; nothing to restore")
        return 0
    conn = db.init(args.database)
    count = snapshot.restore(conn, args.snapshot)
    if count:
        _log(f"restored {count} permits from {args.snapshot}")
    else:
        _log("database already has permits; snapshot not needed")
    conn.close()
    return 0


def cmd_load_postgres(args):
    """Copy the snapshot into the PostgreSQL analysis database."""
    from . import pg
    _log(f"loading {args.snapshot} into PostgreSQL...")
    inserted, updated, unchanged = pg.load(args.snapshot, dsn=args.dsn, log=_log)
    _log(f"done: {inserted} new, {updated} updated, {unchanged} unchanged")
    return 0


def cmd_presets(args):
    _log("available export presets:\n")
    for name, preset in sorted(export.PRESETS.items()):
        _log(f"  {name:16} {preset.get('description','')}")
    return 0


# -- argument parsing -------------------------------------------------------

def build_parser():
    parser = argparse.ArgumentParser(
        prog="permit_radar",
        description="Building-permit lead aggregation for Northern California.",
    )
    parser.add_argument("--database", default=os.environ.get("PERMIT_DB", DEFAULT_DB),
                        help=f"SQLite path (default: {DEFAULT_DB})")
    sub = parser.add_subparsers(dest="command", required=True)

    def add_fetch_args(p):
        p.add_argument("--county", default="el_dorado",
                       choices=sorted(REGISTRY), help="county to scrape")
        p.add_argument("--cache-dir", default=DEFAULT_CACHE,
                       help="raw response cache directory")
        p.add_argument("--no-cache", action="store_true",
                       help="bypass the cache and refetch everything")
        p.add_argument("--rate-limit", type=float, default=1.0,
                       help="minimum seconds between requests (default: 1.0)")

    p = sub.add_parser("init-db", help="create the SQLite schema")
    p.set_defaults(func=cmd_init_db)

    p = sub.add_parser("discover-types",
                       help="learn the permit type names a county uses")
    add_fetch_args(p)
    p.add_argument("--lookback", type=int, default=180,
                   help="days of history to sweep (default: 180)")
    p.add_argument("--step", type=int, default=3,
                   help="days between sweeps (default: 3)")
    p.set_defaults(func=cmd_discover_types)

    p = sub.add_parser("fetch",
                       help="fetch permits issued (or applied for) in a date window")
    add_fetch_args(p)
    p.add_argument("--stage", choices=("issued", "applied"), default="issued",
                   help="'issued' (default): every permit issued in the window. "
                        "'applied': big projects applied for in the window, "
                        "before approval (early-stage leads)")
    p.add_argument("--days", type=int, default=30,
                   help="look back this many days (default: 30)")
    p.add_argument("--since", help="ISO start date, overrides --days")
    p.add_argument("--until", help="ISO end date (default: today)")
    p.add_argument("--limit", type=int,
                   help="stop after N detail fetches (for smoke tests)")
    p.add_argument("--index-only", action="store_true",
                   help="skip detail pages and printable permits; save only "
                        "what the public issued-permits index provides")
    p.add_argument("--no-print", action="store_true",
                   help="skip the printable permit (job value, contractor)")
    p.set_defaults(func=cmd_fetch)

    p = sub.add_parser("enrich",
                       help="fetch job value and contractor for stored permits "
                            "that lack them (printable permit)")
    add_fetch_args(p)
    p.add_argument("--limit", type=int,
                   help="stop after N permits (newest first)")
    p.set_defaults(func=cmd_enrich)

    p = sub.add_parser("match-licenses",
                       help="add contractor phone, license number and type "
                            "from the state license board")
    add_fetch_args(p)
    p.add_argument("--refresh", action="store_true",
                   help="download a new license file even if the last one "
                        "is less than a week old")
    p.add_argument("--license-file",
                   help="use this already-downloaded license file instead")
    p.set_defaults(func=cmd_match_licenses)

    p = sub.add_parser("export", help="write a filtered CSV")
    p.add_argument("--out", default="leads.csv", help="output path")
    p.add_argument("--county", help="restrict to one county")
    p.add_argument("--preset", help="trade preset (see the presets command)")
    p.add_argument("--type-contains", action="append", dest="type_contains",
                   help="substring match on permit type (repeatable)")
    p.add_argument("--subtype-contains", action="append", dest="subtype_contains",
                   help="substring match on permit subtype (repeatable). "
                        "AND-ed with --type-contains when both are given")
    p.add_argument("--any-contains", action="append", dest="any_contains",
                   help="substring match on type OR subtype (repeatable)")
    p.add_argument("--exclude-type", action="append",
                   help="drop permits whose type contains this (repeatable)")
    p.add_argument("--keyword", action="append",
                   help="match description/notes (repeatable)")
    p.add_argument("--status", action="append",
                   help="keep only these statuses (repeatable)")
    p.add_argument("--min-valuation", type=float,
                   help="minimum valuation; ignored for counties that do not "
                        "publish it")
    p.add_argument("--days", type=int, default=7,
                   help="issued within this many days (default: 7)")
    p.add_argument("--since", help="ISO start date, overrides --days")
    p.add_argument("--until", help="ISO end date")
    p.set_defaults(func=cmd_export)

    p = sub.add_parser("viewer",
                       help="build a shareable self-contained HTML browser")
    p.add_argument("--out", default="permit-radar.html", help="output path")
    p.add_argument("--county", help="restrict to one county")
    p.add_argument("--days", type=int, default=30,
                   help="issued within this many days (default: 30)")
    p.set_defaults(func=cmd_viewer)

    p = sub.add_parser("export-all",
                       help="write one CSV per preset (used by the nightly job)")
    p.add_argument("--outdir", default="exports", help="output directory")
    p.add_argument("--dated", action="store_true",
                   help="write into a YYYY-MM-DD subdirectory")
    p.add_argument("--county", help="restrict to one county")
    p.add_argument("--days", type=int, default=30,
                   help="issued within this many days (default: 30)")
    p.set_defaults(func=cmd_export_all)

    p = sub.add_parser("reparse",
                       help="rebuild permits from stored raw pages (no network)")
    p.add_argument("--county", default="el_dorado", choices=sorted(REGISTRY))
    p.set_defaults(func=cmd_reparse)

    p = sub.add_parser("stats", help="show what is in the database")
    p.set_defaults(func=cmd_stats)

    p = sub.add_parser("snapshot",
                       help="write every permit to data/permits.csv (kept in git)")
    p.add_argument("--out", default=DEFAULT_SNAPSHOT, help="output path")
    p.set_defaults(func=cmd_snapshot)

    p = sub.add_parser("restore-snapshot",
                       help="fill an empty database from data/permits.csv")
    p.add_argument("--snapshot", default=DEFAULT_SNAPSHOT)
    p.set_defaults(func=cmd_restore_snapshot)

    p = sub.add_parser("load-postgres",
                       help="load data/permits.csv into PostgreSQL "
                            "(needs psycopg; see requirements.txt)")
    p.add_argument("--snapshot", default=DEFAULT_SNAPSHOT)
    p.add_argument("--dsn", help="connection string (default: $DATABASE_URL, "
                                 "else postgresql://postgres@localhost:5432/permit_radar)")
    p.set_defaults(func=cmd_load_postgres)

    p = sub.add_parser("presets", help="list export presets")
    p.set_defaults(func=cmd_presets)

    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    started = time.time()
    try:
        code = args.func(args)
    except PermitRadarError as exc:
        _log(f"error: {exc}")
        return 1
    _log(f"({time.time() - started:.1f}s)")
    return code


if __name__ == "__main__":
    sys.exit(main())
