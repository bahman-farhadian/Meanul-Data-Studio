-- Hourly completed-trip sums. Grafana history/marketplace read this.
-- SummingMergeTree: query with sum(), divide at query time.

CREATE TABLE IF NOT EXISTS hailpath.trip_stats_hourly
(
    hour             DateTime('UTC'),
    pickup_zone_id   UInt16,
    completed_trips  UInt32,
    -- Decimal64(2): SummingMergeTree merges in an order nobody controls;
    -- Float64 sums would not equal themselves after two merge histories.
    revenue          Decimal64(2),
    payout_total     Decimal64(2),
    surge_sum        Float64,
    route_km_total   Float64,
    overrun_trips    UInt32
)
ENGINE = SummingMergeTree
PARTITION BY toYYYYMM(hour)
ORDER BY (hour, pickup_zone_id);

CREATE MATERIALIZED VIEW IF NOT EXISTS hailpath.trip_stats_hourly_mv
TO hailpath.trip_stats_hourly
AS
SELECT
    toStartOfHour(event_time)                     AS hour,
    pickup_zone_id,
    count()                                       AS completed_trips,
    toDecimal64(sum(ifNull(fare_final, toDecimal64(0, 2))), 2)    AS revenue,
    toDecimal64(sum(ifNull(driver_payout, toDecimal64(0, 2))), 2) AS payout_total,
    sum(ifNull(surge_multiplier, 1))              AS surge_sum,
    sum(ifNull(route_km, 0))                      AS route_km_total,
    countIf(took_longer_than_predicted = 1)       AS overrun_trips
FROM hailpath.trip_events
WHERE status = 'completed'
GROUP BY hour, pickup_zone_id;
