import json
import tempfile
import unittest
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

from scripts import build_tiles, hours, mapping, mobidata, tariffs
from scripts.common import tile_key

TS = "2026-12-27T06:00:00Z"


def feature(fid, props, coords=None):
    if coords is None:
        geom = {"type": "Point", "coordinates": [9.25, 48.5]}
    else:
        geom = {"type": "LineString", "coordinates": coords}
    return {"id": fid, "geometry": geom, "properties": props}


def osm(lots=(), streets=()):
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp)
        for name, entries in (("lots", lots), ("streets", streets)):
            (path / name).write_text("".join("\x1e" + json.dumps(row) + "\n" for row in entries))
        return build_tiles.osm_records(path / "lots", path / "streets", TS)


def site(**overrides):
    return {"source_id": 11, "id": 123, "original_uid": "123", "name": "Parkplatz", "type": "OFF_STREET_PARKING_GROUND",
            "lat": 48.49707, "lon": 9.21076, "purpose": "CAR", "static_data_updated_at": TS, **overrides}


def mapped(data, rows, at="2026-12-31T23:59:00+01:00"):
    stats = defaultdict(int)
    rules = {e["name"]: {"profil": data["profile"][e["profil"]], "tarif": e["tarif"], "quelle": e["quelle"],
                         "stand": data["geprueft"], "status": "ok"} for e in data["tarife"] + data["nur_id"]}
    mapping.apply(rows, data, rules, datetime.fromisoformat(at), stats)
    return stats


class OsmTests(unittest.TestCase):
    def test_specific_access_and_restricted_categories(self):
        lots = [feature("n" + str(i), {"amenity": "parking", "fee": "no", "access": "yes", **tags})
                for i, tags in enumerate([{"motorcar": "no"}, {"motorcar": "customers", "motor_vehicle": "yes"},
                                          {"parking": "bus"}, {"parking": "charging"}, {"access": "private", "motorcar": "yes"},
                                          {"access": "destination"}, {"motor_vehicle:conditional": "no @ (Mo)"},
                                          {"access": "yes;private"}, {"capacity": "3", "capacity:disabled": "3"}])]
        rows, _ = osm(lots)
        self.assertEqual([row["id"] for row in rows], ["osm:node/4", "osm:node/5", "osm:node/6", "osm:node/7"])
        self.assertEqual(rows[0]["f"], "no")
        self.assertTrue(all(row["q"] and "f" not in row for row in rows[1:]))
        self.assertEqual(rows[2]["tags"]["motor_vehicle:conditional"], "no @ (Mo)")

    def test_fee_and_charge_conditions_are_never_dropped(self):
        tags = {"amenity": "parking", "parking": "surface"}
        variants = [{"fee:conditional": "yes @ (Mo-Sa 09:00-20:00)"}, {"charge:conditional": "2 EUR/hour @ (PH)"},
                    {"fee": "no", "charge": "5 EUR/day"}, {"fee": "no", "fee:conditional": "yes @ (Mo)"},
                    {"fee": "no", "charge:conditional": "1 EUR/hour @ (Su)"}, {"name": "ohne Gebührentag"}]
        rows, stats = osm([feature(f"n{i}", {**tags, **item}) for i, item in enumerate(variants)])
        self.assertEqual(stats["untagged_lots"], 1)
        self.assertEqual(rows[0]["fc"], variants[0]["fee:conditional"])
        self.assertEqual(rows[1]["cc"], variants[1]["charge:conditional"])
        self.assertEqual(rows[2]["preisstatus"], "Konflikt")
        self.assertTrue(all("f" not in r and "layer" not in r for r in rows[:5]))
        self.assertEqual(rows[-1]["layer"], "u")

    def test_osmium_id_geometry_and_rounded_tile(self):
        polygon = {"id": "a11", "geometry": {"type": "Polygon", "coordinates": [
            [[9, 48], [9.1, 48], [9.1, 48.1], [9, 48.1], [9, 48]],
            [[9.02, 48.02], [9.02, 48.08], [9.08, 48.08], [9.08, 48.02], [9.02, 48.02]]]},
            "properties": {"amenity": "parking", "fee": "yes", "@timestamp": "2025-01-02T03:04:05Z"}}
        point = feature("n3", {"amenity": "parking", "fee": "yes"})
        point["geometry"]["coordinates"] = [9.0499999, 48.499999]
        rows, _ = osm([polygon, polygon, point])
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["id"], "osm:relation/5")
        self.assertEqual(rows[0]["ts"], polygon["properties"]["@timestamp"])
        self.assertFalse(9.02 < rows[0]["o"] < 9.08 and 48.02 < rows[0]["a"] < 48.08)
        self.assertEqual(tile_key(rows[1]["a"], rows[1]["o"]), "970_181")

    def test_street_sides_and_legacy_tags(self):
        line = [[9.21, 48.5], [9.23, 48.5]]
        tags = {"parking:both": "lane", "parking:both:fee": "yes", "parking:left": "no"}
        scenarios = [tags, {"parking:both": "lane", "parking:left:charge:conditional": "1 EUR/hour @ (Mo)"},
                     {"parking:left": "separate", "parking:right": "on_kerb", "parking:right:maxstay:conditional": "1 hour @ (Mo)"},
                     {"parking:both": "lane", "parking:both:fee": "no", "parking:left:motorcar": "no"},
                     {"parking:lane:both": "parallel", "parking:condition:both": "ticket"},
                     {"parking:left": "lane", "parking:left:fee": "no", "parking:left:restriction:conditional": "no_parking @ (Mo)"}]
        rows, _ = osm(streets=[feature(f"w{i}", t, line) for i, t in enumerate(scenarios)])
        self.assertEqual([r["id"] for r in rows], ["osm:way/0:right", "osm:way/1:left", "osm:way/2:right",
                                                   "osm:way/3:right", "osm:way/4:both", "osm:way/5:left"])
        self.assertTrue(all(r["o"] == 9.22 for r in rows))
        self.assertEqual(rows[1]["cc"], "1 EUR/hour @ (Mo)")
        self.assertEqual(rows[2]["mc"], "1 hour @ (Mo)")
        self.assertEqual(rows[4]["f"], "yes")
        self.assertEqual(rows[5]["q"], 1)
        self.assertNotIn("f", rows[5])

    def test_warning_requires_two_different_neighbours(self):
        base = {"a": 48.50, "o": 9.20, "k": "street_side"}
        free = {**base, "f": "no", "id": "osm:way/1"}
        paid = {**base, "f": "yes", "id": "osm:way/2"}
        rows = [free, paid, dict(paid)]
        build_tiles.doubtful_free(rows, defaultdict(int))
        self.assertNotIn("fq", free)
        rows.append({**paid, "id": "osm:way/3"})
        build_tiles.doubtful_free(rows, defaultdict(int))
        self.assertEqual(free["fq"], 1)
        self.assertNotIn("f", free)

    def test_osmium_unix_timestamp_and_condition_without_parking_kind(self):
        f = feature("w7", {"@timestamp": 1798329600, "parking:left:charge:conditional": "2 EUR/hour @ (PH)"},
                    [[9.21, 48.5], [9.23, 48.5]])
        rows, _ = osm(streets=[f])
        self.assertEqual(rows[0]["ts"], "2026-12-27T00:00:00Z")
        self.assertEqual(rows[0]["q"], 1)
        self.assertIn("cc", rows[0])
        self.assertNotIn("f", rows[0])


class MobiTests(unittest.TestCase):
    def test_blank_is_not_free(self):
        for uid, fields in (("esslingen", {"has_fee": False}), ("heidelberg_easypark", {"has_fee": False}),
                            ("test", {"description": "1h mit Parkscheibe"}), ("test", {"has_fee": None}),
                            ("test", {"has_fee": False, "fee_description": "Kostenlos für die erste Stunde, danach 2€/h"})):
            row = mobidata.convert(site(**fields), uid)
            self.assertNotEqual(row.get("f"), "no")
        self.assertEqual(mobidata.convert(site(description="Gebührenfrei"), "test")["f"], "no")
        self.assertEqual(mobidata.convert(site(has_fee=False), "vrs-p-r")["f"], "no")

    def test_kehl_conflict_and_charge(self):
        data = {"fee_description": "Mo-Sa_9-18h;1,00€/h"}
        free = mobidata.convert(site(has_fee=False, **data), "park_raum_check_kehl")
        self.assertEqual(free["preisstatus"], "Konflikt")
        paid = mobidata.convert(site(has_fee=True, **data), "park_raum_check_kehl")
        self.assertEqual(paid["fc"], "yes @ (Mo-Sa 09:00-18:00)")
        self.assertEqual(paid["c"], "1.00 EUR/hour")
        self.assertIsNone(mobidata.charge_from("1,00€/h; danach 2,00€/h"))

    def test_reutlingen_19100(self):
        data = site(id=19100, original_uid="INFRA-de:08415:22006-PARKPLATZ-7",
                    description="Gebührenpflicht 9 - 20 Uhr, Höchstparkdauer 2 Stunden, ab 20 Uhr nur Bewohnerparken",
                    external_identifiers=[{"type": "OSM", "value": "https://www.openstreetmap.org/way/1396233536"}])
        row = mobidata.convert(data, "bfrk_bw_car")
        self.assertEqual(row["gebuehrenzeit"], "09:00-20:00")
        self.assertEqual(row["m"], "120 minutes")
        self.assertIn("Bewohner", row["zugang"])
        self.assertEqual(row["q"], 1)
        self.assertEqual(row["osm_ref"], "osm:way/1396233536")
        self.assertNotIn("c", row)
        self.assertNotIn("fc", row)

    def test_resident_rule_never_overwritten(self):
        restrictions = [{"type": "RESIDENT", "hours": "Mo-Fr 8-20"}, {"type": "RESIDENT", "hours": "Sa 8-13"},
                        {"max_stay": "PT2H", "hours": "Mo-Sa 9-20"}]
        row = mobidata.convert(site(opening_hours="Mo-Sa 07:00-20:00", has_fee=False, restrictions=restrictions), "test")
        self.assertEqual(row["h"], "Mo-Sa 07:00-20:00")
        self.assertEqual(row["q"], 1)
        self.assertNotIn("f", row)
        self.assertEqual(row["daten"]["restrictions"], restrictions)
        self.assertEqual(row["mc"], "120 minutes @ (Mo-Sa 09:00-20:00)")

    def test_no_paid_assumptions_from_survey(self):
        row = mobidata.convert(site(has_fee=True, fee_description="Gebührenpflichtiges Parken; Gebührenpflichtig: Mo-Sa 8-20; "
                                                                "Gebührenpflichtiges Parken: 60 min"), "friedrichshafen_easypark")
        self.assertNotIn("c", row)
        self.assertNotIn("e", row)
        self.assertEqual(row["fc"], "yes @ (Mo-Sa 08:00-20:00)")
        self.assertEqual(row["mc"], "60 minutes @ (Mo-Sa 08:00-20:00)")
        self.assertIsNone(mobidata.convert(site(restrictions=[{"type": "DISABLED"}]), "bahn_v2"))

    def test_missing_coordinates_and_identity_are_invalid(self):
        for change in ({"lon": None}, {"lat": float("nan")}, {"original_uid": ""}, {"has_fee": "false"}):
            with self.assertRaises(ValueError):
                mobidata.validate_site(site(**change))
        data = site()
        data.pop("lon")
        with self.assertRaises(KeyError):
            mobidata.validate_site(data)

    def test_time_parser(self):
        self.assertEqual(hours.de_hours("Werktags 8-18"), "Mo-Sa 08:00-18:00; PH off")
        self.assertEqual(hours.de_hours("Mo-Fr_8-18/Sa_8-13"), "Mo-Fr 08:00-18:00; Sa 08:00-13:00")
        self.assertEqual(hours.de_hours("Sa 8-14 Mo, Di, Mi, Do, Fr 8-19"), "Sa 08:00-14:00; Mo-Fr 08:00-19:00")
        for invalid in ("Mo-Sa 25-18 Uhr", "Mo-Sa 9-21 Uhr, aber nur Kunden", "Mo 9:60-18:00", "ab 20 Uhr", "Sa 8-8 Uhr"):
            self.assertIsNone(hours.de_hours(invalid))


class MappingTests(unittest.TestCase):
    def setUp(self):
        self.data = tariffs.load()

    def test_wrong_radius_is_never_an_assignment(self):
        row = {"a": 48.83378, "o": 9.31927, "id": "osm:way/555", "n": "Schwanen", "k": "surface", "f": "yes"}
        stats = mapped(self.data, [row])
        self.assertNotIn("t", row)
        self.assertEqual(stats["radius_gesperrt"], 1)
        self.assertTrue(row["nur_details"])

    def test_apcoa_and_pr_separate(self):
        rows = [mobidata.convert(site(id=7282, original_uid="6737", name="Reutlingen, Unter den Linden", lat=48.496899, lon=9.207671,
                                      address="Unter den Linden 8, 72764 Reutlingen", has_fee=True), "apcoa"),
                mobidata.convert(site(id=44930, original_uid="587", name="Bahnhofstraße"), "reutlingen"),
                mobidata.convert(site(id=44916, original_uid="299", name="Burkhardt+Weber-Straße"), "reutlingen")]
        mapped(self.data, rows)
        self.assertIn("Kalendertag", rows[0]["t"])
        self.assertNotIn("6,00 €", rows[0]["t"])
        self.assertTrue(all("t" not in r and "c" not in r for r in rows[1:]))

    def test_moved_id_and_wrong_name_stay_blocked(self):
        for update in ({"a": 49.5}, {"n": "P+R Hauptbahnhof"}, {"f": "no"}):
            row = {"a": 49.48809, "o": 8.46379, "n": "D3", "k": "multi-storey",
                   "id": "parkapi:mannheim:D3", **update}
            mapped(self.data, [row])
            self.assertNotIn("t", row)
            self.assertEqual(row["preisstatus"], "Konflikt")

    def test_mannheim_exact_aliases_and_ambiguous_neighbours(self):
        names = [("osm:way/387015257", "N6 Standard"), ("osm:node/3802427261", "N6 Komfort"),
                 ("osm:way/51909567", "Parkplatz Hbf P4"), ("osm:node/1671649150", "Hauptbahnhof P3")]
        rows = [{"a": 49.4849, "o": 8.4697, "id": fid, "n": name, "f": "yes", "k": "multi-storey"}
                for fid, name in names]
        rows[2].update(a=49.47922, o=8.47489)
        rows[3].update(a=49.47952, o=8.47466)
        rows[2]["c"] = rows[3]["c"] = "2 EUR/hour"
        mapped(self.data, rows)
        self.assertNotEqual(rows[0]["site_id"], rows[1]["site_id"])
        self.assertIn("13,50 €", rows[0]["t"])
        self.assertIn("0,60 €", rows[2]["t"])
        self.assertNotIn("c", rows[2])
        self.assertEqual(rows[3]["c"], "2 EUR/hour")
        self.assertNotIn("t", rows[3])

    def test_federnseeplatz_switch_requires_both_references(self):
        geom = {"type": "Polygon", "coordinates": [[[9.2083, 48.4933], [9.2089, 48.4933], [9.2089, 48.4936],
                                                    [9.2083, 48.4936], [9.2083, 48.4933]]]}
        osm_row = {"a": 48.49341, "o": 9.20854, "k": "surface", "id": "osm:way/52154649", "f": "yes", "flaeche": geom}
        api_row = mobidata.convert(site(id=864, original_uid="724", name="Federnseestraße", lat=48.49345, lon=9.20859,
                                        address="Federnseestraße, Reutlingen"), "reutlingen")
        mapped(self.data, [osm_row, api_row])
        self.assertNotIn("t", api_row)
        mapped(self.data, [osm_row], "2027-01-01T00:00:00+01:00")
        self.assertNotIn("t", osm_row)
        mapped(self.data, [osm_row, api_row], "2027-01-01T00:00:00+01:00")
        self.assertIn("16,7 Minuten", api_row["t"])
        self.assertTrue(osm_row["nur_details"])
        start = datetime.fromisoformat("2027-01-02T10:00:00+01:00")
        self.assertEqual(tariffs.quote_record(api_row, start, start + timedelta(minutes=20), ticket="automat"), 100)
