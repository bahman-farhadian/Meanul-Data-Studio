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
