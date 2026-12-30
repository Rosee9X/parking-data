import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from scripts import meters, sources

NOW = "2026-12-30T10:00:00Z"


def collection(*features):
    return json.dumps({"type": "FeatureCollection", "numberMatched": len(features),
                       "timeStamp": NOW, "features": list(features)}).encode()


def point(properties, coords):
    return {"id": "psa.1", "geometry": {"type": "Point", "coordinates": coords}, "properties": properties}


def area(**props):
    ring = [[7.81, 47.99], [7.85, 47.99], [7.85, 48.01], [7.81, 48.01], [7.81, 47.99]]
    return {"geometry": {"type": "Polygon", "coordinates": [ring]}, "properties": {"fid": 1, **props}}


class MeterTests(unittest.TestCase):
    def test_duesseldorf_file_and_exact_billing_interval(self):
        url = "https://opendata.duesseldorf.de/sites/default/files/parkscheinautomaten_2026.geojson"
        data = point({"psa_nr": "101", "standort": "Carlstor ggü. 2", "tarifzeiten": "Werktags 09:00 - 22:00",
                      "tarifgebuehr": "4,50 € pro Stunde", "hoechstparkzeit": "2 h", "app_sms_zone": "402101",
                      "_last_update": "2026-05-19", "email": "intern"}, [6.76955, 51.22017])
        files = {meters.DU: b"keine Seite", meters.DU_GOV: (url.replace("2026", "2025") + " " + url).encode(),
                 url: collection(data)}
        row = meters.duesseldorf(files.__getitem__, NOW)[0]
        self.assertEqual(row["c"], "0.90 EUR/12 minutes")
        self.assertEqual(row["mc"], "120 minutes @ (Mo-Sa 09:00-22:00; PH off)")
        self.assertNotIn("email", row["daten"])
        self.assertEqual(row["ts"], "2026-05-19")
        data["properties"]["tarifgebuehr"] = "Preis unbekannt"
        files[url] = collection(data)
        with self.assertRaises(ValueError):
            meters.duesseldorf(files.__getitem__, NOW)
        with self.assertRaises(ValueError):
            meters._du_url(b"https://example.org/parkscheinautomaten_2027.geojson")

    def test_freiburg_zone_and_resident_restrictions(self):
        data = point({"gid": 1, "gebuehrenzone": 1, "tarif_in_euro_h": 4.2, "laufzeiten": "werktags\n09:00 - 23:00",
                      "standort": "Colmarer Straße G 9", "aktiv": True, "hoechstparkdauer_in_h": 24}, [7.84, 48.0])
        zones = area(parkgebuehrenzone="1", parkgebuehr_je_stunde="4,20 €", **{"tages-parkpauschale": "21,00 €"})
        residents = area(prinzip="Mischprinzip")
        files = {meters.FR_ZONES: collection(zones), meters.FR_RESIDENTS: collection(residents)}
        z = meters._fr_areas(files.__getitem__, "freiburg_zonen", meters.FR_ZONES, NOW)
        proof = {"ts": NOW, "sha256": meters.FR_DIGEST}

        def read():
            rows = meters.freiburg(lambda url: collection(data), NOW)
            files[meters.FR_RESIDENTS] = collection(residents)
            r = meters._fr_areas(files.__getitem__, "freiburg_bewohner", meters.FR_RESIDENTS, NOW)
            meters._fr_rules(rows, z, r, proof)
            return rows[0]

        row = read()
        self.assertEqual(row["c"], "4.20 EUR/hour; 21 EUR/day")
        self.assertEqual(row["ticketdauer_min"], 1440)
        self.assertEqual(row["fc"], "yes @ (Mo-Sa 09:00-23:00; PH off)")
        data["properties"]["hoechstparkdauer_in_h"] = 1
        self.assertEqual(read()["c"], "4.20 EUR/hour")
        residents["properties"]["prinzip"] = "Trennprinzip"
        self.assertTrue(read()["nur_details"])
        self.assertNotIn("c", read())
        residents["properties"]["prinzip"] = "Mischprinzip"
        data["properties"]["gebuehrenzone"] = 2
        data["properties"]["tarif_in_euro_h"] = 3.5
        self.assertNotIn("c", read())
        data["properties"].update(gebuehrenzone=4, standort="Breisgauer Straße (P+R)")
        self.assertTrue(read()["nur_details"])

    def test_meter_source_failure_and_partial_wfs(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = sources.Sources(tmp, Path(tmp, "out"), datetime.fromisoformat(NOW), {})
            def offline(url):
                raise TimeoutError("offline")
            self.assertEqual(meters.collect(src, offline), ([], []))
            self.assertEqual(src.retry(), ["duesseldorf", "freiburg"])
            self.assertEqual(src.status["freiburg"]["status"], "fehlend")
        with self.assertRaises(ValueError):
            meters.freiburg(lambda url: b'{"type":"FeatureCollection","numberMatched":9,"features":[]}', NOW)
