"""Calw: die Stadt liefert die Lage, Stadtwerke und Tarifblätter die Gebühren."""
import re
from hashlib import sha256

from . import operators
from .common import cents, conflict, point

BASE = "https://www.stadtwerke-calw.de/parkhaeuser/"
CITY = "https://www.calw.de/attraktionen/parkhaus-"
PDF = "https://www.stadtwerke-calw.de/wp-content/uploads/2026/02/260201_Parktarife_"
# Seitentitel, amtliche Anschrift, Stadt-ID, Name im Preisblatt und geprüfter Dokumentstand.
SITES = {
    "haggasse": ("Haggasse", "Haggasse", "93883752e8", "Haggasse",
                 "2c710c1f53413f51ba29f93c986c63c7847de3b46361520d3f9228ee116d146a"),
    "zob": ("ZOB", "Bischofstraße 10", "e2127bacf6", "ZOB",
            "17b5d1df83fc650bf2807ad3d39519a7ed56a1662db78a5df9cae378f969bbfa"),
    "calwer-markt": ("Calwer Markt", "Lederstraße 4", "46de7a5d65", "Calwer-Markt",
                     "f6fdb60f9fe66bf04de9a958b6d0a4e0eaaee349171246b96eea12cbdd462f8b"),
    "kaufland": ("Kaufland", "In der Insel 1", "db3f8779b2", "Kaufland",
                 "98629d5e4890f6a56c814ad9499079a6a704c0d7fffc7b3e251f21e7897a4f02"),
    "heumaden": ("P&R Heumaden", "Ziegelbachweg 1", "fffdc6a6e5", None, None),
}


def index(raw):
    html = raw.decode("utf-8")
    text = operators.visible(raw)
    if "Parken in Calw Hier finden Sie unsere Parkhäuser" not in text:
        raise ValueError("Calw: Verzeichnis nicht bestätigt")
    links = set(re.findall(r'href="' + re.escape(BASE) + r'parkhaus-([a-z-]+)/"', html))
    opened = "Alle Parkhäuser sind rund um die Uhr geöffnet" in text
    return [{"id": name, "url": BASE + "parkhaus-" + name + "/", "rund_um_die_uhr": opened}
            for name in sorted(links)]


def _city_url(key):
    return CITY + ("pr-" if key == "heumaden" else "") + key + "-" + SITES[key][2]


def _location(key, raw, url):
    name, street, _, _, _ = SITES[key]
    html = raw.decode("utf-8")
    text = operators.visible(raw)
    address = f"{street} 75365 Calw" + ("-Heumaden" if key == "heumaden" else "")
    coords = re.findall(r'href="https://maps\.google\.com/maps\?daddr=([\d.]+)%2C([\d.]+)"', html)
    if (not text.startswith(f"Parkhaus {name} | calw.de ") or f"{address} Telefon" not in text
            or f'href="{url}"' not in html or len(coords) != 1):
        raise ValueError("Calw: Standort oder Betreiberlink unklar")
    lat, lon = map(float, coords[0])
    if not (48.70 <= lat <= 48.73 and 8.72 <= lon <= 8.78):
        raise ValueError("Calw: Koordinaten außerhalb des Stadtgebiets")
    return {**point(lat, lon), "n": "Parkhaus " + name, "s": street, "k": "multi-storey",
            "ort": "Calw", "adresse": address, "standortquelle": _city_url(key)}


def _heumaden(text):
    section = operators._between(text, "Tarife Parkhaus P&R Heumaden ", "Parkverstoß bei nicht bezahltem Parkentgelt")
    match = re.fullmatch(r"\(24/7 - Montag bis Sonntag durchgehend geöffnet\) Keine Bargeldzahlung "
                         r"Kurzparkertarif: Ausfahrt innerhalb von 15 Minuten kostenfrei "
                         r"Bis 1 Stunde: (\d{1,3},\d\d) € Bis 2 Stunden: (\d{1,3},\d\d) € "
                         r"Ab 3 Stunden: (\d{1,3},\d\d) € \(Tarife gültig für 24 Stunden ab Einfahrt\)", section)
    if not match:
        raise ValueError("Calw: Heumaden, geänderte Kurzparkregel")
    first, second, third = map(cents, match.groups())
    if not 0 < first <= second <= third:
        raise ValueError("Calw: Heumaden, Preisstufen widersprüchlich")
    return {"h": "24/7", "pr": 1, "f": "yes", "zahlung": "Ohne Bargeld",
            "t": (f"Ausfahrt innerhalb 15 Min. kostenfrei; bis 1 Std. {match[1]} €, bis 2 Std. {match[2]} €, "
                  f"ab 3 Std. {match[3]} €; gültig für 24 Std. ab Einfahrt"),
            "tarifdetails": {"ausfahrt_kostenfrei_min": 15, "bis_60_min_cent": first, "bis_120_min_cent": second,
                             "ab_3_std_cent": third, "gueltigkeit_ab_einfahrt_h": 24}}


def _sheet(key, url, raw):
    """Die Tarifabschnitte addieren sich. Die Obergrenzen gelten nur innerhalb des jeweiligen Abschnitts."""
    if sha256(raw).hexdigest() != SITES[key][4]:
        raise ValueError("Calw: Tarifblatt geändert")
    if key == "zob":
        free = 60
        amounts = (110, 170, 240, 310, 380, 440, 510, 580, 650, 710, 780, 1000)
    else:
        free = 30
        amounts = (200, 270, 340, 400, 470, 540, 610, 670, 740, 810, 870, 940, 1100)
    limits = (60, 90, 120, 150, 180, 210, 240, 300, 360, 420, 480, 540, 720)
    tiers = list(zip(limits[-len(amounts):], amounts))
    first = f"{tiers[0][1] // 100},{tiers[0][1] % 100:02d}"
    text = (f"Bis {free} Min. kostenfrei; bis {tiers[0][0]} Min. {first} €; 9-12 Std. {amounts[-1] // 100} €; "
            "Tag Mo-Fr 07:30-19:30, Sa 07:30-18:00; Nacht Mo-Fr 19:30-07:30 max. 3 €; "
            "Sa 18:00-Mo 07:30 max. 7,50 €; Feiertag max. 3 €; Abschnitte werden addiert")
    details = {"stand": "2026-02-01", "freiparkdauer_min": free, "stufen_min_cent": tiers,
               "tag": "Mo-Fr 07:30-19:30; Sa 07:30-18:00",
               "nacht": {"zeit": "Mo-Fr 19:30-07:30", "maximum_cent": 300},
               "wochenende": {"zeit": "Sa 18:00-Mo 07:30", "maximum_cent": 750},
               "feiertag": {"zeit": "00:00-23:59", "maximum_cent": 300}, "abschnitte_addieren": True}
    if key == "kaufland":
        details["einkauf"] = "90 Min. einschließlich der ersten 30 Min. mit QR-Code am Kassenautomaten"
        text += "; mit Kaufland-QR am Automaten insgesamt 90 Min. frei"
    return {"t": text, "f": "yes", "preisquelle": url, "preisbeleg": SITES[key][4], "tarifdetails": details}


def site(page, get):
    key, url = page["id"], page["url"]
    name, street, _, filename, _ = SITES[key]
    row = _location(key, get(_city_url(key)), url)
    raw = get(url)
    html = raw.decode("utf-8")
    text = operators.visible(raw)
    address = street if key != "calwer-markt" else "Lederstraße"
    if f"Menü Menü Parkhaus {name} {address}, 75365 Calw" not in text:
        raise ValueError("Calw: Betreiberseite weicht ab")
    if re.search(r"\b(?:gesperrt|geschlossen|nur für Dauerparker|nur für Kunden)\b", text, re.I):
        row.update(q=1, nur_details=True)
        conflict(row, "Calw: Zugang eingeschränkt")
        return row
    if page["rund_um_die_uhr"]:
        row["h"] = "24/7"
    if match := re.search(r"Auf einen Blick: ([1-9]\d{0,3}) Parkplätze", text):
        row["cap"] = int(match[1])
    if match := re.search(r"Einfahrtshöhe: (\d,\d\d) m", text):
        row["einfahrtshoehe"] = match[1] + " m"
    if match := re.search(r"(\d{1,2}) (?:E-Ladeplätze|Wallboxen)", text[text.index("Auf einen Blick:"):]):
        row["ladepunkte"] = int(match[1])
    try:
        if key == "heumaden":
            row.update(_heumaden(text))
        else:
            url = PDF + filename + ".pdf"
            links = re.findall(r'href="([^"]+\.pdf)"', html)
            if [link for link in links if "Parktarife" in link] != [url]:
                raise ValueError("Calw: Verweis auf Tarifblatt geändert")
            row.update(_sheet(key, url, get(url)))
    except ValueError as error:
        conflict(row, str(error))
    return row
