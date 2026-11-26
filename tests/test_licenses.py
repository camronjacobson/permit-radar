"""Tests for contractor-license matching. Standard library only, no network.

All license records here are made up.
"""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from permit_radar import db, licenses
from permit_radar.licenses.base import LicenseRecord
from permit_radar.licenses.cslb import CslbSource, normalise_class
from permit_radar.licenses.match import Matcher, name_key, name_keys, zip_of, street_key
from permit_radar.sources import REGISTRY as COUNTY_REGISTRY


CSLB_HEADER = ("LicenseNo,LastUpdate,BusinessName,BUS-NAME-2,FullBusinessName,"
               "MailingAddress,City,State,County,ZIPCode,country,BusinessPhone,"
               "BusinessType,IssueDate,ReissueDate,ExpirationDate,InactivationDate,"
               "ReactivationDate,PendingSuspension,PendingClassRemoval,"
               "PendingClassReplace,PrimaryStatus,SecondaryStatus,Classifications(s)\n")


def _cslb_row(no, name, full, address, city, zip_code, phone, btype, expires,
              status, classes):
    return ",".join([no, "11/20/2026", name, "", full, address, city, "CA", "X",
                     zip_code, "", phone, btype, "01/01/2020", "", expires, "", "",
                     "", "", "", status, "", '"{}"'.format(classes)]) + "\n"


class CslbFile(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), "CA.csv")
        with open(self.path, "w", encoding="utf-8", newline="") as h:
            h.write(CSLB_HEADER)
            h.write(_cslb_row("100", "EXAMPLE ROOFING INC", "", "1 SHOP RD",
                              "POLLOCK PINES", "95726-1234", "(530) 555 0100",
                              "Corporation", "03/31/2028", "CLEAR", "B| C39"))
            h.write(_cslb_row("200", "DOE JOHN Q", "JOHN Q DOE", "2 MAIN ST",
                              "PLACERVILLE", "95667", "(530) 555 0200",
                              "Sole Owner", "01/31/2027", "Work Comp Susp", "C-6"))

    def test_reads_the_fields_we_use(self):
        first, second = list(CslbSource().read(self.path))
        self.assertEqual((first.license_no, first.business_name, first.zip, first.phone),
                         ("100", "EXAMPLE ROOFING INC", "95726", "(530) 555 0100"))
        self.assertEqual(first.classifications, "B, C-39")
        self.assertEqual(first.expires, "2028-03-31")
        self.assertIsNone(first.person_name)          # a company, not a person
        self.assertEqual(second.person_name, "JOHN DOE")
        self.assertEqual(second.status, "Work Comp Susp")
        self.assertEqual(second.classifications, "C-6")

    def test_class_codes_and_names(self):
        self.assertEqual(normalise_class("C10"), "C-10")
        self.assertEqual(normalise_class(" c-6 "), "C-6")
        self.assertEqual(normalise_class("B"), "B")
        self.assertEqual(normalise_class("HAZ"), "HAZ")
        self.assertEqual(CslbSource().describe_class("C39"), "Roofing")
        self.assertEqual(CslbSource().describe_class("ZZ-9"), "")


class Normalising(unittest.TestCase):
    def test_name_key_drops_endings_and_punctuation(self):
        self.assertEqual(name_key("Folsom Lake Heating & Air, LLC"),
                         "FOLSOM LAKE HEATING AND AIR")
        self.assertEqual(name_key("D. MARTEL PLUMBING"), "D MARTEL PLUMBING")

    def test_dba_is_tried_both_ways(self):
        self.assertEqual(name_keys("NRG PROS INC DBA E D LLOYD ROOFING"),
                         ["NRG PROS DBA E D LLOYD ROOFING", "NRG PROS", "E D LLOYD ROOFING"])

    def test_zip_and_street(self):
        self.assertEqual(zip_of("1 SHOP RD, POLLOCK PINES CA 95726-1234"), "95726")
        self.assertEqual(zip_of("NONE"), "")
        self.assertEqual(street_key("5025 FLYING C ROAD"), "5025 FLYING")
        self.assertEqual(street_key("P O BOX 44"), "")


def _rec(no, name, zip_code="95682", address="", status="CLEAR", person=None,
         other=()):
    return LicenseRecord(no, name, other_names=other, person_name=person,
                         address=address, zip=zip_code, status=status,
                         phone="(530) 555 " + no.zfill(4))


class Matching(unittest.TestCase):

    def test_name_and_zip(self):
        m = Matcher([_rec("1", "EXAMPLE ROOFING INC", "95726"),
                     _rec("2", "EXAMPLE ROOFING", "90001")])
        found = m.match("Example Roofing", "1 SHOP RD, POLLOCK PINES CA 95726")
        self.assertEqual((found.record.license_no, found.method), ("1", "name+zip"))

    def test_unique_name_elsewhere_is_a_likely_match(self):
        m = Matcher([_rec("1", "GOOD GUYS HEATING & COOLING", "95682")])
        found = m.match("GOOD GUYS HEATING & COOLING", "46 UNION WAY, VACAVILLE CA 95687")
        self.assertEqual((found.record.license_no, found.method), ("1", "name"))

    def test_same_name_several_companies_and_no_zip_is_no_match(self):
        m = Matcher([_rec("1", "NICHOLS ELECTRIC", "93940"),
                     _rec("2", "NICHOLS ELECTRIC", "91761")])
        self.assertIsNone(m.match("NICHOLS ELECTRIC", "PO BOX 2011, DIAMOND SPRINGS CA 95619"))

    def test_exact_spelling_breaks_a_tie(self):
        m = Matcher([_rec("1", "RIDGELINE CONSTRUCTION & SERVICES INC"),
                     _rec("2", "RIDGELINE CONSTRUCTION & SERVICES")])
        found = m.match("RIDGELINE CONSTRUCTION & SERVICES INC", "5025 FLYING C RD, X CA 95682")
        self.assertEqual(found.record.license_no, "1")

    def test_good_standing_breaks_a_tie(self):
        m = Matcher([_rec("1", "ACME BUILDERS", status="Contr Bond Susp"),
                     _rec("2", "ACME BUILDERS INC", status="CLEAR")])
        self.assertEqual(m.match("ACME BUILDERS LLC", "X, X CA 95682").record.license_no, "2")

    def test_unbreakable_tie_is_no_match(self):
        m = Matcher([_rec("1", "ACME BUILDERS"), _rec("2", "ACME BUILDERS INC")])
        self.assertIsNone(m.match("ACME BUILDERS LLC", "X, X CA 95682"))

    def test_person_name_needs_the_zip(self):
        m = Matcher([_rec("1", "DOE JOHN Q", "95667", person="JOHN DOE")])
        self.assertEqual(m.match("JOHN DOE", "2 MAIN ST, PLACERVILLE CA 95667").method,
                         "person+zip")
        self.assertIsNone(m.match("JOHN DOE", "9 ELM ST, SACRAMENTO CA 95814"))

    def test_same_street_address_when_the_name_differs(self):
        m = Matcher([_rec("1", "WICHERT HOMES", "95762", address="4336 GRESHAM DR")])
        found = m.match("WICHERT CONSTRUCTION", "4336 GRESHAM DR, EL DORADO HILLS CA 95762")
        self.assertEqual((found.record.license_no, found.method), ("1", "address"))

    def test_shared_street_address_is_no_match(self):
        m = Matcher([_rec("1", "A ONE", "95762", address="10 SUITE WAY"),
                     _rec("2", "B TWO", "95762", address="10 SUITE WAY")])
        self.assertIsNone(m.match("C THREE", "10 SUITE WAY, X CA 95762"))

    def test_blank_names_never_match(self):
        m = Matcher([_rec("1", "EXAMPLE ROOFING")])
        self.assertIsNone(m.match("", "1 SHOP RD, X CA 95682"))
        self.assertIsNone(m.match("   ", "1 SHOP RD, X CA 95682"))
        self.assertIsNone(m.match("INC", "1 SHOP RD, X CA 95682"))   # nothing left


class Wiring(unittest.TestCase):
    def test_every_county_names_a_state_with_a_license_source(self):
        for slug, cls in COUNTY_REGISTRY.items():
            self.assertIn(cls.state, licenses.REGISTRY, slug)

    def test_unknown_state_is_a_clear_error(self):
        with self.assertRaises(SystemExit):
            licenses.get_license_source("ZZ")

    def test_set_license_overwrites_and_clears(self):
        conn = db.init(":memory:")
        db.upsert_permit(conn, "el_dorado", "1", {"permit_type": "RESIDENTIAL",
                                                   "contractor_name": "EXAMPLE"})
        values = {"cslb_license": "100", "contractor_phone": "(530) 555 0100",
                  "license_status": "CLEAR", "license_classes": "C-39",
                  "license_expires": "2028-03-31", "license_match": "name+zip"}
        self.assertTrue(db.set_license(conn, "el_dorado", "1", values))
        self.assertFalse(db.set_license(conn, "el_dorado", "1", values))   # no change
        self.assertTrue(db.set_license(conn, "el_dorado", "1", {}))        # cleared
        row = conn.execute("SELECT cslb_license, contractor_phone FROM permits").fetchone()
        self.assertEqual(tuple(row), (None, None))
        conn.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
