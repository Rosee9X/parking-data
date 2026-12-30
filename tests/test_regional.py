import tempfile
import unittest
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

from scripts import regional, sources

NOW = datetime(2026, 12, 30, 1, tzinfo=timezone.utc)
P2 = ("Nägelesgraben startet zum 1. Dezember 30.11.2026 Auf dem Parkplatz Nägelesgraben gilt "
      "täglich von 8 bis 19 Uhr - einschließlich an Sonn- und Feiertagen - eine Bewirtschaftungszeit "
      "mit einer Höchstparkdauer von vier Stunden. Während die reguläre Parkgebühr einen Euro je angefangener "
      "Stunde beträgt, werden bei einer Überschreitung der Höchstparkdauer für jede weitere angefangene "
      "Stunde fünf Euro fällig. Für Autofahrerinnen").encode()
SITES = (("P2: Nägelesgraben", "Nägelesgrabenstraße", "48.169647%2C8.623924"),
         ("P5: Duttenhofer-Anlage", "Bahnhofstraße", "48.165699%2C8.629144"),
         ("Pendlerparkplatz Bahnhof", "Bahnhofstraße", "48.165011%2C8.642358"))
SHEET = b"gepruefte Version"
DIRECTORY = (f'<a href="{regional.RW_TABLE}">Gebühren</a>' + "".join(
    f'<h2 style="display: inline;">{name}</h2> {street} 78628 Rottweil <a href="?destination={loc}">Route</a>'
    for name, street, loc in SITES)).encode()
WALDSHUT = ("PARKHAUS KORNHAUS Poststraße 2 79761 Waldshut-Tiengen Öffnungszeiten: an 7 Tagen, "
            "24 Stunden geöffnet Büroöffnungszeiten: 07:00 - 15:00 Uhr Preise: erste halbe Stunde: 0,50 € "
            "jede weitere angefangene halbe Stunde: 0,60 € Höchstgebühr pro Tag: 6,00 € Höhenbegrenzung: "
            "max. 2,10 m PARKHAUS VIEHMARKTPLATZ Kaiserstraße 91/F 79761 Waldshut-Tiengen Öffnungszeiten: "
            "Einfahrt: von 04:30 - 01:00 Uhr Ausfahrt: jederzeit möglich Büroöffnungszeiten: 08:00 - 10:00 Uhr "
            "Preise: erste halbe Stunde: 0,50 € jede weitere angefangene halbe Stunde: 0,60 € "
            "Höchstgebühr pro Tag: 6,00 € Höhenbegrenzung: max. 2,00 m Tarifinformationen").encode()
COSTS = ("Kurzzeitparken: Öffnungszeiten: {} Gebühren: erste angefangene halbe Stunde: 0,50 € "
         "je weitere angefangene halbe Stunde: 0,60 € Höchstgebühr pro Tag: 6 € Ansprechpartner: ")
CITY = ("Parkhaus Kornhaus Miete: 70 € " + COSTS.format("00:00 Uhr bis 24:00 Uhr") +
        "Parkhaus Viehmarktplatz Miete: 80 € " + COSTS.format("07:00 Uhr bis 01:00 Uhr")).encode()
MARKET = ('Parkhaus Viehmarktplatz: Kaiserstraße 91/F 79761 Waldshut-Tiengen '
          '<a href="https://maps.google.com/maps?daddr=47.62312605%2C8.2094362354">Standort</a>').encode()
KZ_MAP = ("PayByPhone L.marker([49.276643, 9.689697], { title: 'Parkhaus Rösleinsberg', "
          "icon: markerIcon }).addTo(map); var markerContent = ''; "
          "Rösleinsbergstraße 29<br>74653 Künzelsau").encode()
KZ_TARIFF = ("Parkhaus Rösleinsberg in Künzelsau. 63 Parkplätze dazu 2 Schwerbehinderten Plätze, "
             "1 Motorrad Stellplatz, 5 Fahrrad Stellplätze. Preise & Zeiten in der Parkzone 1 "
             "(Preis über payby phone; 10 % günstiger als am Automaten) Mindestens 10 Minuten 0,09 € "
             "Höchstens 600 Minuten 5,40 € Montag bis Freitag 08.00 bis 18.00 Uhr Samstag 08.00 bis 14.00 Uhr "
             "Sonntag frei Parkhaus Rösleinsberg Rösleinsbergstraße 29, 74653 Künzelsau "
             '<a href="https://maps.google.com/maps?daddr=49.2765032%2C9.68968829">Zufahrt</a>').encode()
KZ_APPS = ("Für bisherige Nutzerinnen und Nutzer von PayByPhone ändert sich nichts. "
           "Es können unterschiedliche Servicegebühren anfallen.").encode()


class RegionalTests(unittest.TestCase):
    def test_rottweil_prices_and_ambiguous_free(self):
        def run(sheet, article=P2, ref=regional.RW_BAHN):
            files = {regional.ROTTWEIL: DIRECTORY, regional.RW_TABLE: sheet, regional.RW_P2: article}
            known = {
                regional.RW_BAHN: {"k": "surface", "pr": 1, "h": "24/7", "f": "yes", "cap": 100,
                                   "a": 48.16503, "o": 8.64252, "tags": {"ref:IFOPT": "de:08325:6584:81"}},
                regional.RW_PENDLER: {"k": "surface", "pr": 1, "h": "24/7", "cap": 100, "a": 48.16505,
                                      "o": 8.64278, "osm_ref": ref, "daten": {"address": "Rottweil"}},
                regional.RW_DUTTENHOFER: {"n": "Duttenhofer-Parkplatz", "f": "no"},
                regional.RW_NAEGELES: {"n": "P2 Nägelesgraben", "k": "surface", "f": "yes",
                                       "a": 48.16953, "o": 8.62399}}
            with tempfile.TemporaryDirectory() as tmp, patch.object(regional, "RW_DIGEST", sha256(SHEET).hexdigest()):
                src = sources.Sources(tmp, Path(tmp) / "out", NOW, {})
                regional._rottweil(src, files.__getitem__, known, {"bw_betreiber_preise": 0})
            return known

        known = run(SHEET)
        p2 = known[regional.RW_NAEGELES]
        self.assertIn("inkl. Feiertagen", p2["t"])
        self.assertEqual(p2["mc"], "240 minutes @ (Mo-Su 08:00-19:00)")
        self.assertFalse({"h", "c", "f"} & p2.keys())
        self.assertIn("Tagesticket 2,00 €", known[regional.RW_BAHN]["t"])
        self.assertTrue(known[regional.RW_PENDLER]["nur_details"])
        self.assertNotIn("f", known[regional.RW_DUTTENHOFER])
        self.assertNotIn("t", known[regional.RW_DUTTENHOFER])
        self.assertNotIn("t", run(SHEET, ref="osm:way/2")[regional.RW_BAHN])
        self.assertNotIn("t", run(SHEET, P2.replace(b"8 bis 19", b"8 bis 20"))[regional.RW_NAEGELES])
        changed = run(b"new")
        self.assertNotIn("t", changed[regional.RW_BAHN])
        self.assertNotIn("t", changed[regional.RW_NAEGELES])
        self.assertNotIn("f", changed[regional.RW_DUTTENHOFER])

    def test_waldshut_opening_differs_but_tariffs_agree(self):
        files = {regional.WALDSHUT: WALDSHUT, regional.WT_CITY: CITY, regional.WT_MARKET: MARKET}
        korn = regional._waldshut(files.__getitem__, False)
        market = regional._waldshut(files.__getitem__, True)
        self.assertEqual(korn["h"], "24/7")
        self.assertEqual(korn["tarifdetails"]["grenze_cent"], 600)
        self.assertEqual(korn["tarifdetails"]["weitere_cent"], 60)
        self.assertNotIn("h", market)
        self.assertIn("hinweis_oeffnung", market)
        self.assertEqual(market["t"], korn["t"])
        files[regional.WT_CITY] = CITY.replace(b"0,60", b"0,70", 1)
        with self.assertRaises(ValueError):
            regional._waldshut(files.__getitem__, False)
        self.assertIn("t", regional._waldshut(files.__getitem__, True))

    def test_app_only_amounts_do_not_turn_into_regular_charges(self):
        files = {regional.KUENZELSAU: KZ_MAP, regional.KZ_PARK: KZ_TARIFF, regional.KZ_APPS: KZ_APPS}
        row = regional._kuenzelsau(files.__getitem__)
        self.assertEqual(row["tarifdetails"]["stufen_min_cent"], [[10, 9], [600, 540]])
        self.assertIn("PayByPhone", row["t"])
        self.assertFalse({"h", "f", "m", "mc", "c"} & row.keys())
        for wrong in (KZ_TARIFF.replace(b"49.2765032", b"49.2761"), KZ_TARIFF.replace(b"0,09", b"0,00"),
                      KZ_TARIFF.replace(b"Sonntag frei", b"Sonntag 12:00"), KZ_TARIFF.replace(b"600", b"300")):
            files[regional.KZ_PARK] = wrong
            with self.assertRaises(ValueError):
                regional._kuenzelsau(files.__getitem__)
