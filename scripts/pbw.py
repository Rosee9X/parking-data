"""Öffentliche Kurzparkangebote aus dem Betreiberverzeichnis Baden-Württembergs."""
import json
import re
from datetime import datetime
from html import unescape

from . import hours
from .common import cents, classify, conflict, distance, point, stamp
from .sources import check_count
from .tariffs import BERLIN

URL = "https://www.pbw.de/parken"
META = {"anbieter": "Parkraumgesellschaft Baden-Württemberg mbH", "link": URL}
EURO = r"(\d{1,3},\d\d) ?€"
INTERVAL = r"(?:[1-9]\d? (?:Minuten|Min\.|Stunden|Std\.)|Stunde|Std\.)"
START = rf"(?:je angefangene {INTERVAL}|je 60 Min\.|bis 2 Stunden|Die ersten 30 Minuten|"
START += r"1\. angefangene (?:30 Minuten|Stunde)|1\. Stunde|erste angefangene Stunde|Tagesticket pauschal|Tagespauschale:?|"
START += r"1\.- 3\. angefangene Stunde je)"
SUPPLEMENT = (r"(?:2\. angefangene 30 Minuten|je(?:de)? weitere angefangene Stunde|"
              r"Tageshöchstsatz:?(?: max\.)?|Tagesmaximum \(pro angefangener Kalendertag\)|"
              r"Tageshöchstsatz \((?:Mo ?- ?So, )?24 Stunden\) max\.|Tagestarif \((?:Mo - ?Sa, )?24 Stunden\) max\.|"
              r"24 Stunden max\.|Samstag und Sonntag Tageshöchstsatz|Sonn- und feiertags Tageshöch?satz|"
              r"(?:Abend-?tarif|Wochenendtarif|Feiertagstarif) ?\([^()]{1,42}\):?(?: max\.| pauschal)?|"
              r"Sonn(?:- und |-\s*/\s*)(?:Feiertagstarif|Feiertag|feiertags)(?: \([^()]{1,36}\))?(?: max\.)?|"
              r"Samstags-, Sonntags- und Feiertagstarif max\.|Wochenticket:?|Monatsticket:?|"
              r"[1-9]\d? (?:aufeinanderfolgende )?Tage:?|Tageskarte zum beliebigen Ein- & Ausfahren pauschal|"
              r"Tageskarte \(zum mehrfachen Ein-/ Ausfahren\)|"
              r"rabattierter Tageshöchstsatz für Landesbeschäftigte und Schöffen)")
DISCOUNT = (r"\(1\. Stunde frei(?:, Thermalbadbesucher 1\. - 3\. Stunde frei)?\)|"
            r"\(Palais Thermal Besucher 1\. - 3\. Stunde frei, danach jede angefangene Stunde " + EURO + r"\)|"
            r"\(Besucher der Therme parken nach Rabattierung die ersten 12 Stunden kostenlos\)")
RESTRICTION = re.compile(r"kein öffentliches Kurzparken|nur für (?:berechtigte|dienstliche|angemeldete)|"
                         r"Kurz(?:zeit)?parken für angemeld|nur für Beschäftigte|Parkerlaubnis|Kombiticket|"
                         r"nur Dauerparker|reserviert für Dauerparker", re.I)


def _text(value):
    """HTML-Links der Bezahl- und Buchungsdienste nie in die Daten übernehmen."""
    if not isinstance(value, str):
        raise ValueError("PBW: Textfeld fehlt")
    return " ".join(unescape(re.sub(r"<[^>]*>", "", value)).split())


def _lines(values):
    if not isinstance(values, list):
        raise ValueError("PBW: Textliste fehlt")
    result = []
    for value in values:
        if text := _text(value):
            result.extend(re.split(r"(?<=€)(?=Tageshöchstsatz \()", text))
    return result


def _opening(row, items):
    normal, charged = [], []
    for line in items:
        if line.startswith("Dauerparker:"):
            break
        if line.startswith("Entgeltpflichtiges Parken "):
            charged.append(line.removeprefix("Entgeltpflichtiges Parken "))
        else:
            normal.append(line)
    spec = "; ".join(normal)
    spec = re.sub(r"Sonn-/Feiertags geschlossen", "PH off", spec, flags=re.I)
    spec = re.sub(r"\(?(?:feiertags geschlossen|außer feiertags)\)?", "PH off", spec, flags=re.I)
    for name in ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"):
        spec = spec.replace(name, name[:2])
    if re.fullmatch(r"täglich 24 ?h|täglich 24/7", spec, re.I):
        row["h"] = "24/7"
    elif opening := hours.de_hours(spec):
        row["h"] = opening
    elif spec:
        row["q"] = 1
    if charged:
        spec = hours.de_hours(charged[0].replace("Montag", "Mo").replace("Freitag", "Fr"))
        if len(charged) == 1 and spec:
            row["fc"] = "yes @ (" + spec + ")"
            row.update(preisquelle=row["quelle"], preisstand=row["ts"])
        else:
            row["q"] = 1


def _tariff(row, items):
    """Bewahrt die Betreiberbedingungen im Text. Keine Umdeutung eines Tageslimits in 24 Stunden."""
    lines = []
    initial = None
    for index, line in enumerate(items):
        if line.startswith("Entgeltpflichtiges Parken ") and "fc" in row:
            if hours.de_hours(line[len("Entgeltpflichtiges Parken "):].replace("Montag", "Mo").replace("Freitag", "Fr")) != row["fc"][7:-1]:
                raise ValueError("PBW: widersprüchliche Gebührenzeiten")
            continue
        if line == "Nutzen Sie unseren kostenlosen digitalen Parkservice.":
            # Der kostenlose Dienst ist die Rechnungsabwicklung. Weitere Gebühren dürfen nicht verloren gehen.
            if items[index + 1:index + 2] != ["So einfach geht´s:"] or any(
                    "€" in item or re.search(r"\bEUR\b", item) for item in items[index + 1:]):
                return
            break
        if line.startswith(("Für berechtigte Nutzergruppen ", "Für berechtigte Landesbedienstete ",
                            "Nur für berechtigte Nutzergruppen ", "Tagesparken ist ein Vorteils-Tarif ")):
            # Vergünstigungen sind ein eigener Vertrag. Keine Weitergabe an Kurzparker.
            break
        if line.startswith(("Bequem vor Ausfahrt bezahlen:", "Bezahlung bis 48h nachträglich ",
                            "Ausgefahren ohne zu bezahlen? Externer Link zur Online-Bezahlung ",
                            "Quittung vergessen?", "Externer Link ", "Alle Preisangaben inkl.",
                            "alle Preisangaben inkl.")):
            continue
        if line in ("Pauschale", "Pauschale:", "Pauschalen", "Pauschalen:", "Zeitkarten", "Zeitkarten:",
                    "Zeitkarten für aufeinanderfolgende Tage:", "Zeitkarten (Mehrtages-/ Wochenkarten):",
                    "Zeitkarten (Mehrtages-/ Wochenkarten)", "Zeitkarten (Wochen-/Monatskarten)"):
            continue
        if line == "Weitere Tarife über die vParken-App:" and initial is not None:
            lines.append(line)
            continue
        if "Weitere Tarife über die vParken-App:" in lines:
            if line == "Zeitkarten für aufeinander folgende Tage:":
                continue
            if line == "Vorteilstarif für berechtigte Nutzergruppen über die vParken-App":
                break
        if line == "Parktickets im gegenüberliegenden Parkhaus Vital Therme P2 bezahlen" and not lines:
            row["zahlung"] = line
            continue
        if line == "Spartarif: Montags bis Freitags (außer Feiertage) 7-11 Uhr" and initial is not None:
            lines.append(line)
            continue
        if limit := re.fullmatch(r"(?:Höchstparkdauer:?|maximale Parkdauer|Max\. Parkdauer für) "
                                 r"(\d+) (Min\.|Minuten|Stunden|Std\.?)", line, re.I):
            minutes = int(limit[1]) * (1 if limit[2].lower().startswith("min") else 60)
            if not 0 < minutes <= 43200 or "m" in row:
                raise ValueError("PBW: widersprüchliche Höchstdauer")
            row["m"] = f"{minutes} minutes"
            continue
        if initial is not None and re.fullmatch(r"\(Ausfahrt innerhalb von [1-9]\d? Minuten nach Einfahrt kostenlos\)", line):
            lines.append(line)
            continue
        if initial is not None and (discount := re.fullmatch(DISCOUNT, line)):
            if discount[1] and not 0 < cents(discount[1]) <= initial:
                return
            lines.append(line)
            continue
        pattern = START if not lines else SUPPLEMENT
        if lines and lines[0].startswith("Die ersten 30 Minuten"):
            pattern += r"|Je angefangene Stunde"
        if lines and lines[0].startswith("je angefangene 12 Minuten"):
            pattern += r"|60 Minuten"
        if lines and lines[-1].startswith("Spartarif:"):
            pattern = r"je angefangene Stunde"
        match = re.fullmatch("(?:" + pattern + ") " + EURO, line, re.I)
        if not match:
            return
        amount = cents(match[1])
        if amount <= 0:
            return
        if initial is None:
            initial = amount
        elif line.startswith(("Tageshöchstsatz", "Tagesmaximum", "Tagestarif", "24 Stunden max.")) and amount < initial:
            raise ValueError("PBW: Tageshöchstsatz unter dem Anfangspreis")
        lines.append(line)
    if not lines or lines[-1].startswith(("Spartarif:", "Weitere Tarife über")) or row.get("q") or row.get("nur_details"):
        return
    if len(lines) == 1 and "m" not in row and not lines[0].startswith(("Tagespauschale", "Tagesticket")):
        return
    row.update(t="; ".join(lines), preisquelle=row["quelle"], preisstand=row["ts"])
    if row.get("zahlung"):
        row["t"] += "; " + row["zahlung"]
    if "fc" not in row:
        row["f"] = "yes"


def _site(site, now):
    ident, name, address = site["id"], site["name"].strip(), site["address"]
    url = f"{URL}/detail/{ident}"
    if site["link"] != url or not name or not re.fullmatch(r"\d{5}", address["postal_code"]):
        raise ValueError("PBW: unbestätigte Anlagen-ID")
    if type(site["is_locked"]) is not bool or type(site["count_total"]) is not int or site["count_total"] < 0:
        raise ValueError("PBW: unplausible Kapazität")
    lat, lon = site["geo"]["lat"], site["geo"]["lng"]
    if not (47.4 <= lat <= 49.9 and 7.3 <= lon <= 10.7):
        raise ValueError("PBW: Standort außerhalb des Einzugsgebiets")
    street = address["street"]
    city = address["city"].strip()
    if not street or not city:
        raise ValueError("PBW: Adresse unvollständig")
    rates = _lines(site.get("parking_rates_short_term", []))
    opening = _lines(site["opening_hours"])
    notices = _lines(site["comment"]) + _lines(site["additional_info"])
    row = {**point(lat, lon), "id": f"pbw:{ident}", "n": name, "s": street, "ort": city,
           "k": "multi-storey" if name.startswith(("Parkhaus ", "Parkgarage ")) else "surface",
           "src": "pbw", "ts": stamp(now), "quelle": url, "cap": site["count_total"],
           "adresse": f"{street}, {address['postal_code']} {city}", "oeffnungszeiten_original": opening,
           "kurzparktarif": rates, "hinweise": notices}
    if name.startswith("P+R"):
        row["pr"] = 1
    height = site.get("entry_height")
    if type(height) is int and 100 <= height <= 600:
        row["einfahrtshoehe_cm"] = height
    if site.get("count_e_charging"):
        row["ladepunkte"] = site["count_e_charging"]
    text = " ".join(opening + rates[:1] + notices)
    date = now.astimezone(BERLIN).date()
    restrictions = []
    for notice in notices:
        scheduled = re.match(r"(?:>> )?Ab dem (\d\d\.\d\d\.\d{4}) ist der Parkplatz aufgrund von "
                             r"Sanierungsarbeiten geschlossen\.", notice)
        if scheduled:
            closed = datetime.strptime(scheduled[1], "%d.%m.%Y").date()
            row["gesperrt_ab"] = closed.isoformat()
            if date < closed:
                continue
        restrictions.append(notice)
    if (site["is_locked"] or not row["cap"] or RESTRICTION.search(text) or
            (rates and rates[0].startswith(("Für berechtigte", "Tagesparken ist ein Vorteils-Tarif"))) or
            set(site.get("admission_types", [])) & {"Mitarbeiterausweis", "Schlüssel"} or
            re.search(r"gesperrt|geschlossen|nicht zur Verfügung", " ".join(restrictions), re.I)):
        row.update(q=1, nur_details=True)
    for start in re.findall(r"Bewirtschaftungs(?:beginn|start): (\d\d\.\d\d\.\d{4})", text):
        if datetime.strptime(start, "%d.%m.%Y").date() > date:
            row.update(q=1, nur_details=True)
    if not row.get("nur_details"):
        _opening(row, opening)
        if any("nur für" in line.lower() and not line.startswith("Nur für berechtigte Nutzergruppen ")
               for line in rates):
            row["q"] = 1
        if not row.get("q"):
            try:
                _tariff(row, rates)
            except ValueError as error:
                conflict(row, str(error))
                row["q"] = 1
    classify(row)
    return row


def parse(raw, now):
    """Das strukturierte Verzeichnis enthält auch reine Dauerparkplätze. Nur Kurzparken veröffentlichen."""
    blocks = re.findall(r'<script class="js-parking-map-data" type="application/json">(.*?)</script>',
                        raw.decode("utf-8"), flags=re.S)
    if len(blocks) != 1:
        raise ValueError("PBW: Verzeichnis fehlt oder ist mehrdeutig")
    data = json.loads(blocks[0])
    ids = set()
    rows = []
    for site in data:
        if type(site["id"]) is not int or site["id"] <= 0 or site["id"] in ids:
            raise ValueError("PBW: doppelte oder ungültige Anlagen-ID")
        ids.add(site["id"])
        if type(site["is_short_term"]) is not bool:
            raise ValueError("PBW: Kurzparkerstatus unbekannt")
        if site["is_short_term"]:
            rows.append(_site(site, now))
    check_count("PBW/Öffnungszeiten", sum("h" in row for row in rows), 130)
    return rows


def _join(rows, mb):
    by_id = {row["id"]: row for row in rows}
    for api in mb:
        if api["src"] not in ("parkapi:pbw", "parkapi:stuttgart_carparks"):
            continue
        site = api["daten"]
        url = site.get("public_url") or ""
        if api["src"] == "parkapi:pbw":
            number = site["original_uid"]
            if url != "https://www.pbw.de/?menu=parkplatz-finder&search=*" + number:
                continue
        else:
            match = re.fullmatch(re.escape(URL) + r"/detail/(\d+)", url)
            if not match:
                continue
            number = match[1]
        row = by_id.get("pbw:" + number)
        if not row:
            continue
        if api["src"] == "parkapi:pbw":
            confirmed = api["n"].strip() == row["n"] and (site.get("address") or "").strip() == row["adresse"]
        else:
            confirmed = (site.get("address") == row["s"] or
                         not site.get("address") and api["n"] == row["s"]) and row["ort"] == "Stuttgart"
        if not confirmed or distance(row, api) > 40:
            for item in (row, api):
                conflict(item, "PBW: ID und Standort widersprechen sich")
                item["q"] = 1
            if confirmed:
                api["nur_details"] = True
            continue
        if api.get("f") == "no" or api.get("q") or api.get("preisstatus") == "Konflikt":
            conflict(row, "PBW: unklare Zufahrt oder abweichende Gebühren")
            row["q"] = 1
        api.update(nur_details=True, site_id=row["id"])
        row["site_id"] = row["id"]
        for k in ("i", "mb", "ty", "k"):
            if k in api:
                row[k] = api[k]


def _check_hospital(rows, osm):
    """Der PBW-Kartenpunkt für RKH Mühlacker liegt derzeit außerhalb des Klinikgeländes."""
    for row in rows:
        if row["id"] != "pbw:746":
            continue
        if row["ort"] == "Mühlacker" and any(
                other.get("tags", {}).get("operator") == "RKH Krankenhaus Mühlacker" and
                distance(row, other) <= 500 for other in osm):
            continue
        conflict(row, "PBW: Standort des RKH Mühlacker nicht am Klinikgelände bestätigt")
        row.update(q=1, nur_details=True)


def collect(sources, get, mb, stats, *, osm=()):
    rows = sources.store("pbw", lambda: parse(get(URL), sources.clock()), URL, baseline=162, metadata=META)
    if sources.status["pbw"]["status"] != "ok":
        for row in rows:
            conflict(row, "PBW-Betreiberstand nicht aktuell")
            row["q"] = 1
    _check_hospital(rows, osm)
    _join(rows, mb)
    stats["pbw"] = len(rows)
    stats["pbw_preise"] = sum(bool(r.get("t")) and not r.get("nur_details") for r in rows)
    stats["pbw_orte"] = len({r["ort"] for r in rows if not r.get("nur_details")})
    stats["pbw_gesperrt"] = sum(bool(r.get("nur_details")) for r in rows)
    return rows
