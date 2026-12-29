"""Kommunale Preis- und Öffnungsangaben mit den Standortquellen abgleichen."""
import re
from hashlib import sha256

from . import operators
from .common import classify, conflict, stamp
from .hours import de_hours
from .sources import ChangedTariff

# Nur die fachlich geprüften Dokumentversionen gelten. Andere Fassungen müssen neu belegt werden.
DOCUMENTS = {
    "Ettlingen": (
        "https://www.ettlingen.de/site/Ettlingen-2021/get/params_E-1204660897_Dattachment/"
        "3527517/Parkflyer%20Ettlingen%20Stand%20Januar%202025.pdf",
        "0641571183886f93d48e99b8626a7c0b1a87bd9e636917746ce21b0752e94700"),
    "Rastatt": (
        "https://www.rastatt.de/site/Rastatt-Stadt/get/documents_E300407127/rastatt/Dateien/PDFs/"
        "2.%20Rathaus%20und%20Politik/Verwaltung/Ver%C3%B6ffentlichungen/Ortsrecht/Parken/"
        "Satzung%20der%20Stadt%20Rastatt%20%C3%BCber%20Parkgeb%C3%BChren%20%28Parkgeb%C3%BChrenordnung%29.pdf",
        "d51e5b49298d8829943ad042dc15e364f5202f0757fddd3e798d5ff5fa46440c"),
}
REUTLINGEN = ("https://www.reutlingen.de/de/Leben/Tourismus-Einkaufen/ParkenParkplatz"
              "?view=publish&item=parkingLocation&id=12")


def _document(sources, get, city):
    url, digest = DOCUMENTS[city]

    def read():
        if sha256(get(url)).hexdigest() != digest:
            raise ChangedTariff(f"{city}: Gebührenblatt geändert")
        return [{"id": city, "quelle": url, "ts": stamp(sources.clock()), "dokument_sha256": digest}]

    key = "satzung:" + city.lower()
    result = sources.store(key, read, url)
    return result[0] if result and sources.status[key]["status"] == "ok" else None


def _apply(row, document):
    data = row["daten"]
    if data.get("bemerkung") or data.get("broetchentaste") != "F" or row.get("q"):
        return
    city = data["gemeinde"]
    fee = data.get("gebuehren")
    max_stay = data.get("max_parkdauer")
    spec = de_hours(data.get("parkzeit"))
    if not spec or row.get("f") != "yes":
        return
    if city == "Ettlingen" and data.get("tarifzone") == "0" and fee == "je 30 min. = 1 Euro":
        if spec != "Mo-Fr 08:00-19:00; Sa 08:00-13:00" or max_stay != "2 Std.":
            return
        row.update(c="0.50 EUR/15 minutes", mc=f"120 minutes @ ({spec})")
    elif city == "Rastatt":
        if spec != "Mo-Fr 09:00-17:00; Sa 09:00-13:00":
            return
        zone = data.get("tarifzone")
        if zone == "1":
            conflict(row, "Rastatt: Automatenangabe und Taktung der Gebührenordnung widersprechen sich")
            row["q"] = 1
            return
        spec += "; PH off"
        if zone == "2" and fee == "je. 30 Min = 0,40 Euro" and max_stay == "3 Std.":
            row.update(t="0,40 € je 30 Minuten, Mindestparkdauer 15 Minuten, höchstens 180 Minuten",
                       mc=f"180 minutes @ ({spec})", mindestdauer_min=15)
        elif zone == "3" and fee == "je. Tag = 2,00 Euro" and max_stay == "1 Monat":
            row.update(t="2,00 € pro Tag, 8,00 € pro Woche, 16,00 € pro Monat", m="1 month")
        else:
            return
    else:
        return
    row.pop("f")
    row.update(fc=f"yes @ ({spec})", preisquelle=document["quelle"], preisstand=document["ts"],
               preisbeleg=document["dokument_sha256"])
    classify(row)


def collect(sources, get, records, stats):
    """Nur die passende Gemeinde, Automatenzone, Gebührenangabe und Höchstdauer zulassen."""
    for city in DOCUMENTS:
        rows = [r for r in records if r["src"] == "karlsruhe" and r["daten"]["gemeinde"] == city]
        document = _document(sources, get, city) if rows else None
        if document:
            for row in rows:
                _apply(row, document)
        stats[city.lower() + "_preise"] = sum(bool(r.get("c") or r.get("t")) for r in rows)


def _station(raw, now):
    text = operators.visible(raw)
    if "Bahnhof, Burkhardt+Weber-Straße 6 (Parkhaus)" not in text or "Burkhardt+Weber-Straße 6 72760 Reutlingen" not in text:
        raise ChangedTariff("Reutlingen: Bahnhofsanlage nicht bestätigt")
    if match := re.search(r"Öffnungszeiten: Montag-Samstag (\d\d?:\d\d-\d\d?:\d\d) Uhr Sonntag geschlossen ", text):
        opening = de_hours("Mo-Sa " + match[1])
    elif "Öffnungszeiten: durchgehend geöffnet" in text:
        opening = "24/7"
    else:
        opening = None
    if not opening:
        raise ChangedTariff("Reutlingen: Öffnungszeit nicht eindeutig")
    return {"id": "reutlingen:12", "h": opening, "quelle": REUTLINGEN, "ts": now}


def station(sources, get, mb, stats):
    """Der Gebührenbeleg gilt ausschließlich für die Anlage des Betreibers an Hausnummer 6."""
    row = next((r for r in mb if r["id"] == "parkapi:huefner:21"), None)
    if not row:
        return
    key = "reutlingen:bahnhof"
    result = sources.store(key, lambda: [_station(get(REUTLINGEN), stamp(sources.clock()))], REUTLINGEN)
    if result and sources.status[key]["status"] == "ok":
        row["stadt"] = result[0]
        if row.get("h") == result[0]["h"]:
            return
    row["betreiberhinweis"] = {k: row[k] for k in ("t", "h", "preisquelle", "preisstand") if k in row}
    row.pop("h", None)
    row["q"] = 1
    conflict(row, "Reutlingen: Öffnungszeiten der Bahnhofsanlage nicht übereinstimmend bestätigt")
    stats["reutlingen_konflikte"] += 1
