CREATE TABLE IF NOT EXISTS dispatch_active (
    trip_id    bigint PRIMARY KEY REFERENCES trips(trip_id),
    driver_id  integer NOT NULL UNIQUE REFERENCES drivers(driver_id),
    snapshot   jsonb NOT NULL
);
