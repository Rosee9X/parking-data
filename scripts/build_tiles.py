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
NOT_CAR_NAME = re.compile(r"^bus\b|busparkplatz|reisebus|\bbusse\b|behinderten|rollstuhl|wohnmobil|lkw|e-auto|elektro|ladestation", re.I)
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
    if not pre and p.get("capacity") and p.get("capacity") in (p.get("capacity:disabled"), p.get("capacity:charging")):
        return True
    if not pre and p.get("hgv") in ("designated", "only") and p.get("motorcar") == "no":
        return True
    if not pre and (p.get("bus") in ("designated", "only") or p.get("coach") in ("designated", "only") or p.get("access:disabled") == "designated"
                    or NOT_CAR_NAME.search(p.get("name", ""))):
        return True  # Bus-, Reisebus- und Behindertenparkplaetze
    return False


def shaky(p, pre=""):
    """Moeglicherweise nur fuer Kunden, Mitarbeiter oder zeitweise Anwohner."""
    if p.get(pre + "access:conditional") or values(p, pre + "access") & BAD:
        return True
    return bool(SHAKY_NAME.search(p.get("name", "") + " " + p.get("operator", ""))) and not pre


UNTAGGED = defaultdict(list)


def mobidata(tiles, s):
    """MobiData BW (alle Pkw-Parkobjekte, vorbereitet in scripts/mobidata.py)"""
    sites, sources = os.environ.get("MB_SITES"), os.environ.get("MB_SOURCES")
    if not sites or not os.path.exists(sites) or not sources or not os.path.exists(sources):
        raise RuntimeError("keine Datei")
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import mobidata as mbmod
    recs, st = mbmod.load(sites, sources)
    for k, v in st.items():
        s[k] = v
    for r in recs:
        if in_box(r["a"], r["o"]):
            tiles[tile_key(r["a"], r["o"])].append(r)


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
        untagged = fee is None and charge is None and "charge:conditional" not in p and not garage
        pts = list(points(feat.get("geometry") or {}))
        if not pts:
            continue
        lon = sum(x[0] for x in pts) / len(pts)
        lat = sum(x[1] for x in pts) / len(pts)
        if not in_box(lat, lon):
            continue
        if untagged:  # ohne jede Preisangabe: eigene Kacheln (u/), das Widget holt sie nur in Gegenden mit wenig Daten (kleine Orte)
            if p.get("access") in ("customers",) or shaky(p):
                continue
            rec = {"a": round(lat, 5), "o": round(lon, 5)}
            if p.get("name"):
                rec["n"] = str(p["name"])[:40]
            if p.get("parking") in ("surface", "street_side", "lane"):
                rec["k"] = p["parking"]
            if (p.get("park_ride") not in (None, "no")) or PR_NAME.search(p.get("name", "")):
                rec["pr"] = 1
            if p.get("opening_hours"):
                rec["h"] = str(p["opening_hours"])[:80]
            UNTAGGED[tile_key(lat, lon)].append(rec)
            s["untagged_lots"] += 1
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
            ti, dflt = p.get(f"parking:condition:{side}:time_interval"), p.get(f"parking:condition:{side}:default")
            if fee is None and old in OLD_COND:
                if ti:  # altes Schema: Regel gilt nur zu dieser Zeit, sonst die Standardregel
                    fee = OLD_COND.get(dflt) if dflt in OLD_COND else None
                    fc = fc or f"{OLD_COND[old]} @ ({ti})"
                    if fee is None and OLD_COND[old] == "no":
                        fee = None  # ausserhalb der Zeit unbekannt
                else:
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


# ---------- Offene Preisquellen der Staedte (Fehler werden nur gemeldet, der Lauf geht weiter) ----------
import urllib.request

HH_URL = ("https://geodienste.hamburg.de/wfs_parkhaeuser?service=WFS&version=1.1.0&request=GetFeature"
          "&typeName=de.hh.up:parkhaeuser&outputFormat=application/geo%2Bjson&srsName=EPSG:4326")
BE_URL = ("https://gdi.berlin.de/services/wfs/parkraumbewirtschaftung?service=WFS&version=2.0.0&request=GetFeature"
          "&typeNames=parkraumbewirtschaftung:parkzonen&outputFormat=application/json&srsName=EPSG:4326")
STREET = {"lane", "street_side", "on_kerb", "half_on_kerb"}


def fetch(url, timeout=90, tries=4):
    """Mit Wiederholung: Staedte-Server antworten morgens oft mit 502 oder Zeitueberschreitung."""
    import time
    req = urllib.request.Request(url, headers={"User-Agent": "parking-data (github.com/Rosee9X/parking-data)"})
    for n in range(tries):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except Exception:
            if n == tries - 1:
                raise
            time.sleep(30 * (n + 1))


def fetch_json(url):
    return json.loads(fetch(url))


def lonlat(c):
    """WFS liefert EPSG:4326 je nach Version als lat,lon: in Deutschland ist lat > 40, lon < 20."""
    return (c[1], c[0]) if c[0] > 40 else (c[0], c[1])


def euro(s):
    return float(s.replace(".", "").replace(",", ".")) if "," in s else float(s)


def near_dist(a, b, c, d):
    return math.hypot((c - a) * 111320, (d - b) * 111320 * math.cos(math.radians(a)))


def hamburg(tiles, s):
    """Parkhaeuser Hamburg (FHH, BVM, dl-de/by-2.0): Freitext 'preise' -> charge / charge:conditional."""
    data = fetch_json(HH_URL)
    for f in data.get("features", []):
        p, g = f.get("properties") or {}, f.get("geometry") or {}
        pts = list(points(g))
        if not pts:
            continue
        lon, lat = lonlat(pts[0])
        txt = str(p.get("preise") or "")
        hour = re.search(r"(?:pro|je)\s*(?:angefangene\s*)?Stunde\s*:?\s*(\d+(?:,\d{1,2})?)\s*€", txt, re.I)
        day = re.search(r"(?:Tagesmaximum|Tageshöchstsatz|Tageshoechstsatz|max\.?\s*pro\s*Tag)\s*:?\s*(\d+(?:,\d{1,2})?)\s*€", txt, re.I)
        night = re.search(r"Nacht\w*\s*\((\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})[^)]*\)\s*:?\s*(?:pro|je)\s*Stunde\s*:?\s*(\d+(?:,\d{1,2})?)\s*€", txt, re.I)
        if not hour and not day:
            continue
        charge = "; ".join(x for x in (f"{euro(hour.group(1)):.2f} EUR/hour" if hour else "", f"{euro(day.group(1)):.2f} EUR/day" if day else "") if x)
        rec = {"a": round(lat, 5), "o": round(lon, 5), "n": str(p.get("name") or p.get("bezeichnung") or "Parkhaus")[:60], "k": "multi-storey", "f": "yes", "c": charge}
        if night and hour:
            rec["cc"] = f"{euro(night.group(5)):.2f} EUR/hour @ ({int(night.group(1)):02d}:{night.group(2)}-{int(night.group(3)):02d}:{night.group(4)})"
        key, hit = tile_key(lat, lon), None
        for r in tiles[key]:  # vorhandenen OSM-Eintrag ergaenzen statt doppeln
            if r.get("k") not in STREET and "c" not in r and near_dist(lat, lon, r["a"], r["o"]) < 60:
                hit = r
                break
        if hit:
            hit.update({k: v for k, v in rec.items() if k not in ("a", "o", "n") or k not in hit})
        else:
            tiles[key].append(rec)
        s["hamburg_garages"] += 1


def in_ring(x, y, ring):
    inside, j = False, len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i]
        xj, yj = ring[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi + 1e-15) + xi:
            inside = not inside
        j = i
    return inside


def berlin(tiles, s):
    """Parkzonen Berlin (dl-de/zero-2.0): Gebuehr je Stunde und Zeiten auf OSM-Strassenrand in der Zone uebertragen."""
    data = fetch_json(BE_URL)
    zones = []
    for f in data.get("features", []):
        p, g = f.get("properties") or {}, f.get("geometry") or {}
        fee = re.search(r"(\d+(?:,\d{1,2})?)", str(p.get("gebuehr") or ""))
        times = str(p.get("zeiten") or "").replace("Uhr", "").strip(" ,;")
        if not fee or not re.search(r"\d", times):
            continue
        polys = g.get("coordinates") or []
        polys = [polys] if g.get("type") == "Polygon" else polys
        rings = [[lonlat(c) for c in poly[0]] for poly in polys if poly]
        if not rings:
            continue
        box = (min(c[1] for r in rings for c in r), min(c[0] for r in rings for c in r), max(c[1] for r in rings for c in r), max(c[0] for r in rings for c in r))
        stay = re.search(r"(\d+)\s*(?:Std|Stunden?|h)\b", str(p.get("bemerkung") or ""), re.I)
        zones.append((box, rings, f"{euro(fee.group(1)):.2f} EUR/hour", times, f"{stay.group(1)} hours" if stay else None))
    for key in [k for k in tiles if 1044 <= int(k.split("_")[0]) <= 1055 and 260 <= int(k.split("_")[1]) <= 277]:
        for r in tiles[key]:
            if r.get("k") not in STREET or "c" in r:
                continue
            for box, rings, charge, times, stay in zones:
                if box[0] <= r["a"] <= box[2] and box[1] <= r["o"] <= box[3] and any(in_ring(r["o"], r["a"], ring) for ring in rings):
                    r["c"], r["f"], r["fc"] = charge, "no", f"yes @ ({times})"
                    if stay and "m" not in r:
                        r["mc"] = f"{stay} @ ({times})"
                    s["berlin_zone_sides"] += 1
                    break
    s["berlin_zones"] = len(zones)


def koeln(tiles, s):
    """Koeln: alle Parkscheinautomaten mit Gebuehr, Gebuehrenzeit und Hoechstparkdauer (Offene Daten Koeln, dl-de/zero-2.0).
    Der Dateiname aendert sich monatlich: die neueste CSV wird auf der Datensatzseite gesucht."""
    import csv
    import io
    from pyproj import Transformer
    page = fetch("https://offenedaten-koeln.de/dataset/parkscheinautomaten-koeln", 60).decode("utf-8", "replace")
    urls = sorted(set(re.findall(r'https://[^"\']*parkscheinautomat[^"\']*\.csv', page)))
    if not urls:
        raise RuntimeError("keine CSV gefunden")
    raw = fetch(urls[-1], 120).decode("utf-8-sig", "replace")
    tr = Transformer.from_crs("EPSG:25832", "EPSG:4326", always_xy=True)
    meters = []
    for row in csv.DictReader(io.StringIO(raw)):
        try:
            lon, lat = tr.transform(float(row["epsg_25832_x"]), float(row["epsg_25832_y"]))
            amt = float(re.search(r"\d+(?:[.,]\d+)?", row["gebuehr"]).group().replace(",", "."))
            unit = int(re.match(r"\d+", row["zeiteinheit"]).group())
        except (ValueError, KeyError, AttributeError, TypeError):
            continue
        spec = re.sub(r"\s*-\s*", "-", row.get("gebuehrenzeiten", "")).replace(" + ", "; ").replace("Mo-So", "Mo-Su").replace("So ", "Su ")
        if not re.fullmatch(r"(?:(?:Mo|Tu|We|Th|Fr|Sa|Su)(?:-(?:Mo|Tu|We|Th|Fr|Sa|Su))? \d\d:\d\d-\d\d:\d\d(?:; )?)+", spec):
            continue
        rec = {"a": round(lat, 5), "o": round(lon, 5), "k": "street_side", "f": "no", "fc": f"yes @ ({spec})",
               "c": f"{amt:.2f} EUR/{unit} minutes", "so": "Köln",
               "n": "Straßenrand " + re.sub(r"\s*(ggü\.?|gegenüber|vor|neben|hinter)?\s*\d.*$", "", row.get("aufstellort", "")).strip()}
        if row.get("hoehstparkdauer", "").isdigit():
            rec["mc"] = f"{int(row['hoehstparkdauer']) * 60} minutes @ ({spec})"
        meters.append(rec)
    grid = defaultdict(list)
    for m in meters:
        grid[(round(m["a"] * 700), round(m["o"] * 450))].append(m)
    used = set()
    for recs in tiles.values():  # OSM-Strassenabschnitte mit Gebuehr ohne Preis bekommen den Preis des naechsten Automaten (bis 80 m)
        for r in recs:
            if r.get("k") not in STREET or "c" in r or not (r.get("f") == "yes" or r.get("fc")):
                continue
            best, bd = None, 6400
            ky, kx = round(r["a"] * 700), round(r["o"] * 450)
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    for m in grid.get((ky + dy, kx + dx), []):
                        d = ((m["a"] - r["a"]) * 111320) ** 2 + ((m["o"] - r["o"]) * 70000) ** 2
                        if d < bd:
                            best, bd = m, d
            if best:
                for k in ("f", "fc", "c", "mc", "so"):
                    if k in best:
                        r[k] = best[k]
                used.add(id(best))
                s["koeln_osm_priced"] += 1
    for m in meters:
        if id(m) not in used:
            tiles[tile_key(m["a"], m["o"])].append(m)
            s["koeln_meters"] += 1


# Kachelbereiche (i_min, i_max, j_min, j_max) der Stadtquellen und die Zahl, an der man sie in stats.json erkennt
AREAS = {"hamburg": (1067, 1075, 193, 207), "berlin": (1044, 1055, 260, 277), "koeln": (1016, 1022, 135, 143)}
COUNTS = {"mobidata": ("mb_kept", "mb_records"), "hamburg": ("hamburg_garages",), "berlin": ("berlin_zone_sides", "berlin_zones"),
          "koeln": ("koeln_osm_priced", "koeln_meters")}
MAX_AGE_DAYS = 21


def keep_last(name, tiles, s):
    """Quelle ausgefallen: ihren letzten guten Stand aus dem vorigen Lauf (PREV_DIR) uebernehmen, hoechstens MAX_AGE_DAYS alt.
    MobiData-Saetze sind am Schluessel mb erkennbar; bei den Staedten wird der ganze Kachelbereich uebernommen."""
    prev = os.environ.get("PREV_DIR", "")
    try:
        with open(os.path.join(prev, "stats.json"), encoding="utf-8") as fh:
            old = json.load(fh)
    except (OSError, ValueError):
        return False
    stand = old.get(name + "_stand") or str(old.get("built", ""))[:10]
    if not old.get(COUNTS[name][0]) or not stand:
        return False
    if (datetime.now(timezone.utc).date() - datetime.strptime(stand, "%Y-%m-%d").date()).days > MAX_AGE_DAYS:
        return False
    if name == "mobidata":
        for recs in tiles.values():
            recs[:] = [r for r in recs if "mb" not in r]
    n = 0
    for fn in os.listdir(os.path.join(prev, "tiles")):
        key = fn[:-5]
        i, j = map(int, key.split("_"))
        if name != "mobidata":
            a = AREAS[name]
            if not (a[0] <= i <= a[1] and a[2] <= j <= a[3]):
                continue
        with open(os.path.join(prev, "tiles", fn), encoding="utf-8") as fh:
            recs = json.load(fh)
        if name == "mobidata":
            tiles[key].extend(r for r in recs if "mb" in r)
        else:
            tiles[key] = recs
        n += 1
    if not n:
        return False
    for k in COUNTS[name]:
        if k in old:
            s[k] = old[k]
    s[name + "_stand"] = stand
    print(f"{name}: Stand vom {stand} uebernommen", file=sys.stderr)
    return True


def extras(tiles, s):
    for name, fn in (("mobidata", mobidata), ("hamburg", hamburg), ("berlin", berlin), ("koeln", koeln)):
        try:
            fn(tiles, s)
        except Exception as e:  # Quelle nicht erreichbar oder Format geaendert: OSM-Daten gelten weiter
            s[name + "_error"] = str(e)[:200]
            print(f"WARN {name}: {e}", file=sys.stderr)
            keep_last(name, tiles, s)


# Stadttarife am Strassenrand (aus der jeweiligen Gebuehrensatzung, Quellen in der README). Gilt nur fuer Strassenabschnitte,
# die schon als gebuehrenpflichtig bekannt sind, aber keinen Preis haben. Die Zone ist nur grob als Rechteck bekannt: Preis "≈".
# Rechtecke nur im Kern der Stadt, damit Nachbarorte (Waiblingen, Esslingen, Fellbach, Ludwigshafen, Viernheim) nicht hineinfallen.
# Felder: box (lat_min, lon_min, lat_max, lon_max), c (OSM charge) oder t (Tariftext), fc (Gebuehrenzeit, nur wenn keine bekannt), mc
def _bb_first():
    return "1,00" if datetime.now(timezone.utc).date().isoformat() >= "2027-01-01" else "0,50"


def city_zones():
    first = _bb_first()
    new_year = datetime.now(timezone.utc).date().isoformat() >= "2027-01-01"
    return [
        # Stuttgart, Parkgebuehrensatzung ab 01.10.2026: Zone City 6,40 EUR/h, 8-22 Uhr, max. 1 Std.; uebrige Gebiete 1,50 EUR/h
        # "In der Gebuehrenzone Stuttgart-City gilt: Alle Parkplaetze sind von 8 bis 22 Uhr kostenpflichtig" (Stadt Stuttgart): auch OSM fee=no am Strassenrand
        {"name": "Stuttgart City", "box": (48.7710, 9.1700, 48.7860, 9.1870), "c": "6.40 EUR/hour", "fc": "Mo-Su 08:00-22:00", "mc": "60 minutes @ (Mo-Su 08:00-22:00)", "all": True},
        {"name": "Stuttgart", "box": (48.7250, 9.1100, 48.8400, 9.2550), "c": "1.50 EUR/hour"},
        # Mannheim, Satzung ueber Parkgebuehren ab 01.02.2026: Zone 1 (Quadrate/Ring) 1,00 EUR je 15 Min, Mo-Sa 9-20; Zone 2 0,50 EUR je 15 Min,
        # Mo-Fr 9-18, Sa 9-14, Tagessatz 8 EUR
        {"name": "Mannheim Zone 1", "box": (49.4815, 8.4560, 49.4950, 8.4780), "c": "1.00 EUR/15 minutes", "fc": "Mo-Sa 09:00-20:00"},
        {"name": "Mannheim Zone 2", "box": (49.4100, 8.4550, 49.5300, 8.5700), "c": "0.50 EUR/15 minutes; 8 EUR/day", "fc": "Mo-Fr 09:00-18:00; Sa 09:00-14:00"},
        # Boeblingen, Satzung ab 01.05.2025 (Zonen 1/2 Innenstadt): erste 30 Min 0,50 EUR (ab 2027: 1,00 EUR), dann 0,50 EUR je 15 Min,
        # Mo-Sa 8-22, 8-18 Uhr max. 60 bzw. 90 Min
        # Weitere Staedte: Satzung/Stadtseite (Quellen in der README); Rechteck = grober Kern der bezahlten Zone
        {"name": "Karlsruhe Zone 1", "box": (49.0040, 8.3850, 49.0150, 8.4150), "c": "1.50 EUR/15 minutes"},
        {"name": "Freiburg Innenstadt", "box": (47.9900, 7.8440, 48.0010, 7.8610), "c": "4.20 EUR/hour"},
        {"name": "Tübingen Zone 1", "box": (48.5170, 9.0480, 48.5240, 9.0620), "c": "0.15 EUR/3 minutes", "fc": "Mo-Su 08:00-20:00"},
        {"name": "Ulm", "box": (48.3940, 9.9830, 48.4030, 10.0000), "c": "2.50 EUR/hour", "fc": "Mo-Sa 09:00-22:00", "mc": "120 minutes @ (Mo-Sa 09:00-22:00)"},
        {"name": "Ludwigsburg Zone 1", "box": (48.8915, 9.1880, 48.8975, 9.1970), "c": "3.00 EUR/hour", "fc": "Mo-Fr 08:00-19:00"},
        {"name": "Konstanz Altstadt", "box": (47.6560, 9.1700, 47.6650, 9.1800), "c": "3.00 EUR/hour"},
        {"name": "Ravensburg Zone I", "box": (47.7780, 9.6060, 47.7860, 9.6180), "c": "1.50 EUR/30 minutes"},
        {"name": "Aalen", "box": (48.8340, 10.0880, 48.8410, 10.1000), "c": "0.50 EUR/20 minutes", "mc": "120 minutes"},
        {"name": "Pforzheim Innenstadt", "box": (48.8890, 8.6980, 48.8960, 8.7120), "c": "2.00 EUR/hour"},
        {"name": "Heilbronn Zone I", "box": (49.1370, 9.2120, 49.1470, 9.2260), **({"c": "1.00 EUR/20 minutes", "fc": "Mo-Su 08:00-18:00", "mc": "60 minutes @ (Mo-Su 08:00-18:00)"}
                                                                                  if new_year else {"c": "1.50 EUR/hour"})},
        {"name": "München Altstadt", "box": (48.1320, 11.5630, 48.1460, 11.5860), "c": "0.50 EUR/12 minutes"},
        {"name": "München", "box": (48.0800, 11.4600, 48.2000, 11.6600), "c": "0.10 EUR/3 minutes"},
        {"name": "Köln Innenstadt", "box": (50.9250, 6.9300, 50.9500, 6.9850), "c": "4.00 EUR/hour", "e": "ab"},
        {"name": "Düsseldorf 1a", "box": (51.2150, 6.7700, 51.2350, 6.7950), "c": "0.90 EUR/12 minutes"},
        {"name": "Dortmund City", "box": (51.5080, 7.4560, 51.5200, 7.4760), "c": "2.50 EUR/hour", "fc": "Mo-Su 07:00-22:00", "mc": "60 minutes @ (Mo-Su 07:00-22:00)"},
        {"name": "Hannover Zone 1", "box": (52.3670, 9.7270, 52.3810, 9.7480), "c": "1.30 EUR/30 minutes", "fc": "Mo-Sa 09:00-20:00", "mc": "150 minutes @ (Mo-Sa 09:00-20:00)"},
        {"name": "Nürnberg Altstadt", "box": (49.4450, 11.0650, 49.4600, 11.0870), "c": "1.25 EUR/30 minutes", "e": "ab"},
        {"name": "Dresden Altstadt", "box": (51.0440, 13.7250, 51.0560, 13.7480), "c": "2.40 EUR/hour; 12 EUR/day", "fc": "Mo-Su 08:00-20:00"},
        {"name": "Böblingen Innenstadt", "box": (48.6800, 9.0040, 48.6915, 9.0200),
         "t": f"bis 30 Minuten: {first} € bis 45 Minuten: {money_add(first, 0.5)} € bis 60 Minuten: {money_add(first, 1.0)} € bis 75 Minuten: {money_add(first, 1.5)} € bis 90 Minuten: {money_add(first, 2.0)} €",
         "fc": "Mo-Sa 08:00-22:00", "mc": "90 minutes @ (Mo-Sa 08:00-18:00)"},
    ]


def doubtful_free(tiles, s):
    """Strassenrand "gratis" mitten zwischen bezahlten Abschnitten (mind. 2 innerhalb 60 m): als zweifelhaft markieren (fq)."""
    paid = defaultdict(list)
    for recs in tiles.values():
        for r in recs:
            if r.get("k") in STREET and (r.get("f") == "yes" or r.get("fc") or "c" in r):
                paid[(round(r["a"] * 1000), round(r["o"] * 700))].append((r["a"], r["o"]))
    for recs in tiles.values():
        for r in recs:
            if r.get("k") not in STREET or r.get("f") != "no" or r.get("fc") or "mb" in r:
                continue
            ky, kx, n = round(r["a"] * 1000), round(r["o"] * 700), 0
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    for a, o in paid.get((ky + dy, kx + dx), []):
                        if ((a - r["a"]) * 111320) ** 2 + ((o - r["o"]) * 72000) ** 2 < 3600:
                            n += 1
            if n >= 2:
                r["fq"] = 1
                s["doubtful_free"] += 1


def money_add(first, x):
    return f"{float(first.replace(',', '.')) + x:.2f}".replace(".", ",")


def city_tariffs(tiles, s):
    zones = city_zones()
    for recs in tiles.values():
        for r in recs:
            if r.get("k") not in STREET or "c" in r or "t" in r:
                continue
            for z in zones:
                a, b, c2, d = z["box"]
                if a <= r["a"] <= c2 and b <= r["o"] <= d:
                    if z.get("all") and r.get("f") == "no" and not r.get("fc"):
                        r["f"] = "yes"
                    if not (r.get("f") == "yes" or r.get("fc")):
                        break
                    if "c" in z:
                        r["c"] = z["c"]
                    else:
                        r["t"] = z["t"]
                    r["e"] = z.get("e", "≈")
                    if "fc" in z and not r.get("fc") and r.get("f") == "yes":
                        r["f"], r["fc"] = "no", f"yes @ ({z['fc']})"
                    if "mc" in z and "mc" not in r and "m" not in r:
                        r["mc"] = z["mc"]
                    s["city_tariff_" + z["name"].split()[0].lower()] += 1
                    break


def write(out, tiles, s):
    os.makedirs(os.path.join(out, "tiles"), exist_ok=True)
    os.makedirs(os.path.join(out, "u"), exist_ok=True)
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
                    recs = [r for r in recs if "c" in r or "fc" in r or "t" in r or r.get("f") == "no"]
                    data = dump(recs)
                while len(data.encode()) > MAX_BYTES and recs:
                    recs = recs[: len(recs) * 9 // 10]
                    data = dump(recs)
            with open(os.path.join(out, "tiles", key + ".json"), "w", encoding="utf-8") as fh:
                fh.write(data)
            us = UNTAGGED.get(key, [])
            udata = dump(us)
            if len(udata.encode()) > MAX_BYTES:
                s["u_trimmed"] += 1
                for r in us:
                    r.pop("n", None)
                    r.pop("h", None)
                udata = dump(us)
                while len(udata.encode()) > MAX_BYTES and us:
                    us = us[: len(us) * 9 // 10]
                    udata = dump(us)
            with open(os.path.join(out, "u", key + ".json"), "w", encoding="utf-8") as fh:
                fh.write(udata)
    stats = dict(s)
    stats["tiles_with_data"] = len(tiles)
    stats["tiles_trimmed"] = big
    stats["built"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
    stats["source"] = "OpenStreetMap via Geofabrik, (c) OpenStreetMap-Mitwirkende, ODbL; MobiData BW (NVBW), dl-de/by-2.0"
    stats["tile_step_deg"] = 1 / STEP
    with open(os.path.join(out, "stats.json"), "w", encoding="utf-8") as fh:
        json.dump(stats, fh, ensure_ascii=False, indent=1)
    print(json.dumps(stats, ensure_ascii=False))


def main(argv):
    tiles, s = defaultdict(list), defaultdict(int)
    lots(argv[1], tiles, s)
    if len(argv) > 3 and os.path.exists(argv[3]):
        street(argv[3], tiles, s)
    if os.environ.get("NO_EXTRAS") != "1":
        extras(tiles, s)
    city_tariffs(tiles, s)
    doubtful_free(tiles, s)
    write(argv[2], tiles, s)


if __name__ == "__main__":
    main(sys.argv)
