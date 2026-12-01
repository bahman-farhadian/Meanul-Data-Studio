-- Congestion-factor history. Postgres segment_traffic is current only.

CREATE TABLE IF NOT EXISTS hailpath.segment_traffic_history
(
    event_id           UUID,
    zone_id            UInt16,
    period             Enum8('night' = 1, 'morning' = 2, 'afternoon' = 3, 'evening' = 4),
    congestion_factor  Float64,
    speed_samples      UInt32,
    segments_updated   UInt32,
    computed_at        DateTime64(3, 'UTC'),
    event_date         Date MATERIALIZED toDate(computed_at)
)
ENGINE = ReplacingMergeTree
PARTITION BY event_date
ORDER BY (zone_id, computed_at, event_id)
TTL event_date + INTERVAL 30 DAY;
