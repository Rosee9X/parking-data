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
from collections import defaultdict

from shapely import box, make_valid, prepare, union_all
from shapely.geometry import Polygon

from .common import BBOX, STEP, tile_keys

STATES = {  # Geofabrik-Name: Maske
    "baden-wuerttemberg": 1 | 4 | 64, "bayern": 1 | 4 | 64, "berlin": 2, "brandenburg": 32, "bremen": 32, "hamburg": 32,
    "hessen": 4, "mecklenburg-vorpommern": 2 | 32, "niedersachsen": 32, "nordrhein-westfalen": 4 | 64,
    "rheinland-pfalz": 4 | 64, "saarland": 4 | 8 | 64, "sachsen": 32 | 128, "sachsen-anhalt": 1 | 32,
    "schleswig-holstein": 32, "thueringen": 16 | 32,
}
INNER = {"berlin": "brandenburg", "bremen": "niedersachsen"}  # Geofabrik: Brandenburg mit Berlin, Niedersachsen mit Bremen
BASE = "https://download.geofabrik.de/europe/germany/"


def poly(text):
    """Geofabrik .poly, einschließlich Innenringen. Abgeschnittene Daten ablehnen."""
    outer, holes = [], []
    ring = None
    finished = False
    for line in text.splitlines()[1:]:
        line = line.strip()
        if not line:
            continue
        if finished:
            raise ValueError("Text nach Polygonende")
        if line == "END":
            if ring is None:
                finished = True
                continue
            if len(ring) < 4 or ring[0] != ring[-1]:
                raise ValueError("Unvollständiger Ring")
            polygon = make_valid(Polygon(ring))
            if not polygon.area:
                raise ValueError("Leere Fläche")
            (holes if hole else outer).append(polygon)
            ring = None
        elif ring is None:
            hole = line.startswith("!")
            ring = []
        else:
            x, y = map(float, line.split())
            if not 4 <= x <= 16 or not 46 <= y <= 56:
                raise ValueError("Koordinate außerhalb Deutschlands")
            ring.append((x, y))
    if not finished or not outer:
        raise ValueError("Unvollständige .poly-Datei")
    return union_all(outer).difference(union_all(holes))


def raster(shapes):
    """Alle berührten Länder berücksichtigen, auch schmale Streifen und Enklaven."""
    if set(shapes) != set(STATES):
        raise ValueError("Landesgrenzen fehlen")
    shapes = dict(shapes)
    for inner, outer in INNER.items():
        shapes[outer] = shapes[outer].difference(shapes[inner])
    for shape in shapes.values():
        prepare(shape)
    rows = defaultdict(list)
    borders = []
    for i, j in tile_keys():
        cell = box(j / STEP, i / STEP, (j + 1) / STEP, (i + 1) / STEP)
        touched = [name for name, shape in shapes.items() if shape.intersects(cell)]
        mask = 255 if touched else 0
        for name in touched:
            mask &= STATES[name]
        if len(touched) != 1 or not shapes[touched[0]].covers(cell):
            borders.append(f"{i}_{j}")
        row = rows[i]
        if row and row[-2] == mask:
            row[-1] += 1
        else:
            row.extend([mask, 1])
    return {"i0": int(BBOX[0] * STEP), "j0": int(BBOX[1] * STEP), "step": STEP,
            "rows": list(rows.values()), "unsicher": borders}


def fetch_raster(fetch, *, with_bw=False):
    shapes = {name: poly(fetch(BASE + name + ".poly").decode("utf-8")) for name in STATES}
    grid = raster(shapes)
    if with_bw:
        from shapely.geometry import mapping
        return grid, mapping(shapes["baden-wuerttemberg"])
    return grid
