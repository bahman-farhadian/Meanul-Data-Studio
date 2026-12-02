# Sourced by apply-ddl.sh in explicit upgrade mode. Writers must be stopped.

archive_name() {
    printf 'hailpath._pre_replay_%s' "$1"
}

object_exists() {
    client --param_name="$1" --query "
        SELECT count() FROM system.tables WHERE database = 'hailpath' AND name = {name:String}
    "
}

record_step() {
    client --query "INSERT INTO hailpath._replay_upgrade_steps VALUES ('$1')"
}

step_done() {
    done_count=$(client --param_step="$1" --query '
        SELECT count() FROM hailpath._replay_upgrade_steps WHERE step = {step:String}
    ') || return 2
    [ "$done_count" -gt 0 ]
}

remove_view() {
    name=$1
    target=$2
    existing=$(client --param_name="$name" --query "
        SELECT concat(engine, ':', target_database, '.', target_table)
        FROM system.tables WHERE database = 'hailpath' AND name = {name:String}
    ")
    if [ -z "$existing" ]; then
        return
    fi
    if [ "$existing" != "MaterializedView:hailpath.$target" ]; then
        echo "Unexpected ClickHouse view definition for hailpath.$name ($existing)" >&2
        exit 1
    fi
    client --query "DROP VIEW hailpath.$name SYNC"
}

archive_table() {
    name=$1
    backup=$(object_exists "_pre_replay_$name")
    if [ "$backup" -eq 1 ]; then
        return
    fi
    live=$(object_exists "$name")
    if [ "$live" -eq 1 ]; then
        client --query "RENAME TABLE hailpath.$name TO $(archive_name "$name")"
    fi
}

archive_old_objects() {
    remove_view trip_stats_daily_mv trip_stats_daily
    remove_view trip_stats_hourly_mv trip_stats_hourly
    remove_view od_matrix_daily_mv od_matrix_daily
    remove_view trip_duration_percentiles_hourly_mv trip_duration_percentiles_hourly
    remove_view fulfilment_hourly_mv fulfilment_hourly
    remove_view dispatch_funnel_hourly_mv dispatch_funnel_hourly
    remove_view trip_facts_mv trip_facts
    remove_view driver_utilization_hourly_mv driver_utilization_hourly
    remove_view active_drivers_hourly_mv active_entities_hourly
    remove_view active_riders_hourly_mv active_entities_hourly
    remove_view driver_activity_hourly_mv driver_activity_hourly
    remove_view rider_activity_hourly_mv rider_activity_hourly

    for archived in driver_positions rider_positions hotspot_history segment_traffic_history \
        trip_facts dispatch_offers trip_stats_hourly trip_stats_daily od_matrix_daily \
        trip_duration_percentiles_hourly fulfilment_hourly dispatch_funnel_hourly \
        driver_utilization_hourly driver_activity_hourly rider_activity_hourly
    do
        archive_table "$archived"
    done
    record_step archived
}

copy_retained() {
    table=$1
    keys=$2
    days=$3
    source=$(archive_name "$table")
    backup=$(object_exists "_pre_replay_$table")
    if [ "$backup" -eq 0 ]; then
        return
    fi
    if step_done "$table"; then
        return
    else
        [ "$?" -eq 1 ] || exit 1
    fi
    as_of=$(client --query "SELECT toDate(now('UTC'))")
    filter="event_date + INTERVAL $days DAY > toDate('$as_of')"
    client --query "
        INSERT INTO hailpath.$table
        SELECT * FROM $source WHERE $filter
        SETTINGS asterisk_include_materialized_columns = 0, insert_deduplicate = 0
    "
    # Compare canonical keys in both directions. Count alone can miss an
    # absent key if the same table holds an unexpected replacement.
    for outside in "$source hailpath.$table" "hailpath.$table $source"; do
        left=${outside% *}
        right=${outside#* }
        differences=$(client --query "
            SELECT count() FROM (
                SELECT $keys FROM $left WHERE $filter
                EXCEPT DISTINCT
                SELECT $keys FROM $right WHERE $filter
            )
        ")
        if [ "$differences" -ne 0 ]; then
            echo "$table: $differences retained keys differ between $left and $right" >&2
            exit 1
        fi
    done
    record_step "$table"
}

upgrade_v2() {
    journal=$(object_exists _replay_upgrade_steps)
    if [ "$journal" -eq 0 ]; then
        if check_catalog 0; then
            echo "ClickHouse catalog already matches the current DDL."
            return
        else
            [ "$?" -eq 1 ] || exit 1
        fi
        anchor=$(object_exists trip_events)
        if [ "$anchor" -ne 1 ]; then
            echo "No retained trip_events table. Use make ch-ddl for a fresh volume." >&2
            exit 1
        fi
        client --query "
            CREATE TABLE hailpath._replay_upgrade_steps (step String)
            ENGINE = ReplacingMergeTree ORDER BY step
        "
    fi
    if step_done complete; then
        check_catalog 0
        return
    else
        [ "$?" -eq 1 ] || exit 1
    fi
    if step_done archived; then
        :
    else
        [ "$?" -eq 1 ] || exit 1
        archive_old_objects
    fi
    apply_current_ddl
    copy_retained driver_positions 'driver_id, event_time, trip_id' 2
    copy_retained rider_positions 'rider_id, event_time, trip_id' 2
    copy_retained hotspot_history 'zone_id, computed_at, event_id' 30
    copy_retained segment_traffic_history 'zone_id, computed_at, event_id' 30
    copy_retained trip_facts 'trip_id' 90
    copy_retained dispatch_offers 'event_id' 90
    check_catalog 0
    record_step complete
}
