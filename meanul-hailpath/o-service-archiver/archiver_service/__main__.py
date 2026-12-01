"""Prunes trips out of PostgreSQL once they are safely archived elsewhere.

The OLTP/OLAP split this whole project is built on cuts both ways: once a
trip is over, the record of it belongs in the analytical warehouse, not
the live database. trip_events (e-infra-clickhouse) already gets that
continuously - clickhouse-sink consumes the same trip_lifecycle events
every trip publishes as it happens, so nothing here triggers or waits on
an archival step. This is the other half of the split that was missing:
without it, trips grows for as long as the stack runs live, no different
from why driver_positions/driver_location needed their own retention cut.

Retention is measured from ended_at, not requested_at: a trip is not
safe to prune until it is actually over. Only completed/cancelled_by_.../
no_driver_found trips ever set ended_at (l-service-dispatch's own
UPDATE), so ended_at IS NOT NULL already means "in a terminal state" -
no separate status check needed.

trip_events does not carry the trip's route geometry (route, a Postgres-
only geometry column) or a handful of other operational fields (the
pickup/dropoff points as geometry, requested_vehicle_type, attributes) -
deliberately: those matter while a trip is recent, not months later, and
carrying them into ClickHouse would just move the same storage cost
somewhere else rather than removing it. What is lost on prune is the
exact geometry and a few operational fields; what survives in trip_events
is everything the historical/analytical side (Grafana, the daily
rollups) actually reads.
"""

import sys
import time

from hailpath_common import config, postgres, redis_client
from hailpath_common.lifecycle import Shutdown, wait_for_bootstrap
from hailpath_common.logging import get_logger, setup_logging

log = get_logger(__name__)

# LIMIT, not a single unbounded DELETE: a stack that ran a long time before
# this service ever existed could have a large backlog, and one giant
# transaction would hold a lock and generate a WAL burst neither the
# WAL reader nor a live simulation should have to absorb in one go.
PRUNE_BATCH_SQL = """
    SELECT t.trip_id FROM trips t
     WHERE t.ended_at IS NOT NULL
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
     LIMIT %(batch_size)s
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


def _prune_batch(retention: str, batch_size: int) -> int:
    with postgres.write_connection() as conn:
        rows = postgres.fetch_all(conn, PRUNE_BATCH_SQL, {"retention": retention, "batch_size": batch_size})
        trip_ids = [row["trip_id"] for row in rows]
        if not trip_ids:
            return 0
        with conn.cursor() as cur:
            cur.execute(DELETE_RATINGS_SQL, {"trip_ids": trip_ids})
            cur.execute(DELETE_OFFERS_SQL, {"trip_ids": trip_ids})
            cur.execute(DELETE_TRIPS_SQL, {"trip_ids": trip_ids})
        conn.commit()
    return len(trip_ids)


def main() -> int:
    setup_logging("archiver-service")
    shutdown = Shutdown()

    tick_seconds = config.number("ARCHIVER_TICK_MINUTES", 15.0) * 60
    retention = f"{config.integer('ARCHIVER_RETENTION_HOURS', 24)} hours"
    batch_size = config.integer("ARCHIVER_BATCH_SIZE", 5000)
    # A ceiling on one tick's own work, not on total pruning - a real
    # backlog just takes more ticks, rather than one tick running forever
    # and starving the timer that is supposed to pace it.
    max_batches_per_tick = config.integer("ARCHIVER_MAX_BATCHES_PER_TICK", 20)

    wait_for_bootstrap(redis_client.primary(redis_client.DB_SYSTEM), shutdown)

    pruned_total = 0
    try:
        while not shutdown.requested:
            started = time.monotonic()
            pruned_this_tick = 0
            # for/else: the else runs only when the loop was NOT broken out
            # of, meaning every batch came back full and there is very
            # likely more waiting. That is the signal that matters at scale
            # - "pruned 100,000" reads the same whether the backlog is clear
            # or growing, and only this tells the two apart.
            hit_ceiling = False
            for _ in range(max_batches_per_tick):
                n = _prune_batch(retention, batch_size)
                pruned_this_tick += n
                if n < batch_size:
                    break
            else:
                hit_ceiling = True
            pruned_total += pruned_this_tick
            elapsed = time.monotonic() - started
            if pruned_this_tick:
                # seconds is on the line because trips is one unpartitioned
                # table: the archiver deletes by row, so prune cost rises
                # with volume rather than staying flat the way a partition
                # drop would. Step 12 measures exactly this, and it cannot
                # be read off a log line that does not carry it.
                log.info(
                    "trips pruned",
                    extra={"this_tick": pruned_this_tick, "total": pruned_total,
                           "seconds": round(elapsed, 2), "hit_ceiling": hit_ceiling,
                           "retention": retention},
                )
            if hit_ceiling:
                log.warning(
                    "prune ceiling reached - a backlog is building",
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
