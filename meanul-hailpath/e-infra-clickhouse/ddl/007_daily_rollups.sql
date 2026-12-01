-- Daily grain for trend panels. Both tables read canonical trip facts.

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
