-- Return one row per mismatch. Missing objects are allowed only before
-- applying the initial DDL to an empty or partially initialized volume.
WITH
    expected_tables AS (
        SELECT * FROM VALUES(
            'object String, expected_engine String, sort_key String, part_key String, ttl_source String, ttl_days UInt16',
            ('driver_last_known', 'ReplacingMergeTree', 'driver_id', '', '', 0),
            ('driver_positions', 'ReplacingMergeTree', 'driver_id,event_time,trip_id', 'event_date', 'event_date', 2),
            ('rider_positions', 'ReplacingMergeTree', 'rider_id,event_time,trip_id', 'event_date', 'event_date', 2),
            ('trip_events', 'ReplacingMergeTree', 'event_id', 'event_date', 'event_date', 30),
            ('trip_last_status', 'ReplacingMergeTree', 'trip_id', '', 'todate(event_time)', 2),
            ('hotspot_history', 'ReplacingMergeTree', 'zone_id,computed_at,event_id', 'event_date', 'event_date', 30),
            ('trip_stats_hourly', 'SummingMergeTree', 'hour,pickup_zone_id', 'toyyyymm(hour)', '', 0),
            ('trip_duration_percentiles_hourly', 'AggregatingMergeTree', 'hour,pickup_zone_id', 'toyyyymm(hour)', '', 0),
            ('active_entities_hourly', 'AggregatingMergeTree', 'hour', 'toyyyymm(hour)', '', 0),
            ('trip_stats_daily', 'SummingMergeTree', 'day,pickup_zone_id', 'toyyyymm(day)', '', 0),
            ('od_matrix_daily', 'SummingMergeTree', 'day,pickup_zone_id,dropoff_zone_id', 'toyyyymm(day)', '', 0),
            ('driver_utilization_hourly', 'AggregatingMergeTree', 'hour,driver_id,status', 'todate(hour)', 'todate(hour)', 7),
            ('segment_traffic_history', 'ReplacingMergeTree', 'zone_id,computed_at,event_id', 'event_date', 'event_date', 30),
            ('dispatch_offers', 'ReplacingMergeTree', 'event_id', 'toyyyymm(event_date)', 'event_date', 90),
            ('dispatch_funnel_hourly', 'SummingMergeTree', 'hour,pickup_zone_id', 'toyyyymm(hour)', '', 0),
            ('trip_facts', 'ReplacingMergeTree', 'trip_id', 'toyyyymm(event_date)', 'event_date', 90),
            ('fulfilment_hourly', 'SummingMergeTree', 'hour,pickup_zone_id', 'toyyyymm(hour)', '', 0)
        )
    ),
    expected_views AS (
        SELECT * FROM VALUES(
            'object String, source String, destination String, refreshable UInt8',
            ('active_drivers_hourly_mv', 'driver_positions', 'active_entities_hourly', 0),
            ('active_riders_hourly_mv', 'rider_positions', 'active_entities_hourly', 0),
            ('driver_utilization_hourly_mv', 'driver_positions', 'driver_utilization_hourly', 0),
            ('trip_facts_mv', 'trip_events', 'trip_facts', 0),
            ('trip_stats_hourly_mv', 'trip_facts', 'trip_stats_hourly', 1),
            ('trip_stats_daily_mv', 'trip_facts', 'trip_stats_daily', 1),
            ('od_matrix_daily_mv', 'trip_facts', 'od_matrix_daily', 1),
            ('trip_duration_percentiles_hourly_mv', 'trip_facts', 'trip_duration_percentiles_hourly', 1),
            ('fulfilment_hourly_mv', 'trip_facts', 'fulfilment_hourly', 1),
            ('dispatch_funnel_hourly_mv', 'dispatch_offers', 'dispatch_funnel_hourly', 1)
        )
    ),
    catalog AS (
        SELECT name, engine, target_table,
            lower(replaceRegexpAll(sorting_key, '[[:space:]`]', '')) AS actual_sort,
            lower(replaceRegexpAll(partition_key, '[[:space:]`]', '')) AS actual_partition,
            lower(replaceRegexpAll(engine_full, '[[:space:]`]', '')) AS engine_ddl,
            lower(replaceRegexpAll(create_table_query, '[[:space:]`]', '')) AS definition,
            lower(replaceRegexpAll(as_select, '[[:space:]`]', '')) AS view_select
        FROM system.tables
        WHERE database = {database:String}
    )
SELECT object, 'table engine, key or retention differs' AS problem
FROM expected_tables e LEFT JOIN catalog c ON e.object = c.name
WHERE if(c.name = '', {allow_missing:UInt8} = 0,
    c.engine != e.expected_engine
    OR c.actual_sort NOT IN (e.sort_key, concat('(', e.sort_key, ')'), concat('tuple(', e.sort_key, ')'))
    OR c.actual_partition != e.part_key
    OR if(e.ttl_days = 0, position(c.engine_ddl, 'ttl') > 0,
        position(c.engine_ddl, concat('ttl', e.ttl_source, '+tointervalday(', toString(e.ttl_days), ')')) = 0
        AND position(c.engine_ddl, concat('ttl', e.ttl_source, '+interval', toString(e.ttl_days), 'day')) = 0
    )
)
UNION ALL
SELECT object, 'materialized view differs' AS problem
FROM expected_views e LEFT JOIN catalog c ON e.object = c.name
WHERE if(c.name = '', {allow_missing:UInt8} = 0,
    c.engine != 'MaterializedView' OR c.target_table != e.destination
    OR (position(c.definition, 'refreshevery') > 0) != e.refreshable
    OR position(c.view_select, concat('from', lower({database:String}), '.', e.source)) = 0
    OR (e.refreshable = 1 AND (
        position(c.view_select, concat(e.source, 'final')) = 0
        OR position(c.definition, concat('appendto', lower({database:String}), '.')) > 0
    ))
)
UNION ALL
SELECT 'driver_utilization_hourly.tick_state' AS object, 'aggregate state type differs' AS problem
WHERE exists(SELECT 1 FROM catalog WHERE name = 'driver_utilization_hourly')
  AND NOT exists(
      SELECT 1 FROM system.columns
      WHERE database = {database:String} AND table = 'driver_utilization_hourly'
        AND name = 'tick_state'
        AND type = 'AggregateFunction(uniqExact, DateTime64(3, ''UTC''), UInt64)'
  )
UNION ALL
SELECT name AS object, 'retired GPS rollup remains' AS problem
FROM catalog
WHERE name IN ('driver_activity_hourly', 'rider_activity_hourly',
               'driver_activity_hourly_mv', 'rider_activity_hourly_mv')
ORDER BY object
FORMAT TSVRaw;
