# Smart Parking Radar

Kostenlose Parkplatzdaten für das iPhone-Widget. Die täglichen Importe laufen auf öffentlichen GitHub-Runnern mit offenen Daten und ohne API-Schlüssel.

## Schnittstelle

| Branch | Pfad | Inhalt |
| --- | --- | --- |
| `data` | `tiles/<i>_<j>.json` | Parkstandorte, Straßenabschnitte und Automaten |
| `data` | `u/<i>_<j>.json` | Standorte ohne Preisangabe |
| `data` | `stats.json` | Bauzeit, Mengen, Quellen, Ersatzstände, Warnungen und Zusatzseiten |
| `data` | `holidays.json` | Feiertagsmasken je Kachel mit Angaben zu unsicheren Grenzen |
| `main` | `tarife.json` | Geprüfte Betreiberpreise und datierte Regeln |

Die Kachelkennung ist `floor(Breite × 20)_floor(Länge × 20)` auf Basis der publizierten Koordinaten. Auch eine leere Kachel enthält eine JSON-Liste. Beispiel für Reutlingen unter [tiles/969_184.json](https://raw.githubusercontent.com/Rosee9X/parking-data/data/tiles/969_184.json).

Die bestehenden Kurzfelder bleiben erhalten. `a` und `o` sind Breite und Länge, `n` der Name, `k` die Art und `s` die Straße. `f` beschreibt die Gebührenpflicht, `fc` deren Bedingung, `c` und `cc` die Kosten und `t` den Tariftext. `e: "ab"` kennzeichnet einen Mindestpreis während der Umstellung. `h`, `m`, `mc`, `d` und `q` stehen für Öffnungszeiten, Höchstdauer, bedingte Höchstdauer, Parkscheibe und unsicheren Zugang. `pr` kennzeichnet P+R. `mb`, `i`, `ty`, `cap` und `rt` enthalten Anbieter, ParkAPI-ID, Typ, Kapazität und den Hinweis auf verfügbare Echtzeitdaten. Die täglichen Kacheln sind eine Momentaufnahme. Für aktuelle Belegung zählt der Zeitstempel im Quelldatensatz.

Nur ein ausdrücklich belegtes `f=no` ohne Widerspruch darf als kostenfrei gelten. Fehlende Preise, gemischte Bedingungen und unbekannte Nutzerrechte bleiben offen. Die Schätzwerte aus Stadt-Rechtecken und aus der Höchstparkdauer entfallen.

## Tarife und Zuordnung

Das Widget lädt `tarife.json` direkt von `main`. Sein Cache kann einen früheren Stand noch etwa drei Stunden verwenden. Seine Suche im Umkreis von 60 m sieht nur Einträge aus `tarife`. Der Import prüft bei jedem Build alle Treffer in diesem Radius. Unbestätigte Nachbarn werden ausschließlich in den Detaildaten geführt. `nur_id` enthält Betreiberpreise, die nur für die dort genannten Quell-IDs und Namen gelten. Die Kontrollpunkte begrenzen die zulässige Ortsabweichung. `gesperrt` erklärt ausgeschlossene Zuordnungen.

Für eindeutig bestätigte Anlagen liefert der Import den Tarif direkt im Feld `t`. Der tägliche Lauf prüft die Betreiberseiten. Wenn sich nur positive Beträge ändern, müssen weiterhin alle zugehörigen Anlagen, die Staffelgrenzen, freie Intervalle, Gültigkeitszeiten und Sonderbedingungen übereinstimmen. Der Freigabejob berechnet die Änderung erneut aus dem geprüften Paket und aktualisiert bei Bedarf `tarife.json` auf `main` zusammen mit den Kacheln auf `data`. Bei einem ungeklärten Preisblatt oder einer unbestätigten Anlage entfernt er den betroffenen Eintrag aus der Radiussuche. Die Zuordnung bleibt unter `nur_id` für die erneute Prüfung im Import erhalten.

Die Felder `tarif_updates` und `tarif_sperren` in `stats.json` nennen die betroffenen Anlagen. Eine neue Tarifstruktur erfordert einen passenden Parser. Der Import lässt unbestätigte Preise offen. Bei Belegung und anderen zeitabhängigen Angaben bleibt der Quellzeitpunkt erhalten.

Ein einzelner belegter Tagespreis steht als `4.00 EUR/day` in `c` und `4 € pro Tag` in `t`. Tageshöchstsätze, Sonderkonditionen, mehrteilige Tarife und Preise für 24 Stunden behalten ihre eigenen Einheiten.

Die Berechnung in `scripts/tariffs.py` dient als Referenz für Tests. Sie verwendet Cent, angefangene Intervalle und die Ortszeit Europe/Berlin. Bei unklaren Übergängen, abgelaufenen Tarifen oder fehlender Berechtigung gibt sie keinen Preis zurück. Tagesgrenzen, Kalendertickets, 24-Stunden-Tarife und Nachtfenster sind getrennt hinterlegt.

Für Reutlingen gelten ab dem 1. Januar 2027 die Zonen III a und III b. Der Federnseeplatz erhält die neue Regel erst bei übereinstimmender ParkAPI-ID, Adresse und OSM-Fläche. Die frühere P+R-Zuordnung an Unter den Linden 8 ist gesperrt. Die Satzung bleibt als Regelwerk verfügbar. Für die Zonen in Böblingen und Heilbronn sind die Preiswechsel ebenfalls datiert. Eine Zuordnung verlangt einen belegten Standort oder eine eindeutig bestätigte Zone.

## Quellen

- **OpenStreetMap** liefert die Flächen, Punkte und Straßenseiten. Die Pkw-Regel hat Vorrang vor allgemeinem Zugang. Bedingte Gebühren und Höchstdauern bleiben erhalten. Das Feiertagsraster schneidet die Kacheln mit den Geofabrik-Länderpolygonen. An Grenzen enthält die Maske nur gemeinsame Landesfeiertage. Lokale Ausnahmen brauchen eigene Belege.
- **MobiData BW** liefert Pkw-Anlagen, Einzelplätze, Anbieter, Regeln und Zeitstempel über ParkAPI v3. Die Abfrage prüft alle Seiten und die Gesamtzahl. Standorte erhalten die Kennung aus Anbieter-UID und Original-ID. Die Einzelplätze stehen separat unter `details/`. Einzelne Anbieter können ausfallen, während andere weiter aktualisiert werden.
- **Hamburg** liefert Parkhäuser, Tiefgaragen und Parkplätze per WFS. Die Anzahl wird gegen die Abfrage `resultType=hits` geprüft. Bei fehlender Sicherung steht ein geprüfter Startbestand vom 28. Dezember 2026 mit 133 Anlagen zur Verfügung. Für die Frist von 21 Tagen zählt der ursprüngliche Abruf. Der Import prüft das städtische Archiv bereits während eines Ausfalls. Ist auch das Archiv unerreichbar, stehen 120 historische Standorte vom 20. Mai 2026 lokal bereit. Erst nach Ablauf des WFS-Ersatzes erscheinen diese mit unsicherem Zugang in `u/`. Das Archiv enthält ausschließlich Standorte ohne Preise oder Belegungsdaten. `stats.json` nennt das Datum der Archivdatei und den Status `archiv` für die lokale Kopie.
- **Heidelberg** liefert die Parkhäuser über das Parkleitsystem der Stadt. Die Verknüpfung mit der ParkAPI verlangt die passende Anlagen-ID, den Namen und einen Abstand von höchstens 20 Metern. Bei widersprüchlichen Preisstufen oder Sonderbedingungen bleibt der Preis offen. Die Tabellen nennen konkrete Parkdauern. Nur diese Werte lassen sich direkt abrechnen. Die Belegung steht ausschließlich in den Details und wird nur für plausible Meldungen der letzten Stunde übernommen. Maßgeblich ist die Zeit der Messung.
- **Heidelberger Erhebungen**. Bei einer Fehlermeldung der ParkAPI bleiben die gelieferten Geometrien der Straßenabschnitte und Behindertenparkplätze gesondert in `details/archiv/` nachvollziehbar. `stats.json` nennt die Anzahl unter `archiv_count`. Die Archivdateien enthalten Standort und Quellzeit ohne Gebührenangaben. Sie fließen in keine Kachel ein.
- **PBW** liefert Kurzparkangebote aus dem Betreiberverzeichnis. Der Import prüft Anlagennummer, Standort und Anschrift. Preisstaffeln enthalten die Bedingungen für Freiminuten, Thermenbesuche, App-Tarife und Zeitkarten. Beim Krankenhaus Mühlacker setzt der Import den Standort aus, solange der Betreiberpunkt vom Klinikgelände abweicht. Anlagen mit identischen Koordinaten bleiben bei verschiedenen IDs getrennt.
- **Hüfner** liefert Öffnungszeiten und Preisstaffeln über das Standortverzeichnis. Der Import verlangt eine übereinstimmende Adresse und eine bestätigte Zufahrt. In Pforzheim prüft er fehlerhafte Postleitzahlen anhand der Stadtanlage, der Anschrift und der Kapazität. In Reutlingen prüft er die städtischen Öffnungszeiten am Bahnhof.
- **APCOA** liefert die Kurzparkbedingungen aus dem Standortverzeichnis. Für Baden-Württemberg prüft der Import die ParkAPI-ID, den Namen, die Anschrift, die Kapazität und die Lage. Für die Öffnungszeiten müssen Wochenplan und strukturierte Daten übereinstimmen. Reine Mindestpreise bleiben offen. Die Tariftexte behalten Freiminuten, Nachtfenster und Tagesgrenzen. Eine bestätigte Schließung bleibt auch bei Ausfällen bestehen, bis der Betreiber die Öffnung wieder bestätigt.
- **Contipark** liefert die Verzeichnisse von Freudenstadt und Pforzheim. Neue Anlagen werden aus den Stadtverzeichnissen erkannt. Der Import prüft Standort, Öffnung und den vollständigen Regeltarif. Kundenkartentarife bleiben getrennt. Das Parkhaus Central weist den regulären Preis nur für Montag bis Samstag aus.
- **Calw** liefert die Standorte der fünf Parkhäuser. Die Stadtwerke veröffentlichen die Öffnungszeiten und Gebühren. Die HTML-Staffel für Heumaden wird direkt ausgewertet. Für ZOB, Haggasse, Calwer Markt und Kaufland prüft der Import den aktuellen Link und die SHA-256-Prüfsumme des Tarifblatts. Die einzelnen Tarifabschnitte werden addiert. Ein geändertes Blatt setzt den Preis der betroffenen Anlage bis zur Prüfung aus.
- **Ehingen** liefert das Parkhaus Sternplatz. Die Gebühren müssen auf der Betreiberseite und im Buchungsportal übereinstimmen. Der Sonntagshöchstsatz gilt für den genannten Wochentag. Tages- und Nachtgrenzen stehen getrennt in den Details.
- **Mühlacker** liefert die Stadtmitte/Rathaus-Tiefgarage P 30. Die Stadt und die Stadtwerke bestätigen das Parkhaus am Kelterplatz. Der Import prüft Freiticket, Samstag, Theater-Ticket und Zufahrtszeiten. Ab dem 11. Januar 2027 entfallen die Gesamtkapazität und die gesperrte Zufahrt über die Hindenburgstraße. Dafür gilt die Ortszeit in Deutschland.
- **Friedrichshafen** liefert zeitlich begrenzte Parkscheibenregeln. Das Feld mc enthält die Höchstdauer mit dem zugehörigen Zeitfenster. Die Parkscheibenpflicht allein belegt keinen gebührenfreien Standort.
- **Ellwangen** liefert die Kurzparkregeln für P1 bis P14. Für die Preisübernahme müssen Nummer, Name, Anschrift, Kapazität und Öffnungszeit mit der ParkAPI übereinstimmen. P2 verlangt für die ersten zwei gebührenfreien Stunden einen Parkschein. P5, P9 und P10 verlangen zeitweise eine Parkscheibe. P1 und P3 bleiben wegen eingeschränkter Nutzung außerhalb der allgemeinen Parkplatzsuche. Bei älteren widersprüchlichen OSM-Angaben bleibt die Gebühr offen.
- **Rottweil** liefert die Gebührenübersicht für die Innenstadt und den Bahnhof. Der Import prüft den Link und den Dokumentstand. Am Nägelesgraben gelten die vier Stunden Höchstdauer auch an Sonn- und Feiertagen während der Gebührenzeit. Am Bahnhof verlangt die Zuordnung zusätzlich die ParkAPI-Referenz auf die OSM-Fläche. Die widersprüchliche Gratisangabe an der Duttenhofer-Anlage bleibt gesperrt.
- **Waldshut-Tiengen** liefert die Kurzparkgebühren für Kornhaus und Viehmarktplatz. Betreiber und Stadt müssen die gleichen Beträge nennen. Für den Viehmarktplatz dient die Platzmitte als Lagepunkt. Bei abweichenden Einfahrtszeiten bleibt das Feld h leer.
- **Künzelsau** liefert den Lagepunkt des Parkhauses Rösleinsberg. Der Tarif von Hohenlohe Touristik gilt für PayByPhone. Der Import prüft die Angaben der Stadt zum Bezahlverfahren und kennzeichnet mögliche Servicegebühren. Die beiden veröffentlichten Beträge gelten für die genannten Dauern.
- **Ulm** liefert ein Betreiberverzeichnis und separate Preisblätter. Widersprüche zwischen Tarifübersicht und Einstellbedingungen sperren den Preis. Bestätigte Teilstaffeln bleiben in den Details. Belegungsmeldungen werden nur bei passender Anlagen-ID, Kapazität und einem Alter von höchstens zehn Minuten zum Abrufzeitpunkt gespeichert.
- **Konstanz** liefert Zufahrtszeiten über das städtische Parkleitsystem. Der Import prüft ergänzend die Betreiberangaben der Stadtwerke. Die Europabrücke hat getrennte Gebühren je Parkzone.
- **Berlin** liefert Zonen mit Gebühren und Zeitfenstern. Der Import prüft die vollständige Straßenlinie oder Parkfläche auf eindeutige Deckung durch eine Zone. Bei OSM-Gebühren mit freien Zeitfenstern prüft er, ob diese die amtliche Gebührenzeit exakt ergänzen. Mehrere mögliche Beträge, abweichende Zeitpläne und örtliche Sonderregeln bleiben offen. Für Berlin-Mitte prüft der Import zusätzlich die Feiertage und die Ausnahme für Zone 29. Eine Angabe zur Höchstdauer eines Teilgebiets bleibt an der Zone.
- **Stuttgart-City**. Das Straßenverzeichnis Ci3 erfasst Rotebühlplatz und Münzstraße in voller Länge. Der Import prüft die Parkgebührensatzung, das Straßenverzeichnis, die Gebührenzeiten und die OSM-Standorte. Für bestätigte öffentliche Straßenparkplätze gelten in der City 1,40 € bis zehn Minuten und danach 0,10 € je angefangene Minute. Die Höchstdauer beträgt eine Stunde im Gebührenfenster. Sonn- und Feiertage sind ausgenommen. Reine Stellplätze für Menschen mit Behinderung sind von der allgemeinen Suche ausgeschlossen.
- **Köln** liefert die datierte Automatenliste über das städtische Portal. Bei einem Ausfall prüft der Import den Eintrag bei GovData. Während der Umstellung ab dem 19. Dezember 2026 führt der Import den vorherigen regulären Kurzzeittarif mit `e: "ab"`. Er prüft die Gebührenordnung und die Automatenliste getrennt. Bei Tagesgebühr, möglichem Kurzzeitticket oder Sondertarif bleibt der Preis offen. Für die Standorte gilt der Monat der Liste. Für OSM-Straßenplätze müssen alle Automaten im Umkreis von 80 Metern übereinstimmende Preise, Gebührenzeiten und Höchstdauern liefern. Garagen und P+R sind ausgeschlossen.
- **Karlsruhe** liefert Automaten und die Flächen der Parkraumbewirtschaftung. Ein Minutenpreis wird nur aus einer vollständig passenden Staffel übernommen. Für Ettlingen und Rastatt gleicht der Import die Automaten mit den geprüften städtischen Gebührenblättern ab. Bei geänderten Dokumenten bleibt die betroffene Gebühr offen.
- **München**. Die amtlichen Parkseiten werden anhand von Straßennamen, Linienrichtung und Seite im Umkreis von 18 Metern abgeglichen. Der Import prüft die Gebietsgrenze, die Gebührenordnung und den Beschluss zur Umstellung. Bei widersprüchlichen Regeln bleibt der Preis offen. Reine Bewohnerflächen, Sonderstellplätze und Halteverbote werden ausgeblendet. Parkscheibenregeln erhalten die Höchstdauer. Bei Bewohnerparken am Abend endet das öffentliche Zeitfenster vorher.
- **Düsseldorf**. Der Import sucht die aktuelle Jahresdatei über das Stadtportal und bei GovData. Für die Abrechnung gelten die amtlichen Zwölf-Minuten-Intervalle. Bei zwei Stunden Höchstparkzeit wird die Grenze mit dem Gebührenfenster veröffentlicht.
- **Freiburg**. Der Import gleicht die Automaten mit den Gebührenzonen und den Bewohnergebieten ab. Bei abweichenden Sätzen bleibt der Preis offen. Das 24-Stunden-Ticket steht nur bei ausdrücklich bestätigtem Betrag und passender Parkdauer in `c`. P+R und Gebiete mit getrenntem Bewohnerparken werden von der Preisübertragung ausgenommen. Für beide Städte gilt der Abgleich aller Automaten im Umkreis von 80 Metern.
- **Bielefeld** liefert Standorte, Zugangshinweise und Kapazitäten. Die Stadt kennzeichnet die Angaben zur öffentlichen Nutzung als veraltet. Unklare oder beschränkte Einträge bleiben in den Detaildaten.

Die [Datenlizenz](LICENSE-DATA.md) nennt die Quellen und erforderlichen Vermerke.

`stats.json` enthält unter `strassenpreise` die Zahl der zugeordneten, offenen und widersprüchlichen Straßenplätze sowie eine Stichprobe mit bis zu zehn IDs je Stadt. `preisabdeckung` zählt die sichtbaren Einträge mit belegter Gebührenpflicht für Dienstag 11 bis 12 Uhr ohne Feiertag. Unklare Zugänge und Zeitbedingungen stehen in eigenen Zählern. Die Stadtwerte beziehen sich auf die dokumentierten Suchbereiche der Quellen.

`stats.json` enthält unter `bw` die veröffentlichten Einträge innerhalb des Geofabrik-Länderpolygons für Baden-Württemberg, insgesamt und je Quelle. Dazu zählen auch Straßenabschnitte und Automaten. `mit_preis` zählt Einträge mit `c` oder `t`. `mit_oeffnungszeiten` zählt Einträge mit `h`. Gebührenzeiten, Höchstdauern, unbekannte Preise und Konflikte haben eigene Zähler.

Der Import prüft für jeden ausgewiesenen Preis, jede bedingte Gebühr und jede Gratisangabe den Beleg und den Quellzeitpunkt. Für die neu angebundenen Betreiberseiten werden bei einem Ausfall die Preisangaben ausgesetzt. Die ursprüngliche Abrufzeit bleibt am Ersatzdatensatz erhalten.

Unter bw.kreise stehen dieselben Zähler für die 44 Stadt- und Landkreise, geordnet nach amtlichem Kreisschlüssel. Der Import verwendet die Landflächen des BKG. Punkte an Grenzen oder außerhalb der Kreisflächen zählt bw.ohne_kreis separat. Die Kreisstatistik dient ausschließlich der Kontrolle der Abdeckung. Bei einem fehlenden Kreiswert für Preise oder Öffnungszeiten warnt der Workflow.

## Betrieb und Prüfung

GitHub Actions startet um 01:17 und 03:47 UTC. GitHub kann die Starts verzögern. Der zweite Lauf überspringt einen gesunden Tagesstand. Bei Teilfehlern verwendet er den geprüften Deutschland-Auszug erneut und wiederholt betroffene Quellen. Nach Änderungen an Skripten, Workflow, Abhängigkeiten, Lizenztext oder `tarife.json` auf `main` startet ein neuer Bau.

Der Deutschland-Auszug und seine Prüfsumme werden bei Verbindungsfehlern bis zu dreimal erneut angefordert. Nur bei einem gescheiterten Download kann der Bau mit dem geprüften OSM-Auszug weiterlaufen. Seine ursprüngliche Abrufzeit bleibt erhalten. Der nächste geplante Lauf versucht den Download erneut. Eine falsche Prüfsumme, ein fehlerhafter Auszug oder ein Einbruch des OSM-Pflichtbestands um mehr als 15 % stoppt die Freigabe.

Für Ergänzungen gilt die Prüfung je Quelle. Ein Ausfall verwendet bis einschließlich Tag 21 den letzten validierten Teilbestand. Ab Tag 22 entfällt dieser Ersatz. Bei fehlendem OSM-Pflichtbestand bleibt die letzte veröffentlichte Generation online. `stats.json` enthält pro Quelle den Prüfzeitpunkt `checked`, den letzten erfolgreichen Abruf `fetched`, den Status, die Anzahl und gegebenenfalls das Alter oder die Fehlerursache. Für den Nachbau enthält die Datei zusätzlich die Code-Revision, die Werkzeugversionen, die Prüfsumme der Tarifdatei und die Geofabrik-Prüfsumme des PBF.

Die Prüfung läuft ohne Schreibrecht. Der Freigabejob kontrolliert das Paket erneut und veröffentlicht es mit einem einzigen atomaren Git-Push. Bei einer zwischenzeitlichen Änderung von `data` oder `main` endet der Lauf vor der Freigabe. Der Datenbranch enthält den aktuellen Stand und höchstens zwei Vorgänger. Im Actions-Workflow „Parkplatz-Kacheln bauen“ kann `rollback` die vorige validierte Generation wiederherstellen, sofern ihre Tarifprüfsumme mit `main` übereinstimmt. Der erste alte Datenstand ohne Manifest ist dafür ungeeignet.

Die Kacheln dürfen höchstens 450.000 Byte groß sein. Bei dichten Kacheln liegen Zusatzfelder in `details/`. Falls die Kachel danach noch zu groß ist, nennt `stats.json` die weiteren Seiten unter `pages/`. Das bisherige Widget liest die erste Seite. Die vollständigen Standortdaten stehen nach Breitenindex in `details/<i>.json.gz`. Sie enthalten Quell-IDs, Zeitstempel, ursprüngliche Felder, Preisbelege und Einschränkungen. `manifest.json` verweist auf die Prüfsummen in `checksums.json.gz`. Für konsistente Mehrfachabrufe kann ein Client die Commit-ID des Datenstands in seinen URLs verwenden.

### Lokal prüfen

Python 3.12 mit den in `requirements.txt` fixierten Paketen für den Linux-Runner. Die Tests verwenden lokale Beispiele und ein temporäres Git-Repository.

```sh
python -m pip install --only-binary=:all: --require-hashes -r requirements.txt
python -m unittest discover -s tests -v
bash -n scripts/osm_extract.sh
```

Der lokale Bau aus gespeicherten GeoJSON-Sequenzen benötigt keinen Netzabruf. Er verwendet ein separates Ausgabeverzeichnis und ist als Offline-Stand markiert.

```sh
python -m scripts.build_tiles parking.geojsonseq out street.geojsonseq
```

Für den produktiven Import sind ein vorheriger Datenstand und ein neuer, leerer Ausgabeordner erforderlich. Vor der Übernahme nach `main` auf einem eigenen Branch prüfen. Der Widget-Code liegt außerhalb dieses Repositories.
