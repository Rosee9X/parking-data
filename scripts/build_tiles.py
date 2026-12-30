#!/usr/bin/env python3
"""Kacheln aus osmium-GeoJSON-Sequenzen und getrennt geprüften Quellen bauen.

Aufruf: python -m scripts.build_tiles parking.geojsonseq out street.geojsonseq
        python -m scripts.build_tiles --refresh out --previous prev
Die zweite Variante lädt die Quellen für den täglichen GitHub-Lauf.
"""
import json
import re
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from shapely import LineString
from shapely.geometry import shape

if __package__ in ("", None):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    __package__ = "scripts"

from .common import PRICE, STREET, cents, charge, classify, conflict, day_charge, distance, in_box, point, stamp

BAD = {"private", "no", "customers", "delivery", "permit", "residents", "employees", "staff", "students",
       "members", "agricultural", "forestry", "military", "emergency", "disabled", "agricultural;forestry"}
OPEN = {"yes", "public", "permissive", "designated"}
BAD_PARKING = {"garage_boxes", "carports", "garages", "bus", "coach", "hgv", "truck", "motorcycle",
               "bicycle", "cycle", "charging", "disabled", "caravan", "motorhome", "taxi", "private"}
GARAGE = {"multi-storey", "underground", "rooftop"}
SHAKY_NAME = re.compile(r"kunden|nur f(ü|ue)r|mitarbeiter|personal|besucher|schule|friedhof|klinik|hotel|praxis|"
                        r"rewe|lidl|aldi|edeka|kaufland|netto|penny|norma|real\b|globus|ikea|obi\b|bauhaus|hornbach|"
                        r"toom|dm\b|rossmann|mcdonald|burger king", re.I)
NOT_CAR_NAME = re.compile(r"^bus\b|busparkplatz|reisebus|\bbusse\b|behinderten|rollstuhl|wohnmobil|lkw|e-auto|elektro|ladestation", re.I)
DISABLED_ONLY = re.compile(r"(?:(\d+)\s*)?(?:Rolli|Rollstuhl|Behinderten)[ -]?(?:park|stell)pl(?:atz|ätze)\.?", re.I)
RESERVED = {"disabled", "charging", "charging_only", "taxi", "car_sharing", "carsharing", "residents",
            "resident", "loading", "loading_only", "no_parking", "no_stopping", "no_standing", "fire_lane"}
RESTRICTED_RULE = re.compile(r"\b(?:no_parking|no_stopping|no_standing|loading_only|charging_only|"
                             r"residents?|disabled|taxi|car_?sharing|fire_lane)\b", re.I)
PR_NAME = re.compile(r"\bP\s*\+\s*R\b|park\s*(&|and|\+)\s*ride", re.I)
KEEP = {"name": "n", "parking": "k", "fee": "f", "fee:conditional": "fc", "charge": "c", "charge:conditional": "cc",
        "opening_hours": "h", "maxstay": "m", "maxstay:conditional": "mc", "addr:street": "s"}


ACCESS = ("motorcar", "motor_vehicle", "vehicle", "access")
BANNED = {"no_parking", "no_stopping", "loading_only", "charging_only", "no_standing", "fire_lane"}
SIDE_KIND = {"lane", "street_side", "on_kerb", "half_on_kerb", "shoulder", "parallel", "diagonal",
             "perpendicular", "marked", "yes", "strip"}
OLD_COND = {"free": "no", "ticket": "yes", "disc": "no", "fee": "yes"}


def access(tags):
    """Die spezifischste Pkw-Regel hat Vorrang. Gemischte Werte bleiben unsicher."""
    for key in ACCESS:
        if tags.get(key):
            return tags[key].strip().lower()
    return None


def _disabled_only(tags):
    """Einzelne Behindertenplätze in einer gemischten Anlage sind kein Ausschlussgrund."""
    count = tags.get("capacity:disabled", "")
    if not count.isdigit() or int(count) <= 0:
        return False
    if tags.get("capacity"):
        return tags["capacity"] == count
    text = tags.get("description", "").strip()
    match = DISABLED_ONLY.fullmatch(text)
    return bool(match and (not match[1] or int(match[1]) == int(count)))


def blocked(tags):
    value = access(tags)
    if value in BAD or tags.get("restriction") in BANNED:
        return True
    if any(tags.get(k) in RESERVED for k in ("parking_space", "parking", "restriction", "parking:restriction",
                                            "parking:condition", "parking:condition:default", "old", "old:default")):
        return True
    if any(tags.get(k) in ("designated", "only") for k in ("car_sharing", "carsharing", "taxi", "charging", "disabled")):
        return True
    if tags.get("parking:condition") in BAD | BANNED:
        return True
    if _disabled_only(tags) or (tags.get("capacity") and tags["capacity"] == tags.get("capacity:charging")):
        return True
    if any(tags.get(k) in ("designated", "only") for k in ("bus", "coach", "access:disabled")):
        return True
    return bool(NOT_CAR_NAME.search(tags.get("name", "")))


def restricted_rule(tags):
    return any(RESTRICTED_RULE.search(tags.get(k, "")) for k in
               ("restriction:conditional", "parking:restriction:conditional", "access:conditional",
                "vehicle:conditional", "motor_vehicle:conditional", "motorcar:conditional"))


def shaky(tags):
    value = access(tags)
    if value and value not in OPEN:
        return True
    if any(k.endswith(":conditional") and k.split(":")[0] in (*ACCESS, "restriction", "parking")
           for k in tags):
        return True
    for key in ("parking:condition", "parking:condition:default", "old", "old:default"):
        if tags.get(key) and tags[key] not in ("free", "disc", "ticket", "fee"):
            return True
    if tags.get("opening_hours", "").strip().lower() in ("off", "closed", "geschlossen", "no"):
        return True
    return bool(SHAKY_NAME.search(tags.get("name", "") + " " + tags.get("operator", "")))


def osm_id(feature):
    """osmium type_id kodiert Flächen als 2 × Weg-ID oder 2 × Relations-ID + 1."""
    match = re.fullmatch(r"([nwa])(\d+)", str(feature["id"]))
    if not match:
        raise ValueError(f"Unbekannte osmium-ID {feature['id']}")
    code, number = match[1], int(match[2])
    if code == "a":
        kind, number = ("relation" if number % 2 else "way"), number // 2
    else:
        kind = "node" if code == "n" else "way"
    return f"osm:{kind}/{number}"


def feats(path):
    seen = set()
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip().lstrip("\x1e")
            if not line:
                continue
            feature = json.loads(line)
            fid = osm_id(feature)
            if fid in seen:
                continue
            seen.add(fid)
            yield fid, feature


def _price_text(text):
    """Beträge mit einer expliziten Einheit. Tages- und Wochenkarten sind keine errechneten Obergrenzen."""
    parts = text.split(";")
    if not 1 <= len(parts) <= 6:
        return None
    result = []
    for part in parts:
        match = re.fullmatch(r"(\d{1,4}(?:[.,]\d{1,2})?)\s*(?:EUR|€)\s*(?:/|pro)\s*"
                             r"(day|Tag|week|month|hour|(\d{1,2})\s*h(?:ours?)?|(\d{1,3})\s*minutes?)",
                             part.strip(), re.I)
        if not match or not 0 < cents(match[1]) <= 100_000:
            return None
        amount, unit, hours, minutes = match.groups()
        if hours:
            if not 1 <= int(hours) <= 24:
                return None
            label = "Stunde" if int(hours) == 1 else f"{int(hours)} Stunden"
        elif minutes:
            if not 1 <= int(minutes) <= 180:
                return None
            label = "Minute" if int(minutes) == 1 else f"{int(minutes)} Minuten"
        else:
            label = {"day": "Tag", "tag": "Tag", "week": "Woche", "month": "Monat", "hour": "Stunde"}[unit.lower()]
        result.append(f"{amount.replace('.', ',')} € pro {label}")
    return "; ".join(result)


def _price(row, tags):
    """Unvollständige Preisformeln bleiben als Original-Tag in den Details."""
    if row.get("f") not in ("yes", "no"):
        row.pop("f", None)
    conditions = {tags.get(key) for key in ("parking:condition", "parking:condition:default", "old", "old:default")}
    if row.get("f") == "no" and conditions & {"ticket", "fee"} and not row.get("fc"):
        conflict(row, "OSM fee=no widerspricht der Parkscheinpflicht")
        return
    if row.get("f") == "no" and (row.get("cc") or row.get("fc")):
        row.pop("f")
    if row.get("f") == "no" and row.get("c"):
        conflict(row, "OSM fee=no mit charge")
        return
    if row.get("c") and not row.get("f") and not row.get("fc") and tags.get("fee") not in (None, "yes"):
        row["q"] = 1
    if "c" not in row:
        return
    if row.get("q"):
        row.pop("c")
        return
    match = re.fullmatch(r"(\d{1,4}(?:[.,]\d{1,2})?)\s*(?:EUR|€)\s*(?:/|pro|je|per)\s*"
                         r"(?:hour|h|std\.?|stunde|(\d+)\s*(?:min(?:utes|uten)?\.?))", row["c"], re.I)
    if match:
        amount, minutes = cents(match[1]), int(match[2] or 60)
        if 0 < amount <= 100_000 and 0 < minutes <= 1440:
            if not re.fullmatch(r"\d+(?:\.\d{1,2})? EUR/hour", row["c"]):
                row["c"] = charge(amount, minutes)
            return
    if price := _price_text(row.pop("c")):
        row["t"] = price
        day_charge(row)
        return
    row["hinweis"] = "Preisangabe nur im OSM-Original"


def _record(fid, pos, tags, fetched):
    ts = tags.get("@timestamp") or fetched
    if isinstance(ts, int):
        ts = stamp(datetime.fromtimestamp(ts, timezone.utc))
    row = {**point(pos.y, pos.x), "id": fid, "src": "osm", "ts": ts}
    for key, short in KEEP.items():
        if tags.get(key):
            row[short] = str(tags[key]).strip()
    if tags.get("capacity", "").isdigit():
        row["cap"] = int(tags["capacity"])
    if tags.get("parking:disc") in ("yes", "only") or tags.get("authentication:disc") in ("yes", "only") or tags.get("parking:condition") == "disc":
        row["d"] = 1
    if "authentication:disc:conditional" in tags and not row.get("d"):
        row["q"] = 1
    if tags.get("parking:maxstay") and "m" not in row:
        row["m"] = tags["parking:maxstay"]
    if tags.get("parking:condition:maxstay") and not any(k in row for k in ("m", "mc")):
        span = tags.get("parking:condition:time_interval")
        limit = tags["parking:condition:maxstay"]
        row["mc" if span else "m"] = f"{limit} @ ({span})" if span else limit
    if shaky(tags):
        row["q"] = 1
    if restricted_rule(tags):
        row.update(q=1, nur_details=True)
    if tags.get("park_ride") not in (None, "no") or PR_NAME.search(tags.get("name", "")):
        row["pr"] = 1
    _price(row, tags)
    if any(key in row for key in ("t", "c", "cc", "fc")) or row.get("f") == "no":
        row["preisquelle"] = "https://www.openstreetmap.org/" + fid.split(":")[1]
        row["preisstand"] = ts
    row["tags"] = {k: v for k, v in tags.items() if not k.startswith("@") and k not in ("amenity", "name", "parking")}
    classify(row)
    return row


def lots(path, records, stats, fetched, mapped_areas):
    for fid, feature in feats(path):
        tags = feature["properties"]
        if tags.get("amenity") != "parking":
            continue
        stats["parking"] += 1
        if blocked(tags) or tags.get("parking") in BAD_PARKING or tags.get("capacity") == "0":
            stats["osm_excluded"] += 1
            continue
        for key in ("fee", "charge", "fee:conditional", "charge:conditional"):
            stats[key.replace(":", "_")] += key in tags
        stats["fee_yes"] += tags.get("fee") == "yes"
        stats["fee_no"] += tags.get("fee") == "no"
        geom = shape(feature["geometry"])
        if geom.is_empty or not geom.is_valid:
            stats["osm_invalid"] += 1
            continue
        pos = geom.representative_point()
        if not in_box(pos.y, pos.x):
            stats["osm_outside"] += 1
            continue
        row = _record(fid, pos, tags, fetched)
        # Nur die für Zonenprüfungen benötigten Geometrien in den OSM-Ersatzbestand aufnehmen.
        berlin_street = row.get("k") in STREET and 52.2 < pos.y < 52.8 and 13.0 < pos.x < 13.9
        if fid in mapped_areas or berlin_street:
            row["flaeche"] = feature["geometry"]
        if not any(k in tags for k in ("fee", "charge", "fee:conditional", "charge:conditional")) and row.get("k") not in GARAGE:
            row["layer"] = "u"
            stats["untagged_lots"] += 1
        else:
            stats["kept_lots"] += 1
        records.append(row)


def _side(tags, side):
    """Gemeinsame Regeln erben, danach ausschließlich die jeweilige Seite überschreiben."""
    result = {k: v for k, v in tags.items() if k in ("@timestamp", "opening_hours", "operator")}
    result.update({k: v for k, v in tags.items() if k in ACCESS or k.removesuffix(":conditional") in ACCESS})
    for key in ("fee", "charge", "maxstay", "restriction", "access", "motorcar", "vehicle", "motor_vehicle"):
        for suffix in ("", ":conditional"):
            if "parking:" + key + suffix in tags:
                result[key + suffix] = tags["parking:" + key + suffix]
    for part in ("both", side):
        base = f"parking:{part}"
        if base in tags or f"parking:lane:{part}" in tags:
            result["parking"] = tags.get(base, tags.get(f"parking:lane:{part}"))
        for key, value in tags.items():
            if key.startswith(base + ":"):
                result[key[len(base) + 1:]] = value
        old = f"parking:condition:{part}"
        if old in tags:
            result["old"] = tags[old]
        for field in ("time_interval", "default", "maxstay"):
            if old + ":" + field in tags:
                result["old:" + field] = tags[old + ":" + field]
    original = result.get("old")
    if original in BAD | BANNED | {"loading", "disabled"}:
        return None
    if original in OLD_COND and "fee" not in result:
        if "old:time_interval" in result:
            default = OLD_COND.get(result.get("old:default"))
            if default:
                result["fee"] = default
            result.setdefault("fee:conditional", f"{OLD_COND[original]} @ ({result['old:time_interval']})")
        else:
            result["fee"] = OLD_COND[original]
    if original == "disc":
        result["authentication:disc"] = "yes"
    if "old:maxstay" in result:
        result.setdefault("maxstay", result["old:maxstay"])
    if "parking" not in result and any(k in result for k in ("fee", "fee:conditional", "charge", "charge:conditional",
                                                             "maxstay", "maxstay:conditional")):
        result["parking"] = "street_side"
        result["unbestaetigte_art"] = True
    if result.get("parking") not in SIDE_KIND or blocked(result):
        return None
    return result


def street(path, records, stats, fetched):
    for fid, feature in feats(path):
        tags = feature["properties"]
        if not any(k.startswith(("parking:left", "parking:right", "parking:both", "parking:lane:")) for k in tags):
            continue
        geom = LineString(feature["geometry"]["coordinates"])
        if geom.is_empty or not geom.length:
            stats["osm_invalid"] += 1
            continue
        pos = geom.interpolate(0.5, normalized=True)
        if not in_box(pos.y, pos.x):
            continue
        rules = {side: _side(tags, side) for side in ("left", "right")}
        if rules["left"] == rules["right"]:
            rules = {"both": rules["left"]}
        for side, rule in rules.items():
            if not rule:
                continue
            kind = rule["parking"]
            rule["parking"] = kind if kind in STREET else "street_side"
            row = _record(fid + ":" + side, pos, rule, fetched)
            if rule.get("unbestaetigte_art"):
                row["q"] = 1
                classify(row)
            if tags.get("name"):
                row["s"] = tags["name"]
            if not any(k in row for k in (*PRICE, "m", "mc", "d", "q", "h")) and "fee" not in rule:
                continue
            row["seite"] = side
            row["linie"] = feature["geometry"]["coordinates"]
            records.append(row)
            stats["kept_street_sides"] += 1


def osm_records(parking, streets, fetched):
    from .tariffs import load

    mapped_areas = {m["ids"][0] for city in load()["stadtzonen"].values() for m in city.get("zuordnungen", [])}
    records, stats = [], defaultdict(int)
    lots(parking, records, stats, fetched, mapped_areas)
    if streets:
        street(streets, records, stats, fetched)
    return records, dict(stats)


def doubtful_free(records, stats):
    """Zwei verschiedene bezahlte Nachbarn sind ein Warnsignal, kein Tarifbeleg."""
    paid = defaultdict(list)
    for row in records:
        if row.get("k") in STREET and (row.get("f") == "yes" or row.get("fc") or row.get("c")):
            paid[(int(row["a"] * 1000), int(row["o"] * 700))].append(row)
    for row in records:
        if row.get("k") not in STREET or row.get("f") != "no":
            continue
        i, j = int(row["a"] * 1000), int(row["o"] * 700)
        neighbours = set()
        for y in range(i - 1, i + 2):
            for x in range(j - 1, j + 2):
                for other in paid.get((y, x), []):
                    if distance(row, other) < 60:
                        neighbours.add(other.get("site_id", other["id"]).split(":left")[0].split(":right")[0])
        if len(neighbours) >= 2:
            row["fq"] = 1
            classify(row)
            stats["doubtful_free"] += 1


def main(argv):
    from .pipeline import refresh, build_local

    if argv[1:2] == ["--refresh"]:
        refresh(argv[2:])
        return
    if len(argv) not in (3, 4):
        raise SystemExit(__doc__)
    build_local(Path(argv[1]), Path(argv[2]), Path(argv[3]) if len(argv) == 4 else None)


if __name__ == "__main__":
    main(sys.argv)
