#!/usr/bin/env bash
set -euo pipefail

cd "$1"
url=https://download.geofabrik.de/europe/germany-latest.osm.pbf
curl --fail --silent --show-error --location --retry 3 --retry-max-time 2400 \
  --connect-timeout 20 --max-time 1500 "$url" -o germany-latest.osm.pbf
curl --fail --silent --show-error --location --retry 3 --max-time 45 "$url.md5" -o checksum
md5sum -c checksum
osmium --version > osmium-version
osmium fileinfo -g header.option.osmosis_replication_timestamp germany-latest.osm.pbf > timestamp
osmium tags-filter germany-latest.osm.pbf nwr/amenity=parking -o parking.osm.pbf
osmium tags-filter germany-latest.osm.pbf 'w/parking:both*' 'w/parking:left*' 'w/parking:right*' \
  'w/parking:lane:*' 'w/parking:condition:*' -o street.osm.pbf
printf '%s\n' '{"attributes":{"timestamp":"@timestamp"},"area_tags":true,"linear_tags":true}' > export.json
osmium export parking.osm.pbf -c export.json -f geojsonseq --geometry-types=point,polygon \
  --add-unique-id=type_id -o parking.geojsonseq
osmium export street.osm.pbf -c export.json -f geojsonseq --geometry-types=linestring \
  --add-unique-id=type_id -o street.geojsonseq
