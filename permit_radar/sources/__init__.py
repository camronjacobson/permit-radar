"""County source adapters.

Add a county by writing a module here that subclasses ``base.Source`` and
registering it in ``REGISTRY``.
"""

from .el_dorado import ElDoradoSource

REGISTRY = {
    ElDoradoSource.county: ElDoradoSource,
}


def get_source(name):
    try:
        return REGISTRY[name]
    except KeyError:
        known = ", ".join(sorted(REGISTRY))
        raise SystemExit(f"unknown county {name!r}; known counties: {known}")
