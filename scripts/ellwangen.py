"""Ellwangen: städtische Kurzparkregeln mit der jeweiligen ParkAPI-Anlage abgleichen."""
import re
from datetime import date
from html import unescape

from . import operators
from .common import cents, classify, conflict, distance, stamp
from .sources import ChangedTariff

URL = "https://www.ellwangen.de/buerger/rathaus-service/parken"
CITY = "ellwangen:stadt"
AREA = "081365003019"
# ParkAPI-IDs und Nummern der Stadt stimmen bei P1 nicht überein.
NUMBERS = {"0": 1, **{str(i): i for i in range(2, 15)}}
LIMITED = {1: date(2026, 4, 7), 3: date(2026, 4, 6)}
WEEK = "Mo-Fr 09:00-17:00; PH off"
WEEKEND = "Mo-Fr 09:00-17:00; Sa 09:00-12:00; PH off"
# Ältere OSM-Angaben widersprechen den städtischen Nutzungsbedingungen. Nur sperren, keine Preise übertragen.
CHECK_FREE = {"osm:way/217333533", "osm:way/1333733199", "osm:way/1140285846", "osm:way/258259452",
              "osm:way/42152190", "osm:way/42152194", "osm:way/256433293"}
HOURS = "Öffnungszeiten/Parkdauer - 24/7 geöffnet - "
DURATION = "maximale Parkdauer im Zeitraum von Montag - Freitag, 09:00 - 17:00 Uhr"
SATURDAY = " sowie Samstag, 09:00 - 12:00 Uhr"
PAID = "gebührenpflichtig an Werktagen - Montag bis Freitag, 09:00 Uhr bis 17:00 Uhr"


def _tariff(text, steps, free):
    """Nur die tatsächlich ausgewiesenen Stufen und den Tageshöchstsatz übernehmen."""
    amounts = re.findall(r"(\d+(?:,5)?) Stunden?: (\d+,\d\d) €", text)
    if [n for n, _ in amounts] != steps or not amounts:
        raise ValueError("Ellwangen: Preisstaffel geändert")
    labels = [f"{n} Stunde{'n' if n != '1' else ''}: {amount} €" for n, amount in amounts]
    prefix = free + " " if free else ""
    cap = re.search(r" - Tageshöchstsatz: (\d+,\d\d) €$", text)
    if not cap or text != prefix + " ".join(labels) + " - Tageshöchstsatz: " + cap[1] + " €":
        raise ValueError("Ellwangen: Gebühren unvollständig")
    values = [cents(amount) for _, amount in amounts]
    if min(values) <= 0 or sorted(values) != values or values[-1] > cents(cap[1]):
        raise ValueError("Ellwangen: Gebühren widersprechen sich")
    minutes = [int(n.split(",")[0]) * 60 + (30 if n.endswith(",5") else 0) for n in steps]
    return {"t": text, "tarifdetails": {"stufen_min_cent": [[m, n] for m, n in zip(minutes, values)],
                                        "grenze_cent": cents(cap[1]), "grenze": "Tag"}}


def _rule(number, text):
    opening, fees = text.split(" Gebühren ", 1)
    if not opening.startswith(HOURS):
        raise ValueError("Ellwangen: Öffnung geändert")
    if number in (5, 9, 10):
        if opening != HOURS + DURATION + SATURDAY + ": 2 Stunden" or fees != "gebührenfrei mit Parkscheibe":
            raise ValueError("Ellwangen: Parkscheibenregel geändert")
        return {"f": "no", "d": 1, "mc": f"120 minutes @ ({WEEKEND})", "parkscheibe_zeit": WEEKEND}
    prices, sep, _ = fees.partition(" - Zahlungsoptionen:")
    if not sep:
        raise ValueError("Ellwangen: Preisabschnitt fehlt")
    if number == 14:
        if opening != HOURS + "keine Begrenzung der Parkdauer" or not prices.startswith("- gebührenpflichtig "):
            raise ValueError("Ellwangen: Parkhaus Tegut geändert")
        tariff = _tariff(prices.removeprefix("- gebührenpflichtig "), list("12345678"), "bis 0,5 Stunden: gebührenfrei")
        tariff["tarifdetails"]["freiminuten"] = 30
        return tariff
    if number == 2:
        if not opening.startswith(HOURS + DURATION + ": 8 Stunden Anfahrt ") or "Freigasse 3" not in opening:
            raise ValueError("Ellwangen: Parkpalette geändert")
        if ("ersten zwei Stunden mit Parkschein gebührenfrei" not in prices
                or "Samstags und sonntags" not in prices or "zwischen 17:00 Uhr und 09:00 Uhr" not in prices
                or prices.count(PAID) != 1):
            raise ValueError("Ellwangen: Freiticket unklar")
        body = prices.split(PAID + " ")[1]
        tariff = _tariff(body, ["2,5", "3", "3,5", "4", "5", "6", "7", "8"], "bis 2 Stunden: gebührenfrei")
        tariff["t"] = "Mit Parkschein, Mo-Fr 09:00-17:00, außer Feiertagen. " + tariff["t"]
        tariff.update(fc=f"yes @ ({WEEK})", mc=f"480 minutes @ ({WEEK})", freiticket={"minuten": 120})
        return tariff
    long = number in (12, 13)
    duration = ": 4 Stunden" if long else ": 1,5 Stunden"
    if opening != HOURS + DURATION + SATURDAY + duration:
        raise ValueError("Ellwangen: Höchstdauer geändert")
    prefix = "- " + PAID + SATURDAY + " "
    if not prices.startswith(prefix):
        raise ValueError("Ellwangen: Gebührenzeit geändert")
    steps = ["0,5", "1", "1,5"] + (["2", "2,5", "3", "3,5", "4"] if long else [])
    tariff = _tariff(prices.removeprefix(prefix), steps, "")
    tariff.update(fc=f"yes @ ({WEEKEND})", mc=f"{240 if long else 90} minutes @ ({WEEKEND})")
    return tariff


def _city(raw, now):
    html = raw.decode("utf-8")
    headings = re.findall(r'<h2 class="frame-title">(P\d+ [^<]+)</h2>(.*?)(?=<h2 class="frame-title">|$)',
                          html, re.S)
    if {int(title.split()[0][1:]) for title, _ in headings} != set(range(1, 15)) or len(headings) != 14:
        raise ChangedTariff("Ellwangen: Stadtverzeichnis geändert")
    rows = []
    for title, section in headings:
        name = unescape(title)
        number = int(name.split()[0][1:])
        text = operators.visible(section.encode())
        text = text.replace("Parkdaue r", "Parkdauer").replace("Parkdauerim im", "Parkdauer im")
        text = text.replace("Samstag, 09:00 bis 12:00 Uhr", "Samstag, 09:00 - 12:00 Uhr")
        row = {"id": str(number), "n": name, "ts": now, "quelle": URL}
        rows.append(row)
        try:
            if not text.startswith("Öffentlicher Parkplatz " + name):
                raise ValueError("Ellwangen: widersprüchliche Bezeichnung")
            site, body = text.split(" Anschrift ", 1)
            address, rest = body.split(", 73479 Ellwangen (Jagst) ", 1)
            row["anschrift"] = address + ", 73479 Ellwangen"
            if number in LIMITED:
                if "eingeschränkte Nutzbarkeit" not in rest:
                    raise ValueError("Ellwangen: Zugang geändert")
                row["eingeschraenkt"] = True
                continue
            if number == 14 and "hinter/über Tegut" not in site:
                raise ValueError("Ellwangen: Kundenparkplatz und Parkhaus nicht getrennt")
            hours, details = rest.split(" Weitere Informationen - ", 1)
            row["cap"] = int(details.split(" Stellplätze")[0])
            row.update(_rule(number, hours))
        except (ValueError, IndexError) as error:
            row["problem"] = str(error)
    return rows


def _name(text):
    return text.casefold().replace('"', "").strip()


def _apply(row, rule, stats):
    """Die städtische Regel ersetzt die zeitlich unbeschränkte Maximaldauer aus der ParkAPI."""
    if (row.get("q") or row.get("preisstatus") == "Konflikt" or "problem" in rule
            or rule.get("cap") != row.get("cap") or row.get("h") != "24/7"
            or any(k in row for k in ("c", "cc", "fc", "t", "mc"))):
        return
    if ("t" in rule and row.get("f") != "yes") or (rule.get("f") == "no" and row.get("f") == "yes"):
        conflict(row, "Ellwangen: Gebührenangaben widersprüchlich")
        row["q"] = 1
        return
    if ("mc" in rule and row.get("m") != rule["mc"].split(" @")[0]) or ("mc" not in rule and row.get("m")):
        return
    if "fc" in rule:
        row.pop("f")
    row.pop("m", None)
    row.update({key: rule[key] for key in ("t", "fc", "mc", "freiticket", "tarifdetails", "d", "parkscheibe_zeit", "f")
                if key in rule})
    row.update(preisstand=rule["ts"], preisquelle=URL)
    classify(row)
    stats["ellwangen_preise"] += bool(row.get("t"))
    stats["ellwangen_parkscheibe"] += bool(row.get("d"))


def collect(sources, get, mb, osm, stats):
    stats["ellwangen_preise"] = stats["ellwangen_parkscheibe"] = stats["ellwangen_gesperrt"] = 0
    rows = {r["id"]: r for r in mb if r["src"] == "parkapi:ellwangen"}
    rules = {}
    if rows:
        catalog = sources.store(CITY, lambda: _city(get(URL), stamp(sources.clock())), URL, baseline=14)
        info = sources.status[CITY]
        if info["status"] == "ok":
            rules = {int(r["id"]): r for r in catalog}
        if any("problem" in r for r in rules.values()):
            info.update(abweichung=True, error="Ellwangen: geänderte Parkbedingungen")
    for row in rows.values():
        data = row["daten"]
        number = NUMBERS.get(data["original_uid"])
        if (not number or data.get("official_region_code") != AREA or not row["n"].startswith(f"P{number} ")
                or row["id"] != "parkapi:ellwangen:" + data["original_uid"]):
            continue
        if not (48.95 < row["a"] < 48.98 and 10.11 < row["o"] < 10.16):
            continue
        rule = rules.get(number, {})
        if number in LIMITED and sources.date >= LIMITED[number]:
            row.update(nur_details=True, q=1, betreiberseite=URL)
            row.pop("h", None)
            conflict(row, "Ellwangen: allgemeine Pkw-Nutzung nicht bestätigt")
            if rule.get("eingeschraenkt"):
                row["betreiberstand"] = rule["ts"]
            stats["ellwangen_gesperrt"] += 1
            continue
        if not rule:
            continue
        if _name(row["n"]) != _name(rule["n"]) or _name(data.get("address") or "") != _name(rule.get("anschrift", "")):
            row["hinweis"] = "Ellwangen: Name oder Adresse abweichend"
            if number == 12 and row.get("h") != "24/7":
                row.pop("h", None)
            info.update(abweichung=True, error="Ellwangen: Name oder Adresse abweichend")
            continue
        _apply(row, rule, stats)
    for row in osm:
        if row["id"] in CHECK_FREE and row.get("f") == "no" and 48.95 < row["a"] < 48.98 and 10.11 < row["o"] < 10.16:
            conflict(row, "Ellwangen: Gratisangabe für die betroffene Fläche nicht bestätigt")
            row.update(q=1, betreiberseite=URL)
            if rules:
                row["betreiberstand"] = rules[4]["ts"]
            if row["id"] == "osm:way/256433293" and sources.date >= LIMITED[3]:
                row["nur_details"] = True
        if row["id"] == "osm:way/238370005" and row.get("n") == "Parkpalette Am Schönen Graben":
            # Der ältere OSM-Datensatz hat dieselbe Anschrift, aber abweichende Öffnungszeiten.
            park = rows.get("parkapi:ellwangen:2")
            if (park and park.get("preisquelle") == URL and row.get("f") == "yes"
                    and row["tags"].get("addr:street") == "Schöner Graben" and row["tags"].get("addr:housenumber") == "9"
                    and row.get("k") == park["k"] and distance(row, park) <= 60):
                row.update(nur_details=True, site_id=park["id"])
                stats["aliases"] = stats.get("aliases", 0) + 1
