-- One row per finished trip. Fulfilment_hourly rolls it up.

CREATE TABLE IF NOT EXISTS hailpath.trip_facts
(
    event_id                UUID,
    trip_id                 UInt64,
    rider_id                UInt32,
    driver_id               Nullable(UInt32),
    final_status            Enum8(
                                'completed' = 6, 'cancelled_by_passenger' = 7,
                                'cancelled_by_driver' = 8, 'no_driver_found' = 9
                            ),
    pickup_zone_id          UInt16,
    dropoff_zone_id         UInt16,
    passenger_count         UInt8,
    requested_vehicle_type  Enum8('economy' = 1, 'xl' = 2, 'premium' = 3),

    requested_at            Nullable(DateTime64(3, 'UTC')),
    matched_at              Nullable(DateTime64(3, 'UTC')),
    accepted_at             Nullable(DateTime64(3, 'UTC')),
    arrived_at              Nullable(DateTime64(3, 'UTC')),
    started_at              Nullable(DateTime64(3, 'UTC')),
    ended_at                Nullable(DateTime64(3, 'UTC')),

    -- Int32: a negative lag is a bug; UInt32 would wrap it.
    match_s                 Nullable(Int32),
    accept_s                Nullable(Int32),
    arrive_s                Nullable(Int32),
    wait_s                  Nullable(Int32),
    ride_s                  Nullable(Int32),
    total_s                 Nullable(Int32),
    cancelled_after_arrival UInt8,

    route_km                Nullable(Float64),
    predicted_duration_s    Nullable(UInt32),
    actual_duration_s       Nullable(UInt32),
    surge_multiplier        Nullable(Float64),
    fare_final              Nullable(Decimal64(2)),
    driver_payout           Nullable(Decimal64(2)),
    payment_method          Nullable(Enum8('card' = 1, 'wallet' = 2, 'cash' = 3)),
    cancellation_reason     Nullable(Enum8(
                                'rider_no_show' = 1, 'driver_too_far' = 2,
                                'vehicle_issue' = 3, 'changed_mind' = 4,
                                'found_alternative' = 5, 'wait_too_long' = 6
                            )),

    event_time              DateTime64(3, 'UTC'),
    event_date              Date MATERIALIZED toDate(event_time)
)
ENGINE = ReplacingMergeTree(event_time)
PARTITION BY event_date
ORDER BY trip_id
TTL event_date + INTERVAL 30 DAY;

CREATE MATERIALIZED VIEW IF NOT EXISTS hailpath.trip_facts_mv
TO hailpath.trip_facts
AS
SELECT
    event_id,
    trip_id,
    rider_id,
    driver_id,
    status                                          AS final_status,
    pickup_zone_id,
    dropoff_zone_id,
    passenger_count,
    requested_vehicle_type,
    requested_at,
    matched_at,
    accepted_at,
    arrived_at,
    started_at,
    ended_at,
    dateDiff('second', requested_at, matched_at)    AS match_s,
    dateDiff('second', matched_at,   accepted_at)   AS accept_s,
    dateDiff('second', accepted_at,  arrived_at)    AS arrive_s,
    dateDiff('second', arrived_at,   started_at)    AS wait_s,
    dateDiff('second', started_at,   ended_at)      AS ride_s,
    dateDiff('second', requested_at, ended_at)      AS total_s,
    if(status IN ('cancelled_by_passenger', 'cancelled_by_driver')
       AND arrived_at IS NOT NULL, 1, 0)            AS cancelled_after_arrival,
    route_km,
    predicted_duration_s,
    actual_duration_s,
    surge_multiplier,
    fare_final,
    driver_payout,
    payment_method,
    cancellation_reason,
    event_time
FROM hailpath.trip_events
WHERE status IN ('completed', 'cancelled_by_passenger', 'cancelled_by_driver', 'no_driver_found');


CREATE TABLE IF NOT EXISTS hailpath.fulfilment_hourly
(
    hour                    DateTime('UTC'),
    pickup_zone_id          UInt16,
    trips_ended             UInt32,
    completed               UInt32,
    cancelled_by_passenger  UInt32,
    cancelled_by_driver     UInt32,
    no_driver_found         UInt32,
    cancelled_after_arrival UInt32,
    match_s_sum             UInt64,
    matched_trips           UInt32,
    wait_s_sum              UInt64,
    waited_trips            UInt32
)
ENGINE = SummingMergeTree
PARTITION BY toYYYYMM(hour)
ORDER BY (hour, pickup_zone_id);

CREATE MATERIALIZED VIEW IF NOT EXISTS hailpath.fulfilment_hourly_mv
TO hailpath.fulfilment_hourly
AS
SELECT
    toStartOfHour(ifNull(requested_at, event_time))      AS hour,
    pickup_zone_id,
    count()                                              AS trips_ended,
    countIf(final_status = 'completed')                  AS completed,
    countIf(final_status = 'cancelled_by_passenger')     AS cancelled_by_passenger,
    countIf(final_status = 'cancelled_by_driver')        AS cancelled_by_driver,
    countIf(final_status = 'no_driver_found')            AS no_driver_found,
    sum(cancelled_after_arrival)                         AS cancelled_after_arrival,
    sum(ifNull(toUInt64(greatest(match_s, 0)), 0))       AS match_s_sum,
    countIf(match_s IS NOT NULL)                         AS matched_trips,
    sum(ifNull(toUInt64(greatest(wait_s, 0)), 0))        AS wait_s_sum,
    countIf(wait_s IS NOT NULL)                          AS waited_trips
FROM hailpath.trip_facts
GROUP BY hour, pickup_zone_id;
