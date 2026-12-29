"""Konstanz: städtische Einfahrtsregeln und aktuelle Betreiberangaben abgleichen."""
import re

from . import hours, operators, tariffs
from .common import cents, classify, conflict, distance, stamp
from .sources import ChangedTariff

CITY = "https://www.konstanz.de/leben+in+konstanz/mobilitaet/parkleitsystem/"
OPERATORS = "https://www.stadtwerke-konstanz.de/parken-laden/"
# Stadt-ID, amtliche Bezeichnung, Detailseite und gegebenenfalls dasselbe OSM-Objekt.
SITES = {
    "0": ("Parkhaus Altstadt", "parkhaus+altstadt", "way/122805430", "Parkhaus Altstadt"),
    "1": ("Parkhaus Augustiner / Karstadt", "parkhaus+augustiner+_+karstadt", None, None),
    "2": ("Parkhaus Benediktinerplatz", "parkhaus+benediktiner", "node/292600726", "Benediktinerplatz"),
    "3": ("Parkhaus Fischmarkt", "parkhaus+fischmarkt", "node/462163294", "Fischmarkt"),
    "4": ("Parkhaus LAGO", "parkhaus+lago", "way/277652425", "Parkhaus Lago"),
    "5": ("Parkhaus Marktstätte", "parkhaus+marktstaette", "way/136372327", "Parkhaus Marktstätte"),
    "6": ("Tiefgarage Seerheincenter", "parkhaus+seerheincenter", "node/1392899538", "Seerhein-Center"),
    "7": ("Parkplatz Döbele", "parkplatz+doebele", "way/15800404", "Parkplatz Döbele"),
    "46": ("Parkhaus Europabrücke", "parkhaus+europabruecke", "way/1353952803", "Europabrücke"),
}
SW = {"0": ("parkhaus-altstadt/", "Parkhaus Altstadt (Laube) Konstanz", "Untere Laube 26"),
      "1": ("tiefgarage-augustinerplatz/", "Parkhaus Augustinerplatz", "Augustinerplatz 78462 Konstanz"),
      "46": ("parkhaus-europabruecke/", "Parkhaus Europabrücke Konstanz", "Reichenaustrasse 70")}


def _city(number, raw):
    name = SITES[number][0]
    text = operators.visible(raw)
    if "In Ihrem Browser ist JavaScript deaktiviert" not in text:
        raise ValueError("Konstanz: Stadtseite nicht erkannt")
    text = text.split("benötigen Sie JavaScript.")[-1].strip()
    expected = name if number != "6" else "Tiefgarage Seerhein-Center"
    if not text.startswith(expected + " ") or "Öffnungszeiten: " not in text:
        raise ValueError("Konstanz: Anlage nicht bestätigt")
    heading, _, info = text.partition("Öffnungszeiten: ")
    result = {}
    if "geschlossen" in heading.lower():
        return {"geschlossen": True}
    spec = re.split(r" Höhenbegrenzung:| Gebührenpflichtige Parkzeit", info)[0]
    spec = spec.removeprefix("Einfahrt: ").removesuffix(" Ausfahrt: 24 Stunden möglich")
    if spec in ("Täglich 24 Stunden", "24 Std.", "Ein- und Ausfahrt täglich von 0.00 bis 24.00 Uhr"):
        result["h"] = "24/7"
    elif match := re.fullmatch(r"(?:Täglich ohne Einschränkung|Montag bis Sonntag) von "
                               r"(\d\d:\d\d) Uhr bis (\d\d:\d\d) Uhr", spec):
        result["h"] = hours.de_hours("täglich " + match[1] + "-" + match[2])
    elif match := re.fullmatch(r"Montag bis Samstag von (\d\d:\d\d) Uhr bis (\d\d:\d\d) Uhr "
                               r"Sonn- und Feiertage von (\d\d:\d\d) Uhr bis (\d\d:\d\d) Uhr", spec):
        for value in match.groups():
            tariffs.clock(value)
        result["h"] = f"Mo-Sa {match[1]}-{match[2]}; Su,PH {match[3]}-{match[4]}"
    elif spec == "Werktags von 06:00 Uhr bis 23:00 Uhr Sonn- und Feiertags geschlossen":
        result["h"] = "Mo-Sa 06:00-23:00; PH off"
    if not result.get("h"):
        raise ValueError("Konstanz: unklare Zufahrtszeit")
    if match := re.search(r"Höhenbegrenzung: (\d,\d\d) m", info):
        result["einfahrtshoehe"] = match[1] + " m"
    if number == "7":
        if "Gebührenpflichtige Parkzeit für PKW: Montag bis Sonntag von 9:00 bis 20:00 Uhr" not in info:
            raise ValueError("Konstanz: Pkw-Gebührenzeit nicht bestätigt")
        result["gebuehrenzeit"] = "Mo-Su 09:00-20:00"
        if match := re.search(r"Tageshöchstsatz (\d+,\d\d) € Gültig für PKW und Wohnmobile", info):
            result["tageshoechstsatz_cent"] = cents(match[1])
        if "An Markttagen" in info:
            result["hinweis"] = "An Markttagen ist der östliche Teil gesperrt"
    return result


def _operator(number, raw):
    text = operators.visible(raw)
    _, title, address = SW[number]
    if not text.startswith(title) or address not in text:
        raise ValueError("Stadtwerke: falsche Anlage")
    if number == "1":
        match = re.search(r"Geöffnet: 24 Stunden täglich (\d+) Stellplätze", text)
        if not match:
            raise ValueError("Stadtwerke: Teilöffnung nicht bestätigt")
        return {"h": "24/7", "cap": int(match[1])}
    if "Öffnungszeiten Täglich von 00:00 bis 24:00 Uhr" not in text:
        raise ValueError("Stadtwerke: unklare Öffnungszeiten")
    if number != "46":
        return {"h": "24/7"}
    block = operators._between(text, "Zone A (Ebene 0-2) B (Ebene 3-11) C* (Ebene 12-15) ", "Woche max.")
    amounts = r" (\d+,\d\d) € (\d+,\d\d) € (\d+,\d\d) €"
    pattern = "1 Stunde" + amounts + "".join(f" {n} Stunden" + amounts for n in range(2, 9))
    values = operators._prices(block, pattern + r" Tag max\." + amounts)
    first, caps = values[:3], values[-3:]
    if any(values[3 * n:3 * n + 3] != [p * (n + 1) for p in first] for n in range(8)):
        raise ValueError("Stadtwerke: Preisstaffeln nicht linear")
    if any(amount < price * 8 for price, amount in zip(first, caps)):
        raise ValueError("Stadtwerke: Tagesgrenze widersprüchlich")
    tariff = "; ".join(f"{zone}: 1 Std. {tariffs.euros(price)}, Tag max. {tariffs.euros(cap)}"
                       for zone, price, cap in zip(("A", "B", "C"), first, caps))
    return {"h": "24/7", "t": tariff}


def _read(sources, get, number, url, parser, label):
    def load():
        raw = get(url)
        try:
            return [{"id": number, "ts": stamp(sources.clock()), "quelle": url, **parser(number, raw)}]
        except ValueError as error:
            raise ChangedTariff(str(error)) from error

    key = label + ":" + number
    result = sources.store(key, load, url)
    return result[0] if result and sources.status[key]["status"] == "ok" else {}


def collect(sources, get, records, stats):
    relevant = {r["id"]: r for r in records if r["src"] in ("parkapi:konstanz", "osm")
                and 47.64 <= r["a"] <= 47.70 and 9.13 <= r["o"] <= 9.2}
    stats["konstanz_geprueft"] = 0
    for number, (name, path, osm_id, osm_name) in SITES.items():
        row = relevant.get("parkapi:konstanz:" + number)
        if not row or row.get("n") != name:
            continue
        city = _read(sources, get, number, CITY + path, _city, "konstanz")
        operator = _read(sources, get, number, OPERATORS + SW[number][0], _operator, "stadtwerke_konstanz") if number in SW else {}
        if city:
            row["stadt"] = city
        if operator:
            row["betreiber"] = operator
        if city:
            stats["konstanz_geprueft"] += 1
        if city.get("geschlossen") and not operator:
            row.update(nur_details=True, q=1)
            conflict(row, "Konstanz: Schließung laut Stadt")
        elif city.get("geschlossen") or operator and city.get("h") != operator["h"]:
            row.update(q=1)
            conflict(row, "Konstanz: Betreiber und Stadt widersprechen sich")
        elif city.get("h"):
            row["h"] = city["h"]
            if "einfahrtshoehe" in city:
                row["einfahrtshoehe"] = city["einfahrtshoehe"]
            if number == "7":
                row["q"] = 1
                conflict(row, "Döbele: Gebühren und Sonderzeiten widersprüchlich")
            elif operator.get("t") and not row.get("q") and row.get("f") == "yes":
                row.update(t=operator["t"], preisquelle=operator["quelle"], preisstand=operator["ts"])
        elif number in ("0", "1", "7"):
            row["q"] = 1
            conflict(row, "Konstanz: aktuelle Zuordnung fehlt")
        if row.get("q"):
            row.pop("h", None)
        classify(row)
        alias = relevant.get("osm:" + osm_id) if osm_id else None
        if alias and alias.get("n") == osm_name and distance(row, alias) <= 60:
            alias.update(nur_details=True, site_id=row["id"])
            row["site_id"] = row["id"]
