import tempfile
import unittest
from collections import defaultdict
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

from scripts import sources, stuttgart, tariffs

NOW = datetime.fromisoformat("2026-12-30T09:00:00+01:00")


def locations():
    return [{"id": "osm:node/4082690189", "a": 48.77430, "o": 9.17281, "s": "Rotebühlplatz",
             "k": "street_side", "f": "no", "tags": {"fee": "no"}},
            {"id": "osm:way/317404979:right", "a": 48.77670, "o": 9.18045, "s": "Münzstraße",
             "k": "street_side", "f": "no", "tags": {"fee": "no"},
             "linie": [[9.1806891, 48.7770439], [9.1802193, 48.7763614]]}]


class StuttgartTest(unittest.TestCase):
    def setUp(self):
        self.files = {stuttgart.LAW: b"Law", stuttgart.SHEET: b"Street list",
                      stuttgart.CITY: ('Gebührenzone Stuttgart-City gilt: Alle Parkplätze sind von 8 bis 22 Uhr '
                                       'kostenpflichtig. Parkdauer bleibt auf eine Stunde beschränkt. '
                                       'Sonn- und Feiertage sind für alle Nutzer gebührenfrei '
                                       '<a href="/medien/ibs/Gebuehrenzone-Stuttgart-City-3.pdf">Ci3</a>').encode()}
        documents = {url: sha256(self.files[url]).hexdigest() for url in stuttgart.DOCUMENTS}
        change = patch.object(stuttgart, "DOCUMENTS", documents)
        change.start()
        self.addCleanup(change.stop)

    def collect(self, rows, now=NOW):
        with tempfile.TemporaryDirectory() as tmp:
            src = sources.Sources(tmp, Path(tmp, "out"), now, {})
            stats = defaultdict(int)
            stuttgart.collect(src, self.files.__getitem__, rows, stats)
            return src.status.get("stuttgart_city", {}).get("status"), stats["stuttgart_city_preise"]

    def test_confirmed_corrections_and_minute_boundaries(self):
        rows = locations()
        self.assertEqual(self.collect(rows), ("ok", 2))
        for row in rows:
            self.assertEqual(row["zone"], "stuttgart:Ci3")
            self.assertEqual(row["fc"], "yes @ (Mo-Sa 08:00-22:00; PH off)")
            self.assertEqual(row["mc"], "60 minutes @ (Mo-Sa 08:00-22:00; PH off)")
            self.assertNotIn("f", row)
            self.assertEqual(row["preisquelle"], stuttgart.LAW)
            self.assertEqual(row["zeitenquelle"], stuttgart.CITY)
            self.assertEqual(row["strassenbeleg"], stuttgart.DOCUMENTS[stuttgart.SHEET])

            def quote(seconds, start=NOW, holiday=False):
                return tariffs.quote_record(row, start, start + timedelta(seconds=seconds), holiday=holiday)

            self.assertEqual([quote(s) for s in (1, 600, 601, 3600, 3601)], [140, 140, 150, 640, None])
            self.assertEqual(quote(600, NOW.replace(hour=8)), 140)
            self.assertEqual(quote(600, NOW.replace(hour=21, minute=50)), 140)
            self.assertIsNone(quote(601, NOW.replace(hour=21, minute=50)))
            self.assertIsNone(quote(600, NOW.replace(hour=22)))
            self.assertIsNone(quote(600, NOW + timedelta(days=4)))
            self.assertIsNone(quote(600, holiday=True))
            self.assertIsNone(quote(600, holiday=None))

    def test_changes_and_missing_evidence_block_prices_and_free_labels(self):
        for url in (stuttgart.CITY, stuttgart.SHEET, stuttgart.LAW):
            with self.subTest(url=url):
                old = self.files[url]
                self.files[url] = b"{}"
                rows = locations()
                self.assertEqual(self.collect(rows)[1], 0)
                self.assertTrue(all(not {"f", "fc", "c", "t", "profil"} & r.keys() for r in rows))
                self.files[url] = old

    def test_scope_and_effective_date(self):
        base, segment = locations()
        rows = [dict(base, id="osm:node/9", f="yes"), dict(base, id="osm:node/10", f="no"),
                dict(base, id="osm:node/11", f="yes", k="surface"), dict(base, id="osm:node/12", f="yes", q=1),
                dict(base, id="osm:node/13", f="yes", m="30 minutes"),
                dict(segment, linie=segment["linie"] + [[9.18, 48.821]]),
                dict(base, id="osm:node/14", s="Wohnstraße", f="yes"), dict(base, id="osm:node/15", a=48.90, f="yes"),
                dict(base, m="30 minutes")]
        self.assertEqual(self.collect(rows), ("ok", 1))
        self.assertTrue(all("t" not in row for row in rows[1:]))
        self.assertNotIn("f", rows[-1])
        self.assertNotIn("f", rows[5])
        self.assertEqual(rows[1]["f"], "no")
        self.assertEqual(self.collect(locations(), NOW.replace(month=9, day=30)), (None, 0))
