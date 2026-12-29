"""Geprüfte Einzelanlagen in Baden-Württemberg. Keine Preiszuordnung über eine Umkreissuche."""
import re
from datetime import date

from . import calw, contipark, hours, operators, tariffs
from .common import cents, classify, conflict, distance, point, stamp
from .sources import ChangedTariff

STERN = "https://sternplatz-ehingen.de/HOME/"
ARIVO = "https://sternplatz.arivo.app/garages/view/310d2b77-e152-4983-90ac-752c2eb3b26d"
MUEHLACKER = "https://www.muehlacker.de/stadt/"
PARKING = MUEHLACKER + "bauen-wirtschaft-verkehr/verkehr/parken.php"
ADDRESS = MUEHLACKER + "bauen-wirtschaft-verkehr/bauen/baurecht.php"
STADTWERKE = "https://stadtwerke-muehlacker.de/sw/produkte/mobilitaet/e-mobilitaet-unterwegs.php"
NEWS = MUEHLACKER + "aktuelles/index.php"
NOTICE = MUEHLACKER + "aktuelles/meldungen/teilweise-sperrung-tiefgarage-januar-2027.php"
CLOSURE = date(2027, 1, 11)
ALIASES = {
    "calw:haggasse": (("osm:way/108389635", "Haggasse"),),
    "calw:zob": (("osm:relation/1516629", "ZOB"),),
    "calw:calwer-markt": (("osm:way/1042401720", "Calwer Markt"),),
    "contipark:freudenstadt:tiefgarage-oberer-marktplatz": (("osm:node/295649796", "Marktplatz Tiefgarage"),),
    "contipark:pforzheim:parkhaus-central": (("osm:node/5509144446", "Central-Parkhaus Schober"),
                                            ("parkapi:pforzheim:1", "Central-Parkhaus Schober")),
    "ehingen:sternplatz": (("osm:node/4066603775", "Sternplatz"),),
    "muehlacker:30": (("osm:node/2664335010", "Tiefgarage Am Kelterplatz"),),
}


def _read(sources, key, url, parse):
    """Änderungen an einer Anlage sperren nur diese. Bei Ersatzständen keine alten Preise ausgeben."""
    def load():
        try:
            row = parse()
        except (ValueError, KeyError, TypeError, IndexError, AttributeError) as error:
            raise ChangedTariff(str(error)) from error
        row.update(id=key, src=key, site_id=key, quelle=url, ts=stamp(sources.clock()))
        if row.get("t"):
            row.setdefault("preisquelle", url)
            row["preisstand"] = row["ts"]
        classify(row)
        return [row]

    result = sources.store(key, load, url)
    if not result:
        return None
    row = result[0]
    info = sources.status[key]
    if info["status"] != "ok":
        conflict(row, "Betreiberangabe derzeit nicht bestätigt")
        row.update(q=1)
        row.pop("h", None)
        row.pop("cap", None)
    if row["preisstatus"] == "Konflikt":
        info.update(abweichung=True, error=row["grund"])
    return row


def _aliases(row, records):
    """Nur bekannte Quell-IDs mit passender Bezeichnung, Art und Lage zusammenführen."""
    for ident, name in ALIASES.get(row["id"], ()):
        other = records.get(ident)
        if not other or other.get("n") != name or other.get("k") != row["k"] or distance(row, other) > 60:
            continue
        if ident == "osm:node/295649796" and other["tags"].get("operator") != "Contipark":
            continue
        if ident == "osm:node/4066603775" and other["tags"].get("ref") != "P4":
            continue
        if ident == "parkapi:pforzheim:1" and other["daten"].get("address") != (
                "Central-Parkhaus Schober GmbH & Co. KG Zerrennerstraße 20 75172 Pforzheim"):
            continue
        if other.get("q") or other.get("f") == "no" or other.get("preisstatus") == "Konflikt" or any(
                k in other for k in ("c", "cc", "fc", "t")):
            conflict(row, "Gebühr oder Zugang widerspricht der Standortquelle")
            row["q"] = 1
            conflict(other, row["grund"])
            other["q"] = 1
        if other.get("h") and row.get("h") and other["h"] != row["h"]:
            row["hinweis_oeffnung"] = "Die aktuelle Betreiberangabe weicht von der Standortquelle ab"
        other.update(nur_details=True, site_id=row["id"])


def _sternplatz(get):
    raw = get(STERN)
    text = operators.visible(raw).replace("Ku rzparken", "Kurzparken")
    if (f'href="{ARIVO}"' not in raw.decode("utf-8") or
            "HALLO im Parkhaus Sternplatz Ehingen! Wir haben 24/7 geöffnet." not in text or
            "P3 Einfahrt Gymnasiumstraße: Adresse fürs Navi: Gymnasiumstr. 19, 89584 Ehingen "
            "P4 Einfahrt Lindenstraße: Adresse fürs Navi: Lindenstr. 24, 89584 Ehingen" not in text):
        raise ValueError("Ehingen: Einfahrten oder Öffnungszeiten unklar")
    booking = get(ARIVO)
    nav = operators.visible(booking)
    if ("Parkhaus Sternplatz Ehingen Einfahrt 1 : Lindenstr. 24 Einfahrt 2 : Gymnasiumstr. 17-19 "
            "89584 Ehingen (Donau)" not in nav or "24/7 geöffnet" not in nav):
        raise ValueError("Ehingen: Betreiber und Buchungsportal weichen ab")
    coords = re.findall(r'href="https://maps\.google\.com/maps\?q=([\d.]+),([\d.]+)"', booking.decode("utf-8"))
    if len(coords) != 1:
        raise ValueError("Ehingen: keine eindeutige Zufahrt")
    lat, lon = map(float, coords[0])
    if not (48.28 < lat < 48.29 and 9.72 < lon < 9.74):
        raise ValueError("Ehingen: Lage außerhalb des Sternplatzes")
    row = {**point(lat, lon), "n": "Parkhaus Sternplatz", "k": "underground", "s": "Lindenstraße 24",
           "ort": "Ehingen (Donau)", "standortquelle": ARIVO, "h": "24/7",
           "einfahrten": {"P3": "Gymnasiumstraße 19", "P4": "Lindenstraße 24"}}
    if re.search(r"\b(?:geschlossen|gesperrt|nur für Dauerparker)\b", text + " " + nav, re.I):
        row.update(q=1, nur_details=True)
        conflict(row, "Ehingen: Nutzung eingeschränkt")
        return row
    try:
        regular = operators._between(text, "Parktarife Kurzparken: ", "Vertragsstrafe:")
        other = operators._between(nav, "Kurzparktarife ", "(alle Werte inkl.")
        price = operators._prices(regular, r"je angefangene 20 min: (\d+,\d\d) € "
                                  r"Tageshöchstsatz: (\d+) € \(8:00 Uhr - 21:00 Uhr\) "
                                  r"Nachthöchstsatz: (\d+) € \(21:00 Uhr - 8:00 Uhr\) "
                                  r"Sonntagshöchstsatz: (\d+) € \(0:00 Uhr - 24:00 Uhr\)")
        check = operators._prices(other, r"Je angefangene 20 min: (\d+,\d\d)€ "
                                  r"Tageshöchstsatz: (\d+,\d\d)€ 08:00 - 21:00 Uhr "
                                  r"Nachthöchstsatz: (\d+,\d\d)€ 21:00 - 08:00 Uhr "
                                  r"Sonntagshöchstsatz: (\d+,\d\d)€ 00:00 - 24:00 Uhr")
        if price != check or price[0] > min(price[1:]):
            raise ValueError("Ehingen: widersprüchliche Gebühren")
        interval, day, night, sunday = price
        row.update(f="yes", preisabgleich=ARIVO,
                   t=(f"Je angefangene 20 Min. {tariffs.euros(interval)}; 08:00-21:00 max. {tariffs.euros(day)}; "
                      f"21:00-08:00 max. {tariffs.euros(night)}; Sonntag max. {tariffs.euros(sunday)}"),
                   tarifdetails={"intervall_min": 20, "cent": interval, "tag": {"zeit": "08:00-21:00",
                                 "maximum_cent": day}, "nacht": {"zeit": "21:00-08:00", "maximum_cent": night},
                                 "sonntag": {"zeit": "00:00-24:00", "maximum_cent": sunday}})
    except ValueError as error:
        conflict(row, str(error))
    return row


def _rathaus(get, anchor):
    """Die Gemeinde und die Stadtwerke nennen dieselbe Garage am Kelterplatz 7."""
    city = get(ADDRESS)
    main = operators.visible(city)
    services = operators.visible(get(STADTWERKE))
    coords = re.findall(r'<meta name="geo\.position" content="([\d.]+);([\d.]+)"', city.decode("utf-8"))
    if ("Zugang vom Kelterplatz und der Tiefgarage Stadtmitte" not in main or
            "Rathaus Mühlacker, Kelterplatz 7" not in main or
            "Kelterplatz 7, 75417 Mühlacker, Tiefgarage beim Rathaus" not in services or len(coords) != 1
            or not anchor or anchor.get("n") != "Tiefgarage Am Kelterplatz" or anchor.get("k") != "underground"
            or anchor.get("tags", {}).get("access") != "yes"
            or distance(point(*map(float, coords[0])), anchor) > 60):
        raise ValueError("Mühlacker: P 30 und Kelterplatz nicht eindeutig verknüpft")
    return {"a": anchor["a"], "o": anchor["o"], "ort": "Mühlacker", "adresse": "Kelterplatz 7, 75417 Mühlacker",
            "k": "underground", "n": "Tiefgarage Stadtmitte/Rathaus (P 30)", "s": "B 10 / Hindenburgstraße",
            "standortquelle": "https://www.openstreetmap.org/node/2664335010", "standortstand": anchor["ts"],
            "standortabgleich": [ADDRESS, STADTWERKE]}


def _muehlacker(get, anchor):
    row = _rathaus(get, anchor)
    text = operators.visible(get(PARKING))
    body = operators._between(text, "P 30* - Tiefgarage Stadtmitte/Rathaus ", "P 31 - Wertle")
    if re.search(r"\b(?:gesperrt|vorübergehend geschlossen|nur für Dauerparker)\b", body, re.I):
        raise ValueError("Mühlacker: Nutzung der Tiefgarage eingeschränkt")
    if re.search(r"(?:Tiefgarage|Parkhaus|P 30)", operators.visible(get(NEWS)).replace(
            "Teilweise Sperrung der Tiefgarage Rathaus/Stadtmitte ab dem 11. Januar 2027 "
            "Aufgrund der beginnenden Sofortmaßnahmen zur Aufrechterhaltung des Betriebs der Tiefgarage "
            "Rathaus/Stadtmitte wird ab Montag, den 11. Januar 2027", ""), re.I):
        raise ValueError("Mühlacker: neue Meldung zu einem Parkhaus")
    notice = operators.visible(get(NOTICE))
    if ("ab Montag, den 11. Januar 2027 das erste Untergeschoss (1. UG) für den Parkverkehr gesperrt." not in notice
            or "die Ein- und Ausfahrt über die Spindel in der Hindenburgstraße gesperrt." not in notice):
        raise ValueError("Mühlacker: Sperrmeldung geändert")
    match = re.match(r"Zahl der Plätze: ([1-9]\d{0,3}) Zufahrt: B 10 / Hindenburgstraße Nutzung: öffentlich "
                     r"Parkdauer: max\. 24h / gebührenpflichtig Öffnungszeiten: Montag - Freitag: "
                     r"(\d\d?:\d\d bis \d\d?:\d\d) Uhr Samstag: (\d\d?:\d\d bis \d\d?:\d\d) Uhr "
                     r"Sonn- und Feiertag: nur bei besonderen Veranstaltungen Stunden- oder Tagesticket: ", body)
    if not match or "Eine Ausfahrt ist jederzeit möglich." not in body:
        raise ValueError("Mühlacker: öffentliche Zugangszeiten nicht bestätigt")
    opening = hours.de_hours(f"Mo-Fr {match[2]}; Sa {match[3]}; PH off")
    if not opening:
        raise ValueError("Mühlacker: ungültige Einfahrtszeit")
    row.update(h=opening, cap=int(match[1]), m="1440 minutes", ausfahrt="24/7",
               ausnahmen="Sonn- und Feiertag nur bei besonderen Veranstaltungen",
               sperrung_ab=CLOSURE.isoformat(), sperrung="1. UG und Spindel Hindenburgstraße", sperrquelle=NOTICE)
    try:
        table = operators._between(body, "Stunden- oder Tagesticket: ", "Parken mit Parkschein -")
        levels = (1, 2, 4, 6, 8, 12, 24)
        pattern = r"bis 15 Minuten: frei \(Freiticket lösen!\)"
        for limit in levels:
            pattern += rf" bis {limit} Stunde{'n' if limit != 1 else ''}: (\d{{1,3}},\d\d) €"
        prices = operators._prices(table, pattern + r" Samstags ist das Parken frei\.")
        theater = re.search(r"Theater-Ticket: lösbar von 18 - 24 Uhr Zuerst gelbe Taste drücken; dann "
                            r"(\d{1,3},\d\d) € in passenden Münzen einwerfen, dann grüne Taste drücken --> "
                            r"Theater-Ticket wird erstellt\. Das Theater-Ticket gilt bis zum nächsten Morgen, 8:00 Uhr\.", body)
        if not theater or cents(theater[1]) <= 0 or prices != sorted(prices) or (
                "Von 20 bis 6 Uhr ist die TG geschlossen. Zutritt ist dann nur mit diesem Code möglich." not in body):
            raise ValueError("Mühlacker: Sonderregel nicht eindeutig")
        costs = ", ".join(f"{h} Std. {tariffs.euros(price)}" for h, price in zip(levels, prices))
        row.update(t=f"Mo-Fr bis 15 Min. frei mit Freiticket; bis {costs}; Sa frei; So/Feiertag nur Veranstaltungen, "
                     f"Preis offen; Theater-Ticket 18-24 Uhr {theater[1]} € bis 08:00 am Folgetag",
                   tarifdetails={"freiticket_min": 15, "stufen_min_cent": [[h * 60, n] for h, n in zip(levels, prices)],
                                 "samstag": "frei", "theater": {"kauf": "18:00-24:00", "bis": "08:00 am Folgetag",
                                                                "cent": cents(theater[1])}},
                   nachtzugang="20:00-06:00 nur mit Zugangscode")
    except ValueError as error:
        conflict(row, str(error))
    return row


def collect(sources, get, records, stats):
    """Die amtliche Standortquelle und aktuelle Betreiberseiten sind für jede Anlage separat prüfbar."""
    wanted = {ident for entries in ALIASES.values() for ident, _ in entries}
    known = {r["id"]: r for r in records if r["id"] in wanted}
    rows = []
    for city, (_, _, _, _, _, minimum) in contipark.CITIES.items():
        key = "contipark:" + city
        url = contipark.BASE + city + "/"
        catalog = sources.store(key, lambda: contipark.index(get(url), city), url, baseline=minimum)
        if sources.status[key]["status"] != "ok":
            continue
        for page in catalog:
            row = _read(sources, key + ":" + page["id"], page["url"],
                        lambda: contipark.site(get(page["url"]), city, page["url"]))
            if row:
                rows.append(row)
    catalog = sources.store("calw", lambda: calw.index(get(calw.BASE)), calw.BASE, baseline=len(calw.SITES))
    if sources.status["calw"]["status"] == "ok":
        for page in catalog:
            if page["id"] not in calw.SITES:
                sources.status["calw"]["abweichung"] = True
                continue
            row = _read(sources, "calw:" + page["id"], page["url"], lambda: calw.site(page, get))
            if row:
                rows.append(row)
    stern = _read(sources, "ehingen:sternplatz", STERN, lambda: _sternplatz(get))
    if stern:
        rows.append(stern)
    rathaus = _read(sources, "muehlacker:30", PARKING, lambda: _muehlacker(get, known.get("osm:node/2664335010")))
    if rathaus:
        if sources.date >= CLOSURE:
            rathaus.pop("cap", None)
            rathaus["s"] = "B 10"
            rathaus["hinweis"] = "1. UG und Spindel Hindenburgstraße gesperrt"
        rows.append(rathaus)
    for row in rows:
        _aliases(row, known)
    stats["bw_betreiber"] = len(rows)
    stats["bw_betreiber_preise"] = sum(bool(r.get("t")) and not r.get("nur_details") for r in rows)
    return rows
