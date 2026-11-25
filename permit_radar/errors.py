"""Exception types that carry a clear operator-facing meaning."""


class PermitRadarError(Exception):
    """Base class for all Permit Radar failures."""


class BlockedError(PermitRadarError):
    """The remote site is refusing automated access.

    Raised on CAPTCHA challenges, login walls and WAF blocks. The scraper
    always stops on this rather than attempting to work around it.
    """


class ParseError(PermitRadarError):
    """A page was fetched but did not have the shape we expect.

    Usually means the county changed their portal markup.
    """


class DetailUnavailableError(PermitRadarError):
    """A permit's detail page came back without permit data.

    Since about November 2026 El Dorado County shows its login screen instead
    of the permit. We never log in to get around that; the fetch switches to
    "index-only" mode and keeps the fields the public index still provides.
    """
