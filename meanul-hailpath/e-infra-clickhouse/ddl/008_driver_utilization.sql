-- Keep the set of online samples so repeated inserts cannot inflate utilization.

CREATE TABLE IF NOT EXISTS hailpath.driver_utilization_hourly
(
    hour          DateTime('UTC'),
    driver_id     UInt32,
    status        Enum8('offline' = 1, 'idle' = 2, 'en_route_pickup' = 3, 'on_trip' = 4),
    tick_state    AggregateFunction(uniqExact, DateTime64(3, 'UTC'), UInt64)
)
ENGINE = AggregatingMergeTree
PARTITION BY toDate(hour)
ORDER BY (hour, driver_id, status)
TTL toDate(hour) + INTERVAL 7 DAY;

CREATE MATERIALIZED VIEW IF NOT EXISTS hailpath.driver_utilization_hourly_mv
TO hailpath.driver_utilization_hourly
AS
SELECT
    toStartOfHour(event_time) AS hour,
    driver_id,
    status,
    uniqExactState(event_time, trip_id) AS tick_state
FROM hailpath.driver_positions
WHERE status != 'offline'
GROUP BY hour, driver_id, status;
