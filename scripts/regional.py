"""Lokale Betreiber- und Stadtangaben für eindeutig belegte Standorte in Baden-Württemberg."""
import re
from datetime import date
from hashlib import sha256
from html import unescape

from . import bw_sites, operators
from .common import cents, classify, conflict, distance, point, stamp
from .sources import ChangedTariff

ROTTWEIL = "https://www.rottweil.de/de/Kultur-Tourismus/Gaesteservice/Anreise-Parken/Parkmoeglichkeiten"
RW_TABLE = "https://www.rottweil.de/ceasy/resource/?id=30231&download=1"
RW_DIGEST = "ebfeb36f1a6ab65591a5b0b144421dc3c8a991110c91846b04f1bcd659180bda"
RW_P2 = ("https://www.rottweil.de/de/Stadt-Buerger/Aktuelles/Stadtnachrichten/Stadtnachricht"
         "?id=7208&item=article&view=publish")
RW_BAHN = "osm:way/40522076"
RW_PENDLER = "parkapi:bfrk_bw_car:INFRA-de:08325:6584-PARKPLATZ-2"
RW_NAEGELES = "osm:way/36958674"
RW_DUTTENHOFER = "osm:way/40529289"
WALDSHUT = "https://www.parken-waldshut-tiengen.de/"
WT_CITY = "https://www.waldshut-tiengen.de/leben/verkehr/parken/stellplaetze"
WT_MARKET = "https://www.schwarzwald-tourismus.info/attraktionen/viehmarktplatz-waldshut-35a151b05b"
KORNHAUS = "osm:way/123936844"
KUENZELSAU = "https://www.kuenzelsau.de/freizeit%2Bund%2Bkultur/gastgeber/parken%2Bin%2Bder%2Bstadt"
KZ_PARK = "https://www.hohenlohe.de/attraktion/parkhaus-roesleinsberg-db7d462167"
KZ_APPS = "https://www.kuenzelsau.de/rathaus%2Bund%2Bbuergertheke/pressemitteilungen/smartparkin%2B_03_12_2026_"


def _rottweil_table(get, now):
    raw = get(ROTTWEIL)
    html = unescape(raw.decode("utf-8"))
    text = operators.visible(raw)
    if f'href="{RW_TABLE}"' not in html or sha256(get(RW_TABLE)).hexdigest() != RW_DIGEST:
        raise ChangedTariff("Rottweil: Gebührenübersicht geändert")
    points = {}
    for name, street in (("P2: Nägelesgraben", "Nägelesgrabenstraße"),
                         ("Pendlerparkplatz Bahnhof", "Bahnhofstraße"),
                         ("P5: Duttenhofer-Anlage", "Bahnhofstraße")):
        title = f'<h2 style="display: inline;">{name}</h2>'
        if html.count(title) != 1 or f"{name} {street} 78628 Rottweil" not in text:
            raise ChangedTariff("Rottweil: Standortliste geändert")
        section = html.split(title)[1].split("<h2")[0]
        coords = re.findall(r"destination=(\d+\.\d+)%2C(\d+\.\d+)", section)
        if len(coords) != 1:
            raise ChangedTariff("Rottweil: keine eindeutige Anfahrt")
        points[name] = point(*map(float, coords[0]))
    return [{"id": "rottweil:parkgebuehren", "ts": now, "punkte": points, "preisbeleg": RW_DIGEST,
             "quelle": RW_TABLE, "standortquelle": ROTTWEIL}]


def _naegelesgraben(raw):
    text = operators.visible(raw)
    if "Nägelesgraben startet zum 1. Dezember 30.11.2026" not in text:
        raise ValueError("Rottweil: Beginn der Bewirtschaftung unklar")
    block = operators._between(text, "Auf dem Parkplatz Nägelesgraben gilt ", "Für Autofahrerinnen")
    if not re.fullmatch(r"täglich von 8 bis 19 Uhr - einschließlich an Sonn- und Feiertagen - "
                        r"eine Bewirtschaftungszeit mit einer Höchstparkdauer von vier Stunden\. "
                        r"Während die reguläre Parkgebühr einen Euro je angefangener Stunde beträgt, "
                        r"werden bei einer Überschreitung der Höchstparkdauer für jede weitere "
                        r"angefangene Stunde fünf Euro fällig\.", block):
        raise ValueError("Rottweil: Parkzeiten oder Preis widersprechen der Gebührenübersicht")
    return {"fc": "yes @ (Mo-Su 08:00-19:00)", "mc": "240 minutes @ (Mo-Su 08:00-19:00)",
            "t": "Täglich 08:00-19:00 inkl. Feiertagen: 1,00 € je angefangene Stunde, max. 4 Std. "
                 "Bei Überschreitung 5,00 € je weitere angefangene Stunde",
            "tarifdetails": {"ab": "2026-12-01", "intervall_min": 60, "cent": 100, "max_min": 240,
                             "ueberschreitung_cent": 500, "feiertage": True}}


def _attach(row, rule, stats):
    """Ergänzt die geprüfte OSM-ID. Eine abweichende Angabe sperrt die Gebühr für diesen Standort."""
    if row.get("q") or row.get("preisstatus") == "Konflikt":
        return
    if (row.get("f") != "yes" or any(k in row for k in ("fc", "c", "cc", "t", "m", "mc"))
            or "h" in rule and row.get("h", rule["h"]) != rule["h"]):
        conflict(row, "Gebühr, Parkdauer oder Öffnung widerspricht der Betreiberangabe")
        row["q"] = 1
        return
    if "fc" in rule:
        row.pop("f")
    row.update(rule)
    classify(row)
    stats["bw_betreiber_preise"] += 1


def _rottweil(sources, get, known, stats):
    key = "rottweil:parkgebuehren"
    result = sources.store(key, lambda: _rottweil_table(get, stamp(sources.clock())), ROTTWEIL)
    sheet = result[0] if result and sources.status[key]["status"] == "ok" else None
    duttenhofer = known.get(RW_DUTTENHOFER)
    if duttenhofer and duttenhofer.get("n") == "Duttenhofer-Parkplatz" and duttenhofer.get("f") == "no":
        # Der amtliche Punkt liegt über 60 m entfernt. Die frühere Gratisangabe ist damit zweifelhaft.
        conflict(duttenhofer, "Rottweil: Gratisangabe für die Duttenhofer-Anlage nicht bestätigt")
        duttenhofer.update(q=1, betreiberseite=RW_TABLE)
        if sheet:
            duttenhofer["betreiberstand"] = sheet["ts"]
    if not sheet:
        return
    points = sheet["punkte"]
    evidence = {"preisbeleg": RW_DIGEST, "standortquelle": ROTTWEIL, "gebuehrenblatt": RW_TABLE,
                "betreiberstand": sheet["ts"]}
    p2 = known.get(RW_NAEGELES)
    if (p2 and p2.get("n") == "P2 Nägelesgraben" and p2["k"] == "surface"
            and distance(p2, points["P2: Nägelesgraben"]) <= 30 and sources.date >= date(2026, 12, 1)):
        key = "rottweil:naegelesgraben"

        def load():
            try:
                rule = _naegelesgraben(get(RW_P2))
            except ValueError as error:
                raise ChangedTariff(str(error)) from error
            return [{"id": key, **rule, "preisstand": stamp(sources.clock()), "preisquelle": RW_P2}]

        rates = sources.store(key, load, RW_P2)
        if rates and sources.status[key]["status"] == "ok":
            _attach(p2, {**evidence, **{k: v for k, v in rates[0].items() if k != "id"}}, stats)
    lot, api = known.get(RW_BAHN), known.get(RW_PENDLER)
    if (lot and api and lot["k"] == api["k"] == "surface" and lot.get("pr") and api.get("pr")
            and lot.get("h") == api.get("h") == "24/7" and api.get("osm_ref") == RW_BAHN
            and lot["tags"].get("ref:IFOPT") == "de:08325:6584:81" and api["daten"].get("address") == "Rottweil"
            and lot.get("cap") == api.get("cap") == 100 and not api.get("q") and not api.get("nur_details")
            and not any(k in api for k in ("f", "fc", "c", "cc", "t", "m", "mc"))
            and distance(lot, points["Pendlerparkplatz Bahnhof"]) <= 30 and distance(lot, api) <= 35):
        _attach(lot, {**evidence, "n": "P+R Rottweil Bahnhof", "preisquelle": RW_TABLE, "preisstand": sheet["ts"],
                      "t": "Tagesticket 2,00 €, Wochenticket 8,00 €, Monatsticket 24,00 €",
                      "tarifdetails": {"tag_cent": 200, "woche_cent": 800, "monat_cent": 2400}}, stats)
        if lot.get("t") and lot.get("preisquelle") == RW_TABLE:
            api.update(nur_details=True, site_id=RW_BAHN)
            stats["aliases"] = stats.get("aliases", 0) + 1


def _waldshut(get, market):
    operator = operators.visible(get(WALDSHUT))
    city = operators.visible(get(WT_CITY))
    name, street = ("Viehmarktplatz", "Kaiserstraße 91/F") if market else ("Kornhaus", "Poststraße 2")
    title = f"PARKHAUS {name.upper()} {street} 79761 Waldshut-Tiengen Öffnungszeiten: "
    end = "Tarifinformationen" if market else "PARKHAUS VIEHMARKTPLATZ"
    block = operators._between(operator, title, end)
    opening = block.split(" Büroöffnungszeiten:")[0]
    # Nur die Kurzzeitgebühren des jeweiligen Parkhauses, ohne Dauerparken oder Schalterzeiten.
    tariffs = operators._between(block, "Preise: ", "Höhenbegrenzung:")
    pattern = (r"erste halbe Stunde: (\d+,\d\d) € jede weitere angefangene halbe Stunde: (\d+,\d\d) € "
               r"Höchstgebühr pro Tag: (\d+,\d\d) €")
    rates = operators._prices(tariffs, pattern)
    city_block = operators._between(city, f"Parkhaus {name} Miete: ", "Ansprechpartner:")
    short = city_block.split("Kurzzeitparken: Öffnungszeiten: ")
    if len(short) != 2 or " Gebühren: " not in short[1]:
        raise ValueError("Waldshut: Kurzzeitparken fehlt")
    city_open, prices = short[1].split(" Gebühren: ")
    pattern = (r"erste angefangene halbe Stunde: (\d+,\d\d) € je weitere angefangene halbe Stunde: (\d+,\d\d) € "
               r"Höchstgebühr pro Tag: (\d+(?:,\d\d)?) €")
    if rates != operators._prices(prices, pattern) or max(rates[:2]) > rates[2]:
        raise ValueError("Waldshut: Betreiber und Stadt nennen unterschiedliche Beträge")
    height = re.search(r"Höhenbegrenzung: max\. (\d,\d\d) m", block)
    if not height:
        raise ValueError("Waldshut: Einfahrtshöhe unklar")
    first, following, cap = re.findall(r"\d+,\d\d", tariffs)
    result = {"t": f"Erste angefangene halbe Stunde {first} €, jede weitere angefangene halbe Stunde "
                   f"{following} €, Höchstgebühr pro Tag {cap} €",
              "tarifdetails": {"intervall_min": 30, "erste_cent": rates[0], "weitere_cent": rates[1],
                               "grenze_cent": rates[2], "grenze": "Tag"},
              "einfahrtshoehe": height[1] + " m", "stadtquelle": WT_CITY}
    if not market:
        if opening != "an 7 Tagen, 24 Stunden geöffnet" or city_open != "00:00 Uhr bis 24:00 Uhr":
            raise ValueError("Kornhaus: Öffnung nicht übereinstimmend bestätigt")
        return {**result, "h": "24/7"}
    raw = get(WT_MARKET)
    if f"Parkhaus Viehmarktplatz: {street} 79761 Waldshut-Tiengen" not in operators.visible(raw):
        raise ValueError("Viehmarktplatz: Standort nicht belegt")
    coords = re.findall(r"maps\.google\.com/maps\?daddr=([\d.]+)%2C([\d.]+)", raw.decode("utf-8"))
    if len(coords) != 1:
        raise ValueError("Viehmarktplatz: Lagepunkt unklar")
    loc = point(*map(float, coords[0]))
    if distance(loc, point(47.62313, 8.20944)) > 40:
        raise ValueError("Viehmarktplatz: Lagepunkt geändert")
    result.update(loc, n="Parkhaus Viehmarktplatz", k="underground", s=street, ort="Waldshut-Tiengen",
                  f="yes", standortquelle=WT_MARKET, standortart="Platzmitte")
    if opening == "Einfahrt: von 04:30 - 01:00 Uhr Ausfahrt: jederzeit möglich" and city_open == "04:30 Uhr bis 01:00 Uhr":
        result["h"] = "Mo-Su 04:30-01:00"
    else:
        result.update(hinweis_oeffnung="Waldshut: Einfahrtzeiten nicht übereinstimmend bestätigt",
                      betreiber_oeffnung=opening, stadt_oeffnung=city_open)
    return result


def _kuenzelsau(get):
    city = get(KUENZELSAU)
    html = city.decode("utf-8")
    marker = re.findall(r"L\.marker\(\[([\d.]+), ([\d.]+)\],\s*\{\s*title: 'Parkhaus Rösleinsberg',"
                        r"[^;]*?;\s*var markerContent = .*?Rösleinsbergstraße 29<br>74653 Künzelsau", html, re.S)
    if len(marker) != 1 or "PayByPhone" not in operators.visible(city):
        raise ValueError("Künzelsau: Standort oder Zahlverfahren unklar")
    loc = point(*map(float, marker[0]))
    raw = get(KZ_PARK)
    coords = re.findall(r"maps\.google\.com/maps\?daddr=([\d.]+)%2C([\d.]+)", raw.decode("utf-8"))
    if len(coords) != 1 or distance(loc, point(*map(float, coords[0]))) > 30:
        raise ValueError("Künzelsau: Standortabweichung")
    text = operators.visible(raw)
    if "Parkhaus Rösleinsberg Rösleinsbergstraße 29, 74653 Künzelsau" not in text:
        raise ValueError("Künzelsau: Einfahrt nicht bestätigt")
    block = operators._between(text, "Parkhaus Rösleinsberg in Künzelsau. ", "Parkhaus Rösleinsberg Rösleinsbergstraße")
    fee = re.fullmatch(r"(\d+) Parkplätze dazu 2 Schwerbehinderten Plätze, 1 Motorrad Stellplatz, 5 Fahrrad Stellplätze\. "
                       r"Preise & Zeiten in der Parkzone 1 \(Preis über payby phone; 10 % günstiger als am Automaten\) "
                       r"Mindestens 10 Minuten (\d+,\d\d) € Höchstens 600 Minuten (\d+,\d\d) € "
                       r"Montag bis Freitag 08\.00 bis 18\.00 Uhr Samstag 08\.00 bis 14\.00 Uhr Sonntag frei", block)
    if not fee or not 0 < cents(fee[2]) <= cents(fee[3]):
        raise ValueError("Künzelsau: App-Tarif oder Gebührenzeiten unklar")
    apps = operators.visible(get(KZ_APPS))
    if ("Für bisherige Nutzerinnen und Nutzer von PayByPhone ändert sich nichts." not in apps
            or "unterschiedliche Servicegebühren anfallen" not in apps):
        raise ValueError("Künzelsau: PayByPhone nicht bestätigt")
    return {**loc, "n": "Parkhaus Rösleinsberg", "s": "Rösleinsbergstraße 29", "k": "multi-storey",
            "ort": "Künzelsau", "cap": int(fee[1]), "standortquelle": KUENZELSAU, "zahlungsquelle": KZ_APPS,
            "fc": "yes @ (Mo-Fr 08:00-18:00; Sa 08:00-14:00)",
            "t": f"PayByPhone, Zone 1: 10 Min. {fee[2]} €, 600 Min. {fee[3]} €. Mo-Fr 08:00-18:00, "
                 "Sa 08:00-14:00, So frei. App-Gebühren möglich",
            "tarifdetails": {"zahlung": "PayByPhone", "stufen_min_cent": [[10, cents(fee[2])], [600, cents(fee[3])]],
                             "automatenpreis": "unbekannt", "servicegebuehr": "möglich"}}


def collect(sources, get, records, stats):
    ids = {RW_NAEGELES, RW_DUTTENHOFER, RW_BAHN, RW_PENDLER, KORNHAUS}
    known = {row["id"]: row for row in records if row["id"] in ids}
    _rottweil(sources, get, known, stats)
    lot = known.get(KORNHAUS)
    if lot and lot.get("n") == "Parkhaus Kornhaus" and lot["k"] == "multi-storey":
        address = {"addr:city": "Waldshut-Tiengen", "addr:postcode": "79761", "addr:street": "Poststraße",
                   "addr:housenumber": "2"}
        if (all(lot["tags"].get(k) == v for k, v in address.items())
                and distance(lot, point(47.62241, 8.2175)) <= 30):
            key = "waldshut-tiengen:kornhaus"
            verified = bw_sites._read(sources, key, WALDSHUT, lambda: _waldshut(get, False))
            if verified and verified.get("t"):
                fields = ("h", "t", "tarifdetails", "preisquelle", "preisstand", "stadtquelle", "einfahrtshoehe")
                _attach(lot, {k: verified[k] for k in fields}, stats)
    rows = []
    for key, url, parse in (("waldshut-tiengen:viehmarktplatz", WALDSHUT, lambda: _waldshut(get, True)),
                            ("kuenzelsau:roesleinsberg", KZ_PARK, lambda: _kuenzelsau(get))):
        row = bw_sites._read(sources, key, url, parse)
        if row:
            rows.append(row)
            if row.get("hinweis_oeffnung"):
                sources.status[key].update(abweichung=True, error=row["hinweis_oeffnung"])
    stats["bw_betreiber"] += len(rows) + sum(r.get("preisquelle") in (RW_P2, RW_TABLE, WALDSHUT)
                                             for r in known.values())
    stats["bw_betreiber_preise"] += sum(bool(r.get("t")) for r in rows)
    return rows
