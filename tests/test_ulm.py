import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from scripts import sources, ulm

NOW = datetime(2026, 12, 29, 10, tzinfo=timezone.utc)
URL = ulm.BASE + "/parkhaus/am-bahnhof-8"
PAGE = {"id": "8", "name": "Am Bahnhof", "url": URL}
DAY = ("Tagtarif ab 9 Uhr bis 4 Stunden je angefangene 30 Minuten 1,10 € "
       "ab der 5. Stunde und jede weitere angefangene Stunde 2,20 € Tageshöchstsatz 20,00€")
NIGHT = ("Nachttarif ab 19 Uhr je angefangene 30 Minuten 1,10 € Nachthöchstsatz ab 19 Uhr 5,00 € "
         "Sonn- und Feiertagshöchstsatz 5,00 €")


def page(terms="", note="24 Stunden geöffnet", tariff=DAY + " " + NIGHT):
    return (f'<title>Am Bahnhof | Parken in Ulm</title><link href="{URL}">'
            f'Parkhaus Am Bahnhof 456 von 551 Plätzen verfügbar {note} Route Einfahrtshöhe 2,20 Meter '
            f'{terms} Parkentgelt {tariff} Öffnungszeiten täglich durchgehend 0 bis 24 Uhr maximale Parkdauer 7 Tage '
            '<script>center: [9.984279, 48.398215]</script>').encode()


def observations(**changes):
    a = {"id": 8, "name": "Am Bahnhof", "total_parking_spaces": 551, "vacant_parking_spaces": 456,
         "last_update": "2026-12-29 09:50:00", **changes}
    return json.dumps({"jsonrpc": "2.0", "id": None, "result": {"facilities": [a]}}).encode()


class UlmTests(unittest.TestCase):
    def test_operator_and_distinct_night_prices(self):
        row = ulm._site(PAGE, page(), NOW.isoformat())
        self.assertEqual(row["h"], "24/7")
        self.assertEqual(row["m"], "10080 minutes")
        self.assertIn("Tageshöchstsatz 20,00 €", row["t"])
        self.assertEqual(row["preisstaffeln"]["tag"]["danach_stunde_cent"], 220)
        self.assertEqual(row["preisstaffeln"]["nacht"]["cent"], 110)
        terms = "Einstellbedingungen Parkentgelt incl. 19 % MwSt.: " + DAY + " " + NIGHT + " Die Ausfahrt"
        conflict = ulm._site(PAGE, page(terms.replace("19 Uhr je angefangene 30", "19 Uhr je angefangene 15")),
                             NOW.isoformat())
        self.assertEqual(conflict["preisstatus"], "Konflikt")
        self.assertEqual(list(conflict["preisstaffeln"]), ["tag"])
        self.assertTrue({"c", "t", "f"}.isdisjoint(conflict))
        self.assertTrue(conflict["q"])
        for bad in (DAY, DAY + " " + NIGHT + " abweichender Veranstaltungstarif", DAY.replace("1,10", "0,00")):
            item = ulm._site(PAGE, page(tariff=bad), NOW.isoformat())
            self.assertTrue({"t", "c"}.isdisjoint(item))
            self.assertNotEqual(item.get("f"), "no")

    def test_closure_and_capacity(self):
        item = ulm._site(PAGE, page(note="Derzeit für Kurzparker geschlossen"), NOW.isoformat())
        self.assertTrue(item["nur_details"])
        self.assertTrue({"f", "h", "t"}.isdisjoint(item))
        item = ulm._site(PAGE, page(terms="die Höchstparkdauer beträgt 3 Tage"), NOW.isoformat())
        self.assertTrue(item["q"])
        self.assertTrue({"m", "t"}.isdisjoint(item))
        for bad in (page().replace(b"Am Bahnhof |", b"Fremde Anlage |"),
                    page().replace(b"48.398215", b"51.425"), page().replace(b"551 Pl", b"0 Pl")):
            with self.assertRaises(ValueError):
                ulm._site(PAGE, bad, NOW.isoformat())

    def test_maximum_age_and_identity_of_observations(self):
        rows = {"8": ulm._site(PAGE, page(), NOW.isoformat())}
        result = ulm._observations(observations(), rows, NOW)
        self.assertEqual(result["8"]["frei"], 456)
        self.assertEqual(result["8"]["ts"], "2026-12-29T09:50:00Z")
        for change in ({"last_update": "2026-12-29 09:49:59"}, {"last_update": "2026-12-29 10:00:01"},
                       {"total_parking_spaces": 550}, {"vacant_parking_spaces": 552},
                       {"vacant_parking_spaces": -1}, {"name": "Andere Anlage"}):
            with self.assertRaises(ValueError):
                ulm._observations(observations(**change), rows, NOW)

    def test_discovery_and_isolated_source_failure(self):
        raw = (b'<a class="stretched-link" href="/parkhaus/am-bahnhof-8">Am Bahnhof</a>'
               b'<a class="stretched-link" href="/parkhaus/fahrradhain-am-zob-12">Fahrradhain am ZOB</a>'
               b'<a class="stretched-link" href="/parkhaus/neue-anlage-15">Neue Anlage</a>')
        self.assertEqual([entry["id"] for entry in ulm._index(raw)], ["8", "15"])
        osm = {"id": "osm:way/484085192", "n": "Parkhaus am Bahnhof", "src": "osm", "a": 48.39853,
               "o": 9.98398, "f": "yes", "c": "2 EUR/hour"}
        with tempfile.TemporaryDirectory() as tmp:
            src = sources.Sources(tmp, Path(tmp) / "one", NOW, {})
            catalog = raw + b"".join(
                f'<a class="stretched-link" href="/parkhaus/haus-{i}">Haus {i}</a>'.encode() for i in range(20, 29))
            urls = {ulm.BASE + "/": catalog, URL: page(), ulm.ULM_BELEGUNG: observations()}
            rows = ulm.collect(src, urls.__getitem__, [osm], {})
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["belegung"]["frei"], 456)
            self.assertTrue(osm["nur_details"])
            self.assertNotIn("c", osm)
            second = sources.Sources(src.out, Path(tmp) / "two", NOW + timedelta(days=1), {"sources": src.status})
            def offline(url):
                raise TimeoutError("offline")
            rows = ulm.collect(second, offline, [], {})
            self.assertEqual(second.status["ulm:8"]["status"], "ersatz")
            self.assertTrue({"t", "f", "belegung"}.isdisjoint(rows[0]))
            self.assertEqual(rows[0]["ts"], NOW.isoformat().replace("+00:00", "Z"))
            changed = sources.Sources(src.out, Path(tmp) / "three", NOW + timedelta(days=1), {"sources": src.status})
            urls[URL] = b"neues Format"
            self.assertEqual(ulm.collect(changed, urls.__getitem__, [], {}), [])
            self.assertEqual(changed.status["ulm:8"]["status"], "pruefen")
