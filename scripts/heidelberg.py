"""Heidelberger Parkleitsystem. Statische Preistabellen und Belegungsmeldungen getrennt prüfen."""
import json
import re
from datetime import timedelta

from . import tariffs
from .common import cents, classify, conflict, distance, parse_stamp, point, stamp
from .sources import SOURCE_ERRORS

HOSTS = ("https://parking.datenplattform.heidelberg.de", "https://parken.heidelberg.de")
SOURCE = "heidelberg"
METADATA = {"anbieter": "Stadt Heidelberg, Amt für Mobilität", "link": "https://parken.heidelberg.de/",
            "lizenz": "CC BY 4.0", "lizenz_url": "https://creativecommons.org/licenses/by/4.0/"}
PARKAPI_ID = "parkapi:heidelberg:urn:ngsiv2:OffStreetParking:"
SPECIAL = re.compile(r"Veranstaltungspauschale|Shoppingtarif|Flatrate|Kunden.*kostenlos|Sondertarif|Vergünstigt", re.I)


def _read(get, path, parse):
    """Beide öffentlich erreichbaren Adressen des städtischen Parkleitsystems."""
    errors = []
    for host in HOSTS:
        url = host + path
        try:
            return parse(json.loads(get(url)), url)
        except SOURCE_ERRORS as exc:
            errors.append(str(exc))
    raise ValueError(" / ".join(errors))


def _tables(site):
    """Nur veröffentlichte Zeitpunkte. Lücken sind weder zusätzliche Tarifstufen noch Gratiszeiten."""
    night = site["hasNightPrices"]
    if type(night) is not bool:
        raise ValueError("Unklare Gültigkeit des Nachttarifs")
    labels = ["Day", "Night"] if night else ["Day"]
    tables = {label: {} for label in labels}
    for item in site["prices"]:
        label, minutes = item["tarif"], item["minutes"]
        if item["parkingSiteId"] != site["parkingSiteId"] or label not in tables:
            raise ValueError("Preis gehört zu einer anderen Anlage oder Tarifart")
        if type(minutes) is not int or minutes <= 0 or minutes in tables[label]:
            raise ValueError(f"{label}: doppelte oder ungültige Preisstufe für {minutes} Minuten")
        amount = cents(item["price"])
        if not amount:
            raise ValueError("Unklarer Nulltarif")
        tables[label][minutes] = amount
    result = {}
    for label, key in (("Day", "tag"), ("Night", "nacht")):
        if label not in tables:
            continue
        steps = sorted(tables[label].items())
        maximum = cents(site["max" + label + "Price"])
        if not steps or max(price for minutes, price in steps if minutes <= 1440) != maximum:
            raise ValueError(f"{label}: Höchstbetrag weicht von der Tabelle ab")
        rule = {"stufen": steps, "hoechstbetrag": maximum}
        if night:
            hours = [site["dayStart"], site["dayEnd"]]
            rule["zeit"] = hours if label == "Day" else hours[::-1]
        tariffs._validate_rule(rule)
        result[key] = rule
    return result


def _text(tables):
    parts = []
    for key, rule in tables.items():
        name = "Tag" if key == "tag" else "Nacht"
        if "zeit" in rule:
            name += " " + "–".join(rule["zeit"])
        entries = [f"{minutes} Min. {tariffs.euros(amount)}" for minutes, amount in rule["stufen"] if minutes <= 1440]
        parts.append(name + " · " + " · ".join(entries))
    return " / ".join(parts)


def _site(site, url, now):
    ident, name = site["parkingSiteId"], site["name"]
    if not re.fullmatch(r"P(?:0|[1-9]\d?)", ident) or not name.strip() or site["addressLocality"] != "Heidelberg":
        raise ValueError("Ungültige Heidelberger Anlage")
    lat, lon = float(site["lat"]), float(site["lon"])
    if not (49.3 <= lat <= 49.5 and 8.55 <= lon <= 8.82):
        raise ValueError("Koordinate außerhalb Heidelbergs")
    capacity = site["totalSpotNumber"]
    if type(capacity) is not int or capacity < 0:
        raise ValueError("Ungültige Kapazität")
    # Keine Kontaktadressen oder personenbezogenen Angaben aus dem Betreiberverzeichnis übernehmen.
    fields = {k: v for k, v in site.items() if k not in ("contactPointEmail", "contactPointTelephone", "placeId")}
    row = {**point(lat, lon), "id": f"{SOURCE}:{ident}", "src": SOURCE, "ts": now, "quelle": url,
           "n": name, "s": site["streetAddress"], "daten": fields,
           "k": "underground" if site["highestFloor"] < 0 else "multi-storey"}
    if capacity:
        row["cap"] = capacity
    if name.startswith("P+R "):
        row.update(k="surface", pr=1)
    if site["staticStatus"] != "Open":
        row.update(q=1, nur_details=True)
    opening, closing = site["openingHours"], site["closingHours"]
    tariffs.clock(opening)
    tariffs.clock(closing)
    if site["hasOpen24Hours"] is False and opening < closing:
        row["h"] = f"Mo-Su {opening}-{closing}"
    elif site["hasOpen24Hours"] is True and (opening, closing) == ("00:00", "00:00"):
        row["h"] = "24/7"
    else:
        row["q"] = 1
    if site.get("maximumParkingDuration") not in (0, "0", None):
        row["q"] = 1
    description = site.get("description") or ""
    if re.search(r"nur für|reserviert für|bewohner|nicht öffentlich|geschlossen", description, re.I):
        row["q"] = 1
    if not isinstance(site["prices"], list):
        raise ValueError("Heidelberg: Preistabelle fehlt")
    if site["prices"]:
        try:
            tables = _tables(site)
        except (ValueError, KeyError, TypeError) as error:
            conflict(row, str(error))
            return row
        row["preisstaffeln"] = tables
        if SPECIAL.search(description):
            row["hinweis"] = "Sonderbedingungen im Beschreibungstext"
        elif not row.get("q"):
            row.update(f="yes", t=_text(tables), preisquelle=url, preisstand=now)
    classify(row)
    return row


def _observations(data, rows, url, now):
    """Nur belegte Momentaufnahmen. Ein ausgefallener Sensor liefert keinen freien Platz."""
    result, seen = {}, set()
    for item in data:
        ident = item["parkingSiteId"]
        if ident in seen:
            raise ValueError("Doppelte Heidelberger Belegungsmeldung")
        seen.add(ident)
        row = rows.get(ident)
        observed = parse_stamp(item["observationDateTime"])
        if not row or item["status"] != "Offen" or not timedelta(0) <= now - observed <= timedelta(hours=1):
            continue
        total, free, occupied = item["totalSpotNumber"], item["freeSpotNumber"], item["occupiedSpotNumber"]
        if any(type(n) is not int or n < 0 for n in (total, free, occupied)):
            continue
        if total != row.get("cap") or total != free + occupied:
            continue
        result[ident] = {"quelle": url, "ts": item["observationDateTime"], "gesamt": total, "frei": free,
                         "belegt": occupied}
    if not result:
        raise ValueError("Keine aktuelle, plausible Belegungsmeldung")
    return result


def _occupancy(sources, get, rows):
    """Belegung nur in details/. Auch bei einer Wiederholung keine alten Zähler weitertragen."""
    info = {"url": HOSTS[0] + "/dynamic", "checked": stamp(sources.clock()), "status": "fehlend", "count": 0}
    sources.status[SOURCE + "_belegung"] = info
    by_id = {row["daten"]["parkingSiteId"]: row for row in rows}
    try:
        observations = _read(get, "/dynamic", lambda data, url: _observations(data, by_id, url, sources.clock()))
    except SOURCE_ERRORS as error:
        info["error"] = str(error)[:220]
        return
    for ident, detail in observations.items():
        by_id[ident]["belegung"] = detail
    info.update(status="ok", count=len(observations), fetched=stamp(sources.clock()),
                url=next(iter(observations.values()))["quelle"])


def _join(rows, mb, city_fresh, api_fresh):
    """Die kommunale P1 entspricht P01 der ParkAPI. Name und Koordinaten müssen dazu passen."""
    by_id = {r["id"]: r for r in mb if r["src"] == "parkapi:heidelberg"}
    for row in rows:
        number = row["daten"]["parkingSiteId"][1:]
        api = by_id.get(PARKAPI_ID + "P" + number.zfill(2))
        if not api:
            continue
        if row["n"] != api["n"] or distance(row, api) > 20:
            for item in (row, api):
                conflict(item, "Heidelberg: ID und Standort widersprechen sich")
                item["q"] = 1
            row["nur_details"] = True
            continue
        row["site_id"] = api["site_id"] = api["id"]
        if api_fresh and not city_fresh:
            row["nur_details"] = True
            continue
        api["nur_details"] = True
        if not api_fresh:
            continue
        for key in ("i", "mb", "ty"):
            if key in api:
                row[key] = api[key]
        if api.get("q") or any(k in api for k in ("m", "mc", "d")):
            row["q"] = 1
        if (row.get("q") or api.get("preisstatus") == "Konflikt" or (api.get("f") == "no" and row.get("f") == "yes")
                or any(k in api for k in ("c", "cc", "fc", "t"))):
            conflict(row, "Heidelberg: abweichende ParkAPI-Bedingungen")


def collect(sources, get, mb, stats):
    """Die ParkAPI darf ausfallen oder zurückkehren, ohne die Anlagen zu verdoppeln."""
    def load():
        def parse(data, url):
            now = stamp(sources.clock())
            return [_site(site, url, now) for site in data]

        return _read(get, "/static", parse)

    rows = sources.store(SOURCE, load, HOSTS[0] + "/static", baseline=24, metadata=METADATA)
    info = sources.status[SOURCE]
    if rows:
        info["url"] = rows[0]["quelle"]
        _occupancy(sources, get, rows)
        _join(rows, mb, info["status"] == "ok", sources.status.get("parkapi:heidelberg", {}).get("status") == "ok")
    stats["heidelberg"] = len(rows)
    stats["heidelberg_preise"] = sum("t" in row and not row.get("nur_details") for row in rows)
    stats["heidelberg_konflikte"] = sum(row["preisstatus"] == "Konflikt" for row in rows)
    stats["heidelberg_belegung"] = sum("belegung" in row for row in rows)
    return rows
