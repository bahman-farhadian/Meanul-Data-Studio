#!/bin/bash
set -euo pipefail

dump=/graph/routable-graph.dump
output=/tiles/lion.mbtiles
stamp=/tiles/lion.inputs.sha256
inputs=$(sha256sum "$dump" /build-lion.sh | cut -d ' ' -f1)
if [[ -s "$output" && -f "$stamp" && "$(cat "$stamp")" == "$inputs" ]]; then
    printf 'Using prepared LION tiles from %s\n' "$dump"
    exit 0
fi

work=$(mktemp -d /tiles/.lion.XXXXXXXX)
trap 'rm -f "$work/lion.mbtiles" "$work/mvt.sqlite" "$work/inputs"; rmdir "$work"' EXIT
pg_restore --exit-on-error --no-owner --no-privileges \
    --table=ways --table=city_zones_source --dbname="$PGDATABASE" "$dump"
roads=$(psql -XAt -v ON_ERROR_STOP=1 -c 'SELECT count(*) FROM public.ways')
(( roads > 0 ))

psql -Xq -v ON_ERROR_STOP=1 <<'SQL'
CREATE VIEW map_ways AS
SELECT the_geom FROM public.ways;

CREATE TABLE map_boroughs AS
SELECT borough AS name,
       ST_Multi(ST_Union(ST_CollectionExtract(ST_MakeValid(boundary), 3)))::geometry(MultiPolygon, 4326) AS geom
FROM public.city_zones_source
WHERE borough IN ('Bronx', 'Brooklyn', 'Manhattan', 'Queens', 'Staten Island')
GROUP BY borough;

CREATE VIEW map_labels AS
SELECT name, ST_PointOnSurface(geom)::geometry(Point, 4326) AS geom
FROM map_boroughs;
SQL

ogr2ogr -f MVT "$work/lion.mbtiles" "PG:" map_ways map_boroughs map_labels \
    -dsco FORMAT=MBTILES -dsco NAME='NYC LION roads' -dsco TYPE=baselayer \
    -dsco MINZOOM=10 -dsco MAXZOOM=14 -dsco MAX_SIZE=750000 \
    -dsco CONF='{"map_ways":{"target_name":"ways"},"map_boroughs":{"target_name":"boroughs"},"map_labels":{"target_name":"borough_labels"}}' \
    -dsco TEMPORARY_DB="$work/mvt.sqlite"

summary=$(ogrinfo -ro -so -oo ZOOM_LEVEL=11 "$work/lion.mbtiles" ways boroughs borough_labels)
printf '%s\n' "$summary"
for layer in ways boroughs borough_labels; do
    awk -v layer="$layer" '
        /^Layer name: / { active = ($0 == "Layer name: " layer) }
        active && /^Feature Count: [1-9][0-9]*$/ { found = 1 }
        END { exit !found }
    ' <<< "$summary"
done
printf '%s\n' "$inputs" > "$work/inputs"
chmod 644 "$work/lion.mbtiles" "$work/inputs"
mv -f "$work/lion.mbtiles" "$output"
mv -f "$work/inputs" "$stamp"
printf 'Built LION tiles from %s routing edges\n' "$roads"
