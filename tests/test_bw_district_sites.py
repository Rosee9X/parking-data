import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

from scripts import bw_sites, calw, contipark, sources, tariffs

NOW = datetime(2026, 12, 29, 10, tzinfo=timezone.utc)
CENTRAL = contipark.BASE + "pforzheim/parkhaus-central/"
PRICE = ("Mo - Sa 00:00 - 24:00 Zeiteinheit Preis je angefangene Stunde 2,20 € Höchstsatz pro 24 Stunden 13,00 € "
         "Pcard Mo - So 00:00 - 24:00 Zeiteinheit Preis je angefangene Stunde 1,40 € Höchstsatz pro 24 Stunden 7,00 €")
STERN = (f'<a href="{bw_sites.ARIVO}">Arivo</a> HALLO im Parkhaus Sternplatz Ehingen! Wir haben 24/7 geöffnet. '
         "P3 Einfahrt Gymnasiumstraße: Adresse fürs Navi: Gymnasiumstr. 19, 89584 Ehingen "
         "P4 Einfahrt Lindenstraße: Adresse fürs Navi: Lindenstr. 24, 89584 Ehingen "
         "Parktarife Kurzparken: je angefangene 20 min: 0,50 € Tageshöchstsatz: 10 € (8:00 Uhr - 21:00 Uhr) "
         "Nachthöchstsatz: 4 € (21:00 Uhr - 8:00 Uhr) Sonntagshöchstsatz: 5 € (0:00 Uhr - 24:00 Uhr) Vertragsstrafe:")
BOOKING = ('<a href="https://maps.google.com/maps?q=48.283746,9.730288">Anfahrt</a> Parkhaus Sternplatz Ehingen '
           "Einfahrt 1 : Lindenstr. 24 Einfahrt 2 : Gymnasiumstr. 17-19 89584 Ehingen (Donau) 24/7 geöffnet "
           "Kurzparktarife Je angefangene 20 min: 0,50€ Tageshöchstsatz: 10,00€ 08:00 - 21:00 Uhr "
           "Nachthöchstsatz: 4,00€ 21:00 - 08:00 Uhr Sonntagshöchstsatz: 5,00€ 00:00 - 24:00 Uhr (alle Werte inkl.")
ANCHOR = {"id": "osm:node/2664335010", "n": "Tiefgarage Am Kelterplatz", "k": "underground", "f": "yes",
          "tags": {"access": "yes"}, "a": 48.94578, "o": 8.84123, "ts": "2026-12-01T10:00:00Z"}


def central(tariff=PRICE, **overrides):
    data = {"@type": "ParkingFacility", "url": CENTRAL, "name": "Parkhaus Central",
            "address": {"addressCountry": "DE", "addressLocality": "Pforzheim", "addressRegion": "Baden-Württemberg",
                        "postalCode": "75172", "streetAddress": "Zerrennerstr. 20a"},
            "geo": {"latitude": 48.89069, "longitude": 8.69716},
            "openingHoursSpecification": {"dayOfWeek": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday",
                                                        "Saturday", "Sunday"], "opens": "00:00", "closes": "23:59"},
            **overrides}
    return (f'<script type="application/ld+json">{json.dumps(data)}</script>Parkhaus Central in Pforzheim | Contipark '
            f"Reguläres Parkentgelt {tariff} Alle Angaben ohne Gewähr Öffnungszeiten Durchgehend geöffnet "
            "00:00 - 24:00 Kundenhinweis Kfz-Stellplätze Gesamtanzahl 344").encode()


def muehlacker_pages():
    return {
        bw_sites.ADDRESS: ('<meta name="geo.position" content="48.94600;8.84124"/> Rathaus Mühlacker, Kelterplatz 7 '
                           "Zugang vom Kelterplatz und der Tiefgarage Stadtmitte").encode(),
        bw_sites.STADTWERKE: "Kelterplatz 7, 75417 Mühlacker, Tiefgarage beim Rathaus".encode(),
        bw_sites.NEWS: b"Aktuelle Meldungen",
        bw_sites.NOTICE: ("ab Montag, den 11. Januar 2027 das erste Untergeschoss (1. UG) für den Parkverkehr gesperrt. "
                          "die Ein- und Ausfahrt über die Spindel in der Hindenburgstraße gesperrt.").encode(),
        bw_sites.PARKING: ("P 30* - Tiefgarage Stadtmitte/Rathaus Zahl der Plätze: 480 Zufahrt: B 10 / Hindenburgstraße "
                           "Nutzung: öffentlich Parkdauer: max. 24h / gebührenpflichtig Öffnungszeiten: "
                           "Montag - Freitag: 6:00 bis 20:00 Uhr Samstag: 6:00 bis 15:00 Uhr "
                           "Sonn- und Feiertag: nur bei besonderen Veranstaltungen Stunden- oder Tagesticket: "
                           "bis 15 Minuten: frei (Freiticket lösen!) bis 1 Stunde: 1,00 € bis 2 Stunden: 1,50 € "
                           "bis 4 Stunden: 2,50 € bis 6 Stunden: 3,00 € bis 8 Stunden: 3,50 € bis 12 Stunden: 4,00 € "
                           "bis 24 Stunden: 5,00 € Samstags ist das Parken frei. Parken mit Parkschein - "
                           "Theater-Ticket: lösbar von 18 - 24 Uhr Zuerst gelbe Taste drücken; dann 1,50 € in "
                           "passenden Münzen einwerfen, dann grüne Taste drücken --> Theater-Ticket wird erstellt. "
                           "Das Theater-Ticket gilt bis zum nächsten Morgen, 8:00 Uhr. Von 20 bis 6 Uhr ist die TG "
                           "geschlossen. Zutritt ist dann nur mit diesem Code möglich. Eine Ausfahrt ist jederzeit "
                           "möglich. P 31 - Wertle").encode(),
    }


class DistrictSitesTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def store(self, now=NOW, prev=None):
        return sources.Sources(prev.out if prev else self.root, self.root / str(now.timestamp()), now,
                               {"sources": prev.status} if prev else {})

    def test_contipark_regular_price_and_separate_customer_card(self):
        row = contipark.site(central(), "pforzheim", CENTRAL)
        self.assertIn("2,20 €", row["t"])
        self.assertIn("Sonntag unbekannt", row["t"])
        self.assertNotIn("1,40", row["t"])
        self.assertTrue({"c", "f", "fc"}.isdisjoint(row))
        self.assertEqual(row["h"], "24/7")
        self.assertEqual(row["tarifdetails"]["maximum_24h_cent"], 1300)
        changed = contipark.site(central(PRICE.replace("2,20", "2,50")), "pforzheim", CENTRAL)
        self.assertIn("2,50 €", changed["t"])
        for bad in (PRICE.replace("2,20", "0,00"), PRICE.replace("13,00", "1,00"),
                    PRICE.replace("Mo - Sa", "Mo - Sa außer Feiertage"), PRICE.split("Pcard")[1]):
            row = contipark.site(central(bad), "pforzheim", CENTRAL)
            self.assertTrue({"t", "c", "f"}.isdisjoint(row))
        for bad in (central(url=CENTRAL + "other/"), central(geo={"latitude": 48.2, "longitude": 9.0})):
            with self.assertRaises(ValueError):
                contipark.site(bad, "pforzheim", CENTRAL)
        closed = contipark.site(central() + b" gesperrt", "pforzheim", CENTRAL)
        self.assertTrue(closed["nur_details"])
        self.assertNotIn("t", closed)

    def test_contipark_directory_and_night_rate(self):
        page = ('Parken in Freudenstadt - Contipark <a href="/de/parken/freudenstadt/tiefgarage-neu/">Haus</a>'
                '<a href="/de/parken/andere-stadt/test/">Andere</a><a href="https://example.org/a">Link</a>')
        self.assertEqual(contipark.index(page.encode(), "freudenstadt"),
                         [{"id": "tiefgarage-neu", "url": contipark.BASE + "freudenstadt/tiefgarage-neu/"}])
        text = ("Reguläres Parkentgelt Mo - So 00:00 - 24:00 Zeiteinheit Preis erste 30 Minuten 0,70 € "
                "je weitere angefangene 15 Minuten (ab 31. Minute) 0,70 € Höchstsatz pro 24 Stunden 14,00 € "
                "Mo - So 19:00 - 07:00 Zeiteinheit Preis Pauschale 7,00 € Pcard Mo - So 00:00 - 24:00 "
                "Zeiteinheit Preis erste 30 Minuten 0,30 € je weitere angefangene 15 Minuten (ab 31. Minute) "
                "0,30 € Höchstsatz pro 24 Stunden 8,00 € Mo - So 19:00 - 07:00 Zeiteinheit Preis Pauschale 7,00 € "
                "Alle Angaben ohne Gewähr")
        row = contipark._tariff(text)
        self.assertEqual(row["tarifdetails"]["weitere_min"], 15)
        self.assertEqual(row["tarifdetails"]["nacht"]["pauschale_cent"], 700)
        self.assertIsNone(tariffs.quote_record(row, NOW, NOW + timedelta(hours=12)))
        with self.assertRaises(ValueError):
            contipark._tariff(text.replace("19:00 - 07:00", "19:00 - 08:00"))

    def test_calw_verified_documents_and_changed_digest(self):
        for key, minutes, price in (("zob", 60, 110), ("haggasse", 30, 200), ("kaufland", 30, 200)):
            content = b"geprueftes Testdokument"
            sheet = (*calw.SITES[key][:-1], sha256(content).hexdigest())
            with patch.dict(calw.SITES, {key: sheet}):
                row = calw._sheet(key, "https://example.org/tarif.pdf", content)
                self.assertEqual(row["tarifdetails"]["freiparkdauer_min"], minutes)
                self.assertEqual(row["tarifdetails"]["stufen_min_cent"][0][1], price)
                self.assertEqual(row["f"], "yes")
                self.assertNotIn("c", row)
                self.assertTrue(row["tarifdetails"]["abschnitte_addieren"])
                self.assertEqual(row["tarifdetails"]["feiertag"]["maximum_cent"], 300)
                self.assertEqual("einkauf" in row["tarifdetails"], key == "kaufland")
                with self.assertRaises(ValueError):
                    calw._sheet(key, "https://example.org/tarif.pdf", content + b"changed")

    def test_calw_new_document_cannot_supply_a_stale_price(self):
        url = calw.BASE + "parkhaus-zob/"
        official = (f'Parkhaus ZOB | calw.de Bischofstraße 10 75365 Calw Telefon <a href="{url}">Web</a>'
                    '<a href="https://maps.google.com/maps?daddr=48.714765%2C8.741619">Anreise</a>').encode()
        pdf = calw.PDF + "ZOB.pdf"
        operator = (f'Menü Menü Parkhaus ZOB Bischofstraße 10, 75365 Calw Auf einen Blick: 240 Parkplätze '
                    f'<a href="{pdf}">Tarife</a>').encode()
        page = {"id": "zob", "url": url, "rund_um_die_uhr": True}
        data = {url: operator, calw._city_url("zob"): official, pdf: b"neue Gebuehr"}
        row = calw.site(page, data.__getitem__)
        self.assertEqual(row["h"], "24/7")
        self.assertEqual(row["preisstatus"], "Konflikt")
        self.assertTrue({"f", "t", "c"}.isdisjoint(row))
        data[url] = operator.replace(b"ZOB.pdf", b"ZOB_neu.pdf")
        self.assertNotIn("t", calw.site(page, data.__getitem__))
        data[calw._city_url("zob")] = official.replace(b"48.714765", b"48.2356")
        with self.assertRaises(ValueError):
            calw.site(page, data.__getitem__)

    def test_calw_heumaden_free_exit_is_limited(self):
        text = ("Tarife Parkhaus P&R Heumaden (24/7 - Montag bis Sonntag durchgehend geöffnet) Keine Bargeldzahlung "
                "Kurzparkertarif: Ausfahrt innerhalb von 15 Minuten kostenfrei Bis 1 Stunde: 1,00 € "
                "Bis 2 Stunden: 2,00 € Ab 3 Stunden: 3,00 € (Tarife gültig für 24 Stunden ab Einfahrt) "
                "Parkverstoß bei nicht bezahltem Parkentgelt")
        row = calw._heumaden(text)
        self.assertEqual(row["f"], "yes")
        self.assertEqual(row["pr"], 1)
        self.assertEqual(row["tarifdetails"]["ausfahrt_kostenfrei_min"], 15)
        self.assertNotIn("m", row)
        self.assertIsNone(tariffs.quote_record(row, NOW, NOW + timedelta(hours=2, minutes=1)))
        with self.assertRaises(ValueError):
            calw._heumaden(text.replace("3,00", "0,00"))

    def test_ehingen_matching_sources_and_exceptions(self):
        pages = {bw_sites.STERN: STERN.encode(), bw_sites.ARIVO: BOOKING.encode()}
        row = bw_sites._sternplatz(pages.__getitem__)
        self.assertEqual(row["tarifdetails"]["sonntag"]["maximum_cent"], 500)
        self.assertEqual(row["tarifdetails"]["nacht"]["zeit"], "21:00-08:00")
        self.assertNotIn("Feiertag", row["t"])
        self.assertNotIn("c", row)
        pages[bw_sites.ARIVO] = BOOKING.replace("5,00", "6,00").encode()
        result = bw_sites._sternplatz(pages.__getitem__)
        self.assertEqual(result["preisstatus"], "Konflikt")
        self.assertTrue({"c", "t", "f"}.isdisjoint(result))
        pages[bw_sites.ARIVO] = BOOKING.replace("Lindenstr. 24", "Lindenstr. 25").encode()
        with self.assertRaises(ValueError):
            bw_sites._sternplatz(pages.__getitem__)

    def test_muehlacker_restriction_at_local_midnight(self):
        pages = muehlacker_pages()

        def fetch(url):
            if url not in pages:
                raise TimeoutError("offline")
            return pages[url]

        before = datetime(2027, 1, 10, 22, 59, tzinfo=timezone.utc)
        for now in (before, before + timedelta(minutes=1)):
            stats = {}
            rows = bw_sites.collect(self.store(now), fetch, [ANCHOR.copy()], stats)
            self.assertEqual(stats["bw_betreiber_preise"], 1)
            row = rows[0]
            self.assertEqual(row["h"], "Mo-Fr 06:00-20:00; Sa 06:00-15:00; PH off")
            self.assertEqual(row["m"], "1440 minutes")
            self.assertEqual(row["ausfahrt"], "24/7")
            self.assertIn("Sa frei", row["t"])
            self.assertIn("Freiticket", row["t"])
            self.assertNotIn("f", row)
            self.assertEqual(row.get("cap"), 480 if now == before else None)
            self.assertEqual(row["s"], "B 10 / Hindenburgstraße" if now == before else "B 10")
        with self.assertRaises(ValueError):
            bw_sites._muehlacker(fetch, {**ANCHOR, "a": 48.95})
        pages[bw_sites.NEWS] = b"Tiefgarage wegen Bauarbeiten komplett gesperrt"
        with self.assertRaises(ValueError):
            bw_sites._muehlacker(fetch, ANCHOR)

    def test_outage_and_return_do_not_republish_old_tariff(self):
        key = "contipark:pforzheim:parkhaus-central"
        src = self.store()
        parser = lambda: contipark.site(central(), "pforzheim", CENTRAL)
        fresh = bw_sites._read(src, key, CENTRAL, parser)
        self.assertEqual(fresh["preisstand"], fresh["ts"])

        def outage():
            raise TimeoutError("offline")

        for day in (1, 21, 22):
            later = self.store(NOW + timedelta(days=day), src)
            result = bw_sites._read(later, key, CENTRAL, outage)
            if day == 22:
                self.assertIsNone(result)
                self.assertEqual(later.status[key]["status"], "abgelaufen")
            else:
                self.assertEqual(result["ts"], fresh["ts"])
                self.assertTrue(result["q"])
                self.assertTrue({"t", "c", "f", "h", "cap"}.isdisjoint(result))
        again = bw_sites._read(self.store(NOW + timedelta(days=23), later), key, CENTRAL, parser)
        self.assertIn("2,20 €", again["t"])
        other = {"id": "osm:node/5509144446", "a": 48.89091, "o": 8.69743, "k": "multi-storey",
                 "n": "Central-Parkhaus Schober", "f": "yes"}
        for change in ({"a": 48.895}, {"n": "Nachbarparkhaus"}, {"id": "osm:node/123"}):
            alias = {**other, **change}
            bw_sites._aliases(again, {alias["id"]: alias})
            self.assertNotIn("nur_details", alias)
            self.assertNotIn("t", alias)
        bw_sites._aliases(again, {other["id"]: other})
        self.assertTrue(other["nur_details"])
        self.assertNotIn("t", other)
