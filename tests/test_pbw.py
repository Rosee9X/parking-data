import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from scripts import pbw, sources, tariffs

NOW = datetime(2026, 12, 29, 10, tzinfo=timezone.utc)
PRICE = ["Die ersten 30 Minuten 1,00 €", "Je angefangene Stunde 1,50 €",
         "Tagesmaximum (pro angefangener Kalendertag) 15,00 €",
         "Bezahlung bis 48h nachträglich unter Angabe des KFZ-Kennzeichens möglich:",
         '<a href="https://example.org/pay">Externer Link zur Online-Bezahlung</a>']


def site(ident=741, **fields):
    return {"id": ident, "link": f"{pbw.URL}/detail/{ident}", "name": "Parkplatz P1 Stuttgarter Tor Quartier",
            "geo": {"lat": 48.49876, "lng": 9.210223}, "is_short_term": True, "is_locked": False,
            "count_total": 40, "address": {"street": "Burkhardt+Weber-Straße 24", "postal_code": "72760",
                                          "city": "Reutlingen"}, "opening_hours": ["täglich 24h"],
            "comment": [], "additional_info": [], "parking_rates_short_term": PRICE, **fields}


def page(sites):
    return ('<script class="js-parking-map-data" type="application/json">' + json.dumps(sites) + "</script>").encode()


class PBWTests(unittest.TestCase):
    def test_calendar_cap_and_terms(self):
        row = pbw._site(site(), NOW)
        self.assertEqual(row["t"], "; ".join(PRICE[:3]))
        self.assertEqual(row["h"], "24/7")
        self.assertEqual(row["preisquelle"], site()["link"])
        self.assertNotIn("https://example.org", str(row))
        self.assertNotIn("c", row)
        self.assertIsNone(tariffs.quote_record(row, NOW, NOW + timedelta(hours=1)))
        for text in (["je angefangene Stunde 0,00 €", "Tageshöchstsatz 10,00 €"],
                     ["je angefangene Stunde 2,00 €", "Tageshöchstsatz 1,50 €"],
                     ["je angefangene Stunde 2,00 €", "ab 18 Uhr nur für Bedienstete"],
                     ["Kostenlos für die erste Stunde"], [], PRICE + ["Preise ab Januar anders"]):
            item = pbw._site(site(parking_rates_short_term=text), NOW)
            self.assertTrue({"c", "t", "f"}.isdisjoint(item))

    def test_hours_and_discount(self):
        fields = ["Montag - Donnerstag 6.30 - 18.00 Uhr", "Freitag 6.30 - 17.00 Uhr", "(feiertags geschlossen)"]
        rows = ["bis 2 Stunden 3,80 €", "jede weitere angefangene Stunde 2,00 €", "Tageshöchstsatz 10,00 €",
                "rabattierter Tageshöchstsatz für Landesbeschäftigte und Schöffen 6,50 €"]
        record = pbw._site(site(opening_hours=fields, parking_rates_short_term=rows), NOW)
        self.assertEqual(record["h"], "Mo-Th 06:30-18:00; Fr 06:30-17:00; PH off")
        self.assertEqual(record["t"], "; ".join(rows))
        item = pbw._site(site(opening_hours=["täglich 24h", "Entgeltpflichtiges Parken Montag - Freitag 08:00 - 18:00 Uhr"],
                              parking_rates_short_term=["Tagespauschale 3,00 €"]), NOW)
        self.assertEqual(item["fc"], "yes @ (Mo-Fr 08:00-18:00)")
        self.assertNotIn("f", item)

    def test_short_term_special_rates_and_digital_payment(self):
        merged = ["je angefangene Stunde 0,50 €Tageshöchstsatz (Mo-So, 24 Stunden) max. 2,00 €"]
        row = pbw._site(site(parking_rates_short_term=merged), NOW)
        self.assertIn("24 Stunden", row["t"])
        self.assertNotIn("c", row)
        service = ["Nutzen Sie unseren kostenlosen digitalen Parkservice.", "So einfach geht´s:",
                   "1. Hier einmalig registrieren."]
        rows = ["je angefangene Stunde 1,50 €", "(Ausfahrt innerhalb von 30 Minuten nach Einfahrt kostenlos)",
                "Tagestarif (24 Stunden) max. 10,00 €"]
        row = pbw._site(site(parking_rates_short_term=rows + service), NOW)
        self.assertEqual(row["t"], "; ".join(rows))
        self.assertEqual(row["f"], "yes")
        for extra in (service + ["Weitere 2,00 € pro Tag"], ["Nur mit Ausweis"], ["Besucher fahren kostenlos"]):
            self.assertNotIn("t", pbw._site(site(parking_rates_short_term=rows + extra), NOW))

    def test_thermal_discount_keeps_eligibility(self):
        price = ["je angefangene Stunde 2,70 €",
                 "(Palais Thermal Besucher 1. - 3. Stunde frei, danach jede angefangene Stunde 1,20 €)",
                 "Tageshöchstsatz 13,00 €"]
        row = pbw._site(site(parking_rates_short_term=price), NOW)
        self.assertEqual(row["t"], "; ".join(price))
        self.assertEqual(row["f"], "yes")
        self.assertNotIn("c", row)
        for value in ("0,00 €", "3,00 €"):
            bad = [price[0], price[1].replace("1,20 €", value), price[2]]
            self.assertNotIn("t", pbw._site(site(parking_rates_short_term=bad), NOW))

    def test_app_only_terms_remain_labelled(self):
        price = ["je angefangene 20 Minuten 0,50 €", "Tageshöchstsatz 8,50 €",
                 "Weitere Tarife über die vParken-App:", "Abendtarif (Mo. - Fr.: 17.00 – 6.00 Uhr): max. 2,00 €",
                 "Wochenendtarif (Sa. / So.: 6.00– 6.00 Uhr): max. 2,00 €",
                 "Feiertagstarif (6.00 – 6.00 Uhr): max. 2,00 €"]
        row = pbw._site(site(parking_rates_short_term=price), NOW)
        self.assertIn("vParken-App:; Abendtarif", row["t"])
        self.assertNotIn("c", row)
        self.assertNotIn("t", pbw._site(site(parking_rates_short_term=price[:3]), NOW))

    def test_public_parking_only_and_effective_date(self):
        for fields in ({"additional_info": ["Aktuell reserviert für Dauerparker!"]}, {"is_locked": True},
                       {"parking_rates_short_term": ["Nur für berechtigte Nutzergruppen (z.B. Studierende)"]},
                       {"admission_types": ["Mitarbeiterausweis"]}, {"count_total": 0}):
            row = pbw._site(site(**fields), NOW)
            self.assertTrue(row["nur_details"])
            self.assertTrue({"c", "f", "t"}.isdisjoint(row))
        future = site(additional_info=["Bewirtschaftungsstart: 15.03.2027"])
        self.assertTrue(pbw._site(future, NOW)["nur_details"])
        self.assertIn("t", pbw._site(future, datetime.fromisoformat("2027-03-14T23:00:00+00:00")))
        closed = site(additional_info=["Ab dem 31.01.2027 ist der Parkplatz aufgrund von Sanierungsarbeiten geschlossen."])
        self.assertIn("t", pbw._site(closed, NOW))
        self.assertTrue(pbw._site(closed, datetime.fromisoformat("2027-01-30T23:00:00+00:00"))["nur_details"])

    def test_coincident_sites_are_not_merged(self):
        surface = pbw._site(site(223, name="Parkplatz Leonhardsplatz 1",
                                 parking_rates_short_term=["je 60 Min. 1,50 €", "Höchstparkdauer 120 Min."]), NOW)
        garage = pbw._site(site(224, name="Parkgarage Leonhardsplatz 1",
                                parking_rates_short_term=["je angefangene Stunde 1,50 €", "Tageshöchstsatz 10,00 €"]), NOW)
        self.assertEqual(surface["m"], "120 minutes")
        self.assertNotIn("m", garage)
        self.assertNotEqual(surface["id"], garage["id"])
        self.assertEqual((surface["a"], surface["o"]), (garage["a"], garage["o"]))
        api = {"id": "parkapi:pbw:223", "src": "parkapi:pbw", "a": surface["a"], "o": surface["o"],
               "n": surface["n"], "daten": {"original_uid": "223", "address": surface["adresse"],
                                            "public_url": "https://www.pbw.de/?menu=parkplatz-finder&search=*223"}}
        pbw._join([surface, garage], [api])
        self.assertTrue(api["nur_details"])
        self.assertEqual(api["site_id"], surface["id"])
        self.assertNotIn("site_id", garage)
        other = {**api, "n": "Falsche Anlage", "nur_details": False}
        pbw._join([surface, garage], [other])
        self.assertNotIn("t", surface)
        self.assertEqual(surface["preisstatus"], "Konflikt")

    def test_hospital_wrong_location_is_never_relocated(self):
        anchor = {"a": 48.95082, "o": 8.85863, "tags": {"operator": "RKH Krankenhaus Mühlacker"}}
        address = {"street": "Hermann-Hesse-Straße 34", "postal_code": "75417", "city": "Mühlacker"}
        wrong = pbw._site(site(746, geo={"lat": 48.57024, "lng": 8.51297}, address=address), NOW)
        pbw._check_hospital([wrong], [anchor])
        self.assertEqual((wrong["a"], wrong["o"]), (48.57024, 8.51297))
        self.assertTrue(wrong["nur_details"])
        self.assertTrue({"f", "t", "c"}.isdisjoint(wrong))
        fixed = pbw._site(site(746, geo={"lat": 48.951, "lng": 8.858}, address=address), NOW)
        pbw._check_hospital([fixed], [anchor])
        self.assertIn("t", fixed)
        pbw._check_hospital([fixed], [{**anchor, "tags": {}}])
        self.assertTrue(fixed["nur_details"])

    def test_format_and_coverage_guard(self):
        data = [site(i) for i in range(1, 163)] + [site(170, is_short_term=False)]
        self.assertEqual(len(pbw.parse(page(data), NOW)), 162)
        for malformed in (b"<html>Fehler</html>", page(data + [data[0]]),
                          page([site(i, opening_hours=[]) for i in range(1, 163)])):
            with self.assertRaises(ValueError):
                pbw.parse(malformed, NOW)
        with tempfile.TemporaryDirectory() as tmp:
            a = sources.Sources(tmp, Path(tmp) / "first", NOW, {})
            self.assertEqual(len(pbw.collect(a, lambda url: page(data), [], {})), 162)
            b = sources.Sources(a.out, Path(tmp) / "second", NOW + timedelta(days=1), {"sources": a.status})
            stale = pbw.collect(b, lambda url: page(data[:130]), [], {})
            self.assertEqual(b.status["pbw"]["status"], "ersatz")
            self.assertEqual(len(stale), 162)
            self.assertTrue(all({"t", "f", "c"}.isdisjoint(row) for row in stale))
            c = sources.Sources(b.out, Path(tmp) / "third", NOW + timedelta(days=22), {"sources": b.status})
            self.assertEqual(pbw.collect(c, lambda url: page(data[:130]), [], {}), [])
            self.assertEqual(c.status["pbw"]["status"], "abgelaufen")
