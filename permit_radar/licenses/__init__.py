"""State contractor-license sources, keyed by two-letter state code.

A county adapter says which state it is in (``Source.state``); the
``match-licenses`` command uses that to pick the license source here.
"""

from .cslb import CslbSource

REGISTRY = {
    CslbSource.state: CslbSource,
}


def get_license_source(state):
    try:
        return REGISTRY[state]()
    except KeyError:
        known = ", ".join(sorted(REGISTRY)) or "none"
        raise SystemExit("no contractor-license source for state {!r} "
                         "(known: {})".format(state, known))
