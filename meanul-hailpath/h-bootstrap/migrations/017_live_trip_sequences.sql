CREATE TABLE IF NOT EXISTS live_trip_sequences (
    utc_day   integer PRIMARY KEY,
    last_seq  integer NOT NULL CHECK (last_seq BETWEEN 5000000 AND 9999999)
);

-- Preserve existing IDs, including any from a custom profile that used
-- the upper half before it was reserved for live trips.
INSERT INTO live_trip_sequences (utc_day, last_seq)
SELECT (trip_id / 10000000)::integer, max(trip_id % 10000000)::integer
FROM trips
WHERE trip_id % 10000000 >= 5000000
GROUP BY trip_id / 10000000
ON CONFLICT (utc_day) DO UPDATE
SET last_seq = greatest(live_trip_sequences.last_seq, EXCLUDED.last_seq);
