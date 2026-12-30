import io
import json
import tempfile
import unittest
import zipfile
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

from scripts import cities, municipal, pipeline, sources, tariffs

NOW = "2026-12-27T13:00:00Z"


def collection(features, **extra):
    return json.dumps({"type": "FeatureCollection", "features": features, "numberMatched": len(features),
                       "numberReturned": len(features), "timeStamp": NOW, **extra}).encode()


def point(fid, properties, coords):
    return {"type": "Feature", "id": fid, "properties": properties,
            "geometry": {"type": "Point", "coordinates": coords}}


class CityTests(unittest.TestCase):
    def test_hamburg_night_and_cap(self):
        price = "Pro Stunde: 4,00 €\nTagesmaximum: 28,00 €\nNachtparken (21:00 - 8:00 Uhr): pro Stunde: 1,50 €, Höchstsatz: 5,00 €"
        rows = [point("hh:1", {"name": "Alsterhaus", "art": "Parkhaus", "preise": price}, [9.99, 53.55]),
                point("hh:2", {"name": "Unklar", "art": "Tiefgarage", "preise": "Pro Stunde: ab 3,50 €"}, [53.55, 9.99]),
                point("hh:3", {"name": "Ohne Angaben", "art": "Parkplatz"}, [10.01, 53.55])]
        hits = f'<FeatureCollection numberOfFeatures="3" timeStamp="{NOW}"/>'.encode()
        files = {cities.HH_URL: collection(rows), cities.HH_HITS: hits}
        result = cities.hamburg(files.__getitem__, NOW)
        start = datetime.fromisoformat("2026-12-27T22:00:00+01:00")
        self.assertEqual(tariffs.quote_record(result[0], start, start + timedelta(hours=4)), 500)
        self.assertEqual(result[0]["t"].count("5,00 €"), 1)
        self.assertNotIn("c", result[1])
        self.assertNotIn("f", result[2])
        self.assertEqual(result[1]["a"], 53.55)
        files[cities.HH_URL] = collection(rows[:-1])
        with self.assertRaises(ValueError):
            cities.hamburg(files.__getitem__, NOW)

    def test_hamburg_no_nearby_transfer_and_incomplete_terms(self):
        row = point("hh:4", {"name": "Anlage A", "art": "Parkhaus", "preise": "Pro halbe Stunde: 2,50 €"}, [9.99, 53.55])
        files = {cities.HH_URL: collection([row]), cities.HH_HITS: f'<FeatureCollection numberOfFeatures="1" timeStamp="{NOW}"/>'.encode()}
        result = cities.hamburg(files.__getitem__, NOW)
        self.assertEqual(result[0]["c"], "2.50 EUR/30 minutes")
        self.assertIsNone(cities._hh_price("Pro Stunde: 2,00 €\nTagesmaximum: 25 €\nNacht: 1,50 €"))
        self.assertIsNone(cities._hh_price("Pro Stunde: 2,00 €\nNur für Kunden"))

    def test_hamburg_archive_is_location_only(self):
        url = "https://archiv.transparenz.hamburg.de/hmbtgarchive/HMDK/parkhaeuser_json_123_snap_7.zip"
        row = point("hh:1", {"name": "Parkhaus", "art": "Parkhaus", "preise": "keine Gebühren", "frei": 12}, [9.99, 53.55])
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as archive:
            archive.writestr("de_hh_up_parkhaeuser_EPSG_4326.json", collection([row]))
        files = {cities.HH_CATALOG: f'<a href="{url}">'.encode(), url: buf.getvalue()}
        result = cities.hamburg_archive(files.__getitem__, NOW)[0]
        self.assertEqual(result["layer"], "u")
        self.assertEqual(result["preisstatus"], "Unbekannt")
        self.assertFalse({"f", "c", "t", "rt"} & result.keys())
        files[cities.HH_ARCHIVE] = files.pop(url)

        def direct(url):
            if url == cities.HH_CATALOG:
                raise TimeoutError("offline")
            return files[url]

        self.assertEqual(cities.hamburg_archive(direct, NOW)[0]["archiv"], cities.HH_ARCHIVE)

    def test_hamburg_start_has_original_timestamp_and_no_occupancy(self):
        rows, fetched = cities.hamburg_start()
        self.assertEqual(fetched, "2026-12-28T11:30:51Z")
        self.assertEqual(len(rows), 133)
        self.assertTrue(all(r["ts"] == fetched for r in rows))
        self.assertTrue(all(not {"frei", "auslastung", "received", "status", "situation", "gesamt"} & r["daten"].keys()
                            for r in rows))
        self.assertIn("hamburg:DE.HH.UP_PARKHAEUSER_10002", {r["id"] for r in rows})

    def test_hamburg_archive_ready_before_expiry_and_only_active_after_day_21(self):
        row = point("hh:1", {"name": "Parkhaus", "art": "Parkhaus", "preise": "keine Gebühren"}, [9.99, 53.55])
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as archive:
            archive.writestr("de_hh_up_parkhaeuser_EPSG_4326.json", collection([dict(row, id=f"hh:{i}") for i in range(120)]))

        def fetch(url):
            if url == cities.HH_ARCHIVE:
                return buf.getvalue()
            raise TimeoutError("offline")

        with tempfile.TemporaryDirectory() as tmp:
            prev, old = Path(tmp), {}
            for day, expected, status in [(18, 133, "ersatz"), (19, 120, "abgelaufen")]:
                now = datetime.fromisoformat(f"2027-01-{day}T08:00:00+01:00")
                out = Path(tmp, str(day))
                src = sources.Sources(prev, out, now, old)
                stats = defaultdict(int)
                rows, _ = pipeline._cities(src, stats, old, fetch)
                self.assertEqual(src.status["hamburg"]["status"], status)
                self.assertEqual(src.status["hamburg_archiv"]["count"], 120)
                self.assertEqual(len([r for r in rows if r["src"].startswith("hamburg")]), expected)
                self.assertEqual(stats["hamburg_archiv"], 0 if day == 18 else 120)
                if day == 19:
                    self.assertTrue(all(r["layer"] == "u" and not {"c", "t", "f"} & r.keys() for r in rows))
                prev, old = out, {"sources": src.status}

    def test_hamburg_offline_archive_keeps_original_date_and_never_renews_prices(self):
        def offline(url):
            raise TimeoutError("offline")

        with tempfile.TemporaryDirectory() as tmp:
            prev, old = Path(tmp), {}
            for when, active in [("2026-12-30", 0), ("2027-01-18", 0), ("2027-01-19", 120), ("2027-03-01", 120)]:
                out = Path(tmp, when)
                now = datetime.fromisoformat(when + "T08:00:00+01:00")
                src = sources.Sources(prev, out, now, old)
                stats = defaultdict(int)
                rows, _ = pipeline._cities(src, stats, old, offline)
                info = src.status["hamburg_archiv"]
                self.assertEqual((info["status"], info["quellstand"], info["count"]), ("archiv", "2026-05-20", 120))
                self.assertNotIn("fetched", info)
                self.assertIn("hamburg_archiv", src.retry())
                self.assertEqual(stats["hamburg_archiv"], active)
                self.assertEqual(len(rows), active or 133)
                if active:
                    self.assertEqual(src.status["hamburg"]["status"], "abgelaufen")
                    self.assertTrue(all(r["layer"] == "u" and r["q"] and r["ts"] == "2026-05-20"
                                        and not {"c", "t", "f", "fc", "cc", "rt", "profil"} & r.keys() for r in rows))
                else:
                    self.assertEqual(src.status["hamburg"]["fetched"], "2026-12-28T11:30:51Z")
                prev, old = out, {"sources": src.status}

    def test_berlin_polygon_holes_dates_and_mixed_prices(self):
        ring = [[13.38, 52.51], [13.41, 52.51], [13.41, 52.53], [13.38, 52.53], [13.38, 52.51]]
        hole = [[13.39, 52.515], [13.4, 52.515], [13.4, 52.52], [13.39, 52.52], [13.39, 52.515]]
        props = {"parkzone": "1", "gebuehr": "3.50 EUR", "zeiten": "Mo-Sa 9-22 Uhr", "bemerkung": "4 Stunden am Gendarmenmarkt"}
        feature = {"id": "parkzonen.1", "properties": props, "geometry": {"type": "Polygon", "coordinates": [ring, hole]}}
        zone = cities.berlin(lambda url: collection([feature]), NOW)[0]
        self.assertEqual(zone["c"], "3.50 EUR/hour")
        base = {"f": "yes", "k": "street_side", "linie": [[13.39116, 52.52211], [13.393, 52.5222]]}
        rows = [dict(base), dict(base, f="no"), dict(base, fc="no @ (PH)"), dict(base, c="2 EUR/hour"),
                dict(base, linie=[[13.391, 52.516], [13.393, 52.517]]),
                dict(base, linie=[[13.385, 52.517], [13.406, 52.517]])]
        stats = defaultdict(int)
        cities.apply_zones(rows, [zone], stats)
        self.assertEqual(stats["berlin_zone_sides"], 1)
        self.assertEqual(rows[0]["c"], "3.50 EUR/hour")
        self.assertNotIn("mc", rows[0])
        self.assertEqual(rows[1]["preisstatus"], "Unbekannt")
        self.assertNotIn("f", rows[1])
        self.assertEqual(rows[2]["fc"], "no @ (PH)")
        self.assertEqual(rows[3]["c"], "2 EUR/hour")
        self.assertNotIn("c", rows[4])
        self.assertNotIn("c", rows[5])
        props["gebuehr"] = "2,00-3,00 Euro"
        self.assertNotIn("c", cities.berlin(lambda url: collection([feature]), NOW)[0])
        props["zeiten"] = "Mo-Fr 9-17 Uhr, Sa 9-14 Uhr/ Advents-Sa 9-17 Uhr"
        props["gebuehr"] = "2,00 Euro"
        self.assertNotIn("c", cities.berlin(lambda url: collection([feature]), NOW)[0])

    def test_berlin_exact_complement_and_holidays(self):
        ring = [[13.38, 52.51], [13.41, 52.51], [13.41, 52.53], [13.38, 52.53], [13.38, 52.51]]
        props = {"parkzone": "24", "gebuehr": "2,00 Euro", "zeiten": "Mo-Fr 9-20 Uhr, Sa 9-18 Uhr", "bezirk": "Mitte"}
        feature = {"id": "parkzonen.24", "properties": props, "geometry": {"type": "Polygon", "coordinates": [ring]}}
        zone = cities.berlin(lambda url: collection([feature]), NOW)[0]
        zone["feiertagsquelle"] = cities.BE_MITTE
        free = "no @ (Mo-Fr 00:00-09:00,20:00-24:00; Sa 00:00-09:00,18:00-24:00; Su)"
        base = {"f": "yes", "k": "street_side", "linie": [[13.391, 52.522], [13.393, 52.522]], "fc": free}
        rows = [dict(base, **variant) for variant in ({}, {"fc": free.replace("20:00", "20:01")},
                {"fc": free.replace("20:00", "19:59")}, {"fc": free[:-1] + "; PH)"},
                {"tags": {"zone": "25"}}, {"q": 1}, {"t": "5 € pro Tag"}, {"cc": "3 EUR/hour @ (PH)"})]
        stats = defaultdict(int)
        cities.apply_zones(rows, [zone], stats)
        self.assertEqual(stats["berlin_zone_sides"], 1)
        self.assertEqual(rows[0]["fc"], "yes @ (Mo-Fr 09:00-20:00; Sa 09:00-18:00; PH off)")
        self.assertEqual(rows[0]["c"], "2.00 EUR/hour")
        self.assertNotIn("f", rows[0])
        self.assertTrue(all("c" not in row for row in rows[1:]))
        row = dict(base, fc="no @ (00:00-09:00)")
        cities.apply_zones([row], [dict(zone, id="berlin:29", fc="yes @ (Mo-Su 09:00-24:00)")], stats)
        self.assertEqual(row["fc"], "yes @ (Mo-Su 09:00-24:00)")
        self.assertEqual(row["preisquelle"], "berlin:29")
        row = dict(base)
        cities.apply_zones([row], [zone, dict(zone, id="berlin:25")], stats)
        self.assertNotIn("c", row)

    def test_berlin_uses_complete_parking_area_and_not_its_centre(self):
        zone = {"id": "berlin:24", "src": "berlin", "ts": NOW, "c": "2.00 EUR/hour", "fc": "yes @ (Mo-Sa 09:00-20:00)",
                "geometrie": {"type": "Polygon", "coordinates": [[[13.38, 52.51], [13.41, 52.51], [13.41, 52.53],
                                                                  [13.38, 52.53], [13.38, 52.51]]]}}
        def polygon(east):
            return {"type": "Polygon", "coordinates": [[[13.39, 52.52], [east, 52.52], [east, 52.521],
                                                         [13.39, 52.521], [13.39, 52.52]]]}
        base = {"src": "osm", "f": "yes", "k": "street_side", "flaeche": polygon(13.4), "a": 52.52, "o": 13.4}
        rows = [dict(base), dict(base, flaeche=polygon(13.42)), dict(base, k="underground"),
                dict(base, f="no", flaeche=polygon(13.42)), dict(base, src="parkapi:other")]
        stats = defaultdict(int)
        cities.apply_zones(rows, [zone], stats)
        self.assertEqual(stats["berlin_zone_sides"], 1)
        self.assertEqual(stats["berlin_zone_flaechen"], 1)
        self.assertEqual(rows[0]["preisquelle"], "berlin:24")
        self.assertTrue(all("c" not in row for row in rows[1:]))
        self.assertEqual(rows[3]["preisstatus"], "Unbekannt")
        self.assertNotIn("f", rows[3])

    def test_wfs_truncation_and_bad_crs(self):
        data = {"type": "FeatureCollection", "features": [{"id": "z"}], "numberMatched": 2, "numberReturned": 1}
        with self.assertRaises(ValueError):
            cities._features(data)
        data["numberMatched"] = 1
        data["crs"] = {"properties": {"name": "EPSG:25832"}}
        with self.assertRaises(ValueError):
            cities._features(data)
        with self.assertRaises(ValueError):
            cities._features({"type": "FeatureCollection", "features": [{"id": "a"}] * 2, "numberMatched": 2})

    def test_koeln_ticket_and_different_psa_ids(self):
        url = "https://offenedaten-koeln.de/sites/default/files/uploaded_resources/parkscheinautomat_2026-11.csv"
        header = "psa_nr,aufstellort,abschnitt_von,abschnitt_bis,stellplaetze,15min_frei,hoehstparkdauer,tagesgebuehr,gebuehr,zeiteinheit,gebuehrenzeiten,epsg_25832_x,epsg_25832_y\n"
        row = '4,Neusser Str. 453,Bergstraße,Mauenheimer Gürtel,8,ja,4,nein,"0,50 €",15 min.,Mo-Sa 09:00 - 18:00,356106.204599807,5648764.55230004\n'
        files = {cities.KOELN: f'<a href="{url}">'.encode(), url: (header + row + row.replace("4,Neusser", "2779,Neusser")).encode()}
        meters = cities.koeln(files.__getitem__, NOW)
        self.assertEqual([r["id"] for r in meters], ["koeln:4", "koeln:2779"])
        self.assertEqual((meters[0]["a"], meters[0]["o"]), (50.97248, 6.95046))
        start = datetime.fromisoformat("2026-12-28T10:00+01:00")
        def quote(minutes, **kwargs):
            return tariffs.quote_record(meters[0], start, start + timedelta(minutes=minutes), **kwargs)
        self.assertIsNone(quote(15))
        self.assertEqual(quote(15, ticket="freiticket"), 0)
        self.assertEqual(quote(16), 100)
        self.assertIsNone(quote(241))
        self.assertEqual(cities.koeln_prices(meters, datetime(2026, 12, 18).date()), 0)
        self.assertEqual(cities.koeln_prices(meters, datetime(2026, 12, 19).date()), 2)
        self.assertTrue(all(not {"c", "freiticket", "tagesticket"} & r.keys() and r["fc"] for r in meters))
        self.assertIsNone(quote(15, ticket="freiticket"))
        self.assertIsNone(quote(16))
        files[cities.KOELN] = b"Portal ohne Link"
        files[cities.KOELN_GOV] = f'<a href="{url}">'.encode()
        self.assertEqual(cities.koeln(files.__getitem__, NOW)[0]["ts"], "2026-11")
        files[url] = (header.replace("gebuehrenzeiten", "new_name") + row).encode()
        with self.assertRaises(ValueError):
            cities.koeln(files.__getitem__, NOW)

    def test_koeln_file_order_and_host(self):
        base = "https://offenedaten-koeln.de/sites/default/files/uploaded_resources/parkscheinautomat_"
        page = f'<a href="{base}2026-08.csv"><a href="{base}2026-11.csv"><a href="https://invalid.de/parkscheinautomat_2027-01.csv">'
        self.assertEqual(cities.koeln_file(page), (base + "2026-11.csv", "2026-11"))
        new = base.replace("https://", "https://www.") + "2026-12.csv"
        self.assertEqual(cities.koeln_file(page + f'<a href="{new}">'), (new, "2026-12"))
        self.assertEqual(cities.koeln_file(f'<a href="{new.removeprefix("https://www.offenedaten-koeln.de")}">'),
                         (new, "2026-12"))
        with self.assertRaises(ValueError):
            cities.koeln_file('<a href="https://invalid.de/parkscheinautomat_2027-01.csv">')

    def test_koeln_only_explicit_new_rates_during_conversion(self):
        rows = [{"ts": "2026-12", "c": price, "fc": "yes @ (Mo-Sa 09:00-23:00)"}
                for price in ("0.50 EUR/6 minutes", "0.25 EUR/6 minutes", "1.00 EUR/15 minutes")]
        proof = {"ts": NOW, "sha256": cities.KOELN_SHA}
        self.assertEqual(cities.koeln_prices(rows, datetime(2026, 12, 30).date(), proof), 0)
        self.assertEqual([r.get("c") for r in rows], ["0.50 EUR/6 minutes", "0.25 EUR/6 minutes", "1.00 EUR/15 minutes"])
        self.assertEqual([r.get("e") for r in rows], [None, None, "ab"])

    def test_karlsruhe_consistent_price_table(self):
        p = {"id": 31, "gemeinde": "Karlsruhe", "standort": "Douglasstraße 32", "stand": NOW,
             "gebuehren": "15 min = 1,50 €; 30 min = 3,00 €; 45 min = 4,50 €; 60 min = 6,00 €",
             "parkzeit": "werktags 8 bis 20 Uhr", "max_parkdauer": "1 Std.", "broetchentaste": "F"}
        feature = point("parkscheinautomaten.31", p, [460417.47, 5427328.96])
        rows = cities.karlsruhe(lambda url: collection([feature]), NOW)
        self.assertEqual(rows[0]["c"], "1.50 EUR/15 minutes")
        self.assertIn("PH off", rows[0]["fc"])
        self.assertIn("60 minutes", rows[0]["mc"])
        p["gebuehren"] = "15 min = 1,50 €; 30 min = 4,00 €"
        self.assertIsNone(cities._ka_table(p))

    def test_municipal_fee_document_and_zone_must_agree(self):
        document = {"quelle": "https://example.org/quelle", "ts": NOW, "dokument_sha256": "1" * 64}
        rastatt = {"gemeinde": "Rastatt", "tarifzone": "2", "gebuehren": "je. 30 Min = 0,40 Euro",
                   "parkzeit": "Mo-Fr 9 bis 17 Uhr / Sa 9 bis 13 Uhr", "max_parkdauer": "3 Std.",
                   "broetchentaste": "F"}
        row = {"daten": rastatt, "f": "yes"}
        municipal._apply(row, document)
        self.assertIn("0,40 € je 30 Minuten", row["t"])
        self.assertEqual(row["mindestdauer_min"], 15)
        self.assertEqual(row["fc"], "yes @ (Mo-Fr 09:00-17:00; Sa 09:00-13:00; PH off)")
        for change in ({"tarifzone": "1"}, {"gebuehren": "je. 30 Min = 0,60 Euro"},
                       {"max_parkdauer": "2 Std."}, {"bemerkung": "Sonderregel"}):
            disputed = {"daten": {**rastatt, **change}, "f": "yes"}
            municipal._apply(disputed, document)
            self.assertTrue({"c", "t"}.isdisjoint(disputed))
            self.assertNotEqual(disputed.get("f"), "no")
        ettlingen = {"gemeinde": "Ettlingen", "tarifzone": "0", "gebuehren": "je 30 min. = 1 Euro",
                     "parkzeit": "Mo-Fr 8 bis 19, Sa 8 bis 13 Uhr", "max_parkdauer": "2 Std.", "broetchentaste": "F"}
        row = {"daten": ettlingen, "f": "yes"}
        municipal._apply(row, document)
        self.assertEqual(row["c"], "0.50 EUR/15 minutes")
        self.assertIn("120 minutes", row["mc"])

    def test_changed_municipal_document_is_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = sources.Sources(tmp, Path(tmp) / "out", datetime.fromisoformat(NOW), {})
            self.assertIsNone(municipal._document(src, lambda url: b"new", "Rastatt"))
            self.assertEqual(src.status["satzung:rastatt"]["status"], "pruefen")

    def test_station_hours_are_not_transferred_to_neighbours(self):
        raw = ("Bahnhof, Burkhardt+Weber-Straße 6 (Parkhaus) Burkhardt+Weber-Straße 6 72760 Reutlingen "
               "Öffnungszeiten: Montag-Samstag 7:00-21:00 Uhr Sonntag geschlossen Zahlungsmittel").encode()
        operator = {"id": "parkapi:huefner:21", "h": "24/7", "t": "0,50 €", "f": "yes"}
        neighbour = {"id": "parkapi:reutlingen:299", "n": "Burkhardt+Weber-Straße"}
        with tempfile.TemporaryDirectory() as tmp:
            src = sources.Sources(tmp, Path(tmp) / "out", datetime.fromisoformat(NOW), {})
            municipal.station(src, lambda url: raw, [operator, neighbour], defaultdict(int))
        self.assertEqual(operator["stadt"]["h"], "Mo-Sa 07:00-21:00")
        self.assertEqual(operator["preisstatus"], "Konflikt")
        self.assertTrue({"c", "t", "f", "h"}.isdisjoint(operator))
        self.assertTrue({"c", "t", "f", "h"}.isdisjoint(neighbour))

    def test_bielefeld_access_and_formerly_public(self):
        raw = ("WKT;gid;bez;typ;oeffi;kundenp;gebuehren;zufahrt;kapazitaet\n"
               "POINT (8.54 52.03);10;Parkplatz;P;J;N;Nein;Test;10\n"
               "POINT (8.54 52.03);11;Parkplatz;P;J;J;Nein;Test;10\n")
        rows = cities.bielefeld(lambda url: raw.encode(), NOW)
        self.assertTrue(rows[0]["q"])
        self.assertNotIn("f", rows[0])
        self.assertTrue(rows[1]["nur_details"])
