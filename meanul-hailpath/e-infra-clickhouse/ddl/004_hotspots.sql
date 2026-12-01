-- Zone demand history. Redis holds the current score; this is the series.

CREATE TABLE IF NOT EXISTS hailpath.hotspot_history
(
    event_id           UUID,
    zone_id            UInt16,
    period             Enum8('night' = 1, 'morning' = 2, 'afternoon' = 3, 'evening' = 4),
    demand_score       Float64,
    open_requests      UInt32,
    available_drivers  UInt32,
    surge_multiplier   Float64,
    computed_at        DateTime64(3, 'UTC'),
    event_date         Date MATERIALIZED toDate(computed_at)
)
ENGINE = ReplacingMergeTree
PARTITION BY event_date
ORDER BY (zone_id, computed_at, event_id)
TTL event_date + INTERVAL 30 DAY;
