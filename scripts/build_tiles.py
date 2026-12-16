#!/usr/bin/env python3
"""Baut aus OSM-Exporten (GeoJSON-Sequenzen von osmium) kleine Kacheln mit Parkplaetzen fuer das Widget.

Aufruf: build_tiles.py parking.geojsonseq out [street.geojsonseq]
  parking.geojsonseq: amenity=parking (Punkte und Flaechen, --add-unique-id=type_id)
  street.geojsonseq:  Strassen mit Parkangaben am Strassenrand (parking:both/left/right=*, alt: parking:lane:*)
Ausgabe: out/tiles/<lat20>_<lon20>.json (Kachel = 0,05 Grad), out/stats.json

Satzschluessel: a lat, o lon, n Name, k Art, f fee, fc fee:conditional, c charge, cc charge:conditional,
h opening_hours, m maxstay, mc maxstay:conditional, d Parkscheibe (1), s Strasse, q unsicher ob oeffentlich (1),
pr Park+Ride (1). Daten: (c) OpenStreetMap-Mitwirkende, ODbL.
"""
import json
import math
import os
import re
import sys
from collections import defaultdict
from datetime import datetime, timezone

STEP = 20  # Kacheln je Grad (0,05 Grad)
BBOX = (47.2, 5.8, 55.1, 15.1)  # Deutschland: lat_min, lon_min, lat_max, lon_max
MAX_BYTES = 450_000  # unter der 512-KB-Grenze des Widgets
BAD = {"private", "no", "customers", "delivery", "permit", "residents", "employees", "staff", "students",
       "members", "agricultural", "forestry", "military", "emergency", "disabled", "agricultural;forestry"}
OPEN = {"yes", "public", "permissive", "destination", "designated"}
BAD_PARKING = {"garage_boxes", "carports", "garages"}
GARAGE = {"multi-storey", "underground", "rooftop"}
SHAKY_NAME = re.compile(r"kunden|nur f(ü|ue)r|mitarbeiter|personal|besucher|schule|friedhof|klinik|hotel|praxis|"
                        r"rewe|lidl|aldi|edeka|kaufland|netto|penny|norma|real\b|globus|ikea|obi\b|bauhaus|hornbach|"
                        r"toom|dm\b|rossmann|mcdonald|burger king", re.I)
PR_NAME = re.compile(r"\bP\s*\+\s*R\b|park\s*(&|and|\+)\s*ride", re.I)
KEEP = {"name": "n", "parking": "k", "fee": "f", "fee:conditional": "fc", "charge": "c", "charge:conditional": "cc",
        "opening_hours": "h", "maxstay": "m", "maxstay:conditional": "mc", "addr:street": "s"}


def points(geom):
    stack = [geom.get("coordinates")]
    while stack:
        c = stack.pop()
        if not c:
            continue
        if isinstance(c[0], (int, float)):
            yield c
        else:
            stack.extend(c)


def values(p, *keys):
    out = set()
    for k in keys:
        v = p.get(k)
        if v:
            out |= {x.strip() for x in str(v).split(";")}
    return out


def blocked(p, pre=""):
    """Fuer einen normalen Pkw-Fahrer nicht nutzbar."""
    v = values(p, pre + "access", pre + "motorcar", pre + "motor_vehicle", pre + "vehicle")
    if v & BAD and not v & OPEN:
        return True
    if p.get(pre + "restriction") in ("no_parking", "no_stopping", "loading_only", "charging_only", "no_standing"):
        return True
    if not pre and p.get("parking:condition") in ("residents", "customers", "private", "disabled", "no_parking"):
        return True
    if not pre and p.get("capacity") and p.get("capacity") == p.get("capacity:disabled"):
        return True
    if not pre and p.get("hgv") in ("designated", "only") and p.get("motorcar") == "no":
        return True
    return False


def shaky(p, pre=""):
    """Moeglicherweise nur fuer Kunden, Mitarbeiter oder zeitweise Anwohner."""
    if p.get(pre + "access:conditional") or values(p, pre + "access") & BAD:
        return True
    return bool(SHAKY_NAME.search(p.get("name", "") + " " + p.get("operator", ""))) and not pre


def tile_key(lat, lon):
    return f"{math.floor(lat * STEP)}_{math.floor(lon * STEP)}"


def in_box(lat, lon):
    return BBOX[0] <= lat <= BBOX[2] and BBOX[1] <= lon <= BBOX[3]


def feats(path):
    seen = set()
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip().lstrip("\x1e")
            if not line:
                continue
            f = json.loads(line)
            fid = f.get("id")
            if fid is not None:  # dasselbe OSM-Objekt nur einmal (Weg als Linie und Flaeche)
                if fid in seen:
                    continue
                seen.add(fid)
            yield f


def lots(path, tiles, s):
    for feat in feats(path):
        p = feat.get("properties") or {}
        if p.get("amenity") != "parking":
            continue
        s["parking"] += 1
        if blocked(p) or p.get("parking", "") in BAD_PARKING:
            continue
        fee, charge = p.get("fee"), p.get("charge")
        s["fee_yes"] += fee == "yes"
        s["fee_no"] += fee == "no"
        s["charge"] += charge is not None
        s["charge_conditional"] += "charge:conditional" in p
        s["fee_conditional"] += "fee:conditional" in p
        garage = p.get("parking") in GARAGE
        if fee is None and charge is None and "charge:conditional" not in p and not garage:
            continue  # ohne jede Preisangabe nur Parkhaeuser und Tiefgaragen (dann "Preis ?")
        pts = list(points(feat.get("geometry") or {}))
        if not pts:
            continue
        lon = sum(x[0] for x in pts) / len(pts)
        lat = sum(x[1] for x in pts) / len(pts)
        if not in_box(lat, lon):
            continue
        rec = {"a": round(lat, 5), "o": round(lon, 5)}
        for k, short in KEEP.items():
            v = p.get(k)
            if v is not None:
                rec[short] = str(v)[:160]
        if p.get("parking:disc") in ("yes", "only") or p.get("authentication:disc") in ("yes", "only"):
            rec["d"] = 1
        if shaky(p):
            rec["q"] = 1
        if (p.get("park_ride") not in (None, "no")) or PR_NAME.search(p.get("name", "")):
            rec["pr"] = 1
        tiles[tile_key(lat, lon)].append(rec)
        s["kept_lots"] += 1


SIDE_KIND = {"lane", "street_side", "on_kerb", "half_on_kerb", "shoulder", "parallel", "diagonal", "perpendicular", "marked", "yes"}
OLD_COND = {"free": "no", "ticket": "yes", "disc": "no", "fee": "yes"}


def street(path, tiles, s):
    for feat in feats(path):
        p = feat.get("properties") or {}
        pts = list(points(feat.get("geometry") or {}))
        if len(pts) < 2:
            continue
        mid = pts[len(pts) // 2]
        lon, lat = mid[0], mid[1]
        if not in_box(lat, lon):
            continue
        sides = ["both"] if any(k.startswith("parking:both") or k.startswith("parking:lane:both") for k in p) else []
        sides += [x for x in ("left", "right") if any(k.startswith(f"parking:{x}") or k.startswith(f"parking:lane:{x}") for k in p)]
        for side in sides:
            new = f"parking:{side}"
            kind = p.get(new) or p.get(f"parking:lane:{side}")
            if not kind or kind in ("no", "separate", "no_parking", "no_stopping", "fire_lane"):
                continue
            pre = new + ":"
            if blocked(p, pre):
                continue
            fee, charge, disc = p.get(pre + "fee"), p.get(pre + "charge"), p.get(pre + "authentication:disc")
            fc, ms, mc = p.get(pre + "fee:conditional"), p.get(pre + "maxstay"), p.get(pre + "maxstay:conditional")
            old = p.get(f"parking:condition:{side}")  # altes Schema
            if old in ("residents", "customers", "private", "no_parking", "no_stopping", "loading", "disabled"):
                continue
            if fee is None and old in OLD_COND:
                fee = OLD_COND[old]
            if old == "disc":
                disc = "yes"
            ms = ms or p.get(f"parking:condition:{side}:maxstay")
            if fee is None and charge is None and not disc and not ms and not fc:
                continue  # ohne Gebuehren-/Zeitangabe kein Mehrwert
            rec = {"a": round(lat, 5), "o": round(lon, 5), "k": "street_side" if kind not in ("lane", "on_kerb", "half_on_kerb") else kind}
            for short, v in (("f", fee), ("fc", fc), ("c", charge), ("cc", p.get(pre + "charge:conditional")), ("m", ms), ("mc", mc), ("s", p.get("name"))):
                if v is not None:
                    rec[short] = str(v)[:160]
            if disc in ("yes", "only"):
                rec["d"] = 1
            if shaky(p, pre):
                rec["q"] = 1
            tiles[tile_key(lat, lon)].append(rec)
            s["kept_street_sides"] += 1


def write(out, tiles, s):
    os.makedirs(os.path.join(out, "tiles"), exist_ok=True)
    big = 0
    dump = lambda rs: json.dumps(rs, ensure_ascii=False, separators=(",", ":"))
    # Jede Kachel in Deutschland bekommt eine Datei, auch leere: so gibt es nie ein 404
    for i in range(math.floor(BBOX[0] * STEP), math.floor(BBOX[2] * STEP) + 1):
        for j in range(math.floor(BBOX[1] * STEP), math.floor(BBOX[3] * STEP) + 1):
            key = f"{i}_{j}"
            recs = tiles.get(key, [])
            data = dump(recs)
            if len(data.encode()) > MAX_BYTES:  # sehr dichte Kachel: Namen kuerzen, dann nur Eintraege mit Preiswissen, zuletzt kuerzen
                big += 1
                for r in recs:
                    if "n" in r:
                        r["n"] = r["n"][:40]
                    r.pop("s", None)
                data = dump(recs)
                if len(data.encode()) > MAX_BYTES:
                    recs = [r for r in recs if "c" in r or "fc" in r or r.get("f") == "no"]
                    data = dump(recs)
                while len(data.encode()) > MAX_BYTES and recs:
                    recs = recs[: len(recs) * 9 // 10]
                    data = dump(recs)
            with open(os.path.join(out, "tiles", key + ".json"), "w", encoding="utf-8") as fh:
                fh.write(data)
    stats = dict(s)
    stats["tiles_with_data"] = len(tiles)
    stats["tiles_trimmed"] = big
    stats["built"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
    stats["source"] = "OpenStreetMap via Geofabrik, (c) OpenStreetMap-Mitwirkende, ODbL"
    stats["tile_step_deg"] = 1 / STEP
    with open(os.path.join(out, "stats.json"), "w", encoding="utf-8") as fh:
        json.dump(stats, fh, ensure_ascii=False, indent=1)
    print(json.dumps(stats, ensure_ascii=False))


def main(argv):
    tiles, s = defaultdict(list), defaultdict(int)
    lots(argv[1], tiles, s)
    if len(argv) > 3 and os.path.exists(argv[3]):
        street(argv[3], tiles, s)
    write(argv[2], tiles, s)


if __name__ == "__main__":
    main(sys.argv)
