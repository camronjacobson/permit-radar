# Permit Radar

Weekly building-permit lead lists for Northern California, built from county
permit portals. Currently covers **El Dorado County, CA**; the source layer is
structured so Placer County (Accela) drops in as one additional module.

> **Status, 26 Nov 2026.** El Dorado County shows a login screen instead of
> each permit's detail page, and Permit Radar does not log in. But the
> county's **printable permit** is still public, and it carries the two
> fields that were never public before: **job value and contractor**. Every
> permit now gets them, along with subtype, description, city and ZIP. See
> [The printable permit](#the-printable-permit-job-value-and-contractor).

## What it does

1. Asks each county which permits were **issued** (or, for big projects,
   **applied for**) in a date window.
2. Fetches each permit's own pages: the detail page where it is public, and
   El Dorado's printable permit for job value and contractor.
3. Normalises everything into SQLite, deduplicated on `(county, permit_no)`.
4. Exports a filtered CSV per trade — reroofs, solar, new residential, remodels.

## How the pieces fit together

```
GitHub Actions, every night                     Project PC
---------------------------                     ----------
scrape the county (1 request/second)
  -> SQLite working database (permits.db)
  -> data/permits.csv  ---- committed to git ---->  git pull
  -> exports/ (CSV lead lists per trade)            load-postgres
                                                      -> PostgreSQL
                                                         (analysis, dashboard,
                                                          findings queries)
```

- **SQLite** is the scraper's scratch pad: a single file, no server, nothing to
  install. It also keeps every raw page the county sent.
- **data/permits.csv** is the durable record, committed to git. It carries
  the data from GitHub to the PC, and it rebuilds the SQLite file if GitHub
  ever throws its cached copy away.
- **PostgreSQL** is the clean analysis database: real dates and numbers, a
  `counties` table, and shared categories so different counties can be
  compared. The dashboard and the findings queries read from it.

## Requirements

Python 3.9+. **No third-party packages.** The scraper is written against the
standard library only, so there is nothing to `pip install` and the GitHub
Actions job needs no dependency step.

Tested with Python 3.14 on Windows. To run the tests:
`python -m unittest discover -s tests`.

## Quick start

```bash
python -m permit_radar init-db
python -m permit_radar fetch --county el_dorado --days 30
python -m permit_radar export --preset reroof --days 7 --out reroofs.csv
python -m permit_radar stats
```

The 35 El Dorado permit types are built into the code, so a brand-new
database works without any setup step. (`discover-types` used to learn them
from the county's search page, but that page now needs a login too.)

## Commands

| Command | Purpose |
|---|---|
| `init-db` | Create the SQLite schema |
| `discover-types` | Learn the permit type names a county uses |
| `fetch` | Pull permits issued in a date window |
| `enrich` | Fill in job value and contractor for stored permits that lack them |
| `match-licenses` | Add contractor phone, license number and license type from the state license board |
| `export` | Write a filtered CSV |
| `export-all` | Write one CSV per preset (including `needs-builder.csv` for general contractors), plus a manifest |
| `viewer` | Build a shareable self-contained HTML browser |
| `reparse` | Rebuild permits from stored raw pages, no network |
| `snapshot` | Write every permit to `data/permits.csv` |
| `restore-snapshot` | Fill an empty database from `data/permits.csv` |
| `load-postgres` | Load `data/permits.csv` into PostgreSQL |
| `stats` | Show row counts, top types and recent runs |
| `presets` | List the trade presets available to `export` |

### fetch

```bash
python -m permit_radar fetch --county el_dorado --days 30
python -m permit_radar fetch --since 2026-07-01 --until 2026-07-31
python -m permit_radar fetch --days 7 --limit 20      # smoke test
```

Useful flags: `--rate-limit` (seconds between requests, default `1.0`),
`--no-cache` to force a refetch, `--cache-dir` to relocate the cache,
`--no-print` to skip the printable permit, `--index-only` to skip every
per-permit page.

You don't normally need `--index-only`: `fetch` tries one detail page, and if
it gets the login screen back it prints a note and switches to index-only by
itself for the rest of the run.

```bash
python -m permit_radar fetch --stage applied --days 7    # early-stage leads
```

`--stage applied` searches the same public index by the date a permit was
**applied for** instead of the date it was issued, for big-project types only
(see "Early-stage leads" below). It never asks for detail pages.

## Contractor licenses: phone, license type

**Why.** The county gives a contractor's name and mailing address, often a
P.O. box. The state license board has the rest: business phone, license
number, license classifications (C-39 Roofing, C-10 Electrical, B General
Building...) and whether the license is in good standing. A phone number is
what turns a name into a lead someone can act on.

**Where it comes from (California).** The Contractors State License Board
publishes every active or renewable license in one free statewide CSV, the
"License Master" file on its Data Portal
(https://www.cslb.ca.gov/onlineservices/dataportal/ContractorList). It is
about 78 MB (about 250,000 licenses), is updated daily, and takes under a
minute to download. The board leaves out email addresses by law.

```bash
python -m permit_radar match-licenses --county el_dorado
```

downloads the file if the copy in `cache/licenses/CA.csv` is more than a
week old (`--refresh` forces it), then matches every permit that names a
contractor. The nightly job runs it after `enrich`. If a download fails, the
previous copy is used.

**How matching works** (`permit_radar/licenses/match.py`). Names are compared
after removing punctuation and endings like INC and LLC. It prefers a blank to
a wrong answer, and `license_match` records which rule was used:

| `license_match` | Meaning | How sure |
|---|---|---|
| `name+zip` | Business name and ZIP both match | Strong |
| `name` | Only one license in the state has this name; the ZIP differs (moved, or another office) | Likely |
| `person+zip` | A sole owner's first and last name, and the ZIP | Strong; never accepted without the ZIP |
| `address` | Different name, but the only license at that street address and ZIP (usually a "doing business as" name) | Likely |
| blank | No match, or several licenses fit equally well | Not guessed |

"NRG PROS INC DBA E D LLOYD ROOFING" is tried as the whole name and as each
side of the "DBA". When several licenses fit, the ZIP, then the exact
spelling, then good standing break the tie; if none does, the permit gets no
license.

**Results on 14 days of permits (Nov 12 to 26, 2026):** 337 of the 351
permits that name a contractor matched (96%): 324 by name and ZIP, 11 by
name only, 2 by address. Most of the 14 unmatched are individuals' names
(likely owner-builders) or placeholder text like "NA".

Matches are refreshed every run, so a license that becomes suspended shows
up within a week. The viewer flags any status other than CLEAR.

**Columns:** `cslb_license`, `contractor_phone`, `license_status`,
`license_classes`, `license_expires`, `license_match`.

## Early-stage leads (applied, not yet approved)

**Why it matters.** By the time a permit is *issued*, the job is usually
sold: the homeowner already hired someone, who pulled the permit. That makes
most issued permits poor leads. A big project that has only been *applied
for* is different. The county is still reviewing the plans, which can take
weeks, and the owner or builder is often still choosing subcontractors and
suppliers. That window is what lead buyers pay for.

**How we get it.** The county's public map index accepts `APPLIED` as the
date to search on, not just `ISSUED`. No login is involved. We ask about the
11 big-project types only (`MAJOR_PROJECT_TYPES` in
`sources/el_dorado.py`): new residential, ADUs, manufactured homes, pools,
accessory structures, grading, demolition, rebuilds, commercial, commercial
grading and agricultural buildings. The small "ONLINE RESIDENTIAL ..." types
are skipped because they are issued the same day they are applied for. That
costs about 90 extra requests per nightly run.

**How the two searches fit together.** A permit found by the applied search
is saved with an `applied_date` and no `issued_date`. When the county later
issues it, the issued search finds it again and fills in `issued_date`. The
save step never blanks a field it already has, so the row ends up with both
dates, and the gap between them shows how long plan review took.

**What a 30-day test found (Oct 26 to Nov 25, 2026):** 159 big-project
applications. Many get approved within 3 days (most pools, about half of
`RESIDENTIAL`), so those behave like ordinary quick permits. The valuable
part is the roughly **16 a week still waiting on approval after more than a
week**: ADUs, new homes and additions, commercial jobs, and grading (often the
first sign of new construction).

The lead list is the `major-projects` export preset. It is filtered by
application date and has a `stage` column (`applied` or `issued`).

### enrich

```bash
python -m permit_radar enrich --county el_dorado --limit 500
```

Fetches the printable permit for permits already in the database that do
not have it yet, newest first: every `index` row, and `detail` rows with no
job value or contractor. `fetch` already does this for the permits it finds,
so `enrich` is for catching up older rows. It was used to backfill the
~2,950 permits collected before Nov 26, 2026, and the nightly job runs it
with `--limit 1200` so any leftovers are picked up.

### export

```bash
python -m permit_radar export --preset reroof --days 7 --out reroofs.csv
python -m permit_radar export --preset new-residential --days 30 --out newbuild.csv
python -m permit_radar export --type-contains SOLAR --keyword battery --out ess.csv
```

Presets: `major-projects`, `reroof`, `solar`, `new-residential`, `remodel`,
`accessory-structure`, `pool`, `mechanical`, `electrical`, `plumbing`,
`commercial`. `major-projects` is the odd one out: its date window is on the
**application** date, not the issue date (see "Early-stage leads"). Every CSV
starts with `stage`, `applied_date` and `issued_date`. Anything a preset does can also be expressed with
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

Those yields are from August, when detail pages were public. For index-only
rows (Aug 22 onward) the **remodel** and **new-residential** presets find
almost nothing: they need the *subtype* ("ADDITION", "SINGLE FAMILY"), and
the subtype is only on the detail page. The other presets match on the permit
type, which the index still gives, so they keep working.

## Viewing and sharing

```bash
python -m permit_radar viewer --county el_dorado --days 30 --out permit-radar.html
```

One self-contained HTML file with the whole window in it: every permit
issued in the window, plus big projects **applied for** in the window and not
approved yet (the early leads). It has two views, one per audience; add
`#projects` or `#builders` to the file's address to open straight to one.

- **Find projects** (`#projects`), for general contractors: big projects
  whose permit names no contractor, so the owner may be building it
  themselves or still choosing a builder. Job value leads each row; filter by
  town, size and stage (in plan review or issued). Owner names are not
  public, so it gives the address and parcel number. The same list is
  `needs-builder.csv` (rule: `export.needs_builder`, big-project types only,
  printable-permit rows only, contractor blank or a placeholder like "NA").
- **Find builders** (`#builders`), for suppliers and subcontractors: one row
  per contractor with phone, license, number of permits, total job value,
  towns and how many projects are still in plan review; click a builder to
  see their permits. Filter by trade chip, town and search. "By permit"
  switches to the full permit table.

Every permit number opens the county's printable permit. No server, no build step, no network access at runtime —
it can be emailed, opened from a USB stick, dropped on any static host, or
published as an Artifact for a shareable link.

The trade chips are computed with the *same* filters that produce the CSVs, so
the viewer and the delivered files can never disagree about what counts as a
reroof.

## Automation

> **Running since Nov 25, 2026** on GitHub (private repo `permit-radar`,
> branch `main`). The data has a gap from Aug 22 to Nov 24 that was
> backfilled by hand before the job went live.

`.github/workflows/nightly.yml` runs at 06:00 UTC, which is late evening
Pacific — after the county has finished issuing for the day.

Each run pulls permits issued in the last 7 days (a week of overlap catches
permits the county records late; the database already holds everything
older), then big projects applied for in the last 7 days. Each permit found
also gets its printable permit (job value, contractor), about 250 requests a
night. Then `enrich --limit 1200` fills in older permits that do not have
it yet: the ~2,950 collected before Nov 26, 2026 take the first three
nights, after which there is almost nothing left to do. The job's time
limit is 90 minutes to leave room for those first nights. When you start a
run by hand (Actions, then "Nightly permit pull", then "Run workflow") you
can raise `applied_days`, e.g. to 90 for a one-time backfill of
applications. It then writes
`exports/<date>/` plus a rolling `exports/latest/`. The CSVs are **committed**:
they are small, diffable and durable, so there is a permanent record of what
was delivered each week. The SQLite database and response cache live in the
Actions cache instead, keyed per run with `restore-keys`. GitHub may evict
that cache. If it does, the next run rebuilds the permits table from the
committed `data/permits.csv` (`restore-snapshot`), so no history is lost.
Committing the growing SQLite file every night would bloat the repo; the
CSV is plain text, so git stores only each night's changes.

The viewer HTML is regenerable, so it ships as a downloadable workflow
artifact rather than being committed nightly.

Re-running the pull is safe and cheap: a second run over the same window was
820 cache hits, zero network requests, 6 seconds, and zero duplicate rows.

## Data available per county

| Field | `detail` rows (until Aug 22, 2026) | `print` rows (from Nov 26, 2026) | `index` rows |
|---|---|---|---|
| Permit number, type | yes | yes | yes |
| Subtype | yes | yes | no |
| Status | yes | **no** | no |
| Applied, approved, issued dates | yes | yes | issued (exact day); applied for big projects |
| Finaled, expiration dates | yes | **no** | no |
| Site address | yes | yes | street only |
| City / ZIP | yes | yes | no |
| APN (parcel number) | yes | yes | yes |
| Short description | yes | yes | no |
| Staff notes, lot size, subdivision | yes | **no** | no |
| **Job value** (`valuation`) | no | **yes** | no |
| **Contractor name and address** | no | **yes** | no |
| Contractor phone, license number, license type and status | | from the state license board (`match-licenses`); see [Contractor licenses](#contractor-licenses-phone-license-type) | |

`detail` rows are also given job value and contractor from the printable
permit (`enrich`), so they end up with everything in both columns.

A blank contractor on a `print` row means the county has none on file
(often an owner-builder, or a contractor not chosen yet). A job value of $0
on the county's page (fire rebuilds with fees waived, some demolitions) is
stored as empty, not as a $0 job. `--min-valuation` keeps rows with no job
value rather than silently dropping them, and says how many there were.

The `data_level` column says which kind each row is.

The California Public Records Act request in
`docs/records-request-el-dorado.md` was sent on Nov 25, 2026, before the
printable permit was found. It is still worth having: a bulk export would
cover older permits and would not depend on a page the county could close.

## Detail pages and the login wall

**What changed.** Some time between Aug 22 and Nov 24, 2026, El Dorado's
permit pages (`permit.aspx?activityNo=...`) and its HTML search began showing
a "Public Login / Contractor Login" screen to anyone not signed in. The
public issued-permits index (below) still answers normally.

**What Permit Radar does about it.**

- It does **not** log in or try to get around the login screen.
- It recognises the login screen (the page has no permit type on it), and
  never saves that screen as if it were a permit. Before this fix it saved
  blank rows and reported success.
- It falls back to **index-only** mode: the fields the index gives are saved
  and the row is labelled `data_level = 'index'`.
- The index has no date column, so for each permit type that had any permits
  in the window, it asks again one day at a time. That gives each permit its
  exact issue date. This was checked on reroof permits for Aug 10–19, 2026:
  on all ten days the day-by-day answers matched the dates on the detail
  pages exactly.
- If the county reopens the pages, the next run picks up full detail again
  automatically, and an `index` row is upgraded to `detail`. A `detail` row
  is never downgraded.

**Getting the missing fields back.** The public printable permit (next
section) restores most of what the login screen took, and adds job value and
contractor. Status, staff notes and lot details are still detail-page only.
A free public account on the portal would show them, but the scraper does
not log in; whether to is a decision for the project owner.

## The printable permit: job value and contractor

**What it is.** `GET /etrakit/custom/printpermit_edco.aspx?permitNo=<permit_no>`
is the county's own one-page printout of a permit (the "Print Permit" link
on the portal). It opens without logging in (checked in a private browser
window on Nov 26, 2026), and it is the only public place the portal shows:

- **JOB VALUE**, stored as `valuation`
- **CONTRACTOR**: business name (`contractor_name`) and mailing address
  (`contractor_address`)

It also has type, subtype, description, applied/approved/issued dates, APN,
and the site address with city and ZIP. Rows built from it have
`data_level = 'print'`, and their `source_url` is the printout itself, which
anyone can open.

**Applied permits too.** The county often records the contractor and job
value before a permit is approved, so the early-stage list (`--stage
applied`) asks for the printout as well. On Nov 25, 2026 that turned up, for
example, a $264K new home and a $466K commercial tenant improvement still
waiting on approval.

**Owner and applicant are never collected.** The page's HTML also contains
the property owner's and the applicant's names and mailing addresses, inside
HTML comments: the county switched those sections off, so they never appear
on screen or on paper. Permit Radar respects that:

- Every HTML comment is deleted before the page is parsed or stored.
- The printout is never put in the response cache, which saves pages exactly
  as received. Only the stripped copy goes into `raw_documents`.
- There are no owner or applicant columns. Tests check that a fake hidden
  owner block never reaches the parsed fields or the stored page.

Contractor names are businesses (or licensed sole proprietors) shown on the
public printout. Online permits are filled in by the contractor, so their
name can arrive in lower case; it is upper-cased like every other field.

**If the county closes it.** If the printout starts returning a login or
error page, `fetch` notes it once and carries on index-only, and `enrich`
stops. Nothing already collected is lost. That is also why the records
request stays open.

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
- Information the county hides is not collected, even when it is in the
  page's HTML (owner and applicant on the printable permit; see above).
- The portal serves no `robots.txt`.

## PostgreSQL

### One-time setup (Windows, no admin rights needed)

PostgreSQL 18 runs from a folder in your user profile rather than as a
Windows service. It only accepts connections from this PC.

```powershell
# 1. Unpack the PostgreSQL 18 Windows binaries zip (from enterprisedb.com,
#    "binaries" download) into C:\Users\<you>\pgsql
tar -xf postgresql-18.7-2-windows-x64-binaries.zip -C $HOME

# 2. Create the data folder, start the server, create the database
~\pgsql\bin\initdb.exe -D ~\pgdata -U postgres -A trust -E UTF8 --locale=C
~\pgsql\bin\pg_ctl.exe start -D ~\pgdata -l ~\pgdata\server.log -w
~\pgsql\bin\createdb.exe -U postgres permit_radar

# 3. Python packages for the loader (a private "virtual environment")
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
```

`-A trust` means no password is asked for. That is acceptable only because
the server listens on this PC alone; a hosted database will use a password.

### Loading and updating

```powershell
powershell -ExecutionPolicy Bypass -File scripts\sync_local.ps1
```

That starts PostgreSQL if needed, pulls the newest `data/permits.csv` from
GitHub, and runs `load-postgres`. Loading is safe to repeat: new permits are
added, changed ones updated, identical ones left alone.

To explore by hand: `~\pgsql\bin\psql.exe -U postgres permit_radar`, then for
example `SELECT category, count(*) FROM permits_v GROUP BY 1 ORDER BY 2 DESC;`

### The schema, in plain English

The full definition, with comments, is in [sql/schema.sql](sql/schema.sql).

| Table / view | One row per | What it is for |
|---|---|---|
| `counties` | county | Name, portal, and whether it publishes valuation and contractor |
| `permit_categories` | category | Shared categories ("Roofing", "Solar & storage", ...) |
| `permit_type_map` | county + permit type | Maps each county's own type names to a shared category and sector |
| `permits` | county + permit number | The permits, with real dates and numbers |
| `permits_v` (view) | permit | `permits` plus category, sector, issue month and county name; what queries should read |

Choices worth knowing:

- **The key is (county, permit number)**, because two counties can use the
  same number.
- **Categories live in a table, not in queries.** Each county names types
  differently. Mapping them once (in `permit_radar/categories.py`) means
  every chart and finding uses the same definition of "Roofing". An unmapped
  type shows up as "Other" and the loader prints a warning.
- **Lot size is stored as acres** (`lot_acres`). The county labels it "Lot Sq.
  Ft.", but the values (0.14, 0.33, 5, 10) are clearly acres.
- **Times are stored with a time zone.** The scraper runs both on a Pacific
  time PC and on GitHub's UTC servers; from Nov 24, 2026 it records UTC.
- **`data_level`** says how complete a row is: `detail` (full page),
  `print` (printable permit: job value and contractor, but no status or
  notes) or `index` (basics only), so an analysis can include or exclude
  rows deliberately. Loading upgrades the table and its check constraint in
  place, so an existing database needs no manual step.

## Storage

`raw_documents` keeps every response exactly as fetched — gzipped, since an
eTRAKiT detail page is ~105 KB of mostly VIEWSTATE and compresses about 10:1.
When the parser is fixed or extended, `reparse` re-reads those stored pages
instead of going back to the county:

```bash
python -m permit_radar reparse --county el_dorado
```

`reparse` only repairs permits already in the `permits` table; it never adds
new ones. (Some stored pages were fetched for other reasons, such as looking
up a permit type's full name, and four of them had wrongly become permit rows.
Those were removed on Nov 24, 2026.)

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
  snapshot.py        data/permits.csv: write, read, restore
  categories.py      county type names -> shared categories; county facts
  pg.py              load the snapshot into PostgreSQL
  sources/
    base.py          the contract a county adapter implements
    el_dorado.py     eTRAKiT adapter
  licenses/
    base.py          the contract a state license source implements
    cslb.py          California (CSLB) License Master file
    match.py         contractor name/address -> license, shared by all states
sql/schema.sql       PostgreSQL tables and view
scripts/sync_local.ps1  start Postgres, git pull, load
data/permits.csv     every permit, kept in git
```

### Adding a county

1. Subclass `sources.base.Source` in `permit_radar/sources/<county>.py`. Set
   `county` (a short slug), `display_name` and `state` (two letters).
2. Implement `list_issued` and `fetch_detail` (and `list_applied` and
   `fetch_print` if the county has them; see the El Dorado adapter).
3. Register it in `sources/__init__.py`.
4. Map its permit types to the shared categories in `categories.py`, and add
   its facts to `COUNTIES` there.

Contractor license matching needs nothing extra for a California county:
`state = "CA"` already points it at the CSLB. For a county in a new state,
add a license source: subclass `licenses.base.LicenseSource`, implement
`download` and `read`, and register it in `licenses/__init__.py`. The
matching rules are shared. A test checks that every county's state has a
license source.

## Findings from portal recon

See [RECON.md](RECON.md) for the full Phase 1 write-up, including endpoints
tested, fields confirmed present and absent, and the query behaviours that
required working around.
