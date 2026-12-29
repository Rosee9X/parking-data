"""Contipark: Stadtverzeichnisse und einzelne, räumlich bestätigte Pkw-Anlagen."""
import json
import re

from . import operators
from .common import cents, conflict, point

BASE = "https://www.contipark.de/de/parken/"
# Das Verzeichnis ergänzt neue Anlagen derselben Stadt. Die Ortsgrenzen dienen nur der Plausibilität.
CITIES = {"freudenstadt": ("Freudenstadt", 48.44, 48.49, 8.38, 8.45, 2),
          "pforzheim": ("Pforzheim", 48.86, 48.92, 8.65, 8.75, 1)}
AMOUNT = r"(\d{1,3},\d\d) €"
REGULAR = "Reguläres Parkentgelt "
INTERVALS = (r"Mo - So 00:00 - 24:00 Zeiteinheit Preis erste 30 Minuten " + AMOUNT +
             r" je weitere angefangene 15 Minuten \(ab 31\. Minute\) " + AMOUNT +
             r" Höchstsatz pro 24 Stunden " + AMOUNT + r" Mo - So 19:00 - 07:00 Zeiteinheit Preis Pauschale " + AMOUNT)
HOURLY = (r"Mo - (Sa|So) 00:00 - 24:00 Zeiteinheit Preis je angefangene Stunde " + AMOUNT +
          r" Höchstsatz pro 24 Stunden " + AMOUNT)


def index(raw, city):
    text = operators.visible(raw)
    if not text.startswith("Parken in " + CITIES[city][0] + " "):
        raise ValueError("Contipark: Stadtverzeichnis nicht erkannt")
    links = set(re.findall(r'href="(/de/parken/' + city + r'/[a-z0-9-]+/)"', raw.decode("utf-8")))
    return [{"id": path.rstrip("/").split("/")[-1], "url": "https://www.contipark.de" + path} for path in sorted(links)]


def _tariff(text):
    section = operators._between(text, REGULAR, "Alle Angaben ohne Gewähr")
    regular, _, card = section.partition(" Pcard ")
    if " Pcard " in card or not card.startswith("Mo - "):
        raise ValueError("Contipark: unklare Kundenkartentarife")
    if match := re.fullmatch(INTERVALS, regular):
        first, later, cap, night = map(cents, match.groups())
        if not (0 < first <= cap and 0 < later <= cap and 0 < night <= cap):
            raise ValueError("Contipark: Beträge widersprüchlich")
        price = (f"Erste 30 Min. {match[1]} €, danach je angefangene 15 Min. {match[2]} €; "
                 f"max. {match[3]} € pro 24 Std.; 19:00-07:00 Pauschale {match[4]} €")
        details = {"erste_min": 30, "erste_cent": first, "weitere_min": 15, "weitere_cent": later,
                   "maximum_24h_cent": cap, "nacht": {"zeit": "19:00-07:00", "pauschale_cent": night}}
    elif match := re.fullmatch(HOURLY, regular):
        last_day, amount, cap = match.groups()
        if not 0 < cents(amount) <= cents(cap):
            raise ValueError("Contipark: Stundenpreis oder Höchstsatz unplausibel")
        price = f"Mo-{last_day} je angefangene Stunde {amount} €; max. {cap} € pro 24 Std."
        if last_day == "Sa":
            price += "; Sonntag unbekannt"
        details = {"tage": "Mo-" + last_day, "intervall_min": 60, "cent": cents(amount),
                   "maximum_24h_cent": cents(cap)}
    else:
        raise ValueError("Contipark: unbekannte Kurzparkregel")
    return {"t": price, "tarifdetails": details}


def site(raw, city, url):
    html = raw.decode("utf-8")
    blocks = re.findall(r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', html, re.S)
    locations = [obj for obj in map(json.loads, blocks) if isinstance(obj, dict) and obj.get("@type") == "ParkingFacility"]
    if len(locations) != 1:
        raise ValueError("Contipark: eindeutiger Standort fehlt")
    facility = locations[0]
    name, address, geo = facility["name"], facility["address"], facility["geo"]
    locality, south, north, west, east, _ = CITIES[city]
    text = operators.visible(raw)
    if (facility["url"] != url or not text.startswith(f"{name} in {locality} | Contipark ")
            or address["addressCountry"] != "DE" or address["addressRegion"] != "Baden-Württemberg"
            or address["addressLocality"] != locality or not address["streetAddress"]
            or not re.fullmatch(r"\d{5}", address["postalCode"])
            or not name.startswith(("Tiefgarage ", "Parkhaus ", "Parkplatz "))):
        raise ValueError("Contipark: Adresse oder Anlagenname weicht ab")
    lat, lon = geo["latitude"], geo["longitude"]
    if not (south <= lat <= north and west <= lon <= east):
        raise ValueError("Contipark: Standort außerhalb des Stadtgebiets")
    kind = {"Tiefgarage": "underground", "Parkhaus": "multi-storey", "Parkplatz": "surface"}
    row = {**point(lat, lon), "n": name, "s": address["streetAddress"], "ort": locality,
           "adresse": f"{address['streetAddress']}, {address['postalCode']} {locality}",
           "k": kind[name.split()[0]]}
    if re.search(r"\b(?:gesperrt|geschlossen|nur für Dauerparker|nur für Kunden)\b", text, re.I):
        row.update(q=1, nur_details=True)
        conflict(row, "Contipark: Zugang eingeschränkt")
        return row
    if match := re.search(r"Kfz-Stellplätze Gesamtanzahl ([1-9]\d{0,3})\b", text):
        row["cap"] = int(match[1])
    if match := re.search(r"Durchfahrtshöhe (\d,\d\d?) m", text):
        row["einfahrtshoehe"] = match[1] + " m"
    if match := re.search(r"Behinderten-Stellplätze (\d{1,3})\b", text):
        row["behindertenstellplaetze"] = int(match[1])
    spec = facility["openingHoursSpecification"]
    if (spec.get("dayOfWeek") == ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
            and spec.get("opens") == "00:00" and spec.get("closes") == "23:59"
            and "Öffnungszeiten Durchgehend geöffnet 00:00 - 24:00 Kundenhinweis" in text):
        row["h"] = "24/7"
    else:
        row["q"] = 1
        conflict(row, "Contipark: Öffnungszeiten nicht übereinstimmend bestätigt")
        return row
    try:
        row.update(_tariff(text))
    except ValueError as error:
        conflict(row, str(error))
    return row
