"""California: the Contractors State License Board (CSLB) License Master file.

The CSLB publishes every active or renewable license as one free statewide
CSV ("Master List of All Contractors", Data Portal), updated daily:
https://www.cslb.ca.gov/onlineservices/dataportal/ContractorList

It is an ASP.NET page: choose "License Master" in a dropdown (one postback),
then press the CSV link (a second postback, which returns the file). About
78 MB and 250,000 licenses; it took 51 seconds on Nov 26, 2026. The board
leaves out email addresses by law (Bus. & Prof. Code section 27).

Columns used (as of Nov 26, 2026): LicenseNo, BusinessName, FullBusinessName,
MailingAddress, City, ZIPCode, BusinessPhone, BusinessType, ExpirationDate,
PrimaryStatus, Classifications(s).
"""

from __future__ import annotations

import csv
import datetime as _dt
import html as _html
import os
import re

from .base import LicenseRecord, LicenseSource

PAGE_URL = "https://www.cslb.ca.gov/onlineservices/dataportal/ContractorList"
_DROPDOWN = "ctl00$MainContent$ddlStatus"
_CSV_LINK = "ctl00$MainContent$lbMasterCSV"
_HIDDEN_RE = re.compile(
    r'<input type="hidden" name="([^"]+)" id="[^"]*" value="([^"]*)"')
_EXPECTED_HEADER = "LicenseNo,"

# The board's own names for its classifications. Codes in the file are
# normalised to this form first ("C10" and "C-10" both become "C-10").
CLASSIFICATIONS = {
    "A": "General Engineering",
    "B": "General Building",
    "B-2": "Residential Remodeling",
    "C-2": "Insulation and Acoustical",
    "C-4": "Boiler, Hot Water Heating and Steam Fitting",
    "C-5": "Framing and Rough Carpentry",
    "C-6": "Cabinet, Millwork and Finish Carpentry",
    "C-7": "Low Voltage Systems",
    "C-8": "Concrete",
    "C-9": "Drywall",
    "C-10": "Electrical",
    "C-11": "Elevator",
    "C-12": "Earthwork and Paving",
    "C-13": "Fencing",
    "C-15": "Flooring and Floor Covering",
    "C-16": "Fire Protection",
    "C-17": "Glazing",
    "C-20": "Warm-Air Heating, Ventilating and Air-Conditioning",
    "C-21": "Building Moving, Demolition",
    "C-22": "Asbestos Abatement",
    "C-23": "Ornamental Metal",
    "C-27": "Landscaping",
    "C-28": "Lock and Security Equipment",
    "C-29": "Masonry",
    "C-31": "Construction Zone Traffic Control",
    "C-32": "Parking and Highway Improvement",
    "C-33": "Painting and Decorating",
    "C-34": "Pipeline",
    "C-35": "Lathing and Plastering",
    "C-36": "Plumbing",
    "C-38": "Refrigeration",
    "C-39": "Roofing",
    "C-42": "Sanitation System",
    "C-43": "Sheet Metal",
    "C-45": "Sign",
    "C-46": "Solar",
    "C-47": "General Manufactured Housing",
    "C-49": "Tree and Palm",
    "C-50": "Reinforcing Steel",
    "C-51": "Structural Steel",
    "C-53": "Swimming Pool",
    "C-54": "Ceramic and Mosaic Tile",
    "C-55": "Water Conditioning",
    "C-57": "Well Drilling",
    "C-60": "Welding",
    "C-61": "Limited Specialty",
    "HAZ": "Hazardous Substance Removal",
    "ASB": "Asbestos Certification",
}

_CODE_RE = re.compile(r"^([A-Z])-?(\d+)$")


def normalise_class(code):
    """'C10' -> 'C-10', 'c-6' -> 'C-6', 'B' -> 'B', 'HAZ' -> 'HAZ'."""
    code = (code or "").strip().upper()
    match = _CODE_RE.match(code)
    if match:
        return "{}-{}".format(match.group(1), int(match.group(2)))
    return code


def _iso(value):
    try:
        return _dt.datetime.strptime((value or "").strip(), "%m/%d/%Y").date().isoformat()
    except ValueError:
        return None


def _person_name(full_name):
    """'RANDALL MARK DOCKERY' -> 'RANDALL DOCKERY' (first and last word)."""
    words = (full_name or "").split()
    return "{} {}".format(words[0], words[-1]) if len(words) >= 2 else None


class CslbSource(LicenseSource):
    state = "CA"
    display_name = "California Contractors State License Board (CSLB)"
    max_age_days = 7

    def download(self, session, path):
        def hidden(text):
            return {k: _html.unescape(v) for k, v in _HIDDEN_RE.findall(text)}

        page = session.get(PAGE_URL, cache=False).text
        fields = hidden(page)
        fields.update({_DROPDOWN: "M", "__EVENTTARGET": _DROPDOWN,
                       "__EVENTARGUMENT": ""})
        page = session.post_form(PAGE_URL, fields, cache=False, referer=PAGE_URL).text

        fields = hidden(page)
        fields.update({_DROPDOWN: "M", "__EVENTTARGET": _CSV_LINK,
                       "__EVENTARGUMENT": ""})
        data = session.post_form(PAGE_URL, fields, cache=False, referer=PAGE_URL,
                                 guard_chars=4000).text
        if not data.startswith(_EXPECTED_HEADER):
            raise ValueError("the CSLB did not return its license file (got {!r}...); "
                             "the download page may have changed".format(data[:80]))

        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="") as handle:
            handle.write(data)
        os.replace(tmp, path)

    def read(self, path):
        with open(path, encoding="utf-8", newline="") as handle:
            for row in csv.DictReader(handle):
                license_no = (row.get("LicenseNo") or "").strip()
                if not license_no:
                    continue
                classes = [normalise_class(c)
                           for c in (row.get("Classifications(s)") or "").split("|")]
                full = (row.get("FullBusinessName") or "").strip()
                sole = (row.get("BusinessType") or "").strip() == "Sole Owner"
                yield LicenseRecord(
                    license_no=license_no,
                    business_name=(row.get("BusinessName") or "").strip(),
                    other_names=(full,),
                    person_name=_person_name(full) if sole else None,
                    address=(row.get("MailingAddress") or "").strip(),
                    city=(row.get("City") or "").strip(),
                    zip=(row.get("ZIPCode") or "").strip()[:5],
                    phone=(row.get("BusinessPhone") or "").strip(),
                    status=(row.get("PrimaryStatus") or "").strip(),
                    classifications=", ".join(c for c in classes if c),
                    expires=_iso(row.get("ExpirationDate")),
                )

    def describe_class(self, code):
        return CLASSIFICATIONS.get(normalise_class(code), "")
