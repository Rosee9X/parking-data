"""Ulm. Betreiberverzeichnis, Preisblätter und kurzlebige Belegung getrennt verarbeiten."""
import json
import re
from datetime import datetime, timedelta, timezone

from . import operators, tariffs
from .common import cents, classify, conflict, distance, point, stamp
from .sources import SOURCE_ERRORS, ULM_BELEGUNG, ChangedTariff

BASE = "https://parken-in-ulm.de"
META = {"anbieter": "Ulmer Parkbetriebsgesellschaft mbH", "link": BASE + "/parkdaten",
        "lizenz": "dl-de/by-2-0", "lizenz_url": "https://www.govdata.de/dl-de/by-2-0"}
# Die beiden Verzeichnisse verwenden unterschiedliche Kennungen. Keine Zuordnung per Nähe.
SENSORS = {
    "1": ("6c5a1b0b-d83c-4c25-a4af-4db29d7280a8", "Parkhaus am Rathaus"),
    "2": ("c699c145-eb2e-4cf5-9a50-1a8a56fbf64d", "Parkhaus Salzstadel"),
    "3": ("fd12a50d-0722-4a0a-ac47-cd88eff6862a", "Parkhaus Deutschhaus"),
    "4": ("132becee-d7c9-441e-a76e-3adb216a76ba", "Parkhaus Fischerviertel"),
    "5": ("057786ef-ef3e-4837-a0b9-f8d609e9ed34", "Congresscentrum Nord"),
    "7": ("fd6b8240-b9d2-4f85-b877-3eae4e9b1c87", "Parkhaus Theater"),
    "8": ("6173ba87-78ec-436c-85f0-b02c75c6b33b", "Parkhaus am Bahnhof"),
}
OSM = {
    "3": ("way/87975448", "Deutschhaus Parkhaus"),
    "4": ("node/2526912758", "Parkhaus Fischerviertel"),
    "5": ("node/29370192", "Congress Centrum Nord, Bastei Center"),
    "6": ("node/801115849", "Congress Centrum Süd, Maritim Hotel"),
    "7": ("node/1256796270", "Theatergarage"),
    "8": ("way/484085192", "Parkhaus am Bahnhof"),
    "10": ("node/1237321392", "Kornhausgarage"),
    "13": ("node/7745089381", "Sedelhöfe"),
}
AMOUNT = r"(\d{1,3},\d\d) ?€"
DAY = (r"(?:Tag(?:es| )?tarif ab 9 Uhr:? )?bis 4 (?:Stunden|Std\.) je angefangene (\d{1,2}) Minuten:? "
       + AMOUNT + r" ab (?:der )?5\. (?:Std\.|Stunde und) (?:je |jede )?weitere angefangene (?:Std\.|Stunde):? "
       + AMOUNT + r" Tageshöchst(?:satz|betrag):? " + AMOUNT)
NIGHT = (r"(?:Nacht(?:- bzw\. Kultur)?tarif) ab 19 Uhr:? [Jj]e angefangene (\d{1,2}) Minuten:? " + AMOUNT
         + r" (?:Abend|Nacht)höchst(?:satz|betrag) (?:ab 19 Uhr|täglich 19 bis 9 Uhr):? " + AMOUNT
         + r" (?:Sonn- und Feiertagshöchstsatz|Höchstbetrag an Sonn- und Feiertagen):? " + AMOUNT)


def _index(raw):
    links = re.findall(r'<a class="stretched-link" href="(/parkhaus/[a-z0-9-]+-(\d+))">([^<]+)</a>',
                       raw.decode("utf-8"))
    return [{"id": number, "url": BASE + path, "name": name} for path, number, name in links
            if not name.lower().startswith(("radhaus", "fahrrad"))]


def _rates(text):
    """Zwei Angaben derselben Seite müssen übereinstimmen. Teiltarife nur in den Details."""
    match = re.fullmatch(DAY + "(?: " + NIGHT + ")?", text)
    if not match:
        raise ValueError("Unvollständige Ulmer Preisstaffel")
    unit, price, later, cap, *evening = match.groups()
    day = {"ab": "09:00", "bis": "19:00", "bis_stunden": 4, "intervall_min": int(unit),
           "cent": cents(price), "danach_stunde_cent": cents(later), "tageshoechstsatz_cent": cents(cap)}
    amounts = [day["cent"], day["danach_stunde_cent"], day["tageshoechstsatz_cent"]]
    result = {"tag": day}
    if evening[0] is not None:
        unit, price, cap, sunday = evening
        result.update(nacht={"ab": "19:00", "intervall_min": int(unit), "cent": cents(price),
                             "hoechstsatz_cent": cents(cap)}, so_ph_hoechstsatz_cent=cents(sunday))
        amounts.extend([cents(price), cents(cap), cents(sunday)])
    if not all(amounts) or not 1 <= day["intervall_min"] <= 60 or (
            "nacht" in result and not 1 <= result["nacht"]["intervall_min"] <= 60):
        raise ValueError("Ungültige Ulmer Beträge")
    return result


def _prices(row, text):
    # Die Kurzangabe und die Einstellbedingungen stehen auf derselben Betreiberseite.
    summaries = re.findall(r"Parkentgelt (Tagtarif ab 9 Uhr .*?) Öffnungszeiten ", text)
    if len(summaries) != 1:
        raise ValueError("Tarifbeginn oder Öffnungszeiten fehlen")
    rates = _rates(summaries[0])
    terms = re.findall(r"Parkentgelt incl\. 19 ?% MwSt\.:? (.*?) Die Ausfahrt", text)
    if len(terms) > 1 or ("Einstellbedingungen" in text and not terms):
        raise ValueError("Einstellbedingungen fehlen oder sind mehrdeutig")
    other = _rates(terms[0]) if terms else rates
    if rates["tag"] != other["tag"]:
        raise ValueError("Abweichende Tagesstaffeln")
    row["preisstaffeln"] = {"tag": rates["tag"]}
    row.update(preisquelle=row["quelle"], preisstand=row["ts"])
    if rates != other:
        raise ValueError("Nacht- oder Feiertagstarif widersprüchlich")
    row["preisstaffeln"] = rates
    if "nacht" not in rates or row.get("q") or row.get("h") != "24/7":
        return
    day, night = rates["tag"], rates["nacht"]
    eur = tariffs.euros
    row["t"] = (f"Tag ab 09:00: bis 4 Std. je angefangene {day['intervall_min']} Min. {eur(day['cent'])}; "
                f"ab 5. Std. je angefangene Stunde {eur(day['danach_stunde_cent'])}; "
                f"Tageshöchstsatz {eur(day['tageshoechstsatz_cent'])}; "
                f"Nacht ab 19:00: je angefangene {night['intervall_min']} Min. {eur(night['cent'])}; "
                f"max. {eur(night['hoechstsatz_cent'])}; Sonn- und Feiertagshöchstsatz "
                f"{eur(rates['so_ph_hoechstsatz_cent'])}")


def _site(page, raw, now):
    number, name, url = page["id"], page["name"], page["url"]
    html = raw.decode("utf-8")
    text = operators.visible(raw)
    if not text.startswith(name + " | Parken in Ulm ") or f'href="{url}"' not in html:
        raise ValueError("Ulmer Anlage nicht bestätigt")
    coords = set(re.findall(r"center:\s*\[\s*([0-9.]+),\s*([0-9.]+)\s*\]", html))
    if len(coords) != 1:
        raise ValueError("Ulmer Lage mehrdeutig")
    lon, lat = map(float, coords.pop())
    if not (48.35 <= lat <= 48.46 and 9.88 <= lon <= 10.1):
        raise ValueError("Lage außerhalb Ulms")
    heading = re.search(r"Parkhaus " + re.escape(name) + r" \d+ von (\d{1,5}) Plätzen verfügbar (.*?) Route", text)
    if not heading or int(heading[1]) <= 0:
        raise ValueError("Ulmer Kurzparker-Information fehlt")
    row = {**point(lat, lon), "id": "ulm:" + number, "src": "ulm", "ts": now, "quelle": url,
           "n": "Parkhaus " + name, "k": "multi-storey", "cap": int(heading[1]), "standortname": name}
    if match := re.search(r"Einfahrtshöhe (\d,\d\d) Meter", text):
        row["einfahrtshoehe"] = match[1] + " m"
    if "geschlossen" in heading[2].lower() or "nur für Dauerparker" in heading[2]:
        row.update(q=1, nur_details=True, grund="Kurzparken derzeit gesperrt")
        classify(row)
        return row
    if "24 Stunden geöffnet" in heading[2] and re.search(r"Öffnungszeiten täglich durchgehend:? 0 bis 24 Uhr", text):
        row["h"] = "24/7"
    elif number == "7" and "18.30 - 2 Uhr, sa und so 6.30 - 2 Uhr" in heading[2] and (
            "montags bis freitags 18.30 bis 2 Uhr samstags/Sonntags 06.30 bis 2 Uhr" in text):
        row["h"] = "Mo-Fr 18:30-02:00; Sa,Su 06:30-02:00"
    else:
        row["q"] = 1
        if number == "5" and "Heiligabend und Silvester geschlossen" in text:
            row["hinweis"] = "Sonderöffnungszeiten, Feiertage und Einfahrtsschluss beachten"
    days = set(re.findall(r"(?:Höchstparkdauer beträgt |Parkdauer: max\. |maximale Parkdauer:? )(\d+) Tage", text))
    if len(days) == 1 and 0 < int(next(iter(days))) <= 30:
        row["m"] = f"{int(next(iter(days))) * 1440} minutes"
    elif days:
        row.update(q=1, hinweis="Höchstdauer widersprüchlich")
    if "Dynamische Preise" in text:
        row.update(f="yes", hinweis="Dynamische Preise laut Betreiber")
    else:
        try:
            _prices(row, text)
            row["f"] = "yes"
        except ValueError as error:
            row["q"] = 1
            conflict(row, str(error))
    classify(row)
    return row


def _observations(raw, rows, now):
    result = json.loads(raw)
    if result["jsonrpc"] != "2.0" or result.get("error"):
        raise ValueError("Ulmer Belegungsdienst meldet Fehler")
    observations, seen = {}, set()
    for item in result["result"]["facilities"]:
        key = str(item["id"])
        if key in seen:
            raise ValueError("Doppelte Ulmer Belegungsmeldung")
        seen.add(key)
        row = rows.get(key)
        if not row or row.get("nur_details") or row["standortname"] != item["name"]:
            continue
        observed = datetime.strptime(item["last_update"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        free, total = item["vacant_parking_spaces"], item["total_parking_spaces"]
        if not timedelta(0) <= now - observed <= timedelta(minutes=10):
            continue
        if type(free) is not int or type(total) is not int or not 0 <= free <= total == row["cap"]:
            continue
        observations[key] = {"quelle": ULM_BELEGUNG, "ts": stamp(observed), "frei": free, "gesamt": total}
    if not observations:
        raise ValueError("Keine aktuelle Ulmer Belegungsmeldung")
    return observations


def _occupancy(sources, get, rows):
    info = {"url": ULM_BELEGUNG, "status": "fehlend", "count": 0, "checked": stamp(sources.clock()), **META}
    sources.status["ulm_belegung"] = info
    try:
        observations = _observations(get(ULM_BELEGUNG), rows, sources.clock())
    except SOURCE_ERRORS as error:
        info["error"] = str(error)[:220]
        return
    for key, value in observations.items():
        rows[key]["belegung"] = value
    info.update(status="ok", count=len(observations), fetched=stamp(sources.clock()))


def _join(rows, records):
    aliases = {r["id"]: r for r in records if r["src"] in ("parkapi:ulm_sensors", "osm")
               and 48.35 <= r["a"] <= 48.46 and 9.88 <= r["o"] <= 10.1}
    for number in SENSORS.keys() | OSM.keys():
        row = rows.get(number)
        sources = []
        for prefix, links in (("parkapi:ulm_sensors:", SENSORS), ("osm:", OSM)):
            if number not in links:
                continue
            key, name = links[number]
            alias = aliases.get(prefix + key)
            if alias and alias.get("n") == name:
                sources.append(alias)
        if not row:
            for alias in sources:
                if number == "10":
                    alias["nur_details"] = True
                if number == "8":
                    conflict(alias, "Bahnhof: OSM-Preis widerspricht dem Betreiber")
            continue
        if any(distance(row, other) > 60 for other in sources):
            row.update(q=1, nur_details=True)
            conflict(row, "Ulm: Standortangaben widersprechen sich")
            for alias in sources:
                conflict(alias, row["grund"])
                alias["q"] = 1
            # Bei einer abweichenden Kartenmitte können die beiden bestehenden Standortquellen
            # dieselbe Einfahrt belegen. Es werden weder Preise noch Koordinaten übertragen.
            if len(sources) == 2 and distance(*sources) <= 20:
                sources[1]["nur_details"] = True
            continue
        for other in sources:
            if other.get("f") == "no" or other.get("preisstatus") == "Konflikt":
                conflict(row, "Ulm: Quellen widersprechen sich")
                row["q"] = 1
            if number == "8" and other["src"] == "osm":
                conflict(other, "Bahnhof: OSM-Preis widerspricht dem Betreiber")
            other.update(site_id=row["id"], nur_details=True)
            if other["src"] == "parkapi:ulm_sensors":
                for k in ("mb", "i", "ty"):
                    row[k] = other[k]
        row["site_id"] = row["id"]


def collect(sources, get, records, stats):
    """Neue Häuser im Verzeichnis selbst erkennen. Jede Anlage hat einen eigenen Ausfallstatus."""
    catalog = sources.store("ulm", lambda: _index(get(BASE + "/")), BASE + "/", baseline=11, metadata=META)
    rows = {}
    for page in catalog:
        key = "ulm:" + page["id"]

        def load():
            raw = get(page["url"])
            try:
                return [_site(page, raw, stamp(sources.clock()))]
            except ValueError as error:
                raise ChangedTariff(str(error)) from error

        result = sources.store(key, load, page["url"])
        if not result:
            continue
        row = result[0]
        if sources.status[key]["status"] != "ok":
            row["q"] = 1
            conflict(row, "Ulmer Betreiberseite nicht aktuell")
        rows[page["id"]] = row
    _join(rows, records)
    if rows:
        _occupancy(sources, get, rows)
    stats["ulm"] = len(rows)
    stats["ulm_preise"] = sum("t" in r and not r.get("nur_details") for r in rows.values())
    stats["ulm_konflikte"] = sum(r["preisstatus"] == "Konflikt" for r in rows.values())
    stats["ulm_belegung"] = sum("belegung" in r for r in rows.values())
    return list(rows.values())
