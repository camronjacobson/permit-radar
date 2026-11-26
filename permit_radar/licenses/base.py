"""The contract every state contractor-license source implements.

Permits name a contractor; the state licensing board knows that contractor's
license number, phone, status and trade classifications. A license source is
per *state*, not per county: every California county shares the CSLB, so
adding Placer County needs no license work at all. A county adapter just
declares ``state = "CA"`` (see sources/base.py).

To add a state: subclass ``LicenseSource``, implement ``download`` and
``read``, and register it in licenses/__init__.py. Matching (match.py) is
shared and does not change.
"""

from __future__ import annotations


class LicenseRecord:
    """One contractor license, in the shape the matcher understands."""

    __slots__ = ("license_no", "business_name", "other_names", "person_name",
                 "address", "city", "zip", "phone", "status", "classifications",
                 "expires")

    def __init__(self, license_no, business_name, other_names=(), person_name=None,
                 address="", city="", zip="", phone="", status="",
                 classifications="", expires=None):
        self.license_no = license_no
        self.business_name = business_name
        # Other names the business is known by (e.g. a full legal name).
        self.other_names = tuple(n for n in other_names if n)
        # For a sole owner, the person's name as "FIRST LAST". People's names
        # collide far more than business names, so the matcher only accepts
        # a match on it when the ZIP code agrees too.
        self.person_name = person_name
        self.address = address
        self.city = city
        self.zip = zip
        self.phone = phone
        self.status = status
        self.classifications = classifications
        self.expires = expires          # ISO date or None

    def __repr__(self):
        return "<LicenseRecord {} {}>".format(self.license_no, self.business_name)


class LicenseSource:
    """Base class for a state contractor-license source."""

    #: two-letter state code, matched against Source.state
    state = None
    #: human-readable name for logs and the README
    display_name = None
    #: how many days a downloaded file is reused before fetching a new one
    max_age_days = 7

    def download(self, session, path):
        """Fetch the current statewide license file and write it to ``path``."""
        raise NotImplementedError

    def read(self, path):
        """Yield a LicenseRecord for every license in the downloaded file."""
        raise NotImplementedError

    def describe_class(self, code):
        """Plain-English name of a license classification code, or ''."""
        return ""
