"""El Dorado County, CA -- eTRAKiT portal (CentralSquare, hosted on aspgov.com).

Data path, in two steps:

1. Index. ``GISServices.asmx/AdvancedTrakitQuery`` is a public JSON endpoint
   behind the portal's map. Unlike the HTML search it can filter on ISSUED
   date and it does not cap results at 100. It answers with permit number,
   address and APN.

2. Detail. ``Search/permit.aspx?activityNo=<permit_no>`` is a plain GET that
   renders the whole Permit Info and Site Info panel. No VIEWSTATE round-trip
   needed.

Two constraints drive the shape of this module:

* ``asTypes`` is an exact-match, single-value parameter. Comma-joining type
  names does not widen the query, it silently *breaks* it -- a two-day window
  returned 1710 rows instead of 4, ignoring both the type and the date filter.
  So we issue one request per permit type and never join.
* Because of that, we need the list of type names up front. The HTML search's
  print view yields 100 permits per search including their type, which is what
  ``discover_types`` sweeps. That view truncates long names to 30 characters,
  so truncated names are resolved against a detail page before use.

Valuation, contractor name and CSLB number are not published anywhere on this
portal for anonymous users; the Contacts and Fees tabs simply do not render.
Those columns stay NULL for this county.
"""

from __future__ import annotations

import datetime as _dt
import html as _html
import json
import re

from .base import IssuedRecord, Source

BASE = "https://edc-trk.aspgov.com/etrakit/"
SEARCH_URL = BASE + "Search/permit.aspx"
PRINT_URL = BASE + "PermitListPrint.aspx"
API_URL = BASE + "Map2/Services/GISServices.asmx/AdvancedTrakitQuery"
DETAIL_URL = SEARCH_URL + "?activityNo={}"

# Any GUID works; the service uses it only to bucket cached results per client.
_CACHE_GUID = "00000000-0000-0000-0000-000000000000"

_HIDDEN_RE = re.compile(r'<input type="hidden" name="([^"]+)"[^>]*value="([^"]*)"')
_PRINT_PAIR_RE = re.compile(
    r"font-weight: bold;'>([^<]+)</span></td><td[^>]*><span[^>]*>(.*?)</td>",
    re.S,
)
_TAG_RE = re.compile(r"<[^>]+>")


def _text(fragment):
    """Strip tags and entities from an HTML fragment, collapsing whitespace."""
    if fragment is None:
        return ""
    plain = _TAG_RE.sub("", fragment)
    plain = _html.unescape(plain).replace("\xa0", " ")
    return re.sub(r"[ \t]+", " ", plain).strip()


def _label(html_text, suffix, tag="span"):
    """Read an ASP.NET label by the stable tail of its element id.

    Matching on the suffix rather than the full id keeps the parser working
    when the auto-generated ctl07/ctl08 container index shifts.
    """
    match = re.search(
        r'id="[^"]*' + re.escape(suffix) + r'"[^>]*>(.*?)</' + tag + ">",
        html_text,
        re.S,
    )
    return _text(match.group(1)) if match else ""


class ElDoradoSource(Source):
    county = "el_dorado"
    display_name = "El Dorado County, CA"

    # -- session ------------------------------------------------------------

    def _ensure_session(self):
        """The portal 503s every request made without its cookies."""
        self.session.warm_up(BASE)

    # -- step 1: the issued index ------------------------------------------

    def list_issued(self, start, end):
        """Yield permits with an ISSUED date in [start, end], one type at a time."""
        self._ensure_session()
        from .. import db

        types = db.load_types(self.conn, self.county)
        if not types:
            raise SystemExit(
                "No permit types known for El Dorado County. "
                "Run 'discover-types' first."
            )

        seen = set()
        for name in types:
            rows = self._query_issued(name, start, end)
            self.log("  {}: {}".format(name, len(rows)))
            for row in rows:
                permit_no = (row.get("bsActivityNo") or "").strip()
                if not permit_no or permit_no in seen:
                    continue
                seen.add(permit_no)
                yield IssuedRecord(
                    permit_no=permit_no,
                    address=(row.get("bsAddress") or "").strip() or None,
                    apn=(row.get("bsSiteAPN") or "").strip() or None,
                    permit_type=name,
                    extra={"record_id": row.get("bsActivityRecordID")},
                )

    def _query_issued(self, permit_type, start, end):
        if "," in permit_type:
            # Guard rail: a comma silently disables both filters server-side.
            raise ValueError(
                "refusing to query a comma-joined type name: {!r}".format(permit_type)
            )
        payload = json.dumps({
            # SITE_APN (the PARCELS geo type) is what makes the service
            # populate bsSiteAPN; the ADDRESSES variant returns it empty.
            "trakitField": "SITE_APN",
            "asGroup": "Permits",
            "asTypes": permit_type,
            "asDateField": "ISSUED",
            "asFromDate": _fmt(start),
            "asToDate": _fmt(end),
            "asCacheGUID": _CACHE_GUID,
        })
        response = self.session.post_json(API_URL, payload)

        from .. import db
        db.store_raw(self.conn, self.county, "issued_index", API_URL,
                     response.text, request_body=payload)

        return _unwrap(response.text)

    # -- step 2: permit detail ---------------------------------------------

    def fetch_detail(self, permit_no):
        self._ensure_session()
        url = DETAIL_URL.format(permit_no)
        response = self.session.get(url)

        from .. import db
        db.store_raw(self.conn, self.county, "permit_detail", url, response.text)

        return self.parse_detail(response.text, url)

    def parse_detail(self, html_text, url=None):
        """Map a detail page onto the normalised permit fields."""
        city, state, postal = _split_city_state_zip(
            _label(html_text, "lblSiteCityStateZip")
        )
        address = _label(html_text, "hlSiteAddress", tag="a")

        return {
            "permit_type": _label(html_text, "lblPermitType"),
            "permit_subtype": _label(html_text, "lblPermitSubtype"),
            "status": _label(html_text, "lblPermitStatus"),
            "applied_date": self.iso_date(_label(html_text, "lblPermitAppliedDate")),
            "approved_date": self.iso_date(_label(html_text, "lblPermitApprovedDate")),
            "issued_date": self.iso_date(_label(html_text, "lblPermitIssuedDate")),
            "finaled_date": self.iso_date(_label(html_text, "lblPermitFinaledDate")),
            "expiration_date": self.iso_date(
                _label(html_text, "lblPermitExpirationDate")
            ),
            "description": _label(html_text, "lblPermitDesc"),
            "notes": _label(html_text, "lblPermitNotes"),
            "site_address": address,
            "site_city": city,
            "site_state": state,
            "site_zip": postal,
            "site_apn": "",           # supplied by the index, not the page
            "subdivision": _label(html_text, "lblSiteSubdivision"),
            "tract": _label(html_text, "lblSiteTract"),
            "block": _label(html_text, "lblSiteBlock"),
            "lot": _label(html_text, "lblSiteLotNo"),
            "section_twp_rng": _label(html_text, "lblSectionTwpRng"),
            "lot_sq_ft": _label(html_text, "lblSiteLotSqFt"),
            "total_sq_ft": _label(html_text, "lblTSquare"),
            "valuation": None,        # not published by this county
            "contractor_name": None,
            "cslb_license": None,
            "source_url": url,
        }

    # -- type catalogue -----------------------------------------------------

    def discover_types(self, lookback_days=180, step_days=3):
        """Sweep the HTML search to learn which permit types are in use.

        Each sweep is one search postback plus one fetch of the print view,
        which renders all 100 matched permits at once. Stepping the APPLIED
        cut-off forward walks through the calendar a hundred permits at a time.
        """
        self._ensure_session()
        from .. import db

        today = _dt.date.today()
        found = {}          # type name -> a permit number that has it
        cursor = today - _dt.timedelta(days=lookback_days)

        while cursor <= today:
            records = self._sweep(cursor)
            for rec in records:
                name = rec.get("PermitType", "").strip()
                if name and name not in found:
                    found[name] = rec.get("PERMIT_NO", "").strip()
            self.log("  applied>={}: {} rows, {} types so far".format(
                _fmt(cursor), len(records), len(found)))
            cursor += _dt.timedelta(days=step_days)

        resolved = self._resolve_truncated(found)
        db.save_types(self.conn, self.county, resolved)
        self.conn.commit()
        return sorted(resolved)

    def _sweep(self, since):
        """One APPLIED>=date search, read back through the printable list view."""
        page = self.session.get(SEARCH_URL, cache=False)
        fields = dict(_HIDDEN_RE.findall(page.text))
        fields.update({
            "ctl00$cplMain$ddSearchBy": "Permit_Main.APPLIED",
            "ctl00$cplMain$ddSearchOper": "AT LEAST",
            "ctl00$cplMain$txtSearchString": _fmt(since),
            "__EVENTTARGET": "ctl00$cplMain$btnSearch",
            "__EVENTARGUMENT": "",
        })
        self.session.post_form(SEARCH_URL, fields, cache=False, referer=SEARCH_URL)

        # The print view renders the full result set, not just page 1 of 10.
        printed = self.session.get(PRINT_URL, cache=False)

        from .. import db
        db.store_raw(self.conn, self.county, "type_sweep", PRINT_URL, printed.text)

        return _parse_print_view(printed.text)

    def _resolve_truncated(self, found):
        """Expand names the print view clipped, e.g. RESIDENTIAL ACCESSORY STRUCTUR...

        asTypes is exact-match, so a clipped name would silently return
        nothing. One detail fetch per clipped name gives the real string.
        """
        resolved = set()
        for name, permit_no in sorted(found.items()):
            if not name.endswith("...") or not permit_no:
                resolved.add(name)
                continue
            detail = self.fetch_detail(permit_no)
            full = (detail.get("permit_type") or "").strip()
            if full and not full.endswith("..."):
                self.log("  resolved {!r} -> {!r}".format(name, full))
                resolved.add(full)
            else:
                self.log("  could not resolve truncated type {!r}".format(name))
        return resolved


# -- module helpers ---------------------------------------------------------

def _fmt(value):
    """Format a date the way the portal expects: MM/DD/YYYY."""
    if isinstance(value, (_dt.date, _dt.datetime)):
        return value.strftime("%m/%d/%Y")
    return str(value)


def _unwrap(body):
    """Unwrap the service's double-encoded payload: {"d": "<json string>"}."""
    try:
        outer = json.loads(body)
    except ValueError:
        return []
    inner = outer.get("d")
    if isinstance(inner, list):
        return inner
    if not inner:
        return []
    try:
        parsed = json.loads(inner)
    except ValueError:
        return []
    return parsed if isinstance(parsed, list) else []


def _parse_print_view(html_text):
    """Turn PermitListPrint.aspx into a list of dicts, one per permit."""
    records, current = [], None
    for label, value in _PRINT_PAIR_RE.findall(html_text):
        label = label.strip()
        if label == "PERMIT_NO":
            if current:
                records.append(current)
            current = {}
        if current is not None:
            current[label] = _text(value)
    if current:
        records.append(current)
    return records


def _split_city_state_zip(value):
    """EL DORADO HILLS, CA, 95762 -> (EL DORADO HILLS, CA, 95762)."""
    if not value:
        return "", "", ""
    parts = [p.strip() for p in value.split(",")]
    if len(parts) >= 3:
        return parts[0], parts[1], parts[2]
    if len(parts) == 2:
        return parts[0], parts[1], ""
    return parts[0], "", ""
