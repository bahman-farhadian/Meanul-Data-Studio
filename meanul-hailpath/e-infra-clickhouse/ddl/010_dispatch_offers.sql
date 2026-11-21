-- Offer outcomes. ReplacingMergeTree on event_id. Divide funnel sums at
-- query time.

CREATE TABLE IF NOT EXISTS hailpath.dispatch_offers
(
    event_id             UUID,
    trip_id              UInt64,
    driver_id            UInt32,
    sequence             UInt8,
    status               Enum8(
                             'offered' = 1, 'accepted' = 2, 'declined' = 3,
                             'expired' = 4, 'cancelled' = 5
                         ),
    pickup_zone_id       UInt16,
    eta_seconds          Nullable(UInt32),
    distance_to_pickup_m Nullable(UInt32),
    surge_multiplier     Nullable(Float64),
    response_s           Nullable(UInt32),
    offered_at           DateTime64(3, 'UTC'),
    event_time           DateTime64(3, 'UTC'),
    event_date           Date MATERIALIZED toDate(offered_at)
)
ENGINE = ReplacingMergeTree(event_time)
PARTITION BY event_date
ORDER BY (event_id)
TTL event_date + INTERVAL 30 DAY;

CREATE TABLE IF NOT EXISTS hailpath.dispatch_funnel_hourly
(
    hour              DateTime('UTC'),
    pickup_zone_id    UInt16,
    offers_made       UInt32,
    offers_accepted   UInt32,
    offers_declined   UInt32,
    offers_expired    UInt32,
    offers_cancelled  UInt32,
    eta_seconds_sum   UInt64,
    eta_offers        UInt32,
    accepted_eta_sum  UInt64,
    response_s_sum    UInt64,
    responses         UInt32
)
ENGINE = SummingMergeTree
PARTITION BY toYYYYMM(hour)
ORDER BY (hour, pickup_zone_id);

CREATE MATERIALIZED VIEW IF NOT EXISTS hailpath.dispatch_funnel_hourly_mv
TO hailpath.dispatch_funnel_hourly
AS
SELECT
    toStartOfHour(offered_at)                          AS hour,
    pickup_zone_id,
    count()                                            AS offers_made,
    countIf(status = 'accepted')                       AS offers_accepted,
    countIf(status = 'declined')                       AS offers_declined,
    countIf(status = 'expired')                        AS offers_expired,
    countIf(status = 'cancelled')                      AS offers_cancelled,
    sum(ifNull(eta_seconds, 0))                        AS eta_seconds_sum,
    countIf(eta_seconds IS NOT NULL)                   AS eta_offers,
    sumIf(ifNull(eta_seconds, 0), status = 'accepted') AS accepted_eta_sum,
    sum(ifNull(response_s, 0))                         AS response_s_sum,
    countIf(response_s IS NOT NULL)                    AS responses
FROM hailpath.dispatch_offers
GROUP BY hour, pickup_zone_id;
