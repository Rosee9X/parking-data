import gzip
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from scripts import holidays, pipeline, publish, sources

NOW = datetime(2026, 12, 22, 6, tzinfo=timezone.utc)


def fail(*args):
    raise TimeoutError("offline")


def site(uid, source_id, ident):
    return {"id": ident, "source_id": source_id, "original_uid": uid, "name": uid, "type": "CAR_PARK",
            "purpose": "CAR", "lat": 48.5, "lon": 9.2, "static_data_updated_at": "2026-12-20T00:00:00Z",
            "has_fee": True}


class SourceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)

    def store(self, age, previous=None):
        directory = self.base / f"day{age}"
        if previous is None:
            return sources.Sources(self.base, directory, NOW + timedelta(days=age), {})
        return sources.Sources(previous.out, directory, NOW + timedelta(days=age), {"sources": previous.status})

    def test_api_pagination_filter_and_integrity(self):
        first = {"items": [{"id": 1}], "total_count": 2, "next_path": "/api/public/v3/parking-sites?purpose=CAR&start=2"}
        second = {"items": [{"id": 2}], "total_count": 2}
        url = sources.PARKAPI + "parking-sites?purpose=CAR"
        def fetch(address):
            return json.dumps(first if address == url else second).encode()
        endpoint = "parking-sites?purpose=CAR"
        self.assertEqual(sources.api_pages(fetch, endpoint), [{"id": 1}, {"id": 2}])
        for bad in ("https://example.net/path", "/api/public/v3/parking-sites?purpose=BIKE", None,
                    "/api/public/v3/parking-sites?purpose=CAR"):
            with self.subTest(path=bad):
                with self.assertRaises(ValueError):
                    sources.api_pages(lambda u: json.dumps({**first, "next_path": bad}).encode(), endpoint)
        for group in ({"items": [{"id": 1}], "total_count": 2}, {"items": [{"id": 2}], "total_count": 3}):
            second = group
            with self.assertRaises(ValueError):
                sources.api_pages(fetch, endpoint)

    def test_count_exactly_85_percent_and_missing_baseline(self):
        sources.check_count("Hamburg", 85, 100)
        with self.assertRaises(ValueError):
            sources.check_count("Hamburg", 84, 100)
        data = {"parking": 100, "kept_lots": 100, "kept_street_sides": 100, "untagged_lots": 100}
        pipeline._osm_guard(data, data)
        with self.assertRaises(ValueError):
            pipeline._osm_guard(data, {})
        with self.assertRaises(ValueError):
            pipeline._osm_guard({**data, "parking": 80}, data)
        with self.assertRaises(ValueError):
            pipeline._osm_guard({**data, "charge": 84}, {**data, "charge": 100})

    def test_bw_stats_use_geometry_and_count_only_published_rows(self):
        from shapely import box
        outline = box(9, 48, 9.5, 48.8).__geo_interface__
        row = {"src": "osm", "a": 48.5, "o": 9.2, "h": "24/7", "c": "2 EUR/hour", "preisstatus": "Tarif"}
        data = pipeline._bw_stats([row, {**row, "nur_details": True}, {**row, "o": 9.6}], outline)
        self.assertEqual(data["gesamt"]["eintraege"], 1)
        self.assertEqual(data["gesamt"]["mit_preis"], 1)
        self.assertEqual(data["gesamt"]["mit_oeffnungszeiten"], 1)

    def test_one_provider_fails_without_losing_fresh_changes(self):
        def fake(status, missing=False):
            providers = [{"id": i, "uid": uid, "name": uid, "static_status": st} for i, uid, st in
                         [(1, "alpha", status), (2, "beta", "ACTIVE")]]
            sites = [site("aa", 1, 1), site("bb", 2, 2)]
            if missing:
                sites[0].pop("lon")
            sites[1]["name"] = "Neu" if status == "FAILED" or missing else "Alt"
            def get(url):
                rows = providers if url.endswith("/sources") else sites
                return json.dumps({"items": rows, "total_count": len(rows)}).encode()
            return get
        initial = self.store(0)
        rows, _ = sources.parkapi(initial, fake("ACTIVE"), {})
        self.assertEqual(len(rows), 2)
        for day, problem in ((1, fake("FAILED")), (2, fake("ACTIVE", missing=True))):
            later = self.store(day, initial)
            rows, _ = sources.parkapi(later, problem, {})
            self.assertEqual(later.status["parkapi:alpha"]["status"], "ersatz")
            self.assertEqual(later.status["parkapi:beta"]["status"], "ok")
            self.assertEqual([r["n"] for r in rows], ["aa", "Neu"])

    def test_isolated_fallback_lifetime_and_recovery(self):
        initial = self.store(0)
        values = [{"id": "hh:1", "c": "1 EUR/hour"}]
        initial.store("hamburg", lambda: values, "https://example.org/hh")
        last = initial
        for day, status in ((1, "ersatz"), (21, "ersatz"), (22, "abgelaufen")):
            current = self.store(day, last)
            rows = current.store("hamburg", fail, "https://example.org/hh")
            self.assertEqual(current.status["hamburg"]["status"], status)
            self.assertEqual(rows, values if day <= 21 else [])
            if rows:
                self.assertEqual(current.status["hamburg"]["fetched"], "2026-12-22T06:00:00Z")
            last = current
        next_day = self.store(23, last)
        fresh = [{"id": "hh:2", "c": "2 EUR/hour"}]
        self.assertEqual(next_day.store("hamburg", lambda: fresh, "https://example.org/hh"), fresh)
        self.assertEqual(next_day.status["hamburg"]["status"], "ok")

    def test_no_partial_data_and_no_corrupt_snapshot(self):
        initial = self.store(0)
        good = [{"id": f"hh:{n}"} for n in range(100)]
        url = "https://example.org/hh"
        initial.store("hamburg", lambda: good, url)
        for day, bad in enumerate((good[:84], good[:99] + [good[0]], []), 1):
            current = self.store(day, initial)
            self.assertEqual(current.store("hamburg", lambda: bad, url), good)
            self.assertEqual(current.status["hamburg"]["status"], "ersatz")
        (initial.out / "state/hamburg.json.gz").write_bytes(b"bad")
        current = self.store(4, initial)
        self.assertEqual(current.store("hamburg", fail, url), [])
        self.assertEqual(current.status["hamburg"]["status"], "fehlend")

    def test_initial_backup_has_fixed_age_and_never_replaces_a_live_source(self):
        url = "https://example.org/hh"
        initial = lambda: ([{"id": "hh:1", "c": "1 EUR/hour"}], "2026-12-22T06:00:00Z")
        first = self.store(1)
        self.assertEqual(first.store("hamburg", fail, url, initial=initial)[0]["id"], "hh:1")
        self.assertEqual(first.status["hamburg"]["status"], "ersatz")
        self.assertEqual(first.status["hamburg"]["age_days"], 1)
        second = self.store(21, first)
        revised = lambda: ([{"id": "hh:1", "c": "1 EUR/hour", "h": "24/7"}], "2026-12-22T06:00:00Z")
        self.assertEqual(second.store("hamburg", fail, url, initial=revised)[0]["h"], "24/7")
        self.assertEqual(second.status["hamburg"]["fetched"], "2026-12-22T06:00:00Z")
        self.assertTrue(second.status["hamburg"]["startbestand"])
        third = self.store(22, second)
        self.assertFalse(third.store("hamburg", fail, url, initial=initial))
        self.assertEqual(third.status["hamburg"]["status"], "abgelaufen")
        live = self.store(23, third)
        live.store("hamburg", lambda: [{"id": "hh:2"}], url, initial=initial)
        self.assertEqual(live.status["hamburg"]["status"], "ok")
        self.assertNotIn("startbestand", live.status["hamburg"])
        later = self.store(24, live)
        self.assertEqual(later.store("hamburg", fail, url, initial=initial), [{"id": "hh:2"}])

    def test_incomplete_price_proof_is_not_published(self):
        for fee in ({"t": "2 €"}, {"f": "no"}, {"c": "4 EUR/hour", "preisquelle": "https://example.org"},
                    {"fc": "yes @ (Mo-Fr 8-20)", "preisstand": "2026-12-29"}):
            row = {"id": "osm:node/1", "src": "osm", **fee}
            pipeline._check_price(row)
            self.assertTrue({"c", "t", "fc", "cc", "f"}.isdisjoint(row))
            self.assertEqual(row["preisstatus"], "Konflikt")
            self.assertEqual(row["q"], 1)
        known = {"id": "osm:node/2", "src": "osm", "f": "no", "preisquelle": "https://example.org",
                 "preisstand": "2026-12-29"}
        pipeline._check_price(known)
        self.assertEqual(known["f"], "no")

    def test_initial_backup_future_or_truncated_is_rejected(self):
        for day, timestamp, count in ((1, "2026-12-23T06:00:01Z", 100), (2, "2026-12-22T06:00:00Z", 84)):
            store = self.store(day)
            rows = [{"id": str(i)} for i in range(count)]
            self.assertFalse(store.store("hamburg", fail, "url", baseline=100, initial=lambda: (rows, timestamp)))
            self.assertEqual(store.status["hamburg"]["status"], "fehlend")
            self.assertFalse((store.out / "state/hamburg.json.gz").exists())

    def test_failed_heidelberg_surveys_are_archived_without_prices(self):
        providers = [{"id": i, "uid": uid, "name": uid, "static_status": "FAILED"}
                     for i, uid in enumerate(sources.SURVEYS, 1)]
        common = {"lat": 49.41, "lon": 8.69, "type": "ON_STREET", "address": "Hauptstraße",
                  "has_fee": False, "fee_description": "kostenlos"}
        street = {**site("1", 1, 1), **common, "side": "RIGHT",
                  "geojson": {"type": "LineString", "coordinates": [[8.69, 49.41], [8.691, 49.41]]}}
        spot = {**site("2", 2, 2), **common, "restrictions": [{"type": "DISABLED"}]}
        del spot["name"], spot["address"]

        def get(url):
            items = providers if url.endswith("/sources") else [spot] if url.endswith("/parking-spots") else [street]
            return json.dumps({"items": items, "total_count": len(items)}).encode()

        store = self.store(0)
        with patch.dict(sources.SURVEYS, {p["uid"]: 1 for p in providers}):
            self.assertEqual(sources.parkapi(store, get, {}), ([], []))
        for name in ("parkapi:heidelberg_easypark", "spots:heidelberg_disabled"):
            info = store.status[name]
            self.assertEqual((info["status"], info["count"], info["archiv_count"]), ("fehlend", 0, 1))
            entry = json.loads(gzip.decompress((store.out / info["archiv"]).read_bytes()))[0]
            self.assertEqual(entry["src"], name)
            self.assertEqual(entry["ts"], street["static_data_updated_at"])
            self.assertFalse({"f", "c", "t", "has_fee", "fee_description"} & entry.keys())
        self.assertEqual(entry["art"], "Behindertenparkplatz")
        self.assertNotIn("adresse", entry)

    def test_tariff_change_does_not_reactivate_old_price(self):
        initial = self.store(0)
        initial.store("tarif:test", lambda: [{"id": "a", "t": "2 €"}], "https://example.org")
        later = self.store(1, initial)
        def changed():
            raise sources.ChangedTariff("Neue Sonderregel")
        self.assertEqual(later.store("tarif:test", changed, "https://example.org"), [])
        self.assertEqual(later.status["tarif:test"]["status"], "pruefen")

    def test_retry_reuses_only_successful_sources(self):
        initial = self.store(0)
        initial.store("hamburg", lambda: [{"id": "hh:1"}], "https://example.org/hh")
        initial.store("berlin", fail, "https://example.org/be")
        later = sources.Sources(initial.out, self.base / "retry", NOW + timedelta(hours=2),
                                {"sources": initial.status}, retry=True)
        def unexpected():
            self.fail("Gesunde Quelle erneut geladen")
        self.assertEqual(later.store("hamburg", unexpected, "https://example.org/hh"), [{"id": "hh:1"}])
        self.assertEqual(later.store("berlin", lambda: [{"id": "be:2"}], "https://example.org/be"), [{"id": "be:2"}])
        self.assertEqual(later.retry(), [])
        self.assertTrue((later.out / "state/hamburg.json.gz").is_file())

    def test_schedule_and_retry_in_local_time(self):
        stats = {"built": "2026-12-31T23:17Z", "sources": {"osm": {}}, "retry": []}
        date = datetime.fromisoformat("2027-01-01T04:47:00+01:00")
        self.assertEqual(publish.plan(stats, date, True), "skip")
        self.assertEqual(publish.plan(stats, date, False), "build")
        stats["retry"] = ["hamburg"]
        self.assertEqual(publish.plan(stats, date, True), "retry")
        self.assertEqual(publish.plan(stats, date + timedelta(days=1), True), "build")
        self.assertEqual(publish.plan({"built": stats["built"]}, date, True), "build")

    def test_poly_uses_intersections_and_holes(self):
        raw = "test\n1\n9 48\n9.1 48\n9.1 48.1\n9 48.1\n9 48\nEND\n!2\n9.02 48.02\n9.03 48.02\n9.03 48.03\n9.02 48.03\n9.02 48.02\nEND\nEND\n"
        shape = holidays.poly(raw)
        self.assertAlmostEqual(shape.area, 0.0099)
        with self.assertRaises(ValueError):
            holidays.poly(raw[:raw.rfind("END")])
        from shapely import box
        shapes = {name: box(10, 50, 10.1, 50.1) for name in holidays.STATES}
        shapes["baden-wuerttemberg"] = box(9, 48, 9.06, 48.06)
        shapes["bayern"] = box(9.0001, 48.0001, 9.0002, 48.0002)
        with patch("scripts.common.BBOX", (48, 9, 48, 9)), patch("scripts.holidays.BBOX", (48, 9, 48, 9)):
            result = holidays.raster(shapes)
        self.assertEqual(result["rows"], [[69, 1]])
        self.assertEqual(result["unsicher"], ["960_180"])
