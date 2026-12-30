# Quellen und Datenlizenzen

Die automatisch erzeugten Daten stehen auf dem Branch `data`. Die Standorte und ergänzenden Quellen wurden gefiltert, normalisiert, nach Quell-ID gegliedert, teilweise zusammengeführt und in Kacheln aufgeteilt. Die Zuordnung der Gebühren, Zeitfenster und Höchstdauern ist eine Verarbeitung durch dieses Projekt. Angaben zu Quellstand, Abrufzeit, Anbieter und Einzellizenz stehen in `stats.json` unter `sources`. Die Detaildaten enthalten die jeweiligen Quellkennungen.

## OpenStreetMap

© OpenStreetMap-Mitwirkende. Die OpenStreetMap-Daten und die daraus abgeleitete Datenbank stehen unter der [Open Database License 1.0](https://opendatacommons.org/licenses/odbl/1-0/). [Urheberrecht und Lizenz](https://www.openstreetmap.org/copyright)

Der [Deutschland-Auszug von Geofabrik](https://download.geofabrik.de/europe/germany.html) liefert die OSM-Objekte. Die [Geofabrik-Länderpolygone](https://download.geofabrik.de/europe/germany/) sind Grundlage des Feiertagsrasters. Die Grenzflächen wurden mit den Kacheln verschnitten.

## Kreisstatistik Baden-Württemberg

© [BKG](https://www.bkg.bund.de) ([Jahr des letzten Bezugs in stats.json](https://github.com/Rosee9X/parking-data/blob/data/stats.json)) [dl-de/by-2-0](https://www.govdata.de/dl-de/by-2-0), [Datenquellen](https://sgx.geodatenzentrum.de/web_public/gdz/datenquellen/datenquellen_vg_nuts.pdf).

Die [Verwaltungsgebiete VG250](https://gdz.bkg.bund.de/index.php/default/open-data/wfs-verwaltungsgebiete-1-250-000-stand-01-01-wfs-vg250.html) wurden auf die Landflächen der 44 baden-württembergischen Kreise beschränkt. Aus diesen Flächen und den veröffentlichten Standorten wurden die Kreisstatistiken berechnet. Der Quellenvermerk mit dem Bezugsjahr steht in stats.json unter sources.vg250_bw.urheber.

## MobiData BW

**Datenpaket: MobiData BW; NVBW**. Nahverkehrsgesellschaft Baden-Württemberg mbH. [Gebündelte Parkdaten Baden-Württemberg](https://mobidata-bw.de/dataset/gebuendelte-parkdaten-bw) unter der [Datenlizenz Deutschland – Namensnennung – Version 2.0](https://www.govdata.de/dl-de/by-2-0).

Die [ParkAPI-Quellenliste](https://api.mobidata-bw.de/park-api/api/public/v3/sources) enthält abweichende Einzellizenzen, Namen und Verweise. Diese werden im Quellenverzeichnis übernommen. Ein fehlender Einzelwert bleibt als fehlend gekennzeichnet. Die Felder `lizenz`, `urheber` und `lizenz_url` beziehen sich auf den jeweiligen Anbieter. [Hinweise zur Namensnennung](https://mobidata-bw.de/pages/faq)

## Städte

- **Hamburg**. Freie und Hansestadt Hamburg, Behörde für Verkehr und Mobilitätswende (BVM), [Parkhäuser Hamburg](https://suche.transparenz.hamburg.de/dataset/parkhaeuser-hamburg17), [Datenlizenz Deutschland – Namensnennung – Version 2.0](https://www.govdata.de/dl-de/by-2-0). Grundlage sind der WFS und bei Ausfall die Standortdaten aus dem [amtlichen Archiv](https://data.gov.de/suche/daten/parkhauser-hamburg41c74). Der Startbestand `scripts/hamburg-2026-12-28.json` enthält die ausgewählten Stammdaten des WFS vom 28. Dezember 2026 um 11:30:51 UTC. Die Objekte sind nach ID sortiert. Belegungsmeldungen und Statusangaben wurden entfernt.
- **Heidelberg**. Stadt Heidelberg, Amt für Mobilität, [Parkleitsystem](https://parken.heidelberg.de/), [Parkhausmetadaten](https://ckan.datenplattform.heidelberg.de/dataset/parkhausmetadatenv2), [Creative Commons Namensnennung 4.0 International](https://creativecommons.org/licenses/by/4.0/). Die öffentlichen Standortdaten und Belegungsmeldungen wurden geprüft und nach Anlagen-ID zugeordnet. Preise wurden in Cent umgerechnet und nach Parkdauer geordnet. Die historischen Geometrien stammen über MobiData BW aus den städtischen Datensätzen [On-Street Parkplätze](https://mobidata-bw.de/dataset/on-street-parkplatze) und [Behindertenparkplätze](https://data.gov.de/suche/daten/behindertenparkplatze-in-heidelberg). Es wurden ausschließlich Standortfelder und Quellzeiten übernommen.
- **Ulm**. Ulmer Parkbetriebsgesellschaft mbH, [Parkdaten](https://parken-in-ulm.de/parkdaten) und [Belegungsabfrage](https://parken-in-ulm.de/get_parking_data), [Datenlizenz Deutschland – Namensnennung – Version 2.0](https://www.govdata.de/dl-de/by-2-0). Geänderte Daten. Die Meldungen wurden mit dem Betreiberverzeichnis abgeglichen, zeitlich gefiltert und den Anlagen zugeordnet. Preisstaffeln und Öffnungszeiten stammen von den verlinkten Betreiberseiten.
- **Berlin**. Land Berlin, [Parkraumbewirtschaftung und Parkzonen](https://daten.berlin.de/datensaetze/parkraumbewirtschaftung-parkzonen-wfs-86a217cc), [Datenlizenz Deutschland – Zero – Version 2.0](https://www.govdata.de/dl-de/zero-2-0).
- **Köln**. Stadt Köln, [Parkscheinautomaten](https://offenedaten-koeln.de/dataset/parkscheinautomaten-koeln), [Datenlizenz Deutschland – Zero – Version 2.0](https://www.govdata.de/dl-de/zero-2-0). [Kurzzeitregel mit Parkschein](https://www.stadt-koeln.de/leben-in-koeln/verkehr/parken/broetchentaste-15-minuten-kostenfrei-parken)
- **Karlsruhe**. Datensätze „Parkscheinautomaten“ und „Parkscheinautomatenflächen“, [Stadt Karlsruhe](https://transparenz.karlsruhe.de/organization/47f81b28-f494-4bca-a36c-b636924ad0c3), [Creative Commons Namensnennung 4.0 International](https://creativecommons.org/licenses/by/4.0/). Die Koordinaten wurden von EPSG:25832 nach WGS84 umgerechnet. [Automaten](https://transparenz.karlsruhe.de/dataset/parkscheinautomaten) · [Flächen](https://transparenz.karlsruhe.de/dataset/parkscheinautomatenflachen)
- **Bielefeld**. © Stadt Bielefeld, Amt für Geoinformation und Kataster ([CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)). [Parkplätze und Nutzungsbedingungen](https://bielefeld01.de/md/Daten/parkplaetze_p?FORMAT=HTML_Daten). Die Punkte wurden nach Zutrittsangaben gefiltert und für die Kacheln aufbereitet.

## Betreiber und Satzungen

**APCOA**. Die Kurzparkbedingungen stammen aus dem [APCOA-Standortverzeichnis](https://www.apcoa.de/einmal-parken/standorte/). Der Import verknüpft die Angaben mit der Standort-ID der ParkAPI. Die Detaildaten nennen die zugehörige Betreiberseite und den Prüfzeitpunkt. Für die ParkAPI-Daten gilt der jeweilige Lizenzvermerk in der Quellenliste.

**Rottweil**. Die Stadt veröffentlicht [Standorte und Gebühren](https://www.rottweil.de/de/Kultur-Tourismus/Gaesteservice/Anreise-Parken/Parkmoeglichkeiten) und die [Regeln am Nägelesgraben](https://www.rottweil.de/de/Stadt-Buerger/Aktuelles/Stadtnachrichten/Stadtnachricht?id=7208&item=article&view=publish). Am Bahnhof wird die Lage mit dem ParkAPI-Datensatz und der zugehörigen OSM-Fläche abgeglichen.

**Ellwangen (Jagst)**. Die [Stadt Ellwangen](https://www.ellwangen.de/buerger/rathaus-service/parken) veröffentlicht die Öffnungszeiten, Tarife und Nutzungsbedingungen. Der Import ordnet die bestätigten Angaben dem jeweiligen ParkAPI-Standort zu und erfasst die Zeitfenster für Höchstdauer und Parkscheibe.

**Waldshut-Tiengen**. Die [Parkhausgesellschaft Waldshut-Tiengen](https://www.parken-waldshut-tiengen.de/) und die [Stadt](https://www.waldshut-tiengen.de/leben/verkehr/parken/stellplaetze) liefern die Kurzparkgebühren. Der Lagepunkt des Viehmarktplatzes stammt aus der [Ortsbeschreibung der Schwarzwald Tourismus GmbH](https://www.schwarzwald-tourismus.info/attraktionen/viehmarktplatz-waldshut-35a151b05b). Die Koordinaten wurden auf fünf Nachkommastellen gerundet.

**Künzelsau**. Die [Stadt Künzelsau](https://www.kuenzelsau.de/freizeit%2Bund%2Bkultur/gastgeber/parken%2Bin%2Bder%2Bstadt) liefert den Standort. Die [Hohenlohe Touristikgemeinschaft](https://www.hohenlohe.de/attraktion/parkhaus-roesleinsberg-db7d462167) nennt die Gebühren für PayByPhone. Die [Stadtinformation zum digitalen Parken](https://www.kuenzelsau.de/rathaus%2Bund%2Bbuergertheke/pressemitteilungen/smartparkin%2B_03_12_2026_) dient zum Abgleich der Bezahlverfahren.

**PBW**. Parkraumgesellschaft Baden-Württemberg mbH, [Parkplatzverzeichnis](https://www.pbw.de/parken). Die öffentlich genannten Kurzparkangebote werden über die Anlagennummer mit der ParkAPI verknüpft. Übernommen werden Standort, Öffnungszeiten, Einschränkungen und die jeweiligen Gebühren. Die Detaildaten verweisen auf das einzelne Angebot.

Weitere Betreiberangaben stammen von [Park Service Hüfner](https://www.ps-huefner.de/parken.php), der [Stadt Konstanz](https://www.konstanz.de/leben+in+konstanz/mobilitaet/parkleitsystem) und den [Stadtwerken Konstanz](https://www.stadtwerke-konstanz.de/parken-laden/parken/). Für die Automaten in Ettlingen und Rastatt gelten die in `scripts/municipal.py` verlinkten Dokumente. Die Detaildaten enthalten den jeweiligen Beleg und den Zeitpunkt des Abgleichs.

Für Freudenstadt und Pforzheim werden die Kurzparkbedingungen von [Contipark](https://www.contipark.de/de/parken/freudenstadt/) ausgewertet. In Calw stammen die Standorte aus dem städtischen Verzeichnis und die Gebühren von den [Stadtwerken Calw](https://www.stadtwerke-calw.de/parkhaeuser/). In Ehingen werden die Angaben des [Parkhauses Sternplatz](https://sternplatz-ehingen.de/HOME/) mit dessen [Buchungsportal](https://sternplatz.arivo.app/garages/view/310d2b77-e152-4983-90ac-752c2eb3b26d) abgeglichen. In Mühlacker gelten die [Parkinformationen der Stadt](https://www.muehlacker.de/stadt/bauen-wirtschaft-verkehr/verkehr/parken.php) und die [Sperrmeldung der Stadt](https://www.muehlacker.de/stadt/aktuelles/meldungen/teilweise-sperrung-tiefgarage-januar-2027.php). Gespeichert werden die ausgewerteten Fakten, Fundstellen und Abrufzeiten.

`tarife.json` nennt die jeweilige Tarifseite, das Prüfdatum und die Zuordnung. Gespeichert werden die ausgewerteten Gebühren und Bedingungen. Bei automatischer Übernahme enthält der Datensatz den Link zur geprüften Betreiberseite und das Abrufdatum. Die Datenlizenzen der offenen Stadtquellen gelten für deren jeweilige Datensätze.
