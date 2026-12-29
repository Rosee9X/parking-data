"""Abgleich der geprüften Anlagen mit den Betreiberseiten.

Die Zahlen dürfen sich ändern. Standort, Staffelgrenzen, Abrechnung und
Sonderbedingungen müssen für eine automatische Übernahme vollständig passen.
"""
import re
from copy import deepcopy
from html.parser import HTMLParser

from .common import cents
from .tariffs import _validate_rule, tariff_text

AMOUNT = r"(\d{1,3}(?:[.,]\d{1,2})?) €"


class Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.skip = False

    def handle_starttag(self, name, attrs):
        if name in ("script", "style", "template"):
            self.skip = True

    def handle_endtag(self, name):
        if name in ("script", "style", "template"):
            self.skip = False

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def visible(raw):
    parser = Text()
    parser.feed(raw.decode("utf-8-sig"))
    text = " ".join(" ".join(parser.parts).split()).replace("–", "-").replace(" EUR", " €")
    return text.replace("(inkl. gesetzlich gültiger MwSt.) ", "")


def _between(text, start, end):
    if text.count(start) != 1 or end not in text.split(start)[1]:
        raise ValueError("Tarifabschnitt fehlt oder ist mehrdeutig")
    return text.split(start)[1].split(end)[0].strip()


def _prices(text, pattern):
    match = re.fullmatch(pattern, text)
    if not match:
        raise ValueError("Geänderter Tarifaufbau")
    amounts = [cents(s) for s in match.groups()]
    if any(n <= 0 for n in amounts):
        raise ValueError("Unerwarteter Nullbetrag")
    return amounts


def _mannheim(entry, profile, text):
    key = entry.get("parser", entry["profil"])
    name = entry.get("betreibername") or entry["name"].replace("Mannheim ", "").replace("Hbf ", "Hauptbahnhof ")
    if not text.startswith((name + " - Parken Mannheim", name + ",")):
        raise ValueError("Anlage auf Betreiberseite fehlt")
    if key in ("p3", "p4", "parkhotel", "p1", "p2"):
        body = _between(text, "Kurzparker-Tarif Parken ", "Mannheimer Parkhausbetriebe GmbH C")
        if key == "parkhotel":
            pattern = f"bis 1 Stunde {AMOUNT}" + "".join(f" bis {n} Stunden {AMOUNT}" for n in range(2, 12))
            prices = _prices(body, pattern + rf" 12 - 24 Stunden {AMOUNT}")
            profile["tag"]["stufen"] = [[i * 60, amount] for i, amount in enumerate(prices[:-1], 1)]
            profile["tag"]["stufen"].append([1440, prices[-1]])
            return
        if key in ("p1", "p2"):
            _bahnhof(key, profile["tag"], body)
            return
        pattern = (rf"bis 1/2 Stunde {AMOUNT}" if key == "p3" else "bis 30 Minuten kostenlos")
        pattern += f" bis 1 Stunde {AMOUNT}"
        pattern += "".join(f" bis {n} Stunden {AMOUNT}" for n in range(2, 6))
        prices = _prices(body, pattern + rf" ab 6\. Stunde \+ je {AMOUNT}")
        first = prices.pop(0) if key == "p3" else 0
        profile["tag"]["stufen"] = [[30, first]] + [[60 * i, c] for i, c in enumerate(prices[:-1], 1)]
        profile["tag"]["weiter"][1] = prices[-1]
        return

    day, night = profile["tag"], profile["nacht"]
    start, end = [t.lstrip("0").replace(":", ".") for t in day["zeit"]]
    body = _between(text, "Tag-Tarif Parken am Tag ", "Mannheimer Parkhausbetriebe GmbH C")
    daytime, separator, evening = body.partition(" Nacht-Tarif Parken in der Nacht ")
    if not separator:
        raise ValueError("Nachttarif fehlt")
    evening, _, extra = evening.partition(" Guten-Morgen-Tarif ")
    pattern = re.escape(f"{start} - {end} Uhr ")
    if key == "d3":
        pattern += f"bis 30 Minuten {AMOUNT}"
    else:
        pattern += "bis 1/2 Stunde kostenlos"
    pattern += f" bis 1 Stunde {AMOUNT}"
    pattern += "".join(f" bis {n} Stunden {AMOUNT}" for n in range(2, 6))
    if "weiter" in day:
        pattern += rf" jede weitere Stunde je {AMOUNT}"
    until = "20" if key == "d5" else end
    pattern += rf" bis {re.escape(until)} Uhr max\. {AMOUNT}"
    amounts = _prices(daytime, pattern)
    day["maximum"] = amounts.pop()
    if "weiter" in day:
        day["weiter"][1] = amounts.pop()
    levels = amounts if key == "d3" else [0] + amounts
    day["stufen"] = [[s[0], price] for s, price in zip(day["stufen"], levels)]
    pattern = re.escape(f"{end} - {start} Uhr ") + f"bis 1 Stunde {AMOUNT}"
    if key in ("d5", "u2", "h6"):
        if extra:
            raise ValueError("Zusätzlicher Morgentarif")
        if key == "h6":
            prices = _prices(evening, pattern + rf" bis 10,5 Stunden {AMOUNT}")
        else:
            prices = _prices(evening, pattern + rf" bis 2 Stunden {AMOUNT} bis {re.escape(start)} Uhr max\. {AMOUNT}")
            night["maximum"] = prices.pop()
            if prices[-1] != night["maximum"]:
                raise ValueError("Nachtstaffel nicht vollständig")
        night["stufen"] = [[60, prices[0]], [630 if key == "h6" else 120, prices[1]]]
        return
    pattern += rf" jede weitere Stunde(?: je)? {AMOUNT} bis {re.escape(start)} Uhr max\. {AMOUNT}"
    first, following, cap = _prices(evening, pattern)
    if first != following:
        raise ValueError("Nachtstaffel geändert")
    night["weiter"][1], night["maximum"] = first, cap
    if "morgen" in profile:
        pattern = r"Parken am Morgen gültig bei Einfahrt 6\.00 - 10\.00 Uhr, Ausfahrt bis 20\.00 Uhr - außer an Samstagen "
        pattern += f"bis 1/2 Stunde kostenlos bis 1 Stunde {AMOUNT}"
        pattern += "".join(f" bis {n} Stunden {AMOUNT}" for n in range(2, 5))
        pattern += f" 5 - 14 Stunden {AMOUNT} Event-Tarif Parken bei Veranstaltungen gültig bei Veranstaltungen im Rosengarten "
        pattern += rf"Pauschal von 18\.00 - 6\.00 Uhr {AMOUNT} Gültig nur bei Einfahrt und Bezahlung zwischen 18:00 und 20:30 Uhr"
        amounts = _prices(extra, pattern)
        for level, price in zip(profile["morgen"]["stufen"][1:], amounts[:-1]):
            level[1] = price
        profile["event"]["pauschale"] = amounts[-1]
    elif extra:
        raise ValueError("Zusätzlicher Morgentarif")


def _bahnhof(key, day, body):
    """Die Pkw-Staffel endet vor der separaten Busregel am ZOB."""
    first = "1/4 Stunde" if key == "p1" else "15 Minuten"
    pattern = rf"bis {first} kostenlos bis 1/2 Stunde {AMOUNT} bis 1 Stunde {AMOUNT}"
    pattern += rf" bis 2 Stunden {AMOUNT} bis 3 Stunden {AMOUNT}"
    if key == "p1":
        pattern += rf" ab 4\. - 10\. Stunde \+je Std\. {AMOUNT} ab 11\. - 40\. Stunde \+je Std\. {AMOUNT}"
        pattern += rf" ab 41\. Stunden \+je Std\. {AMOUNT}"
    else:
        body, sep, bus = body.partition(" Bus-Tarif Parken mit dem Bus ")
        if not sep or not bus.endswith(" ZOB / Busbahnhof"):
            raise ValueError("Pkw- und Busstaffel nicht trennbar")
        pattern += rf" 4\. - 6\. Stunde \+ je {AMOUNT} 7\. - 9\. Stunde \+ je {AMOUNT}"
        pattern += rf" 10\. - 40\. Stunde \+ je {AMOUNT} ab 41\. Stunde \+ je {AMOUNT}"
    amounts = _prices(body, pattern)
    day["stufen"] = [[15, 0]] + [[minutes, price] for minutes, price in zip((30, 60, 120, 180), amounts[:4])]
    day["folgen"] = [[last, amount] for last, amount in zip((10, 40) if key == "p1" else (6, 9, 40), amounts[4:-1])]
    day["weiter"] = [60, amounts[-1]]


def _other(key, profile, text):
    day = profile["tag"]
    if key == "stadtmitte" and "Parkhaus Stadtmitte, Reutlingen" in text:
        body = _between(text, "Tagestarif ", "Dauerparkplätze (Monatstarife)")
        pattern = rf"je angefangene 15 Minuten, bis zur 1\. Stunde {AMOUNT} jede weitere angefangene Stunde {AMOUNT}"
        first, later, cap = _prices(body, pattern + f" Tageshöchstsatz maximaler Tarif pro Tag {AMOUNT}")
        day["stufen"] = [[i * 15, i * first] for i in range(1, 5)]
        day["weiter"][1], day["maximum"] = later, cap
    elif key == "waiblingen" and all(place in text for place in ("Parkplatz Schwanen", "Parkplatz Hallenbad")):
        body = _between(text, "Kurzzeitparken: ", "Informationen und Auskünfte")
        pattern = f"Die erste Stunde ist gebührenfrei, jede weiter angefangene Stunde {AMOUNT} "
        pattern += "Nachttarif: Zwischen 19 Uhr und 9 Uhr des Folgetages ist die erste Stunde gebührenfrei, "
        pattern += rf"die nächste angefangene Stunde wird mit {AMOUNT} berechnet\. Darüber hinaus gilt dann ein Pauschalpreis von {AMOUNT}\. "
        pattern += rf"Der Tageshöchstsatz beläuft sich auf {AMOUNT}\. Wichtig! Dieser Tarif gilt auch an Sonn- und Feiertagen\."
        price, night, flat, cap = _prices(body, pattern)
        day["weiter"][1], day["maximum"] = price, cap
        profile["nacht"]["stufen"][1][1] = night
        profile["nacht"]["pauschale"] = flat
    elif key == "apcoa" and "Unter den Linden 8, 72764 Reutlingen" in text:
        body = _between(text, "Parktarife Kurzparker: ", "Bezahlmöglichkeiten")
        day["weiter"][1], day["maximum"] = _prices(body, rf"Je angefangene Stunde {AMOUNT} Kalendertagesmax\.: {AMOUNT}")
    elif key == "sprinkenhof" and "Parkhaus Hauptbahnhof" in text:
        body = _between(text, "Parktarife Je angefangene halbe Stunde: ", "Theaterkarte:")
        pattern = rf"{AMOUNT} Ab der 2\. Stunde jede weitere Stunde {AMOUNT}"
        first, later, cap = _prices(body, pattern + rf" Tageshöchstgebühr: \(24 Std\.\) {AMOUNT}")
        day["stufen"] = [[30, first], [60, 2 * first]]
        day["weiter"][1], day["maximum"] = later, cap
    else:
        raise ValueError("Standort auf Betreiberseite nicht bestätigt")


def parse(entry, approved, raw):
    profile = deepcopy(approved)
    text = visible(raw)
    key = entry.get("parser", entry["profil"])
    if key in ("mpb", "d3", "p4", "kunsthalle", "p3", "p1", "p2", "d5", "u2", "h6", "parkhotel"):
        _mannheim(entry, profile, text)
    else:
        _other(key, profile, text)
    for name in ("tag", "nacht", "morgen"):
        if name in profile:
            _validate_rule(profile[name])
    rule = {"profil": profile, "tarif": tariff_text(profile), "abweichung": profile != approved}
    if key == "waiblingen" and "Parkierungsgesellschaft Waiblingen GmbH sind zeitlich unbeschränkt geöffnet" in text:
        rule["h"] = "24/7"
    if key == "stadtmitte" and "Öffnungszeiten durchgehend geöffnet Ausfahrt durchgehend" in text:
        rule["h"] = "24/7"
    if key == "sprinkenhof" and "Öffnungszeiten Durchgehend geöffnet (24/7)" in text:
        rule["h"] = "24/7"
    if key == "apcoa" and "Geöffnet zum Ein- und Ausfahren" in text:
        days = " ".join(day + " 00:00 - 00:00" for day in (
            "Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"))
        if days in text:
            rule["h"] = "24/7"
    if entry["quelle"].startswith("https://parken-mannheim.de/parking/"):
        if "Kurzzeitparken 24 Std. täglich" in text:
            rule["h"] = "24/7"
        if match := re.search(r" Stellplätze (\d{1,5}) Einfahrtshöhe (.*?) Aufzüge ", text):
            rule["stellplaetze_betreiber"] = int(match[1])
            rule["einfahrtshoehe"] = match[2]
    return rule
