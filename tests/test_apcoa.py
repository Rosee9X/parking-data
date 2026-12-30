import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from scripts import apcoa, sources

NOW = datetime(2026, 12, 30, 1, tzinfo=timezone.utc)
URL = apcoa.SITE + "reutlingen/kaiserpassage"
TERMS = ("Die erste Stunde 2,20 € Jede weitere angefangene Stunde 2,20 € Tagesmax.: 15,00 € "
         "Ticketverlust: 15,00 € Abendtarif (von 19:00 bis 06:00 Uhr): max. 3,00 € "
         "FLOW Tarif die erste Stunde 2,00 €")
CITY = {"src": "parkapi:stuttgart_carparks", "id": "parkapi:stuttgart_carparks:1", "k": "underground",
        "f": "yes", "cap": 350, "h": "Mo-Sa 06:30-23:00", "a": 48.493, "o": 9.215,
        "daten": {"address": "Kaiserpassage 5", "public_url": URL}}


def park():
    return {"id": "parkapi:apcoa:6736", "src": "parkapi:apcoa", "n": "Reutlingen, Kaiserpassage",
            "a": 48.49303, "o": 9.21509, "k": "underground", "cap": 350, "f": "yes",
            "daten": {"original_uid": "6736", "official_region_code": "08415061",
                      "public_url": "https://www.apcoa.de/parken/ReutLingen/Kaiserpassage",
                      "address": "Kaiserpassage 5, 72764 Reutlingen"}}


def page(terms=TERMS):
    times = [{"dayOfWeek": "https://schema.org/" + day, "opens": "06:30", "closes": "23:00"}
             for day in apcoa.WEEK]
    times[-1].update(opens="00:00", closes="00:00")
    facility = {"@type": ["ParkingFacility", "LocalBusiness"], "name": "Kaiserpassage", "url": URL,
                "address": {"streetAddress": "Kaiserpassage 5", "postalCode": "72764",
                            "addressLocality": "Reutlingen", "addressCountry": "DE"},
                "geo": {"latitude": 48.493028, "longitude": 9.215086}, "maximumAttendeeCapacity": 350,
                "openingHoursSpecification": times, "priceRange": "2.20 EUR pro Stunde, 15 EUR pro Tag"}
    days = " ".join(day + " 06:30 - 23:00" for day in apcoa.DAYS[:-1])
    return (f'<script type="application/ld+json">{json.dumps(facility)}</script>'
            '<input name="booking[carparkId]" value="6736">'
            "Kaiserpassage 5, 72764 Reutlingen Geöffnet zum Ein- und Ausfahren "
            f"{days} Sonntag geschlossen Parkplatzausstattung Gesamtplätze 350 Durchfahrtshöhe Max. 1,90m "
            "Preise und Bezahlmethode pro Stunde ab 2,20 € pro Tag bis 15,00 € "
            f"Preise und Bezahlmethode Parktarife {terms} Bezahlmöglichkeiten").encode()


def directory(urls):
    links = "".join(f"<url><loc>{u}</loc></url>" for u in urls)
    return ('<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' + links + "</urlset>").encode()


class APCOATests(unittest.TestCase):
    def test_identity_and_weekly_schedule(self):
        result = apcoa.site(park(), page(), URL, NOW.isoformat())
        self.assertEqual(result["h"], "Mo-Sa 06:30-23:00")
        self.assertEqual(result["einfahrtshoehe"], "1,90 m")
        self.assertIn("Abendtarif (von 19:00 bis 06:00 Uhr): max. 3,00 €", result["t"])
        self.assertNotIn("2,00 €", result["t"])
        self.assertNotIn("Ticketverlust", result["t"])
        self.assertEqual(result["tarifdetails"]["grenze"], "Tag")
        for changed in ({"n": "Reutlingen, Andere Anlage"}, {"a": 48.494}, {"cap": 351}):
            with self.subTest(changed=changed):
                with self.assertRaises(ValueError):
                    apcoa.site({**park(), **changed}, page(), URL, NOW.isoformat())
        for wrong in (page().replace(b'6736', b'6737'), page().replace(b'06:30 - 23:00', b'06:30 - 22:00'),
                      page().replace(b'Sonntag geschlossen', b'Sonntag 00:00 - 00:00'),
                      page().replace(b'Kaiserpassage 5,', b'Kaiserpassage 1,')):
            with self.assertRaises(ValueError):
                apcoa.site(park(), wrong, URL, NOW.isoformat())

    def test_overnight_schedule_needs_both_sides_of_midnight(self):
        text = ("Geöffnet zum Ein- und Ausfahren " + " ".join(day + " 06:00 - 02:30" for day in apcoa.DAYS)
                + " Parkplatzausstattung")
        rules = [{"dayOfWeek": "https://schema.org/" + day, "opens": start, "closes": end}
                 for day in apcoa.WEEK for start, end in (("06:00", "23:59"), ("00:00", "02:30"))]
        self.assertEqual(apcoa._hours(text, rules)["h"], "Mo-Su 06:00-02:30")
        with self.assertRaises(ValueError):
            apcoa._hours(text, rules[:-1])

    def test_mismatch_and_unclear_rates_stay_open(self):
        for terms in (TERMS.replace("Die erste Stunde 2,20", "Die erste Stunde ab 2,20"),
                      TERMS.replace("2,20 €", "2,50 €"), TERMS.replace("15,00 €", "12,00 €"),
                      TERMS.replace("Tagesmax.", "24-Stunden-Höchstsatz"), TERMS + " nur am Sonntag",
                      TERMS.replace("2,20 €", "0,00 €")):
            item = apcoa.site(park(), page(terms), URL, NOW.isoformat())
            self.assertNotIn("t", item)
        special = apcoa.site(park(), page() + b"Separates Ticket f\xc3\xbcr Nachtzugang", URL, NOW.isoformat())
        self.assertTrue(special["q"])
        self.assertNotIn("h", special)
        self.assertNotIn("t", special)

    def test_free_minutes_and_conditional_charge(self):
        rule = apcoa._special("Freiparkzeit 180 Minuten (Mo-So 6:00 - 23:00 Uhr): gratis "
                              "Parkentgelte je angefangene Stunde: 1,00 Euro 24-Stunden-Höchstsatz: 10,00 Euro "
                              "Bei Verstoß gegen die AGB mind.: 35,00 Euro")
        self.assertEqual(rule["grenze"], "24 Stunden")
        self.assertEqual(rule["freizeit"], "Mo-Su 06:00-23:00")
        self.assertNotIn("35,00", rule["t"])
        regular = apcoa._special("Kostenpflichtig parken von Mo-Sa 8 - 22 Uhr 1. Stunde: kostenlos "
                                 "jede weitere Stunde: 1,20 Euro Tagesmax. 6,00 Euro")
        self.assertEqual(regular["fc"], "yes @ (Mo-Sa 08:00-22:00)")
        self.assertEqual(regular["freiminuten"], 60)
        self.assertEqual(regular["grenze"], "Tag")
        row = park()
        apcoa._apply(row, {**regular, "tarifdetails": {}, "quelle": URL, "ts": NOW.isoformat()}, {"status": "ok"})
        self.assertNotIn("f", row)
        self.assertEqual(row["preisstatus"], "Bedingt")
        row = {**park(), "f": "no"}
        apcoa._apply(row, apcoa.site(row, page(), URL, NOW.isoformat()), {"status": "ok"})
        self.assertEqual(row["preisstatus"], "Konflikt")
        self.assertNotIn("t", row)
        self.assertNotIn("f", row)

    def test_catalog_and_city_aliases(self):
        raw = directory([URL, "https://www.apcoa.de.example.org/standorte/other", URL + "?x=1", URL + "/2"])
        self.assertEqual([x["url"] for x in apcoa.catalog(raw)], [URL])
        rule = apcoa.site(park(), page(), URL, NOW.isoformat())
        row = park()
        apcoa._apply(row, rule, {"status": "ok"})
        for change in ({"cap": 351}, {"h": "24/7"}, {"a": 48.5}, {"f": "no"}, {"q": 1}, {"t": "anderer Tarif"}):
            alias = {**CITY, **change}
            apcoa._merge_city(row, [alias], {})
            self.assertNotIn("nur_details", alias)
        alias = CITY.copy()
        apcoa._merge_city(row, [alias], {})
        self.assertEqual(alias["site_id"], row["id"])
        self.assertTrue(alias["nur_details"])

    def test_closed_site_survives_directory_and_provider_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            previous, old = Path(tmp), {}
            urls = [URL] + [apcoa.SITE + f"stadt/platz-{i}" for i in range(300)]

            def run(name, responses, present=True, retry=False):
                nonlocal previous, old
                src = sources.Sources(previous, Path(tmp) / name, NOW, old, retry=retry)
                row = park()
                stats = {}
                apcoa.collect(src, responses.__getitem__, [row] if present else [],
                              {"tarife": [], "nur_id": []}, stats)
                previous, old = src.out, {"sources": src.status}
                return row, stats

            listing = {apcoa.SITEMAP: directory(urls)}
            closed, stats = run("closed", {**listing, URL: page() + " vorübergehend geschlossen".encode()})
            self.assertEqual(stats["apcoa_gesperrt"], 1)
            self.assertTrue(closed["nur_details"])
            run("no-api", {}, present=False)
            for name, responses in (("no-catalog", {}), ("missing-link", {apcoa.SITEMAP: directory(urls[1:])}),
                                    ("bad-page", {**listing, URL: b"error"})):
                row, stats = run(name, responses)
                self.assertEqual(stats["apcoa_gesperrt"], 1)
                self.assertTrue(row["nur_details"])
                self.assertFalse({"t", "h", "f"} & row.keys())
            row, stats = run("reopened", {**listing, URL: page()})
            self.assertEqual(stats["apcoa_gesperrt"], 0)
            self.assertNotIn("nur_details", row)
            self.assertIn("t", row)
            row, stats = run("reused", {}, retry=True)
            self.assertIn("t", row)
            self.assertEqual(row["preisstand"], NOW.isoformat().replace("+00:00", "Z"))
            row, stats = run("unconfirmed", listing)
            self.assertNotIn("t", row)
            self.assertEqual(stats["apcoa_preise"], 0)
            row, _ = run("limited", {**listing, URL: page() + " Separates Ticket für Nachtzugang".encode()})
            self.assertTrue(row["q"])
            row, _ = run("limited-unconfirmed", {})
            self.assertTrue(row["q"])
            self.assertNotIn("h", row)
            self.assertNotIn("t", row)
            row, _ = run("normal", {**listing, URL: page()})
            self.assertIn("h", row)
            self.assertIn("t", row)
