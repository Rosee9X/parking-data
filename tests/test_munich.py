import unittest

from shapely import LineString, STRtree, box

from scripts import munich
from scripts.sources import ChangedTariff

PROOF = {"ts": "2026-12-30T08:00:00Z", "sha256": "checked"}


def street(**extra):
    return {"id": "osm:way/1:left", "src": "osm", "k": "lane", "s": "Teststraße", "a": 48.14, "o": 11.57,
            "linie": [[11.569, 48.14], [11.571, 48.14]], "seite": "left", "f": "yes", **extra}


def side(group=munich.MIXED, text="Mischparken 9-23 Uhr", lat=48.14005, area="Test", name="Teststr."):
    return {"id": group, "ts": PROOF["ts"], "quellenabruf": PROOF["ts"],
            "geometrie": {"type": "LineString", "coordinates": [[11.569, lat], [11.571, lat]]},
            "daten": {"strasse": name, "prm_name": area, "parkregel_gruppe": group, "parkregel_beschreibung": text}}


class MunichTests(unittest.TestCase):
    def setUp(self):
        self.areas = {"Test": box(11.56, 48.13, 11.58, 48.15)}

    def test_sides_by_direction_and_name(self):
        sides = [side(), side("Bewohnerparken", "Bewohnerparken 9-23 Uhr", lat=48.13995),
                 side("Taxi", "Taxi", name="Andere Straße")]
        lines = [munich._project(LineString(r["geometrie"]["coordinates"])) for r in sides]
        index = STRtree(lines)
        for label, expected in (("left", [sides[0]]), ("right", [sides[1]]), ("both", sides[:2])):
            row = street(seite=label)
            found = munich._match(row, index, sides, lines)
            self.assertCountEqual(found, expected)
            status = munich._assign(row, found, self.areas, PROOF)
            if label == "left":
                self.assertEqual(status, "zugeordnet")
                self.assertEqual(row["e"], "ab")
                self.assertEqual(row["fc"], "yes @ (Mo-Su 09:00-23:00)")
            else:
                self.assertTrue(row["nur_details"])
                self.assertNotIn("t", row)
        self.assertEqual(munich._match(street(s="Andere Straße"), index, sides, lines), [sides[2]])

    def test_public_hours_and_maximum(self):
        row = street(fc="no @ (23:00-33:00; Su; PH)")
        self.assertEqual(munich._assign(row, [side()], self.areas, PROOF), "zugeordnet")
        self.assertEqual(row["fc"], "yes @ (Mo-Sa 09:00-23:00; PH off)")
        self.assertIn("11,00 €", row["t"])
        row = street(fc="no @ 23:00-09:00, Su,PH")
        rule = side(munich.SHORT, "Kurzzeitparken 2h 9-23 Uhr, Bewohnerparken 18-23 Uhr")
        self.assertEqual(munich._assign(row, [rule], self.areas, PROOF), "zugeordnet")
        self.assertEqual(row["h"], "Mo-Sa 09:00-18:00; PH off")
        self.assertEqual(row["mc"], "120 minutes @ (Mo-Sa 09:00-18:00; PH off)")
        self.assertNotIn("11,00 €", row["t"])
        row = street(f="no")
        self.assertEqual(munich._assign(row, [side()], self.areas, PROOF), "widerspruechlich")
        self.assertEqual(row["fq"], 1)
        self.assertNotIn("f", row)

    def test_disc_reservations_and_unapproved_areas(self):
        row = street(f="no")
        rule = side(munich.DISC, "Parkscheibe 4h 9-23 Uhr, Bewohner frei")
        self.assertEqual(munich._assign(row, [rule], self.areas, PROOF), "parkscheibe")
        self.assertEqual((row["d"], row["mc"]), (1, "240 minutes @ (Mo-Su 09:00-23:00)"))
        for restriction in munich.RESTRICTED:
            row = street(f="no")
            self.assertEqual(munich._assign(row, [side(restriction)], self.areas, PROOF), "gesperrt")
            self.assertTrue(row["nur_details"])
            self.assertNotIn("f", row)
        for row in (street(q=1), street(layer="u"), street(k="underground"), street(pr=1), street(c="2 EUR/hour")):
            self.assertEqual(munich._assign(row, [side()], self.areas, PROOF), "offen")
        self.assertEqual(munich._assign(street(), [side()], {}, PROOF), "offen")

    def test_tariff_change_blocks_old_price_and_missing_proof(self):
        with self.assertRaises(ChangedTariff):
            munich.document(lambda url: b"new version", PROOF["ts"])
        row = street()
        self.assertEqual(munich._assign(row, [side()], self.areas, None), "offen")
        self.assertNotIn("t", row)
        self.assertNotIn("e", row)
