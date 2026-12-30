"""Widget-Dateien, vollständige Detaildaten und prüfbares Veröffentlichungspaket."""
import gzip
import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path

from .common import LEGACY, MAX_BYTES, STEP, encode, in_box, stamp, tile_key, tile_keys

ROOT = Path(__file__).resolve().parents[1]


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(encode(value))


def write_gzip(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gzip.compress(encode(value), compresslevel=5, mtime=0))


def _pages(rows, limit):
    """Große Kacheln deterministisch aufteilen. Keine Regel abschneiden."""
    data, length = [], 2
    for row in rows:
        item = encode(row)
        if len(item) + 2 > limit:
            raise ValueError("Einzelner Datensatz ist zu groß")
        if data and length + 1 + len(item) > limit:
            yield b"[" + b",".join(data) + b"]"
            data, length = [], 2
        length += len(item) + bool(data)
        data.append(item)
    yield b"[" + b",".join(data) + b"]"


def _legacy(row):
    public = {key: value for key, value in row.items() if key in LEGACY and value is not None}
    public["id"] = row["id"]
    return public


def _fit(rows):
    """Optionale Zusatzfelder nur bei Bedarf in die vollständige Detaildatei verlagern."""
    if not rows or len(encode(rows)) <= MAX_BYTES:
        return "voll"
    for row in rows:
        row.pop("id")
    if len(encode(rows)) <= MAX_BYTES:
        return "ohne_id"
    for row in rows:
        if row.get("ty") == "ON_STREET" and row.get("k") == "street_side":
            row.pop("ty")
    return "kompakt"


def _write_tiles(out, records, stats):
    layers = {"tiles": defaultdict(list), "u": defaultdict(list)}
    details = defaultdict(list)
    for row in records:
        key = tile_key(row["a"], row["o"])
        details[key.split("_")[0]].append(row)
        if not row.get("nur_details"):
            layers[row.get("layer", "tiles")][key].append(_legacy(row))
    for lat, rows in details.items():
        write_gzip(out / "details" / f"{lat}.json.gz", sorted(rows, key=lambda x: x["id"]))

    stats["tiles_with_data"] = len(layers["tiles"])
    stats["records"] = sum(len(v) for v in layers["tiles"].values())
    stats["u_records"] = sum(len(v) for v in layers["u"].values())
    stats["details_only"] = sum(bool(r.get("nur_details")) for r in records)
    pages, compact = {}, {}
    stats["largest_tile_bytes"] = 0
    for layer, cells in layers.items():
        (out / layer).mkdir(parents=True, exist_ok=True)
        for i, j in tile_keys():
            key = f"{i}_{j}"
            rows = sorted(cells.get(key, ()), key=lambda r: r["id"])
            mode = _fit(rows)
            if mode != "voll":
                compact[f"{layer}/{key}"] = mode
            for index, raw in enumerate(_pages(rows, MAX_BYTES), 1):
                if index == 1:
                    path = out / layer / f"{key}.json"
                else:
                    path = out / "pages" / layer / f"{key}.{index}.json"
                    path.parent.mkdir(parents=True, exist_ok=True)
                    pages[f"{layer}/{key}"] = index
                stats["largest_tile_bytes"] = max(stats["largest_tile_bytes"], len(raw))
                path.write_bytes(raw)
    stats["overflow"] = pages
    stats["compact"] = compact
    stats["tiles_trimmed"] = 0
    stats["u_trimmed"] = 0


def _file_index(out):
    files = {}
    for path in sorted(out.rglob("*")):
        if path.is_symlink():
            raise ValueError(f"Unerwarteter Link {path}")
        if not path.is_file() or path in (out / "manifest.json", out / "checksums.json.gz"):
            continue
        if path.stat().st_size >= 100_000_000:
            raise ValueError(f"Git-Datei zu groß {path}")
        files[path.relative_to(out).as_posix()] = digest(path.read_bytes())
    return files


def write(out, records, stats, holidays, zones, spots, now):
    """Ein frisches Ausgabeverzeichnis pro Lauf. Erst das fertige Paket erhält ein Manifest."""
    out = Path(out)
    stats["preispruefung"] = 2
    _write_tiles(out, records, stats)
    write_json(out / "holidays.json", holidays)
    write_gzip(out / "details" / "zonen.json.gz", sorted(zones, key=lambda r: r["id"]))
    write_gzip(out / "details" / "einzelplaetze.json.gz", sorted(spots, key=lambda r: r["id"]))
    stats["built"] = stamp(now)[:16] + "Z"
    stats["tile_step_deg"] = 1 / STEP
    stats["source"] = "© OpenStreetMap-Mitwirkende, ODbL. Datenpaket: MobiData BW; NVBW. Quellen in LICENSE-DATA.md."
    stats["preise"] = dict(Counter(r["preisstatus"] for r in records if not r.get("nur_details")))
    write_json(out / "stats.json", dict(stats))
    (out / "LICENSE-DATA.md").write_bytes((ROOT / "LICENSE-DATA.md").read_bytes())
    write_gzip(out / "checksums.json.gz", _file_index(out))
    generation = digest((out / "checksums.json.gz").read_bytes())
    write_json(out / "manifest.json", {"format": 2, "generation": generation, "built": stats["built"],
                                       "checksums": "checksums.json.gz", "pages": stats["overflow"]})
    return generation


def validate_holidays(data):
    keys = list(tile_keys())
    i0, j0 = keys[0]
    height, width = keys[-1][0] - i0 + 1, keys[-1][1] - j0 + 1
    if data["step"] != STEP or data["i0"] != i0 or data["j0"] != j0 or len(data["rows"]) != height:
        raise ValueError("Feiertagsraster: falsche Ausdehnung")
    for row in data["rows"]:
        if len(row) % 2 or sum(row[1::2]) != width or any(type(n) is not int or n <= 0 for n in row[1::2]):
            raise ValueError("Feiertagsraster: ungültige Zeile")
        if any(type(n) is not int or not 0 <= n <= 255 for n in row[::2]):
            raise ValueError("Feiertagsraster: ungültige Maske")


def _validate_tiles(out, stats):
    ids, counts, compact = set(), Counter(), Counter()
    for layer in ("tiles", "u"):
        for i, j in tile_keys():
            key = f"{i}_{j}"
            pages = stats["overflow"].get(f"{layer}/{key}", 1)
            for index in range(1, pages + 1):
                path = (out / layer / f"{key}.json" if index == 1 else out / "pages" / layer / f"{key}.{index}.json")
                raw = path.read_bytes()
                if len(raw) > MAX_BYTES:
                    raise ValueError(f"Zu große Kachel {path}")
                rows = json.loads(raw)
                if not isinstance(rows, list):
                    raise ValueError(f"Fehlerhafte Kachel {path}")
                counts[layer] += len(rows)
                for row in rows:
                    if not in_box(row["a"], row["o"]) or tile_key(row["a"], row["o"]) != key:
                        raise ValueError(f"Ungültiger Standort in {path}")
                    if f"{layer}/{key}" in stats["compact"]:
                        compact[f"{layer}/{key}"] += 1
                    elif not row["id"] or row["id"] in ids:
                        raise ValueError(f"Fehlende oder doppelte ID in {path}")
                    else:
                        ids.add(row["id"])
                    if row.get("f") == "no" and any(k in row for k in ("fc", "c", "cc", "t", "q", "fq")):
                        raise ValueError(f"Gratis-Konflikt in {path}")
                    if "e" in row and (row["e"] != "ab" or not (row.get("c") or row.get("t"))):
                        raise ValueError(f"Ungültiger Mindestpreis in {path}")
                    if stats.get("preispruefung", 1) >= 2 and row.get("q") and any(k in row for k in ("c", "t")):
                        raise ValueError(f"Preis trotz unklarer Nutzung in {path}")
                    if layer == "u" and any(k in row for k in ("f", "fc", "c", "cc", "t")):
                        raise ValueError(f"Gebührenangaben in u/ bei {path}")
    if counts["tiles"] != stats["records"] or counts["u"] != stats["u_records"]:
        raise ValueError("Kachelzähler stimmen nicht")
    return ids, compact


def validate(out):
    out = Path(out)
    manifest = json.loads((out / "manifest.json").read_bytes())
    checksums = (out / "checksums.json.gz").read_bytes()
    if manifest["format"] != 2 or digest(checksums) != manifest["generation"]:
        raise ValueError("Ungültiges Manifest")
    files = json.loads(gzip.decompress(checksums))
    if files != _file_index(out):
        raise ValueError("Veröffentlichungspaket unvollständig oder verändert")
    stats = json.loads((out / "stats.json").read_bytes())
    if stats["built"] != manifest["built"] or stats["overflow"] != manifest["pages"]:
        raise ValueError("Stand von Manifest und Statistik weicht ab")
    validate_holidays(json.loads((out / "holidays.json").read_bytes()))
    for name, info in stats.get("sources", {}).items():
        if "archiv" in info:
            path = info["archiv"]
            if path != f"details/archiv/{name.split(':')[-1]}.json.gz" or path not in files:
                raise ValueError("Unzulässiger Archivpfad")
            rows = json.loads(gzip.decompress((out / path).read_bytes()))
            if len(rows) != info["archiv_count"] or any(
                    row["src"] != name or not row["ts"] or {"f", "fc", "c", "cc", "t", "profil"} & row.keys()
                    for row in rows):
                raise ValueError("Ungültige historische Standortdaten")
    ids, compact = _validate_tiles(out, stats)
    details = set()
    for file in (out / "details").glob("[0-9]*.json.gz"):
        for row in json.loads(gzip.decompress(file.read_bytes())):
            if row["id"] in details or not row["src"] or not row["ts"]:
                raise ValueError("Fehlende oder doppelte Herkunft")
            details.add(row["id"])
            if row.get("nur_details"):
                continue
            key = row.get("layer", "tiles") + "/" + tile_key(row["a"], row["o"])
            if key in stats["compact"]:
                compact[key] -= 1
            elif row["id"] not in ids:
                raise ValueError(f"Datensatz fehlt im Widget: {row['id']}")
    if not ids <= details or any(compact.values()) or len(details) != stats["details_only"] + stats["records"] + stats["u_records"]:
        raise ValueError("Unvollständige Detaildaten")
    return manifest["generation"]
