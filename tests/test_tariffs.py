import json
import tempfile
import unittest
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from scripts import hours, operators, tariffs


def at(text):
    return datetime.fromisoformat(text).replace(tzinfo=tariffs.BERLIN)


def price(profile, start, minutes, **options):
    return tariffs.quote(profile, start, start + timedelta(minutes=minutes), **options)


class TariffTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = tariffs.load()
        # Die Berechnungsbeispiele bleiben stabil, wenn ein Betreiber seine Beträge ändert.
        cls.profiles = json.loads((Path(__file__).parent / "fixtures" / "profile_2026.json").read_text())

    def test_widget_contract(self):
        names = {e["name"] for e in self.data["tarife"]}
        blocked = {e["name"] for e in self.data["nur_id"] if e.get("radius_gesperrt")}
        self.assertEqual(names | blocked, {"Parkhaus Stadtmitte Reutlingen", "Waiblingen Schwanen", "Waiblingen Hallenbad",
                                          "Mannheim N1/N2 Stadthaus", "Mannheim M4a"})
        for entry in self.data["tarife"]:
            self.assertTrue({"name", "tarif", "lat", "lon", "quelle", "stand"} <= entry.keys())
        for entry in self.data["nur_id"] + self.data["gesperrt"]:
            self.assertFalse({"lat", "lon"} & entry.keys())
        self.assertIn("P+R Unter den Linden Reutlingen", {e["name"] for e in self.data["gesperrt"]})

    def test_invalid_tariffs_are_rejected(self):
        changes = [
            lambda d: d["tarife"][0].update(tarif="0,00 €"),
            lambda d: d["nur_id"][0].update(lat=49.48),
            lambda d: d["nur_id"][0].update(ids=d["tarife"][0]["ids"]),
            lambda d: d["profile"]["waiblingen"]["nacht"].update(zeit=["19:00", "06:30"]),
            lambda d: d["stadtzonen"]["reutlingen"]["zonen"][1].update(bis="2027-01-02"),
            lambda d: d["profile"]["stadtmitte"]["tag"].update(maximum=-1),
            lambda d: d["profile"]["d3"]["tag"].update(stufen=[[30, 100], [30, 150]]),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "tarife.json"
            for change in changes:
                bad = deepcopy(self.data)
                change(bad)
                path.write_text(json.dumps(bad))
                with self.assertRaises(ValueError):
                    tariffs.load(path)

    def test_stadtmitte(self):
        p = self.profiles["stadtmitte"]
        start = at("2026-12-29T10:00")
        self.assertEqual([price(p, start, n) for n in (15, 16, 45, 46, 61, 420)], [50, 100, 150, 200, 400, 1200])
        self.assertIsNone(price(p, at("2026-12-29T23:50"), 20))
        self.assertNotIn("24 Std.", tariffs.tariff_text(p))

    def test_apcoa_calendar_vs_24h(self):
        p = self.profiles["apcoa"]
        start = at("2026-12-29T10:00")
        self.assertEqual([price(p, start, n) for n in (60, 61, 360)], [200, 400, 1000])
        self.assertIsNone(price(p, at("2026-12-29T23:50"), 60))
        self.assertEqual(price(self.profiles["sprinkenhof"], at("2026-12-29T23:50"), 720), 3300)
        self.assertIsNone(price(self.profiles["sprinkenhof"], start, 1441))

    def test_waiblingen_day_and_night(self):
        p = self.profiles["waiblingen"]
        day = at("2027-01-01T10:00")
        self.assertEqual([price(p, day, n) for n in (60, 61, 240, 540)], [0, 150, 450, 1200])
        self.assertEqual(price(p, at("2027-01-03T09:00"), 600), 1250)
        night = at("2027-01-01T20:00")
        self.assertEqual([price(p, night, n) for n in (45, 60, 61, 120, 121)], [0, 0, 150, 150, 300])
        self.assertEqual(price(p, at("2027-01-01T07:00"), 60), 0)
        self.assertEqual(price(p, at("2027-01-01T07:00"), 120), 150)
        for start in ("2027-01-01T08:30", "2027-01-01T18:30"):
            self.assertIsNone(price(p, at(start), 60))

    def test_mannheim(self):
        start = at("2026-12-28T11:00")
        for rule, expected in {
            "d3": [100, 150, 300, 450, 600, 750, 850],
            "mpb": [0, 200, 500, 800, 1100, 1350, 1600],
            "p4": [0, 200, 400, 600, 730, 860, 920],
        }.items():
            self.assertEqual([price(self.profiles[rule], start, minutes)
                              for minutes in (30, 60, 120, 180, 240, 300, 360)], expected)
        self.assertEqual(price(self.profiles["d3"], at("2026-12-28T20:00"), 181), 300)
        self.assertEqual(price(self.profiles["mpb"], at("2026-12-28T21:00"), 240), 300)
        self.assertIsNone(price(self.profiles["mpb"], at("2026-12-28T20:45"), 30))

    def test_kunsthalle(self):
        p = self.profiles["kunsthalle"]
        self.assertEqual(price(p, at("2026-12-28T07:00"), 360), 1300)
        self.assertEqual(price(p, at("2026-12-26T07:00"), 360), 1600)
        self.assertIsNone(price(p, at("2026-12-28T07:00"), 841))
        start = at("2026-12-28T18:15")
        self.assertEqual(price(p, start, 360, event=True, paid_at=at("2026-12-28T19:00")), 500)
        self.assertIsNone(price(p, start, 360, event=True, paid_at=at("2026-12-28T21:00")))
        self.assertIsNone(price(p, start, 360, event=True))

    def test_mannheim_station_pricing_distinguishes_car_and_bus(self):
        start = at("2026-12-28T11:00")
        for key, amounts in {"p1": [0, 100, 250, 750, 950, 2150, 2300],
                             "p2": [0, 100, 200, 600, 800, 1900, 2000],
                             "p3": [50, 50, 200, 600, 730, 1160, 1220],
                             "p4": [0, 0, 200, 600, 730, 1160, 1220]}.items():
            self.assertEqual([price(self.profiles[key], start, minutes) for minutes in (15, 16, 60, 180, 181, 600, 601)], amounts)
        for key, value in (("d5", 200), ("h6", 200), ("u2", 250)):
            self.assertEqual(price(self.profiles[key], at("2026-12-28T22:00"), 240), value)
        self.assertIsNone(price(self.profiles["u2"], start, 360))
        self.assertEqual(price(self.profiles["parkhotel"], start, 661), 1800)

    def test_real_elapsed_seconds_across_dst(self):
        for day, expected in (("2027-03-28", 3600), ("2027-10-31", 10800)):
            start, end = at(day + "T01:30"), at(day + "T03:30")
            self.assertEqual(tariffs.duration(start, end), expected)
            self.assertEqual(tariffs.quote(self.profiles["waiblingen"], start, end), 0 if expected == 3600 else 300)
        with self.assertRaises(ValueError):
            tariffs.duration(datetime(2027, 1, 1), datetime(2027, 1, 2))
        with self.assertRaises(ValueError):
            tariffs.duration(at("2027-03-28T02:30"), at("2027-03-28T03:30"))

    def test_zone_switch_in_berlin(self):
        before = datetime(2026, 12, 31, 22, 59, tzinfo=timezone.utc)
        after = before + timedelta(minutes=1)
        self.assertIsNone(tariffs.zone_rule(self.data, "reutlingen", "III b", before))
        self.assertEqual(tariffs.zone_rule(self.data, "reutlingen", "III b", after)["intervall_s"], 1158)
        self.assertEqual(tariffs.zone_rule(self.data, "reutlingen", "III a", after)["intervall_s"], 1002)
        for zone, ts, price, day in (("II", "2026-12-31T10:00", 50, 600), ("III b", "2027-01-02T10:00", 100, 720)):
            start = at(ts)
            end = start + timedelta(minutes=20)
            self.assertEqual(tariffs.zone_quote(self.data, "reutlingen", zone, start, end), price)
            self.assertIsNone(tariffs.zone_quote(self.data, "reutlingen", zone, start, end, ticket="kalendertag"))
            self.assertEqual(tariffs.zone_quote(self.data, "reutlingen", zone, start, end,
                                               ticket="kalendertag", long_stay=True), day)
            self.assertIsNone(tariffs.zone_quote(self.data, "reutlingen", zone, start, end, ticket="EasyPark"))
        self.assertNotIn("parkapi:reutlingen:587", str(self.data["stadtzonen"]["reutlingen"].get("zuordnungen")))

    def test_zone_interval_boundary(self):
        start = at("2027-01-02T09:00")
        for zone, seconds in (("III a", 1002), ("III b", 1158)):
            for extra, price in ((0, 50), (1, 100)):
                end = start + timedelta(seconds=seconds + extra)
                self.assertEqual(tariffs.zone_quote(self.data, "reutlingen", zone, start, end), price)
        self.assertIsNone(tariffs.zone_quote(self.data, "reutlingen", "III b", start, at("2027-01-02T19:01")))

    def test_other_municipal_switches(self):
        for ts, first, heil in (("2026-12-31T10:00", 50, 50), ("2027-01-02T10:00", 100, 100)):
            start = at(ts)
            self.assertEqual(tariffs.zone_quote(self.data, "boeblingen", "1", start, start + timedelta(minutes=30)), first)
            self.assertEqual(tariffs.zone_quote(self.data, "boeblingen", "2", start, start + timedelta(minutes=31)), first + 50)
            self.assertIsNone(tariffs.zone_quote(self.data, "boeblingen", "1", start, start + timedelta(minutes=61)))
            self.assertEqual(tariffs.zone_quote(self.data, "heilbronn", "I", start, start + timedelta(minutes=20),
                                                holiday=False), heil)

    def test_holidays_and_uncertain_boundary(self):
        self.assertTrue(hours.holiday(date(2027, 1, 6), 1))
        self.assertTrue(hours.holiday(date(2027, 3, 8), 2))
        self.assertTrue(hours.holiday(date(2027, 3, 29), 0))
        self.assertTrue(hours.holiday(date(2027, 5, 27), 4))
        self.assertTrue(hours.holiday(date(2027, 11, 17), 128))
        self.assertIsNone(hours.holiday(date(2027, 1, 6), 0))
        self.assertIsNone(hours.holiday(date(2027, 8, 15), 1, certain=True))
        self.assertFalse(hours.holiday(date(2027, 1, 6), 2, certain=True))
        start = at("2027-01-06T10:00")
        row = {"c": "1.50 EUR/15 minutes", "fc": "yes @ (Mo-Sa 08:00-20:00; PH off)"}
        self.assertIsNone(tariffs.quote_record(row, start, start + timedelta(minutes=15), holiday=True))
        self.assertIsNone(tariffs.quote_record(row, start, start + timedelta(minutes=15)))
        self.assertEqual(tariffs.quote_record(row, start, start + timedelta(minutes=15), holiday=False), 150)

    def test_missing_and_contradictory_fee(self):
        start, end = at("2027-01-02T10:00"), at("2027-01-02T11:00")
        for row in ({}, {"f": "yes"}, {"f": "no", "q": 1}, {"f": "no", "c": "1 EUR/hour"},
                    {"f": "no", "fc": "yes @ (Mo-Sa 09:00-19:00)"}, {"c": "0 EUR/hour"},
                    {"f": "no", "h": "Mo-Fr 09:00-18:00"}, {"f": "no", "m": "30 minutes"}):
            self.assertIsNone(tariffs.quote_record(row, start, end))
        self.assertEqual(tariffs.quote_record({"f": "no"}, start, end), 0)

    def test_operator_changed_price_and_unrecognized_terms(self):
        entry = next(e for e in self.data["tarife"] + self.data["nur_id"] if e["profil"] == "stadtmitte")
        source = ("Parkhaus Stadtmitte, Reutlingen Tagestarif je angefangene 15 Minuten, bis zur 1. Stunde 0,60 € "
                  "jede weitere angefangene Stunde 2,00 € Tageshöchstsatz maximaler Tarif pro Tag 12,00 € "
                  "Dauerparkplätze (Monatstarife)").encode()
        parsed = operators.parse(entry, self.profiles["stadtmitte"], source)
        self.assertTrue(parsed["abweichung"])
        self.assertEqual(parsed["profil"]["tag"]["stufen"][0], [15, 60])
        self.assertEqual(self.profiles["stadtmitte"]["tag"]["stufen"][0], [15, 50])
        for bad in (source.replace(b"15 Minuten", b"30 Minuten"), source.replace(b"0,60", b"0,00"),
                    source.replace(b"Reutlingen", b"Aalen"), source.replace(b"Tagestarif", b"Tagestarif ab 2028")):
            with self.assertRaises(ValueError):
                operators.parse(entry, self.profiles["stadtmitte"], bad)
