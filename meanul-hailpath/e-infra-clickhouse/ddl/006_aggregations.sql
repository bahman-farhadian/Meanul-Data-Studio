-- Percentiles and distinct counts. AggregatingMergeTree: query with
-- quantileMerge / uniqMerge, never the raw state columns.

CREATE TABLE IF NOT EXISTS hailpath.trip_duration_percentiles_hourly
(
    hour           DateTime('UTC'),
    pickup_zone_id UInt16,
    p50_state      AggregateFunction(quantile(0.5), Nullable(UInt32)),
    p95_state      AggregateFunction(quantile(0.95), Nullable(UInt32))
)
ENGINE = AggregatingMergeTree
PARTITION BY toYYYYMM(hour)
ORDER BY (hour, pickup_zone_id);

CREATE MATERIALIZED VIEW IF NOT EXISTS hailpath.trip_duration_percentiles_hourly_mv
TO hailpath.trip_duration_percentiles_hourly
AS
SELECT
    toStartOfHour(event_time)          AS hour,
    pickup_zone_id,
    quantileState(0.5)(actual_duration_s)  AS p50_state,
    quantileState(0.95)(actual_duration_s) AS p95_state
FROM hailpath.trip_events
WHERE status = 'completed'
GROUP BY hour, pickup_zone_id;

CREATE TABLE IF NOT EXISTS hailpath.active_entities_hourly
(
    hour         DateTime('UTC'),
    driver_state AggregateFunction(uniq, UInt32),
    rider_state  AggregateFunction(uniq, UInt32)
)
ENGINE = AggregatingMergeTree
PARTITION BY toYYYYMM(hour)
ORDER BY hour;

CREATE MATERIALIZED VIEW IF NOT EXISTS hailpath.active_drivers_hourly_mv
TO hailpath.active_entities_hourly
AS
SELECT
    toStartOfHour(event_time) AS hour,
    uniqState(driver_id)      AS driver_state
FROM hailpath.driver_positions
GROUP BY hour;

CREATE MATERIALIZED VIEW IF NOT EXISTS hailpath.active_riders_hourly_mv
TO hailpath.active_entities_hourly
AS
SELECT
    toStartOfHour(event_time) AS hour,
    uniqState(rider_id)       AS rider_state
FROM hailpath.rider_positions
GROUP BY hour;
