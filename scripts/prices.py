"""Belegte Preisänderungen und Sperren mit dem direkt vom Widget gelesenen Tarifbestand abgleichen."""
import gzip
import json
import re
from collections import defaultdict
from copy import deepcopy
from pathlib import Path

from . import pack, tariffs
from .common import distance, parse_stamp


def source_key(entry):
    return "tarif:" + re.sub(r"[^a-zA-Z0-9_]+", "_", entry["ids"][0])


def _structure(profile):
    """Mit Ausnahme positiver Geldbeträge muss die gesamte Regel gleich bleiben."""
    result = deepcopy(profile)
    for rule in result.values():
        if not isinstance(rule, dict):
            continue
        for key in ("stufen", "folgen"):
            for level in rule.get(key, ()):
                if level[1] > 0:
                    level[1] = 1
        if "weiter" in rule and rule["weiter"][1] > 0:
            rule["weiter"][1] = 1
        for key in ("pauschale", "maximum"):
            if key in rule and rule[key] > 0:
                rule[key] = 1
    return result


def _groups(data):
    groups = defaultdict(list)
    for e in data["tarife"] + data["nur_id"]:
        groups[e["quelle"]].append(e)
    return groups


def _confirmed(entry, rule, rows):
    """Mindestens eine aktive, eindeutig wiedergefundene Anlage mit genau diesem Preis."""
    anchor = entry.get("pruefpunkt") or [entry["lat"], entry["lon"]]
    return any(row["id"] in entry["ids"] and row.get("n") in entry["namen"] and not row.get("nur_details")
               and not row.get("q") and row.get("tarifstatus") == "ok" and row.get("f") == "yes"
               and row.get("site_id") == entry["ids"][0] and row.get("t") == rule["tarif"]
               and row.get("profil") == rule["profil"] and row.get("preisquelle") == entry["quelle"]
               and row.get("preisstand") == rule["stand"] and distance(row, {"a": anchor[0], "o": anchor[1]}) <= 60
               for row in rows)


def _rewrite(data, changes, removed=()):
    """Mehrere Anlagen mit identischem Ausgangspreis dürfen sich unabhängig entwickeln."""
    updated = deepcopy(data)
    groups = _groups(updated)
    for url, rule in changes.items():
        entries = groups[url]
        original = entries[0]["profil"]
        before = updated["profile"][original]
        after = rule["profil"]
        if before == after or _structure(before) != _structure(after):
            raise ValueError("Keine reine Betragsänderung")
        if rule["tarif"] != tariffs.tariff_text(after):
            raise ValueError("Preistext weicht von Staffel ab")
        shared = any(e["profil"] == original for u, others in groups.items() if u != url for e in others)
        target = original
        if shared:
            target = original + "_" + pack.digest(url.encode())[:10]
            if target in updated["profile"]:
                raise ValueError("Mehrdeutige Profilkennung")
        for entry in entries:
            if entry["profil"] != original:
                raise ValueError("Eine Quelle hat unterschiedliche Preisregeln")
            if shared:
                entry["parser"] = entry.get("parser", original)
                entry["profil"] = target
            entry["tarif"] = rule["tarif"]
            entry["stand"] = parse_stamp(rule["stand"]).astimezone(tariffs.BERLIN).strftime("%Y-%m")
        # Abruf und Freigabe lesen dasselbe Profil mit unterschiedlicher Reihenfolge der JSON-Schlüssel.
        updated["profile"][target] = json.loads(pack.encode(after))
    for entry in list(updated["tarife"]):
        if entry["name"] in removed:
            updated["tarife"].remove(entry)
            entry["pruefpunkt"] = [entry.pop("lat"), entry.pop("lon")]
            entry["radius_gesperrt"] = True
            updated["nur_id"].append(entry)
    tariffs.validate(updated)
    return (json.dumps(updated, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()


def _decisions(data, rules, records):
    """Einen zweifelhaften Tarif aus der Widget-Radiussuche nehmen. Die IDs bleiben prüfbar."""
    changes, removed = {}, set()
    wanted = {key for e in data["tarife"] + data["nur_id"] for key in e["ids"]}
    rows = [r for r in records if r["id"] in wanted]
    for url, entries in _groups(data).items():
        rule = rules.get(entries[0]["name"])
        if rule and not rule.get("abweichung") and rule["status"] in ("ersatz", "fehlend"):
            # Der befristete Ersatzbestand darf niemals eine Preisänderung auslösen.
            continue
        if rule and rule["status"] == "ok" and all(_confirmed(e, rule, rows) for e in entries):
            before = data["profile"][entries[0]["profil"]]
            if rule["profil"] == before:
                continue
            if rule.get("abweichung") and _structure(before) == _structure(rule["profil"]):
                changes[url] = rule
                continue
        removed.update(e["name"] for e in entries if "lat" in e)
    return changes, removed


def _names(data, changes):
    return sorted(e["name"] for e in data["tarife"] + data["nur_id"] if e["quelle"] in changes)


def plan(data, rules, records, stats):
    """Vor der Paketbildung festhalten, welche Betreiberbestände auf main übernommen werden dürfen."""
    changes, removed = _decisions(data, rules, records)
    if changes or removed:
        info = stats["build_info"]
        info["tarife_basis_sha256"] = info["tarife_sha256"]
        info["tarife_sha256"] = pack.digest(_rewrite(data, changes, removed))
        stats["tarif_updates"] = _names(data, changes)
        stats["tarif_sperren"] = sorted(removed)


def _read_rule(directory, key, source):
    raw = (directory / "state" / (key.replace(":", "_") + ".json.gz")).read_bytes()
    if pack.digest(raw) != source["sha256"]:
        raise ValueError("Tarifquelle verändert")
    snapshot = json.loads(gzip.decompress(raw))
    if len(snapshot) != 1 or snapshot[0]["id"] != key:
        raise ValueError("Falscher Tarifbestand")
    return {**snapshot[0], "stand": source["fetched"], "status": source["status"],
            "abweichung": source.get("abweichung", False)}


def rebuild(basis, directory, stats):
    """Im Schreibjob ausschließlich bekannte, geprüfte Bestandteile verwenden."""
    info = stats["build_info"]
    if pack.digest(basis.read_bytes()) != info["tarife_basis_sha256"]:
        raise ValueError("Tarifbasis geändert")
    data = tariffs.load(basis)
    rules, bands = {}, set()
    for url, entries in _groups(data).items():
        entry = entries[0]
        key = source_key(entry)
        source = stats["sources"][key]
        if source["url"] != url:
            raise ValueError("Tarifquelle geändert")
        if source["status"] in ("ok", "ersatz"):
            rules[entry["name"]] = _read_rule(directory, key, source)
        elif source["status"] == "fehlend" and source.get("manuell_geprueft") == data["geprueft"]:
            rules[entry["name"]] = {"status": "fehlend"}
        elif source["status"] not in ("pruefen", "fehlend", "abgelaufen"):
            raise ValueError("Unbekannter Tarifstatus")
        for item in entries:
            anchor = item.get("pruefpunkt") or [item["lat"], item["lon"]]
            index = int(anchor[0] * 20)
            bands.update((index - 1, index, index + 1))
    records = []
    for index in bands:
        path = directory / "details" / f"{index}.json.gz"
        if path.exists():
            records.extend(json.loads(gzip.decompress(path.read_bytes())))
    changes, removed = _decisions(data, rules, records)
    if _names(data, changes) != stats["tarif_updates"] or sorted(removed) != stats["tarif_sperren"]:
        raise ValueError("Unvollständige Tariffreigabe")
    content = _rewrite(data, changes, removed)
    if pack.digest(content) != info["tarife_sha256"]:
        raise ValueError("Geplante Tarifänderung stimmt nicht überein")
    return content
