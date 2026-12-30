"""Gemeinsames Format für die Quelladapter und Kacheln."""
import json
import math
import re
from datetime import datetime, timezone

STEP = 20
BBOX = (47.2, 5.8, 55.1, 15.1)
MAX_BYTES = 450_000
STREET = {"lane", "street_side", "on_kerb", "half_on_kerb"}
PRICE = ("f", "fc", "c", "cc", "t", "e")
LEGACY = frozenset("a o n k f fc c cc h m mc d s q pr mb i ty t cap rt fq so e".split())


def tile_keys():
    south, west, north, east = BBOX
    for i in range(math.floor(south * STEP), math.floor(north * STEP) + 1):
        for j in range(math.floor(west * STEP), math.floor(east * STEP) + 1):
            yield i, j


def tile_key(lat, lon):
    return f"{math.floor(lat * STEP)}_{math.floor(lon * STEP)}"


def in_box(lat, lon):
    return BBOX[0] <= lat <= BBOX[2] and BBOX[1] <= lon <= BBOX[3]


def point(lat, lon):
    if not in_box(lat, lon):
        raise ValueError("Koordinaten außerhalb des Rasters")
    return {"a": round(lat, 5), "o": round(lon, 5)}


def distance(a, b):
    return math.hypot((a["a"] - b["a"]) * 111320,
                      (a["o"] - b["o"]) * 111320 * math.cos(math.radians(a["a"])))


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False, sort_keys=True).encode()


def stamp(now):
    return now.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_stamp(value):
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("Quellzeit ohne Zeitzone")
    return result


def cents(text):
    """Geldbeträge mit Punkt oder Komma, ohne Tausender- oder Bereichsinterpretation."""
    if not re.fullmatch(r"\d{1,4}(?:[.,]\d{1,2})?", text):
        raise ValueError("Ungültiger Betrag")
    whole, _, part = text.replace(",", ".").partition(".")
    return int(whole) * 100 + int(part.ljust(2, "0"))


def charge(amount, minutes):
    if not 0 < amount <= 100_000 or not 0 < minutes <= 1440:
        raise ValueError("Ungültige Gebühr")
    unit = "hour" if minutes == 60 else f"{minutes} minutes"
    return f"{amount // 100}.{amount % 100:02d} EUR/{unit}"


def day_charge(row):
    """Ein einzelner ausdrücklich genannter Tagespreis kann zusätzlich als EUR/day ausgegeben werden."""
    if row.get("q") or row.get("fq") or row.get("f") == "no" or any(k in row for k in ("c", "cc", "fc", "profil")):
        return
    match = re.fullmatch(r"(\d{1,4}(?:,\d{1,2})?) € pro Tag", row.get("t", ""))
    if match and 0 < (amount := cents(match[1])) <= 100_000:
        row["c"] = f"{amount // 100}.{amount % 100:02d} EUR/day"


def conflict(row, reason):
    """Bei einer widersprüchlichen Gebühr keine vermeintlich eindeutige Regel exportieren."""
    for key in PRICE:
        row.pop(key, None)
    row["preisstatus"] = "Konflikt"
    row["grund"] = reason


def classify(row):
    if row.get("preisstatus") == "Konflikt":
        return
    if row.get("q") or row.get("fq"):
        if row.get("f") == "no":
            row.pop("f")
        row["preisstatus"] = "Unbekannt"
    elif row.get("fc") or row.get("cc") or row.get("profil"):
        row["preisstatus"] = "Bedingt"
    elif row.get("f") == "no":
        if row.get("c") or row.get("t"):
            conflict(row, "Kostenfrei und Preis gleichzeitig")
        else:
            row["preisstatus"] = "Kostenfrei"
    elif row.get("c") or row.get("t"):
        row["preisstatus"] = "Tarif"
    elif row.get("f") == "yes":
        row["preisstatus"] = "Gebührenpflichtig"
    else:
        row["preisstatus"] = "Unbekannt"
