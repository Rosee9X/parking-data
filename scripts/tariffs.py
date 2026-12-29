"""Belegte Tarife und Referenzrechnung. Beträge in Cent, Intervalle in Sekunden.

Die Kompatibilitätsliste in tarife.json ist für das Widget. Der Import benutzt
für beide Listen ausschließlich die bestätigten Quell-IDs. Keine Radius-Suche.
"""
import json
import math
import re
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from .common import cents

BERLIN = ZoneInfo("Europe/Berlin")
TARIFFS = Path(__file__).resolve().parents[1] / "tarife.json"


def euros(cents):
    return f"{cents // 100},{cents % 100:02d} €"


def clock(text):
    if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", text):
        raise ValueError(f"Ungültige Uhrzeit {text}")
    return time.fromisoformat(text)


def duration(start, end):
    """Echte verstrichene Sekunden, auch bei einer Zeitumstellung."""
    if start.utcoffset() is None or end.utcoffset() is None:
        raise ValueError("Zeitpunkte müssen einen UTC-Offset haben")
    for value in (start, end):
        if value.astimezone(timezone.utc).astimezone(value.tzinfo) != value:
            raise ValueError("Lokale Uhrzeit existiert nicht")
    start, end = start.astimezone(timezone.utc), end.astimezone(timezone.utc)
    return (end - start).total_seconds()


def _levels(steps):
    return [f"bis {minutes} Minuten: {euros(price)}" for minutes, price in steps]


def _text(rule, label):
    parts = _levels(rule.get("stufen", []))
    if "folgen" in rule:
        first = rule["stufen"][-1][0] // 60 + 1
        for last, amount in rule["folgen"]:
            parts.append(f"{first}.–{last}. Stunde: je {euros(amount)}")
            first = last + 1
    if "weiter" in rule:
        unit, price = rule["weiter"]
        interval = "Stunde" if unit == 60 else f"{unit} Minuten"
        intro = "jede weitere" if parts else "je"
        parts.append(f"{intro} angefangene {interval}: {euros(price)}")
    if "pauschale" in rule:
        parts.append("ab der dritten Stunde pauschal " + euros(rule["pauschale"]))
    if "maximum" in rule:
        limit = {"Tag": "Tageshöchstsatz", "Kalendertag": "je Kalendertag max.", "24h": "24 Std.: max."}
        if rule["grenze"] == "Zeitfenster":
            prefix = f"bis {rule['zeit'][1]} max."
        else:
            prefix = limit[rule["grenze"]]
        separator = " " if rule["grenze"] == "24h" else ": "
        parts.append(prefix + separator + euros(rule["maximum"]))
    prefix = f"{label} {'-'.join(rule['zeit'])}: " if "zeit" in rule else ""
    return prefix + "; ".join(parts)


def tariff_text(profile):
    """Die alte Textschnittstelle aus denselben Zahlen wie die Referenzrechnung."""
    parts = [_text(profile["tag"], "Tag")]
    if "nacht" in profile:
        parts.append(_text(profile["nacht"], "Nacht"))
    if "morgen" in profile:
        m = profile["morgen"]
        start, end = m["einfahrt"]
        steps = m["stufen"]
        prefix = f"Morgentarif außer samstags bei Einfahrt {start}-{end} und Ausfahrt bis {m['ausfahrt_bis']}: "
        parts.append(prefix + "; ".join(_levels(steps[:-1]) + [f"5-14 Stunden: {euros(steps[-1][1])}"]))
    if "event" in profile:
        e = profile["event"]
        parts.append(f"Veranstaltung: {euros(e['pauschale'])} für {'-'.join(e['zeit'])} "
                     f"bei Einfahrt und Zahlung {'-'.join(e['einfahrt_und_zahlung'])}")
    if profile.get("auch_feiertags"):
        parts.append("auch an Sonn- und Feiertagen")
    return "; ".join(parts)


def _validate_rule(rule):
    steps = rule.get("stufen", [])
    if not steps and "weiter" not in rule:
        raise ValueError("Leere Preisregel")
    last_minutes, last_price = 0, 0
    for minutes, price in steps:
        if type(minutes) is not int or minutes <= last_minutes or type(price) is not int or price < last_price:
            raise ValueError("Ungültige Preisstaffel")
        last_minutes, last_price = minutes, price
    if "weiter" in rule and (len(rule["weiter"]) != 2 or any(type(x) is not int or x <= 0 for x in rule["weiter"])):
        raise ValueError("Ungültiges Folgeintervall")
    if "folgen" in rule:
        if not steps or last_minutes % 60 or rule.get("weiter", [None])[0] != 60:
            raise ValueError("Ungültige Stundenstaffel")
        for last, price in rule["folgen"]:
            if type(last) is not int or last * 60 <= last_minutes or type(price) is not int or price <= 0:
                raise ValueError("Ungültiges Folgeintervall")
            last_minutes = last * 60
    if "pauschale" in rule and (rule["pauschale"] < last_price or last_minutes != 120 or "weiter" in rule):
        raise ValueError("Ungültige Nachtpauschale")
    if "maximum" in rule and (rule["maximum"] < last_price or type(rule["maximum"]) is not int):
        raise ValueError("Ungültige Preisgrenze")
    if "zeit" in rule:
        a, b = map(clock, rule["zeit"])
        if a == b:
            raise ValueError("Leeres Zeitfenster")
    if "maximum" in rule and rule.get("grenze") not in {"Tag", "Kalendertag", "24h", "Zeitfenster"}:
        raise ValueError("Unbekannte Obergrenze")


def load(path=TARIFFS):
    return validate(json.loads(Path(path).read_text(encoding="utf-8")))


def validate(data):
    if data["zeitzone"] != BERLIN.key:
        raise ValueError("Unerwartete Tarifzeitzone")
    date.fromisoformat(data["geprueft"])
    for p in data["profile"].values():
        _validate_rule(p["tag"])
        if "nacht" in p:
            _validate_rule(p["nacht"])
            if p["tag"]["zeit"] != p["nacht"]["zeit"][::-1]:
                raise ValueError("Tag und Nacht müssen sich ergänzen")
        if "morgen" in p:
            _validate_rule(p["morgen"])
            if p["morgen"]["ausser"] != "Sa" or p["morgen"]["stufen"][-1][0] != 840:
                raise ValueError("Ungültiger Morgentarif")
        if "event" in p:
            for t in p["event"]["zeit"] + p["event"]["einfahrt_und_zahlung"]:
                clock(t)
    ids = set()
    names = set()
    for entry in data["tarife"] + data["nur_id"]:
        if entry["name"] in names:
            raise ValueError("Doppelter Tarifname")
        names.add(entry["name"])
        if urlsplit(entry["quelle"]).scheme != "https" or not entry["stand"] or not entry["namen"]:
            raise ValueError(f"Fehlender Beleg für {entry['name']}")
        if entry["tarif"] != tariff_text(data["profile"][entry["profil"]]):
            raise ValueError(f"Text weicht von Preisregel ab: {entry['name']}")
        if not entry["ids"] or any(not x or x in ids for x in entry["ids"]) or len(set(entry["ids"])) != len(entry["ids"]):
            raise ValueError(f"Mehrdeutige Zuordnung: {entry['name']}")
        ids.update(entry["ids"])
    for entry in data["tarife"]:
        if not (47.2 <= entry["lat"] <= 55.1 and 5.8 <= entry["lon"] <= 15.1):
            raise ValueError("Ungültige Widget-Koordinaten")
    for entry in data["nur_id"] + data["gesperrt"]:
        if "lat" in entry or "lon" in entry:
            raise ValueError("Gesperrter Radius")
    for entry in data["nur_id"]:
        lat, lon = entry["pruefpunkt"]
        if not (47.2 <= lat <= 55.1 and 5.8 <= lon <= 15.1):
            raise ValueError("Ungültiger Kontrollpunkt")
    if any(entry["name"] in names for entry in data["gesperrt"]):
        raise ValueError("Gesperrte Anlage hat einen aktiven Tarif")
    for city in data["stadtzonen"].values():
        ends = {}
        for rule in city["zonen"]:
            start = date.fromisoformat(rule.get("ab", "0001-01-01"))
            end = date.fromisoformat(rule.get("bis", "9999-12-31"))
            if start >= end or start < ends.get(rule["zone"], date.min):
                raise ValueError("Überschneidende Tarifzeiträume")
            if rule["intervall_s"] <= 0 or rule["cent"] <= 0:
                raise ValueError("Ungültiger Zonentarif")
            ends[rule["zone"]] = end
        for binding in city.get("zuordnungen", []):
            if len(binding["ids"]) != 2 or any(x in ids for x in binding["ids"]):
                raise ValueError("Widersprüchliche Zonenzuordnung")
            ids.update(binding["ids"])
    return data


def _window(start, end, hours):
    """Halboffenes Zeitfenster. Eine Ausfahrt genau am Ende gehört noch dazu."""
    first, last = map(clock, hours)
    day = start.date()
    if first > last and start.time() < last:
        day -= timedelta(days=1)
    left = datetime.combine(day, first, BERLIN)
    right = datetime.combine(day + timedelta(days=first > last), last, BERLIN)
    return left <= start < right and end <= right


def _cost(rule, seconds):
    last, price = 0, 0
    for minutes, amount in rule.get("stufen", []):
        if seconds <= minutes * 60:
            return amount
        last, price = minutes * 60, amount
    if "pauschale" in rule:
        return rule["pauschale"]
    for last_hour, rate in rule.get("folgen", ()):
        upper = last_hour * 3600
        price += math.ceil((min(upper, seconds) - last) / 3600) * rate
        if seconds <= upper:
            return price
        last = upper
    if "weiter" not in rule:
        return price if "maximum" in rule and price == rule["maximum"] else None
    minutes, cents = rule["weiter"]
    total = price + math.ceil((seconds - last) / (minutes * 60)) * cents
    return min(total, rule.get("maximum", total))


def quote(profile, start, end, *, event=False, paid_at=None):
    """Nur für bestätigte Anlage und zugelassenen Aufenthalt. None bedeutet unbekannt."""
    seconds = duration(start, end)
    if seconds <= 0 or seconds > 86400:
        return None
    start, end = start.astimezone(BERLIN), end.astimezone(BERLIN)
    if event:
        special = profile.get("event")
        if not special or paid_at is None or not _window(start, end, special["zeit"]):
            return None
        first, last = map(clock, special["einfahrt_und_zahlung"])
        payment = paid_at.astimezone(BERLIN)
        if payment.date() == start.date() and first <= start.time() <= payment.time() <= last and payment <= end:
            return special["pauschale"]
        return None
    if "morgen" in profile:
        m = profile["morgen"]
        first, last = map(clock, m["einfahrt"])
        if start.weekday() != 5 and first <= start.time() <= last:
            if end.date() != start.date() or end.time() > clock(m["ausfahrt_bis"]):
                return None
            return _cost(m, seconds)
    for rule in (profile["tag"], profile.get("nacht")):
        if not rule or ("zeit" in rule and not _window(start, end, rule["zeit"])):
            continue
        if rule.get("grenze") in ("Kalendertag", "Tag") and start.date() != end.date():
            return None
        return _cost(rule, seconds)
    return None


def zone_rule(data, city, zone, at):
    """Nur explizit bestätigte Zone. Stichtag in Ortszeit, Ende exklusiv."""
    if at.utcoffset() is None:
        raise ValueError("Zeitpunkt ohne UTC-Offset")
    local = at.astimezone(BERLIN).date().isoformat()
    rules = data["stadtzonen"][city]
    for r in rules["zonen"]:
        if r["zone"] == zone and r.get("ab", "") <= local < r.get("bis", "9999-12-31"):
            return {**r, "zeit": r.get("zeit", rules["zeiten"][zone]),
                    "quelle": rules["aenderung"] if r.get("ab") == "2027-01-01" and "aenderung" in rules else rules["quelle"]}
    return None


def zone_quote(data, city, zone, start, end, *, holiday=None, ticket="automat", long_stay=False):
    """Parkautomat im bestätigten Gebiet. Kein Gratiswert aus fehlender Gültigkeit."""
    from .hours import covers

    seconds = duration(start, end)
    start, end = start.astimezone(BERLIN), end.astimezone(BERLIN)
    if seconds <= 0 or start.date() != end.date():
        return None
    rule = zone_rule(data, city, zone, start)
    if not rule or not covers(rule["zeit"], start, end, public_holiday=holiday):
        return None
    if ticket == "kalendertag" and long_stay:
        return rule.get("kalendertag_cent")
    if ticket != "automat":
        return None
    if "max_min" in rule and seconds > 60 * rule["max_min"]:
        if "max_zeit" not in rule or start.time() < clock(rule["max_zeit"].split("-")[1]):
            return None
    if "erste_30_cent" in rule:
        return rule["erste_30_cent"] + math.ceil(max(0, seconds - 1800) / rule["intervall_s"]) * rule["cent"]
    return math.ceil(seconds / rule["intervall_s"]) * rule["cent"]


def quote_record(row, start, end, *, holiday=None, ticket=None):
    """Referenz für unterstützte Regeln. Nicht belegte Aufenthalte ergeben None."""
    from .hours import covers

    seconds = duration(start, end)
    if seconds <= 0 or row.get("q") or row.get("fq") or row.get("cc") or row.get("preisstatus") == "Konflikt":
        return None
    try:
        if "h" in row and not covers(row["h"], start, end, public_holiday=holiday):
            return None
        if "m" in row:
            limit = re.fullmatch(r"(\d+) (minutes|hours)", row["m"])
            if not limit or seconds > int(limit[1]) * (60 if limit[2] == "minutes" else 3600):
                return None
        if "mc" in row:
            limit = re.fullmatch(r"(\d+) minutes @ \((.+)\)", row["mc"])
            if not limit or seconds > int(limit[1]) * 60 or not covers(limit[2], start, end, public_holiday=holiday):
                return None
        if "profil" in row:
            return quote(row["profil"], start, end)
        if "preisstaffeln" in row and row.get("t") and row.get("src") == "ulm":
            # Das Ulmer Preisblatt nennt Höchstbeträge und Sonderregeln, aber keine eindeutige
            # Abrechnung für alle Übergänge und Zeitpunkte.
            return None
        if "preisstaffeln" in row and row.get("t"):
            # Der städtische Kalender nennt konkrete Parkdauern, aber keine Rundung zwischen den Stufen.
            start, end = start.astimezone(BERLIN), end.astimezone(BERLIN)
            for rule in row["preisstaffeln"].values():
                if "zeit" in rule and not _window(start, end, rule["zeit"]):
                    continue
                if "zeit" not in rule and start.date() != end.date():
                    continue
                return next((amount for minutes, amount in rule["stufen"] if seconds == minutes * 60), None)
            return None
        if "fc" in row:
            spec = re.fullmatch(r"yes @ \((.+)\)", row["fc"])
            if not spec or not covers(spec[1], start, end, public_holiday=holiday):
                return None
        if row.get("f") == "no":
            return None if any(k in row for k in ("fc", "c", "t")) else 0
        if row.get("freiticket") and seconds <= row["freiticket"]["minuten"] * 60:
            return 0 if ticket == "freiticket" else None
        if "regel" in row:
            rule = row["regel"]
            date_local = start.astimezone(BERLIN).date().isoformat()
            if date_local != end.astimezone(BERLIN).date().isoformat() or not rule["ab"] <= date_local < rule.get("bis", "9999-12-31"):
                return None
            return math.ceil(seconds / rule["intervall_s"]) * rule["cent"] if ticket == "automat" else None
        charge = re.fullmatch(r"(\d+(?:[.,]\d{1,2})?) EUR/(?:hour|(\d+) minutes)", row.get("c", ""))
        if charge and cents(charge[1]) > 0 and int(charge[2] or 60) > 0:
            return math.ceil(seconds / (60 * int(charge[2] or 60))) * cents(charge[1])
    except (ValueError, KeyError, TypeError):
        return None
    return None
