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
    --table=ways --dbname="$PGDATABASE" "$dump"
roads=$(psql -XAt -v ON_ERROR_STOP=1 -c 'SELECT count(*) FROM public.ways')
(( roads > 0 ))

ogr2ogr -f MVT "$work/lion.mbtiles" "PG:" \
    -sql 'SELECT gid AS way_id, the_geom FROM public.ways' -nln ways \
    -dsco FORMAT=MBTILES -dsco NAME='NYC LION roads' -dsco TYPE=baselayer \
    -dsco MINZOOM=10 -dsco MAXZOOM=14 -dsco TEMPORARY_DB="$work/mvt.sqlite"

summary=$(ogrinfo -ro -so -oo ZOOM_LEVEL=11 "$work/lion.mbtiles" ways)
printf '%s\n' "$summary"
grep -Eq '^Feature Count: [1-9][0-9]*$' <<< "$summary"
printf '%s\n' "$inputs" > "$work/inputs"
chmod 644 "$work/lion.mbtiles" "$work/inputs"
mv -f "$work/lion.mbtiles" "$output"
mv -f "$work/inputs" "$stamp"
printf 'Built LION tiles from %s routing edges\n' "$roads"
