"""Kommunale Parkscheinautomaten in Düsseldorf und Freiburg."""
import json
import re
from datetime import date
from hashlib import sha256

from shapely import Point, STRtree
from shapely.geometry import shape

from . import cities, operators, streets
from .common import cents, charge, classify, parse_stamp, point, stamp
from .hours import de_hours
from .sources import ChangedTariff

LICENSE = "https://www.govdata.de/dl-de/by-2-0"
DU = "https://opendata.duesseldorf.de/dataset/standorte-der-parkscheinautomaten-im-stadtgebiet-der-landeshauptstadt-d%C3%BCsseldorf"
DU_GOV = "https://data.gov.de/suche/daten/standorte-der-parkscheinautomaten-im-stadtgebiet-der-landeshauptstadt-dusseldorf"
DU_LAW = "https://www.duesseldorf.de/verkehrsmanagement/mobil-in-duesseldorf/mit-dem-auto/parkgebuehren"
FR = ("https://geoportal.freiburg.de/wfs/gut_parken/gut_parken?SERVICE=WFS&VERSION=2.0.0&REQUEST=GetFeature"
      "&TYPENAMES=ms:{}&OUTPUTFORMAT=application/json;%20subtype=geojson;%20charset=utf-8&SRSNAME=EPSG:4326")
FR_METERS = FR.format("psa")
FR_ZONES = FR.format("parkgebzonen")
FR_RESIDENTS = FR.format("bewohnerparken")
FR_LAW = ("https://www.freiburg.de/pb/site/Freiburg/get/documents_E-708100738/freiburg/daten/ortsrecht/"
          "07%20Verkehr/OrtsR_07_04.pdf")
FR_DIGEST = "eee383854d51124b8114974394013f216e3f7a02fab95ece92505492ce395c43"
FR_FEES = {1: (420, 2100, 50), 2: (350, 1750, 50), 3: (180, 900, 30)}


def _metadata(author):
    return {"urheber": author, "lizenz": "dl-de/by-2-0", "lizenz_url": LICENSE}


def _du_url(page):
    urls = re.findall(r"https://opendata\.duesseldorf\.de/sites/default/files/parkscheinautomaten_(\d{4})\.geojson",
                      page.decode("utf-8"))
    if not urls:
        raise ValueError("Düsseldorf: keine datierte GeoJSON-Datei")
    return "https://opendata.duesseldorf.de/sites/default/files/parkscheinautomaten_" + max(urls) + ".geojson"


def _du_document(get, now):
    text = operators.visible(get(DU_LAW))
    normalized = re.sub(r"\s*/\s*", "/", text)
    if not all(token in normalized for token in ("Zone 1a 0,90 Euro/12 Minuten werktags 9-22 Uhr",
                                                  "Zone 1b 0,90 Euro/12 Minuten werktags 9-20 Uhr",
                                                  "Zone 2 0,60 Euro/12 Minuten werktags 9-20 Uhr",
                                                  "0,40 Euro/12 Minuten Mo.-So. 7-20 Uhr")):
        raise ChangedTariff("Düsseldorf: Tarifsätze geändert")
    return [{"id": "satzung:duesseldorf", "ts": now, "quelle": DU_LAW, "sha256": sha256(text.encode()).hexdigest()}]


def duesseldorf(get, now):
    try:
        url = _du_url(get(DU))
    except (OSError, ValueError):
        url = _du_url(get(DU_GOV))
    data = json.loads(get(url))
    parse_stamp(data["timeStamp"])
    rows = []
    for f in cities._features(data, crs="CRS84"):
        p = f["properties"]
        x, y = f["geometry"]["coordinates"]
        if f["geometry"]["type"] != "Point" or not 6.60 < x < 6.95 or not 51.1 < y < 51.36:
            raise ValueError("Düsseldorf: ungültiger Automatenstandort")
        if not p["psa_nr"].isdigit() or not p["standort"] or not p["app_sms_zone"]:
            raise ValueError("Düsseldorf: fehlende Automatenangabe")
        date.fromisoformat(p["_last_update"])
        if p["_last_update"] > now[:10]:
            raise ValueError("Düsseldorf: zukünftiger Stand")
        details = {k: v for k, v in p.items() if k != "email"}
        row = {**point(y, x), "id": "duesseldorf:" + p["psa_nr"], "src": "duesseldorf", "k": "street_side",
               "n": "Straßenrand " + p["standort"].strip(), "ts": p["_last_update"], "daten": details, "so": "Düsseldorf",
               "quelle": url, "lizenz": LICENSE, "dateistand": data["timeStamp"]}
        rate = re.fullmatch(r"(\d+,\d\d) € pro Stunde", p["tarifgebuehr"])
        spec = de_hours(p["tarifzeiten"])
        if not rate or not spec or p["hoechstparkzeit"] not in ("ohne", "2 h"):
            raise ValueError("Düsseldorf: unbekanntes Gebührenformat")
        amount = cents(rate[1])
        if (amount, spec, p["hoechstparkzeit"]) in {
                (450, "Mo-Sa 09:00-22:00; PH off", "2 h"), (450, "Mo-Sa 09:00-20:00; PH off", "ohne"),
                (300, "Mo-Sa 09:00-20:00; PH off", "ohne"), (200, "Mo-Su 07:00-20:00", "ohne")}:
            row.update(c=charge(amount // 5, 12), fc=f"yes @ ({spec})", preisquelle=url, preisstand=row["ts"])
            if p["hoechstparkzeit"] == "2 h":
                row["mc"] = f"120 minutes @ ({spec})"
        classify(row)
        rows.append(row)
    return rows


def _fr_features(get, url, key, kind):
    data = json.loads(get(url))
    features = data["features"]
    if data["type"] != "FeatureCollection" or not features or data["numberMatched"] != len(features):
        raise ValueError("Freiburg: unvollständiger WFS")
    if len({f["properties"][key] for f in features}) != len(features):
        raise ValueError("Freiburg: doppelte IDs")
    for f in features:
        geom = shape(f["geometry"])
        if (geom.geom_type != kind or not geom.is_valid or geom.is_empty
                or not (7.5 < geom.bounds[0] <= geom.bounds[2] < 8.1 and 47.8 < geom.bounds[1] <= geom.bounds[3] < 48.2)):
            raise ValueError("Freiburg: ungültige Geometrie")
        yield f


def _fr_areas(get, source, url, now):
    rows = []
    for f in _fr_features(get, url, "fid", "Polygon"):
        p = f["properties"]
        if source == "freiburg_zonen":
            if not all(k in p for k in ("parkgebuehrenzone", "parkgebuehr_je_stunde", "tages-parkpauschale")):
                raise ValueError("Freiburg: fehlende Zonendaten")
        elif p["prinzip"] not in ("Trennprinzip", "Mischprinzip"):
            raise ValueError("Freiburg: unbekannte Bewohnerregel")
        rows.append({"id": source + ":" + str(p["fid"]), "src": source, "ts": now, "geometrie": f["geometry"],
                     "daten": p, "quelle": url, "lizenz": LICENSE})
    return rows


def freiburg(get, now):
    rows = []
    for f in _fr_features(get, FR_METERS, "gid", "Point"):
        p = f["properties"]
        if not all(k in p for k in ("aktiv", "standort", "gebuehrenzone", "hoechstparkdauer_in_h", "laufzeiten")):
            raise ValueError("Freiburg: unvollständiger Automat")
        if not isinstance(p["aktiv"], bool) or not p["standort"]:
            raise ValueError("Freiburg: unklarer Betriebszustand")
        x, y = f["geometry"]["coordinates"]
        row = {**point(y, x), "id": "freiburg:" + str(p["gid"]), "src": "freiburg", "ts": now,
               "n": "Straßenrand " + p["standort"], "k": "street_side", "so": "Freiburg", "daten": p,
               "quelle": FR_METERS, "lizenz": LICENSE}
        if not p["aktiv"] or p["gebuehrenzone"] == 4 or streets.NO_STREET.search(p["standort"]):
            row.update(nur_details=True, q=1)
        elif p["gebuehrenzone"] in FR_FEES and p.get("tarif_in_euro_h") is not None:
            amount, _, minimum = FR_FEES[p["gebuehrenzone"]]
            spec = de_hours(" ".join(p["laufzeiten"].split()))
            duration = p["hoechstparkdauer_in_h"]
            if spec and cents(str(p["tarif_in_euro_h"])) == amount and duration in (1, 2, 24):
                row.update(c=charge(amount, 60), fc=f"yes @ ({spec})", preisquelle=FR_METERS, preisstand=now,
                           mindestbetrag_cent=minimum, mc=f"{duration * 60} minutes @ ({spec})")
        classify(row)
        rows.append(row)
    return rows


def _fr_document(get, now):
    if sha256(get(FR_LAW)).hexdigest() != FR_DIGEST:
        raise ChangedTariff("Freiburg: Gebührenordnung geändert")
    return [{"id": "satzung:freiburg", "ts": now, "quelle": FR_LAW, "sha256": FR_DIGEST}]


def _fr_rules(meters, zones, residents, document):
    shapes = [shape(z["geometrie"]) for z in zones]
    index = STRtree(shapes)
    restricted = STRtree([shape(z["geometrie"]) for z in residents if z["daten"]["prinzip"] == "Trennprinzip"])
    for row in meters:
        if row.get("nur_details"):
            continue
        p = row["daten"]
        location = Point(row["o"], row["a"])
        ids = index.query(location, predicate="within")
        if len(restricted.query(location, predicate="intersects")):
            row.update(nur_details=True, q=1, grund="Freiburg: Bewohnergebiet mit Trennprinzip")
        if not document or not residents or len(ids) != 1 or row.get("q") or not row.get("c"):
            row.pop("c", None)
            classify(row)
            continue
        zone = zones[ids[0]]
        values = zone["daten"]
        if (str(p["gebuehrenzone"]) != values["parkgebuehrenzone"]
                or values["parkgebuehr_je_stunde"] != row["c"].split()[0].replace(".", ",") + " €"):
            row.pop("c")
            row["hinweis"] = "Freiburg: Automatenpreis und Zone nicht eindeutig"
            classify(row)
            continue
        row.update(zone=zone["id"], gebuehrenordnung=FR_LAW, satzungsstand=document["ts"],
                   satzungsbeleg=document["sha256"])
        if p["hoechstparkdauer_in_h"] == 24:
            day = FR_FEES[p["gebuehrenzone"]][1]
            if values["tages-parkpauschale"] == f"{day // 100},{day % 100:02d} €":
                amount = str(day // 100) if day % 100 == 0 else f"{day // 100}.{day % 100:02d}"
                row["c"] += f"; {amount} EUR/day"
                row["ticketdauer_min"] = 1440
        classify(row)


def collect(sources, get):
    """Die Rohstände bleiben unabhängig, damit ein einzelner Ausfall keinen anderen Bestand ersetzt."""
    rows, zones = [], []
    for name, load, url, count, author, law, document in (
            ("duesseldorf", duesseldorf, DU, 732, "Landeshauptstadt Düsseldorf", DU_LAW, _du_document),
            ("freiburg", freiburg, FR_METERS, 548, "Stadt Freiburg, www.freiburg.de", FR_LAW, _fr_document)):
        metadata = _metadata(author)
        meters = sources.store(name, lambda: load(get, stamp(sources.clock())), url, baseline=count, metadata=metadata)
        info = sources.status[name]
        if not meters:
            continue
        info.update(link=meters[0]["quelle"], quellstand=max(row["ts"] for row in meters))
        if name == "duesseldorf":
            info["dateistand"] = meters[0]["dateistand"]
        for row in meters:
            row["quellenabruf"] = info["fetched"]
        proof = sources.store("satzung:" + name, lambda: document(get, stamp(sources.clock())), law,
                              metadata={"urheber": author, "rolle": "Gebührenordnung"})
        if name == "duesseldorf":
            for row in meters:
                if proof:
                    row.update(gebuehrenordnung=law, satzungsstand=proof[0]["ts"], satzungsbeleg=proof[0]["sha256"])
                else:
                    row.pop("c", None)
                    classify(row)
        else:
            areas = []
            for key, endpoint, minimum in (("freiburg_zonen", FR_ZONES, 39), ("freiburg_bewohner", FR_RESIDENTS, 25)):
                data = sources.store(key, lambda: _fr_areas(get, key, endpoint, stamp(sources.clock())), endpoint,
                                     baseline=minimum, metadata=metadata)
                for zone in data:
                    zone["quellenabruf"] = sources.status[key]["fetched"]
                areas.append(data)
                zones.extend(data)
            _fr_rules(meters, *areas, proof[0] if proof else None)
        rows.extend(meters)
    return rows, zones
