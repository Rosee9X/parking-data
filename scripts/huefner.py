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
SUN = r"Tagestarif Sonn- und Feiertag maximal " + AMOUNT
EVENING = r"Nachttarif 19:00 - 06:00(?: Uhr)? maximal " + AMOUNT
THEATRE = (r" Vorauszahlung an Kasse 7 \+ 8 ab Einfahrtszeit 18:00 Uhr möglich\. "
           r"Zwischen 18:00 und 19:00 Uhr gilt der Tagtarif\.")
CITY_TARIFF = (r"Tagestarif 06:00 - 19:00 Uhr " + STEPS + r"(?: " + STEPS + r")* "
               r"(?:" + SUN + " " + EVENING + "(?:" + THEATRE + ")?|" + EVENING + " " + SUN + ")"
               r" Tageshöchstsatz maximaler Tarif pro Tag " + AMOUNT)
BERTHA = (r"Tagestarif mo\. - sa\., 06:00 - 19:00 Uhr bis 30 Min kostenlos bis 60 Minuten " + AMOUNT
          + r" bis 2 Stunden je angefangene 15 Minuten " + AMOUNT + r" jede weitere angefangen Stunde " + AMOUNT
          + r" Nachttarif mo\. - sa\., 19:00 - 06:00 Uhr maximal " + AMOUNT
          + r" Tagestarif sonn- und feiertags pauschal " + AMOUNT + r" Tageshöchstsatz maximaler Tarif pro Tag " + AMOUNT)

# In drei Hüfner-Datensätzen ist die Postleitzahl vertauscht. Korrektur nur mit passender Stadtanlage.
PFORZHEIM = {
    "parkapi:huefner:24": ("7", "Bertha-Benz-Halle", "Kiehnlestraße 25", "75172", 97),
    "parkapi:huefner:26": ("8", "am Bahnhof", "Lindenstraße 1", "75175", 250),
    "parkapi:huefner:27": ("12", "Marktplatz", "Am Waisenhausplatz 6", "75175", 416),
    "parkapi:huefner:28": ("10", "Stadttheater", "Am Waisenhausplatz 5", "75175", 244),
}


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
    if "Tagestarif " not in text or "Dauerparkplätze" not in text:
        return None
    full = "Tagestarif " + text.split("Tagestarif ", 1)[1].split("Dauerparkplätze", 1)[0].strip()
    city_tariff = re.fullmatch(CITY_TARIFF, full) or re.fullmatch(BERTHA, full)
    if not city_tariff and not re.fullmatch(PRICE, full):
        return None
    amounts = [cents(value) for value in re.findall(r"(\d{1,3},\d\d) €", full)]
    if not all(amounts):
        return None
    if " = " in full and not amounts[-3] + amounts[-2] == amounts[-1] == amounts[-4]:
        return None
    if len(amounts) < 2:
        return None
    if city_tariff:
        if max(amounts[:-1]) > amounts[-1]:
            return None
        levels = [(int(n) * (60 if unit.startswith("Stunde") else 1), cents(price))
                  for n, unit, price in re.findall(r"bis (\d+) (Minuten|Stunden?) (\d+,\d\d) €", full)]
        if any(end <= start or later < earlier for (start, earlier), (end, later) in zip(levels, levels[1:])):
            return None
    for value in re.findall(r"\b\d\d[:.]\d\d\b", full):
        hours._clock(value, end=True)
    windows = re.findall(r"(\d\d:\d\d) (?:- |Uhr bis )(\d\d:\d\d) Uhr", full.replace(".", ":"))
    if len(windows) == 2 and windows[0] != windows[1][::-1]:
        return None
    full = full.replace("mo. - sa., ", "Mo-Sa ").replace("weitere angefangen Stunde", "weitere angefangene Stunde")
    return re.sub(r" (?=(?:Nachttarif|Tagestarif [Ss]onn-|Tageshöchstsatz maximaler Tarif pro Tag) )", "; ", full)


def _site(site, raw, url, title, now, *, address=None):
    html = raw.decode("utf-8")
    text = operators.visible(raw)
    if title and not text.startswith(title + ", "):
        raise ValueError("Hüfner: falsches Parkhaus")
    route = re.findall(r'google\.de/maps/dir//[^"]+?/@(\d+\.\d+),(\d+\.\d+)\?hl=de', html)
    if len(route) != 1 or text.count("Routenplaner ") != 1:
        raise ValueError("Hüfner: unklare Zufahrt")
    lon, lat = map(float, route[0])
    address = address or site["daten"]["address"]
    heading = text.split("Routenplaner ")[1].split(" 0800")[0]
    if not _normalize(heading).endswith(_normalize(address)):
        raise ValueError("Hüfner: Adresse stimmt nicht überein")
    if distance(site, point(lat, lon)) > 60:
        raise ValueError("Hüfner: Zufahrt mehr als 60 m entfernt")
    row = {"id": site["id"], "quelle": url, "ts": now}
    if match := re.search(r'<span class="counter">(\d{1,4})</span> Stellplätze', html):
        row["stellplaetze_betreiber"] = int(match[1])
    if site["id"] in PFORZHEIM or site["id"] in ("parkapi:pforzheim:10", "parkapi:pforzheim:13"):
        expected = site["n"].strip().removeprefix("Pforzheim ").removeprefix("PS-Hüffner Parkhaus ")
        if (row.get("stellplaetze_betreiber") != site.get("cap") or
                title != "Parkhaus " + expected.removeprefix("Tiefgarage ")):
            raise ValueError("Hüfner: Pforzheimer Anlage nicht bestätigt")
        row["betreiberadresse"] = address
    if match := re.search(r"Einfahrtshöhe: (\d,\d\d) m", text):
        row["einfahrtshoehe"] = match[1] + " m"
    opening = operators._between(text, "Öffnungszeiten ", "Sonstige Hinweise")
    if opening.startswith("durchgehend geöffnet Ausfahrt durchgehend"):
        row["h"] = "24/7"
    elif match := re.match(r"((?:Mo - (?:Fr|Sa|So) \d\d:\d\d - \d\d:\d\d Uhr)"
                           r"(?: (?:Sa, )?So \d\d:\d\d - \d\d:\d\d Uhr)?) (?:Ausfahrt |Rolltor öffnet)", opening):
        row["h"] = hours.de_hours(match[1])
    if "Zugang nur" in text or "vorübergehend geschlossen" in text or "gesperrt" in text:
        row["q"] = 1
        row.pop("h", None)
        return row
    if "Tagestarif " in text and "Dauerparkplätze" in text:
        if price := _tariff(text):
            row["t"] = price
    if "betreiberadresse" in row and ("t" not in row or not row.get("h")):
        raise ValueError("Hüfner: Pforzheimer Kurzparktarif oder Öffnungszeit nicht eindeutig")
    return row


def _pforzheim(site, by_id):
    """Die korrigierte Postleitzahl braucht dieselbe Straße, Hausnummer, Anlage und Kapazität."""
    ident, name, street, postal, cap = PFORZHEIM[site["id"]]
    other = by_id.get("parkapi:pforzheim:" + ident)
    address = f"{street} {postal} Pforzheim"
    original = _normalize(site["daten"].get("address") or "")
    prefix = "Parkhaus " if ident == "8" else "Tiefgarage "
    if (not other or other.get("n") != prefix + name or other["daten"].get("address") != f"{prefix}{name} {address}"
            or site.get("n", "").strip() != "Pforzheim " + name or site.get("cap") != cap or other.get("cap") != cap
            or site["k"] != other["k"] or any(r.get("q") or r.get("f") != "yes" for r in (site, other))
            or distance(site, other) > 100):
        return None
    if original != _normalize(address) and (postal != "75175" or original != _normalize(f"{street} 75157 Pforzheim")):
        return None
    return address


def _address(site, by_id):
    if site["id"] in PFORZHEIM:
        return _pforzheim(site, by_id)
    if site["src"] == "parkapi:huefner":
        return site["daten"].get("address")
    if site["id"] == "parkapi:pforzheim:13" and site.get("n") == "PS-Hüffner Parkhaus Alfons-Kern-Schule":
        return (site["daten"].get("address") or "").removeprefix(site["n"] + " ")
    return None


def _merge_pforzheim(site, by_id, osm):
    """Die zweite Standortquelle darf nur als Alias dienen, wenn auch ihr eigener Punkt passt."""
    ident = site["id"]
    if ident not in PFORZHEIM and ident != "parkapi:pforzheim:10":
        return
    if ident == "parkapi:pforzheim:10":
        other = by_id["parkapi:huefner:28"]
    else:
        other = by_id["parkapi:pforzheim:" + PFORZHEIM[ident][0]]
    for alias in (other, *osm):
        if distance(site, alias) > 60 or alias.get("q") or alias.get("f") != "yes" or any(
                k in alias for k in ("c", "cc", "fc", "t")):
            continue
        if alias is not other:
            if ident == "parkapi:huefner:24" and alias["id"] == "osm:node/3310042692":
                if alias.get("n") != "Parkhaus Bertha-Benz-Halle" or alias["tags"].get("addr:street") != "Kiehnlestraße":
                    continue
            elif ident == "parkapi:huefner:26" and alias["id"] == "osm:way/28471781":
                if alias.get("n") != "Parkhaus am Bahnhof" or alias.get("cap") != site["cap"]:
                    continue
            else:
                continue
        for field in ("m", "pr"):
            if field in alias:
                site.setdefault(field, alias[field])
        alias.update(nur_details=True, site_id=ident)
        site["site_id"] = ident


def collect(sources, get, mb, tariff_data, stats, *, osm=()):
    """Verzeichnis und Detailseiten anhand der amtlichen Adresse und der Zufahrt verbinden."""
    managed = {key for e in tariff_data["tarife"] + tariff_data["nur_id"] for key in e["ids"]}
    by_city = defaultdict(list)
    by_id = {r["id"]: r for r in mb}
    pf_osm = [r for r in osm if r["id"] in ("osm:node/3310042692", "osm:way/28471781")]
    for row in mb:
        if row["id"] in managed:
            continue
        address = _address(row, by_id) or ""
        if match := re.search(r"(?:,|\s)\s*\d{5}\s+([^,]+)$", address):
            # Der Stadttheater-Punkt der Stadt liegt an der bestätigten Einfahrt.
            if row["id"] == "parkapi:huefner:28":
                row = by_id["parkapi:pforzheim:10"]
            by_city[_normalize(match[1])].append((row, address))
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
        for site, address in sites:
            key = _normalize(address)
            options = links.get(key, [])
            if len(options) != 1 and links:
                continue
            if not links and key not in _normalize(operators.visible(raw)):
                continue
            url, title = options[0] if options else (place["url"], None)
            label = "huefner:" + site["id"].removeprefix("parkapi:").removeprefix("huefner:")

            def read():
                page = get(url) if title else raw
                try:
                    return [_site(site, page, url, title, stamp(sources.clock()), address=address)]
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
            for field in ("einfahrtshoehe", "stellplaetze_betreiber", "betreiberadresse"):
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
                _merge_pforzheim(site, by_id, pf_osm)
            classify(site)
