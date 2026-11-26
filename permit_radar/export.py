"""Turn stored permits into the CSV that actually gets sold.

The filters here are what make a generic permit dump into a trade-specific
lead list: a roofer wants reroofs, a window supplier wants remodels and new
builds. Filtering happens on permit type and subtype, with optional keyword
matching over the description and the staff notes.

A note on valuation: some rows have none (index-only rows, permits the
county recorded at $0, and counties that do not publish it). Rather than
silently drop those rows, ``--min-valuation`` only applies to rows that carry
a valuation, and the caller is told how many rows it could not judge.
"""

from __future__ import annotations

import csv
import datetime as _dt
import re

from .sources.el_dorado import MAJOR_PROJECT_TYPES

# Column order for the delivered CSV. Chosen so the columns a subcontractor
# reads first are leftmost.
EXPORT_COLUMNS = (
    "county",
    "permit_no",
    "stage",            # "applied" (not approved yet: an early lead) or "issued"
    "applied_date",
    "issued_date",
    "permit_type",
    "permit_subtype",
    "status",
    "site_address",
    "site_city",
    "site_zip",
    "site_apn",
    "description",
    "valuation",
    "contractor_name",
    "contractor_phone",
    "contractor_address",
    "cslb_license",
    "license_classes",
    "license_status",
    "license_match",
    "finaled_date",
    "expiration_date",
    "subdivision",
    "lot_sq_ft",
    "total_sq_ft",
    "notes",
    "source_url",
)

# Trade presets, tuned against El Dorado County's actual type/subtype
# taxonomy. Matching is case-insensitive substring.
#
# The distinction that matters: ``type_contains`` and ``subtype_contains`` are
# AND-ed, while ``any_contains`` matches either column. Most trades live in the
# permit *type* ("ONLINE RESIDENTIAL SOLAR"), but the two big generic buckets,
# RESIDENTIAL and COMMERCIAL, only reveal the actual job in the subtype, which
# is why those presets constrain both columns and exclude the trade-specific
# types that would otherwise flood the result.
# What the county puts in the contractor field when there is no contractor.
# Treated the same as a blank by needs_builder().
PLACEHOLDER_CONTRACTORS = {"", "NA", "N A", "N/A", "NONE", "TBD", "UNKNOWN",
                           "OWNER", "OWNER BUILDER", "OWNER-BUILDER", "O/B", "OB"}


def needs_builder(row):
    """True for a big project whose permit names no contractor.

    These are the leads for a general contractor: the owner may be building
    it themselves or may still be choosing a builder. Only rows read from the
    printable permit count; an index-only row has no contractor field at all,
    so a blank there means "not looked up", not "no contractor".
    """
    if row["data_level"] != "print":
        return False
    if (row["permit_type"] or "").upper() not in MAJOR_PROJECT_TYPES:
        return False
    name = " ".join((row["contractor_name"] or "").upper().replace(".", " ").split())
    return name in PLACEHOLDER_CONTRACTORS


PRESETS = {
    "needs-builder": {
        # For general contractors: big projects with no contractor named,
        # issued in the window or applied for in it and not issued yet.
        "types": list(MAJOR_PROJECT_TYPES),
        "date_field": "latest_date",
        "needs_builder": True,
        "description": "Big projects with no contractor named yet "
                       "(for general contractors)",
    },
    "major-projects": {
        # The early-stage list: big projects by the date they were APPLIED
        # for, issued or not. A project that is applied for but not yet
        # approved is where subcontractors and suppliers still have a shot.
        # Matches whole type names (not substrings), so the small
        # "ONLINE RESIDENTIAL ..." permits stay out.
        "types": list(MAJOR_PROJECT_TYPES),
        "date_field": "applied_date",
        "description": "Big projects (new homes, ADUs, pools, commercial...) "
                       "by application date, before approval",
    },
    "reroof": {
        # Type-only: the subtype of a solar permit is often
        # "ROOF MOUNT PV", which is not a roofing job.
        "type_contains": ["ROOF"],
        "description": "Reroofs and roof replacements",
    },
    "solar": {
        "any_contains": ["SOLAR", "PV", "ENERGY STORAGE", "RES ESS"],
        # "ESS" alone is a substring of "ACCESSORY"; keep the longer tokens.
        "exclude_types": ["THERMAL"],
        "description": "Solar PV and battery storage",
    },
    "new-residential": {
        "type_contains": ["RESIDENTIAL"],
        "subtype_contains": ["SINGLE FAMILY", "SFD", "ADU", "DWELLING",
                             "MANUFACTURED"],
        "exclude_types": ["DEMOLITION"],
        "description": "New single-family, SFD, ADU and manufactured homes",
    },
    "remodel": {
        "type_contains": ["RESIDENTIAL", "COMMERCIAL"],
        "subtype_contains": ["ALTERATION", "REPAIR", "REMODEL", "ADDITION",
                             "TENANT IMPROVEMENT", "CONVERT"],
        # Without these, every online water-heater and service-panel swap
        # arrives labelled "ALTERATION/REPAIR".
        "exclude_types": ["PLUMBING", "ELECTRICAL", "MECHANICAL", "ROOF",
                          "SOLAR", "POOL", "GRADING", "DEMOLITION",
                          "ACCESSORY"],
        "description": "Remodels, additions, tenant improvements",
    },
    "accessory-structure": {
        "type_contains": ["ACCESSORY STRUCTURE"],
        "description": "Decks, patio covers, garages, sheds, retaining walls",
    },
    "pool": {
        "type_contains": ["POOL", "SPA"],
        "description": "Pools and spas",
    },
    "mechanical": {
        "type_contains": ["MECHANICAL", "HVAC"],
        "description": "HVAC and mechanical",
    },
    "electrical": {
        "type_contains": ["ELECTRICAL"],
        "description": "Electrical, service panels, EV charging, storage",
    },
    "plumbing": {
        "type_contains": ["PLUMBING"],
        "description": "Plumbing and water heaters",
    },
    "commercial": {
        "type_contains": ["COMMERCIAL"],
        "description": "All commercial work",
    },
}


class Filter:
    """A declarative permit filter, assembled from CLI arguments or a preset."""

    def __init__(self, counties=None, issued_from=None, issued_to=None,
                 type_contains=None, subtype_contains=None, any_contains=None,
                 exclude_types=None, keywords=None, statuses=None,
                 min_valuation=None, require_issued=True, types=None,
                 date_field="issued_date", needs_builder=False):
        self.counties = [c.lower() for c in (counties or [])]
        # The date window (issued_from .. issued_to) applies to date_field:
        # the issue date for the trade lists, the application date for
        # major-projects, and for needs-builder the issue date or, for a
        # project not issued yet, the application date ("latest_date").
        if date_field not in ("issued_date", "applied_date", "latest_date"):
            raise ValueError(f"unknown date field {date_field!r}")
        self.needs_builder = needs_builder
        self.date_field = date_field
        self.issued_from = issued_from
        self.issued_to = issued_to
        self.types = {t.upper() for t in (types or [])}
        self.type_contains = [t.upper() for t in (type_contains or [])]
        self.subtype_contains = [t.upper() for t in (subtype_contains or [])]
        self.any_contains = [t.upper() for t in (any_contains or [])]
        self.exclude_types = [t.upper() for t in (exclude_types or [])]
        self.keywords = [k.lower() for k in (keywords or [])]
        self.statuses = [s.upper() for s in (statuses or [])]
        self.min_valuation = min_valuation
        self.require_issued = require_issued

        self.valuation_skipped = 0

    @classmethod
    def from_preset(cls, name, **overrides):
        try:
            preset = PRESETS[name]
        except KeyError:
            known = ", ".join(sorted(PRESETS))
            raise SystemExit(f"unknown preset {name!r}; known presets: {known}")
        params = {
            "type_contains": list(preset.get("type_contains", [])),
            "subtype_contains": list(preset.get("subtype_contains", [])),
            "any_contains": list(preset.get("any_contains", [])),
            "exclude_types": list(preset.get("exclude_types", [])),
            "types": list(preset.get("types", [])),
            "date_field": preset.get("date_field", "issued_date"),
            "needs_builder": preset.get("needs_builder", False),
        }
        for key, value in overrides.items():
            if not value:
                continue
            # A caller's --exclude-type adds to the preset's own exclusions
            # rather than replacing them.
            if key == "exclude_types":
                params["exclude_types"] = params["exclude_types"] + list(value)
            else:
                params[key] = value
        return cls(**params)

    def matches(self, row):
        ptype = (row["permit_type"] or "").upper()
        psub = (row["permit_subtype"] or "").upper()

        if self.counties and (row["county"] or "").lower() not in self.counties:
            return False

        if self.date_field == "latest_date":
            when = row["issued_date"] or row["applied_date"]
        else:
            when = row[self.date_field]
        if self.date_field in ("applied_date", "latest_date"):
            # Early-stage list: the application date must be known.
            if not when:
                return False
        elif self.require_issued and not when:
            return False
        if when:
            if self.issued_from and when < self.issued_from:
                return False
            if self.issued_to and when > self.issued_to:
                return False

        if self.statuses and (row["status"] or "").upper() not in self.statuses:
            return False

        if self.types and ptype not in self.types:
            return False

        if self.needs_builder and not needs_builder(row):
            return False

        if any(bad in ptype for bad in self.exclude_types):
            return False

        # Each constraint that was supplied must hold. type_contains and
        # subtype_contains are therefore AND-ed: "RESIDENTIAL" in the type AND
        # "ADDITION" in the subtype means an actual remodel, whereas OR-ing
        # them would return every residential permit in the county.
        if self.any_contains and not any(
            t in ptype or t in psub for t in self.any_contains
        ):
            return False
        if self.type_contains and not any(t in ptype for t in self.type_contains):
            return False
        if self.subtype_contains and not any(s in psub for s in self.subtype_contains):
            return False

        if self.keywords:
            haystack = " ".join(filter(None, (
                row["description"], row["notes"], row["permit_subtype"]
            ))).lower()
            if not any(k in haystack for k in self.keywords):
                return False

        if self.min_valuation is not None:
            value = row["valuation"]
            if value is None:
                # No job value on record; count it and keep the row.
                self.valuation_skipped += 1
            elif value < self.min_valuation:
                return False

        return True


def query(conn, filt):
    """Return matching rows, newest first (by the filter's own date)."""
    order = ("COALESCE(issued_date, applied_date)" if filt.date_field == "latest_date"
             else filt.date_field)
    rows = conn.execute(
        f"SELECT * FROM permits ORDER BY {order} DESC, permit_no DESC"
    ).fetchall()
    return [r for r in rows if filt.matches(r)]


def write_csv(rows, path):
    """Write the delivered CSV. Newlines inside notes are flattened."""
    with open(path, "w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=EXPORT_COLUMNS,
                                extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            record = {col: row[col] for col in EXPORT_COLUMNS if col != "stage"}
            record["stage"] = "issued" if row["issued_date"] else "applied"
            if record.get("notes"):
                record["notes"] = re.sub(r"\s*\r?\n\s*", " | ", record["notes"]).strip()
            if record.get("description"):
                record["description"] = record["description"].strip()
            writer.writerow(record)
    return len(rows)


def default_window(days):
    """Return (from, to) ISO dates covering the last ``days`` days inclusive."""
    today = _dt.date.today()
    return (today - _dt.timedelta(days=days)).isoformat(), today.isoformat()
