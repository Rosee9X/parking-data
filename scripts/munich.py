"""München: amtliche Parkregeln pro Straßenseite und die jeweils geltende Gebührenordnung."""
import json
import random
import re
from collections import Counter
from hashlib import sha256

from shapely import LineString, Point, STRtree, transform
from shapely.geometry import shape

from . import cities, operators, streets
from .common import STREET, classify, conflict, parse_stamp, stamp
from .sources import ChangedTariff

WFS = ("https://geoportal.muenchen.de/geoserver/mor_wfs/ows?service=WFS&version=1.0.0&request=GetFeature"
       "&typeName=mor_wfs:ruhver_{}&outputFormat=application/json&srsName=EPSG:4326")
SIDES = WFS.format("parkseiten_line")
AREAS = WFS.format("prm_gebiete_poly")
LAW = "https://stadt.muenchen.de/rathaus/stadtrecht/vorschrift/309.html"
TEXT = "https://stadt.muenchen.de/rathaus/stadtrecht/vorschrift/309/version5/0.html"
NOTICE = "https://ru.muenchen.de/2026/243/Stadtrat-beschliesst-Aenderung-der-Parkgebuehrenordnung-127535"
LICENSE = "https://www.govdata.de/dl-de/by-2-0"
META = {"lizenz": "dl-de/by-2-0", "lizenz_url": LICENSE, "urheber": "Landeshauptstadt München, Mobilitätsreferat"}
RESTRICTED = {"Bewohnerparken", "Behindertenparken", "E-Parken", "Carsharing", "Taxi", "Busparken", "Baustelle",
              "Absolutes Halteverbot (0-24 Uhr)", "Absolutes Halteverbot temporär",
              "Eingeschränktes Halteverbot (0-24 Uhr)", "Eingeschränktes Halteverbot temporär"}
MIXED = "Mischparken"
DISC = "Mischparken mit Parkscheibe"
SHORT = "Kurzzeitparken"
CENTER = "Altstadt und HBF"
NORMAL = "je angefangene 3 Minuten 0,10 €"
DAY = NORMAL + "; Tageshöchstsatz 11,00 €"
OLD_TOWN = ("Tag 08:00-23:00: je angefangene 12 Minuten: 0,50 €; Nacht 23:00-08:00: "
            "je angefangene 3 Minuten: 0,10 €; Tageshöchstsatz: 11,00 €")


def document(get, now):
    """Die Rahmen- und die eingebettete Textseite sind getrennte Dokumente."""
    page = get(LAW).decode("utf-8")
    if 'src="/rathaus/stadtrecht/vorschrift/309/version5/0.html"' not in page:
        raise ChangedTariff("München: neue Fassung der Gebührenordnung")
    text = operators.visible(get(TEXT))
    if not all(s in text for s in ("0,50 Euro/je angefangene 12 Minuten", "0,10 Euro/je angefangene 3 Minuten",
                                   "Gebührensatz 1 von 08.00 Uhr bis 23.00 Uhr", "Gebührensatz 2 in der übrigen Zeit",
                                   "Hauptbahnhof gilt der Gebührensatz 1", "Stadtgebiet gilt der Gebührensatz 2",
                                   "ohne ausgeschilderte Parkzeitbeschränkung beträgt die Tages höchstgebühr 11,00 Euro")):
        raise ChangedTariff("München: Tarifsätze geändert")
    update = operators.visible(get(NOTICE))
    if not all(s in update for s in ("steigen auf 3,60 Euro", "von bisher 2 Euro auf 2,80 Euro",
                                     "künftig 18 Euro statt zuvor 11 Euro", "nach Anpassung der Parkscheinautomaten")):
        raise ChangedTariff("München: Umstellung nicht bestätigt")
    return [{"id": "satzung:muenchen", "ts": now, "quelle": LAW, "text": TEXT, "beschluss": NOTICE,
             "sha256": sha256(text.encode()).hexdigest()}]


def _load(get, source, url, kind):
    data = json.loads(get(url))
    parse_stamp(data["timeStamp"])
    rows = []
    for feature in cities._features(data):
        props = feature["properties"]
        geom = shape(feature["geometry"])
        if (geom.geom_type != kind or not geom.is_valid or geom.is_empty
                or not (11.3 < geom.bounds[0] <= geom.bounds[2] < 11.9 and 48.0 < geom.bounds[1] <= geom.bounds[3] < 48.3)):
            raise ValueError("München: ungültige Geometrie")
        if kind == "LineString":
            for key in ("parkregel_gruppe", "parkregel_beschreibung", "parkregel_name", "prm_name", "strasse"):
                if key not in props:
                    raise ValueError("München: unvollständiger Parkseitendatensatz")
        elif not props["name"] or not props["status"]:
            raise ValueError("München: unvollständiges Gebiet")
        rows.append({"id": source + ":" + feature["id"], "src": source, "ts": data["timeStamp"],
                     "geometrie": feature["geometry"], "daten": props, "quelle": url, "lizenz": LICENSE})
    return rows


def _street_name(text):
    return re.sub(r"\W", "", re.sub(r"str\.?$", "strasse", (text or "").strip().casefold()))


def _project(geom):
    return transform(geom, streets.UTM.transform, interleaved=False)


def _match(row, index, sides, lines):
    """Vergleich am Straßenabschnitt und getrennt je Fahrbahnseite in metrischen Koordinaten."""
    point = Point(*streets.UTM.transform(row["o"], row["a"]))
    ids = index.query(point, predicate="dwithin", distance=18)
    if not len(ids):
        return []
    if not row.get("linie"):
        return [sides[i] for i in ids if not row.get("s") or
                _street_name(row["s"]) == _street_name(sides[i]["daten"]["strasse"])]
    if not row.get("s") or row.get("seite") not in {"left", "right", "both"}:
        return []
    line = _project(LineString(row["linie"]))
    center = line.interpolate(0.5, normalized=True)
    start, end = line.interpolate(0.4, normalized=True), line.interpolate(0.6, normalized=True)
    selected = []
    for i in ids:
        if _street_name(row["s"]) != _street_name(sides[i]["daten"]["strasse"]):
            continue
        closest = lines[i].interpolate(lines[i].project(center))
        if closest.distance(center) < 1.5:
            continue
        cross = (end.x - start.x) * (closest.y - center.y) - (end.y - start.y) * (closest.x - center.x)
        side = "left" if cross > 0 else "right"
        if row["seite"] == "both" or row["seite"] == side:
            selected.append(sides[i])
    return selected


def _windows(row, end):
    """Die OSM-Nachtregel bestätigt Sonntage und Feiertage. Ohne diese Angabe gilt der volle Wochenplan."""
    condition = row.get("fc", "")
    if not condition:
        return f"Mo-Su 09:00-{end}:00"
    if condition == f"yes @ (Mo-Sa 09:00-{end}:00)":
        return condition[7:-1]
    if row.get("f") != "yes" or not condition.startswith("no @ "):
        return None
    free = condition[5:].strip("()")
    free = re.sub(r"\s*[,;]\s*", ";", free)
    if free in (f"{end}:00-09:00;Su;PH", f"{end}:00-33:00;Su;PH"):
        return f"Mo-Sa 09:00-{end}:00; PH off"
    return None


def _price(row, props):
    """Nur vollständige Regeln. Ein Bewohnerfenster begrenzt den öffentlichen Zugang."""
    text, group = props["parkregel_beschreibung"], props["parkregel_gruppe"]
    if group == CENTER and text == "Altstadttarif 8-23 Uhr" and props["prm_name"] == "Altstadt":
        if row.get("fc") or row.get("mc") or row.get("m"):
            return None
        return {"t": OLD_TOWN, "e": "ab"}
    if (group == CENTER and text == "Hauptbahnhoftarif Kurzzeitparken 2h, mit Ausnahme frei"
            and props["prm_name"] == "Hauptbahnhof"):
        if row.get("fc") or row.get("mc") or row.get("m"):
            return None
        return {"t": "je angefangene 12 Minuten 0,50 €, höchstens 120 Minuten", "m": "120 minutes", "e": "ab"}
    if group == MIXED and text in ("Mischparken 9-23 Uhr", "Mischparken 9-18 Uhr, sonst freies Parken",
                                  "Mischparken 9-18 Uhr, Bewohnerparken 18-23 Uhr"):
        if row.get("m") or row.get("mc"):
            return None
        end = "23" if text == "Mischparken 9-23 Uhr" else "18"
        spec = _windows(row, end)
        if not spec:
            return None
        rule = {"t": DAY, "fc": f"yes @ ({spec})", "e": "ab"}
        if "Bewohnerparken" in text:
            rule["h"] = spec
        return rule
    if group == SHORT and text in ("Kurzzeitparken 2h 9-18 Uhr, Mischparken 18-23 Uhr",
                                   "Kurzzeitparken 2h 9-23 Uhr, Bewohnerparken 18-23 Uhr"):
        if row.get("m"):
            return None
        if row.get("mc") and not row["mc"].startswith(("2 hours @ (Mo-Sa 09:00-18:00", "120 minutes @ (Mo-Sa 09:00-18:00")):
            return None
        spec = _windows(row, "23")
        if not spec:
            return None
        short = spec.replace("23:00", "18:00")
        rule = {"t": NORMAL, "fc": f"yes @ ({spec})", "mc": f"120 minutes @ ({short})", "e": "ab"}
        if "Bewohnerparken" in text:
            rule.update(h=short, fc=f"yes @ ({short})")
        return rule
    return None


def _disc(row, text):
    match = re.fullmatch(r"Parkscheibe ([1-4])h 9-(18|23) Uhr(?:, Bewohner frei(?: 18-23 Uhr)?)?", text)
    if not match or row.get("f") != "no" or row.get("fc") or row.get("m"):
        return None
    limit, end = match.groups()
    spec = f"Mo-Su 09:00-{end}:00"
    if row.get("mc"):
        if not row["mc"].startswith(f"{limit} hour") or f"09:00-{end}:00" not in row["mc"]:
            return None
        if "Mo-Sa" in row["mc"] and "PH off" in row["mc"] and "Su,PH" not in row["mc"]:
            spec = f"Mo-Sa 09:00-{end}:00; PH off"
    return {"mc": f"{int(limit) * 60} minutes @ ({spec})", "d": 1}


def _assign(row, matches, areas, proof):
    if not matches:
        return "offen"
    groups = {r["daten"]["parkregel_gruppe"] for r in matches}
    descriptions = {r["daten"]["parkregel_beschreibung"] for r in matches}
    if groups & RESTRICTED:
        row.update(q=1, nur_details=True)
        conflict(row, "München: gesperrte oder reservierte Straßenseite")
        return "gesperrt"
    if len(descriptions) != 1 or len(groups) != 1 or len({r["daten"]["prm_name"] for r in matches}) != 1:
        if row.get("f") == "no":
            row["fq"] = 1
            classify(row)
        return "widerspruechlich"
    first = matches[0]
    props = first["daten"]
    group = props["parkregel_gruppe"]
    if group in (MIXED, SHORT, CENTER) and row.get("f") == "no":
        row["fq"] = 1
        classify(row)
        return "widerspruechlich"
    if not streets.public_street(row) or any(k in row for k in ("c", "cc", "t", "profil")):
        return "offen"
    name = props["prm_name"]
    if name not in areas or not all(areas[name].covers(shape(r["geometrie"])) for r in matches):
        return "offen"
    if group == DISC:
        rule = _disc(row, props["parkregel_beschreibung"])
        if not rule:
            if row.get("f") == "no":
                row["fq"] = 1
                classify(row)
            return "offen"
    elif (proof and group in (MIXED, SHORT, CENTER)
          and (row.get("f") == "yes" or row.get("fc", "").startswith("yes @ ("))):
        rule = _price(row, props)
        if not rule:
            return "offen"
        row.pop("f", None)
        row.update(preisquelle=LAW, preisstand=proof["ts"], satzungsbeleg=proof["sha256"], beschluss=NOTICE)
    else:
        return "offen"
    row.update(rule, tarifzone=name, parkseiten=sorted(r["id"] for r in matches), regelquelle=SIDES,
               lizenz=LICENSE, quellenabruf=first["quellenabruf"], regelstand=first["ts"],
               parkregel=props["parkregel_beschreibung"])
    classify(row)
    return "parkscheibe" if group == DISC else "zugeordnet"


def collect(sources, get, osm, stats):
    sides = sources.store("muenchen_parkseiten", lambda: _load(get, "muenchen_parkseiten", SIDES, "LineString"),
                          SIDES, baseline=14371, metadata=META)
    polygons = sources.store("muenchen_gebiete", lambda: _load(get, "muenchen_gebiete", AREAS, "Polygon"),
                             AREAS, baseline=84, metadata=META)
    proof = sources.store("satzung:muenchen", lambda: document(get, stamp(sources.clock())), LAW,
                          metadata={"urheber": "Landeshauptstadt München", "rolle": "Gebührenordnung"})
    counts = Counter(zugeordnet=0, offen=0, widerspruechlich=0, gesperrt=0, parkscheibe=0)
    assigned = []
    areas = {r["daten"]["name"]: shape(r["geometrie"]) for r in polygons if r["daten"]["status"] == "in Betrieb"}
    for r in sides:
        r["quellenabruf"] = sources.status["muenchen_parkseiten"]["fetched"]
    lines = [_project(shape(r["geometrie"])) for r in sides]
    index = STRtree(lines)
    south, west, north, east = streets.BOUNDS["muenchen"]
    for row in osm:
        if row.get("k") not in STREET or row.get("pr") or row.get("nur_details"):
            continue
        if not (south < row["a"] < north and west < row["o"] < east):
            continue
        matches = _match(row, index, sides, lines)
        if not matches:
            if row.get("f") == "yes" or row.get("fc"):
                counts["offen"] += 1
            continue
        status = _assign(row, matches, areas, proof[0] if proof else None)
        counts[status] += 1
        if status == "zugeordnet":
            assigned.append(row)
    sample = random.Random(20261230).sample(assigned, min(10, len(assigned)))
    stats.setdefault("strassenpreise", {})["muenchen"] = {
        **counts, "parkseiten": len(sides), "gebiete": len(polygons), "stichprobe": [r["id"] for r in sample]}
    return sides + polygons
