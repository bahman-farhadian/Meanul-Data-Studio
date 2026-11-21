-- Online vs on-trip ticks from driver_positions. Divide at query time.

CREATE TABLE IF NOT EXISTS hailpath.driver_utilization_hourly
(
    hour          DateTime('UTC'),
    driver_id     UInt32,
    online_ticks  UInt32,
    busy_ticks    UInt32
)
ENGINE = SummingMergeTree
PARTITION BY toYYYYMM(hour)
ORDER BY (hour, driver_id);

CREATE MATERIALIZED VIEW IF NOT EXISTS hailpath.driver_utilization_hourly_mv
TO hailpath.driver_utilization_hourly
AS
SELECT
    toStartOfHour(event_time)         AS hour,
    driver_id,
    countIf(status != 'offline')      AS online_ticks,
    countIf(status = 'on_trip')       AS busy_ticks
FROM hailpath.driver_positions
GROUP BY hour, driver_id;
