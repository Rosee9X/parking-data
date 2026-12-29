"""Amtliche Kreisgrenzen für die Abdeckungsstatistik, getrennt von den Tarifregeln."""
import json
import re
from collections import Counter

import shapely
from shapely.geometry import shape

from .common import stamp

URL = ("https://sgx.geodatenzentrum.de/wfs_vg250?service=WFS&version=2.0.0&request=GetFeature"
       "&typeNames=vg250%3Avg250_krs&outputFormat=application%2Fjson&srsName=EPSG%3A4326"
       "&CQL_FILTER=ags%20LIKE%20%2708%25%27")
META = {"anbieter": "Bundesamt für Kartographie und Geodäsie", "lizenz": "dl-de/by-2-0",
        "lizenz_url": "https://www.govdata.de/dl-de/by-2-0",
        "link": "https://sgx.geodatenzentrum.de/web_public/gdz/datenquellen/datenquellen_vg_nuts.pdf"}


def parse(raw, now):
    data = json.loads(raw)
    features = data["features"]
    if (data["type"] != "FeatureCollection" or data["crs"]["properties"]["name"] != "urn:ogc:def:crs:EPSG::4326"
            or data["numberMatched"] != len(features) or data["numberReturned"] != len(features)):
        raise ValueError("VG250: unvollständiges Ergebnis oder falsches Koordinatensystem")
    rows = []
    for feature in features:
        props = feature["properties"]
        if props["gf"] == 2:  # Wasserflächen haben dieselbe Kreiskennung wie die Landfläche.
            continue
        if (props["gf"] != 4 or props["lkz"] != "BW" or not re.fullmatch(r"08[1-4]\d\d", props["ags"])
                or props["bez"] not in ("Stadtkreis", "Landkreis") or not props["gen"]):
            raise ValueError("VG250: unerwartete Gebietseinheit")
        area = shape(feature["geometry"])
        if (area.geom_type not in ("Polygon", "MultiPolygon") or not area.is_valid or not area.area
                or not shapely.box(7, 47, 11, 50).covers(area)):
            raise ValueError("VG250: ungültige Kreisfläche")
        rows.append({"id": props["ags"], "name": props["gen"], "typ": props["bez"],
                     "geometry": feature["geometry"], "ts": now})
    if len(rows) != 44 or len({r["id"] for r in rows}) != 44 or sum(r["typ"] == "Stadtkreis" for r in rows) != 9:
        raise ValueError("VG250: erwartet werden 9 Stadt- und 35 Landkreise")
    return rows


def collect(sources, get):
    rows = sources.store("vg250_bw", lambda: parse(get(URL), stamp(sources.clock())), URL, metadata=META)
    if rows:
        sources.status["vg250_bw"]["urheber"] = f"© BKG ({rows[0]['ts'][:4]}) dl-de/by-2-0"
    return rows


def metrics(rows):
    counts = Counter(eintraege=0, mit_preis=0, mit_oeffnungszeiten=0, mit_gebuehrenzeiten=0, mit_hoechstdauer=0,
                     kostenfrei=0, unbekannt=0, konflikte=0)
    for row in rows:
        counts["eintraege"] += 1
        counts["mit_preis"] += bool(row.get("c") or row.get("t"))
        counts["mit_oeffnungszeiten"] += bool(row.get("h"))
        counts["mit_gebuehrenzeiten"] += bool(row.get("fc") or row.get("cc"))
        counts["mit_hoechstdauer"] += bool(row.get("m") or row.get("mc"))
        counts["kostenfrei"] += row["preisstatus"] == "Kostenfrei"
        counts["unbekannt"] += row["preisstatus"] == "Unbekannt"
        counts["konflikte"] += row["preisstatus"] == "Konflikt"
    return dict(counts)


def coverage(rows, areas):
    """Einen Punkt nur bei eindeutigem Treffer zählen. Grenzfälle separat ausweisen."""
    tree = shapely.STRtree([shape(area["geometry"]) for area in areas])
    points = shapely.points([r["o"] for r in rows], [r["a"] for r in rows])
    hits, indices = tree.query(points, predicate="within")
    counts = Counter(hits)
    groups = [[] for _ in areas]
    for index, district in zip(hits, indices):
        if counts[index] == 1:
            groups[district].append(rows[index])
    result = {area["id"]: {"name": area["name"], "typ": area["typ"], **metrics(group)}
              for area, group in zip(areas, groups)}
    missing = metrics([row for index, row in enumerate(rows) if counts[index] != 1])
    return {"kreise": result, "ohne_kreis": missing}
