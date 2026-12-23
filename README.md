# parking-data

Kostenlose Datenquelle für das iPhone-Widget „Smart Parking Radar“.

## Was hier passiert

- **Jeden Morgen** (ca. 5–6 Uhr) lädt GitHub Actions den OpenStreetMap-Auszug für Deutschland von Geofabrik,
  filtert alle öffentlichen Parkplätze mit Gebührenangabe (`fee`, `charge`, `charge:conditional`, `fee:conditional`, `maxstay`, `parking:disc`, `opening_hours`)
  und schreibt sie als kleine Kacheln (0,05 Grad) auf den Branch **`data`**.
- Das Widget lädt nur die Kacheln rund um deinen Standort, zum Beispiel
  `https://raw.githubusercontent.com/Rosee9X/parking-data/data/tiles/969_184.json`.
- `data/stats.json` zeigt nach jedem Lauf, wie viele Parkplätze in Deutschland eine Gebühr bzw. einen Tarif eingetragen haben.

Zusätzlich übernimmt das Skript offene Preisdaten der Städte: **Hamburg** (Parkhäuser mit Stunden-, Tages- und Nachtpreisen) und **Berlin** (Parkzonen mit Stundenpreis, Gebührenzeiten und Höchstparkdauer für den Straßenrand). Straßenrand-Parken aus OSM (`parking:left/right/both:*`) ist ebenfalls drin.

**Baden-Württemberg:** Jeden Morgen (meist zwischen 2 und 6 Uhr, GitHub startet geplante Läufe teils später) lädt das Skript alle Pkw-Parkobjekte von MobiData BW (ParkAPI, rund 27.000 Einträge von über 40 Städten, Gemeinden und Betreibern, darunter kleine Orte wie Keltern, Ladenburg, Sachsenheim, Kehl, Radolfzell sowie P+R-Plätze an Haltestellen im ganzen Land). `scripts/mobidata.py` übersetzt die Texte der Gemeinden (Gebührenzeiten, Höchstparkdauer, Parkscheibe, Bewohnerzeiten, Tarife) in das Format der OSM-Daten. Was nicht sicher erkannt wird, bleibt „Preis unbekannt“.

Für Straßenabschnitte mit Gebühr, aber ohne Preis in den Daten gilt der Tarif der Stadtsatzung (als Schätzung markiert): Friedrichshafen (Parkgebührensatzung ab 01.05.2025: gelbe Zone 4,0 ct/min, max. 17 €/Tag; rote Zone 2,2 ct/min, max. 60 min; Campus 1 €/h), Heidelberg (mindestens 3 €/h in bewirtschafteten Zonen), Esslingen (3 €/h Altstadt). Außerdem für Straßen, die als gebührenpflichtig bekannt sind: **Stuttgart** (Parkgebührensatzung ab 01.10.2026: Zone City 6,40 €/h, 8–22 Uhr, max. 1 Std.; übrige Gebiete 1,50 €/h), **Mannheim** (Satzung ab 01.02.2026: Zone 1 1,00 € je 15 Min, Mo–Sa 9–20 Uhr; Zone 2 0,50 € je 15 Min, Mo–Fr 9–18, Sa 9–14 Uhr, Tagessatz 8 €), **Böblingen** Innenstadt (Satzung ab 01.05.2025: erste 30 Min 0,50 €, ab 2027 1,00 €, dann 0,50 € je 15 Min, Mo–Sa 8–22 Uhr). Die Zonen sind nur grob als Rechteck hinterlegt. In `tarife.json`: Mannheimer City-Parkhäuser (MPB), Mannheim Hbf P4, Waiblingen Schwanen und Hallenbad. Weitere Stadtzonen (grob, als Schätzung): Karlsruhe Zone 1 (1,50 € je 15 Min ab 01.06.2026), Freiburg Innenstadt (4,20 €/h), Tübingen Zone 1 (0,15 € je 3 Min, 8–20 Uhr), Ulm (2,50 €/h, werktags 9–22, max. 2 Std.), Ludwigsburg Zone 1 (3 €/h, Mo–Fr 8–19), Konstanz Altstadt (3 €/h), Ravensburg Zone I (1,50 € je 30 Min), Aalen (0,50 € je 20 Min, max. 2 Std.), Pforzheim (2 €/h), Heilbronn Zone I (ab 2027: 1 € je 20 Min, täglich 8–18, max. 1 Std.), München (Altstadt 0,50 € je 12 Min, sonst 0,10 € je 3 Min), Köln Innenstadt (ab 4 €/h), Düsseldorf 1a (0,90 € je 12 Min), Dortmund City (2,50 €/h, 7–22, max. 1 Std.), Hannover Zone 1 (1,30 € je 30 Min, Mo–Sa 9–20), Nürnberg Altstadt (ab 1,25 € je 30 Min), Dresden Altstadt (2,40 €/h, Tag 12 €, 8–20 Uhr).

**Köln:** alle rund 2.600 Parkscheinautomaten der Stadt mit Gebühr, Gebührenzeit und Höchstparkdauer (Offene Daten Köln, monatlich neu). Straßenabschnitte aus OSM mit Gebühr bekommen den Preis des nächsten Automaten (bis 80 m).

**Feiertage:** `holidays.json` gibt je Kachel an, welche Feiertage des Bundeslands dort gelten (Grenzen aus den Geofabrik-Polygonen). An Landesgrenzen nur die gemeinsamen; Feiertage, die nur in Teilen eines Landes gelten, bewusst nicht.

**Schutz vor Ausfällen:** Ist eine Quelle (MobiData, Hamburg, Berlin, Köln) nicht erreichbar, bleibt ihr letzter guter Stand bis zu 21 Tage erhalten, alles andere wird normal aktualisiert (`<quelle>_stand` in `stats.json`). Bricht eine Zahl (Parkplätze, MobiData, Hamburg, Berlin) um mehr als 15 % gegenüber dem letzten Lauf ein, wird nicht veröffentlicht; die Daten vom Vortag bleiben. Straßenrand „gratis“ mitten zwischen bezahlten Abschnitten wird als „gratis?“ markiert.

**Kleine Orte:** Parkplätze ganz ohne Gebührenangabe in OSM liegen in eigenen Kacheln (`u/`). Das Widget lädt sie nur, wenn in der Nähe kaum etwas bekannt ist, und zeigt sie mit „Preis ?“.

Keine KI, keine bezahlten Dienste, keine Schlüssel.

## Tarife selbst ergänzen

In `tarife.json` (Branch `main`) kannst du Tarife für Parkhäuser eintragen, die nirgends maschinenlesbar stehen.
Auf github.com: Datei öffnen, Stift-Symbol, Eintrag kopieren und anpassen, „Commit changes“.
Das Widget liest die Datei beim nächsten Laden (spätestens nach einem Tag).

Noch besser für alle: fehlende Tarife direkt in OpenStreetMap eintragen (`charge=*`), dann landen sie nach dem nächsten Morgenlauf automatisch hier.

## Lauf von Hand starten

Reiter **Actions** → „Parkplatz-Kacheln bauen“ → **Run workflow**.
Hat GitHub den täglichen Lauf nach längerer Ruhe pausiert, dort auf **Enable workflow** tippen.

## Lizenz

Kacheln: © OpenStreetMap-Mitwirkende, ODbL (siehe `LICENSE-DATA.md`). Skripte: frei verwendbar.
