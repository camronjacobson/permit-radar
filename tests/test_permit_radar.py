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
        "issued_date": "2026-08-01", "applied_date": None,
        "description": "", "notes": "",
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

    def test_index_only_refetch_never_downgrades_a_detail_row(self):
        db.upsert_permit(self.conn, "el_dorado", "1",
                         self._values(status="ISSUED", data_level="detail"))
        db.upsert_permit(self.conn, "el_dorado", "1",
                         self._values(data_level="index"))
        row = self.conn.execute("SELECT * FROM permits").fetchone()
        self.assertEqual(row["data_level"], "detail")
        self.assertEqual(row["status"], "ISSUED")

    def test_index_row_upgrades_to_detail(self):
        db.upsert_permit(self.conn, "el_dorado", "1",
                         self._values(data_level="index"))
        db.upsert_permit(self.conn, "el_dorado", "1",
                         self._values(status="ISSUED", data_level="detail"))
        row = self.conn.execute("SELECT * FROM permits").fetchone()
        self.assertEqual(row["data_level"], "detail")


# -- November 2026: detail pages behind a login -----------------------------

LOGIN_FIXTURE = """
<html><body>
<span id="cplMain_lblPublicUserName">User Name:</span>
<span id="cplMain_lblPublicPassword">Password:</span>
</body></html>
"""


class _FakeSession:
    """Stands in for the network. Answers index queries from a dict."""

    def __init__(self, pages=None, index=None):
        self.pages = pages or {}
        self.index = index or {}      # (type, from, to) -> list of permit numbers
        self.forgotten = []
        self.requests = 0

    def warm_up(self, url):
        pass

    def get(self, url, cache=True):
        self.requests += 1
        self.get_cache_flags = getattr(self, "get_cache_flags", []) + [cache]
        return _FakeResponse(self.pages.get(url, LOGIN_FIXTURE))

    def post_json(self, url, payload, cache=True):
        import json
        self.requests += 1
        body = json.loads(payload)
        self.date_fields = getattr(self, "date_fields", []) + [body["asDateField"]]
        self.types_asked = getattr(self, "types_asked", set()) | {body["asTypes"]}
        key = (body["asTypes"], body["asFromDate"], body["asToDate"])
        # 3-part keys answer ISSUED searches (as before); prefix the key with
        # "APPLIED" to answer applied-date searches.
        if body["asDateField"] == "APPLIED":
            key = ("APPLIED",) + key
        rows = [{"bsActivityNo": n, "bsAddress": "1 MAIN ST", "bsSiteAPN": "123"}
                for n in self.index.get(key, [])]
        return _FakeResponse(json.dumps({"d": json.dumps(rows)}))

    def forget(self, method, url, body=None):
        self.forgotten.append(url)


class _FakeResponse:
    def __init__(self, text):
        self.text = text


class LoginWall(unittest.TestCase):
    """The scraper must notice a login screen and never save it as a permit."""

    def setUp(self):
        self.conn = db.init(":memory:")

    def tearDown(self):
        self.conn.close()

    def test_login_screen_raises_and_is_not_stored(self):
        from permit_radar.errors import DetailUnavailableError
        session = _FakeSession()
        source = ElDoradoSource(session, self.conn)
        with self.assertRaises(DetailUnavailableError):
            source.fetch_detail("0397008")
        stored = self.conn.execute("SELECT COUNT(*) FROM raw_documents").fetchone()[0]
        self.assertEqual(stored, 0)
        self.assertEqual(len(session.forgotten), 1)   # dropped from the cache

    def test_parse_refuses_login_screen(self):
        from permit_radar.errors import DetailUnavailableError
        source = ElDoradoSource.__new__(ElDoradoSource)
        with self.assertRaises(DetailUnavailableError):
            source.parse_detail(LOGIN_FIXTURE)

    def test_real_detail_page_is_still_accepted(self):
        url = "https://edc-trk.aspgov.com/etrakit/Search/permit.aspx?activityNo=0393637"
        source = ElDoradoSource(_FakeSession(pages={url: DETAIL_FIXTURE}), self.conn)
        self.assertEqual(source.fetch_detail("0393637")["data_level"], "detail")


class DailyIssueDates(unittest.TestCase):
    """The index has no date column, so we ask one day at a time."""

    def setUp(self):
        self.conn = db.init(":memory:")

    def tearDown(self):
        self.conn.close()

    def test_each_permit_gets_its_own_issue_day(self):
        import datetime as dt
        roof = "ONLINE RESIDENTIAL ROOF REPLACEMENT"
        session = _FakeSession(index={
            (roof, "08/10/2026", "08/12/2026"): ["A", "B", "C"],
            (roof, "08/10/2026", "08/10/2026"): ["A"],
            (roof, "08/12/2026", "08/12/2026"): ["B", "C"],
        })
        source = ElDoradoSource(session, self.conn)
        records = list(source.list_issued(dt.date(2026, 8, 10), dt.date(2026, 8, 12)))
        dates = {r.permit_no: r.issued_date for r in records}
        self.assertEqual(dates, {"A": "2026-08-10", "B": "2026-08-12",
                                 "C": "2026-08-12"})

    def test_types_with_no_permits_cost_one_request(self):
        import datetime as dt
        from permit_radar.sources.el_dorado import KNOWN_TYPES
        session = _FakeSession()
        source = ElDoradoSource(session, self.conn)
        list(source.list_issued(dt.date(2026, 8, 1), dt.date(2026, 8, 31)))
        self.assertEqual(session.requests, len(KNOWN_TYPES))

    def test_permit_missed_by_daily_queries_is_kept_undated(self):
        import datetime as dt
        session = _FakeSession(index={
            ("TRPA", "08/10/2026", "08/11/2026"): ["X"],
        })
        source = ElDoradoSource(session, self.conn)
        records = list(source.list_issued(dt.date(2026, 8, 10), dt.date(2026, 8, 11)))
        self.assertEqual([(r.permit_no, r.issued_date) for r in records],
                         [("X", None)])

    def test_works_on_a_brand_new_database(self):
        """No discover-types run needed: the known types are built in."""
        import datetime as dt
        session = _FakeSession(index={("TRPA", "08/10/2026", "08/10/2026"): ["X"]})
        source = ElDoradoSource(session, self.conn)
        records = list(source.list_issued(dt.date(2026, 8, 10), dt.date(2026, 8, 10)))
        self.assertEqual(records[0].issued_date, "2026-08-10")


class EarlyStageLeads(unittest.TestCase):
    """Big projects found by APPLIED date, before the county approves them."""

    def setUp(self):
        self.conn = db.init(":memory:")

    def tearDown(self):
        self.conn.close()

    def test_applied_search_sets_applied_date_not_issued_date(self):
        import datetime as dt
        session = _FakeSession(index={
            ("APPLIED", "RESIDENTIAL", "08/10/2026", "08/11/2026"): ["N1", "N2"],
            ("APPLIED", "RESIDENTIAL", "08/10/2026", "08/10/2026"): ["N1"],
            ("APPLIED", "RESIDENTIAL", "08/11/2026", "08/11/2026"): ["N2"],
        })
        source = ElDoradoSource(session, self.conn)
        records = list(source.list_applied(dt.date(2026, 8, 10), dt.date(2026, 8, 11)))
        self.assertEqual({r.permit_no: (r.applied_date, r.issued_date) for r in records},
                         {"N1": ("2026-08-10", None), "N2": ("2026-08-11", None)})
        self.assertEqual(set(session.date_fields), {"APPLIED"})

    def test_applied_search_asks_only_big_project_types(self):
        import datetime as dt
        from permit_radar.sources.el_dorado import MAJOR_PROJECT_TYPES
        session = _FakeSession()
        source = ElDoradoSource(session, self.conn)
        list(source.list_applied(dt.date(2026, 8, 1), dt.date(2026, 8, 7)))
        self.assertEqual(session.types_asked, set(MAJOR_PROJECT_TYPES))
        self.assertFalse(any(t.startswith("ONLINE") for t in session.types_asked))

    def test_applied_then_issued_keeps_both_dates(self):
        db.upsert_permit(self.conn, "el_dorado", "N1",
                         {"permit_type": "RESIDENTIAL", "applied_date": "2026-08-10",
                          "data_level": "index"})
        db.upsert_permit(self.conn, "el_dorado", "N1",
                         {"permit_type": "RESIDENTIAL", "issued_date": "2026-10-02",
                          "data_level": "index"})
        row = self.conn.execute("SELECT applied_date, issued_date FROM permits").fetchone()
        self.assertEqual(tuple(row), ("2026-08-10", "2026-10-02"))

    def test_major_projects_preset(self):
        filt = export.Filter.from_preset("major-projects",
                                         issued_from="2026-08-01",
                                         issued_to="2026-08-31")
        # applied in the window, not issued yet: the lead we want
        self.assertTrue(filt.matches(_row(applied_date="2026-08-15", issued_date=None)))
        # window is on the application date, not the issue date
        self.assertFalse(filt.matches(_row(applied_date="2026-07-01",
                                           issued_date="2026-08-15")))
        # unknown application date: cannot place it, so leave it out
        self.assertFalse(filt.matches(_row(applied_date=None)))
        # small over-the-counter permits are never "major"
        self.assertFalse(filt.matches(_row(permit_type="ONLINE RESIDENTIAL SOLAR",
                                           applied_date="2026-08-15")))

    def test_csv_has_stage_column(self):
        import csv
        import tempfile
        path = os.path.join(tempfile.mkdtemp(), "leads.csv")
        db.upsert_permit(self.conn, "el_dorado", "N1",
                         {"permit_type": "RESIDENTIAL", "applied_date": "2026-08-10"})
        db.upsert_permit(self.conn, "el_dorado", "N2",
                         {"permit_type": "RESIDENTIAL", "applied_date": "2026-08-09",
                          "issued_date": "2026-08-20"})
        filt = export.Filter.from_preset("major-projects")
        export.write_csv(export.query(self.conn, filt), path)
        with open(path, encoding="utf-8-sig") as handle:
            stages = {r["permit_no"]: r["stage"] for r in csv.DictReader(handle)}
        self.assertEqual(stages, {"N1": "applied", "N2": "issued"})


class Snapshot(unittest.TestCase):
    """data/permits.csv must round-trip exactly, notes with newlines included."""

    def setUp(self):
        import tempfile
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "permits.csv")
        self.conn = db.init(":memory:")
        values = {f: None for f in db.PERMIT_FIELDS}
        values.update(permit_type="RESIDENTIAL", issued_date="2026-08-10",
                      notes="line one\nline two, with a comma",
                      data_level="detail")
        db.upsert_permit(self.conn, "el_dorado", "0001", values)
        self.conn.commit()

    def tearDown(self):
        import shutil
        self.conn.close()
        shutil.rmtree(self.tmp)

    def test_round_trip_into_empty_database(self):
        from permit_radar import snapshot
        snapshot.write(self.conn, self.path)
        fresh = db.init(":memory:")
        self.assertEqual(snapshot.restore(fresh, self.path), 1)
        before = dict(self.conn.execute("SELECT * FROM permits").fetchone())
        after = dict(fresh.execute("SELECT * FROM permits").fetchone())
        self.assertEqual(before, after)

    def test_restore_never_touches_a_database_with_rows(self):
        from permit_radar import snapshot
        snapshot.write(self.conn, self.path)
        self.assertEqual(snapshot.restore(self.conn, self.path), 0)

    def test_identical_data_gives_identical_file(self):
        from permit_radar import snapshot
        snapshot.write(self.conn, self.path)
        first = open(self.path, "rb").read()
        snapshot.write(self.conn, self.path)
        self.assertEqual(first, open(self.path, "rb").read())


class Categories(unittest.TestCase):
    def test_every_known_el_dorado_type_has_a_category(self):
        from permit_radar.categories import TYPE_MAP
        from permit_radar.sources.el_dorado import KNOWN_TYPES
        self.assertEqual(set(KNOWN_TYPES) - set(TYPE_MAP["el_dorado"]), set())

    def test_mapped_categories_exist(self):
        from permit_radar.categories import CATEGORIES, TYPE_MAP
        for types in TYPE_MAP.values():
            for category, sector in types.values():
                self.assertIn(category, CATEGORIES)
                self.assertIn(sector, ("residential", "commercial", "public", "other"))


class PostgresConversion(unittest.TestCase):
    """Text from the snapshot -> proper Postgres types. No database needed."""

    def test_dates_numbers_and_blanks(self):
        import datetime as dt
        from decimal import Decimal
        from permit_radar import pg
        self.assertEqual(pg.to_date("2026-08-10"), dt.date(2026, 8, 10))
        self.assertIsNone(pg.to_date(None))
        self.assertEqual(pg.to_number("0.33"), Decimal("0.33"))
        self.assertIsNone(pg.to_number("N/A"))

    def test_timestamps(self):
        from zoneinfo import ZoneInfoNotFoundError
        from permit_radar import pg
        utc = pg.to_timestamp("2026-11-24T23:15:00Z")
        self.assertEqual(utc.utcoffset().total_seconds(), 0)
        try:
            legacy = pg.to_timestamp("2026-08-22T15:11:45")
        except ZoneInfoNotFoundError:
            self.skipTest("no time-zone data (install tzdata, see requirements.txt)")
        self.assertEqual(legacy.utcoffset().total_seconds(), -7 * 3600)  # PDT

    def test_lot_size_is_stored_as_acres_and_old_rows_default_to_detail(self):
        from decimal import Decimal
        from permit_radar import pg
        row = dict(zip(pg.PG_COLUMNS, pg.convert({
            "county": "el_dorado", "permit_no": "1", "permit_type": "RESIDENTIAL",
            "lot_sq_ft": "0.33", "first_seen_at": "2026-11-24T23:15:00Z",
            "updated_at": "2026-11-24T23:15:00Z",
        })))
        self.assertEqual(row["lot_acres"], Decimal("0.33"))
        self.assertEqual(row["data_level"], "detail")


@unittest.skipUnless(os.environ.get("PERMIT_RADAR_TEST_DSN"),
                     "set PERMIT_RADAR_TEST_DSN to a throwaway Postgres database")
class PostgresLoad(unittest.TestCase):
    """End-to-end load into a real (throwaway) Postgres database."""

    def test_load_is_idempotent(self):
        import tempfile
        from permit_radar import pg, snapshot
        conn = db.init(":memory:")
        values = {f: None for f in db.PERMIT_FIELDS}
        values.update(permit_type="RESIDENTIAL", issued_date="2026-08-10",
                      data_level="index")
        db.upsert_permit(conn, "el_dorado", "T-1", values)
        path = os.path.join(tempfile.mkdtemp(), "permits.csv")
        snapshot.write(conn, path)
        dsn = os.environ["PERMIT_RADAR_TEST_DSN"]
        first = pg.load(path, dsn=dsn, log=lambda m: None)
        second = pg.load(path, dsn=dsn, log=lambda m: None)
        self.assertEqual(second, (0, 0, 1))
        self.assertIn(first[0] + first[1] + first[2], (1,))


# -- November 26, 2026: the public printable permit --------------------------

# Shaped like the county's custom/printpermit_edco.aspx, trimmed. All names
# are made up. The OWNER and APPLICANT rows sit inside HTML comments, exactly
# as the county hides them; the tests prove they never get through.
PRINT_FIXTURE = """
<html><body>
<span id="lblPermitNo">0396846</span>
<span id="lblPermitTypeValue" class="medium">ONLINE RESIDENTIAL ROOF REPLACEMENT</span>
<span id="lblPermitSubType" class="medium">ONLINE RES REMOVE AND REPLACE</span>
<span id="lblValuation" class="font-medium">21498.86</span>
<span id="lblSiteAPNValue" class="font-med">083243007</span>
<span id="lblUseType" class="font-medium">SFD 21 Sq Reroof comp to comp</span>
<span id="lblAppliedDate" class="font-med">11/12/2026</span>
<span id="lblApprovedDate" class="font-med">11/25/2026</span>
<span id="lblIssuedDate" class="font-med">11/25/2026</span>
<span id="lblSiteAddressValue" class="font-med">3375 BRANIFF CT<br>SHINGLE SPRINGS, CA 95682</span>
<!--<tr><td>APPLICANT</td><td>
<span id="lblApplicantNameValue">APPLICANT PERSON</span></td></tr> -->
<!--<tr><td>OWNER</td><td>
<span id="lblOwnerNameValue">HOMEOWNER JANE &amp; JOHN</span>
<span id="lblOwnerAddressValue">99 PRIVATE LN<br>CAMERON PARK CA 95682</span></td></tr> -->
<span id="lblContractorNameValue" class="font-med">EXAMPLE ROOFING</span>
<br />
<span id="lblContractorAddressValue" class="font-med">1 SHOP RD<br>POLLOCK PINES CA 95726</span>
</body></html>
"""

# What the county serves for a permit number it does not have: the same
# template with every value empty.
EMPTY_PRINT_FIXTURE = """
<span id="lblPermitTypeValue" class="medium"></span>
<span id="lblValuation" class="font-medium"></span>
"""

PRINT_URL_396846 = ("https://edc-trk.aspgov.com/etrakit/custom/"
                    "printpermit_edco.aspx?permitNo=0396846")


class PrintablePermit(unittest.TestCase):

    def setUp(self):
        self.conn = db.init(":memory:")
        self.source = ElDoradoSource.__new__(ElDoradoSource)

    def tearDown(self):
        self.conn.close()

    def test_core_fields(self):
        v = self.source.parse_print(PRINT_FIXTURE, url="u")
        self.assertEqual(v["permit_type"], "ONLINE RESIDENTIAL ROOF REPLACEMENT")
        self.assertEqual(v["permit_subtype"], "ONLINE RES REMOVE AND REPLACE")
        self.assertEqual(v["valuation"], 21498.86)
        self.assertEqual(v["description"], "SFD 21 Sq Reroof comp to comp")
        self.assertEqual((v["applied_date"], v["approved_date"], v["issued_date"]),
                         ("2026-11-12", "2026-11-25", "2026-11-25"))
        self.assertEqual(v["site_apn"], "083243007")
        self.assertEqual(v["data_level"], "print")
        self.assertEqual(v["source_url"], "u")

    def test_site_address_and_city_are_split(self):
        v = self.source.parse_print(PRINT_FIXTURE)
        self.assertEqual((v["site_address"], v["site_city"], v["site_state"],
                          v["site_zip"]),
                         ("3375 BRANIFF CT", "SHINGLE SPRINGS", "CA", "95682"))

    def test_contractor_name_and_address(self):
        v = self.source.parse_print(PRINT_FIXTURE)
        self.assertEqual(v["contractor_name"], "EXAMPLE ROOFING")
        self.assertEqual(v["contractor_address"], "1 SHOP RD, POLLOCK PINES CA 95726")

    def test_hidden_owner_and_applicant_never_get_through(self):
        v = self.source.parse_print(PRINT_FIXTURE)
        everything = " ".join(str(x) for x in v.values())
        for secret in ("HOMEOWNER", "PRIVATE LN", "APPLICANT PERSON"):
            self.assertNotIn(secret, everything)

    def test_fetch_stores_only_the_stripped_page_and_skips_the_cache(self):
        session = _FakeSession(pages={PRINT_URL_396846: PRINT_FIXTURE})
        source = ElDoradoSource(session, self.conn)
        v = source.fetch_print("0396846")
        self.assertEqual(v["contractor_name"], "EXAMPLE ROOFING")
        self.assertEqual(session.get_cache_flags, [False])
        stored = [db.read_raw(r) for r in self.conn.execute(
            "SELECT content FROM raw_documents WHERE kind='permit_print'")]
        self.assertEqual(len(stored), 1)
        self.assertNotIn("HOMEOWNER", stored[0])
        self.assertNotIn("<!--", stored[0])
        self.assertIn("EXAMPLE ROOFING", stored[0])

    def test_unknown_permit_returns_none_and_stores_nothing(self):
        session = _FakeSession(pages={PRINT_URL_396846: EMPTY_PRINT_FIXTURE})
        source = ElDoradoSource(session, self.conn)
        self.assertIsNone(source.fetch_print("0396846"))
        stored = self.conn.execute("SELECT COUNT(*) FROM raw_documents").fetchone()[0]
        self.assertEqual(stored, 0)

    def test_login_or_error_page_raises(self):
        from permit_radar.errors import DetailUnavailableError
        source = ElDoradoSource(_FakeSession(), self.conn)   # serves LOGIN_FIXTURE
        with self.assertRaises(DetailUnavailableError):
            source.fetch_print("0396846")

    def test_zero_job_value_is_stored_as_unknown(self):
        page = PRINT_FIXTURE.replace(">21498.86<", ">0<")
        self.assertIsNone(self.source.parse_print(page)["valuation"])

    def test_contractor_typed_in_lower_case_is_upper_cased(self):
        page = PRINT_FIXTURE.replace(">EXAMPLE ROOFING<", ">example roofing<")
        self.assertEqual(self.source.parse_print(page)["contractor_name"],
                         "EXAMPLE ROOFING")

    def test_blank_contractor_stays_blank(self):
        page = PRINT_FIXTURE.replace(">EXAMPLE ROOFING<", "><").replace(
            ">1 SHOP RD<br>POLLOCK PINES CA 95726<", "><")
        v = self.source.parse_print(page)
        self.assertEqual((v["contractor_name"], v["contractor_address"]), ("", ""))


class DataLevels(unittest.TestCase):
    """index < print < detail, and a row only ever moves up."""

    def setUp(self):
        self.conn = db.init(":memory:")

    def tearDown(self):
        self.conn.close()

    def _level(self):
        return self.conn.execute("SELECT data_level FROM permits").fetchone()[0]

    def _put(self, level, **extra):
        values = {"permit_type": "RESIDENTIAL", "data_level": level}
        values.update(extra)
        db.upsert_permit(self.conn, "el_dorado", "1", values)

    def test_print_upgrades_index(self):
        self._put("index")
        self._put("print", valuation=1000.0)
        self.assertEqual(self._level(), "print")

    def test_index_never_downgrades_print(self):
        self._put("print", valuation=1000.0)
        self._put("index")
        self.assertEqual(self._level(), "print")

    def test_print_never_downgrades_detail_but_adds_contractor(self):
        self._put("detail", status="ISSUED")
        self._put("print", contractor_name="EXAMPLE ROOFING")
        row = self.conn.execute("SELECT * FROM permits").fetchone()
        self.assertEqual(row["data_level"], "detail")
        self.assertEqual(row["contractor_name"], "EXAMPLE ROOFING")
        self.assertEqual(row["status"], "ISSUED")


class MergePages(unittest.TestCase):
    def test_detail_wins_and_print_fills_the_gaps(self):
        from permit_radar.cli import merge_pages
        detail = {"permit_subtype": "ADDITION", "status": "ISSUED",
                  "valuation": None, "contractor_name": None,
                  "source_url": "detail-url", "data_level": "detail"}
        printed = {"permit_subtype": "SOMETHING ELSE", "valuation": 5000.0,
                   "contractor_name": "EXAMPLE ROOFING",
                   "source_url": "print-url", "data_level": "print"}
        merged = merge_pages(detail, printed)
        self.assertEqual(merged["permit_subtype"], "ADDITION")
        self.assertEqual(merged["valuation"], 5000.0)
        self.assertEqual(merged["contractor_name"], "EXAMPLE ROOFING")
        self.assertEqual((merged["source_url"], merged["data_level"]),
                         ("detail-url", "detail"))

    def test_print_alone_and_nothing_at_all(self):
        from permit_radar.cli import merge_pages
        self.assertEqual(merge_pages(None, {"data_level": "print"})["data_level"], "print")
        self.assertIsNone(merge_pages(None, None))


class NeedsBuilder(unittest.TestCase):
    """The general-contractor list: big projects with no contractor named."""

    def _row(self, **kw):
        row = _row(data_level="print", contractor_name=None,
                   permit_type="RESIDENTIAL", issued_date=None,
                   applied_date="2026-11-20")
        row.update(kw)
        return row

    def test_blank_or_placeholder_contractor_counts(self):
        for name in (None, "", "NA", "N/A", "None", "owner builder", "TBD"):
            self.assertTrue(export.needs_builder(self._row(contractor_name=name)), name)

    def test_named_contractor_does_not(self):
        self.assertFalse(export.needs_builder(self._row(contractor_name="EXAMPLE ROOFING")))

    def test_small_permit_types_do_not(self):
        self.assertFalse(export.needs_builder(
            self._row(permit_type="ONLINE RESIDENTIAL ROOF REPLACEMENT")))

    def test_rows_never_looked_up_do_not(self):
        # An index-only row has no contractor field at all: blank means
        # "not looked up", not "no contractor".
        self.assertFalse(export.needs_builder(self._row(data_level="index")))
        self.assertFalse(export.needs_builder(self._row(data_level="detail")))

    def test_preset_window_uses_issue_or_application_date(self):
        filt = export.Filter.from_preset("needs-builder", issued_from="2026-11-12",
                                         issued_to="2026-11-26")
        self.assertTrue(filt.matches(self._row()))                   # applied in window
        self.assertTrue(filt.matches(self._row(applied_date="2026-09-01",
                                               issued_date="2026-11-15")))
        self.assertFalse(filt.matches(self._row(applied_date="2026-09-01")))
        self.assertFalse(filt.matches(self._row(contractor_name="EXAMPLE ROOFING")))


class Migration(unittest.TestCase):
    def test_old_database_gains_data_level(self):
        import sqlite3
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        # The pre-November schema: no data_level column.
        conn.executescript(db.SCHEMA.replace("    data_level        TEXT,\n", ""))
        conn.execute("INSERT INTO permits (county, permit_no, permit_subtype,"
                     " first_seen_at, updated_at) VALUES"
                     " ('el_dorado','1','REROOF','t','t'),"
                     " ('el_dorado','2',NULL,'t','t')")
        db._migrate(conn)
        levels = dict(conn.execute("SELECT permit_no, data_level FROM permits"))
        self.assertEqual(levels, {"1": "detail", "2": "index"})

    def test_old_database_gains_contractor_address(self):
        import sqlite3
        conn = sqlite3.connect(":memory:")
        conn.executescript(db.SCHEMA.replace(
            "    contractor_address TEXT,             -- business mailing address, one line\n",
            ""))
        db._migrate(conn)
        columns = {row[1] for row in conn.execute("PRAGMA table_info(permits)")}
        self.assertIn("contractor_address", columns)
        conn.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
