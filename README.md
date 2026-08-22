# Permit Radar

Weekly building-permit lead lists for Northern California, built from county
permit portals. Currently covers **El Dorado County, CA**; the source layer is
structured so Placer County (Accela) drops in as one additional module.

## What it does

1. Asks each county which permits were **issued** in a date window.
2. Fetches the detail record for each one.
3. Normalises everything into SQLite, deduplicated on `(county, permit_no)`.
4. Exports a filtered CSV per trade — reroofs, solar, new residential, remodels.

## Requirements

Python 3.9+. **No third-party packages.** The scraper is written against the
standard library only, so there is nothing to `pip install` and the GitHub
Actions job needs no dependency step.

> **Note on this machine:** the Python at `C:\Python313\python.exe` is missing
> its `Lib` directory (it lives at
> `%LOCALAPPDATA%\Programs\Python\Python313`), which is why `python -m pip`
> reports "No module named pip". Nothing here needs pip, so the scraper runs
> fine as-is. To repair pip generally, set
> `PYTHONHOME=%LOCALAPPDATA%\Programs\Python\Python313`.

## Quick start

```bash
python -m permit_radar init-db
python -m permit_radar discover-types --county el_dorado
python -m permit_radar fetch --county el_dorado --days 30
python -m permit_radar export --preset reroof --days 7 --out reroofs.csv
```

`discover-types` only needs re-running every month or so, when the county adds
a permit type.

## Commands

| Command | Purpose |
|---|---|
| `init-db` | Create the SQLite schema |
| `discover-types` | Learn the permit type names a county uses |
| `fetch` | Pull permits issued in a date window |
| `export` | Write a filtered CSV |
| `export-all` | Write one CSV per preset, plus a manifest |
| `viewer` | Build a shareable self-contained HTML browser |
| `reparse` | Rebuild permits from stored raw pages, no network |
| `stats` | Show row counts, top types and recent runs |
| `presets` | List the trade presets available to `export` |

### fetch

```bash
python -m permit_radar fetch --county el_dorado --days 30
python -m permit_radar fetch --since 2026-07-01 --until 2026-07-31
python -m permit_radar fetch --days 7 --limit 20      # smoke test
```

Useful flags: `--rate-limit` (seconds between requests, default `1.0`),
`--no-cache` to force a refetch, `--cache-dir` to relocate the cache.

### export

```bash
python -m permit_radar export --preset reroof --days 7 --out reroofs.csv
python -m permit_radar export --preset new-residential --days 30 --out newbuild.csv
python -m permit_radar export --type-contains SOLAR --keyword battery --out ess.csv
```

Presets: `reroof`, `solar`, `new-residential`, `remodel`,
`accessory-structure`, `pool`, `mechanical`, `electrical`, `plumbing`,
`commercial`. Anything a preset does can also be expressed with
`--type-contains`, `--subtype-contains`, `--any-contains`, `--keyword`,
`--exclude-type` and `--status`, all repeatable.

`--type-contains` and `--subtype-contains` are **AND-ed**; `--any-contains`
matches either column. That distinction is what separates a usable remodel
list from a dump of every residential permit in the county: most trades are
identifiable from the permit type alone, but the two generic buckets
(`RESIDENTIAL`, `COMMERCIAL`) only name the actual job in the subtype.

Typical yields for El Dorado County over a 30-day window, out of ~785 issued
permits:

| Preset | Permits |
|---|---|
| electrical | 139 |
| mechanical | 128 |
| solar | 123 |
| reroof | 111 |
| plumbing | 96 |
| remodel | 70 |
| accessory-structure | 45 |
| new-residential | 44 |
| commercial | 29 |
| pool | 26 |

## Viewing and sharing

```bash
python -m permit_radar viewer --county el_dorado --days 30 --out permit-radar.html
```

One self-contained HTML file (~270 KB for 785 permits) with the whole window
in it: search across address, city, permit number, APN and description; filter
by trade chip and status; sort; and click any permit number through to the
county's own record. No server, no build step, no network access at runtime —
it can be emailed, opened from a USB stick, dropped on any static host, or
published as an Artifact for a shareable link.

The trade chips are computed with the *same* filters that produce the CSVs, so
the viewer and the delivered files can never disagree about what counts as a
reroof.

## Automation

`.github/workflows/nightly.yml` runs at 06:00 UTC, which is late evening
Pacific — after the county has finished issuing for the day.

Each run refreshes the type catalogue, pulls the last 30 days, and writes
`exports/<date>/` plus a rolling `exports/latest/`. The CSVs are **committed**:
they are small, diffable and durable, so there is a permanent record of what
was delivered each week. The SQLite database and response cache live in the
Actions cache instead, keyed per run with `restore-keys` — if it is ever
evicted the next run just refetches and rebuilds, so a miss costs ~13 minutes
rather than any data. Committing a growing binary every night would bloat the
repo for no benefit.

The viewer HTML is regenerable, so it ships as a downloadable workflow
artifact rather than being committed nightly.

Re-running the pull is safe and cheap: a second run over the same window was
820 cache hits, zero network requests, 6 seconds, and zero duplicate rows.

## Data available per county

| Field | El Dorado | Notes |
|---|---|---|
| Permit number | yes | |
| Type / subtype | yes | |
| Status | yes | |
| Issue date | yes | plus applied, approved, finaled, expiration |
| Site address | yes | |
| APN | yes | comes from the index, not the detail page |
| Work description | yes | plus a staff notes log that is often richer |
| Lot size, subdivision | yes | |
| **Valuation** | **no** | not published to anonymous users |
| **Contractor / CSLB** | **no** | Contacts tab does not render for the public |

Valuation and contractor columns exist in the schema and in the CSV, and stay
empty for El Dorado. `--min-valuation` therefore keeps El Dorado rows rather
than silently dropping them, and prints a note saying so.

## How El Dorado County is scraped

The portal is eTRAKiT (CentralSquare) at `edc-trk.aspgov.com`. Its HTML search
is unusable for this purpose: it offers no ISSUED date field, and it caps every
result set at 100 records. Two better endpoints sit behind the map:

**Index** — `POST /etrakit/Map2/Services/GISServices.asmx/AdvancedTrakitQuery`

```json
{"trakitField":"SITE_APN","asGroup":"Permits","asTypes":"ONLINE RESIDENTIAL SOLAR",
 "asDateField":"ISSUED","asFromDate":"07/22/2026","asToDate":"08/22/2026",
 "asCacheGUID":"00000000-0000-0000-0000-000000000000"}
```

Returns `{"d": "<json string>"}` — the payload is double-encoded. Valid
`asDateField` values are `APPLIED`, `APPROVED`, `ISSUED`, `FINALED`, `EXPIRED`.

**Detail** — `GET /etrakit/Search/permit.aspx?activityNo=<permit_no>`

Three things about this endpoint are load-bearing, and all three are enforced
in code:

- **A warm-up request is mandatory.** The site returns 503 to any request made
  without its `ASP.NET_SessionId` and two WAF cookies, so every run starts with
  one GET against the portal root.
- **`asTypes` is exact-match and single-valued.** Comma-joining type names does
  not widen the query, it *breaks* it: a two-day window returned 1710 rows
  instead of 4, ignoring both the type and the date filter. The code raises
  rather than send a comma. This is the failure mode most likely to bite a
  future change, because it fails by returning *more* data, not less.
- **`trakitField` must be `SITE_APN`.** With the `SITE_ALTERNATE_ID` variant the
  service returns the same rows but with every APN blank.

Because the query needs exact type names, `discover-types` sweeps the HTML
search's printable list view — which renders all 100 matches at once rather
than 10 — stepping the applied-date cut-off forward through the calendar. That
view truncates long type names at 30 characters, so clipped names are resolved
against one detail page each before being stored.

## Conduct

- One request per second, enforced session-wide; tune with `--rate-limit`.
- Honest `User-Agent` naming the project and a contact address.
- Every raw response is cached on disk and stored in `raw_documents`, so reruns
  and re-parses do not touch the county's server again.
- No authentication is used and no CAPTCHA is ever solved or bypassed. If the
  portal starts challenging requests the scraper stops, records the run as
  `blocked`, and prints fallback options.
- The portal serves no `robots.txt`.

## Storage

`raw_documents` keeps every response exactly as fetched — gzipped, since an
eTRAKiT detail page is ~105 KB of mostly VIEWSTATE and compresses about 10:1.
When the parser is fixed or extended, `reparse` re-reads those stored pages
instead of going back to the county:

```bash
python -m permit_radar reparse --county el_dorado
```

`permits` holds the normalised rows the export reads. `permit_types` is the
per-county type catalogue. `fetch_runs` records each run's window, counts and
outcome.

Re-fetching a permit updates its row in place and bumps `updated_at`; a permit
that moves from ISSUED to FINALED is corrected, not duplicated. Only non-empty
incoming values overwrite stored ones, so a sparse refetch never blanks a field.

## Layout

```
permit_radar/
  cli.py             command line interface
  http_client.py     rate-limited stdlib session, cookie jar, block detection
  cache.py           gzipped on-disk response cache
  db.py              SQLite schema and upserts
  export.py          filters, trade presets, CSV writer
  sources/
    base.py          the contract a county adapter implements
    el_dorado.py     eTRAKiT adapter
```

To add a county, subclass `sources.base.Source`, implement `discover_types`,
`list_issued` and `fetch_detail`, and register it in `sources/__init__.py`.

## Findings from portal recon

See [RECON.md](RECON.md) for the full Phase 1 write-up, including endpoints
tested, fields confirmed present and absent, and the query behaviours that
required working around.
