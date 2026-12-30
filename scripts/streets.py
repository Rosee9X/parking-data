"""Zuordnung kommunaler Straßenpreise und Zählung für einen festen Vergleichszeitpunkt."""
import random
import re
from collections import Counter
from functools import lru_cache

from pyproj import Transformer
from shapely import Point, STRtree

from . import hours
from .common import STREET, classify

METER_RADIUS = 80
UTM = Transformer.from_crs(4326, 25832, always_xy=True)
# Der Rahmen beschränkt die Suche. Für einen Preis sind die Automaten selbst maßgeblich.
BOUNDS = {"koeln": (50.79, 6.72, 51.09, 7.24), "muenchen": (48.05, 11.39, 48.25, 11.77),
          "duesseldorf": (51.10, 6.60, 51.36, 6.95), "freiburg": (47.92, 7.71, 48.09, 7.97)}
NO_STREET = re.compile(r"parkhaus|tiefgarage|garage|parkdeck|park.?and.?ride|p\s*[+&]\s*r", re.I)


def public_street(row):
    return (row["src"] == "osm" and row.get("k") in STREET and not row.get("pr")
            and not row.get("nur_details") and row.get("layer") != "u" and not row.get("q") and not row.get("fq")
            and row.get("preisstatus") != "Konflikt" and not row.get("d")
            and not NO_STREET.search(row.get("n", "") + " " + row.get("tags", {}).get("operator", "")))


def _nearby(meters):
    """Alle Automaten zählen mit, auch wenn zu einem davon kein Preis vorliegt."""
    geometry = [Point(*UTM.transform(row["o"], row["a"])) for row in meters]
    index = STRtree(geometry)

    def nearby(row):
        pos = Point(*UTM.transform(row["o"], row["a"]))
        return sorted((meters[i] for i in index.query(pos, predicate="dwithin", distance=METER_RADIUS)),
                      key=lambda meter: meter["id"])

    return nearby


def _match(row, meters):
    if not meters or any(not m.get("c") or not m.get("fc") or m.get("q") or m.get("nur_details") for m in meters):
        return "offen"
    if len({(m["c"], m.get("e"), m["fc"], m.get("mc"), m.get("zone")) for m in meters}) != 1:
        return "widerspruechlich"
    first = meters[0]
    if row.get("fc") and row["fc"] not in (first["fc"], first["fc"][:-1] + "; PH off)"):
        return "widerspruechlich"
    if row.get("m") or (row.get("mc") and row["mc"] != first.get("mc")):
        return "widerspruechlich"
    return "zugeordnet"


def _transfer(row, meters):
    first = meters[0]
    row.pop("f", None)
    row.update(c=first["c"], fc=row.get("fc", first["fc"]), preisquelle=first["preisquelle"],
               preisstand=first["preisstand"], quellenabruf=first["quellenabruf"], lizenz=first["lizenz"],
               tarifautomaten=[m["id"] for m in meters], tarifradius_m=METER_RADIUS)
    for field in ("e", "gebuehrenordnung", "satzungsstand", "satzungsbeleg", "zone", "mindestbetrag_cent", "ticketdauer_min"):
        if field in first:
            row[field] = first[field]
    if "mc" in first:
        row["mc"] = first["mc"].replace(first["fc"][7:-1], row["fc"][7:-1])
    classify(row)


def apply_meters(records, city, stats):
    """Nur bestehende öffentliche OSM-Straßenplätze mit belegter Gebührenpflicht ergänzen."""
    south, west, north, east = BOUNDS[city]
    meters = [row for row in records if row["src"] == city]
    nearby = _nearby(meters)
    counts = Counter(zugeordnet=0, offen=0, widerspruechlich=0)
    assigned = []
    for row in records:
        if not (south < row["a"] < north and west < row["o"] < east):
            continue
        if not public_street(row) or any(k in row for k in ("c", "cc", "t", "profil")):
            continue
        if row.get("f") != "yes" and not row.get("fc", "").startswith("yes @ ("):
            continue
        matches = nearby(row)
        status = _match(row, matches)
        counts[status] += 1
        if status == "zugeordnet":
            _transfer(row, matches)
            assigned.append(row)
    sample = random.Random(20261230).sample(assigned, min(10, len(assigned)))
    for row in sample:
        matches = nearby(row)
        if ([m["id"] for m in matches] != row["tarifautomaten"]
                or any(m.get("c") != row["c"] or m.get("e") != row.get("e") for m in matches)):
            raise ValueError(f"{city}: widersprüchliche Stichprobe {row['id']}")
    stats.setdefault("strassenpreise", {})[city] = {
        **counts, "automaten": len(meters), "automaten_mit_preis": sum("c" in row and not row.get("nur_details") for row in meters),
        "automaten_gesperrt": sum(bool(row.get("nur_details")) for row in meters),
        "stichprobe": [row["id"] for row in sample]}


@lru_cache(maxsize=2048)
def _tuesday(condition):
    """Dienstag 11–12 Uhr ohne Feiertag. Unlesbare Bedingungen separat zählen."""
    # Häufige OSM-Schreibweisen für das Münchner freie Nacht- und Wochenendfenster.
    if re.fullmatch(r"no @ \(?(?:18|23):00-(?:09|33):00[,;]\s*Su[,;]\s*PH\)?", condition):
        return True
    match = re.fullmatch(r"(yes|no) @ \(([^()]+)\)", condition)
    if not match:
        return None
    periods = []
    try:
        for part in match[2].split(";"):
            part = part.strip()
            if part in ("PH", "PH off"):
                continue
            if re.fullmatch(r"(?:Mo|Tu|We|Th|Fr|Sa|Su)(?:-(?:Mo|Tu|We|Th|Fr|Sa|Su))? \d\d:\d\d-\d\d:\d\d", part):
                days, times = part.split()
                start, end = times.split("-")
                if end < start:
                    part = days + " " + start + "-24:00"
                    # Der nächtliche Überhang endet vor 11 Uhr oder ist für den Vergleich mehrdeutig.
                    if end > "11:00":
                        return None
            periods.extend(hours._week_intervals(part))
    except ValueError:
        return None
    if not periods:
        return None
    begin, end = 1440 + 11 * 60, 1440 + 12 * 60
    if any(a <= begin and b >= end for a, b in periods):
        return match[1] == "yes"
    if any(a < end and b > begin for a, b in periods):
        return None
    return match[1] == "no"


def coverage(records):
    """Zählt Widgetsätze, keine Stellplätze. Nur belegte Gebührenpflicht, keine Schätzung bei unklarer Nutzung."""
    counts = Counter(mit_preis=0, ohne_preis=0, bedingung_offen=0, zugang_offen=0)
    for row in records:
        if row.get("nur_details") or row.get("layer") == "u" or row.get("f") == "no":
            continue
        if not (row.get("f") == "yes" or any(k in row for k in ("fc", "c", "t", "cc"))):
            continue
        if row.get("q") or row.get("fq"):
            counts["zugang_offen"] += 1
            continue
        if row.get("fc"):
            value = _tuesday(row["fc"])
            if value is None:
                counts["bedingung_offen"] += 1
                continue
            if not value or (row["fc"].startswith("no @") and row.get("f") != "yes"):
                continue
        counts["mit_preis" if row.get("c") or row.get("t") else "ohne_preis"] += 1
    return dict(counts)
