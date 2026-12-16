#!/usr/bin/env python3
"""MobiData BW (ParkAPI v3, alle Parkobjekte fuer Pkw) in Kachel-Saetze umwandeln.

Die Daten kommen von vielen Staedten und Gemeinden in BW, jede mit eigenem Text fuer Gebuehren und Regeln.
Hier werden die haeufigen Muster in das Format der OSM-Saetze uebersetzt (fee, fee:conditional, charge,
maxstay:conditional, opening_hours), damit das Widget sie genauso rechnet. Was nicht sicher erkannt wird,
bleibt "unbekannt" (kein Preis = nie gratis). Daten: MobiData BW, Datenlizenz Deutschland Namensnennung 2.0.

Satzschluessel wie bei OSM, dazu: mb Quelle (kurz), i MobiData-ID, ty Art (ON_STREET, CAR_PARK ...),
t Tariftext (vom Widget gelesen), e geschaetzter Preis ("≈") oder Mindestpreis ("ab"), cap Stellplaetze.
"""
import json
import math
import re
from collections import defaultdict

SKIP_SOURCES = {"toll_collect", "opendata_swiss", "freiburg_scanner"}  # Lkw-Parkplaetze; Schweiz (Preise in CHF); Freiburg-Scan ohne jede Regel
GROUP_ONLY = {"DISABLED", "TAXI", "BUS", "TRUCK", "DELIVERY", "CARAVAN", "CARGOBIKE", "CHARGING", "CARSHARING"}
NOT_FOR_ALL = {"DISABLED", "TAXI", "BUS", "TRUCK", "DELIVERY", "CARAVAN", "CARGOBIKE", "CHARGING", "CARSHARING", "WOMEN", "FAMILY"}
# Quellen, deren has_fee=false nur "Feld leer" heisst (Parkraumerhebung): dort gilt es nur, wenn sonst nichts dagegen spricht
SURVEY = {"heidelberg_easypark", "esslingen"}
KIND = {"ON_STREET": "street_side", "CAR_PARK": "multi-storey", "UNDERGROUND": "underground", "OFF_STREET_PARKING_GROUND": "surface"}
LABEL = {"heidelberg_easypark": "Heidelberg", "esslingen": "Esslingen", "freiburg_scanner": "Freiburg", "friedrichshafen_easypark": "Friedrichshafen",
         "bfrk_bw_car": "NVBW Haltestellen", "radolfzell": "Radolfzell", "ladenburg_parkraumcheck": "Ladenburg", "park_raum_check_kehl": "Kehl",
         "park_raum_check_sachsenheim": "Sachsenheim", "keltern": "Keltern", "pum_bw": "Parken+Mitfahren BW", "bahn_v2": "DB"}

# Staedtische Tarife am Strassenrand, aus der jeweiligen Satzung (Quelle in der README). e="≈": Zone nur aus den Daten geschlossen
CITY = {
    # Friedrichshafen, Parkgebuehrensatzung ab 01.05.2025: gelbe Zone 4,0 ct/min, max 17 EUR/Tag; rote Zone 2,2 ct/min, max 60 min;
    # Campus-Zone 1,00 EUR/h, werktags 8-18 Uhr max 3 h
    "friedrichshafen_easypark": lambda ms: ("1.32 EUR/hour", "≈") if ms == 60 else ("1.00 EUR/hour", "≈") if ms == 180 else ("2.40 EUR/hour; 17 EUR/day", "≈"),
    # Heidelberg: in bewirtschafteten Zonen mindestens 3 EUR/h (Stadt Heidelberg, z. B. Bahnstadt 1 EUR je 20 min)
    "heidelberg_easypark": lambda ms: ("3.00 EUR/hour", "ab"),
    # Esslingen: 3 EUR/h (Stuttgarter Zeitung 2025, Altstadt); Zone II kann abweichen
    "esslingen": lambda ms: ("3.00 EUR/hour", "≈"),
}

HD_SEG = re.compile(r"([\w\-]+):((?:\s*(?:Mo|Di|Mi|Do|Fr|Sa|So)(?:\s*[,-]\s*(?:Mo|Di|Mi|Do|Fr|Sa|So))*\s+\d+-\d+(?:\s+\d+-\d+)*)+)")
DAY = {"mo": "Mo", "di": "Tu", "mi": "We", "do": "Th", "fr": "Fr", "sa": "Sa", "so": "Su"}
ORDER = ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"]
DAYRX = r"(?:Mo|Di|Mi|Do|Fr|Sa|So)"
TIMERX = r"\d{1,2}(?:[:.]\d{2})?\s*(?:-|–|bis)\s*\d{1,2}(?:[:.]\d{2})?"


def hm(s):
    s = s.replace(".", ":")
    h, m = (s.split(":") + ["0"])[:2]
    return f"{int(h):02d}:{int(m):02d}"


def days_osm(expr):
    """'Mo-Sa', 'Mo, Di, Mi', 'Sa-So', 'Di' -> 'Mo-Sa' / 'Mo,Tu,We' / 'Sa,Su'"""
    out = []
    for part in re.split(r"\s*,\s*", expr.strip()):
        m = re.match(r"(\w\w)\s*(?:-|–)\s*(\w\w)$", part)
        if m:
            a, b = DAY.get(m.group(1).lower()), DAY.get(m.group(2).lower())
            if not a or not b:
                return None
            i, j = ORDER.index(a), ORDER.index(b)
            out += ORDER[i:j + 1] if i <= j else ORDER[i:] + ORDER[:j + 1]
        elif DAY.get(part.lower()):
            out.append(DAY[part.lower()])
        else:
            return None
    seen = [d for d in ORDER if d in out]
    if len(seen) > 2 and ORDER.index(seen[-1]) - ORDER.index(seen[0]) == len(seen) - 1:
        return seen[0] + "-" + seen[-1]
    return ",".join(seen)


def de_hours(s):
    """Deutsche Zeitangaben -> OSM opening_hours. 'Mo-Sa_8-18h', 'Mo-Fr_8-18/Sa_8-13', 'Mo, Di, Mi, Do, Fr, Sa 7-19',
    'Sa 8-14 Mo, Di, Mi, Do, Fr 8-19', 'Mo-Sa 0-8 20-24 So 0-24', 'Werktags 8-18', 'Mo-So von 9 bis 19 Uhr', 'Mo-Fr 16-6 Uhr, Sa-So'.
    Gibt None zurueck, wenn etwas nicht sicher erkannt wird."""
    if not s:
        return None
    wd = bool(re.search(r"(?i)\bwerktags\b", s))
    s = re.sub(r"(?i)\bwerktags\b", "Mo-Sa", s)
    s = re.sub(r"(?i)\bvon\s+(\d)", r"\1", s).replace("_", " ").replace("/", " ; ")
    s = re.sub(r"(\d)\s*(?:h|Uhr)\b", r"\1", s)
    rx = re.compile(r"(" + DAYRX + r"(?:\s*(?:-|–|,)\s*" + DAYRX + r")*)\s*:?\s*((?:" + TIMERX + r"[\s,]*)*)")
    rules, pos = [], 0
    for m in rx.finditer(s):
        gap = s[pos:m.start()]
        if re.search(r"\d", gap):
            return None  # Zahlen ohne Wochentag: unsicher
        pos = m.end()
        d = days_osm(m.group(1))
        if not d:
            return None
        times = re.findall(TIMERX, m.group(2) or "")
        if not times:
            rules.append(d + " 00:00-24:00")
            continue
        spans = []
        for tm in times:
            a, b = re.split(r"\s*(?:-|–|bis)\s*", tm)
            a, b = hm(a), hm(b)
            if b == "00:00":
                b = "24:00"
            spans.append(a + "-" + b)
        rules.append(d + " " + ",".join(spans))
    if not rules or re.search(r"\d", s[pos:]):
        return None
    return "; ".join(rules) + ("; PH off" if wd else "")  # Feiertage sind keine Werktage


def money(s):
    return float(s.replace(",", "."))


def charge_from(text):
    """'1,00€ / 1h; 3,00€ / Tag', 'Mo-Sa_8-18h;1,00€/h' -> OSM charge"""
    parts = []
    for v, per, unit in re.findall(r"(\d+(?:[.,]\d{1,2})?)\s*€\s*/\s*(\d*)\s*(h|Std|Stunde|Tag|min)\b", text or "", re.I):
        n = int(per) if per else 1
        u = {"h": "hour", "std": "hour", "stunde": "hour", "tag": "day", "min": "minutes"}[unit.lower()]
        if u == "hour" and n != 1:
            parts.append(f"{money(v):.2f} EUR/{n * 60} minutes")
        elif u == "minutes":
            parts.append(f"{money(v):.2f} EUR/{n} minutes")
        else:
            parts.append(f"{money(v):.2f} EUR/{u}")
    return "; ".join(parts) or None


def iso_min(d):
    m = re.match(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?)?$", d or "")
    if not m or not any(m.groups()):
        return None
    return int(m.group(1) or 0) * 1440 + int(m.group(2) or 0) * 60 + int(m.group(3) or 0)


def _days(expr):
    out = []
    for part in expr.split(","):
        if "-" in part:
            i, j = ORDER.index(part[:2]), ORDER.index(part[3:5])
            out += ORDER[i:j + 1] if i <= j else ORDER[i:] + ORDER[:j + 1]
        else:
            out.append(part)
    return out


def off_during(spec):
    """Zeiten, in denen man NICHT parken darf -> opening_hours der erlaubten Zeiten (ausdruecklich, ohne 'off'-Regeln)"""
    try:
        busy = {d: [False] * 1440 for d in ORDER}
        for rule in spec.replace("; PH off", "").split("; "):
            dexpr, spans = rule.split(" ", 1)
            for d in _days(dexpr):
                for sp in spans.split(","):
                    a, b = sp.split("-")
                    s0 = int(a[:2]) * 60 + int(a[3:5])
                    e0 = int(b[:2]) * 60 + int(b[3:5])
                    rng = list(range(s0, e0)) if e0 > s0 else list(range(s0, 1440)) + [1440 + x for x in range(0, e0)]
                    for m in rng:
                        dd = d if m < 1440 else ORDER[(ORDER.index(d) + 1) % 7]
                        busy[dd][m % 1440] = True
    except (ValueError, IndexError):
        return None
    per = {}
    for d in ORDER:
        spans, start = [], None
        for m in range(1441):
            free = m < 1440 and not busy[d][m]
            if free and start is None:
                start = m
            if not free and start is not None:
                spans.append(f"{start // 60:02d}:{start % 60:02d}-{m // 60:02d}:{m % 60:02d}")
                start = None
        per[d] = ",".join(spans) or "off"
    rules, i = [], 0
    while i < 7:
        j = i
        while j + 1 < 7 and per[ORDER[j + 1]] == per[ORDER[i]]:
            j += 1
        dexpr = ORDER[i] if i == j else ORDER[i] + ("-" if j > i + 1 else ",") + ORDER[j]
        rules.append(dexpr + " " + per[ORDER[i]])
        i = j + 1
    if all(per[d] == "off" for d in ORDER):
        return None
    return "; ".join(rules)


def convert(x, uid):
    """Ein MobiData-Objekt -> Satz oder None (nicht oeffentlich / nicht fuer Pkw)."""
    desc = (x.get("description") or "").strip()
    fdesc = (x.get("fee_description") or "").strip()
    text = desc + " | " + fdesc
    low = text.lower()
    rec = {"a": round(float(x["lat"]), 5), "o": round(float(x["lon"]), 5), "n": re.sub(r",\s*\d{5}\b.*$", "", str(x.get("name") or "Parkplatz")).strip()[:60],
           "k": KIND.get(x.get("type"), "surface"), "ty": x.get("type") or "", "mb": LABEL.get(uid, uid), "i": x.get("id")}
    if x.get("capacity"):
        rec["cap"] = int(x["capacity"])
    cap = x.get("capacity") or 0
    for r in x.get("restrictions") or []:
        t = r.get("type")
        if t in GROUP_ONLY and not r.get("hours") and (r.get("capacity") is None or not cap or r["capacity"] >= cap):
            return None  # ganze Anlage nur fuer eine Gruppe
        if t == "RESIDENT":
            if r.get("hours"):
                h = off_during(de_hours(r["hours"]) or "")
                if not h:
                    return None
                rec["h"] = h
            elif not re.search(r"geb\S*hr|parkschein|parkscheibe|parkuhr", low):
                return None  # nur Bewohner
        if t is None and r.get("max_stay"):
            m = iso_min(r["max_stay"])
            if m and m < 7 * 1440:
                if r.get("hours"):
                    rec["mc"] = f"{m} minutes @ ({de_hours(r['hours']) or r['hours']})"
                else:
                    rec["m"] = f"{m} minutes"
        if t == "CUSTOMER":
            rec["q"] = 1
    secs = (x.get("max_stay") or 0) * (60 if uid == "radolfzell" else 1)  # Radolfzell liefert Minuten statt Sekunden
    if secs >= 600 and secs < 7 * 86400 and "m" not in rec:
        rec["m"] = f"{int(secs // 60)} minutes"
    if x.get("opening_hours") and x["opening_hours"] != "24/7":
        rec["h"] = x["opening_hours"]
    pr = x.get("park_and_ride_type") or []
    if "TRAIN" in pr or "YES" in pr:
        rec["pr"] = 1

    # Gruppen, Ladeplaetze, Behinderte, privat: raus. Nur bei Strassenabschnitten und kleinen Flaechen: bei Parkhaeusern
    # stehen solche Woerter in der Ausstattungsliste ("Behindertenparkplaetze, E-Ladestationen"), dort gelten die restrictions
    if uid != "heidelberg_easypark" and (x.get("type") == "ON_STREET" or cap <= 2) and re.search(
            r"elektro|e-fahrzeug|ladevorgang|e-parkplatz|behinderten|car-?sharing|taxi|\bprivat|nur_bewohner|nur besitzer|"
            r"nu?i?r anlieger|^bewohnerparken$|anwohnerparken|ladezone|tennisclub", low.replace(" | ", "|").strip("| ")):
        if "öffentlichkeit verfügbar" not in low:
            return None
    if re.search(r"(?i)geschlossen|bahnticket|\bCHF\b", text):
        return None
    if x.get("has_realtime_data"):
        rec["rt"] = 1
    if re.search(r"(?i)nur (für )?(kunden|besucher|fahrgäste)|kundenpark|friedhof|rathaus reserviert|parkdauer nur für kunden", text + " " + rec["n"]):
        rec["q"] = 1
    if re.search(r"(?i)frei für parkausweis", text) and x.get("has_fee") is not True:
        rec["q"] = 2  # Bewohnerzone: ob Fremde dort stehen duerfen, ist unklar

    fee = x.get("has_fee")
    if uid in SURVEY and fee is False:
        fee = False if re.search(r"Parken_auf_dem_Seitenstreifen|^Parkschild", desc) or (uid == "esslingen" and not desc) else None
        # Heidelberg ohne Beschreibung: liegt auch mitten in der bezahlten Altstadt (Hauptstrasse) -> unbekannt
        if uid == "esslingen" and (x.get("type") != "ON_STREET" or x.get("_nearfee")):
            fee = None  # Esslingen: "false" = Feld leer; Parkhaeuser und Strassen neben Parkschein-Abschnitten bleiben unbekannt
    rec_fee = None if fee is None else ("yes" if fee else "no")

    if uid == "heidelberg_easypark":
        parts = desc.split(" - ")
        tags = set(t.strip() for t in parts[0].split(",")) if desc else set()
        if tags & {"Behindertenparkplatz", "elektrisches_Fahrzeug", "privat", "Car-Sharing", "Taxistand"}:
            return None
        seg = {}
        for part in parts[1:]:
            for m in HD_SEG.finditer(part):
                spec = de_hours(m.group(2))
                if spec:
                    seg.setdefault(m.group(1), []).append(spec)
        lim = re.search(r"Parkuhr:\s*(\d+)\s*min", desc)
        meter = "; ".join(seg.get("Parkuhr", []))
        if "Parkuhr" in tags:
            if meter:
                rec_fee, rec["fc"] = "no", f"yes @ ({meter})"
                if lim:
                    rec["mc"] = f"{lim.group(1)} minutes @ ({meter})"
            else:
                rec_fee = "yes"
        if "kostenpflichtiger_Parkplatz" in tags:
            spec = de_hours(fdesc)
            rec_fee = "no" if spec else "yes"
            if spec:
                rec["fc"] = f"yes @ ({spec})"
        bans = [v for k, vs in seg.items() if k in ("nur_Bewohner", "Ladezone", "loading_zone", "Behindertenparkplatz", "Halteverbot", "Parkverbot") for v in vs
                if v != meter]
        if bans:
            h = off_during("; ".join(bans))
            if not h:
                return None
            rec["h"] = h
            rec_fee = rec_fee or "no"
        elif tags & {"nur_Bewohner", "Halteverbot"} or ("Parkverbotsschild" in tags and not tags & {"Parkuhr", "Parkschild"}):
            if not ("Parkverbot" in seg and meter):
                return None  # ohne Zeiten: immer gesperrt bzw. nur Bewohner
    elif uid == "friedrichshafen_easypark":
        parts = dict((p.split(":", 1)[0].strip(), p.split(":", 1)[1].strip()) for p in fdesc.split(";") if ":" in p)
        paid = next((v for k, v in parts.items() if k.startswith("Gebührenpflicht") and re.search(r"\d", v) and "min" not in v), None)
        stay = next((v for k, v in parts.items() if re.search(r"min$", v)), None)
        mins = int(re.match(r"\d+", stay).group()) if stay else None
        if paid and de_hours(paid):
            rec_fee, rec["fc"] = "no", f"yes @ ({de_hours(paid)})"
            if mins:
                rec["mc"] = f"{mins} minutes @ ({de_hours(paid)})"
        disc = next((v for k, v in parts.items() if "Parkscheibe" in k), None)
        if disc is not None or desc.startswith("Parken mit Parkscheibe"):
            rec["d"] = 1
            rec_fee = "no"
            if disc and de_hours(disc) and mins:
                rec["mc"] = f"{mins} minutes @ ({de_hours(disc)})"
        ban = parts.get("Parkverbot")
        if ban and de_hours(ban) and off_during(de_hours(ban)):
            rec["h"] = off_during(de_hours(ban))
        res = parts.get("Bewohnerparken")
        if res and de_hours(res) and off_during(de_hours(res)):
            rec["h"] = off_during(de_hours(res))
        if desc == "Gebührenfreies Parken":
            rec_fee = "no"
    elif uid in ("park_raum_check_kehl", "park_raum_check_sachsenheim", "ladenburg_parkraumcheck"):
        spec_src = fdesc or (desc.split("Bewirtschaftung:", 1)[1] if "Bewirtschaftung:" in desc else "")
        spec = de_hours(spec_src.split(";")[0]) if spec_src else None
        if fee and spec:
            rec_fee, rec["fc"] = "no", f"yes @ ({spec})"
        if fee and charge_from(fdesc):
            rec["c"] = charge_from(fdesc)
        if "m" in rec and spec:
            rec["mc"] = f"{rec.pop('m')} @ ({spec})"
    elif uid == "radolfzell":
        if desc.startswith("Parken ohne Parkregelung") and fee is not True:
            rec_fee = "no"
        if fdesc:
            ch = charge_from(fdesc)
            tm = re.search(r"Gebührenpflicht gilt (.+?)(?:;|$)", fdesc)
            spec = de_hours(tm.group(1)) if tm else None
            if ch:
                rec["c"] = ch
            if spec:
                rec_fee, rec["fc"] = "no", f"yes @ ({spec})"
            mx = re.search(r"Parkschein \((\d+)h\)", desc)
            if mx and spec:
                rec["mc"] = f"{int(mx.group(1)) * 60} minutes @ ({spec})"
    elif uid == "keltern":
        m = re.search(r"(Mo-Sa|Werktags)\s*(\d+-\d+),\s*(\d+)\s*Stunden?", desc)
        if m:
            rec["mc"] = f"{int(m.group(3)) * 60} minutes @ ({de_hours('Mo-Sa ' + m.group(2))})"
        m = re.match(r"(.+?);\s*Werktags\s*\d+-\d+\s*Uhr,?\s*nur für (Mitarbeitende|Betriebsangehörige)", desc)
        if m:
            spec = de_hours(m.group(1))
            if not spec:
                return None
            rec["h"] = spec
    else:
        if re.search(r"(?i)\b(nur )?mit parkschein\b", desc):
            rec_fee = "yes"
        if re.search(r"(?i)mit parkuhr|parks[cv]hein|gebühren an|kostenpf", desc):
            rec_fee = "yes"
        if re.fullmatch(r"(?i)kostenfrei|kostenlos|gebührenfrei|frei", desc) and fee is not True:
            rec_fee = "no"
        m = re.search(r"(?i)(?<![-–\d])(\d+)\s*(min|h|std|stunden?)\b[^|]*parkscheibe", desc) if "€" not in desc else None
        if m:
            rec["d"] = 1
            rec_fee = rec_fee or "no"
            rec["m"] = f"{int(m.group(1)) * (1 if m.group(2).lower().startswith('min') else 60)} minutes"
            spec = de_hours(desc.split(",")[0])
            if spec:
                rec["mc"] = rec.pop("m") + f" @ ({spec})"
        elif re.search(r"(?i)parkscheibe", desc):
            rec["d"] = 1
        if re.fullmatch(r"(?i)frei|kostenlos|gebührenfrei", desc) and fee is not True:
            rec_fee = "no"
        if fdesc and not re.search(r"(?i)^\[|online|automat$", fdesc):
            if re.fullmatch(r"(?i)kostenlos|gebührenfrei|frei", fdesc) and fee is not True:
                rec_fee = "no"
            elif fee is not False and re.search(r"\d\s*(€|EUR)", fdesc):
                rec["t"] = fdesc[:300]
        if fdesc.startswith("[{") and re.search(r"(?i)kostenlos", fdesc) and fee is not True:
            rec_fee = "no"
        if desc and not fdesc and fee is True and re.search(r"(?i)\d+(?:,\d+)?\s*(€|eur)", desc):
            rec["t"] = desc[:300]  # Tarif steht in der Beschreibung (z. B. Herrenberg, Huefner)
        if re.search(r"(?i)die ersten (\d+) minuten kostenlos", desc) and fee is False:
            rec_fee = None  # "kostenlos" nur fuer eine Zeit: danach unbekannt
    me = re.search(r"werktags ab (\d+) Uhr bis (\d+) Uhr unbegrenzt(?:, und samstags ab (\d+) Uhr unbegrenzt)?(, sonntags unbegrenzt)?", desc)
    if me and "m" in rec and me.group(4):
        wd = f"Mo-Fr {int(me.group(2)):02d}:00-{int(me.group(1)):02d}:00"
        sat = f"; Sa {int(me.group(2)):02d}:00-{int(me.group(3)):02d}:00" if me.group(3) else f"; Sa {int(me.group(2)):02d}:00-{int(me.group(1)):02d}:00"
        rec["mc"] = rec.pop("m") + f" @ ({wd}{sat})"
    if "unbegrenzt" in low and "m" in rec:
        rec["mc"] = rec.pop("m") + " @ (" + desc[:80] + ")"  # Hoechstdauer nur zu bestimmten Zeiten, die nicht sicher lesbar sind: Widget zeigt "Hoechstdauer ?"
    if rec_fee == "no" and "fc" not in rec and re.search(r"(?i)parkschein|parkuhr|brötchentaste|gebühren an|kostenpf|gebührenpfl(?!ichtig: )|\d+(,\d+)?\s*€", text) \
            and not re.search(r"(?i)gebührenfreies parken|kostenlos", text):
        rec_fee = None  # Text spricht von Gebuehr: nicht "gratis" behaupten
    if "mc" in rec:
        rec.pop("m", None)
    if rec_fee:
        rec["f"] = rec_fee
    if uid in CITY and (rec.get("f") == "yes" or "fc" in rec) and "c" not in rec and "t" not in rec and rec["k"] == "street_side":
        mins = None
        mm = re.match(r"(\d+) minutes", rec.get("mc", "") or rec.get("m", ""))
        if mm:
            mins = int(mm.group(1))
        rec["c"], rec["e"] = CITY[uid](mins)
    return rec


def cluster(recs):
    """Strassenabschnitte mit gleichen Regeln, gleichem Namen und weniger als 120 m Abstand zu einem Satz zusammenfassen."""
    groups = defaultdict(list)
    for r in recs:
        if r["k"] != "street_side":
            groups[("single", id(r))].append(r)
            continue
        key = tuple((k, str(v)) for k, v in sorted(r.items()) if k not in ("a", "o", "i", "cap"))
        groups[key].append(r)
    out = []
    for key, rs in groups.items():
        if len(rs) == 1:
            out.append(rs[0])
            continue
        left = rs[:]
        while left:
            seed = left.pop()
            near, keep = [seed], []
            for r in left:
                dy = (r["a"] - seed["a"]) * 111320
                dx = (r["o"] - seed["o"]) * 111320 * math.cos(math.radians(seed["a"]))
                (near if dx * dx + dy * dy < 120 * 120 else keep).append(r)
            left = keep
            la = sum(r["a"] for r in near) / len(near)
            lo = sum(r["o"] for r in near) / len(near)
            best = min(near, key=lambda r: (r["a"] - la) ** 2 + (r["o"] - lo) ** 2)
            best = dict(best)
            best["cap"] = sum(r.get("cap", 0) for r in near) or None
            if best["cap"] is None:
                best.pop("cap")
            out.append(best)
    return out


def load(sites_path, sources_path):
    sites = json.load(open(sites_path, encoding="utf-8"))["items"]
    src = {s["id"]: s["uid"] for s in json.load(open(sources_path, encoding="utf-8"))["items"]}
    recs, stats = [], defaultdict(int)
    # Esslingen: Strassenabschnitte bis 150 m neben einem Parkschein-Abschnitt gelten nicht als sicher gratis
    grid = defaultdict(list)
    for x in sites:
        if src.get(x.get("source_id")) == "esslingen" and x.get("has_fee") is True and x.get("lat") is not None:
            grid[(round(x["lat"] * 200), round(x["lon"] * 140))].append((x["lat"], x["lon"]))
    hd = defaultdict(list)
    for x in sites:
        if src.get(x.get("source_id")) == "heidelberg_easypark" and x.get("description") and x.get("lat") is not None:
            hd[(round(x["lat"] * 2000), round(x["lon"] * 1400))].append((x["lat"], x["lon"], x.get("name")))
    def near(g, lat, lon, cell, m, name=None):
        ky, kx = round(lat * cell[0]), round(lon * cell[1])
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                for p in g.get((ky + dy, kx + dx), []):
                    if (name is None or p[2] == name) and ((p[0] - lat) * 111320) ** 2 + ((p[1] - lon) * 74000) ** 2 < m * m:
                        return True
        return False
    for x in sites:
        uid = src.get(x.get("source_id"), "")
        if x.get("lat") is None:
            continue
        if uid == "esslingen" and x.get("has_fee") is False and near(grid, x["lat"], x["lon"], (200, 140), 150):
            x["_nearfee"] = True
        if uid == "heidelberg_easypark" and not x.get("description") and near(hd, x["lat"], x["lon"], (2000, 1400), 6, x.get("name")):
            x["_dup"] = True
    for x in sites:
        if x.get("_dup"):
            stats["mb_dup"] += 1
            continue
        uid = src.get(x.get("source_id"), "")
        stats["mb_sites"] += 1
        if uid in SKIP_SOURCES or x.get("purpose") not in (None, "CAR") or x.get("lat") is None:
            continue
        try:
            r = convert(x, uid)
        except Exception as e:  # ein kaputter Datensatz darf den Bau nicht stoppen
            stats["mb_errors"] += 1
            continue
        if r is None:
            stats["mb_excluded"] += 1
            continue
        recs.append(r)
    stats["mb_kept"] = len(recs)
    stats["mb_with_price"] = sum(1 for r in recs if "c" in r or "t" in r)
    stats["mb_free"] = sum(1 for r in recs if r.get("f") == "no" and "fc" not in r)
    stats["mb_fee_times"] = sum(1 for r in recs if "fc" in r)
    stats["mb_unknown"] = sum(1 for r in recs if "f" not in r and "c" not in r and "t" not in r)
    out = cluster(recs)
    stats["mb_records"] = len(out)
    return out, stats


if __name__ == "__main__":
    import sys
    out, st = load(sys.argv[1], sys.argv[2])
    print(json.dumps(st))
    json.dump(out, open(sys.argv[3], "w"), ensure_ascii=False)
