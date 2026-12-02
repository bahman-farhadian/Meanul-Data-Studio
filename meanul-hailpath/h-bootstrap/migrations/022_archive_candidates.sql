CREATE INDEX IF NOT EXISTS trips_archive_candidates_idx
    ON trips (ended_at, trip_id) WHERE ended_at IS NOT NULL;
