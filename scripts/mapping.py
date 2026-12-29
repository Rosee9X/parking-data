"""Nur belegte Anlagen zusammenführen. Der Widget-Radius dient als Sicherheitsprüfung."""
from collections import defaultdict
from datetime import date

from shapely.geometry import Point, shape

from . import operators, prices, tariffs
from .common import PRICE, classify, conflict, distance
from .sources import ChangedTariff, MAX_AGE_DAYS


def operator_rules(sources, fetch, data):
    """Alle Betreiber abfragen. Ein neues, vollständig erkanntes Preisblatt gilt nur für seine IDs."""
    by_url = defaultdict(list)
    for entry in data["tarife"] + data["nur_id"]:
        by_url[entry["quelle"]].append(entry)
    result = {}
    for url, entries in by_url.items():
        first = entries[0]
        name = prices.source_key(first)
        approved = data["profile"][first["profil"]]

        def read():
            raw = fetch(url)
            try:
                parsed = operators.parse(first, approved, raw)
            except ValueError as error:
                raise ChangedTariff(str(error)) from error
            return [{"id": name, **parsed}]

        verified = sources.store(name, read, url)
        info = sources.status[name]
        if verified:
            rule = verified[0]
            info["abweichung"] = rule["profil"] != approved
        elif info["status"] == "fehlend" and (not sources.previous.get(name) or sources.previous[name].get("manuell_geprueft")):
            # Einmaliger Start mit der zuletzt manuell geprüften Betreiberregel.
            days = (sources.date - date.fromisoformat(data["geprueft"])).days
            if not 0 <= days <= MAX_AGE_DAYS:
                continue
            rule = {"profil": approved, "tarif": first["tarif"]}
            info["manuell_geprueft"] = data["geprueft"]
        else:
            continue
        for entry in entries:
            result[entry["name"]] = {**rule, "quelle": url, "stand": info.get("fetched", data["geprueft"]),
                                    "status": info["status"], "abweichung": info.get("abweichung", False)}
    return result


def _matches(entry, row):
    if row.get("n") not in entry["namen"] or row.get("q") or row.get("preisstatus") == "Konflikt":
        return False
    if "adresse" in entry:
        if row["id"].startswith("osm:"):
            if row.get("tags", {}).get("addr:street") != entry["adresse"].split(",")[0]:
                return False
        elif row.get("daten", {}).get("address") != entry["adresse"]:
            return False
    anchor = entry.get("pruefpunkt") or [entry["lat"], entry["lon"]]
    if distance(row, {"a": anchor[0], "o": anchor[1]}) > 60:
        return False
    if row.get("f") == "no" or row.get("fc") or row.get("cc"):
        return False
    if row.get("c") or row.get("t"):
        # Die belegte Betreibertabelle ersetzt genau die dokumentierte verkürzte OSM-Angabe.
        return (row["id"] in {"osm:way/51909567", "osm:node/1671649150", "osm:node/928993318"}
                and row.get("c") == "2 EUR/hour")
    return True


def _apply(row, entry, rule):
    for k in PRICE:
        row.pop(k, None)
    row.update(f="yes", t=rule["tarif"], profil=rule["profil"], preisquelle=rule["quelle"],
               preisstand=rule["stand"], tarifstatus=rule["status"], site_id=entry["ids"][0])
    for key in ("h", "stellplaetze_betreiber", "einfahrtshoehe"):
        if key in rule:
            row.setdefault(key, rule[key])
    if rule.get("h") and row["h"] != rule["h"]:
        # Bei unterschiedlichen Öffnungszeiten bleibt der belegte Tarif getrennt von der Zugangszeit.
        if row["h"] in ("Mo-Su,PH 00:00-00:00", "Mo-Su 00:00-24:00") and rule["h"] == "24/7":
            row["h"] = "24/7"
        else:
            row.pop("h")
            row["hinweis"] = "Öffnungszeiten widersprüchlich"
    row.pop("layer", None)
    classify(row)


def _merge_aliases(rows, stats):
    """Bei gemeinsam belegter Anlage eine Widget-Zeile. Quellen und Abweichungen bleiben erhalten."""
    if len(rows) < 2:
        return
    if any(distance(rows[0], row) > 60 for row in rows[1:]):
        for row in rows:
            conflict(row, "Der Standort einer bestätigten ID hat sich verschoben")
        return
    primary = rows[0]
    for alias in rows[1:]:
        if any(key in alias and primary.get(key) not in (alias[key], None) for key in ("h", "m", "mc", "d")):
            continue
        for key in ("h", "m", "mc", "d", "cap", "pr"):
            if key in alias:
                primary.setdefault(key, alias[key])
        alias["nur_details"] = True
        stats["aliases"] += 1


def _guard_radius(records, entry, stats):
    """Neue Nachbarn im 60-m-Kreis können sonst den Tarif aus main übernehmen."""
    anchor = {"a": entry["lat"], "o": entry["lon"]}
    for row in records:
        if abs(row["a"] - anchor["a"]) > 0.0006 or abs(row["o"] - anchor["o"]) > 0.001:
            continue
        if row.get("nur_details") or distance(anchor, row) > 60:
            continue
        if row["id"] in entry["ids"] and row.get("site_id") == entry["ids"][0]:
            continue
        row["nur_details"] = True
        row["grund"] = "Widget-Radius überschneidet eine unbestätigte Anlage"
        stats["radius_gesperrt"] += 1


def _assign_zone(by_id, data, now, stats):
    """Die Satzung nennt den Platz. Zwei unabhängige Quellen müssen die Anlage identifizieren."""
    for city, config in data["stadtzonen"].items():
        for mapping in config.get("zuordnungen", []):
            if now.astimezone(tariffs.BERLIN).date() < date.fromisoformat(mapping["ab"]):
                continue
            rule = tariffs.zone_rule(data, city, mapping["zone"], now)
            if not rule or mapping["name"] not in rule.get("plaetze", ()):
                continue
            osm, api = (by_id.get(key) for key in mapping["ids"])
            if not osm or not api or api["daten"].get("address") != mapping["adresse"] or "flaeche" not in osm:
                continue
            geo = shape(osm["flaeche"])
            if not geo.covers(Point(api["daten"]["lon"], api["daten"]["lat"])):
                continue
            if any(row.get("q") or row.get("f") == "no" or row.get("preisstatus") == "Konflikt" or
                   any(k in row for k in ("c", "cc", "fc", "t")) for row in (osm, api)):
                continue
            for row in (osm, api):
                row["site_id"] = mapping["ids"][0]
                row["zone"] = f"{city}:{rule['zone']}"
                row["regel"] = rule
                row["preisquelle"] = rule["quelle"]
                row["preisstand"] = rule["ab"]
                row["fc"] = f"yes @ ({rule['zeit']})"
                minutes = str(rule["intervall_s"] / 60).replace(".", ",")
                row["t"] = f"{tariffs.euros(rule['cent'])} je angefangene {minutes} Minuten am Automaten"
                row.pop("f", None)
                classify(row)
            _merge_aliases([api, osm], stats)
            stats["stadtzonen"] += 1


def _references(by_id):
    """Eine OSM-Referenz belegt die Identität, aber keinen übertragbaren Preis."""
    for row in by_id.values():
        osm = by_id.get(row.get("osm_ref"))
        if not osm or distance(osm, row) > 60:
            continue
        row["site_id"] = osm["id"]
        osm["site_id"] = osm["id"]
        if any(one.get("f") == "no" and (other.get("f") == "yes" or other.get("fc") or other.get("c"))
               for one, other in ((osm, row), (row, osm))):
            for item in (row, osm):
                conflict(item, "OSM und ParkAPI widersprechen sich")


def apply(records, data, rules, now, stats):
    by_id = {row["id"]: row for row in records}
    if len(by_id) != len(records):
        raise ValueError("Doppelte Standort-ID")
    _references(by_id)
    for entry in data["tarife"] + data["nur_id"]:
        rule = rules.get(entry["name"])
        matches = []
        for key in entry["ids"]:
            row = by_id.get(key)
            if not row:
                continue
            if not rule or not _matches(entry, row):
                conflict(row, "Tarif oder Standort nicht bestätigt")
                stats["tarif_gesperrt"] += 1
                continue
            _apply(row, entry, rule)
            matches.append(row)
        _merge_aliases(matches, stats)
        if matches:
            stats["tarif_anlagen"] += 1
    _assign_zone(by_id, data, now, stats)
    for entry in data["tarife"]:
        _guard_radius(records, entry, stats)
