"""Stuttgart-City: Satzung, Straßenzüge in Ci3 und Gebührenzeit für Kurzparker."""
from datetime import date
from hashlib import sha256

from . import operators
from .common import STREET, classify, stamp
from .sources import ChangedTariff

CITY = "https://www.stuttgart.de/organigramm/leistungen/parken-in-der-gebuehrenzone-stuttgart-city-ausnahmegenehmigung-beantragen"
LAW = "https://www.stuttgart.de/medien/ibs/1-18.pdf"
SHEET = "https://www.stuttgart.de/medien/ibs/Gebuehrenzone-Stuttgart-City-3.pdf"
DOCUMENTS = {LAW: "ccc14ae147becc58fe1d832661db48feff451a924def46210c3fad58f05670aa",
             SHEET: "e4ab4a0e012cf809e2bf3cf53f91f1f870caa4eaf9e2f4dae7221b77f3c65ea2"}
START = date(2026, 10, 1)
HOURS = "Mo-Sa 08:00-22:00; PH off"
# Das Verzeichnis führt beide Straßen in ihrer gesamten Länge. Für die Gratis-Korrektur zählt zusätzlich die OSM-ID.
CORRECTIONS = {"osm:node/4082690189": "Rotebühlplatz", "osm:way/317404979:right": "Münzstraße"}
STREETS = frozenset(CORRECTIONS.values())


def _read(get, now):
    info = get(CITY)
    text = operators.visible(info)
    if ("Gebührenzone Stuttgart-City gilt: Alle Parkplätze sind von 8 bis 22 Uhr kostenpflichtig." not in text
            or "Parkdauer bleibt auf eine Stunde beschränkt." not in text
            or "Sonn- und Feiertage sind für alle Nutzer gebührenfrei" not in text
            or 'href="/medien/ibs/Gebuehrenzone-Stuttgart-City-3.pdf"' not in info.decode("utf-8")):
        raise ChangedTariff("Stuttgart: Gebührenzeit oder Straßenverzeichnis geändert")
    for url, digest in DOCUMENTS.items():
        if sha256(get(url)).hexdigest() != digest:
            raise ChangedTariff("Stuttgart: Satzung oder Straßenverzeichnis geändert")
    return [{"id": "stuttgart:Ci3", "ts": now, "preisbeleg": DOCUMENTS[LAW], "strassenbeleg": DOCUMENTS[SHEET],
             "quelle": LAW, "strassenverzeichnis": SHEET, "zeitenquelle": CITY}]


def _tariff(row, proof):
    row.pop("f", None)
    row.update(fc=f"yes @ ({HOURS})", mc=f"60 minutes @ ({HOURS})", preisstand=proof["ts"], preisquelle=LAW,
               t="Bis 10 Minuten 1,40 €, jede weitere angefangene Minute 0,10 €, höchstens 60 Minuten",
               profil={"tag": {"stufen": [[10, 140]], "weiter": [1, 10]}},
               zone=proof["id"], preisbeleg=proof["preisbeleg"], strassenbeleg=proof["strassenbeleg"],
               zeitenquelle=CITY, strassenverzeichnis=SHEET)
    classify(row)


def _in_city(lat, lon):
    return 48.76 < lat < 48.80 and 9.16 < lon < 9.19


def collect(sources, get, osm, stats):
    """Erst die Stadt und den Straßennamen abgleichen, dann die belegte Kurzparkerregel übernehmen."""
    stats["stuttgart_city_preise"] = 0
    if sources.date < START:
        return
    key = "stuttgart_city"
    proof = sources.store(key, lambda: _read(get, stamp(sources.clock())), CITY,
                          metadata={"anbieter": "Landeshauptstadt Stuttgart"})
    verified = sources.status[key]["status"] == "ok"
    for row in osm:
        if row.get("k") not in STREET or row.get("s") not in STREETS:
            continue
        if not _in_city(row["a"], row["o"]):
            continue
        corrected = CORRECTIONS.get(row["id"]) == row["s"]
        if not corrected and row.get("f") != "yes":
            continue
        if corrected and row.get("f") == "no":
            # Bei einer Störung bleibt die widerlegte Gratisangabe gesperrt.
            row.pop("f")
            row.pop("preisquelle", None)
            row.pop("preisstand", None)
            classify(row)
        if not verified or row.get("q") or row.get("preisstatus") == "Konflikt":
            continue
        if any(k in row for k in ("fc", "cc", "c", "t", "m", "mc", "d")):
            continue
        if row["tags"].get("capacity:disabled", "").isdigit() and not row.get("cap"):
            continue
        if any(not _in_city(lat, lon) for lon, lat in row.get("linie", ())):
            continue
        _tariff(row, proof[0])
        stats["stuttgart_city_preise"] += 1
