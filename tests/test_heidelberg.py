import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from scripts import heidelberg, sources, tariffs

NOW = datetime(2026, 12, 28, 12, tzinfo=timezone.utc)
TS = NOW.isoformat()


def site(**extra):
    def price(minutes, amount, label="Day"):
        return {"minutes": minutes, "price": amount, "tarif": label, "parkingSiteId": "P1"}

    return {"parkingSiteId": "P1", "name": "Poststraße", "addressLocality": "Heidelberg",
            "streetAddress": "Poststraße 7", "lat": "49.40772852", "lon": "8.68947287",
            "totalSpotNumber": 592, "highestFloor": 0, "staticStatus": "Open",
            "hasOpen24Hours": True, "openingHours": "00:00", "closingHours": "00:00",
            "dayStart": "07:00", "dayEnd": "21:00", "hasNightPrices": True,
            "maxDayPrice": "5", "maxNightPrice": "1", "contactPointEmail": "not-published@example.invalid",
            "prices": [price(120, "5"), price(60, "2.5"), price(20, "0.5"),
                       price(60, "0.5", "Night"), price(120, "1", "Night")], **extra}


def parse(item):
    return heidelberg._site(item, heidelberg.HOSTS[0] + "/static", TS)


def observed(**extra):
    return {"parkingSiteId": "P1", "observationDateTime": TS, "status": "Offen", "totalSpotNumber": 592,
            "freeSpotNumber": 300, "occupiedSpotNumber": 292, **extra}


class HeidelbergTests(unittest.TestCase):
    def test_exact_prices_without_unpublished_intervals_or_mixed_time_windows(self):
        row = parse(site())
        self.assertNotIn("contactPointEmail", row["daten"])
        self.assertEqual(row["preisstaffeln"]["tag"]["stufen"], [(20, 50), (60, 250), (120, 500)])
        self.assertIn("21:00–07:00", row["t"])
        self.assertNotIn("c", row)
        self.assertNotIn("24 Std.", row["t"])

        def quote(hour, minutes):
            start = datetime(2026, 12, 28, hour, tzinfo=tariffs.BERLIN)
            return tariffs.quote_record(row, start, start + timedelta(minutes=minutes))

        self.assertEqual(quote(7, 20), 50)
        self.assertEqual(quote(8, 60), 250)
        self.assertEqual(quote(23, 120), 100)
        self.assertEqual(quote(20, 60), 250)
        self.assertIsNone(quote(20, 120))
        self.assertIsNone(quote(8, 40))
        self.assertIsNone(quote(8, 180))

    def test_incomplete_or_conflicting_tables_never_imply_free_or_flat_prices(self):
        for changes in ({"prices": []}, {"maxNightPrice": "10"}, {"maxDayPrice": "2"},
                        {"description": "Für Veranstaltungen gilt eine Veranstaltungspauschale von 5 Euro"},
                        {"description": "Kunden parken 1 Std. kostenlos"}, {"staticStatus": "Closed"},
                        {"hasNightPrices": False}, {"hasOpen24Hours": False}):
            with self.subTest(changes=changes):
                row = parse(site(**changes))
                self.assertFalse({"t", "c", "f"} & row.keys())
        for price in ({"minutes": 120, "price": "6"}, {"minutes": 20, "price": "0"},
                      {"parkingSiteId": "P3"}, {"tarif": "Holiday"}):
            item = site()
            item["prices"][0].update(price)
            if price.get("minutes") == 120:
                item["prices"].append({**item["prices"][0], "price": "5"})
            row = parse(item)
            self.assertEqual(row["preisstatus"], "Konflikt")
            self.assertFalse({"t", "c", "f"} & row.keys())
        row = parse(site(parkingSiteId="P26", name="P+R Kirchheim", prices=[], totalSpotNumber=0))
        self.assertEqual((row["pr"], row["preisstatus"]), (1, "Unbekannt"))
        self.assertNotIn("cap", row)

    def test_locations_and_opening_hours(self):
        for change in ({"lon": "49.4"}, {"lat": "8.6"}, {"parkingSiteId": "P01"},
                       {"addressLocality": "Mannheim"}, {"openingHours": "25:00"}):
            with self.assertRaises(ValueError):
                parse(site(**change))
        row = parse(site(hasOpen24Hours=False, openingHours="06:00", closingHours="22:00"))
        self.assertEqual(row["h"], "Mo-Su 06:00-22:00")
        self.assertEqual(parse(site())["h"], "24/7")
        start = datetime(2026, 12, 28, 23, tzinfo=tariffs.BERLIN)
        self.assertIsNone(tariffs.quote_record(row, start, start + timedelta(hours=1)))

    def test_dynamic_counters_require_time_status_id_and_capacity(self):
        by_id = {"P1": parse(site())}
        result = heidelberg._observations([observed()], by_id, "url", NOW)
        self.assertEqual(result["P1"]["frei"], 300)
        for changes in ({"status": "Stoerung"}, {"freeSpotNumber": None}, {"freeSpotNumber": 301},
                        {"totalSpotNumber": 600}, {"parkingSiteId": "P9"},
                        {"observationDateTime": (NOW - timedelta(hours=2)).isoformat()},
                        {"observationDateTime": (NOW + timedelta(seconds=1)).isoformat()}):
            with self.assertRaises(ValueError):
                heidelberg._observations([observed(**changes)], by_id, "url", NOW)
        with self.assertRaises(ValueError):
            heidelberg._observations([observed(), observed()], by_id, "url", NOW)

    def test_feed_failover_recovery_and_no_reuse_of_stale_counters(self):
        def get(url):
            if url.startswith(heidelberg.HOSTS[0]):
                raise TimeoutError("offline")
            return json.dumps([site() if url.endswith("/static") else observed()]).encode()

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = sources.Sources(root, root / "first", NOW - timedelta(minutes=10), {}, clock=lambda: NOW)
            with patch.object(sources, "check_count"):
                rows = heidelberg.collect(first, get, [], {})
            self.assertEqual(first.status["heidelberg"]["url"], heidelberg.HOSTS[1] + "/static")
            self.assertEqual(first.status["heidelberg"]["fetched"], "2026-12-28T12:00:00Z")
            self.assertIn("belegung", rows[0])
            self.assertNotIn("rt", rows[0])
            second = sources.Sources(first.out, root / "second", NOW + timedelta(hours=2), {"sources": first.status})

            def offline(url):
                raise TimeoutError("offline")

            rows = heidelberg.collect(second, offline, [], {})
            self.assertEqual(second.status["heidelberg"]["status"], "ersatz")
            self.assertEqual(rows[0]["ts"], "2026-12-28T12:00:00Z")
            self.assertNotIn("belegung", rows[0])
            self.assertIn("heidelberg_belegung", second.retry())

    def test_only_confirmed_parkapi_ids_are_merged(self):
        def pair(**changes):
            row = parse(site())
            api = {"id": heidelberg.PARKAPI_ID + "P01", "src": "parkapi:heidelberg", "a": row["a"],
                   "o": row["o"], "n": row["n"], "i": 21746, "f": "yes", **changes}
            heidelberg._join([row], [api], True, True)
            return row, api
        city, api = pair()
        self.assertEqual((city["i"], city["site_id"]), (21746, api["id"]))
        self.assertTrue(api["nur_details"])
        self.assertIn("t", city)
        for change in ({"n": "Anderes Parkhaus"}, {"o": 8.70}, {"f": "no"}, {"q": 1}, {"c": "2 EUR/hour"}):
            city, api = pair(**change)
            self.assertEqual(city["preisstatus"], "Konflikt")
            self.assertNotIn("t", city)
        city, api = pair(id=heidelberg.PARKAPI_ID + "P02")
        self.assertNotIn("i", city)
        self.assertNotIn("nur_details", api)

    def test_api_recovery_keeps_special_cases_unpriced(self):
        for change in ({"description": "Kunden parken 1 Std. kostenlos"}, {"prices": []}, {"maxDayPrice": "8"}):
            city = parse(site(**change))
            api = {"id": heidelberg.PARKAPI_ID + "P01", "src": "parkapi:heidelberg", "a": city["a"],
                   "o": city["o"], "n": city["n"], "f": "yes"}
            heidelberg._join([city], [api], True, True)
            self.assertTrue(api["nur_details"])
            self.assertFalse({"t", "f", "c"} & city.keys())
