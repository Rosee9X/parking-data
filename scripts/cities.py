"""Öffentliche Stadtquellen. Automaten, Anlagen und Flächen haben eigene IDs."""
import csv
import io
import json
import re
import zipfile
from datetime import date, datetime
from hashlib import sha256
from pathlib import Path
from xml.etree import ElementTree

from pyproj import Transformer
from shapely import LineString, STRtree
from shapely.geometry import shape
from shapely.ops import transform

from .common import STREET, cents, charge, classify, parse_stamp, point
from .hours import complementary_hours, de_hours
from .operators import visible
from .sources import ChangedTariff
from .tariffs import tariff_text

HH_URL = ("https://geodienste.hamburg.de/wfs_parkhaeuser?service=WFS&version=1.1.0&request=GetFeature"
          "&typeName=de.hh.up:parkhaeuser&outputFormat=application/geo%2Bjson&srsName=EPSG:4326")
HH_HITS = HH_URL.split("&outputFormat")[0] + "&resultType=hits"
HH_START = Path(__file__).with_name("hamburg-2026-12-28.json")
HH_ARCHIVE_START = Path(__file__).with_name("hamburg-archiv-2026-05-20.json")
HH_CATALOG = "https://suche.transparenz.hamburg.de/dataset/parkhaeuser-hamburg17"
HH_ARCHIVE = "https://archiv.transparenz.hamburg.de/hmbtgarchive/HMDK/parkhaeuser_json_255591_snap_7.zip"
BE_URL = ("https://gdi.berlin.de/services/wfs/parkraumbewirtschaftung?service=WFS&version=2.0.0&request=GetFeature"
          "&typeNames=parkraumbewirtschaftung:parkzonen&outputFormat=application/json&srsName=EPSG:4326")
BE_MITTE = ("https://www.berlin.de/ba-mitte/politik-und-verwaltung/aemter/amt-fuer-buergerdienste/"
            "buergeraemter/artikel.244758.php")
KOELN = "https://www.offenedaten-koeln.de/dataset/parkscheinautomaten-koeln"
KOELN_GOV = "https://data.gov.de/suche/daten/parkscheinautomaten-in-koeln"
KOELN_ORDER = "https://www.stadt-koeln.de/mediaasset/content/bekanntmachungen/2026/2026.12.18_0257-01_parkgebuehrenordnung.pdf"
KOELN_CHANGE = date(2026, 12, 19)
KOELN_SHA = "5ca62d1ffd2837d2dc2722a4edef24efca710e2828fda96928a2592f818a8a95"
KOELN_LICENSE = "https://www.govdata.de/dl-de/zero-2-0"
BIELEFELD = ("https://bielefeld01.de/md/WFS/parkplaetze/01?OUTPUTFORMAT=text%2Fcsv&REQUEST=GetFeature"
             "&SERVICE=WFS&SRSNAME=EPSG%3A4326&TYPENAME=parkplaetze_p&VERSION=1.1.0")
KA_URL = ("https://mobil.trk.de/geoserver/TBA/ows?service=WFS&version=1.0.0&request=GetFeature"
          "&typeName=TBA%3Aparkscheinautomaten&outputFormat=application%2Fjson")
KA_AREAS = KA_URL.replace("parkscheinautomaten", "parkscheinautomaten_flaechen")


def _features(data, count=None, crs="4326"):
    features = data["features"]
    if data["type"] != "FeatureCollection" or not isinstance(features, list) or not features:
        raise ValueError("Leere oder ungültige WFS-Antwort")
    if "crs" in data and not data["crs"]["properties"]["name"].endswith(":" + crs):
        raise ValueError("Unerwartetes Koordinatensystem")
    if count is None:
        count = data["numberMatched"]
    if len(features) != count or data.get("numberReturned", count) != count or data.get("numberMatched", count) != count:
        raise ValueError("WFS-Antwort unvollständig")
    if any(link.get("rel") == "next" for link in data.get("links", [])):
        raise ValueError("WFS enthält weitere Seiten")
    ids = {f["id"] for f in features}
    if len(ids) != count or not all(ids):
        raise ValueError("Ungültige WFS-IDs")
    return features


def _xy(feature, region):
    geom = feature["geometry"]
    if geom["type"] != "Point":
        raise ValueError("WFS-Punkt erwartet")
    x, y = geom["coordinates"][:2]
    if region == "Hamburg":
        if x > 40:
            x, y = y, x
        if not (53.3 <= y <= 53.8 and 9.6 <= x <= 10.4):
            raise ValueError("Hamburger Koordinate außerhalb des Stadtgebiets")
    elif region == "Karlsruhe":
        if not (300000 <= x <= 600000 and 5200000 <= y <= 5600000):
            raise ValueError("Ungültige UTM-Koordinaten")
    return x, y


def _hh_price(text):
    """Einfache vollständige Kurzparkerregeln. Sondertarife bleiben im Quelltext."""
    if not text:
        return None
    lines = [" ".join(line.split()) for line in text.splitlines() if line.strip()]
    lines = [line for line in lines if not re.match(r"Dauer(?:stell)?parken\b|Dauerstellplatz pro Monat", line, re.I)]
    if not lines or len(lines) > 3:
        return None
    base = re.fullmatch(r"Pro (Stunde|halbe Stunde|30 Minuten):\s*([\d,.]+)\s*€", lines[0], re.I)
    if not base:
        return None
    amount = cents(base[2])
    if not amount:
        return None
    unit = 60 if base[1].lower() == "stunde" else 30
    day = {"weiter": [unit, amount]}
    result = {"tag": day}
    if len(lines) > 1:
        maximum = re.fullmatch(r"Tagesmaximum:?\s*([\d,.]+)\s*€", lines[1], re.I)
        if not maximum or cents(maximum[1]) < amount:
            return None
        day.update(maximum=cents(maximum[1]), grenze="Tag")
    if len(lines) == 3:
        night = re.fullmatch(r"Nachtparken \((\d{1,2}:\d\d)\s*[-–]\s*(\d{1,2}:\d\d) Uhr\): "
                             r"pro Stunde: ([\d,.]+)\s*€, Höchstsatz: ([\d,.]+)\s*€", lines[2], re.I)
        if not night:
            return None
        start, end = [datetime.strptime(t, "%H:%M").strftime("%H:%M") for t in night.groups()[:2]]
        hourly, cap = cents(night[3]), cents(night[4])
        if not hourly or cap < hourly or start <= end:
            return None
        day["zeit"] = [end, start]
        result["nacht"] = {"zeit": [start, end], "weiter": [60, hourly], "maximum": cap, "grenze": "Zeitfenster"}
    return result


def hamburg(fetch, now):
    hits = ElementTree.fromstring(fetch(HH_HITS))
    count = int(hits.attrib["numberOfFeatures"])
    data = json.loads(fetch(HH_URL))
    return _hamburg_rows(_features(data, count), hits.attrib["timeStamp"])


def hamburg_start():
    """Geprüfter WFS-Stand für die erste Übernahme, ohne temporäre Belegungsdaten."""
    data = json.loads(HH_START.read_bytes())
    return _hamburg_rows(_features(data), data["timeStamp"]), data["timeStamp"]


def _hamburg_rows(features, timestamp):
    parse_stamp(timestamp)
    rows = []
    for f in features:
        p = f["properties"]
        name, price = p["name"], p.get("preise")
        if not name or not isinstance(p["art"], str):
            raise ValueError("Ungültiger Hamburger Eintrag")
        x, y = _xy(f, "Hamburg")
        kind = {"Parkhaus": "multi-storey", "Parkplatz": "surface", "Tiefgarage": "underground"}[p["art"]]
        row = {**point(y, x), "id": "hamburg:" + f["id"], "src": "hamburg", "ts": timestamp,
               "n": name, "k": kind, "daten": p}
        if p.get("stellplaetze_gesamt"):
            row["cap"] = p["stellplaetze_gesamt"]
        if p.get("oeffnungszeit") == "täglich 24 Stunden":
            row["h"] = "24/7"
        elif p.get("oeffnungszeit"):
            if spec := de_hours(p["oeffnungszeit"]):
                row["h"] = spec
            else:
                row["q"] = 1
        if re.search(r"nur für|Anlieger|geschlossen|reserviert|Kunden|Hotelgäste", price or "", re.I):
            row["q"] = 1
        if price and price.strip().lower() == "keine gebühren":
            row["f"] = "no"
        elif price and re.search(r"\d\s*€", price):
            row["f"] = "yes"
            profile = _hh_price(price)
            if profile:
                row["profil"] = profile
                if "nacht" in profile or "maximum" in profile["tag"]:
                    row["t"] = tariff_text(profile)
                else:
                    unit, amount = profile["tag"]["weiter"]
                    row["c"] = charge(amount, unit)
        if row.get("q"):
            for key in ("t", "c", "profil"):
                row.pop(key, None)
        if row.get("c") or row.get("t") or row.get("f") == "no":
            row.update(preisquelle=HH_URL, preisstand=timestamp)
        if row["id"] == "hamburg:DE.HH.UP_PARKHAEUSER_10002":
            row["hinweis"] = "WFS-Tarif weicht vom Betreiber ab"
        classify(row)
        rows.append(row)
    return rows


def hamburg_archive(fetch, now):
    """Der amtliche Archivstand belegt nur Standorte. Keine alten Preise oder Belegungswerte übernehmen."""
    try:
        catalog = fetch(HH_CATALOG).decode("utf-8")
    except OSError:
        url = HH_ARCHIVE
    else:
        urls = set(re.findall(r"https://archiv\.transparenz\.hamburg\.de/hmbtgarchive/HMDK/"
                              r"parkhaeuser_json_\d+_snap_\d+\.zip", catalog))
        if len(urls) != 1:
            raise ValueError("Kein eindeutiges Hamburger Archiv")
        url = urls.pop()
    with zipfile.ZipFile(io.BytesIO(fetch(url))) as archive:
        info = archive.getinfo("de_hh_up_parkhaeuser_EPSG_4326.json")
        if info.file_size > 5_000_000:
            raise ValueError("Zu großes Hamburger Archiv")
        data = json.loads(archive.read(info))
        date = datetime(*info.date_time).date().isoformat()
    return _hamburg_archive_rows(data, date, url)


def hamburg_archive_start():
    """Der feste Archivstand enthält ausschließlich ID, Namen, Art und Koordinaten."""
    data = json.loads(HH_ARCHIVE_START.read_bytes())
    _features(data, count=120)
    rows = _hamburg_archive_rows(data, "2026-05-20", HH_ARCHIVE)
    if len(rows) != 120 or any(not row["n"] for row in rows):
        raise ValueError("Hamburg: unvollständiges Standortarchiv")
    return rows


def _hamburg_archive_rows(data, date, url):
    rows = []
    for f in _features(data, len(data["features"])):
        if not f["geometry"]:
            continue
        x, y = f["geometry"]["coordinates"][:2]
        if not (53.3 <= y <= 53.8 and 9.6 <= x <= 10.4):
            continue
        p = f["properties"]
        kind = {"parkhaus": "multi-storey", "parkplatz": "surface", "tiefgarage": "underground",
                "straßenrand": "street_side"}[p["art"].lower()]
        row = {**point(y, x), "id": "hamburg_archiv:" + f["id"], "src": "hamburg_archiv",
               "n": p["name"], "k": kind, "ts": date, "q": 1, "layer": "u", "archiv": url}
        classify(row)
        rows.append(row)
    return rows


def berlin(fetch, now):
    data = json.loads(fetch(BE_URL))
    zones = []
    for f in _features(data):
        p = f["properties"]
        number = p["parkzone"]
        if not number or not p["zeiten"] or not p["gebuehr"]:
            raise ValueError("Berliner Zone unvollständig")
        geom = shape(f["geometry"])
        if not geom.area or not geom.is_valid or not (13.0 < geom.bounds[0] < 13.9 and 52.2 < geom.bounds[1] < 52.8):
            raise ValueError("Ungültige Berliner Geometrie")
        row = {"id": f"berlin:{number}", "src": "berlin", "ts": data["timeStamp"],
               "geometrie": f["geometry"], "daten": p}
        fee = re.fullmatch(r"([\d.,]+)\s*(?:Euro|EUR|€)", p["gebuehr"].strip(), re.I)
        times = re.sub(r"(?<=\w\w)(?:,| /)\s+(?=\d)", " ", p["zeiten"])
        # Bei einer exakt verdoppelten Angabe steht dasselbe Zeitfenster zweimal im WFS.
        half = len(times) // 2
        if times[:half] == times[half:]:
            times = times[:half]
        spec = de_hours(times)
        if fee and spec:
            row.update(c=charge(cents(fee[1]), 60), fc=f"yes @ ({spec})")
        # Hinweise auf Teilgebiete haben keine eigene Geometrie und bleiben am Zonendatensatz.
        zones.append(row)
    return zones


def berlin_mitte(fetch, now):
    """Der Bezirk bestätigt die Feiertagsregel und die Ausnahme für Zone 29 getrennt vom WFS."""
    text = visible(fetch(BE_MITTE))
    if ("gesetzliche Feiertage, die auf einen Werktag fallen" not in text
            or "wie Sonntage zu behandeln sind" not in text
            or "keine Pflicht zur Entrichtung von Parkgebühren" not in text
            or "Eine Ausnahme bildet die Parkzone 29" not in text or "365 (366) Tagen" not in text):
        raise ChangedTariff("Berlin-Mitte: Feiertagsregel geändert")
    return [{"id": "berlin_mitte:feiertage", "ts": now, "quelle": BE_MITTE}]


def _csv(raw, fields, delimiter=","):
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")), delimiter=delimiter, strict=True)
    if not reader.fieldnames or len(set(reader.fieldnames)) != len(reader.fieldnames) or not fields <= set(reader.fieldnames):
        raise ValueError("CSV-Spalten fehlen oder sind doppelt")
    for row in reader:
        if None in row or None in row.values():
            raise ValueError("Abgeschnittene CSV-Zeile")
        yield row


def koeln_file(page):
    """Neueste eindeutig datierte Ressource der Stadt. Keine externen Downloadziele."""
    urls = re.findall(r'''href=["']((?:https://(?:www\.)?offenedaten-koeln\.de)?/sites/default/files/uploaded_resources/'''
                      r'''parkscheinautomat_(\d{4}-\d{2})\.csv)["']''', page, re.I)
    if not urls:
        raise ValueError("Köln: keine datierte CSV")
    url, latest = max(urls, key=lambda match: (match[1], match[0].startswith("https://www.")))
    datetime.strptime(latest, "%Y-%m")
    if url.startswith("/"):
        url = "https://www.offenedaten-koeln.de" + url
    return url, latest


def koeln(fetch, now):
    try:
        url, month = koeln_file(fetch(KOELN).decode("utf-8"))
    except (OSError, ValueError):
        url, month = koeln_file(fetch(KOELN_GOV).decode("utf-8"))
    if month > now[:7]:
        raise ValueError("Köln: Automatenliste aus der Zukunft")
    fields = {"psa_nr", "aufstellort", "abschnitt_von", "abschnitt_bis", "stellplaetze", "15min_frei",
              "hoehstparkdauer", "tagesgebuehr", "gebuehr", "zeiteinheit", "gebuehrenzeiten",
              "epsg_25832_x", "epsg_25832_y"}
    transformer = Transformer.from_crs(25832, 4326, always_xy=True)
    rows = []
    for p in _csv(fetch(url), fields):
        x, y = transformer.transform(float(p["epsg_25832_x"]), float(p["epsg_25832_y"]), errcheck=True)
        if not (50.7 <= y <= 51.2 and 6.7 <= x <= 7.3):
            raise ValueError("Kölner Automat außerhalb des Stadtgebiets")
        if not p["psa_nr"].isdigit() or any(p[k] not in ("ja", "nein") for k in ("15min_frei", "tagesgebuehr")):
            raise ValueError("Ungültige Automaten-ID oder Tarifoption")
        row = {**point(y, x), "id": "koeln:" + p["psa_nr"], "src": "koeln", "ts": month, "daten": p,
               "k": "street_side", "n": "Straßenrand " + p["aufstellort"], "so": "Köln"}
        if p["stellplaetze"].isdigit():
            row["cap"] = int(p["stellplaetze"])
        amount = re.fullmatch(r"(\d+(?:[,.]\d{1,2})?)\s*€", p["gebuehr"])
        unit = re.fullmatch(r"(\d+)\s*min\.?", p["zeiteinheit"])
        spec = de_hours(p["gebuehrenzeiten"])
        if spec and amount and unit:
            row["fc"] = f"yes @ ({spec})"
            row["c"] = charge(cents(amount[1]), int(unit[1]))
            row.update(preisquelle=url, preisstand=month)
            if p["hoehstparkdauer"].isdigit():
                row["mc"] = f"{int(p['hoehstparkdauer']) * 60} minutes @ ({spec})"
        if p["15min_frei"] == "ja":
            row["freiticket"] = {"minuten": 15, "parkschein": True, "danach": "volle Zeit"}
        if p["tagesgebuehr"] == "ja":
            row["tagesticket"] = True
        classify(row)
        rows.append(row)
    return rows


def koeln_order(fetch, now):
    if sha256(fetch(KOELN_ORDER)).hexdigest() != KOELN_SHA:
        raise ChangedTariff("Köln: Gebührenordnung geändert")
    return [{"id": "satzung:koeln", "ts": now, "quelle": KOELN_ORDER, "sha256": KOELN_SHA}]


def _koeln_special(data):
    street = data.get("aufstellort", "")
    return ("Zoobrücke links" in street or
            (street.startswith(("Riehler Str.", "Riehler Straße"))
             and {data.get("abschnitt_von"), data.get("abschnitt_bis")} == {"Frohngasse", "An der Schanz"}))


def koeln_prices(rows, today, proof=None):
    """Während der Umstellung nur belegte Untergrenzen für den normalen Kurzzeittarif ausgeben."""
    withheld = 0
    for row in rows:
        if today < KOELN_CHANGE:
            continue
        data = row.get("daten", {})
        special = _koeln_special(data)
        if proof and special:
            row["sondertarif"] = {"cent": 600, "minuten": 720, "quelle": KOELN_ORDER,
                                 "hinweis": "Nach Umstellung des Automaten"}
        if proof and not special and not row.get("freiticket") and not row.get("tagesticket"):
            row.update(gebuehrenordnung=KOELN_ORDER, satzungsstand=proof["ts"], satzungsbeleg=proof["sha256"])
            if row["ts"] >= "2026-12" and row.get("c") in ("0.50 EUR/6 minutes", "0.25 EUR/6 minutes"):
                continue
            if row.get("c") in ("1.00 EUR/15 minutes", "0.50 EUR/15 minutes"):
                row["e"] = "ab"
                classify(row)
                continue
        for field in ("c", "freiticket", "tagesticket", "e"):
            row.pop(field, None)
        row.update(gebuehrenordnung=KOELN_ORDER, hinweis="Köln: aktueller Betrag am Automaten offen")
        classify(row)
        withheld += 1
    return withheld


def _ka_table(p):
    """Stufen sind nur dann ein einheitlicher Minutenpreis, wenn die ganze Tabelle passt."""
    prices = p.get("gebuehren")
    if not prices or p.get("broetchentaste") not in ("F", None) or p.get("bemerkung"):
        return None
    steps = []
    for text in prices.split("; "):
        m = re.fullmatch(r"(\d+) min = ([\d,.]+) €", text)
        if m:
            steps.append((int(m[1]), cents(m[2])))
        elif not re.fullmatch(r"Tagespauschale = [\d,.]+ €", text):
            return None
    if len(steps) < 2:
        return None
    unit, amount = steps[0]
    if any((mins, cents_) != (unit * n, amount * n) for n, (mins, cents_) in enumerate(steps, 1)):
        return None
    return charge(amount, unit)


def karlsruhe(fetch, now):
    data = json.loads(fetch(KA_URL))
    transformer = Transformer.from_crs(25832, 4326, always_xy=True)
    rows = []
    for f in _features(data, crs="25832"):
        p = f["properties"]
        if p["gemeinde"] in ("Haguenau", "Saverne"):
            continue
        x, y = transformer.transform(*_xy(f, "Karlsruhe"), errcheck=True)
        row = {**point(y, x), "id": f"karlsruhe:{p['id']}", "src": "karlsruhe", "ts": p["stand"],
               "k": "street_side", "n": "Straßenrand " + (p["standort"] or p["gemeinde"]), "daten": p}
        if p.get("stellplaetze"):
            row["cap"] = p["stellplaetze"]
        if "im Bau" in row["n"]:
            row.update(q=1, nur_details=True)
        elif p.get("gebuehren"):
            row["f"] = "yes"
            spec = de_hours((p.get("parkzeit") or "").split("; Tagespauschale")[0])
            price = _ka_table(p)
            if spec and price:
                row.pop("f")
                row["fc"], row["c"] = f"yes @ ({spec})", price
                if match := re.fullmatch(r"(\d+) Std\.", p.get("max_parkdauer") or ""):
                    row["mc"] = f"{int(match[1]) * 60} minutes @ ({spec})"
                if p.get("max_parkdauer") == "24 h":
                    row["m"] = "1440 minutes"
                row.update(preisquelle=KA_URL, preisstand=row["ts"])
            if "Tagespauschale" in p["gebuehren"]:
                row["tagesticket"] = True
        classify(row)
        rows.append(row)
    return rows


def karlsruhe_areas(fetch, now):
    data = json.loads(fetch(KA_AREAS))
    transformer = Transformer.from_crs(25832, 4326, always_xy=True)
    zones = []
    for f in _features(data, crs="25832"):
        p = f["properties"]
        geom = transform(transformer.transform, shape(f["geometry"]))
        if not geom.area or not geom.is_valid or p["gemeinde"] != "Karlsruhe":
            raise ValueError("Ungültige Karlsruher Fläche")
        zones.append({"id": f"karlsruhe_flaechen:{p['id']}", "src": "karlsruhe_flaechen", "ts": p["stand"],
                      "geometrie": geom.__geo_interface__, "daten": p})
    return zones


def bielefeld(fetch, now):
    fields = {"WKT", "gid", "bez", "typ", "oeffi", "kundenp", "gebuehren", "zufahrt", "kapazitaet"}
    rows = []
    for p in _csv(fetch(BIELEFELD), fields, ";"):
        if not p["gid"] or not p["typ"]:
            raise ValueError("Bielefelder ID oder Typ fehlt")
        pos = re.fullmatch(r"POINT \((\d+\.\d+) (\d+\.\d+)\)", p["WKT"])
        if not pos:
            raise ValueError("Bielefelder Punkt fehlt")
        x, y = float(pos[1]), float(pos[2])
        if not (51.8 < y < 52.3 and 8.2 < x < 8.9):
            raise ValueError("Bielefelder Koordinaten außerhalb des Stadtgebiets")
        row = {**point(y, x), "id": "bielefeld:" + p["gid"], "src": "bielefeld", "ts": now,
               "n": p["bez"] or "Parkplatz", "daten": p, "q": 1}
        row["k"] = {"P": "surface", "T": "underground", "H": "multi-storey"}[p["typ"][0]]
        if p["kapazitaet"].isdigit():
            row["cap"] = int(p["kapazitaet"])
        if p["oeffi"] != "J" or p["kundenp"] != "N" or p["gebuehren"] == "Ausweis":
            row["nur_details"] = True
        elif p["gebuehren"] in ("Ja", "J", "Parkscheinautomat, Handyparken"):
            row["f"] = "yes"
        # Die Stadt kennzeichnet die öffentliche Nutzbarkeit ausdrücklich als veraltet.
        classify(row)
        rows.append(row)
    return rows


def _berlin_fee(row, zone):
    """Eine negative OSM-Bedingung ist nur mit positivem Grundwert und identischem Wochenplan auswertbar."""
    ref = row.get("tags", {}).get("zone")
    number = zone["id"].split(":", 1)[1]
    if ref and ref not in (number, number.split("-", 1)[0]):
        return False
    condition = row.get("fc")
    if not condition:
        return row.get("f") == "yes"
    if condition == zone["fc"]:
        return True
    if row.get("f") != "yes":
        return False
    free = re.fullmatch(r"no @ \(([^()]+)\)", condition)
    if not free:
        return False
    return complementary_hours(zone["fc"][7:-1], free[1])


def apply_zones(records, zones, stats):
    """Nur vollständige, eindeutige geometrische Deckung. Keine Radius- oder Straßennamen-Preise."""
    if not zones:
        return
    polygons = [shape(zone["geometrie"]) for zone in zones]
    index = STRtree(polygons)
    for row in records:
        if "linie" in row:
            geom = LineString(row["linie"])
        elif "flaeche" in row and row.get("src") == "osm" and row.get("k") in STREET:
            geom = shape(row["flaeche"])
        else:
            continue
        ids = index.query(geom, predicate="intersects")
        if row.get("f") == "no" and any(zones[i]["src"] == "berlin" for i in ids):
            # Lokale Ausnahmen sind möglich. Die Stadtzone allein belegt weder einen Preis noch Gratisparken.
            row["fq"] = 1
            row["hinweis"] = "OSM-Gratisangabe in einer Berliner Parkgebührenzone"
            classify(row)
        if len(ids) != 1 or not polygons[ids[0]].covers(geom):
            continue
        zone = zones[ids[0]]
        if zone["src"] == "karlsruhe_flaechen":
            if "linie" in row:
                row["zone"] = zone["id"]
                stats["karlsruhe_zone_sides"] += 1
            continue
        row["zone"] = zone["id"]
        if row.get("q") or row.get("fq") or row.get("preisstatus") == "Konflikt":
            continue
        if "c" not in zone or any(k in row for k in ("c", "cc", "t")) or not _berlin_fee(row, zone):
            continue
        row.update(c=zone["c"], fc=zone["fc"], preisquelle=zone["id"], preisstand=zone["ts"])
        if zone.get("feiertagsquelle"):
            row["feiertagsquelle"] = zone["feiertagsquelle"]
            if zone["id"] != "berlin:29":
                row["fc"] = zone["fc"][:-1] + "; PH off)"
        row.pop("f", None)
        classify(row)
        stats["berlin_zone_sides"] += 1
        if "linie" not in row:
            stats["berlin_zone_flaechen"] += 1
