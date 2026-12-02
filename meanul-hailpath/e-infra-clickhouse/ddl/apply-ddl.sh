#!/bin/sh
# Create the analytics tables on the one ClickHouse.
#
# Every file in this directory is applied in name order, and every statement
# uses IF NOT EXISTS, so running this again changes nothing. That makes it
# the normal way to roll out a new table: add the file, run the one-shot.
#
# An incompatible existing catalog requires the explicit migration path.
set -eu

CH_HOST="${CH_HOST:-hailpath-clickhouse}"
CH_USER="${CH_USER:-default}"
CH_PASSWORD="${CH_PASSWORD:-}"

client() {
    clickhouse-client --host "$CH_HOST" --user "$CH_USER" --password "$CH_PASSWORD" "$@"
}

echo "waiting for ClickHouse at ${CH_HOST} ..."
attempt=1
while [ "$attempt" -le 30 ]; do
    if client --query "SELECT 1" >/dev/null 2>&1; then
        break
    fi
    echo "  not ready yet (attempt ${attempt}/30)"
    attempt=$(( attempt + 1 ))
    sleep 5
done
if [ "$attempt" -gt 30 ]; then
    echo "ClickHouse never answered at ${CH_HOST}" >&2
    exit 1
fi

check_catalog() {
    problems=$(client --param_database=hailpath --param_allow_missing="$1" < /catalog-check.sql) || return 1
    if [ -n "$problems" ]; then
        printf '%s\n' "$problems" >&2
        return 1
    fi
}

if ! check_catalog 1; then
    echo "ClickHouse catalog differs from the current DDL. Review the retained-volume upgrade." >&2
    exit 1
fi

for file in /ddl/*.sql; do
    echo "applying $(basename "$file") ..."
    client --multiquery < "$file"
done
check_catalog 0

echo
echo "tables now on the server:"
client --query "SELECT database, name, engine FROM system.tables WHERE database = 'hailpath' ORDER BY name FORMAT PrettyCompact"
