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

    def test_reserved_parking_is_not_public(self):
        base = {"amenity": "parking", "parking": "street_side", "fee": "yes"}
        lots = [feature("n" + str(i), dict(base, parking_space=value))
                for i, value in enumerate(("disabled", "charging", "taxi", "car_sharing", "residents"))]
        lots.extend([feature("n6", dict(base, **{"restriction:conditional": "no_stopping @ (Mo)"})),
                     feature("n7", dict(base, **{"access:conditional": "yes @ residents"})),
                     feature("n8", dict(base, capacity="5", **{"capacity:disabled": "1"}))])
        rows, _ = osm(lots)
        self.assertEqual([r["id"] for r in rows if not r.get("nur_details")], ["osm:node/8"])

    def test_only_disabled_spaces_are_excluded_even_without_total_capacity(self):
        base = {"amenity": "parking", "parking": "street_side", "fee": "no", "access": "yes", "capacity:disabled": "2"}
        lots = [feature("n1686337257", dict(base, description="2 Rolliparkplätze")),
                feature("n2", dict(base, capacity="3", description="2 Rolliparkplätze")),
                feature("n3", dict(base, description="2 Rolliparkplätze und 1 Normalplatz")),
                feature("n4", dict(base, capacity="2"))]
        rows, stats = osm(lots)
        self.assertEqual([row["id"] for row in rows], ["osm:node/2", "osm:node/3"])
        self.assertEqual(stats["osm_excluded"], 2)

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

    def test_berlin_street_area_keeps_full_geometry_for_zone_check(self):
        geom = {"type": "Polygon", "coordinates": [[[13.39, 52.52], [13.4, 52.52], [13.4, 52.521],
                                                     [13.39, 52.521], [13.39, 52.52]]]}
        base = {"amenity": "parking", "parking": "street_side", "fee": "yes"}
        lots = [dict(feature("a10", base), geometry=geom), dict(feature("a12", dict(base, parking="surface")), geometry=geom),
                feature("n7", base)]
        rows, _ = osm(lots)
        self.assertEqual(rows[0]["flaeche"], geom)
        self.assertTrue(all("flaeche" not in row for row in rows[1:]))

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
        self.assertTrue(rows[5]["nur_details"])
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

    def test_separate_ticket_units_keep_original_scope(self):
        items = ["10.30 EUR/14 hours", "0.40 EUR/15 minutes;6.00 EUR/day", "12 EUR/24h",
                 "2 EUR; 4 EUR/day", "1 EUR/hour; kostenlos", "1 EUR/hour; 0 EUR/day"]
        rows, _ = osm([feature(f"n{i}", {"amenity": "parking", "fee": "yes", "charge": v}) for i, v in enumerate(items)])
        self.assertEqual([r["t"] for r in rows[:3]], ["10,30 € pro 14 Stunden", "0,40 € pro 15 Minuten; 6,00 € pro Tag",
                                                       "12 € pro 24 Stunden"])
        self.assertTrue(all("c" not in r and "t" not in r for r in rows[3:]))
        self.assertEqual(rows[1]["preisquelle"], "https://www.openstreetmap.org/node/1")
        self.assertTrue(all("c" not in row for row in rows[:3]))

    def test_day_price_only_for_a_single_unconditional_rate(self):
        base = {"amenity": "parking", "fee": "yes", "charge": "4 € pro Tag"}
        variants = [{}, {"charge": "4.50 EUR/day"}, {"charge": "4 EUR/24h"}, {"charge": "4 EUR/day;10 EUR/week"},
                    {"fee:conditional": "no @ (Su)"}, {"charge:conditional": "2 EUR/day @ (Sa)"},
                    {"fee": "no"}, {"charge": "0 EUR/day"}, {"charge": "max. 4 € pro Tag"}]
        rows, _ = osm([feature(f"n{i}", {**base, **variant}) for i, variant in enumerate(variants)])
        self.assertEqual((rows[0]["t"], rows[0]["c"]), ("4 € pro Tag", "4.00 EUR/day"))
        self.assertEqual((rows[1]["t"], rows[1]["c"]), ("4,50 € pro Tag", "4.50 EUR/day"))
        self.assertTrue(all("c" not in row for row in rows[2:]))

    def test_conflicting_parking_conditions_and_explicit_units(self):
        base = {"amenity": "parking", "parking": "surface"}
        items = [{"fee": "no", "parking:condition": "disc;residents"},
                 {"fee": "no", "parking:condition": "ticket"},
                 {"fee": "no", "authentication:disc:conditional": "yes @ (Mo-Fr 08:00-17:00)"},
                 {"fee": "no", "opening_hours": "closed"},
                 {"fee": "yes", "charge": "1€ pro Stunde"},
                 {"fee": "yes", "charge": "1,50 EUR/15 min"},
                 {"fee": "yes", "charge": "2 EUR/day"},
                 {"fee": "yes", "charge": "0 EUR/hour"},
                 {"fee": "yes", "charge": "gratis 15 min; 2 EUR/hour"},
                 {"fee": "yes", "charge": "1 EUR/hour", "access": "destination"}]
        rows, _ = osm([feature(f"n{i}", {**base, **item}) for i, item in enumerate(items)])
        self.assertTrue(all("f" not in row for row in rows[:4]))
        self.assertEqual(rows[1]["preisstatus"], "Konflikt")
        self.assertEqual([r.get("c") for r in rows[4:6]], ["1.00 EUR/hour", "1.50 EUR/15 minutes"])
        self.assertEqual(rows[6]["t"], "2 € pro Tag")
        self.assertEqual(rows[6]["c"], "2.00 EUR/day")
        self.assertTrue(all("c" not in row and "t" not in row for row in rows[7:]))
        self.assertEqual(rows[8]["tags"]["charge"], items[8]["charge"])


class MobiTests(unittest.TestCase):
    def test_blank_is_not_free(self):
        for uid, fields in (("esslingen", {"has_fee": False}), ("heidelberg_easypark", {"has_fee": False}),
                            ("test", {"description": "1h mit Parkscheibe"}), ("test", {"has_fee": None}),
                            ("test", {"has_fee": False, "fee_description": "Kostenlos für die erste Stunde, danach 2€/h"})):
            row = mobidata.convert(site(**fields), uid)
            self.assertNotEqual(row.get("f"), "no")
        self.assertEqual(mobidata.convert(site(description="Gebührenfrei"), "test")["f"], "no")
        self.assertEqual(mobidata.convert(site(has_fee=False), "vrs-p-r")["f"], "no")

    def test_friedrichshafen_two_explicit_free_fields_and_restrictions(self):
        info = {"has_fee": False, "description": "Gebührenfreies Parken",
                "fee_description": "Gebührenfreies Parken", "type": "ON_STREET"}
        row = mobidata.convert(site(**info), "friedrichshafen_easypark")
        self.assertEqual(row["f"], "no")
        self.assertEqual(row["preisstand"], TS)
        for change in ({"has_fee": True}, {"description": "Nur für Kunden"}, {"fee_description": "1€/h"},
                       {"opening_hours": "geschlossen"}, {"realtime_opening_status": "CLOSED"}):
            row = mobidata.convert(site(**{**info, **change}), "friedrichshafen_easypark")
            self.assertNotEqual(row.get("f"), "no")

    def test_friedrichshafen_parkscheibe_only_at_signed_times(self):
        desc = "Parken mit Parkscheibe"
        fee = desc + "; Gebührenfrei: Mo-Fr 0-8 17-24 Sa, So 0-24; Mit Parkscheibe: Mo-Fr 8-17; Parkuhr: 120 min"
        info = {"has_fee": False, "description": desc, "fee_description": fee, "type": "ON_STREET"}
        row = mobidata.convert(site(**info), "friedrichshafen_easypark")
        self.assertEqual(row["d"], 1)
        self.assertEqual(row["mc"], "120 minutes @ (Mo-Fr 08:00-17:00)")
        self.assertEqual(row["preisstatus"], "Unbekannt")
        self.assertTrue({"f", "fc", "c", "t", "m"}.isdisjoint(row))
        for change in ({"has_fee": True}, {"fee_description": fee + "; 1 € pro Stunde"},
                       {"fee_description": fee.replace("8-17", "8-25")}, {"description": "Nur für Kunden"}):
            row = mobidata.convert(site(**{**info, **change}), "friedrichshafen_easypark")
            self.assertNotEqual(row.get("f"), "no")
            self.assertNotIn("parkscheibe_zeit", row)

    def test_explicit_opening_hours_and_closed_days(self):
        for raw, expected in (("24/7", "24/7"), ("Mo-Su 00:00-24:00", "24/7"),
                              ("Mo-Fr 06:00-23:00, Sa 06:00-23:00", "Mo-Fr 06:00-23:00; Sa 06:00-23:00"),
                              ("Mo-Fr 00:00-24:00; Sa off; Su off; PH off", "Mo-Fr 00:00-24:00; PH off")):
            row = mobidata.convert(site(opening_hours=raw), "test")
            self.assertEqual(row["h"], expected)
        for raw in ("Mo-Su 09:00-18:00; Su off", "täglich außer Feiertagen", "Mo-Fr 25:00-8:00"):
            row = mobidata.convert(site(opening_hours=raw, has_fee=False), "test")
            self.assertNotIn("f", row)
            self.assertTrue(row["q"])

    def test_radolfzell_daily_and_weekly_prices(self):
        fee = "1,40€ / 1h; 11,20€ / Tag; 15€ / Woche; 30€ / Monat; Gebührenpflicht gilt Mo-So von 8 bis 19 Uhr"
        row = mobidata.convert(site(has_fee=True, fee_description=fee, description="Parkschein (Dauerparken)"),
                               "radolfzell")
        self.assertEqual(row["t"], "1,40 € pro Stunde; 11,20 € pro Tag; 15 € pro Woche; 30 € pro Monat")
        self.assertEqual(row["fc"], "yes @ (Mo-Su 08:00-19:00)")
        self.assertTrue({"c", "f"}.isdisjoint(row))
        for bad in (fee.replace("11,20€", "0,00€"), fee.replace("/ Tag", "/ Feiertag")):
            row = mobidata.convert(site(has_fee=True, fee_description=bad, description="Parkschein (Dauerparken)"),
                                   "radolfzell")
            self.assertNotIn("t", row)
        closed = mobidata.convert(site(name="Parkhaus (in Sanierung)", has_fee=True, fee_description="2€/h"), "test")
        self.assertTrue(closed["nur_details"])
        self.assertNotIn("c", closed)

    def test_suspicious_amounts_never_produce_a_zero_price(self):
        for text in ("0€/h", "0,00€/h", "50€/0min", "1€/1h und 2€/h"):
            self.assertIsNone(mobidata.charge_from(text))
        for text in ("1 Std.: 0 €; 24 Std.: max. 15 €", "1 Std.: 4 €; 24 Std.: max. 2 €"):
            row = mobidata.convert(site(fee_description=text), "test")
            self.assertEqual(row["preisstatus"], "Konflikt")
            self.assertNotIn("t", row)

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
        self.assertTrue(row["nur_details"])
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
        if not any(e["name"] == "Waiblingen Schwanen" for e in self.data["tarife"]):
            entry = next(e for e in self.data["nur_id"] if e["name"] == "Waiblingen Schwanen")
            self.data["tarife"].append({**entry, "lat": 48.83378, "lon": 9.31927})
            self.data["nur_id"].remove(entry)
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
        for row in rows:
            entry = next(e for e in self.data["nur_id"] if row["id"] in e["ids"])
            self.assertEqual(row["t"], entry["tarif"])
        self.assertNotIn("c", rows[2])
        self.assertNotEqual(rows[2]["site_id"], rows[3]["site_id"])
        self.assertNotIn("c", rows[3])
        self.assertNotIn("bis 30 Minuten: 0,00 €", rows[3]["t"])
        self.assertIn("bis 30 Minuten: 0,00 €", rows[2]["t"])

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
