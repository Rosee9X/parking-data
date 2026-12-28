"""Vollständige Teilbestände je Quelle. Ein Fehler ersetzt niemals einen fremden Datensatz."""
import gzip
import hashlib
import json
import re
import time
from csv import Error as CsvError
from http.client import HTTPException
from collections import defaultdict
from xml.etree.ElementTree import ParseError as ElementTreeError
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qs, urljoin, urlsplit
from urllib.request import Request, urlopen
from zipfile import BadZipFile

from pyproj.exceptions import ProjError
from shapely.errors import GEOSException

from . import mobidata
from .common import encode, parse_stamp, stamp
from .tariffs import BERLIN

PARKAPI = "https://api.mobidata-bw.de/park-api/api/public/v3/"
MAX_AGE_DAYS = 21
MAX_RESPONSE = 96 * 1024 * 1024
SOURCE_ERRORS = (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError,
                 CsvError, ElementTreeError, ProjError, GEOSException, HTTPException, BadZipFile)


class ChangedTariff(ValueError):
    """Ein tatsächlich geänderter Tarif darf nicht durch einen alten ersetzt werden."""


def fetch(url, timeout=45, tries=3):
    """Nur öffentliche HTTPS-Quellen. Zeitüberschreitungen und temporäre Fehler begrenzt wiederholen."""
    if urlsplit(url).scheme != "https":
        raise ValueError("Nur HTTPS")
    request = Request(url, headers={"User-Agent": "parking-data (https://github.com/Rosee9X/parking-data)"})
    for attempt in range(tries):
        try:
            with urlopen(request, timeout=timeout) as response:
                if urlsplit(response.geturl()).hostname != urlsplit(url).hostname:
                    raise ValueError("Unerwartetes Weiterleitungsziel")
                raw = response.read(MAX_RESPONSE + 1)
                if not raw or len(raw) > MAX_RESPONSE:
                    raise ValueError("Leere oder übergroße Antwort")
                return raw
        except (OSError, HTTPException) as error:
            if isinstance(error, HTTPError) and error.code not in (408, 429, 500, 502, 503, 504):
                raise
            if attempt + 1 == tries:
                raise
            time.sleep(3 * (attempt + 1))


def api_pages(fetch, endpoint):
    """ParkAPI v3. Folgepfade, Gesamtzahl und stabile IDs auch über Seitengrenzen prüfen."""
    original = PARKAPI + endpoint
    current = original
    base = urlsplit(original)
    total, rows, visited, ids = None, [], set(), set()
    for _ in range(100):
        if current in visited:
            raise ValueError("ParkAPI: Seitenzyklus")
        visited.add(current)
        data = json.loads(fetch(current))
        count, items = data["total_count"], data["items"]
        if type(count) is not int or count < 0 or not isinstance(items, list):
            raise ValueError("ParkAPI: ungültige Seitenstruktur")
        if total is None:
            total = count
        if total != count or len(rows) + len(items) > total:
            raise ValueError("ParkAPI: inkonsistente Gesamtzahl")
        for item in items:
            if item["id"] in ids:
                raise ValueError("ParkAPI: doppelte ID")
            ids.add(item["id"])
        rows.extend(items)
        path = data.get("next_path")
        if not path:
            if len(rows) != total:
                raise ValueError("ParkAPI: unvollständige Antwort")
            return rows
        if not items or len(rows) >= total:
            raise ValueError("ParkAPI: unerwartete Folgeseite")
        current = urljoin("https://api.mobidata-bw.de/park-api/", path.lstrip("/"))
        target = urlsplit(current)
        if (target.scheme, target.netloc, target.path) != (base.scheme, base.netloc, base.path):
            raise ValueError("ParkAPI: unerwarteter Folgepfad")
        query = parse_qs(target.query)
        if any(query.get(k) != v for k, v in parse_qs(base.query).items()):
            raise ValueError("ParkAPI: Filter in Folgeseite geändert")
    raise ValueError("ParkAPI: zu viele Seiten")


def check_count(label, actual, baseline):
    if baseline and 100 * actual < 85 * baseline:
        raise ValueError(f"{label}: {actual} statt {baseline} Einträgen, Einbruch über 15 %")


def _counts(rows):
    if not isinstance(rows, list) or not rows:
        raise ValueError("Leere Quelle")
    ids = {r["id"] for r in rows}
    if not all(ids) or len(ids) != len(rows):
        raise ValueError("Fehlende oder doppelte Quell-ID")
    result = {"count": len(rows)}
    for key in ("c", "t", "fc", "mc"):
        result[key] = sum(key in r for r in rows)
    return result


def _snapshot(directory, name):
    if not re.fullmatch(r"[a-zA-Z0-9._:-]+", name):
        raise ValueError("Ungültiger Quellenname")
    return directory / "state" / (name.replace(":", "_") + ".json.gz")


def _read(directory, name, previous):
    raw = _snapshot(directory, name).read_bytes()
    if hashlib.sha256(raw).hexdigest() != previous["sha256"]:
        raise ValueError("Quellkopie beschädigt")
    rows = json.loads(gzip.decompress(raw))
    if _counts(rows)["count"] != previous["count"]:
        raise ValueError("Quellkopie unvollständig")
    return rows, raw


class Sources:
    """Letzter guter Stand mit unveränderter Herkunft. Alter in deutschen Kalendertagen."""
    def __init__(self, prev, out, now, previous, *, retry=False):
        self.prev, self.out, self.now = Path(prev), Path(out), now
        self.date = now.astimezone(BERLIN).date()
        self.previous = previous.get("sources", {})
        self.retry_only = retry
        self.status = {}
        (self.out / "state").mkdir(parents=True, exist_ok=True)

    def store(self, name, load, url, *, baseline=0, metadata=None, reuse=False, required=False):
        old = self.previous.get(name, {})
        info = {"url": url, "checked": stamp(self.now), "status": "ok"}
        if metadata:
            info.update(metadata)
        self.status[name] = info
        if reuse or self.retry_only and old.get("status") == "ok":
            rows, raw = _read(self.prev, name, old)
            info.update(old)
            _snapshot(self.out, name).write_bytes(raw)
            return rows
        try:
            rows = load()
            counts = _counts(rows)
            check_count(name, counts["count"], old.get("count", baseline))
            for key in ("c", "fc", "mc", "t"):
                if old.get(key, 0) >= 20:
                    check_count(f"{name}/{key}", counts[key], old[key])
            raw = gzip.compress(encode(rows), compresslevel=5, mtime=0)
            info.update(counts, fetched=stamp(self.now), sha256=hashlib.sha256(raw).hexdigest())
        except SOURCE_ERRORS as error:
            if required:
                raise
            info.update(status="fehlend", error=str(error)[:220], count=0)
            if isinstance(error, ChangedTariff):
                info["status"] = "pruefen"
                return []
            if old.get("last_good") and not old.get("fetched"):
                age = (self.date - parse_stamp(old["last_good"]).astimezone(BERLIN).date()).days
                info.update(status="abgelaufen", last_good=old["last_good"], age_days=age)
                return []
            if not old.get("fetched"):
                return []
            fetched = parse_stamp(old["fetched"]).astimezone(BERLIN).date()
            age = (self.date - fetched).days
            if not 0 <= age <= MAX_AGE_DAYS:
                info.update(status="abgelaufen", last_good=old["fetched"], age_days=age)
                return []
            try:
                rows, raw = _read(self.prev, name, old)
            except (OSError, ValueError, KeyError, TypeError, EOFError) as invalid:
                info["error"] += f" / Sicherung: {invalid}"
                return []
            info.update({k: old[k] for k in ("count", "c", "t", "fc", "mc", "fetched", "sha256")})
            info.update(status="ersatz", age_days=age)
            info["url"] = old["url"]
            for key in ("lizenz", "lizenz_url", "urheber", "quellstand", "anbieter", "link"):
                if key in old:
                    info[key] = old[key]
        _snapshot(self.out, name).write_bytes(raw)
        return rows

    def retry(self):
        return [name for name, info in self.status.items() if info["status"] != "ok"]


def _provider(s):
    return {"uid": s["uid"], "anbieter": s["name"], "link": s.get("public_url"),
            "lizenz": s.get("attribution_license"), "lizenz_url": s.get("attribution_url"),
            "urheber": s.get("attribution_contributor"), "quellstand": s.get("static_data_updated_at"),
            "status_api": s["static_status"], "fehler_api": s.get("static_parking_site_error_count")}


def _metadata(fetch):
    items = api_pages(fetch, "sources")
    sources, seen = {}, set()
    for s in items:
        if not s["uid"] or s["uid"] in seen or not re.fullmatch(r"[a-zA-Z0-9_.-]+", s["uid"]):
            raise ValueError("ParkAPI: ungültige UID")
        seen.add(s["uid"])
        sources[s["id"]] = s
    if not sources:
        raise ValueError("ParkAPI: Anbieter fehlen")
    return sources


def _group(fetch, providers, endpoint, *, spots):
    groups = defaultdict(list)
    items = api_pages(fetch, endpoint)
    for site in items:
        uid = providers[site["source_id"]]["uid"]
        if spots and site["purpose"] != "CAR":
            continue
        if uid not in mobidata.SKIP_SOURCES:
            groups[uid].append(site)
    if not groups:
        raise ValueError("ParkAPI: keine Pkw-Daten")
    return groups, len(items)


def _sites(group, provider, spots):
    if not group or not provider:
        raise ValueError("ParkAPI: Anbieter fehlt")
    if provider["static_status"] != "ACTIVE":
        raise ValueError(f"ParkAPI: {provider['static_status']}")
    uid = provider["uid"]
    if not spots:
        return mobidata.convert_sites(group, uid)
    rows = []
    for spot in group:
        mobidata.validate_site(spot, spot=True)
        rows.append({"id": f"spot:{uid}:{spot['original_uid']}", "src": "spots:" + uid, "ts": spot["static_data_updated_at"],
                     "daten": spot, "anlage": spot.get("parking_site_id")})
    return rows


def parkapi(sources, fetch, stats):
    """Eine fehlende Seite betrifft die ganze API-Antwort. Anbieterfehler bleiben je Anbieter isoliert."""
    result = {"parkapi": [], "spots": []}
    refresh_keys = {key for key in ("parkapi", "spots") if not sources.retry_only or
                    any(name.split(":")[0] == key and info["status"] != "ok"
                        for name, info in sources.previous.items())}
    providers = {}
    if refresh_keys:
        try:
            providers = _metadata(fetch)
        except SOURCE_ERRORS as error:
            stats["mobidata_error"] = str(error)[:220]
    by_uid = {p["uid"]: p for p in providers.values()}
    for key, endpoint in (("parkapi", "parking-sites?purpose=CAR"), ("spots", "parking-spots")):
        try:
            groups, total = _group(fetch, providers, endpoint, spots=key == "spots") if providers and key in refresh_keys else ({}, 0)
        except SOURCE_ERRORS as error:
            groups, total = {}, 0
            stats[key + "_error"] = str(error)[:220]
        expected = {name.split(":", 1)[1] for name in sources.previous if name.startswith(key + ":")}
        for uid in sorted(set(groups) | expected):
            provider = by_uid.get(uid)
            group = groups.get(uid, [])
            name = key + ":" + uid
            info = sources.previous.get(name, {})
            metadata = {k: v for k, v in info.items() if k in ("anbieter", "link", "lizenz", "lizenz_url", "urheber", "quellstand")}
            if provider:
                metadata.update(_provider(provider))
            rows = sources.store(name, lambda: _sites(group, provider, key == "spots"), PARKAPI + endpoint,
                                 metadata=metadata)
            result[key].extend(rows)
        if not groups and not expected:
            sources.status[key] = {"url": PARKAPI + endpoint, "status": "fehlend", "count": 0}
        if key in refresh_keys:
            stats["mb_sites" if key == "parkapi" else "mb_spots_raw"] = total
    stats["mb_kept"] = stats["mb_records"] = len(result["parkapi"])
    stats["mb_spots"] = len(result["spots"])
    stats["mb_excluded"] = max(0, stats["mb_sites"] - stats["mb_kept"])
    return result["parkapi"], result["spots"]
