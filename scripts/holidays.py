#!/usr/bin/env python3
"""Feiertage nach Bundesland als Raster (je Kachel 0,05 Grad) fuer das Widget: out/holidays.json.

Je Zelle eine Bitmaske der Feiertage, die nur in manchen Laendern gelten:
  1 Hl. Drei Koenige (6.1.)   2 Frauentag (8.3.)       4 Fronleichnam        8 Mariae Himmelfahrt (15.8.)
  16 Weltkindertag (20.9.)    32 Reformationstag (31.10.)  64 Allerheiligen (1.11.)  128 Buss- und Bettag
Nur Feiertage, die im ganzen Land gelten (Fronleichnam in Teilen Sachsens/Thueringens, Mariae Himmelfahrt in Teilen
Bayerns und das Augsburger Friedensfest fehlen bewusst: lieber Gebuehr angezeigt als falsch "gratis").
Zellen an Landesgrenzen bekommen nur die Feiertage, die in allen beruehrten Laendern gelten.
Grenzen: Geofabrik-Polygone (download.geofabrik.de, (c) OpenStreetMap-Mitwirkende, ODbL).
"""
import json
import math
import os
import sys
import time
import urllib.request

from shapely.geometry import Point, Polygon
from shapely.ops import unary_union
from shapely.prepared import prep

STATES = {  # Geofabrik-Name: Maske
    "baden-wuerttemberg": 1 | 4 | 64, "bayern": 1 | 4 | 64, "berlin": 2, "brandenburg": 32, "bremen": 32, "hamburg": 32,
    "hessen": 4, "mecklenburg-vorpommern": 2 | 32, "niedersachsen": 32, "nordrhein-westfalen": 4 | 64,
    "rheinland-pfalz": 4 | 64, "saarland": 4 | 8 | 64, "sachsen": 32 | 128, "sachsen-anhalt": 1 | 32,
    "schleswig-holstein": 32, "thueringen": 16 | 32,
}
INNER = {"berlin": "brandenburg", "bremen": "niedersachsen"}  # Geofabrik: Brandenburg mit Berlin, Niedersachsen mit Bremen
STEP, BBOX = 20, (47.2, 5.8, 55.1, 15.1)


def poly(text):
    rings, cur, hole = [], None, False
    for line in text.splitlines()[1:]:
        line = line.strip()
        if not line:
            continue
        if line == "END":
            if cur is not None:
                if not hole:
                    rings.append(cur)
                cur = None
            continue
        if cur is None:
            hole = line.startswith("!")
            cur = []
            continue
        x, y = line.split()[:2]
        cur.append((float(x), float(y)))
    return unary_union([Polygon(r) for r in rings if len(r) >= 3])


def main(out):
    shapes = {}
    for name in STATES:
        url = f"https://download.geofabrik.de/europe/germany/{name}.poly"
        for n in range(4):
            try:
                with urllib.request.urlopen(url, timeout=60) as r:
                    shapes[name] = prep(poly(r.read().decode()))
                break
            except Exception:
                if n == 3:
                    raise
                time.sleep(30 * (n + 1))
    i0, i1 = math.floor(BBOX[0] * STEP), math.floor(BBOX[2] * STEP)
    j0, j1 = math.floor(BBOX[1] * STEP), math.floor(BBOX[3] * STEP)
    rows = []
    for i in range(i0, i1 + 1):
        row, last, n = [], None, 0
        for j in range(j0, j1 + 1):
            pts = [Point((j + dx) / STEP, (i + dy) / STEP) for dx in (0.1, 0.5, 0.9) for dy in (0.1, 0.5, 0.9)]
            hit = set()
            for name, sh in shapes.items():
                if any(sh.contains(p) for p in pts):
                    hit.add(name)
            for inner, outer in INNER.items():
                if inner in hit and all(shapes[inner].contains(p) for p in pts):
                    hit.discard(outer)
            m = 0
            if hit:
                m = 255
                for name in hit:
                    m &= STATES[name]
            if m == last:
                n += 1
            else:
                if last is not None:
                    row += [last, n]
                last, n = m, 1
        row += [last, n]
        rows.append(row)
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "holidays.json"), "w") as fh:
        json.dump({"i0": i0, "j0": j0, "step": STEP, "rows": rows}, fh, separators=(",", ":"))
    print("holidays.json", os.path.getsize(os.path.join(out, "holidays.json")), "bytes")


if __name__ == "__main__":
    main(sys.argv[1])
