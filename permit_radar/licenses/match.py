"""Match a permit's contractor (name and mailing address) to a state license.

Shared by every state. Built to prefer no answer over a wrong one: a phone
number for the wrong company is worse for a customer than a blank.

Rules, in order (``Match.method`` records which one was used):

1. ``name+zip``  The business name matches, and so does the ZIP code.
2. ``name``      The business name matches exactly one license in the
                 state, but the ZIP differs (often a company that moved or
                 uses another office). Likely right; shown as such.
3. ``person+zip`` A sole owner's "FIRST LAST" matches and the ZIP agrees.
                 People's names repeat, so this one always needs the ZIP.
4. ``address``   No name match, but exactly one license has the same street
                 number, street name and ZIP (typically a "doing business
                 as" name on the permit).

When several licenses fit and the ZIP, then the exact spelling, then being
in good standing do not narrow it to one, there is no match.

Names are compared after normalising: upper case, "&" -> "AND",
punctuation removed, and endings like INC, LLC, CORP dropped, so
"Folsom Lake Heating & Air" matches "FOLSOM LAKE HEATING & AIR LLC". A
"DBA ..." part is tried both ways: "NRG PROS INC DBA E D LLOYD ROOFING"
is looked up as "NRG PROS" and as "E D LLOYD ROOFING".
"""

from __future__ import annotations

import collections
import re

_SUFFIXES = {"INC", "INCORPORATED", "LLC", "CORP", "CORPORATION", "CO", "COMPANY",
             "LTD", "LIMITED", "LP", "LLP", "PC", "THE"}
_DBA_RE = re.compile(r"\bD\s*/?\s*B\s*/?\s*A\b")
_ZIP_RE = re.compile(r"\b(\d{5})(?:-\d{4})?\b")
_STREET_RE = re.compile(r"\s*(\d+)\s+([A-Z0-9]+)")


def name_key(name):
    """Normalise a business name for comparison."""
    text = (name or "").upper().replace("&", " AND ")
    text = re.sub(r"[^A-Z0-9 ]", " ", text)
    text = re.sub(r"\bL L C\b", "LLC", text)
    words = [w for w in text.split() if w not in _SUFFIXES]
    return " ".join(words)


def name_keys(name):
    """Every key to try for a name: the whole name, and each side of a DBA."""
    upper = (name or "").upper()
    parts = [upper] + _DBA_RE.split(upper) if _DBA_RE.search(upper) else [upper]
    keys = []
    for part in parts:
        key = name_key(part)
        if key and key not in keys:
            keys.append(key)
    return keys


def exact_key(name):
    """Upper case, single spaces, nothing else: used only to break ties."""
    return " ".join((name or "").upper().split())


def zip_of(address):
    """The last 5-digit ZIP in an address line, or ''."""
    found = _ZIP_RE.findall(address or "")
    return found[-1] if found else ""


def street_key(address):
    """'5025 FLYING C ROAD, ...' -> '5025 FLYING'. '' for P.O. boxes."""
    match = _STREET_RE.match((address or "").upper())
    return "{} {}".format(match.group(1), match.group(2)) if match else ""


class Match:
    __slots__ = ("record", "method")

    def __init__(self, record, method):
        self.record = record
        self.method = method

    def __repr__(self):
        return "<Match {} via {}>".format(self.record.license_no, self.method)


class Matcher:
    """An in-memory index of one state's licenses."""

    def __init__(self, records):
        self.by_name = collections.defaultdict(list)
        self.by_person = collections.defaultdict(list)
        self.by_street = collections.defaultdict(list)
        self.count = 0
        for record in records:
            self.count += 1
            for name in (record.business_name,) + record.other_names:
                for key in name_keys(name):
                    bucket = self.by_name[key]
                    if record not in bucket:
                        bucket.append(record)
            if record.person_name:
                self.by_person[name_key(record.person_name)].append(record)
            street = street_key(record.address)
            if street and record.zip:
                self.by_street[(street, record.zip)].append(record)

    def match(self, contractor_name, contractor_address=""):
        """Return a Match, or None when there is no single safe answer."""
        if not (contractor_name or "").strip():
            return None
        postal = zip_of(contractor_address)

        candidates = []
        for key in name_keys(contractor_name):
            for record in self.by_name.get(key, ()):
                if record not in candidates:
                    candidates.append(record)
        if candidates:
            same_zip = [r for r in candidates if postal and r.zip == postal]
            if same_zip:
                one = _narrow(same_zip, contractor_name)
                return Match(one, "name+zip") if one else None
            if len(candidates) == 1:
                return Match(candidates[0], "name")
            return None          # same name, several companies, no ZIP to tell

        if postal:
            people = [r for r in self.by_person.get(name_key(contractor_name), ())
                      if r.zip == postal]
            one = _narrow(people, contractor_name)
            if one:
                return Match(one, "person+zip")

            street = street_key(contractor_address)
            if street:
                same = self.by_street.get((street, postal), [])
                if len(same) == 1:
                    return Match(same[0], "address")
        return None


def _narrow(records, contractor_name):
    """Pick one of several equally good candidates, or None."""
    if len(records) == 1:
        return records[0]
    if not records:
        return None
    exact = exact_key(contractor_name)
    spelled = [r for r in records
               if exact in {exact_key(n) for n in (r.business_name,) + r.other_names}]
    if len(spelled) == 1:
        return spelled[0]
    pool = spelled or records
    clear = [r for r in pool if (r.status or "").upper() == "CLEAR"]
    if len(clear) == 1:
        return clear[0]
    return None
