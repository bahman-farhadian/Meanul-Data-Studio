"""Prune terminal PostgreSQL trips after verifying warehouse receipt."""

import sys
import time
from datetime import datetime

from hailpath_common import config, postgres, redis_client
from hailpath_common.lifecycle import Shutdown, wait_for_bootstrap
from hailpath_common.logging import get_logger, setup_logging
from archiver_service import receipts

log = get_logger(__name__)

# Eligibility is checked before warehouse reads and again under row locks.
ELIGIBLE = """
     t.ended_at IS NOT NULL
       AND t.status IN ('completed', 'cancelled_by_passenger',
                        'cancelled_by_driver', 'no_driver_found')
       AND t.ended_at < now() - %(retention)s::interval
       AND NOT EXISTS (
           SELECT 1 FROM trip_request_outbox pending WHERE pending.trip_id = t.trip_id
       )
       AND NOT EXISTS (
           SELECT 1 FROM dispatch_active active WHERE active.trip_id = t.trip_id
       )
       AND NOT EXISTS (
           SELECT 1 FROM dispatch_outbox pending WHERE pending.trip_id = t.trip_id
       )
"""
TRIP_RECEIPT_FIELDS = """
    SELECT t.trip_id, t.ended_at, (t.ended_at AT TIME ZONE 'UTC')::date AS ended_day,
           t.status, t.rider_id, t.driver_id, t.fare_final, t.driver_payout,
           coalesce(o.outcomes, '[]'::jsonb) AS offers,
           o.first_offer_day, o.last_offer_day
    FROM trips t
    LEFT JOIN LATERAL (
        SELECT jsonb_agg(jsonb_build_array(sequence, driver_id, status)
                         ORDER BY sequence) AS outcomes,
               min((offered_at AT TIME ZONE 'UTC')::date) AS first_offer_day,
               max((offered_at AT TIME ZONE 'UTC')::date) AS last_offer_day
        FROM dispatch_offers WHERE trip_id = t.trip_id
    ) o ON true
"""
PRUNE_BATCH_SQL = TRIP_RECEIPT_FIELDS + f"""
    WHERE {ELIGIBLE}
      AND (t.ended_at, t.trip_id) > (%(after_time)s::timestamptz, %(after_id)s)
    ORDER BY t.ended_at, t.trip_id
    LIMIT %(batch_size)s
"""
LOCK_TRIPS_SQL = """
    SELECT trip_id FROM trips
    WHERE trip_id = ANY(%(trip_ids)s)
    ORDER BY trip_id
    FOR UPDATE SKIP LOCKED
"""
RECHECK_SQL = TRIP_RECEIPT_FIELDS + f"""
    WHERE {ELIGIBLE} AND t.trip_id = ANY(%(trip_ids)s)
"""

# Both of these reference trips(trip_id) with no ON DELETE CASCADE, so a
# pruned trip's children go first or the trips delete fails its own foreign
# key. Deliberately not cascading: a cascade makes it possible to delete a
# trip's whole history by accident, and keeping the order explicit here is
# what makes the dependency visible to whoever adds the next child table.
# test_archiver_prunes_every_child_of_trips fails if one is forgotten.
DELETE_RATINGS_SQL = "DELETE FROM trip_ratings WHERE trip_id = ANY(%(trip_ids)s)"
DELETE_OFFERS_SQL = "DELETE FROM dispatch_offers WHERE trip_id = ANY(%(trip_ids)s)"
DELETE_TRIPS_SQL = "DELETE FROM trips WHERE trip_id = ANY(%(trip_ids)s)"


def _delete_confirmed(rows: list[dict], retention: str) -> int:
    if not rows:
        return 0
    expected = {row["trip_id"]: row for row in rows}
    with postgres.write_connection() as conn:
        locked = postgres.fetch_all(conn, LOCK_TRIPS_SQL, {"trip_ids": list(expected)})
        if not locked:
            return 0
        current = postgres.fetch_all(conn, RECHECK_SQL, {
            "trip_ids": [row["trip_id"] for row in locked], "retention": retention,
        })
        trip_ids = [row["trip_id"] for row in current if row == expected[row["trip_id"]]]
        if not trip_ids:
            return 0
        with conn.cursor() as cur:
            cur.execute(DELETE_RATINGS_SQL, {"trip_ids": trip_ids})
            cur.execute(DELETE_OFFERS_SQL, {"trip_ids": trip_ids})
            cur.execute(DELETE_TRIPS_SQL, {"trip_ids": trip_ids})
        conn.commit()
    return len(trip_ids)


def _prune_batch(
    retention: str, batch_size: int, after: tuple[datetime | str, int],
) -> tuple[int, int, int, tuple[datetime | str, int]]:
    with postgres.read_connection() as conn:
        rows = postgres.fetch_all(conn, PRUNE_BATCH_SQL, {
            "retention": retention, "batch_size": batch_size,
            "after_time": after[0], "after_id": after[1],
        })
    if not rows:
        return 0, 0, 0, after
    verified = receipts.confirmed(rows)
    pruned = _delete_confirmed(verified, retention)
    cursor = rows[-1]["ended_at"], rows[-1]["trip_id"]
    return pruned, len(rows), len(rows) - len(verified), cursor


def main() -> int:
    setup_logging("archiver-service")
    shutdown = Shutdown()

    tick_seconds = config.number("ARCHIVER_TICK_MINUTES", 15.0) * 60
    retention_hours = config.integer("ARCHIVER_RETENTION_HOURS", 24)
    retention = f"{retention_hours} hours"
    batch_size = config.integer("ARCHIVER_BATCH_SIZE", 5000)
    # A ceiling on one tick's own work, not on total pruning - a real
    # backlog just takes more ticks, rather than one tick running forever
    # and starving the timer that is supposed to pace it.
    max_batches_per_tick = config.integer("ARCHIVER_MAX_BATCHES_PER_TICK", 20)
    if min(tick_seconds, retention_hours, batch_size, max_batches_per_tick) <= 0:
        raise ValueError("archive tick interval, retention and batch limits must be positive")

    wait_for_bootstrap(redis_client.primary(redis_client.DB_SYSTEM), shutdown)

    pruned_total = 0
    first = ("-infinity", 0)
    cursor = first
    try:
        while not shutdown.requested:
            started = time.monotonic()
            pruned_this_tick = 0
            examined = waiting_for_receipt = 0
            # Keep the cursor between full passes so older missing receipts
            # cannot stop the scan from reaching later confirmed rows.
            hit_ceiling = False
            for _ in range(max_batches_per_tick):
                try:
                    pruned, inspected, pending, cursor = _prune_batch(retention, batch_size, cursor)
                except Exception:
                    log.exception("archive batch failed; retaining unverified trips")
                    break
                pruned_this_tick += pruned
                examined += inspected
                waiting_for_receipt += pending
                if inspected < batch_size:
                    cursor = first
                    break
            else:
                hit_ceiling = True
            pruned_total += pruned_this_tick
            elapsed = time.monotonic() - started
            if examined:
                log.info(
                    "archive scan",
                    extra={"this_tick": pruned_this_tick, "total": pruned_total,
                           "examined": examined, "waiting_for_receipt": waiting_for_receipt,
                           "seconds": round(elapsed, 2), "hit_ceiling": hit_ceiling,
                           "retention": retention},
                )
            if hit_ceiling:
                log.warning(
                    "archive scan ceiling reached",
                    extra={"this_tick": pruned_this_tick, "seconds": round(elapsed, 2),
                           "max_batches_per_tick": max_batches_per_tick,
                           "batch_size": batch_size},
                )
            if shutdown.wait(max(tick_seconds - elapsed, 0.0)):
                break
    finally:
        log.info("stopped", extra={"pruned_total": pruned_total})

    return 0


if __name__ == "__main__":
    sys.exit(main())
