#!/usr/bin/env python3
"""ParkAPI v3. Standorte und Einzelplätze getrennt halten, keine Preise aus Nähe ableiten."""
import json
import re
import sys
from collections import Counter
from pathlib import Path

if __package__ in ("", None):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    __package__ = "scripts"

from .common import cents, charge, classify, conflict, in_box, parse_stamp, point
from .hours import de_hours

SKIP_SOURCES = {"toll_collect", "opendata_swiss"}  # Lkw und Schweiz
GROUP_ONLY = {"DISABLED", "TAXI", "BUS", "TRUCK", "DELIVERY", "CARAVAN", "CARGOBIKE", "CHARGING", "CARSHARING"}
KIND = {"ON_STREET": "street_side", "CAR_PARK": "multi-storey", "UNDERGROUND": "underground", "OFF_STREET_PARKING_GROUND": "surface"}
LABEL = {"heidelberg_easypark": "Heidelberg", "esslingen": "Esslingen", "freiburg_scanner": "Freiburg", "friedrichshafen_easypark": "Friedrichshafen",
         "bfrk_bw_car": "NVBW Haltestellen", "radolfzell": "Radolfzell", "ladenburg_parkraumcheck": "Ladenburg", "park_raum_check_kehl": "Kehl",
         "park_raum_check_sachsenheim": "Sachsenheim", "keltern": "Keltern", "pum_bw": "Parken+Mitfahren BW", "bahn_v2": "DB"}

# Fehlende Gebühr in Erhebungsdaten ist kein Nachweis für kostenloses Parken.
SURVEY = {"heidelberg_easypark", "esslingen", "friedrichshafen_easypark", "radolfzell",
          "park_raum_check_kehl", "park_raum_check_sachsenheim", "ladenburg_parkraumcheck"}
FREE = re.compile(r"(?:kostenfrei|kostenlos|gebührenfrei|gebührenfreies Parken|ohne Parkgebühr)\.?", re.I)
PAID = re.compile(r"gebührenpflicht|kostenpflicht|parkschein|parkuhr|gebühren an|brötchentaste|\d\s*(?:€|EUR)", re.I)
LIMIT = re.compile(r"(?:Höchstparkdauer|max(?:imal)?\.?|Parkdauer)\s*:?\s*(\d+)\s*(min(?:uten)?|h|std\.?|stunden?)\b", re.I)
PRIVATE = re.compile(r"privat|nur[_ ]bewohner|nur (?:für )?(?:Anlieger|Besitzer|Mitarbeitende|Kunden|Besucher|Fahrgäste)|"
                     r"Anwohnerparken|Bewohnerparken|Parkausweis|Kundenpark|Parkverbot|Halteverbot|Ladezone|"
                     r"reserviert|Baustelle|geschlossen|Bahnticket|nur mit (?:[A-Z]+-)?Ticket|nur für E-|"
                     r"nur während des Ladevorgangs|elektrofahrzeuge während|Car.?sharing|Taxi\b", re.I)
SIMPLE_CAP = re.compile(r"1 Std\.: (\d+(?:,\d{1,2})?) ?€; 24 Std\.: max\. (\d+(?:,\d{1,2})?) ?€")


def iso_min(value):
    match = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?)?", value or "")
    if not match or not any(match.groups()):
        return None
    d, h, m = (int(n or 0) for n in match.groups())
    return d * 1440 + h * 60 + m


def charge_from(text):
    """Nur eine ausdrücklich genannte Einheit, keine aus Freitext herausgelösten Teilpreise."""
    m = re.fullmatch(r"(\d+(?:[.,]\d{1,2})?)\s*€\s*/\s*(\d*)\s*(h|Std\.?|Stunde|min\.?)", text.strip(), re.I)
    if not m:
        return None
    minutes = int(m[2] or 1) * (1 if m[3].lower().startswith("min") else 60)
    if not 0 < minutes <= 1440 or not 0 < cents(m[1]) <= 100_000:
        return None
    return charge(cents(m[1]), minutes)


def _opening(row, site):
    hours = (site.get("opening_hours") or "").strip()
    if not hours:
        return
    if hours in ("24/7", "Mo-Su 00:00-24:00", "Mo-Su 00:00-24:00; PH 00:00-24:00"):
        row["h"] = "24/7"
        return
    # Die ParkAPI trennt Wochenabschnitte teils durch Kommas.
    hours = re.sub(r",\s+(?=(?:Mo|Tu|We|Th|Fr|Sa|Su)\b)", "; ", hours)
    if re.fullmatch(r"Mo-Fr [0-9:\-]+; Sa off; Su off(?:; PH off)?", hours):
        hours = hours.replace("; Sa off; Su off", "")
    if re.fullmatch(r"Mo-Sa [0-9:\-]+; Su off(?:; PH off)?", hours):
        hours = hours.replace("; Su off", "")
    if re.fullmatch(r"Mo-Sa [0-9:\-]+; Su,PH [0-9:\-]+", hours):
        row["h"] = hours
        return
    spec = de_hours(hours)
    if spec:
        row["h"] = spec
    else:
        row["q"] = 1
        row["hinweis"] = "Öffnungszeiten nur im Quelltext"


def _restrictions(row, site, uid):
    """Öffnung, Nutzergruppe und Höchstdauer sind voneinander unabhängige Regeln."""
    cap = site.get("capacity")
    limits = []
    for restriction in site.get("restrictions", []):
        kind = restriction.get("type")
        hours = restriction.get("hours")
        count = restriction.get("capacity")
        whole = count is None or not cap or count >= cap
        if whole and kind in GROUP_ONLY | {"RESIDENT", "CUSTOMER"} and not hours:
            return False
        if whole and hours and kind in GROUP_ONLY | {"RESIDENT"}:
            row["nur_details"] = True
        if kind and (whole or hours):
            row["q"] = 1
        if restriction.get("max_stay"):
            minutes = iso_min(restriction["max_stay"])
            spec = de_hours(hours) if hours else None
            if not minutes or (hours and not spec):
                row["q"] = 1
            else:
                limits.append((minutes, spec))
    if site.get("max_stay"):
        seconds = site["max_stay"] * (60 if uid == "radolfzell" else 1)
        if seconds > 0 and seconds % 60 == 0:
            limits.append((seconds // 60, None))
        else:
            row["q"] = 1
    for minutes, spec in sorted(set(limits), key=lambda x: (x[1] or "", x[0])):
        if spec:
            condition = f"{minutes} minutes @ ({spec})"
            row["mc"] = "; ".join(filter(None, (row.get("mc"), condition)))
        elif "m" not in row:
            row["m"] = f"{minutes} minutes"
    return True


def _times(uid, desc, fee):
    """Zeitabhängige Gebühren aus den bekannten kommunalen Formaten."""
    if uid == "heidelberg_easypark":
        if "Parkuhr" in desc:
            match = re.search(r"Parkuhr:([^:]+?)(?: - |$)", desc)
            return de_hours(match[1]) if match else None
        return de_hours(fee) if "kostenpflichtiger_Parkplatz" in desc else None
    if uid == "friedrichshafen_easypark":
        for segment in fee.split(";"):
            label, _, value = segment.strip().partition(":")
            if label.startswith("Gebührenpflicht") and "min" not in value:
                if spec := de_hours(value):
                    return spec
    if uid == "radolfzell":
        match = re.search(r"Gebührenpflicht gilt (.+?)(?:;|$)", fee)
        return de_hours(match[1]) if match else None
    if uid in {"park_raum_check_kehl", "park_raum_check_sachsenheim", "ladenburg_parkraumcheck"}:
        text = fee or desc.partition("Bewirtschaftung:")[2]
        return de_hours(text.split(";")[0])
    match = re.search(r"Gebührenpflicht(?: gilt)?\s*:?\s*([^,;]+)", desc, re.I)
    return de_hours(match[1]) if match else None


def _charge(uid, desc, fee):
    if uid == "radolfzell":
        fee = re.sub(r";\s*Gebührenpflicht gilt [^;]+$", "", fee)
    if uid in {"park_raum_check_kehl", "park_raum_check_sachsenheim", "ladenburg_parkraumcheck"}:
        before, sep, after = fee.partition(";")
        if sep and de_hours(before):
            fee = after
    return charge_from(fee or desc)


def _fees(row, site, uid, desc, fee):
    text = " ".join((desc, fee)).strip()
    has_fee = site.get("has_fee")
    explicit_free = bool(FREE.fullmatch(text) or desc == fee and FREE.fullmatch(fee))
    paid = bool(PAID.search(text))
    if (explicit_free and has_fee is True) or (paid and has_fee is False and uid != "heidelberg_easypark"):
        conflict(row, "ParkAPI has_fee widerspricht dem Gebührentext")
        return
    if has_fee is True or paid:
        row["f"] = "yes"
        spec = _times(uid, desc, fee)
        if spec:
            row["fc"] = f"yes @ ({spec})"
            row.pop("f")
        if price := _charge(uid, desc, fee):
            row["c"] = price
        elif match := SIMPLE_CAP.fullmatch(fee):
            first, cap = map(cents, match.groups())
            if not 0 < first <= cap:
                conflict(row, "Erste Stunde und 24-Stunden-Grenze widersprechen sich")
            elif not desc:
                row["t"] = fee
    elif explicit_free or (has_fee is False and uid not in SURVEY and not text):
        row["f"] = "no"


def _disc_window(row, site, uid, desc, fee):
    """Friedrichshafen benennt die Parkscheibenpflicht und deren Frist in zwei Feldern."""
    if uid != "friedrichshafen_easypark" or desc != "Parken mit Parkscheibe" or site.get("has_fee") is not False:
        return False
    match = re.fullmatch(r"Parken mit Parkscheibe; Gebührenfrei: ([^;]+); Mit Parkscheibe: ([^;]+); "
                         r"Parkuhr: ([1-9]\d{0,3}) min", fee)
    if not match or row.get("q") or any(k in row for k in ("m", "mc")):
        return False
    outside, limited = de_hours(match[1]), de_hours(match[2])
    if not outside or not limited or outside == limited or int(match[3]) > 1440:
        return False
    row.update(d=1, mc=f"{match[3]} minutes @ ({limited})", parkscheibe_zeit=limited)
    return True


def _limits(row, uid, desc, fee):
    text = " ".join((desc, fee))
    if re.search(r"parkscheibe", text, re.I):
        row["d"] = 1
    match = LIMIT.search(text) or re.search(r"(\d+)\s*(min|h|std|stunden?)\b\s*(?:mit )?Parkscheibe", text, re.I)
    if uid == "heidelberg_easypark":
        match = re.search(r"Parkuhr:\s*(\d+)\s*(min)", desc)
    if uid == "friedrichshafen_easypark":
        match = re.search(r":\s*(\d+)\s*(min)\b", fee)
    if uid == "keltern":
        match = re.search(r"(?:Werktags|Mo-Sa)\s*\d+-\d+,\s*(\d+)\s*(Stunden?)", desc)
    if not match:
        return
    minutes = int(match[1]) * (1 if match[2].lower().startswith("min") else 60)
    spec = _times(uid, desc, fee)
    if uid == "keltern":
        spec = de_hours(desc.split(",")[0])
    if spec:
        row.setdefault("mc", f"{minutes} minutes @ ({spec})")
    else:
        row.setdefault("m", f"{minutes} minutes")


def convert(site, uid):
    """Unbelegte Preise, Beschränkungen und unklare Gültigkeit bleiben erkennbar."""
    if uid in SKIP_SOURCES or site["purpose"] != "CAR" or not in_box(site["lat"], site["lon"]):
        return None
    desc = (site.get("description") or "").strip()
    fee = (site.get("fee_description") or "").strip()
    text = desc + " " + fee
    name = site.get("name") or "Parkplatz"
    kind = KIND.get(site.get("type"), "surface")
    row = {**point(site["lat"], site["lon"]), "id": f"parkapi:{uid}:{site['original_uid']}",
           "src": "parkapi:" + uid, "ts": site["static_data_updated_at"], "n": name, "k": kind,
           "ty": site.get("type", ""), "mb": LABEL.get(uid, uid), "i": site["id"], "daten": site}
    if site.get("capacity"):
        row["cap"] = site["capacity"]
    if not _restrictions(row, site, uid):
        return None
    _opening(row, site)
    if set(site.get("park_and_ride_type") or []) & {"TRAIN", "YES"}:
        row["pr"] = 1
    if site.get("has_realtime_data"):
        row["rt"] = 1
    if re.search(r"\bCHF\b", text) or re.fullmatch(r"(?i)(privat|geschlossen|nur[_ ]bewohner|Bewohnerparken)", desc):
        return None
    if PRIVATE.search(text) or PRIVATE.search(name) or "Frei für Parkausweis" in text:
        row["q"] = 1
    if site.get("type") not in KIND or site.get("realtime_opening_status") == "CLOSED":
        row["q"] = 1
    if re.search(r"\b(?:in Sanierung|vorübergehend geschlossen|gesperrt)\b", name, re.I):
        row.update(q=1, nur_details=True)
    if kind == "street_side" and re.search(r"elektro|ladevorgang|behinderten|car.?sharing|taxi", text, re.I):
        row["q"] = 1
    if "ab 20 Uhr nur Bewohnerparken" in desc:
        row["zugang"] = "ab 20:00 Uhr nur Bewohner"
    if match := re.search(r"Gebührenpflicht (\d{1,2})\s*-\s*(\d{1,2}) Uhr", desc):
        begin, end = map(int, match.groups())
        if 0 <= begin < end <= 24:
            row["gebuehrenzeit"] = f"{begin:02d}:00-{end:02d}:00"
    for ref in site.get("external_identifiers", []):
        if ref.get("type") == "OSM":
            match = re.fullmatch(r"https://(?:www\.)?openstreetmap\.org/((?:node|way|relation)/\d+)", ref["value"])
            if match:
                row["osm_ref"] = "osm:" + match[1]
    if not _disc_window(row, site, uid, desc, fee):
        _fees(row, site, uid, desc, fee)
        _limits(row, uid, desc, fee)
    if uid == "radolfzell" and not row.get("q") and row.get("fc"):
        # Diese Angaben beschreiben getrennte Tickets. Der Stundenpreis ist kein Tagesmaximum.
        match = re.fullmatch(r"(\d+,\d\d)€ / 1h; (\d+,\d\d)€ / Tag"
                             r"(?:; (\d+)€ / Woche; (\d+)€ / Monat)?; Gebührenpflicht gilt (.+)", fee)
        if match and desc in ("Parkschein (Dauerparken)", "Parkschein (24h)") and de_hours(match[5]):
            amounts = [(v, unit) for v, unit in zip(match.groups()[:4], ("Stunde", "Tag", "Woche", "Monat")) if v]
            if all(cents(value) > 0 for value, _ in amounts):
                row["t"] = "; ".join(f"{value} € pro {unit}" for value, unit in amounts)
    if row.get("q"):
        for key in ("c", "t"):
            row.pop(key, None)
    if row.get("c") or row.get("t") or row.get("f") == "no" or row.get("fc"):
        row["preisquelle"] = f"https://api.mobidata-bw.de/park-api/api/public/v3/parking-sites/{site['id']}"
        row["preisstand"] = site["static_data_updated_at"]
    if uid == "freiburg_scanner":
        row["q"] = 1
        row["layer"] = "u"
    classify(row)
    return row


def validate_site(site, *, spot=False):
    """Strukturfehler nicht als leeren Anbieter oder gültiges Teilresultat durchreichen."""
    for key in ("id", "source_id"):
        if type(site[key]) is not int or site[key] <= 0:
            raise ValueError(f"Ungültige ParkAPI-{key}")
    if not isinstance(site["original_uid"], str) or not site["original_uid"].strip():
        raise ValueError("ParkAPI original_uid fehlt")
    if site["purpose"] not in ("CAR", "BIKE", "MOTORCYCLE", "ITEM") or not spot and site["purpose"] != "CAR":
        raise ValueError("Unerwarteter ParkAPI-Zweck")
    if any(type(site[k]) not in (int, float) for k in ("lat", "lon")) or not (-90 <= site["lat"] <= 90 and -180 <= site["lon"] <= 180):
        raise ValueError("Ungültige ParkAPI-Koordinaten")
    if not spot and not site.get("type"):
        raise ValueError("ParkAPI-Anlagentyp fehlt")
    if site.get("has_fee") is not None and type(site["has_fee"]) is not bool:
        raise ValueError("Ungültiges has_fee")
    if not isinstance(site.get("restrictions", []), list):
        raise ValueError("Ungültige Beschränkungen")
    parse_stamp(site["static_data_updated_at"])


def convert_sites(sites, uid):
    result = []
    for site in sites:
        validate_site(site)
        row = convert(site, uid)
        if row:
            result.append(row)
    return result


def load(sites_path, sources_path):
    """Offline-Einstieg für vollständige, bereits gespeicherte API-Antworten."""
    def read(path):
        data = json.loads(Path(path).read_bytes())
        if data.get("next_path") or data["total_count"] != len(data["items"]):
            raise ValueError("Unvollständige ParkAPI-Antwort")
        return data["items"]

    sources = {s["id"]: s["uid"] for s in read(sources_path)}
    sites = read(sites_path)
    seen, groups = set(), {}
    for site in sites:
        uid = sources[site["source_id"]]
        key = (uid, site["original_uid"])
        if key in seen:
            raise ValueError("Doppelte ParkAPI-ID")
        seen.add(key)
        groups.setdefault(uid, []).append(site)
    rows = [r for uid, group in groups.items() for r in convert_sites(group, uid)]
    counts = Counter(r["preisstatus"] for r in rows)
    return rows, {"mb_sites": len(sites), "mb_kept": len(rows), "mb_records": len(rows),
                  "mb_excluded": len(sites) - len(rows), "mb_free": counts["Kostenfrei"],
                  "mb_unknown": counts["Unbekannt"], "mb_fee_times": sum("fc" in r for r in rows),
                  "mb_with_price": sum("t" in r or "c" in r for r in rows)}


if __name__ == "__main__":
    result, stats = load(sys.argv[1], sys.argv[2])
    print(json.dumps(stats))
    Path(sys.argv[3]).write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
