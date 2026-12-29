import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from scripts import pack, pipeline, publish
from scripts.common import classify

NOW = datetime(2026, 12, 27, 8, tzinfo=timezone.utc)
GRID = {"step": 20, "i0": 970, "j0": 184, "rows": [[69, 1]]}
URL = "https://example.org/hh"


def record(key, **extra):
    row = {"a": 48.5, "o": 9.2, "n": "Parkplatz", "id": key, "src": "osm", "ts": "2026-12-27T06:00:00Z",
           "f": "yes", "k": "surface", **extra}
    classify(row)
    return row


class PackageTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        bbox = patch("scripts.common.BBOX", (48.5, 9.2, 48.5, 9.2))
        self.addCleanup(bbox.stop)
        bbox.start()

    def package(self, name, rows, **extra):
        path = self.root / name
        stats = {"sources": {"osm": {"count": len(rows)}}, **extra}
        pack.write(path, rows, stats, GRID, [], [], NOW)
        return path

    def test_widget_paths_and_deterministic_generation(self):
        rows = [record("osm:node/1"), record("osm:node/2", layer="u", f=None)]
        first = self.package("first", rows)
        second = self.package("second", rows[::-1])
        self.assertEqual(pack.validate(first), pack.validate(second))
        for sub in ("tiles/970_184.json", "u/970_184.json", "holidays.json", "stats.json", "manifest.json"):
            self.assertTrue((first / sub).is_file())
        self.assertEqual(json.loads((first / "tiles/970_184.json").read_bytes())[0]["f"], "yes")

    def test_tile_limit_and_no_lost_conditions(self):
        rows = [record(f"osm:node/{i}", cc="1 EUR/hour @ (Mo-Sa 09:00-20:00)") for i in range(10)]
        with patch("scripts.pack.MAX_BYTES", 310):
            path = self.package("large", rows)
            pack.validate(path)
            stats = json.loads((path / "stats.json").read_bytes())
            self.assertGreater(stats["overflow"]["tiles/970_184"], 1)
            pages = [path / "tiles/970_184.json"] + list((path / "pages/tiles").glob("*.json"))
            result = [r for f in pages for r in json.loads(f.read_bytes())]
            self.assertEqual(len(result), 10)
            self.assertTrue(all(f.stat().st_size <= 310 for f in pages))
            self.assertTrue(all(r["cc"] == rows[0]["cc"] for r in result))

    def test_missing_and_modified_files_stop_publication(self):
        for key in ("tiles/970_184.json", "u/970_184.json", "holidays.json", "stats.json", "manifest.json"):
            path = self.package(key.split("/")[0], [record("osm:node/1")])
            (path / key).unlink()
            with self.assertRaises((ValueError, FileNotFoundError)):
                pack.validate(path)
        path = self.package("modified", [record("osm:node/1")])
        (path / "tiles/970_184.json").write_bytes(b"[]")
        with self.assertRaises(ValueError):
            pack.validate(path)

    def test_new_package_rejects_price_for_uncertain_access(self):
        path = self.package("uncertain", [record("osm:node/9", q=1, c="2 EUR/hour")])
        with self.assertRaises(ValueError):
            pack.validate(path)

    def test_invalid_fees_and_missing_holiday_cells(self):
        bad = record("osm:node/7")
        bad.update(f="no", c="1 EUR/hour")
        path = self.package("bad", [bad])
        with self.assertRaises(ValueError):
            pack.validate(path)
        with self.assertRaises(ValueError):
            pack.validate_holidays({**GRID, "rows": [[69, 2]]})

    def test_integration_partial_failure_and_retry(self):
        original = self.root / "previous"
        original.mkdir()
        counts = {"parking": 1, "kept_lots": 1, "kept_street_sides": 1, "untagged_lots": 1}
        (original / "stats.json").write_text(json.dumps({**counts, "built": "2026-12-26T06:00Z"}))
        (original / "holidays.json").write_text(json.dumps(GRID))
        first = self.root / "first"
        second = self.root / "second"
        city = record("hamburg:1", src="hamburg", c="1 EUR/hour")
        def load_city(get, now):
            get(URL)
            return [city]
        def get(url):
            if url != URL:
                raise TimeoutError("offline")
            return b"data"
        with patch.dict(pipeline.CITY_SOURCES, {"hamburg": (load_city, URL, "hamburg_garages")}, clear=True), patch("builtins.print"):
            pipeline.build(first, original, lambda: ([record("osm:node/1")], counts), now=NOW, get=get)
            def offline(url):
                raise TimeoutError("offline")
            pipeline.build(second, first, lambda: ([record("osm:node/2")], counts), now=NOW+timedelta(days=1), get=offline)
            stats = json.loads((second / "stats.json").read_bytes())
            self.assertIn("hamburg", stats["retry"])
            self.assertEqual(stats["sources"]["hamburg"]["status"], "ersatz")
            rows = json.loads((second / "tiles/970_184.json").read_bytes())
            self.assertEqual({r["id"] for r in rows}, {"osm:node/2", "hamburg:1"})
            third = self.root / "third"
            pipeline.build(third, second, lambda: self.fail("OSM wurde erneut geladen"), now=NOW+timedelta(days=1, hours=2),
                           get=get, retry=True)
            self.assertEqual(json.loads((third / "stats.json").read_bytes())["sources"]["hamburg"]["status"], "ok")

    def test_local_git_lease_history_and_rollback(self):
        # Ausschließlich zwei neue lokale Repositories. Git darf nur das file-Protokoll benutzen.
        env = {"GIT_ALLOW_PROTOCOL": "file", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
               "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.org",
               "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.org"}
        with patch.dict(os.environ, env):
            repo, origin = self.root / "repo", self.root / "origin.git"
            repo.mkdir()
            git = publish.git
            git(repo, "init", "-q", "-b", "main")
            git(repo, "init", "--bare", "-q", str(origin))
            git(repo, "remote", "add", "origin", origin.as_uri())
            git(repo, "commit", "--allow-empty", "-q", "-m", "basis")
            git(repo, "push", "-q", "origin", "HEAD:refs/heads/data")
            head = git(repo, "rev-parse", "HEAD")
            old = head
            generations = []
            for n in range(4):
                path = self.package(f"data{n}", [record(f"osm:node/{n}")])
                generations.append(pack.validate(path))
                head = publish.publish(repo, path, head)
            self.assertEqual(git(origin, "rev-list", "--count", "refs/heads/data"), "3")
            with self.assertRaises(ValueError):
                publish.publish(repo, path, old)
            check = git(origin, "rev-parse", "refs/heads/data")
            self.assertEqual(check, head)
            invalid = self.package("invalid", [record("osm:node/5")])
            (invalid / "stats.json").unlink()
            with self.assertRaises(ValueError):
                publish.publish(repo, invalid, head)
            self.assertEqual(git(origin, "rev-parse", "refs/heads/data"), check)
            new = publish.publish(repo, self.root / "rollback", head, rollback=True)
            self.assertEqual(git(origin, "rev-parse", "refs/heads/data"), new)
            manifest = json.loads(git(origin, "show", "refs/heads/data:manifest.json"))
            self.assertEqual(manifest["generation"], generations[-2])
            self.assertEqual(git(origin, "rev-list", "--count", "refs/heads/data"), "3")
