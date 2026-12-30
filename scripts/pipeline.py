"""Täglicher Bau mit getrennten Quellständen und lokalem Offline-Einstieg."""
import argparse
import json
import os
import platform
import subprocess
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

import pyproj
import shapely
from shapely.geometry import shape

from . import apcoa, bw_sites, cities, districts, ellwangen, heidelberg, holidays, huefner, konstanz
from . import mapping, meters, mobidata, municipal, munich, pack, pbw, prices, regional, streets, stuttgart, tariffs, ulm
from .build_tiles import blocked, doubtful_free, osm_records, restricted_rule
from .common import classify, conflict, day_charge, parse_stamp, stamp, tile_keys
from .sources import Sources, check_count, fetch, parkapi

OSM_URL = "https://download.geofabrik.de/europe/germany-latest.osm.pbf"
CITY_SOURCES = {
    "hamburg": (cities.hamburg, cities.HH_URL, "hamburg_garages"),
    "berlin": (cities.berlin, cities.BE_URL, "berlin_zones"),
    "koeln": (cities.koeln, cities.KOELN, "koeln_meters"),
    "karlsruhe": (cities.karlsruhe, cities.KA_URL, None),
    "karlsruhe_flaechen": (cities.karlsruhe_areas, cities.KA_AREAS, None),
    "bielefeld": (cities.bielefeld, cities.BIELEFELD, None),
}


def _osm_guard(stats, previous):
    """Der Pflichtbestand wird getrennt von allen zuschaltbaren Quellen geprüft."""
    for key in ("parking", "kept_lots", "kept_street_sides", "untagged_lots"):
        if not previous.get(key) or not stats.get(key):
            raise ValueError(f"Fehlender OSM-Vergleichswert {key}")
        check_count(key, stats[key], previous[key])
    for key in ("charge", "charge_conditional", "fee", "fee_conditional"):
        if previous.get(key):
            check_count(key, stats.get(key, 0), previous[key])
    if stats.get("osm_invalid", 0) > stats["parking"] * 0.01:
        raise ValueError("Zu viele ungültige OSM-Geometrien")


def _holidays(sources, previous, get):
    def load():
        grid, bw = holidays.fetch_raster(get, with_bw=True)
        pack.validate_holidays(grid)
        return [{"id": "holidays", "grid": grid, "bw": bw}]

    rows = sources.store("holidays", load, holidays.BASE)
    if rows:
        return rows[0]["grid"], rows[0].get("bw")
    # Übergang vom alten Datenbranch, der noch keine Quellsicherungen enthielt.
    legacy = sources.prev / "holidays.json"
    if legacy.exists() and not previous.get("sources"):
        grid = json.loads(legacy.read_bytes())
        pack.validate_holidays(grid)
        sources.status["holidays"]["legacy"] = previous["built"]
        return grid, None
    cells = list(tile_keys())
    i0, j0 = cells[0]
    height, width = cells[-1][0] - i0 + 1, cells[-1][1] - j0 + 1
    return {"i0": i0, "j0": j0, "step": holidays.STEP, "rows": [[0, width] for _ in range(height)],
            "unsicher": [f"{i}_{j}" for i, j in cells]}, None


def _cities(sources, stats, previous, get):
    rows, zones = [], []
    stats["hamburg_archiv"] = stats["koeln_preise_offen"] = 0
    for name, (parser, url, key) in CITY_SOURCES.items():
        initial = cities.hamburg_start if name == "hamburg" else None
        def load():
            rows = parser(get, stamp(sources.clock()))
            if name == "koeln" and rows and rows[0]["ts"] < sources.previous.get(name, {}).get("quellstand", ""):
                raise ValueError("Köln: ältere Automatenliste als bisher")
            return rows

        data = sources.store(name, load, url, baseline=previous.get(key, 0), initial=initial)
        info = sources.status[name]
        if "fetched" in info:
            stats[name + "_stand"] = info["fetched"][:10]
        if "error" in info:
            stats[name + "_error"] = info["error"]
        if name in ("berlin", "karlsruhe_flaechen"):
            zones.extend(data)
        else:
            rows.extend(data)
        if key:
            stats[key] = len(data)
        else:
            stats[name] = len(data)
        if name == "hamburg" and data:
            info["quellstand"] = data[0]["ts"]
        if name == "berlin" and data:
            holidays_mitte = sources.store("berlin_mitte", lambda: cities.berlin_mitte(get, stamp(sources.clock())),
                                           cities.BE_MITTE)
            if holidays_mitte and sources.status["berlin_mitte"]["status"] == "ok":
                for zone in data:
                    if zone["daten"].get("bezirk") == "Mitte":
                        zone["feiertagsquelle"] = holidays_mitte[0]["quelle"]
        if name == "koeln" and data:
            info["quellstand"] = data[0]["ts"]
            info.update(lizenz="dl-de/zero-2-0", lizenz_url=cities.KOELN_LICENSE, urheber="Stadt Köln")
            if data[0].get("preisquelle"):
                info["link"] = data[0]["preisquelle"]
            for row in data:
                row.update(quellenabruf=info["fetched"], lizenz=cities.KOELN_LICENSE)
            proof = sources.store("satzung:koeln", lambda: cities.koeln_order(get, stamp(sources.clock())),
                                  cities.KOELN_ORDER, metadata={"urheber": "Stadt Köln", "rolle": "Gebührenordnung"})
            stats["koeln_preise_offen"] = cities.koeln_prices(data, sources.date, proof[0] if proof else None)
            if stats["koeln_preise_offen"]:
                info.update(abweichung=True, error="Köln: Tarife werden je Automat umgestellt")
        if name == "hamburg" and info["status"] != "ok":
            archive = sources.store("hamburg_archiv", lambda: cities.hamburg_archive(get, stamp(sources.now)),
                                    cities.HH_CATALOG, baseline=120, metadata={"rolle": "Standorte ohne Preis"})
            if not archive:
                archive = sources.historical_locations("hamburg_archiv", cities.hamburg_archive_start)
            if archive:
                sources.status["hamburg_archiv"].update(url=archive[0]["archiv"], quellstand=archive[0]["ts"])
            stats["hamburg_archiv"] = len(archive) if not data else 0
            if not data:
                rows.extend(archive)
    stats["koeln_osm_priced"] = 0
    return rows, zones


def _stats(records, stats):
    mb = [r for r in records if "mb" in r]
    stats["mb_with_price"] = sum(bool(r.get("c") or r.get("t")) for r in mb)
    stats["mb_fee_times"] = sum(bool(r.get("fc")) for r in mb)
    stats["mb_free"] = sum(r["preisstatus"] == "Kostenfrei" for r in mb)
    stats["mb_unknown"] = sum(r["preisstatus"] == "Unbekannt" for r in mb)
    stats["mb_dup"] = sum(bool(r.get("nur_details")) for r in mb)
    stats["mb_errors"] = sum(info["status"] != "ok" for name, info in stats.get("sources", {}).items()
                             if name.startswith("parkapi:"))
    stats["historische_standorte"] = sum(info.get("archiv_count", 0) for info in stats.get("sources", {}).values())
    stats["hamburg_priced"] = sum(bool(r.get("c") or r.get("t")) for r in records if r["src"] == "hamburg")
    stats.setdefault("berlin_zone_sides", 0)
    stats.setdefault("berlin_zone_flaechen", 0)
    stats["koeln_freitickets"] = sum("freiticket" in row for row in records if row["src"] == "koeln")
    stats["koeln_tagestickets"] = sum("tagesticket" in row for row in records if row["src"] == "koeln")
    stats["koeln_preise"] = sum(bool(row.get("c") or row.get("t")) for row in records if row["src"] == "koeln")
    stats["tagestarife"] = sum(row.get("c", "").endswith(" EUR/day") and not row.get("nur_details") for row in records)


def _bw_stats(records, outline, areas=()):
    """Nur sichtbare Einträge. Die Geofabrik-Grenze dient der Statistik und nie einer Preiszuordnung."""
    area = shape(outline)
    shapely.prepare(area)
    west, south, east, north = area.bounds
    visible = []
    by_source = defaultdict(list)
    for row in records:
        if row.get("nur_details") or not (south <= row["a"] <= north and west <= row["o"] <= east):
            continue
        if not shapely.contains_xy(area, row["o"], row["a"]):
            continue
        visible.append(row)
        by_source[row["src"]].append(row)
    result = {"grenze": holidays.BASE + "baden-wuerttemberg.poly", "gesamt": districts.metrics(visible),
              "quellen": {key: districts.metrics(rows) for key, rows in by_source.items()}}
    if areas:
        result.update(districts.coverage(visible, areas))
    return result


def _check_price(row):
    """Ein alter oder unvollständiger Quellstand darf keine unbelegte Gebühr ausgeben."""
    if row.get("f") != "no" and not any(row.get(k) for k in ("c", "cc", "fc", "t")):
        return
    if row.get("preisquelle") and row.get("preisstand"):
        return
    row.pop("profil", None)
    row["q"] = 1
    conflict(row, "Preisbeleg oder Quellzeit fehlt")


def _assemble(records, stats, grid, zones, spots, data, rules, now, out, *, bw=None, areas=()):
    for key in ("radius_gesperrt", "tarif_gesperrt", "tarif_anlagen", "aliases", "stadtzonen"):
        stats.setdefault(key, 0)
    cities.apply_zones(records, [z for z in zones if z["src"] in ("berlin", "karlsruhe_flaechen")], stats)
    mapping.apply(records, data, rules, now, stats)
    for city in ("koeln", "duesseldorf", "freiburg"):
        if city in stats.get("sources", {}):
            streets.apply_meters(records, city, stats)
    # Auch ein wiederverwendeter Quellstand aus der Zeit vor der strengeren Prüfung muss sicher sein.
    for row in records:
        if row["src"] == "osm" and (blocked(row.get("tags", {})) or restricted_rule(row.get("tags", {}))):
            row.update(nur_details=True, q=1)
            conflict(row, "Nutzungsbeschränkung oder Parkverbot")
        if row.get("q") and ("c" in row or "t" in row):
            row.pop("c", None)
            row.pop("t", None)
            row.pop("e", None)
            row.pop("profil", None)
            classify(row)
        if row.get("t") and not row.get("c"):
            day_charge(row)
        _check_price(row)
    doubtful_free(records, stats)
    if "build_info" in stats:
        prices.plan(data, rules, records, stats)
    _stats(records, stats)
    stats["preisabdeckung"] = {"zeit": "Di 11:00–12:00 ohne Feiertag", "deutschland": streets.coverage(records)}
    for city, city_stats in stats.get("strassenpreise", {}).items():
        south, west, north, east = streets.BOUNDS[city]
        city_stats["abdeckung"] = streets.coverage(row for row in records
                                                    if south < row["a"] < north and west < row["o"] < east)
    if bw:
        stats["bw"] = _bw_stats(records, bw, areas)
    generation = pack.write(out, records, stats, grid, zones, spots, now)
    if pack.validate(out) != generation:
        raise ValueError("Fehler bei der Paketprüfung")
    return generation


def _osm(sources, previous, loader, stats):
    def load():
        rows, counts = loader()
        _osm_guard(counts, previous)
        stats.update(counts)
        return rows

    # Bei Netzfehlern darf ausschließlich der geprüfte Quellstand mit seiner ursprünglichen Zeit weiterlaufen.
    rows = sources.store("osm", load, OSM_URL, required=True, fallback_on=(ConnectionError, TimeoutError))
    if not rows:
        raise ValueError("Kein gültiger OSM-Auszug verfügbar: " + sources.status["osm"]["status"])
    if not stats:
        stats.update(previous["osm_stats"])
    _osm_guard(stats, previous)
    stats["osm_stats"] = dict(stats)
    return rows


def build(out, prev, osm_loader, *, now, get=fetch, retry=False, clock=None):
    """Der Loader liefert einen frisch geprüften OSM-Auszug und seine Kennzahlen."""
    out, prev = Path(out), Path(prev)
    if out.exists() and any(out.iterdir()):
        raise ValueError("Ausgabeverzeichnis muss leer sein")
    old = json.loads((prev / "stats.json").read_bytes())
    sources = Sources(prev, out, now, old, retry=retry, clock=clock)
    stats = defaultdict(int)
    osm = _osm(sources, old, osm_loader, stats)
    stats["build_info"] = {"revision": os.getenv("GITHUB_SHA"), "python": platform.python_version(),
                           "pyproj": pyproj.__version__, "shapely": shapely.__version__,
                           "tarife_sha256": pack.digest(tariffs.TARIFFS.read_bytes())}
    if retry:
        for key in ("mb_sites", "mb_spots_raw"):
            stats[key] = old.get(key, 0)
    data = tariffs.load()
    grid, bw = _holidays(sources, old, get)
    areas = districts.collect(sources, get)
    extras, zones = _cities(sources, stats, old, get)
    municipal.collect(sources, get, extras, stats)
    mb, spots = parkapi(sources, get, stats)
    stuttgart.collect(sources, get, osm, stats)
    zones.extend(munich.collect(sources, get, osm, stats))
    machines, meter_zones = meters.collect(sources, get)
    extras.extend(machines)
    zones.extend(meter_zones)
    apcoa.collect(sources, get, mb, data, stats)
    ellwangen.collect(sources, get, mb, osm, stats)
    huefner.collect(sources, get, mb, data, stats, osm=osm)
    municipal.station(sources, get, mb, stats)
    konstanz.collect(sources, get, osm + mb, stats)
    extras.extend(pbw.collect(sources, get, mb, stats, osm=osm))
    extras.extend(heidelberg.collect(sources, get, mb, stats))
    extras.extend(ulm.collect(sources, get, osm + mb, stats))
    extras.extend(bw_sites.collect(sources, get, osm + mb, stats))
    extras.extend(regional.collect(sources, get, osm + mb, stats))
    rules = mapping.operator_rules(sources, get, data)
    stats["sources"] = sources.status
    stats["retry"] = sources.retry()
    stats["warnings"] = sorted(k for k, v in sources.status.items() if v["status"] != "ok" or v.get("abweichung"))
    generation = _assemble(osm + extras + mb, stats, grid, zones, spots, data, rules, now, out, bw=bw, areas=areas)
    print(f"Generation {generation} mit {stats['records']} + {stats['u_records']} Widget-Zeilen")
    for name in stats["warnings"]:
        info = sources.status[name]
        reason = info.get("error") or ("Preisblatt geändert" if info.get("abweichung") else info["status"])
        print(f"::warning::{name} ({info['status']}): {reason}")
    if stats["heidelberg_konflikte"]:
        print(f"::warning::Heidelberg: {stats['heidelberg_konflikte']} widersprüchliche Preistabellen gesperrt")
    if stats["ulm_konflikte"]:
        print(f"::warning::Ulm: {stats['ulm_konflikte']} widersprüchliche Angaben gesperrt")
    if stats["pbw_gesperrt"]:
        print(f"PBW: {stats['pbw_gesperrt']} eingeschränkte oder gesperrte Parkangebote nur in den Details")
    for circle in stats.get("bw", {}).get("kreise", {}).values():
        if not circle["mit_preis"] or not circle["mit_oeffnungszeiten"]:
            print(f"::warning::{circle['typ']} {circle['name']}: {circle['mit_preis']} mit Preis, "
                  f"{circle['mit_oeffnungszeiten']} mit Öffnungszeiten")
    return generation


def _download_osm():
    """Nur der produktive Workflow ruft den großen Deutschland-Auszug ab."""
    with TemporaryDirectory(prefix="osm-") as directory:
        path = Path(directory)
        result = subprocess.run(["bash", str(pack.ROOT / "scripts" / "osm_extract.sh"), directory])
        if result.returncode == 75:
            raise ConnectionError("Geofabrik: Download nach Wiederholungen fehlgeschlagen")
        result.check_returncode()
        ts = (path / "timestamp").read_text().strip()
        parse_stamp(ts)
        rows, stats = osm_records(path / "parking.geojsonseq", path / "street.geojsonseq", ts)
        stats["osm_stand"] = ts
        stats["osm_md5"] = (path / "checksum").read_text().split()[0]
        stats["osmium"] = (path / "osmium-version").read_text().splitlines()[0]
        return rows, stats


def refresh(argv):
    args = argparse.ArgumentParser(description="Täglicher Bau aus den öffentlichen Quellen")
    args.add_argument("out", type=Path)
    args.add_argument("--previous", required=True, type=Path)
    args.add_argument("--retry", action="store_true")
    options = args.parse_args(argv)

    def utc_now():
        return datetime.now(timezone.utc)

    build(options.out, options.previous, _download_osm, now=utc_now(), retry=options.retry, clock=utc_now)


def build_local(parking, out, streets):
    """Aus vorhandenen Dateien bauen. Diese Variante hat keinen Netzwerkzugriff."""
    now = datetime.now(timezone.utc)
    rows, counts = osm_records(parking, streets, stamp(now))
    stats = defaultdict(int, counts)
    if os.getenv("MB_SITES") and os.getenv("MB_SOURCES"):
        extra, mb_stats = mobidata.load(os.environ["MB_SITES"], os.environ["MB_SOURCES"])
        rows.extend(extra)
        stats.update(mb_stats)
    out.mkdir(parents=True, exist_ok=True)
    if (out / "holidays.json").exists():
        grid = json.loads((out / "holidays.json").read_bytes())
    else:
        keys = list(tile_keys())
        i0, j0 = keys[0]
        grid = {"step": holidays.STEP, "i0": i0, "j0": j0,
                "rows": [[0, keys[-1][1] - j0 + 1] for _ in range(keys[-1][0] - i0 + 1)],
                "unsicher": [f"{i}_{j}" for i, j in keys]}
    stats["offline"] = True
    data = tariffs.load()
    rules = {e["name"]: {"profil": data["profile"][e["profil"]], "tarif": e["tarif"], "quelle": e["quelle"],
                         "stand": data["geprueft"], "status": "manuell"} for e in data["tarife"] + data["nur_id"]}
    _assemble(rows, stats, grid, [], [], data, rules, now, out)
