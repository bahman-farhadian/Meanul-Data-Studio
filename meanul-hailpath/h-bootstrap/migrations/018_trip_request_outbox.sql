CREATE TABLE IF NOT EXISTS trip_request_outbox (
    trip_id     bigint PRIMARY KEY REFERENCES trips(trip_id),
    event_id    uuid NOT NULL UNIQUE DEFAULT gen_random_uuid(),
    payload     jsonb NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now()
);

-- Existing requested trips may have been committed before Kafka delivery.
INSERT INTO trip_request_outbox (trip_id, payload)
SELECT trip_id, jsonb_build_object(
    'trip_id', trip_id,
    'rider_id', rider_id,
    'pickup_lat', ST_Y(pickup_point),
    'pickup_lon', ST_X(pickup_point),
    'dropoff_lat', ST_Y(dropoff_point),
    'dropoff_lon', ST_X(dropoff_point),
    'pickup_zone_id', pickup_zone_id,
    'dropoff_zone_id', dropoff_zone_id,
    'passenger_count', passenger_count,
    'requested_vehicle_type', requested_vehicle_type,
    'requested_at', floor(extract(epoch FROM requested_at) * 1000)::bigint
)
FROM trips
WHERE status = 'requested'
  AND pickup_zone_id IS NOT NULL AND dropoff_zone_id IS NOT NULL
ON CONFLICT (trip_id) DO NOTHING;
