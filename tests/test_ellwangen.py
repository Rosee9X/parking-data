import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from scripts import ellwangen, sources, tariffs

NOW = datetime(2026, 12, 30, 1, tzinfo=timezone.utc)
P2 = (ellwangen.HOURS + ellwangen.DURATION + ": 8 Stunden Anfahrt Freigasse 3 Gebühren "
      "Die ersten zwei Stunden mit Parkschein gebührenfrei. Samstags und sonntags sowie an Werktagen "
      "zwischen 17:00 Uhr und 09:00 Uhr mit Parkschein. - " + ellwangen.PAID +
      " bis 2 Stunden: gebührenfrei 2,5 Stunden: 0,60 € 3 Stunden: 1,20 € 3,5 Stunden: 1,80 € "
      "4 Stunden: 2,40 € 5 Stunden: 3,60 € 6 Stunden: 4,80 € 7 Stunden: 6,00 € 8 Stunden: 7,20 € "
      "- Tageshöchstsatz: 7,20 € - Zahlungsoptionen: Bar")
P4 = (ellwangen.HOURS + ellwangen.DURATION + ellwangen.SATURDAY + ": 1,5 Stunden Gebühren - " +
      ellwangen.PAID + ellwangen.SATURDAY + " 0,5 Stunden: 0,30 € 1 Stunde: 1,20 € 1,5 Stunden: 1,80 € "
      "- Tageshöchstsatz: 1,80 € - Zahlungsoptionen: Bar")
P5 = (ellwangen.HOURS + ellwangen.DURATION + ellwangen.SATURDAY +
      ": 2 Stunden Gebühren gebührenfrei mit Parkscheibe")


def place(number, name, address, cap, minute_count):
    uid = "0" if number == 1 else str(number)
    return {"id": "parkapi:ellwangen:" + uid, "src": "parkapi:ellwangen", "n": f"P{number} {name}",
            "k": "surface", "cap": cap, "a": 48.96, "o": 10.13, "h": "24/7", "m": f"{minute_count} minutes",
            "daten": {"address": address + ", 73479 Ellwangen", "official_region_code": ellwangen.AREA,
                      "original_uid": uid}}


def directory(p4=P4):
    sections = []
    for i in range(1, 15):
        name, address, body, cap = {2: ("Parkpalette Innenstadt", "Schöner Graben 9", P2, 290),
                                    4: ("Priestertörle", "Sebastiansgraben 14", p4, 38),
                                    5: ("Am Stelzenbach", "Am Stelzenbach 2", P5, 48)}.get(
                                        i, ("Test", "Teststraße", "eingeschränkte Nutzbarkeit", 5))
        sections.append(f'<h2 class="frame-title">P{i} {name}</h2> Öffentlicher Parkplatz P{i} {name} '
                        f'Anschrift {address}, 73479 Ellwangen (Jagst) {body} Weitere Informationen - {cap} Stellplätze')
    return " ".join(sections).encode()


class EllwangenTests(unittest.TestCase):
    def test_free_ticket_and_holidays(self):
        row = {**place(2, "Parkpalette Innenstadt", "Schöner Graben 9", 290, 480), "f": "yes"}
        ellwangen._apply(row, {**ellwangen._rule(2, P2), "cap": 290, "ts": NOW.isoformat()},
                         {"ellwangen_preise": 0, "ellwangen_parkscheibe": 0})
        self.assertNotIn("f", row)
        self.assertNotIn("m", row)
        self.assertIn("Parkschein", row["t"])
        self.assertEqual(row["tarifdetails"]["stufen_min_cent"][0], [150, 60])
        start = datetime(2026, 12, 30, 10, tzinfo=tariffs.BERLIN)
        end = start + timedelta(hours=2)
        self.assertEqual(tariffs.quote_record(row, start, end, ticket="freiticket", holiday=False), 0)
        self.assertIsNone(tariffs.quote_record(row, start, end, holiday=False))
        self.assertIsNone(tariffs.quote_record(row, start, end, ticket="freiticket", holiday=True))
        self.assertIsNone(tariffs.quote_record(row, start, end + timedelta(minutes=1), ticket="freiticket", holiday=False))
        for changed in ("ohne Parkschein", "nur für Kunden"):
            with self.assertRaises(ValueError):
                ellwangen._rule(2, P2.replace("mit Parkschein", changed))

    def test_tariff_limit_and_park_disc(self):
        rule = ellwangen._rule(4, P4)
        self.assertEqual(rule["tarifdetails"]["stufen_min_cent"], [[30, 30], [60, 120], [90, 180]])
        self.assertEqual(rule["mc"], "90 minutes @ (Mo-Fr 09:00-17:00; Sa 09:00-12:00; PH off)")
        self.assertNotIn("c", rule)
        free = ellwangen._rule(5, P5)
        self.assertEqual((free["f"], free["d"]), ("no", 1))
        self.assertEqual(free["mc"], "120 minutes @ (Mo-Fr 09:00-17:00; Sa 09:00-12:00; PH off)")
        for changed in (P4.replace("0,30", "0,00"), P4.replace("1,20", "2,20"), P4.replace("09:00", "08:00"),
                        P4.replace("1,5 Stunden: 1,80 €", "1,5 Stunden: 1,80 € nur für Anwohner")):
            with self.assertRaises(ValueError):
                ellwangen._rule(4, changed)
        with self.assertRaises(ValueError):
            ellwangen._rule(5, P5.replace("mit Parkscheibe", "für Kunden"))

    def test_independent_sites_and_outage(self):
        def run(src, fetch):
            paid = {**place(4, "Priestertörle", "Sebastiansgraben 14", 38, 90), "f": "yes"}
            free = place(5, "Am Stelzenbach", "Am Stelzenbach 2", 48, 120)
            closed = place(3, 'Mühlgraben Insel', "Mühlgraben 18", 150, 120)
            old_osm = {"id": "osm:way/217333533", "f": "no", "a": 48.96251, "o": 10.13355}
            stats = {}
            ellwangen.collect(src, fetch, [paid, free, closed], [old_osm], stats)
            self.assertTrue(closed["nur_details"])
            self.assertFalse({"t", "f", "h"} & closed.keys())
            self.assertTrue(old_osm["q"])
            self.assertFalse({"t", "f"} & old_osm.keys())
            return paid, free

        with tempfile.TemporaryDirectory() as tmp:
            src = sources.Sources(tmp, Path(tmp) / "first", NOW, {})
            paid, free = run(src, lambda url: directory())
            self.assertIn("t", paid)
            self.assertEqual(free["f"], "no")
            src2 = sources.Sources(src.out, Path(tmp) / "second", NOW, {"sources": src.status})
            paid, free = run(src2, lambda url: directory(P4.replace("0,30", "0,00")))
            self.assertNotIn("t", paid)
            self.assertEqual(free["f"], "no")
            src3 = sources.Sources(src2.out, Path(tmp) / "fallback", NOW, {"sources": src2.status})
            paid, free = run(src3, {}.__getitem__)
            self.assertNotIn("t", paid)
            self.assertNotIn("f", free)
            self.assertEqual(src3.status[ellwangen.CITY]["status"], "ersatz")
            src4 = sources.Sources(tmp, Path(tmp) / "changed", NOW, {})
            paid, free = run(src4, lambda url: directory().replace(b"graben 14", b"graben 18"))
            self.assertNotIn("t", paid)
            self.assertEqual(free["f"], "no")
