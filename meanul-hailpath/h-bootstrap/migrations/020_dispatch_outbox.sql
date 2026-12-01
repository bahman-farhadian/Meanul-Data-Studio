CREATE TABLE IF NOT EXISTS dispatch_outbox (
    outbox_id    bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    trip_id      bigint NOT NULL REFERENCES trips(trip_id),
    topic        text NOT NULL CHECK (topic IN ('trip_lifecycle', 'dispatch_offers')),
    event_id     uuid NOT NULL UNIQUE DEFAULT gen_random_uuid(),
    payload      jsonb NOT NULL,
    cache_state  jsonb,
    created_at   timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS dispatch_outbox_trip_idx ON dispatch_outbox (trip_id);
