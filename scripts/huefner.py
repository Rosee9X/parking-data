"""Hüfner: aktuelle Preisblätter für eindeutig identifizierte ParkAPI-Anlagen."""
import re
from collections import defaultdict
from html import unescape

from . import hours, operators
from .common import cents, classify, conflict, distance, point, stamp
from .sources import SOURCE_ERRORS, ChangedTariff

BASE = "https://www.ps-huefner.de/"
INDEX = BASE + "parken.php"
AMOUNT = r"\d{1,3},\d\d €"
SPAN = r"\d\d:\d\d (?:- |Uhr bis )\d\d[:.]\d\d Uhr"
STEPS = (r"(?:bis \d+ (?:Minuten|Stunden?) (?:kostenlos|frei)|"
         r"(?:bis \d+ (?:Minuten|Stunden?)|(?:1\. - 3\. Stunde |ab der \d+\. Stunde )?"
         r"(?:je |jede )(?:weitere )?(?:angefangene )?(?:\d+ )?(?:Minuten|Stunden?)|"
         r"bis 2 Stunden je angefangene 15 Minuten|maximal) " + AMOUNT + ")")
PRICE = (r"Tagestarif (?:" + SPAN + r" )?" + STEPS + r"(?: " + STEPS + r")*"
         r"(?: Tageshöchstsatz " + AMOUNT + r")?"
         r"(?: Nachttarif " + SPAN + r" (?:pauschal " + AMOUNT + "|" + STEPS + "(?: " + STEPS + r")*))?"
         r"(?: Kulturtarif MO-SA ab \d\d:\d\d Uhr / SO ab \d\d:\d\d Uhr " + AMOUNT + ")?"
         r" Tageshöchstsatz maximaler Tarif pro Tag " + AMOUNT + r"(?: \(24 Stunden\))?"
         r"(?: Tageshöchstsatz " + AMOUNT + r" \+ (?:Nachthöchstsatz|Abendpauschaltarif) " + AMOUNT
         + " = " + AMOUNT + r")?")


def _normalize(value):
    return re.sub(r"[\s.,+-]", "", value.casefold()).replace("strasse", "str")


def _catalog(raw):
    links = re.findall(r'<a href="(standort\.php\?ort=[A-Za-z0-9+%-]+)">([^<]+)<small>', raw.decode("utf-8"))
    return [{"id": _normalize(city), "url": BASE + link} for link, city in links]


def _links(raw, url):
    pattern = r'<a href="(standort\.php\?ort=[A-Za-z0-9+%-]+&id=\d+)">([^<]+)<small>(.*?)</small>'
    links = {}
    for link, name, address in re.findall(pattern, raw.decode("utf-8")):
        if not (BASE + link).startswith(url + "&id="):
            raise ValueError("Hüfner: Stadtzuordnung verändert")
        key = _normalize(unescape(address).split("·")[0])
        links.setdefault(key, []).append((BASE + link, name))
    return links


def _tariff(text):
    section = operators._between(text, "Tagestarif ", "Dauerparkplätze")
    full = "Tagestarif " + section
    if not re.fullmatch(PRICE, full) or " €" not in full:
        return None
    amounts = [cents(value) for value in re.findall(r"(\d{1,3},\d\d) €", full)]
    if not all(amounts):
        return None
    if " + " in full and not amounts[-3] + amounts[-2] == amounts[-1] == amounts[-4]:
        return None
    if len(amounts) < 2:
        return None
    for value in re.findall(r"\b\d\d[:.]\d\d\b", full):
        hours._clock(value, end=True)
    windows = re.findall(r"(\d\d:\d\d) (?:- |Uhr bis )(\d\d:\d\d) Uhr", full.replace(".", ":"))
    if len(windows) == 2 and windows[0] != windows[1][::-1]:
        return None
    return re.sub(r" (?=(?:Nachttarif|Tageshöchstsatz maximaler Tarif pro Tag) )", "; ", full)


def _site(site, raw, url, title, now):
    html = raw.decode("utf-8")
    text = operators.visible(raw)
    if title and not text.startswith(title + ", "):
        raise ValueError("Hüfner: falsches Parkhaus")
    route = re.findall(r'google\.de/maps/dir//[^"]+?/@(\d+\.\d+),(\d+\.\d+)\?hl=de', html)
    if len(route) != 1 or text.count("Routenplaner ") != 1:
        raise ValueError("Hüfner: unklare Zufahrt")
    lon, lat = map(float, route[0])
    address = site["daten"]["address"]
    heading = text.split("Routenplaner ")[1].split(" 0800")[0]
    if not _normalize(heading).endswith(_normalize(address)):
        raise ValueError("Hüfner: Adresse stimmt nicht überein")
    if distance(site, point(lat, lon)) > 60:
        raise ValueError("Hüfner: Zufahrt mehr als 60 m entfernt")
    row = {"id": site["id"], "quelle": url, "ts": now}
    if match := re.search(r'<span class="counter">(\d{1,4})</span> Stellplätze', html):
        row["stellplaetze_betreiber"] = int(match[1])
    if match := re.search(r"Einfahrtshöhe: (\d,\d\d) m", text):
        row["einfahrtshoehe"] = match[1] + " m"
    opening = operators._between(text, "Öffnungszeiten ", "Sonstige Hinweise")
    if opening.startswith("durchgehend geöffnet Ausfahrt durchgehend"):
        row["h"] = "24/7"
    elif match := re.match(r"((?:Mo - (?:Fr|Sa) \d\d:\d\d - \d\d:\d\d Uhr)"
                           r"(?: (?:Sa, )?So \d\d:\d\d - \d\d:\d\d Uhr)?) (?:Ausfahrt |Rolltor öffnet)", opening):
        row["h"] = hours.de_hours(match[1])
    if "Zugang nur" in text or "vorübergehend geschlossen" in text or "gesperrt" in text:
        row["q"] = 1
        row.pop("h", None)
        return row
    if text.count("Tagestarif ") == 1 and "Dauerparkplätze" in text:
        if price := _tariff(text):
            row["t"] = price
    return row


def collect(sources, get, mb, tariff_data, stats):
    """Verzeichnis und Detailseiten anhand der amtlichen Adresse und der Zufahrt verbinden."""
    managed = {key for e in tariff_data["tarife"] + tariff_data["nur_id"] for key in e["ids"]}
    by_city = defaultdict(list)
    for row in mb:
        if row["src"] != "parkapi:huefner" or row["id"] in managed:
            continue
        address = row["daten"].get("address") or ""
        if match := re.search(r",\s*\d{5}\s+([^,]+)$", address):
            by_city[_normalize(match[1])].append(row)
    stats["huefner_preise"] = stats["huefner_anzahl"] = 0
    if not by_city:
        return
    index = sources.store("huefner", lambda: _catalog(get(INDEX)), INDEX, baseline=25,
                          metadata={"anbieter": "PARK SERVICE HÜFNER GmbH + Co. KG"})
    for place in index:
        sites = by_city.get(place["id"])
        if not sites:
            continue
        try:
            raw = get(place["url"])
            links = _links(raw, place["url"])
        except SOURCE_ERRORS as error:
            sources.status["huefner"]["error"] = str(error)[:220]
            sources.status["huefner"]["status"] = "pruefen"
            continue
        for site in sites:
            key = _normalize(site["daten"]["address"])
            options = links.get(key, [])
            if len(options) != 1 and links:
                continue
            if not links and key not in _normalize(operators.visible(raw)):
                continue
            url, title = options[0] if options else (place["url"], None)
            label = "huefner:" + site["id"].split(":")[-1]

            def read():
                page = get(url) if title else raw
                try:
                    return [_site(site, page, url, title, stamp(sources.clock()))]
                except ValueError as error:
                    raise ChangedTariff(str(error)) from error

            result = sources.store(label, read, url)
            if not result or sources.status[label]["status"] != "ok":
                if sources.status[label]["status"] == "pruefen":
                    site.pop("h", None)
                    site["q"] = 1
                    conflict(site, "Hüfner: Standort nicht sicher bestätigt")
                    sources.status[label]["status"] = "konflikt"
                continue
            rule = result[0]
            stats["huefner_anzahl"] += 1
            site["betreiberseite"] = url
            site["betreiberstand"] = rule["ts"]
            for field in ("einfahrtshoehe", "stellplaetze_betreiber"):
                if field in rule:
                    site[field] = rule[field]
            if rule.get("q"):
                site["q"] = 1
                site.pop("h", None)
            if rule.get("h"):
                if site.get("h") and site["h"] != rule["h"]:
                    site["hinweis"] = "Abweichende Öffnungszeiten der ParkAPI"
                site["h"] = rule["h"]
            if rule.get("t") and not site.get("q") and site.get("f") == "yes" and not any(
                    field in site for field in ("c", "cc", "fc", "t")):
                site.update(t=rule["t"], preisquelle=url, preisstand=rule["ts"])
                stats["huefner_preise"] += 1
            classify(site)
