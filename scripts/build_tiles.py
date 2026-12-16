#!/usr/bin/env python3
"""Baut aus einem OSM-Export (GeoJSON-Sequenz von osmium) kleine Kacheln mit Parkplaetzen fuer das Widget.

Eingabe: parking.geojsonseq (nur amenity=parking, von osmium tags-filter + export)
Ausgabe: out/tiles/<lat20>_<lon20>.json  (Kachel = 0,05 Grad, Schluessel = floor(Grad * 20))
         out/stats.json                  (Abdeckung: wie viele Parkplaetze haben Gebuehr/Tarif)

Aufgenommen werden nur oeffentliche Parkplaetze mit Gebuehrenangabe (fee) oder Tarif (charge),
denn nur sie sagen etwas ueber den Preis. Daten: (c) OpenStreetMap-Mitwirkende, ODbL.
"""
import json
import math
import os
import sys
from collections import defaultdict
from datetime import datetime, timezone

STEP = 20  # Kacheln je Grad (0,05 Grad)
BBOX = (47.2, 5.8, 55.1, 15.1)  # Deutschland: lat_min, lon_min, lat_max, lon_max
MAX_BYTES = 450_000  # unter der 512-KB-Grenze des Widgets
BAD_ACCESS = {"private", "no", "customers", "delivery", "permit", "residents", "employees", "staff",
              "students", "members", "agricultural", "forestry", "military", "emergency"}
BAD_PARKING = {"garage_boxes", "carports", "garages"}
KEEP = {"name": "n", "parking": "k", "fee": "f", "fee:conditional": "fc", "charge": "c", "charge:conditional": "cc",
        "opening_hours": "h", "maxstay": "m", "parking:disc": "d", "addr:street": "s"}


def points(geom):
    """Alle Koordinaten einer GeoJSON-Geometrie."""
    stack = [geom.get("coordinates")]
    while stack:
        c = stack.pop()
        if not c:
            continue
        if isinstance(c[0], (int, float)):
            yield c
        else:
            stack.extend(c)


def tile_key(lat, lon):
    return f"{math.floor(lat * STEP)}_{math.floor(lon * STEP)}"


def main(src, out):
    tiles = defaultdict(list)
    s = defaultdict(int)
    with open(src, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip().lstrip("\x1e")
            if not line:
                continue
            feat = json.loads(line)
            p = feat.get("properties") or {}
            if p.get("amenity") != "parking":
                continue
            s["parking"] += 1
            if p.get("access", "") in BAD_ACCESS or p.get("parking", "") in BAD_PARKING:
                continue
            fee, charge = p.get("fee"), p.get("charge")
            s["fee_yes"] += fee == "yes"
            s["fee_no"] += fee == "no"
            s["charge"] += charge is not None
            s["charge_conditional"] += "charge:conditional" in p
            s["fee_conditional"] += "fee:conditional" in p
            if fee is None and charge is None and "charge:conditional" not in p:
                continue
            pts = list(points(feat.get("geometry") or {}))
            if not pts:
                continue
            lon = sum(x[0] for x in pts) / len(pts)
            lat = sum(x[1] for x in pts) / len(pts)
            if not (BBOX[0] <= lat <= BBOX[2] and BBOX[1] <= lon <= BBOX[3]):
                continue
            rec = {"a": round(lat, 5), "o": round(lon, 5)}
            for k, short in KEEP.items():
                v = p.get(k)
                if v is not None:
                    rec[short] = str(v)[:160]
            tiles[tile_key(lat, lon)].append(rec)
            s["kept"] += 1

    os.makedirs(os.path.join(out, "tiles"), exist_ok=True)
    big = 0
    # Jede Kachel in Deutschland bekommt eine Datei, auch leere: so gibt es nie ein 404
    for i in range(math.floor(BBOX[0] * STEP), math.floor(BBOX[2] * STEP) + 1):
        for j in range(math.floor(BBOX[1] * STEP), math.floor(BBOX[3] * STEP) + 1):
            key = f"{i}_{j}"
            recs = tiles.get(key, [])
            data = json.dumps(recs, ensure_ascii=False, separators=(",", ":"))
            if len(data.encode()) > MAX_BYTES:  # sehr dichte Kachel: Namen kuerzen, dann nur Eintraege mit Preiswissen, zuletzt kuerzen
                big += 1
                dump = lambda rs: json.dumps(rs, ensure_ascii=False, separators=(",", ":"))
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


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
