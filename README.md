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
