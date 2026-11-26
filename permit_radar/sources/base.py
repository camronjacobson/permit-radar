"""The contract every county adapter implements.

Counties differ wildly in transport (eTRAKiT SOAP-ish JSON here, Accela REST
next) but agree on the shape of the answer: which permits were issued in a
window, and what does each one say. Keeping that contract narrow is what makes
adding Placer a matter of writing one module.
"""

from __future__ import annotations

import datetime as _dt


class IssuedRecord:
    """A permit the index says was issued in the requested window.

    Cheap to obtain and sufficient to decide whether the detail page is worth
    fetching. ``extra`` carries whatever the index gave us for free.
    """

    __slots__ = ("permit_no", "address", "apn", "permit_type", "issued_date",
                 "applied_date", "extra")

    def __init__(self, permit_no, address=None, apn=None, permit_type=None,
                 issued_date=None, applied_date=None, extra=None):
        self.permit_no = permit_no
        self.address = address
        self.apn = apn
        self.permit_type = permit_type
        # ISO dates (YYYY-MM-DD) when the index can pin them to a single day.
        # A record from the issued search has issued_date; one from the
        # applied search (early-stage leads) has applied_date instead.
        self.issued_date = issued_date
        self.applied_date = applied_date
        self.extra = extra or {}

    def index_values(self, source_url=None):
        """The permit fields this index record can fill on its own.

        Used when the detail page is unavailable ("index-only" mode).
        """
        return {
            "permit_type": self.permit_type,
            "issued_date": self.issued_date,
            "applied_date": self.applied_date,
            "site_address": self.address,
            "site_apn": self.apn,
            "source_url": source_url,
            "data_level": "index",
        }

    def __repr__(self):
        return f"<IssuedRecord {self.permit_no} {self.permit_type or ''}>"


class Source:
    """Base class for a county permit source."""

    #: short slug, used as the ``county`` value everywhere in storage
    county = None
    #: human-readable name for logs and CSV output
    display_name = None
    #: two-letter state code. Picks the contractor-license source used by
    #: match-licenses (licenses/__init__.py), so a new county in a state we
    #: already cover gets license matching for free.
    state = None

    def __init__(self, session, conn, log=None):
        self.session = session
        self.conn = conn
        self.log = log or (lambda msg: None)

    # -- to implement -------------------------------------------------------

    def discover_types(self, lookback_days=180):
        """Return the set of permit type names currently in use."""
        raise NotImplementedError

    def list_issued(self, start, end):
        """Yield ``IssuedRecord`` for permits issued between two dates."""
        raise NotImplementedError

    def list_applied(self, start, end):
        """Yield ``IssuedRecord`` for big projects APPLIED for between two
        dates (early-stage leads). Optional: counties that cannot do this
        simply do not override it."""
        raise NotImplementedError(
            "{} cannot search by applied date".format(self.display_name))

    def fetch_detail(self, permit_no):
        """Fetch and parse one permit. Returns a dict keyed by db.PERMIT_FIELDS."""
        raise NotImplementedError

    def detail_url(self, permit_no):
        """Link to the permit on the county's own site, if there is one."""
        return None

    #: True if the county has a second public page per permit that fills in
    #: fields the detail page lacks (El Dorado: the printable permit, with
    #: job value and contractor).
    supports_print = False

    def fetch_print(self, permit_no):
        """Fetch and parse the printable permit. Returns a dict keyed by
        db.PERMIT_FIELDS, or None if the county has no such permit."""
        raise NotImplementedError

    # -- helpers ------------------------------------------------------------

    @staticmethod
    def iso_date(value):
        """Normalise a portal date string to ISO-8601, or None.

        Accepts the M/D/YYYY that eTRAKiT emits and the MM/DD/YYYY it expects
        back. Returns None for blanks so SQLite stores a real NULL.
        """
        if not value:
            return None
        text = str(value).strip()
        if not text:
            return None
        # Drop any trailing time component.
        text = text.split(" ")[0]
        for fmt in ("%m/%d/%Y", "%Y-%m-%d", "%m-%d-%Y"):
            try:
                return _dt.datetime.strptime(text, fmt).date().isoformat()
            except ValueError:
                continue
        return None
