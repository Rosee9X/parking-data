"""APCOA in Baden-Württemberg: nur Kurzparktarife der bestätigten ParkAPI-Anlage."""
import json
import re
from collections import defaultdict
from xml.etree import ElementTree

from . import hours, operators
from .common import cents, classify, conflict, distance, point, stamp
from .sources import ChangedTariff

SITE = "https://www.apcoa.de/einmal-parken/standorte/"
SITEMAP = "https://www.apcoa.de/sitemap-type/pages/sitemap.xml"
DAYS = ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag")
WEEK = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
AMOUNT = r"(\d{1,3},\d\d) ?€"
# Gebührentexte mit "ab" sind Mindestpreise. Nur die vollständigen Regeltarife bekommen ein t.
BASIC = (r"(?:Je|Jede) angefangene (Stunde|45 Minuten):? " + AMOUNT)
FIRST = (r"(?:Die ersten 15 Minuten:? frei )?Die erste Stunde:? " + AMOUNT
         + r" Jede weitere angefangene Stunde:? " + AMOUNT)
STEPS = (r"(?:bis 15 Min\.: kostenfrei )?[Bb]is 30 (?:Min\.|Minuten): " + AMOUNT
         + r" [Bb]is 60 (?:Min\.|Minuten): " + AMOUNT + r" [Jj]e(?:de)? weitere angefangene Stunde: " + AMOUNT)
CLINIC = (r"bis 15 Minuten: kostenlos bis 45 Minuten: " + AMOUNT
          + r" jede weitere angefangenen 45 Min\.: " + AMOUNT)
FOUR = r"Bis 4 Stunden \(je angefangene Stunde\): " + AMOUNT + r" Je weitere angefangene Stunde: " + AMOUNT
SECOND = r"Erste Stunde: " + AMOUNT + r" Zweite Stunde: " + AMOUNT + r" Jede weitere angefangene Stunde: " + AMOUNT
NIGHT = (r"(?:Abendtarif \(von 19:00 bis 06:00 Uhr\):|Abendtarif: von 19:00 bis 06:00 Uhr:?|"
         r"Abendtarif \(19\.00-06\.00 Uhr\):) max\. " + AMOUNT
         + r"(?: Sonn- und Feiertage: max\. " + AMOUNT + r")?")
GUEST = (r"Nachttarif \(So-Fr, 19:00 - 06:00 Uhr\) Max\. " + AMOUNT
         + r" Nachttarif \(Samstag 19:00 - 24:00 Uhr\) Max\. " + AMOUNT
         + r" Sonn- und Feiertag Max\. " + AMOUNT + r" GD-Chip zur Zahlung möglich\.")


def catalog(raw):
    """In der Sitemap nur externe Links des Betreibers mit genau zwei Pfadsegmenten zulassen."""
    root = ElementTree.fromstring(raw)
    if not root.tag.endswith("}urlset"):
        raise ValueError("APCOA: Standortverzeichnis fehlt")
    result = []
    for loc in root.findall("{*}url/{*}loc"):
        url = loc.text or ""
        if re.fullmatch(re.escape(SITE) + r"[a-z0-9-]+/[a-z0-9-]+", url):
            result.append({"id": url.removeprefix(SITE), "url": url})
    return result


def _link(row):
    """Die alte ParkAPI nennt /parken/ mit gemischter Schreibweise. Der neue Pfad muss im Verzeichnis stehen."""
    url = row["daten"].get("public_url") or ""
    if not url.startswith(("https://www.apcoa.de/parken/", SITE)):
        return None
    slug = url.removeprefix("https://www.apcoa.de/parken/").removeprefix(SITE).strip("/").casefold()
    return slug.replace("ä", "ae").replace("ö", "oe").replace("ü", "ue").replace("é", "e")


def _identity(row, raw, url):
    html = raw.decode("utf-8")
    blocks = re.findall(r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', html, re.S)
    matches = [obj for obj in map(json.loads, blocks)
               if isinstance(obj, dict) and "ParkingFacility" in obj.get("@type", ())]
    if len(matches) != 1:
        raise ValueError("APCOA: Standortdaten fehlen")
    facility = matches[0]
    address = facility["address"]
    street = address["streetAddress"]
    city = address["addressLocality"]
    name = facility["name"]
    expected = f"{street}, {address['postalCode']} {city}"
    ids = re.findall(r'\[carparkId\]" value="(\d+)"', html)
    geo = facility["geo"]
    loc = point(geo["latitude"], geo["longitude"])
    title = row["n"].removeprefix(city + ", ")
    if row["k"] == "underground":
        title = title.removeprefix("TG ")
    if (facility["url"] != url or ids != [row["daten"]["original_uid"]] or title != name
            or not row["n"].startswith(city + ", ")
            or expected != row["daten"].get("address") or address.get("addressCountry") != "DE"
            or distance(loc, row) > 20 or row.get("cap") != facility.get("maximumAttendeeCapacity")):
        raise ValueError("APCOA: Nummer, Name, Anschrift, Kapazität oder Standort weicht ab")
    text = operators.visible(raw)
    if expected not in text or not re.search(r"Parkplatzausstattung Gesamtplätze " + str(row["cap"]) + r"\b", text):
        raise ValueError("APCOA: Standort im sichtbaren Text nicht bestätigt")
    return facility, text


def _hours(text, rules):
    block = operators._between(text, "Geöffnet zum Ein- und Ausfahren ", "Parkplatzausstattung")
    table, _, note = block.partition(" Hinweise zu den Öffnungszeiten ")
    spans = re.findall(r"(\w+) (geschlossen|\d\d:\d\d - \d\d:\d\d)", table)
    if (tuple(day for day, _ in spans) != DAYS or
            " ".join(day + " " + span for day, span in spans) != table):
        raise ValueError("APCOA: Wochenplan unvollständig")
    if all(span == "geschlossen" for _, span in spans) or "vorübergehend geschlossen" in text.lower():
        return {"geschlossen": True}
    if note not in ("", "durchgehend geöffnet", "Entrance and exit only possible during opening hours.",
                    "Ausfahrt ist jederzeit möglich.", "Ab dem 05.04.25 wieder geöffnet!"):
        raise ValueError("APCOA: abweichender Zugangshinweis")
    result = []
    expected = []
    for i, (_, span) in enumerate(spans):
        name = "https://schema.org/" + WEEK[i]
        if span == "geschlossen":
            expected.append((name, "00:00", "00:00"))
            continue
        start, end = span.split(" - ")
        hours._clock(start)
        hours._clock(end, end=True)
        if start == end and start != "00:00":
            raise ValueError("APCOA: unklare Uhrzeit")
        if end != "00:00" and end < start:
            expected.extend([(name, start, "23:59"), ("https://schema.org/" + WEEK[(i + 1) % 7], "00:00", end)])
        else:
            expected.append((name, start, "23:59" if end == "00:00" else end))
        result.append((i, start, "24:00" if end == "00:00" else end))
    actual = [(rule["dayOfWeek"], rule["opens"], rule["closes"]) for rule in rules]
    if sorted(actual) != sorted(expected):
        raise ValueError("APCOA: Öffnungszeiten widersprüchlich")
    if len(result) == 7 and all(a == "00:00" and b == "24:00" for _, a, b in result):
        return {"h": "24/7"}
    if (len(result) > 1 and len({(a, b) for _, a, b in result}) == 1
            and [i for i, _, _ in result] == list(range(len(result)))):
        _, begin, end = result[0]
        return {"h": f"Mo-{hours.OSM[len(result) - 1]} {begin}-{end}"}
    return {"h": "; ".join(f"{hours.OSM[i]} {a}-{b}" for i, a, b in result)}


def _special(body):
    """Gemischte Gebühren und Freiminuten bleiben an ihr Zeitfenster gebunden."""
    money = r"(\d{1,3},\d\d) Euro"
    if match := re.fullmatch(r"Freiparkzeit 180 Minuten \(Mo-So 6:00 - 23:00 Uhr\): gratis "
                             r"Parkentgelte je angefangene Stunde: " + money + r" 24-Stunden-Höchstsatz: " + money
                             + r" Bei Verstoß gegen die AGB mind\.: " + money, body):
        first, cap, penalty = map(cents, match.groups())
        if not (0 < first <= cap and penalty > 0):
            raise ValueError("APCOA: unplausible Kondition")
        return {"t": body.split(" Bei Verstoß")[0], "erste_cent": first, "grenze_cent": cap,
                "grenze": "24 Stunden", "einheit": "Stunde", "freizeit": "Mo-Su 06:00-23:00", "freiminuten": 180}
    if match := re.fullmatch(r"Kostenpflichtig parken von Mo-Sa 8 - 22 Uhr 1\. Stunde: kostenlos "
                             r"jede weitere Stunde: " + money + r" Tagesmax\. " + money, body):
        first, cap = map(cents, match.groups())
        if not 0 < first <= cap:
            raise ValueError("APCOA: unplausible Kondition")
        return {"t": body, "erste_cent": first, "grenze_cent": cap, "grenze": "Tag", "einheit": "Stunde",
                "fc": "yes @ (Mo-Sa 08:00-22:00)", "freiminuten": 60}
    return None


def _regular(body):
    """Die Preistabelle enthält Tageshöchstsätze, Sonderkonditionen und gegebenenfalls Ticketverlust."""
    body = re.sub(r"^Kurzparker(?: \(Parktarife für Bereiche P2 und PH\))?:? ", "", body)
    body = body.replace("angefangeneStunde", "angefangene Stunde")
    if re.search(r"\bab(?: |:)", body, re.I):
        raise ValueError("APCOA: nur Mindestpreis")
    body = body.removesuffix(" Hinweis zum P1 Moxy: Möchten Sie das VIP-Parken nutzen? Dann fahren Sie bitte "
                            "über die Einfahrt des Parkhauses P1 in Metzingen. Dort gelangen Sie automatisch "
                            "zu einem separat beschrankten VIP-Bereich.")
    body = re.sub(r" FLOW Tarif die erste Stunde \d{1,3},\d\d €$", "", body)
    if " FLOW " in body:
        raise ValueError("APCOA: Kundentarif nicht eindeutig getrennt")
    special = re.search(r" (Ticketverlust|Parkscheinverlust|Verlorenes Ticket): " + AMOUNT, body)
    if special:
        if cents(special[2]) <= 0:
            raise ValueError("APCOA: ungültiger Ticketverlust")
        body = body[:special.start()] + body[special.end():]
    body = body.replace("Abendtarif 18.00 - 03.00 Uhr: ", "Abendtarif 18:00 - 03:00 Uhr: ")
    body = re.sub(r"(?<=\d)€", " €", body).replace("00:00 - 06:00", "00:00-06:00")
    first_part, sep, remainder = body.partition(" Tagesmax.: ")
    if not sep or " Tagesmax.: " in remainder:
        raise ValueError("APCOA: Tagesgrenze fehlt")
    summary = re.fullmatch(AMOUNT + r"(?: (.+))?", remainder)
    if not summary:
        raise ValueError("APCOA: unvollständiges Tagesmaximum")
    cap = cents(summary[1])
    extras = summary[2]
    allowed = (NIGHT, GUEST, r"Nachttarif \(00:00-06:00 Uhr\): " + AMOUNT,
               r"Veranstaltungstarif \(18-6 Uhr\): max\. " + AMOUNT + r" Sonntags: max\. " + AMOUNT,
               r"Kinotarif \(Rabattierung im Kino\) bis 5 Stunden: " + AMOUNT)
    if extras and not any(re.fullmatch(pattern, extras) for pattern in allowed):
        raise ValueError("APCOA: unbekannte Sonderregel")
    if (evening := re.fullmatch(BASIC + r" Abendtarif 18:00 - 03:00 Uhr: " + AMOUNT, first_part)):
        unit = evening[1]
        base = [cents(evening[2])]
    elif match := re.fullmatch(BASIC, first_part):
        unit = match[1]
        base = [cents(match[2])]
    elif match := re.fullmatch(STEPS + r"(?: Erlebnispauschale: " + AMOUNT + r")?", first_part):
        unit = "30 Minuten"
        base = [cents(x) for x in match.groups() if x]
        if base[1] < base[0]:
            raise ValueError("APCOA: widersprüchliche Zeitstufen")
    elif match := re.fullmatch(CLINIC, first_part):
        unit = "45 Minuten"
        base = list(map(cents, match.groups()))
    else:
        matches = [re.fullmatch(pattern, first_part) for pattern in (FIRST, FOUR, SECOND)]
        match = next((x for x in matches if x), None)
        if not match:
            raise ValueError("APCOA: Tarifaufbau geändert")
        unit = "Stunde"
        base = list(map(cents, match.groups()))
    if not all(0 < cents(x) <= cap for x in re.findall(AMOUNT, body)) or not all(0 < x <= cap for x in base):
        raise ValueError("APCOA: Beträge widersprüchlich")
    rule = {"t": body, "erste_cent": base[0], "grenze_cent": cap, "grenze": "Tag", "einheit": unit}
    if "15 Minuten: kostenlos" in body or "Die ersten 15 Minuten" in body or "bis 15 Min.: kostenfrei" in body:
        rule["freiminuten"] = 15
    return rule


def _tariff(text, facility):
    """Website, Kurzparkstaffel und Preisbereich im strukturierten Datensatz müssen übereinstimmen."""
    body = operators._between(text, "Preise und Bezahlmethode Parktarife ",
                              "Bezahlmöglichkeiten" if "Bezahlmöglichkeiten" in text else "Komfortabel parken & sparen")
    tariff = _special(body) or _regular(body)
    advertising = operators._between(text, "Preise und Bezahlmethode pro ", "Preise und Bezahlmethode Parktarife ")
    header = re.fullmatch(r"(Stunde|30 Minuten|45 Minuten) ab " + AMOUNT + r" pro Tag bis " + AMOUNT, advertising)
    summary = re.fullmatch(r"(\d{1,3}(?:\.\d{1,2})?) EUR pro (Stunde|30 Minuten|45 Minuten), "
                           r"(\d{1,3}(?:\.\d{1,2})?) EUR pro Tag", facility["priceRange"])
    expected = (tariff["einheit"], tariff["erste_cent"], tariff["grenze_cent"])
    if (not header or not summary or (header[1], cents(header[2]), cents(header[3])) != expected
            or (summary[2], cents(summary[1]), cents(summary[3])) != expected):
        raise ValueError("APCOA: Preisübersicht und Kurzparktarif widersprechen sich")
    return tariff


def site(row, raw, url, now):
    facility, text = _identity(row, raw, url)
    data = {"id": row["id"], "ts": now, "quelle": url, "standort": _location(row)}
    if "vorübergehend geschlossen" in text.lower() or "dauerhaft geschlossen" in text.lower():
        data.update(geschlossen=True)
        return data
    data.update(_hours(text, facility["openingHoursSpecification"]))
    if data.get("geschlossen"):
        return data
    if match := re.search(r"Durchfahrtshöhe Max\. (\d,\d\d)m", text):
        data["einfahrtshoehe"] = match[1] + " m"
    if re.search(r"Separates Ticket für Nachtzugang|nur für (?:Kunden|Mitarbeiter|Dauerparker)|gesperrt", text, re.I):
        data.update(q=1, hinweis="APCOA: Nutzung oder Zugang eingeschränkt")
        data.pop("h", None)
        return data
    if "Parktarife " not in text and not facility.get("priceRange"):
        data["hinweis"] = "APCOA: kein veröffentlichter Tarif"
        return data
    try:
        regular = _tariff(text, facility)
        data["t"] = regular.pop("t")
        if "fc" in regular:
            data["fc"] = regular.pop("fc")
        data["tarifdetails"] = regular
    except ValueError as error:
        data["hinweis"] = str(error)
    return data


def _location(row):
    return [row["id"], row["n"], row["k"], row.get("cap"), row["a"], row["o"], row["daten"].get("address")]


def _apply(row, rule, info):
    if info.get("geschlossen"):
        row.update(nur_details=True, q=1, hinweis="APCOA: geschlossen", betreiberseite=info["url"],
                   betreiberstand=info["geschlossen_seit"])
        row.pop("h", None)
        conflict(row, "APCOA: Wiedereröffnung noch nicht bestätigt")
        return
    if info["status"] != "ok":
        if info["status"] == "pruefen" or info.get("zugang_unklar"):
            row.pop("h", None)
            row["q"] = 1
            conflict(row, "APCOA: Zugang oder Anlage nicht eindeutig bestätigt")
        return
    row.update(betreiberseite=rule["quelle"], betreiberstand=rule["ts"])
    if rule.get("hinweis"):
        row["hinweis"] = rule["hinweis"]
    if rule.get("q"):
        row["q"] = 1
        row.pop("h", None)
    if rule.get("h"):
        row["h"] = rule["h"]
    if rule.get("einfahrtshoehe"):
        row["einfahrtshoehe"] = rule["einfahrtshoehe"]
    if (rule.get("t") or rule.get("hinweis") == "APCOA: nur Mindestpreis") and row.get("f") == "no":
        row["q"] = 1
        conflict(row, "APCOA: Gratisangabe widerspricht dem Betreiber")
        return
    if rule.get("t") and any(k in row for k in ("c", "cc", "fc", "t")):
        row["q"] = 1
        conflict(row, "APCOA: Gebührenangaben nicht eindeutig")
        return
    if rule.get("t") and not row.get("q") and row.get("f") == "yes":
        row.update(t=rule["t"], preisquelle=rule["quelle"], preisstand=rule["ts"],
                   tarifdetails=rule["tarifdetails"])
        if rule.get("fc"):
            row["fc"] = rule["fc"]
            row.pop("f")
    classify(row)


def _read(sources, get, row, key, url):
    def load():
        raw = get(url)
        try:
            return [site(row, raw, url, stamp(sources.clock()))]
        except (ValueError, KeyError, TypeError, IndexError, AttributeError) as error:
            raise ChangedTariff(str(error)) from error

    result = sources.store(key, load, url)
    info = sources.status[key]
    rule = result[0] if result else {}
    previous = sources.previous.get(key, {})
    if info["status"] == "ok" and rule["standort"] != _location(row):
        info.update(status="pruefen", error="APCOA: Standort im Wiederholungslauf geändert")
    if rule.get("geschlossen"):
        info.update(geschlossen=True, geschlossen_seit=previous.get("geschlossen_seit", rule["ts"]))
    elif previous.get("geschlossen") and (info["status"] != "ok" or not rule.get("h")):
        info.update(geschlossen=True, geschlossen_seit=previous["geschlossen_seit"])
    if rule.get("q") or info["status"] == "pruefen" or (info["status"] != "ok" and previous.get("zugang_unklar")):
        info["zugang_unklar"] = True
    if info["status"] == "ok" and rule.get("hinweis") and rule["hinweis"] not in (
            "APCOA: nur Mindestpreis", "APCOA: kein veröffentlichter Tarif"):
        info.update(abweichung=True, error=rule["hinweis"])
    return rule


def _merge_city(row, city_rows, stats):
    """Ein städtischer Link auf genau dieselbe Anlage ist ein zweiter Standortbeleg."""
    if len(city_rows) != 1 or row.get("q") or row.get("nur_details"):
        return
    alias = city_rows[0]
    if (alias.get("q") or alias.get("nur_details") or alias.get("f") != "yes"
            or any(k in alias for k in ("c", "cc", "fc", "t", "m", "mc"))
            or alias["k"] != row["k"] or alias.get("cap") != row.get("cap")
            or alias.get("h") != row.get("h") or distance(row, alias) > 40):
        return
    street = row["daten"]["address"].split(",")[0]
    if street.casefold() != (alias["daten"].get("address") or "").casefold():
        return
    alias.update(nur_details=True, site_id=row["id"])
    stats["aliases"] = stats.get("aliases", 0) + 1


def collect(sources, get, mb, tariff_data, stats):
    """Seitendaten nur mit der entsprechenden ParkAPI-ID verbinden. Keine Übertragung an Nachbaranlagen."""
    managed = {key for e in tariff_data["tarife"] + tariff_data["nur_id"] for key in e["ids"]}
    candidates = defaultdict(list)
    city_rows = defaultdict(list)
    # Auch ein Ausfall der ParkAPI oder der Sitemap darf eine bekannte Sperrung nicht aufheben.
    for key, old in sources.previous.items():
        if not key.startswith("apcoa:") or not (old.get("geschlossen") or old.get("zugang_unklar")):
            continue
        info = {"url": old["url"], "checked": stamp(sources.clock()), "count": 0, "status": "fehlend",
                "error": "Zugang noch nicht bestätigt"}
        info.update({k: old[k] for k in ("geschlossen", "geschlossen_seit", "zugang_unklar") if k in old})
        sources.status[key] = info
    for row in mb:
        if row["src"] == "parkapi:stuttgart_carparks":
            city_rows[row["daten"].get("public_url")].append(row)
        if row["src"] != "parkapi:apcoa" or row["id"] in managed:
            continue
        if not (row["daten"].get("official_region_code") or "").startswith("08") or not row["daten"].get("address"):
            continue
        link = _link(row)
        if not link or re.search(r"flughafen|messe-stuttgart|hotel|airport", link):
            continue
        candidates[link].append(row)
    stats["apcoa_preise"] = stats["apcoa_anzahl"] = stats["apcoa_gesperrt"] = 0
    pages = []
    checked = {}
    if candidates:
        pages = sources.store("apcoa", lambda: catalog(get(SITEMAP)), SITEMAP, baseline=300,
                              metadata={"anbieter": "APCOA"})
        if sources.status["apcoa"]["status"] != "ok":
            pages = []
    for page in pages:
        matches = candidates.get(page["id"], ())
        if len(matches) != 1:
            continue
        row = matches[0]
        key = "apcoa:" + row["daten"]["original_uid"]
        url = page["url"]
        checked[key] = _read(sources, get, row, key, url)
    for row in mb:
        if row["src"] != "parkapi:apcoa" or row["id"] in managed:
            continue
        key = "apcoa:" + row["daten"]["original_uid"]
        info = sources.status.get(key)
        if not info:
            continue
        _apply(row, checked.get(key, {}), info)
        if info.get("geschlossen"):
            stats["apcoa_gesperrt"] += 1
        if info["status"] == "ok":
            stats["apcoa_anzahl"] += 1
            _merge_city(row, city_rows[info["url"]], stats)
            if row.get("t") and row.get("preisquelle") == info["url"]:
                stats["apcoa_preise"] += 1
