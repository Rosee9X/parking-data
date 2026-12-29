import json
import os
import tempfile
import unittest
from collections import defaultdict
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from scripts import mapping, pack, prices, publish, tariffs
from scripts.sources import Sources

NOW = datetime(2026, 12, 29, 10, tzinfo=timezone.utc)
SHEET = ("Parkhaus Stadtmitte, Reutlingen Tagestarif je angefangene 15 Minuten, bis zur 1. Stunde 0,60 € "
         "jede weitere angefangene Stunde 2,00 € Tageshöchstsatz maximaler Tarif pro Tag 12,00 € "
         "Dauerparkplätze (Monatstarife)").encode()
GRID = {"step": 20, "i0": 969, "j0": 184, "rows": [[69, 1]]}


class AutomaticPrices(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root / "out"
        self.data = tariffs.load()
        for item in list(self.data["nur_id"]):
            if item.get("radius_gesperrt"):
                self.data["nur_id"].remove(item)
                item["lat"], item["lon"] = item.pop("pruefpunkt")
                item.pop("radius_gesperrt")
                self.data["tarife"].append(item)
        order = ["Parkhaus Stadtmitte Reutlingen", "Waiblingen Schwanen", "Waiblingen Hallenbad",
                 "Mannheim N1/N2 Stadthaus", "Mannheim M4a"]
        self.data["tarife"].sort(key=lambda e: order.index(e["name"]))
        self.entry = self.data["tarife"][0]
        self.data["profile"]["stadtmitte"] = json.loads(
            (Path(__file__).parent / "fixtures" / "profile_2026.json").read_text())["stadtmitte"]
        self.entry["tarif"] = tariffs.tariff_text(self.data["profile"]["stadtmitte"])
        self.others = self.data["tarife"][1:]
        self.data["tarife"] = [self.entry]
        self.basis = self.root / "tarife.json"
        self.basis.write_text(json.dumps(self.data, ensure_ascii=False))
        self.stats = defaultdict(int, build_info={"tarife_sha256": pack.digest(self.basis.read_bytes())})
        self.row = {"id": self.entry["ids"][0], "n": self.entry["namen"][0], "a": self.entry["lat"],
                    "o": self.entry["lon"], "ts": NOW.isoformat(), "src": "parkapi:huefner", "f": "yes"}
        source = Sources(self.root, self.out, NOW, {})
        self.stats["sources"] = source.status
        self.rules = mapping.operator_rules(source, lambda url: SHEET, self.data)
        mapping.apply([self.row], self.data, self.rules, NOW, self.stats)

    def test_only_confirmed_amounts_advance(self):
        self.assertIn("0,60 €", self.row["t"])
        for update in ({"q": 1}, {"nur_details": True}, {"n": "Anderer Ort"}, {"a": 48.51}, {"f": "no"},
                       {"tarifstatus": "ersatz"}, {"preisstand": "2025-01-01"}, {"site_id": "andere_ID"}):
            changes, _ = prices._decisions(self.data, self.rules, [{**self.row, **update}])
            self.assertFalse(changes)
        rule = self.rules[self.entry["name"]]
        for update in ({"status": "ersatz"}, {"status": "pruefen"}, {"abweichung": False}):
            changes, _ = prices._decisions(self.data, {self.entry["name"]: {**rule, **update}}, [self.row])
            self.assertFalse(changes)
        for key, value in (("weiter", [30, 200]), ("grenze", "24h"), ("stufen", [[15, 0], [30, 120]])):
            changed = deepcopy(rule)
            changed["profil"]["tag"][key] = value
            changed["tarif"] = tariffs.tariff_text(changed["profil"])
            changes, _ = prices._decisions(self.data, {self.entry["name"]: changed},
                                           [{**self.row, "profil": changed["profil"], "t": changed["tarif"]}])
            self.assertFalse(changes)

    def test_two_identities_need_two_confirmations(self):
        a, b = self.others[:2]
        self.data["tarife"] = [a, b]
        profile = deepcopy(self.data["profile"][a["profil"]])
        profile["tag"]["maximum"] += 50
        rule = {"profil": profile, "tarif": tariffs.tariff_text(profile), "stand": NOW.isoformat(),
                "status": "ok", "abweichung": True, "quelle": a["quelle"]}
        rows = [{"id": e["ids"][0], "n": e["namen"][0], "a": e["lat"], "o": e["lon"], "f": "yes"} for e in (a, b)]
        rules = {e["name"]: rule for e in (a, b)}
        mapping.apply(rows, self.data, rules, NOW, self.stats)
        changes, removed = prices._decisions(self.data, rules, rows[:1])
        self.assertEqual(removed, {a["name"], b["name"]})
        self.assertFalse(changes)
        prices.plan(self.data, rules, rows, self.stats)
        self.assertEqual(self.stats["tarif_updates"], sorted([a["name"], b["name"]]))

    def test_shared_profiles_are_independent(self):
        self.data["tarife"] = self.others[-2:]
        a, b = self.data["tarife"]
        a["profil"] = b["profil"] = "mpb"
        a.pop("parser", None)
        b.pop("parser", None)
        a["tarif"] = b["tarif"] = tariffs.tariff_text(self.data["profile"]["mpb"])
        for i in range(2):
            profile = deepcopy(self.data["profile"][a["profil"]])
            profile["tag"]["maximum"] += 100
            rule = {"profil": profile, "tarif": tariffs.tariff_text(profile), "stand": NOW.isoformat()}
            self.data = tariffs.validate(json.loads(prices._rewrite(self.data, {a["quelle"]: rule})))
            a, other = self.data["tarife"]
            self.assertEqual(a["tarif"], rule["tarif"])
            self.assertEqual(a.get("parser", a["profil"]), "mpb")
            self.assertEqual(other, b)

    def test_radius_is_removed_on_invalid_source_or_identity(self):
        for rules, rows in (({}, [self.row]), (self.rules, [{**self.row, "q": 1}]), (self.rules, [])):
            changes, removed = prices._decisions(self.data, rules, rows)
            self.assertEqual(removed, {self.entry["name"]})
            self.assertFalse(changes)
            updated = tariffs.validate(json.loads(prices._rewrite(self.data, changes, removed)))
            self.assertEqual(updated["tarife"], [])
            entry = updated["nur_id"][-1]
            self.assertTrue(entry["radius_gesperrt"])
            self.assertNotIn("lat", entry)
            self.assertEqual(entry["ids"], self.entry["ids"])
        self.stats["sources"][prices.source_key(self.entry)]["status"] = "pruefen"
        prices.plan(self.data, {}, [self.row], self.stats)
        self.assertEqual(self.stats["tarif_sperren"], [self.entry["name"]])
        content = prices.rebuild(self.basis, self.out, self.stats)
        self.assertFalse(json.loads(content)["tarife"])

    def package(self):
        prices.plan(self.data, self.rules, [self.row], self.stats)
        self.assertEqual(self.stats["tarif_updates"], [self.entry["name"]])
        self.stats["sources"]["osm"] = {"count": 1}
        with patch("scripts.common.BBOX", (48.49209, 9.21391, 48.49209, 9.21391)):
            pack.write(self.out, [self.row], self.stats, GRID, [], [], NOW)
            pack.validate(self.out)

    def test_rebuild_checks_source_and_approval(self):
        self.package()
        raw = prices.rebuild(self.basis, self.out, self.stats)
        updated = tariffs.validate(json.loads(raw))
        self.assertEqual(updated["tarife"][0]["tarif"], self.row["t"])
        self.assertEqual(updated["tarife"][1:], self.data["tarife"][1:])
        self.assertEqual(updated["nur_id"], self.data["nur_id"])
        self.assertEqual(updated["stadtzonen"], self.data["stadtzonen"])
        key = prices.source_key(self.entry)
        source = self.out / "state" / (key.replace(":", "_") + ".json.gz")
        original = source.read_bytes()
        source.write_bytes(original + b"bad")
        with self.assertRaises(ValueError):
            prices.rebuild(self.basis, self.out, self.stats)
        source.write_bytes(original)
        self.basis.write_bytes(raw)
        with self.assertRaises(ValueError):
            prices.rebuild(self.basis, self.out, self.stats)

    def test_publish_both_refs_or_neither(self):
        self.package()
        env = {"GIT_ALLOW_PROTOCOL": "file", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
               "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.org",
               "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.org"}
        with patch.dict(os.environ, env), patch("scripts.common.BBOX", (48.49209, 9.21391, 48.49209, 9.21391)):
            repo, origin = self.root / "repo", self.root / "origin.git"
            repo.mkdir()
            git = publish.git
            git(repo, "init", "-q", "-b", "main")
            git(repo, "init", "--bare", "-q", str(origin))
            git(repo, "remote", "add", "origin", origin.as_uri())
            (repo / "tarife.json").write_bytes(self.basis.read_bytes())
            (repo / "unchanged").write_bytes(b"keep")
            git(repo, "add", "tarife.json", "unchanged")
            git(repo, "commit", "-q", "-m", "basis")
            git(repo, "push", "-q", "origin", "HEAD:refs/heads/main", "HEAD:refs/heads/data")
            main = git(repo, "rev-parse", "HEAD")
            with self.assertRaises(ValueError):
                publish.publish(repo, self.out, "0" * 40, main=main)
            self.assertEqual(git(origin, "rev-parse", "refs/heads/main"), main)
            self.assertEqual(git(origin, "rev-parse", "refs/heads/data"), main)
            head = publish.publish(repo, self.out, main, main=main)
            self.assertEqual(git(origin, "rev-parse", "refs/heads/data"), head)
            updated = git(origin, "rev-parse", "refs/heads/main")
            self.assertEqual(git(origin, "diff", "--name-only", main, updated), "tarife.json")
            data = tariffs.validate(json.loads(git(origin, "show", updated + ":tarife.json")))
            self.assertEqual(data["tarife"][0]["tarif"], self.row["t"])
            stats = json.loads(git(origin, "show", head + ":stats.json"))
            self.assertEqual(stats["build_info"]["tarife_sha256"], pack.digest(
                (git(origin, "show", updated + ":tarife.json") + "\n").encode()))
            with self.assertRaises(ValueError):
                publish.publish(repo, self.out, head, main=main)
            self.assertEqual(git(origin, "rev-parse", "refs/heads/data"), head)
