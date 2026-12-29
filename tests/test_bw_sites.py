import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from scripts import huefner, konstanz, sources

NOW = datetime(2026, 12, 29, 10, tzinfo=timezone.utc)
HUE = ("<title>Parkhaus Am Bahnhof, Reutlingen - PARK SERVICE HÜFNER</title>"
       '<a href="https://www.google.de/maps/dir//Reutlingen, Burkhardt+Weber-Straße 6/@9.208121,48.496105?hl=de">'
       "Routenplaner</a> Parkhaus Am Bahnhof Burkhardt+Weber-Straße 6 72764 Reutlingen 0800"
       " Tagestarif je angefangene 15 Minuten 0,50 € bis 1 Stunde 2,00 € jede weitere 30 Minuten 1,00 €"
       " Tageshöchstsatz maximaler Tarif pro Tag 12,00 € Dauerparkplätze (Monatstarife)"
       " Öffnungszeiten durchgehend geöffnet Ausfahrt durchgehend Sonstige Hinweise Einfahrtshöhe: 2,00 m")


def city(name, hours):
    return ("In Ihrem Browser ist JavaScript deaktiviert. Zum Anzeigen benötigen Sie JavaScript. "
            + name + " Einfahrt: Zugang Öffnungszeiten: " + hours + " Höhenbegrenzung: 2,05 m").encode()


def europabruecke():
    table = " ".join(f"{n} Stunde{'n' if n > 1 else ''} {1.5 * n:.2f} € {n},00 € {n},00 €"
                     for n in range(1, 9)).replace(".", ",")
    return ("Parkhaus Europabrücke Konstanz Reichenaustrasse 70 Öffnungszeiten Täglich von 00:00 bis 24:00 Uhr "
            "Zone A (Ebene 0-2) B (Ebene 3-11) C* (Ebene 12-15) " + table +
            " Tag max. 18,00 € 14,00 € 14,00 € Woche max. 90,00 €").encode()


class BWTests(unittest.TestCase):
    def test_operator_sheet_with_stable_identity(self):
        site = {"id": "parkapi:huefner:21", "a": 48.49655, "o": 9.20848,
                "daten": {"address": "Burkhardt-Weber-Straße 6, 72764 Reutlingen"}}
        url = huefner.BASE + "standort.php?ort=Reutlingen&id=143"

        def parse(raw):
            return huefner._site(site, raw.encode(), url, "Parkhaus Am Bahnhof", NOW.isoformat())

        result = parse(HUE)
        self.assertIn("jede weitere 30 Minuten 1,00 €", result["t"])
        self.assertNotIn("24 Stunden", result["t"])
        self.assertEqual(result["h"], "24/7")
        for changed in (HUE.replace("48.496105", "48.491105"), HUE.replace("Straße 6", "Straße 8"),
                        HUE.replace("Am Bahnhof", "Stadtmitte")):
            with self.assertRaises(ValueError):
                parse(changed)
        for keyword in ("0,00 €", "2,00 € nur für Kunden", "2,00 € ab 2028"):
            self.assertNotIn("t", parse(HUE.replace("2,00 €", keyword)))
        self.assertNotIn("t", parse(HUE + " Zugang nur für Kunden"))

    def test_operator_daily_and_night_rates(self):
        text = ("Tagestarif 06:00 - 19:00 Uhr bis 30 Minuten kostenlos bis 60 Minuten 1,00 € "
                "jede weitere angefangene 30 Minuten 0,50 € Nachttarif 19:00 - 06:00 Uhr pauschal 2,00 € "
                "Tageshöchstsatz maximaler Tarif pro Tag 7,00 € Dauerparkplätze")
        self.assertIn("bis 30 Minuten kostenlos", huefner._tariff(text))
        self.assertIn("Nachttarif 19:00 - 06:00 Uhr", huefner._tariff(text))
        self.assertIsNone(huefner._tariff(text.replace("bis 30 Minuten", "bis 30 Minuten nur mit Ticket")))
        self.assertIsNone(huefner._tariff(text.replace("pauschal 2,00 €", "pauschal 2,00 € ab Sonntag")))
        with self.assertRaises(ValueError):
            huefner._tariff(text.replace("19:00 Uhr", "24:15 Uhr"))

    def test_pforzheim_address_requires_both_site_identifiers(self):
        first = {"id": "parkapi:huefner:28", "n": "Pforzheim Stadttheater ", "cap": 244, "k": "underground",
                 "a": 48.88954, "o": 8.70094, "f": "yes", "daten": {"address": "Am Waisenhausplatz 5, 75157 Pforzheim"}}
        second = {"id": "parkapi:pforzheim:10", "n": "Tiefgarage Stadttheater", "cap": 244, "k": "underground",
                  "a": 48.88991, "o": 8.70133, "f": "yes",
                  "daten": {"address": "Tiefgarage Stadttheater Am Waisenhausplatz 5 75175 Pforzheim"}}
        self.assertEqual(huefner._pforzheim(first, {second["id"]: second}), "Am Waisenhausplatz 5 75175 Pforzheim")
        for change in ({"cap": 240}, {"q": 1}, {"o": 8.71}, {"n": "Parkhaus Marktplatz"}, {"f": "no"}):
            self.assertIsNone(huefner._pforzheim(first, {second["id"]: {**second, **change}}))
        self.assertIsNone(huefner._pforzheim(first, {}))
        huefner._merge_pforzheim(second, {first["id"]: first}, [])
        self.assertTrue(first["nur_details"])
        self.assertNotIn("t", first)

    def test_theatre_advance_payment_is_not_a_night_tariff(self):
        text = ("Tagestarif 06:00 - 19:00 Uhr bis 30 Minuten kostenlos bis 45 Minuten 1,50 € "
                "bis 60 Minuten 2,00 € jede weitere angefangene Stunde 2,00 € "
                "Tagestarif Sonn- und Feiertag maximal 3,00 € Nachttarif 19:00 - 06:00 maximal 3,00 € "
                "Vorauszahlung an Kasse 7 + 8 ab Einfahrtszeit 18:00 Uhr möglich. "
                "Zwischen 18:00 und 19:00 Uhr gilt der Tagtarif. "
                "Tageshöchstsatz maximaler Tarif pro Tag 15,00 € Dauerparkplätze")
        price = huefner._tariff(text)
        self.assertIn("Zwischen 18:00 und 19:00 Uhr gilt der Tagtarif", price)
        self.assertIn("Sonn- und Feiertag maximal 3,00 €", price)
        for wrong in ("bis 60 Minuten 1,00 €", "bis 60 Minuten 0,00 €", "bis 60 Minuten 2,00 € nur für Kunden"):
            self.assertIsNone(huefner._tariff(text.replace("bis 60 Minuten 2,00 €", wrong)))
        self.assertIsNone(huefner._tariff(text.replace("19:00 - 06:00", "18:00 - 06:00")))

    def test_official_entry_windows_and_closures(self):
        raw = city("Parkhaus Altstadt", "Einfahrt: Täglich ohne Einschränkung von 06:30 Uhr bis 01:30 Uhr "
                                       "Ausfahrt: 24 Stunden möglich")
        self.assertEqual(konstanz._city("0", raw)["h"], "Mo-Su 06:30-01:30")
        closed = city("Parkhaus Augustiner / Karstadt wegen Umbau geschlossen.", "24 Std.")
        self.assertTrue(konstanz._city("1", closed)["geschlossen"])
        with self.assertRaises(ValueError):
            konstanz._city("1", raw)

    def test_operator_zone_table(self):
        data = konstanz._operator("46", europabruecke())
        self.assertIn("A: 1 Std. 1,50 €", data["t"])
        self.assertIn("C: 1 Std. 1,00 €", data["t"])
        self.assertNotIn("c", data)
        for wrong in (b"10,00", b"0,00", b"9,00"):
            with self.assertRaises(ValueError):
                konstanz._operator("46", europabruecke().replace(b"10,50", wrong))

    def test_operator_city_disagreement(self):
        raw = city("Parkhaus Altstadt", "Einfahrt: Täglich ohne Einschränkung von 06:30 Uhr bis 01:30 Uhr "
                                       "Ausfahrt: 24 Stunden möglich")
        operator = ("Parkhaus Altstadt (Laube) Konstanz Untere Laube 26 Öffnungszeiten "
                    "Täglich von 00:00 bis 24:00 Uhr").encode()
        record = {"id": "parkapi:konstanz:0", "src": "parkapi:konstanz", "n": "Parkhaus Altstadt",
                  "a": 47.66307, "o": 9.17191, "h": "24/7", "f": "yes"}
        osm = {"id": "osm:way/122805430", "src": "osm", "n": "Parkhaus Altstadt",
               "a": 47.66308, "o": 9.17193, "h": "06:30-01:30", "f": "yes"}
        with tempfile.TemporaryDirectory() as tmp:
            src = sources.Sources(tmp, Path(tmp) / "out", NOW, {})
            konstanz.collect(src, lambda url: raw if url.startswith(konstanz.CITY) else operator, [record, osm], {})
        self.assertEqual(record["preisstatus"], "Konflikt")
        self.assertTrue({"f", "h", "c", "t"}.isdisjoint(record))
        self.assertTrue(osm["nur_details"])
