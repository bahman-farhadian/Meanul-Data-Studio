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

if [ "$CH_PASSWORD" = "${CH_READER_PASSWORD:?}" ] ||
   [ "$CH_PASSWORD" = "${CH_WRITER_PASSWORD:?}" ] ||
   [ "$CH_READER_PASSWORD" = "$CH_WRITER_PASSWORD" ]; then
    echo "ClickHouse migration, writer and reader credentials must be distinct." >&2
    exit 1
fi

client() {
    client_as "$CH_USER" "$CH_PASSWORD" "$@"
}

client_as() {
    login=$1
    pass=$2
    shift 2
    clickhouse-client --host "$CH_HOST" --user "$login" --password "$pass" "$@"
}

verify_access() {
    reader=$(client_as hailpath_reader "${CH_READER_PASSWORD:?}" --format TSVRaw --multiquery --query "
        SELECT currentUser() FROM (SELECT count() FROM hailpath.trip_events);
        CHECK GRANT INSERT ON hailpath.trip_events;
        CHECK GRANT CREATE TABLE ON hailpath.*;
        CHECK GRANT ALTER TABLE ON hailpath.trip_events;
        CHECK GRANT DROP TABLE ON hailpath.trip_events;
    ")
    if [ "$reader" != "$(printf 'hailpath_reader\n0\n0\n0\n0')" ]; then
        echo "Unexpected ClickHouse reader privileges." >&2
        exit 1
    fi
    writer=$(client_as hailpath_writer "${CH_WRITER_PASSWORD:?}" --format TSVRaw --multiquery --query "
        CHECK GRANT INSERT ON hailpath.trip_events;
        CHECK GRANT INSERT ON hailpath.trip_stats_hourly;
        CHECK GRANT CREATE TABLE ON hailpath.*;
        CHECK GRANT ALTER TABLE ON hailpath.trip_events;
        CHECK GRANT DROP TABLE ON hailpath.trip_events;
    ")
    if [ "$writer" != "$(printf '1\n0\n0\n0\n0')" ]; then
        echo "Unexpected ClickHouse writer privileges." >&2
        exit 1
    fi
    migration=$(client --format TSVRaw --query "CHECK GRANT CREATE TABLE, DROP VIEW ON hailpath.*")
    if [ "$migration" != 1 ]; then
        echo "ClickHouse migration login lacks the required DDL privileges." >&2
        exit 1
    fi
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
    problems=$(client --param_database=hailpath --param_allow_missing="$1" < /catalog-check.sql) || return 2
    if [ -n "$problems" ]; then
        printf '%s\n' "$problems" >&2
        return 1
    fi
}

apply_current_ddl() {
    for file in /ddl/*.sql; do
        echo "applying $(basename "$file") ..."
        client --multiquery < "$file"
    done
}

require_complete_upgrade() {
    journal=$(client --query "
        SELECT count() FROM system.tables
        WHERE database = 'hailpath' AND name = '_replay_upgrade_steps'
    ")
    if [ "$journal" -eq 1 ]; then
        completed=$(client --query "
            SELECT count() FROM hailpath._replay_upgrade_steps WHERE step = 'complete'
        ")
        if [ "$completed" -eq 0 ]; then
            echo "Retained-volume migration is incomplete. Resume make ch-migrate." >&2
            exit 1
        fi
    fi
}

case "${1:-}" in
    --upgrade-v2)
        . /upgrade-v2.sh
        upgrade_v2
        ;;
    "")
        require_complete_upgrade
        if ! check_catalog 1; then
            echo "Incompatible ClickHouse catalog. Review the retained-volume upgrade." >&2
            exit 1
        fi
        apply_current_ddl
        check_catalog 0
        ;;
    --verify)
        require_complete_upgrade
        check_catalog 0
        verify_access
        ;;
    *)
        echo "Usage: apply-ddl.sh [--upgrade-v2 | --verify]" >&2
        exit 2
        ;;
esac

echo
echo "tables now on the server:"
client --query "SELECT database, name, engine FROM system.tables WHERE database = 'hailpath' ORDER BY name FORMAT PrettyCompact"
