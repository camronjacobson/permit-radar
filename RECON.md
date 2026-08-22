# Permit Radar — Phase 1 Recon: El Dorado County, CA

Date: 2026-08-22
Portal: https://edc-trk.aspgov.com/etrakit/ (eTRAKiT by CentralSquare, hosted on aspgov.com)

## Verdict

Use the **undocumented-but-public JSON web service** `GISServices.asmx` as the index,
then a **direct GET detail URL** for enrichment. No HTML form/VIEWSTATE scraping needed.

## Data path (2 steps)

### 1. Index — permits ISSUED in a date range

POST https://edc-trk.aspgov.com/etrakit/Map2/Services/GISServices.asmx/AdvancedTrakitQuery
Content-Type: application/json; charset=utf-8

    {"trakitField":"SITE_ALTERNATE_ID",
     "asGroup":"Permits",
     "asTypes":"ONLINE RESIDENTIAL ROOF REPLACEMENT",
     "asDateField":"ISSUED",
     "asFromDate":"07/22/2026",
     "asToDate":"08/22/2026",
     "asCacheGUID":"<any GUID>"}

Returns `{"d":"<json-string>"}` — double-encoded; parse twice. Rows:
`bsActivityNo` (permit #), `bsAddress`, `bsSiteAPN`, `bsActivityRecordID`,
`bsActivityLocRecID`, `psActivityGroup`.

Valid `asDateField`: APPLIED, APPROVED, **ISSUED**, FINALED, EXPIRED.
No result cap observed here (unlike the HTML UI, which hard-caps at 100).

### 2. Detail — per permit

GET https://edc-trk.aspgov.com/etrakit/Search/permit.aspx?activityNo=<PERMIT_NO>

Plain GET, no session/VIEWSTATE. Parse `#divSearchDetails`.

## Fields available

From detail page (Permit Info + Site Info tabs):
- Permit #, Type, Subtype, Short Description, Status
- Applied / Approved / **Issued** / Finaled / Expiration dates
- Additional Details (free-text staff notes — rich work description)
- Address, City/State/Zip, Site APN, Subdivision, Tract, Block, Lot, Lot Sq. Ft.
- Linked Activities

## NOT available anonymously

- **Valuation** — string "valuation" appears zero times anywhere on the page.
- **Contractor name / CSLB license** — the Contacts, Fees, Inspections,
  Chronology, Conditions and Reviews tabs exist in the page template but are
  NOT rendered for anonymous users. Only Permit Info + Site Info render.

## Gotchas (verified)

- `asTypes` is EXACT MATCH, one type per request. No wildcard (`%` -> 0 results).
- Comma-joining types SILENTLY BREAKS both the type and date filters:
  2-day window returned 1710 rows vs 4 for a single type. Never comma-join.
- `asGroup` must be `"Permits"` (the UI label), not `"permit"`.
- `GetTrakitTypes` with `asGroup=permit` returns only the 6 self-service
  "ONLINE ..." types, but AdvancedTrakitQuery accepts any real type name
  (RESIDENTIAL, COMMERCIAL, RESIDENTIAL GRADING, RESIDENTIAL ACCESSORY
  STRUCTURE all verified). Full type universe must be enumerated separately.
- Permit numbers are sequential (0393438, 0393439, ...). Useful as a sanity
  check, but NOT a substitute for the ISSUED index: a permit applied months
  ago can be issued today.

## Obstacles

- No CAPTCHA anywhere.
- No auth required for search or detail.
- No robots.txt (404) — nothing disallowed.
- Site is ASP.NET WebForms + Telerik; HTML UI search caps at 100 results and
  cannot search by ISSUED at all. The JSON service avoids both limits.

## Sample volumes (issued, 2026-07-22 .. 2026-08-22)

| Type | Count |
|---|---|
| ONLINE RESIDENTIAL ROOF REPLACEMENT | 93 |
| RESIDENTIAL | 93 |
| ONLINE RESIDENTIAL SOLAR | 47 |
| COMMERCIAL | 15 |
| RESIDENTIAL ACCESSORY STRUCTURE | 8 |
| RESIDENTIAL GRADING | 1 |

## Open questions for Phase 2

1. Valuation + contractor/CSLB are not publicly exposed. Need a decision.
2. Full permit-type list must be enumerated.
