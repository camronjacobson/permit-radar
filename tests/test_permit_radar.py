"""Unit tests. Standard library only:  python -m unittest discover tests

These cover the parts most likely to break silently: date normalisation, the
double-encoded API payload, the print-view scraper, the export filters, and
the upsert rules. Nothing here touches the network.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from permit_radar import db, export
from permit_radar.sources.base import Source
from permit_radar.sources.el_dorado import (
    ElDoradoSource, _parse_print_view, _split_city_state_zip, _unwrap, _label,
)


DETAIL_FIXTURE = """
<html><body>
<span id="cplMain_lblPermitNo">0393637</span>
<span id="cplMain_ctl07_lblPermitTypeLbl">Type:</span>
<span id="cplMain_ctl07_lblPermitType">ONLINE RESIDENTIAL ROOF REPLACEMENT</span>
<span id="cplMain_ctl07_lblPermitSubtype">ONLINE RES REMOVE AND REPLACE</span>
<span id="cplMain_ctl07_lblPermitStatus">FINALED</span>
<span id="cplMain_ctl07_lblPermitAppliedDate">7/9/2026</span>
<span id="cplMain_ctl07_lblPermitApprovedDate">7/22/2026</span>
<span id="cplMain_ctl07_lblPermitIssuedDate">7/22/2026</span>
<span id="cplMain_ctl07_lblPermitFinaledDate"></span>
<span id="cplMain_ctl07_lblPermitExpirationDate">7/21/2028</span>
<span id="cplMain_ctl07_lblPermitDesc">Remove &amp; replace 25 squares</span>
<span id="cplMain_ctl07_lblPermitNotes">note one&#13;&#10;note two</span>
<span id="cplMain_ctl07_lblTSquare"></span>
<a id="cplMain_ctl08_hlSiteAddress" title="View on Map">3399 MESA VERDES DR&nbsp;<img src="x.png" alt="map" /></a>
<span id="cplMain_ctl08_lblSiteCityStateZip">EL DORADO HILLS, CA, 95762</span>
<span id="cplMain_ctl08_lblSiteSubdivision">PARK VILLAGE 3</span>
<span id="cplMain_ctl08_lblSiteTract"></span>
<span id="cplMain_ctl08_lblSiteBlock"></span>
<span id="cplMain_ctl08_lblSiteLotNo">12</span>
<span id="cplMain_ctl08_lblSectionTwpRng"></span>
<span id="cplMain_ctl08_lblSiteLotSqFt">0.33</span>
</body></html>
"""

_CELL = ("<td><span style='font-family: arial; font-size: 9pt; font-weight: bold;'>"
         "{label}</span></td><td style = 'width:35%'><span style='font-size: 9pt;'>"
         "{value}</td>")


def _print_row(permit_no, applied, ptype, subtype):
    return (_CELL.format(label="PERMIT_NO", value=permit_no)
            + _CELL.format(label="APPLIED", value=applied)
            + _CELL.format(label="PermitType", value="<span>%s</span>" % ptype)
            + _CELL.format(label="PermitSubType", value="<span>%s</span>" % subtype))


class DateNormalisation(unittest.TestCase):
    def test_portal_format(self):
        self.assertEqual(Source.iso_date("7/22/2026"), "2026-07-22")
        self.assertEqual(Source.iso_date("07/22/2026"), "2026-07-22")

    def test_strips_time(self):
        self.assertEqual(Source.iso_date("7/9/2026 11:14:09 AM"), "2026-07-09")

    def test_blank_is_none(self):
        for value in ("", "   ", None):
            self.assertIsNone(Source.iso_date(value))

    def test_unparseable_is_none(self):
        self.assertIsNone(Source.iso_date("not a date"))


class ApiPayload(unittest.TestCase):
    def test_double_encoded(self):
        body = '{"d":"[{\\"bsActivityNo\\":\\"0393637\\"}]"}'
        self.assertEqual(_unwrap(body), [{"bsActivityNo": "0393637"}])

    def test_empty_result(self):
        self.assertEqual(_unwrap('{"d":"[]"}'), [])
        self.assertEqual(_unwrap('{"d":""}'), [])

    def test_malformed_is_empty_not_crash(self):
        self.assertEqual(_unwrap("<html>503</html>"), [])


class CommaGuard(unittest.TestCase):
    """A comma in asTypes disables both server-side filters. Never send one."""

    def test_refuses_comma_joined_types(self):
        source = ElDoradoSource.__new__(ElDoradoSource)
        with self.assertRaises(ValueError):
            source._query_issued("ROOF REPLACEMENT,RESIDENTIAL SOLAR",
                                 "01/01/2026", "01/31/2026")


class DetailParsing(unittest.TestCase):
    def setUp(self):
        source = ElDoradoSource.__new__(ElDoradoSource)
        self.parsed = source.parse_detail(DETAIL_FIXTURE, url="test://detail")

    def test_core_fields(self):
        self.assertEqual(self.parsed["permit_type"], "ONLINE RESIDENTIAL ROOF REPLACEMENT")
        self.assertEqual(self.parsed["permit_subtype"], "ONLINE RES REMOVE AND REPLACE")
        self.assertEqual(self.parsed["status"], "FINALED")
        self.assertEqual(self.parsed["issued_date"], "2026-07-22")

    def test_blank_date_is_none(self):
        self.assertIsNone(self.parsed["finaled_date"])

    def test_address_strips_nested_image(self):
        self.assertEqual(self.parsed["site_address"], "3399 MESA VERDES DR")

    def test_city_state_zip_split(self):
        self.assertEqual(self.parsed["site_city"], "EL DORADO HILLS")
        self.assertEqual(self.parsed["site_state"], "CA")
        self.assertEqual(self.parsed["site_zip"], "95762")

    def test_entities_decoded(self):
        self.assertEqual(self.parsed["description"], "Remove & replace 25 squares")

    def test_unpublished_fields_are_null(self):
        for field in ("valuation", "contractor_name", "cslb_license"):
            self.assertIsNone(self.parsed[field])

    def test_label_matches_on_suffix_not_full_id(self):
        """The ctl07/ctl08 container index shifts; the suffix must still match."""
        shifted = DETAIL_FIXTURE.replace("ctl07", "ctl11").replace("ctl08", "ctl12")
        source = ElDoradoSource.__new__(ElDoradoSource)
        self.assertEqual(source.parse_detail(shifted)["status"], "FINALED")

    def test_label_does_not_match_the_label_element(self):
        """lblPermitType must not accidentally read lblPermitTypeLbl."""
        self.assertNotIn("Type:", _label(DETAIL_FIXTURE, "lblPermitType"))


class PrintViewParsing(unittest.TestCase):
    def test_splits_records_on_permit_no(self):
        html = (_print_row("0394255", "8/2/2026", "ONLINE RESIDENTIAL PLUMBING", "WATER HEATER")
                + _print_row("0394256", "8/3/2026", "RESIDENTIAL", "SINGLE FAMILY"))
        records = _parse_print_view(html)
        self.assertEqual(len(records), 2)
        self.assertEqual(records[0]["PERMIT_NO"], "0394255")
        self.assertEqual(records[1]["PermitType"], "RESIDENTIAL")
        self.assertEqual(records[1]["PermitSubType"], "SINGLE FAMILY")

    def test_empty_input(self):
        self.assertEqual(_parse_print_view("<html></html>"), [])


class CityStateZip(unittest.TestCase):
    def test_three_parts(self):
        self.assertEqual(_split_city_state_zip("PLACERVILLE, CA, 95667"),
                         ("PLACERVILLE", "CA", "95667"))

    def test_two_parts(self):
        self.assertEqual(_split_city_state_zip("PLACERVILLE, CA"),
                         ("PLACERVILLE", "CA", ""))

    def test_blank(self):
        self.assertEqual(_split_city_state_zip(""), ("", "", ""))


def _row(**kwargs):
    base = {
        "county": "el_dorado", "permit_no": "1", "permit_type": "RESIDENTIAL",
        "permit_subtype": "SINGLE FAMILY", "status": "ISSUED",
        "issued_date": "2026-08-01", "description": "", "notes": "",
        "valuation": None,
    }
    base.update(kwargs)
    return base


class Filters(unittest.TestCase):
    def test_requires_issued_date_by_default(self):
        self.assertFalse(export.Filter().matches(_row(issued_date=None)))

    def test_date_window(self):
        filt = export.Filter(issued_from="2026-08-01", issued_to="2026-08-31")
        self.assertTrue(filt.matches(_row(issued_date="2026-08-15")))
        self.assertFalse(filt.matches(_row(issued_date="2026-07-31")))
        self.assertFalse(filt.matches(_row(issued_date="2026-09-01")))

    def test_type_and_subtype_are_anded(self):
        """OR-ing these would return every residential permit in the county."""
        filt = export.Filter(type_contains=["RESIDENTIAL"],
                             subtype_contains=["ADDITION"])
        self.assertTrue(filt.matches(_row(permit_type="RESIDENTIAL",
                                          permit_subtype="ADDITION")))
        self.assertFalse(filt.matches(_row(permit_type="RESIDENTIAL",
                                           permit_subtype="SINGLE FAMILY")))
        self.assertFalse(filt.matches(_row(permit_type="COMMERCIAL",
                                           permit_subtype="ADDITION")))

    def test_any_contains_matches_either_column(self):
        filt = export.Filter(any_contains=["SOLAR"])
        self.assertTrue(filt.matches(_row(permit_type="RESIDENTIAL SOLAR",
                                          permit_subtype="ROOF MOUNT")))
        self.assertTrue(filt.matches(_row(permit_type="ONLINE RESIDENTIAL PLUMBING",
                                          permit_subtype="ONLINE THERMAL SOLAR")))
        self.assertFalse(filt.matches(_row(permit_type="RESIDENTIAL POOL SPA",
                                           permit_subtype="POOL IN-GROUND")))

    def test_reroof_preset_excludes_solar_roof_mounts(self):
        """A solar permit's subtype is often ROOF MOUNT PV; it is not roofing."""
        filt = export.Filter.from_preset("reroof")
        self.assertTrue(filt.matches(_row(permit_type="ROOF REPLACEMENT",
                                          permit_subtype="REMOVE AND REPLACE")))
        self.assertFalse(filt.matches(_row(permit_type="COMMERCIAL SOLAR",
                                           permit_subtype="PHOTOVOLTAIC ROOF MOUNT")))

    def test_remodel_preset_excludes_trade_repairs(self):
        """Online water-heater swaps are also labelled ALTERATION/REPAIR."""
        filt = export.Filter.from_preset("remodel")
        self.assertTrue(filt.matches(_row(permit_type="RESIDENTIAL",
                                          permit_subtype="ALTERATION/REPAIR")))
        self.assertFalse(filt.matches(
            _row(permit_type="ONLINE RESIDENTIAL PLUMBING",
                 permit_subtype="ONLINE ALTERATION/REPAIR")))

    def test_preset_exclusions_survive_a_cli_override(self):
        filt = export.Filter.from_preset("remodel", exclude_types=["COMMERCIAL"])
        self.assertIn("PLUMBING", filt.exclude_types)
        self.assertIn("COMMERCIAL", filt.exclude_types)

    def test_exclude_type_wins(self):
        filt = export.Filter(type_contains=["RESIDENTIAL"],
                             exclude_types=["ONLINE"])
        self.assertFalse(filt.matches(_row(permit_type="ONLINE RESIDENTIAL SOLAR")))

    def test_keyword_searches_description_and_notes(self):
        filt = export.Filter(keywords=["battery"])
        self.assertTrue(filt.matches(_row(description="PV with battery")))
        self.assertTrue(filt.matches(_row(notes="adding a BATTERY later")))
        self.assertFalse(filt.matches(_row(description="reroof")))

    def test_min_valuation_keeps_rows_with_no_valuation(self):
        """El Dorado publishes no valuation; the filter must not silently
        delete every row for that county."""
        filt = export.Filter(min_valuation=50000)
        self.assertTrue(filt.matches(_row(valuation=None)))
        self.assertEqual(filt.valuation_skipped, 1)
        self.assertTrue(filt.matches(_row(valuation=75000.0)))
        self.assertFalse(filt.matches(_row(valuation=1000.0)))

    def test_preset_is_known(self):
        filt = export.Filter.from_preset("reroof")
        self.assertTrue(filt.matches(_row(permit_type="ROOF REPLACEMENT")))

    def test_unknown_preset_exits(self):
        with self.assertRaises(SystemExit):
            export.Filter.from_preset("no-such-trade")


class Upserts(unittest.TestCase):
    def setUp(self):
        self.conn = db.init(":memory:")

    def tearDown(self):
        self.conn.close()

    def _values(self, **kwargs):
        values = {field: None for field in db.PERMIT_FIELDS}
        values.update(kwargs)
        return values

    def test_insert_then_update(self):
        self.assertEqual(
            db.upsert_permit(self.conn, "el_dorado", "1",
                             self._values(status="ISSUED")), "inserted")
        self.assertEqual(
            db.upsert_permit(self.conn, "el_dorado", "1",
                             self._values(status="FINALED")), "updated")
        row = self.conn.execute("SELECT * FROM permits").fetchone()
        self.assertEqual(row["status"], "FINALED")

    def test_unchanged_is_reported(self):
        db.upsert_permit(self.conn, "el_dorado", "1", self._values(status="ISSUED"))
        self.assertEqual(
            db.upsert_permit(self.conn, "el_dorado", "1",
                             self._values(status="ISSUED")), "unchanged")

    def test_sparse_refetch_does_not_blank_fields(self):
        db.upsert_permit(self.conn, "el_dorado", "1",
                         self._values(status="ISSUED", site_apn="126670008"))
        db.upsert_permit(self.conn, "el_dorado", "1",
                         self._values(status="ISSUED", site_apn=""))
        row = self.conn.execute("SELECT * FROM permits").fetchone()
        self.assertEqual(row["site_apn"], "126670008")

    def test_same_permit_number_in_two_counties_coexists(self):
        db.upsert_permit(self.conn, "el_dorado", "1", self._values())
        db.upsert_permit(self.conn, "placer", "1", self._values())
        count = self.conn.execute("SELECT COUNT(*) FROM permits").fetchone()[0]
        self.assertEqual(count, 2)

    def test_raw_documents_dedupe_on_content(self):
        self.assertTrue(db.store_raw(self.conn, "el_dorado", "permit_detail",
                                     "http://x", "same"))
        self.assertFalse(db.store_raw(self.conn, "el_dorado", "permit_detail",
                                      "http://x", "same"))

    def test_raw_documents_round_trip_through_gzip(self):
        original = "<html>" + ("permit detail " * 500) + "</html>"
        db.store_raw(self.conn, "el_dorado", "permit_detail", "http://x", original)
        row = self.conn.execute("SELECT * FROM raw_documents").fetchone()
        self.assertEqual(db.read_raw(row), original)
        self.assertLess(len(row["content"]), len(original.encode()))

    def test_read_raw_tolerates_uncompressed_rows(self):
        """Databases written before content was gzipped still read back."""
        self.assertEqual(db.read_raw("plain text"), "plain text")


if __name__ == "__main__":
    unittest.main(verbosity=2)
