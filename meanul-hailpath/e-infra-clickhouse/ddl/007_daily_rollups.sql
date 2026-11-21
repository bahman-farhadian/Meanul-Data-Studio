-- Daily grain for trend panels. trip_stats_daily sums the hourly table.
-- od_matrix_daily reads trip_events because dropoff_zone_id is not on
-- the hourly rollup.

CREATE TABLE IF NOT EXISTS hailpath.trip_stats_daily
(
    day              Date,
    pickup_zone_id   UInt16,
    completed_trips  UInt32,
    revenue          Decimal64(2),
    payout_total     Decimal64(2),
    surge_sum        Float64,
    route_km_total   Float64,
    overrun_trips    UInt32
)
ENGINE = SummingMergeTree
PARTITION BY toYYYYMM(day)
ORDER BY (day, pickup_zone_id);

CREATE MATERIALIZED VIEW IF NOT EXISTS hailpath.trip_stats_daily_mv
TO hailpath.trip_stats_daily
AS
SELECT
    toDate(hour)             AS day,
    pickup_zone_id,
    sum(completed_trips)     AS completed_trips,
    toDecimal64(sum(revenue), 2)      AS revenue,
    toDecimal64(sum(payout_total), 2) AS payout_total,
    sum(surge_sum)            AS surge_sum,
    sum(route_km_total)       AS route_km_total,
    sum(overrun_trips)        AS overrun_trips
FROM hailpath.trip_stats_hourly
GROUP BY day, pickup_zone_id;

CREATE TABLE IF NOT EXISTS hailpath.od_matrix_daily
(
    day               Date,
    pickup_zone_id    UInt16,
    dropoff_zone_id   UInt16,
    completed_trips   UInt32,
    revenue           Decimal64(2),
    route_km_total    Float64
)
ENGINE = SummingMergeTree
PARTITION BY toYYYYMM(day)
ORDER BY (day, pickup_zone_id, dropoff_zone_id);

CREATE MATERIALIZED VIEW IF NOT EXISTS hailpath.od_matrix_daily_mv
TO hailpath.od_matrix_daily
AS
SELECT
    toDate(event_time)          AS day,
    pickup_zone_id,
    dropoff_zone_id,
    count()                     AS completed_trips,
    toDecimal64(sum(ifNull(fare_final, toDecimal64(0, 2))), 2) AS revenue,
    sum(ifNull(route_km, 0))    AS route_km_total
FROM hailpath.trip_events
WHERE status = 'completed'
GROUP BY day, pickup_zone_id, dropoff_zone_id;
