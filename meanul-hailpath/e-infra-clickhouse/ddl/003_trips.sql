-- Trip lifecycle events. ReplacingMergeTree on event_id for sink replay.

CREATE TABLE IF NOT EXISTS hailpath.trip_events
(
    event_id                   UUID,
    trip_id                    UInt64,
    rider_id                   UInt32,
    driver_id                  Nullable(UInt32),
    -- 'arrived' is 10, appended after 'no_driver_found' rather than placed
    -- in its lifecycle position between en_route_pickup and in_progress.
    -- An Enum8's numbers are what is stored; inserting a symbol in the
    -- middle would renumber everything after it and silently reinterpret
    -- every row already written. The Postgres CHECK and the Avro enum
    -- append in the same order for the same reason.
    status                     Enum8(
                                   'requested' = 1, 'matched' = 2, 'accepted' = 3,
                                   'en_route_pickup' = 4, 'in_progress' = 5, 'completed' = 6,
                                   'cancelled_by_passenger' = 7, 'cancelled_by_driver' = 8,
                                   'no_driver_found' = 9, 'arrived' = 10
                               ),
    pickup_zone_id             UInt16,
    dropoff_zone_id            UInt16,

    passenger_count            UInt8,
    requested_vehicle_type     Enum8('economy' = 1, 'xl' = 2, 'premium' = 3),

    route_km                   Nullable(Float64),
    predicted_duration_s       Nullable(UInt32),
    actual_duration_s          Nullable(UInt32),
    duration_delta_s           Nullable(Int32),
    took_longer_than_predicted Nullable(UInt8),

    surge_multiplier           Nullable(Float64),
    hotspot_score              Nullable(Float64),
    is_hotspot_trip            Nullable(UInt8),

    -- Decimal64(2): rollups sum these in merge order; Float64 would drift.
    fare_estimate              Nullable(Decimal64(2)),
    fare_final                 Nullable(Decimal64(2)),
    driver_payout              Nullable(Decimal64(2)),
    payment_method             Nullable(Enum8('card' = 1, 'wallet' = 2, 'cash' = 3)),
    cancellation_reason        Nullable(Enum8(
                                   'rider_no_show' = 1, 'driver_too_far' = 2,
                                   'vehicle_issue' = 3, 'changed_mind' = 4,
                                   'found_alternative' = 5, 'wait_too_long' = 6
                               )),
    requested_at               Nullable(DateTime64(3, 'UTC')),
    matched_at                 Nullable(DateTime64(3, 'UTC')),
    accepted_at                Nullable(DateTime64(3, 'UTC')),
    arrived_at                 Nullable(DateTime64(3, 'UTC')),
    started_at                 Nullable(DateTime64(3, 'UTC')),
    ended_at                   Nullable(DateTime64(3, 'UTC')),

    event_time                 DateTime64(3, 'UTC'),
    event_date                 Date MATERIALIZED toDate(event_time)
)
ENGINE = ReplacingMergeTree(event_time)
PARTITION BY event_date
ORDER BY (event_id)
TTL event_date + INTERVAL 30 DAY;


-- One row per trip, last status. Grafana live-ops reads this instead of
-- folding hours of trip_events. Sink writes every lifecycle event.
CREATE TABLE IF NOT EXISTS hailpath.trip_last_status
(
    trip_id                UInt64,
    rider_id               UInt32,
    driver_id              Nullable(UInt32),
    status                 Enum8(
                               'requested' = 1, 'matched' = 2, 'accepted' = 3,
                               'en_route_pickup' = 4, 'in_progress' = 5, 'completed' = 6,
                               'cancelled_by_passenger' = 7, 'cancelled_by_driver' = 8,
                               'no_driver_found' = 9, 'arrived' = 10
                           ),
    pickup_zone_id         UInt16,
    dropoff_zone_id        UInt16,
    predicted_duration_s   Nullable(UInt32),
    fare_estimate          Nullable(Decimal64(2)),
    event_time             DateTime64(3, 'UTC')
)
ENGINE = ReplacingMergeTree(event_time)
ORDER BY trip_id
TTL toDate(event_time) + INTERVAL 2 DAY;

