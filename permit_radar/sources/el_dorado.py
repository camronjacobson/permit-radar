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

3. Printable permit. ``custom/printpermit_edco.aspx?permitNo=<permit_no>``
   is the county's own one-page permit printout. It is public (no login,
   checked Nov 26, 2026) and it is the only place this portal shows the
   **job value** and the **contractor** (name and mailing address). It also
   carries subtype, description, applied/approved/issued dates and the
   site's city and ZIP. It has no status, staff notes or lot details.

   The page's HTML also contains owner and applicant names and addresses
   inside HTML comments: the county switched those sections off, so they
   never display. We delete every HTML comment before parsing or storing
   the page, never put the page in the response cache, and never read those
   fields. See README, "The printable permit".

The permit detail page never showed valuation or contractor to anonymous
users (its Contacts and Fees tabs do not render), so ``parse_detail`` leaves
them empty and the printable permit fills them in.

November 2026 change: the detail page and the HTML search now show the
county's login screen to anonymous visitors. We do not log in. Instead:

* ``fetch_detail`` recognises the login screen and raises
  ``DetailUnavailableError``; the fetch command then carries on in
  "index-only" mode (permit number, type, issue date, address, APN).
* ``list_issued`` asks the index one day at a time, so every permit still
  gets its exact issue date even without the detail page.
* ``KNOWN_TYPES`` seeds the permit-type list, because ``discover_types``
  depends on the HTML search and can no longer see anything.
"""

from __future__ import annotations

import datetime as _dt
import html as _html
import json
import re

from ..errors import DetailUnavailableError
from .base import IssuedRecord, Source

BASE = "https://edc-trk.aspgov.com/etrakit/"
SEARCH_URL = BASE + "Search/permit.aspx"
PRINT_URL = BASE + "PermitListPrint.aspx"
API_URL = BASE + "Map2/Services/GISServices.asmx/AdvancedTrakitQuery"
DETAIL_URL = SEARCH_URL + "?activityNo={}"
PERMIT_PRINT_URL = BASE + "custom/printpermit_edco.aspx?permitNo={}"

# Any GUID works; the service uses it only to bucket cached results per client.
_CACHE_GUID = "00000000-0000-0000-0000-000000000000"

_HIDDEN_RE = re.compile(r'<input type="hidden" name="([^"]+)"[^>]*value="([^"]*)"')
_PRINT_PAIR_RE = re.compile(
    r"font-weight: bold;'>([^<]+)</span></td><td[^>]*><span[^>]*>(.*?)</td>",
    re.S,
)
_TAG_RE = re.compile(r"<[^>]+>")
_COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
_BR_RE = re.compile(r"<br\s*/?>", re.I)

# The 35 permit types discovered on 2026-08-22, before the HTML search went
# behind the login. Used together with whatever is in the database, so a
# brand-new database (for example on a fresh GitHub Actions runner) still
# knows what to ask for.
KNOWN_TYPES = (
    "ACTIVITY DISASTER", "ACTIVITY PARCEL RESEARCH", "ACTIVITY TRPA",
    "AGRICULTURE BUILDING", "COMMERCIAL", "COMMERCIAL ELECTRICAL",
    "COMMERCIAL GRADING", "COMMERCIAL MECHANICAL", "COMMERCIAL PLUMBING",
    "COMMERCIAL SOLAR", "DOT COMMUNITY SIGNS", "DOT ENCROACHMENT",
    "DOT GRADING", "DOT OBSTRUCTION", "ONLINE RESIDENTIAL ELECTRICAL",
    "ONLINE RESIDENTIAL MECHANICAL", "ONLINE RESIDENTIAL PLUMBING",
    "ONLINE RESIDENTIAL ROOF REPLACEMENT", "ONLINE RESIDENTIAL SOLAR",
    "OPUS FOR SYMBIUM USE ONLY", "RESIDENTIAL",
    "RESIDENTIAL ACCESSORY DWELLING UNIT", "RESIDENTIAL ACCESSORY STRUCTURE",
    "RESIDENTIAL DEMOLITION", "RESIDENTIAL ELECTRICAL", "RESIDENTIAL GRADING",
    "RESIDENTIAL MANUFACTURED HOME", "RESIDENTIAL MECHANICAL",
    "RESIDENTIAL PLUMBING", "RESIDENTIAL POOL SPA", "RESIDENTIAL REPLACE",
    "RESIDENTIAL SOLAR", "RESIDENTIAL TEMPORARY", "ROOF REPLACEMENT", "TRPA",
)

# The permit types that mean a large project: new homes, ADUs, pools,
# commercial buildings and the like. These are the only types we also
# search by APPLIED date. A permit that was just applied for has not been
# approved yet, so the owner or builder is often still choosing
# subcontractors and suppliers; that is the early lead buyers pay for. The
# small "ONLINE ..." types are left out on purpose: they are issued the day
# they are applied for, so the applied list would add nothing.
MAJOR_PROJECT_TYPES = (
    "AGRICULTURE BUILDING", "COMMERCIAL", "COMMERCIAL GRADING", "RESIDENTIAL",
    "RESIDENTIAL ACCESSORY DWELLING UNIT", "RESIDENTIAL ACCESSORY STRUCTURE",
    "RESIDENTIAL DEMOLITION", "RESIDENTIAL GRADING",
    "RESIDENTIAL MANUFACTURED HOME", "RESIDENTIAL POOL SPA",
    "RESIDENTIAL REPLACE",
)

# Index answers for days at least this old are final, so they may be cached.
# Anything more recent is always asked fresh: the county may still be issuing.
_SETTLED_AFTER_DAYS = 7


def is_detail_page(html_text):
    """True if the page actually contains a permit, not a login screen."""
    return "lblPermitType" in html_text


def strip_comments(html_text):
    """Delete every HTML comment.

    On the printable permit the county hides the owner and applicant
    sections by commenting them out. Removing all comments first means those
    names and addresses are never parsed, stored or cached by us.
    """
    return _COMMENT_RE.sub("", html_text)


def is_permit_print(html_text):
    """True if this is the printable-permit page (filled in or not).

    False for a login screen, an error page or anything else, which means
    the page is no longer public and the run should stop asking for it.
    """
    return 'id="lblPermitTypeValue"' in html_text


def _span_lines(html_text, element_id):
    """The text lines of one <span id=...>, split where the page has <br>."""
    match = re.search(r'id="' + re.escape(element_id) + r'"[^>]*>(.*?)</span>',
                      html_text, re.S)
    if not match:
        return []
    lines = (_text(part) for part in _BR_RE.split(match.group(1)))
    return [line for line in lines if line]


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
    state = "CA"

    # -- session ------------------------------------------------------------

    def _ensure_session(self):
        """The portal 503s every request made without its cookies."""
        self.session.warm_up(BASE)

    # -- step 1: the issued index ------------------------------------------

    def list_issued(self, start, end):
        """Yield permits with an ISSUED date in [start, end], every type."""
        from .. import db
        types = sorted(set(db.load_types(self.conn, self.county))
                       | set(KNOWN_TYPES))
        return self._list_by_date("ISSUED", start, end, types)

    def list_applied(self, start, end):
        """Yield big-project permits APPLIED for in [start, end].

        Same public index, asked about the application date instead. Only
        MAJOR_PROJECT_TYPES are asked, which keeps it to about 90 requests
        for a week.
        """
        return self._list_by_date("APPLIED", start, end, MAJOR_PROJECT_TYPES)

    def _list_by_date(self, date_field, start, end, types):
        """Yield one record per permit whose ``date_field`` is in [start, end].

        For each type we first ask about the whole window. If that type had
        any permits, we ask again one day at a time so each permit gets its
        exact date (the index itself does not return a date).
        """
        self._ensure_session()
        seen = set()
        for name in types:
            rows = self._query(name, start, end, date_field)
            self.log("  {}: {}".format(name, len(rows)))
            if not rows:
                continue
            for day, day_rows in self._split_by_day(name, start, end, rows,
                                                    date_field):
                for row in day_rows:
                    permit_no = (row.get("bsActivityNo") or "").strip()
                    if not permit_no or permit_no in seen:
                        continue
                    seen.add(permit_no)
                    iso_day = day.isoformat() if day else None
                    yield IssuedRecord(
                        permit_no=permit_no,
                        address=(row.get("bsAddress") or "").strip() or None,
                        apn=(row.get("bsSiteAPN") or "").strip() or None,
                        permit_type=name,
                        issued_date=iso_day if date_field == "ISSUED" else None,
                        applied_date=iso_day if date_field == "APPLIED" else None,
                        extra={"record_id": row.get("bsActivityRecordID")},
                    )

    def _split_by_day(self, permit_type, start, end, window_rows,
                      date_field="ISSUED"):
        """Yield (day, rows) pairs covering every permit in the window.

        A one-day window needs no extra requests. Any permit the daily
        queries somehow miss is still yielded, with day=None, so nothing
        found in the window is ever dropped.
        """
        start, end = _as_date(start), _as_date(end)
        if start == end:
            yield start, window_rows
            return
        dated = set()
        day = start
        while day <= end:
            day_rows = self._query(permit_type, day, day, date_field)
            dated.update((r.get("bsActivityNo") or "").strip() for r in day_rows)
            yield day, day_rows
            day += _dt.timedelta(days=1)
        leftovers = [r for r in window_rows
                     if (r.get("bsActivityNo") or "").strip() not in dated]
        if leftovers:
            self.log("  {}: {} permits had no single {} day".format(
                permit_type, len(leftovers), date_field.lower()))
            yield None, leftovers

    def _query_issued(self, permit_type, start, end):
        return self._query(permit_type, start, end, "ISSUED")

    def _query(self, permit_type, start, end, date_field):
        """One index request. ``date_field`` is "ISSUED" or "APPLIED"."""
        if date_field not in ("ISSUED", "APPLIED"):
            raise ValueError("unknown date field {!r}".format(date_field))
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
            "asDateField": date_field,
            "asFromDate": _fmt(start),
            "asToDate": _fmt(end),
            "asCacheGUID": _CACHE_GUID,
        })
        settled = _dt.date.today() - _dt.timedelta(days=_SETTLED_AFTER_DAYS)
        response = self.session.post_json(API_URL, payload,
                                          cache=_as_date(end) <= settled)

        from .. import db
        db.store_raw(self.conn, self.county, date_field.lower() + "_index", API_URL,
                     response.text, request_body=payload)

        return _unwrap(response.text)

    # -- step 2: permit detail ---------------------------------------------

    def detail_url(self, permit_no):
        return DETAIL_URL.format(permit_no)

    def fetch_detail(self, permit_no):
        self._ensure_session()
        url = self.detail_url(permit_no)
        response = self.session.get(url)

        if not is_detail_page(response.text):
            # A login screen, not a permit. Make sure it is never cached or
            # stored, so the real page is fetched if the county reopens it.
            self.session.forget("GET", url)
            raise DetailUnavailableError(
                "El Dorado County returned its login screen instead of permit "
                "{}; detail pages are not public right now.".format(permit_no))

        from .. import db
        db.store_raw(self.conn, self.county, "permit_detail", url, response.text)

        return self.parse_detail(response.text, url)

    def parse_detail(self, html_text, url=None):
        """Map a detail page onto the normalised permit fields."""
        if not is_detail_page(html_text):
            raise DetailUnavailableError("page at {} is not a permit".format(url))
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
            "valuation": None,        # not on this page; see parse_print
            "contractor_name": None,
            "cslb_license": None,
            "source_url": url,
            "data_level": "detail",
        }

    # -- step 3: the printable permit --------------------------------------

    supports_print = True

    def print_url(self, permit_no):
        return PERMIT_PRINT_URL.format(permit_no)

    def fetch_print(self, permit_no):
        """Fetch and parse one printable permit.

        Returns the parsed fields, or None if the county has no such permit.
        Raises DetailUnavailableError if the page is no longer public.
        """
        self._ensure_session()
        url = self.print_url(permit_no)
        # cache=False: the response cache saves pages exactly as received,
        # hidden owner sections included. Only the stripped copy is kept.
        response = self.session.get(url, cache=False)
        html_text = strip_comments(response.text)

        if not is_permit_print(html_text):
            raise DetailUnavailableError(
                "El Dorado County's printable permit page did not come back "
                "for {}; it may no longer be public.".format(permit_no))

        values = self.parse_print(html_text, url)
        if values is None:
            return None

        from .. import db
        db.store_raw(self.conn, self.county, "permit_print", url, html_text)
        return values

    def parse_print(self, html_text, url=None):
        """Map a printable permit onto the normalised permit fields.

        Returns None when the page is the empty template the county serves
        for a permit number it does not have.
        """
        html_text = strip_comments(html_text)
        if not is_permit_print(html_text):
            raise DetailUnavailableError("page at {} is not a printable permit"
                                         .format(url))

        def one(element_id):
            return " ".join(_span_lines(html_text, element_id))

        permit_type = one("lblPermitTypeValue")
        if not permit_type:
            return None

        site = _span_lines(html_text, "lblSiteAddressValue")
        city, state, postal = _split_print_city_line(site[1] if len(site) > 1 else "")

        return {
            "permit_type": permit_type,
            "permit_subtype": one("lblPermitSubType"),
            "applied_date": self.iso_date(one("lblAppliedDate")),
            "approved_date": self.iso_date(one("lblApprovedDate")),
            "issued_date": self.iso_date(one("lblIssuedDate")),
            "description": one("lblUseType"),
            "site_address": site[0] if site else "",
            "site_city": city,
            "site_state": state,
            "site_zip": postal,
            "site_apn": one("lblSiteAPNValue"),
            "valuation": _money(one("lblValuation")),
            # Upper-cased: on online permits the contractor types these in
            # themselves ("jeff imboden"); everything else is upper case.
            "contractor_name": one("lblContractorNameValue").upper(),
            "contractor_address": ", ".join(
                _span_lines(html_text, "lblContractorAddressValue")).upper(),
            "source_url": url,
            "data_level": "print",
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

        if not found:
            # Since Nov 2026 the search sits behind a login and shows nothing.
            # Keep the types we already know rather than pretending success.
            known = sorted(set(db.load_types(self.conn, self.county))
                           | set(KNOWN_TYPES))
            self.log("  WARNING: the county's search returned no permits at "
                     "all. It may now require a login. Keeping the existing "
                     "type list ({} types).".format(len(known)))
            return known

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
            try:
                detail = self.fetch_detail(permit_no)
            except DetailUnavailableError:
                detail = {}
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


def _as_date(value):
    """Accept a date, a datetime or an ISO string; return a date."""
    if isinstance(value, _dt.datetime):
        return value.date()
    if isinstance(value, _dt.date):
        return value
    return _dt.date.fromisoformat(str(value))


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


def _money(value):
    """'297633.96' -> 297633.96. Blank or zero -> None.

    The county records $0 on permits that have no job value (fire rebuild
    fee waivers, demolitions); a zero would read as a real $0 job.
    """
    try:
        amount = float(str(value).replace("$", "").replace(",", "").strip())
    except ValueError:
        return None
    return amount if amount > 0 else None


_PRINT_CITY_RE = re.compile(r"^(.*?),?\s+([A-Z]{2})\s+(\d{5}(?:-\d{4})?)$")


def _split_print_city_line(value):
    """SHINGLE SPRINGS, CA 95682 -> (SHINGLE SPRINGS, CA, 95682)."""
    match = _PRINT_CITY_RE.match((value or "").strip())
    if not match:
        return (value or "").strip(), "", ""
    return match.group(1).strip().rstrip(","), match.group(2), match.group(3)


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
