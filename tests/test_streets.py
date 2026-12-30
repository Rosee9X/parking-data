import unittest
from collections import defaultdict
from datetime import date
from hashlib import sha256
from unittest.mock import patch

from pyproj import Transformer

from scripts import cities, pack, streets
from scripts.sources import ChangedTariff

NOW = "2026-12-30T12:00:00Z"
PROOF = {"ts": NOW, "sha256": cities.KOELN_SHA}
CONDITION = "yes @ (Mo-Sa 09:00-20:00)"


def meter(number, **extra):
    return {"a": 50.94, "o": 6.95, "id": f"koeln:{number}", "src": "koeln", "k": "street_side",
            "ts": "2026-11", "preisquelle": "https://www.offenedaten-koeln.de/", "preisstand": "2026-11",
            "quellenabruf": NOW, "lizenz": cities.KOELN_LICENSE, "c": "1.00 EUR/15 minutes",
            "fc": CONDITION, "mc": "240 minutes @ (Mo-Sa 09:00-20:00)", **extra}


def street(**extra):
    return {"a": 50.94, "o": 6.95, "id": "osm:way/9:left", "src": "osm", "k": "lane", "f": "yes", **extra}


class StreetTests(unittest.TestCase):
    def test_rate_change_and_exceptions(self):
        rows = [meter(1), meter(2, c="0.50 EUR/15 minutes"), meter(3, tagesticket=True),
                meter(4, freiticket={"minuten": 15}),
                meter(5, daten={"aufstellort": "Frohngasse (Zoobrücke links)"}),
                meter(6, daten={"aufstellort": "Riehler Str.", "abschnitt_von": "An der Schanz",
                                "abschnitt_bis": "Frohngasse"})]
        self.assertEqual(cities.koeln_prices(rows, date(2026, 12, 18), PROOF), 0)
        self.assertNotIn("e", rows[0])
        self.assertEqual(cities.koeln_prices(rows, date(2026, 12, 19), PROOF), 4)
        self.assertEqual([r.get("e") for r in rows], ["ab", "ab", None, None, None, None])
        self.assertTrue(all("c" not in row and "f" not in row and row["fc"] for row in rows[2:]))
        self.assertEqual(rows[4]["sondertarif"]["cent"], 600)
        self.assertEqual(rows[5]["sondertarif"]["minuten"], 720)
        self.assertEqual(cities.koeln_prices([meter(7)], date(2026, 12, 30)), 1)
        with patch.object(cities, "KOELN_SHA", sha256(b"old").hexdigest()):
            with self.assertRaises(ChangedTariff):
                cities.koeln_order(lambda url: b"new", NOW)

    def test_all_meters_must_agree_and_nearby_unknown_blocks(self):
        a, b = meter(1, e="ab"), meter(2, e="ab")
        x, y = streets.UTM.transform(a["o"], a["a"])
        backward = Transformer.from_crs(25832, 4326, always_xy=True)
        b["o"], b["a"] = backward.transform(x + 79, y)
        row = street()
        stats = defaultdict(int)
        streets.apply_meters([row, a, b], "koeln", stats)
        self.assertEqual(row["tarifautomaten"], ["koeln:1", "koeln:2"])
        self.assertEqual(pack._legacy(row)["e"], "ab")
        self.assertEqual(row["c"], "1.00 EUR/15 minutes")
        self.assertEqual(row["mc"], a["mc"])
        for other in (dict(b, c="0.50 EUR/15 minutes"), dict(b, c=None), dict(b, mc="60 minutes @ (Mo-Sa 09:00-20:00)"),
                      dict(b, fc="yes @ (Mo-Fr 09:00-18:00)")):
            row = street()
            streets.apply_meters([row, a, other], "koeln", stats)
            self.assertNotIn("c", row)
            self.assertNotIn("e", row)
        b["o"], b["a"] = backward.transform(x + 81, y)
        row = street()
        streets.apply_meters([row, b], "koeln", stats)
        self.assertNotIn("c", row)

    def test_restricted_and_private_areas_or_other_prices_are_never_overwritten(self):
        for other in ({"k": "underground"}, {"k": "multi-storey"}, {"k": "surface"}, {"pr": 1}, {"q": 1},
                      {"n": "P+R Hauptbahnhof"}, {"s": "Hauptstraße", "n": "Parkhaus West"}, {"fq": 1},
                      {"fc": "yes @ (Mo-Fr 09:00-18:00)"}, {"c": "3 EUR/hour"}, {"d": 1},
                      {"fc": "no @ (Mo-Fr 09:00-18:00)"}, {"f": "no"}):
            row = street(**other)
            streets.apply_meters([row, meter(1, e="ab")], "koeln", {})
            self.assertEqual(row.get("c"), other.get("c"))
            self.assertNotIn("e", row)
        row = street(fc=CONDITION[:-1] + "; PH off)")
        streets.apply_meters([row, meter(1, e="ab")], "koeln", {})
        self.assertIn("PH off", row["fc"])
        self.assertIn("PH off", row["mc"])

    def test_coverage_counts_conditional_and_unknown_separately(self):
        rows = [street(), street(c="1 EUR/hour"), street(q=1), street(f="no"), street(fc="no @ (Tu 10:00-13:00)"),
                street(fc="yes @ (Mo-Fr 09:00-20:00)"), street(fc="yes @ (Su 12:00-13:00)"),
                street(fc="yes @ (invalid)"), street(nur_details=True)]
        self.assertEqual(streets.coverage(rows), {"mit_preis": 1, "ohne_preis": 2, "zugang_offen": 1,
                                                  "bedingung_offen": 1})
        self.assertTrue(streets._tuesday("no @ (23:00-33:00; Su; PH)"))
        self.assertTrue(streets._tuesday("no @ 23:00-09:00, Su,PH"))
        self.assertIsNone(streets._tuesday("no @ (23:00-09:00; Su; PH; residents)"))
