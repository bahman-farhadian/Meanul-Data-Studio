"""The bootstrap run, from start to finish.

Order matters, and every step is safe to run again:

  0. create the application database and schema, if they are not there yet
  1. wait for PostgreSQL, Redis and ClickHouse to answer
  2. apply the SQL migrations that have not run yet
  3. confirm the routable street graph is in PostgreSQL (restored by
     the pgRouting-image one-shot between the schema and seed phases)
  4. create the city zones
  5. create the drivers and passengers
  6. give the road segments a starting congestion factor
  7. invent a week of history, routed for real, and store it in PostgreSQL
  8. load and verify the week one warehouse destination at a time
  9. set system:bootstrap:done in Redis, which releases the services

Step 9 is the last line for a reason: while that key is missing, every
service waits. If bootstrap fails halfway, the services keep waiting instead
of generating trips for drivers that do not exist.

Nothing here writes to Kafka. The services do that once they start, and the
seeded rows reach Redis on their own - Debezium reads them out of the
database journal and cache-updater applies them.
"""

import os
import sys
from pathlib import Path

from psycopg import sql

from hailpath_common import clickhouse, postgres, redis_client
from hailpath_common.lifecycle import BOOTSTRAP_DONE_KEY, wait_for
from hailpath_common.logging import get_logger, setup_logging

from bootstrap import checkpoint, database, demand_calibration, graph, history, migrate, people
from bootstrap import settings as settings_module
from bootstrap import warehouse, zones

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"

log = get_logger(__name__)


def _duplicate_trip_ids(trip_rows: list[dict]) -> list[int]:
    """Trip ids minted more than once in one generated week.

    Seed IDs use the UTC request date and a sequence. Check generation
    before the first write because the PostgreSQL keys reject duplicates.
    """
    seen: set[int] = set()
    duplicates: list[int] = []
    for row in trip_rows:
        trip_id = row["trip_id"]
        if trip_id in seen:
            duplicates.append(trip_id)
        seen.add(trip_id)
    return duplicates


def main() -> int:
    setup_logging("bootstrap")
    settings = settings_module.load()
    log.info("bootstrap starting")
    try:
        return _run(settings)
    finally:
        # One-shot: close the pool so the process does not sit 20s on
        # worker threads after the work is done.
        postgres.reset_pools()


def _run(settings: settings_module.Settings) -> int:
    # --- 0. the application database and schema -------------------------
    database.ensure_ready()

    # --- 1. wait for the infrastructure --------------------------------
    wait_for(postgres.ping, "PostgreSQL", attempts=60, delay_seconds=5)
    # The bootstrap marker is the one thing every service checks before it
    # starts - it lives in DB_SYSTEM, the same db every other service's own
    # wait_for_bootstrap() call now reads explicitly.
    redis = redis_client.client(redis_client.DB_SYSTEM)
    wait_for(lambda: redis.ping() is True, "Redis", attempts=60, delay_seconds=5)
    wait_for(clickhouse.ping, "ClickHouse", attempts=60, delay_seconds=5)

    with postgres.dedicated_connection() as conn:
        checkpoint.acquire(conn)
        # Existing seed data does not imply that the current schema is installed.
        migrate.apply_all(MIGRATIONS_DIR)
        if os.environ.get("BOOTSTRAP_PHASE") == "schema":
            log.info("schema phase done — graph-restore runs next")
            return 0
        return _seed(settings, redis, conn)


def _seed(settings, redis, conn) -> int:
    state = checkpoint.open_seed(conn, settings, legacy_marker=bool(redis.exists(BOOTSTRAP_DONE_KEY)))
    if state["ready_at"] is not None:
        if settings.force_reseed:
            _seed_reference_data(settings)
        redis.set(BOOTSTRAP_DONE_KEY, "1")
        log.info("bootstrap readiness restored", extra={"recorded_manifest": state["manifest"] is not None})
        return 0

    _seed_reference_data(settings)
    week = history.generate(settings, anchor_at=state["anchor_at"])
    duplicates = _duplicate_trip_ids(week.trip_rows)
    if duplicates:
        raise ValueError(f"generated seed contains {len(duplicates)} duplicate trip IDs: {duplicates[:5]}")
    _load_seed(conn, state, week)
    checkpoint.mark_ready(conn)
    redis.set(BOOTSTRAP_DONE_KEY, "1")
    log.info("bootstrap finished - the services may start generating")
    return 0


def _seed_reference_data(settings) -> None:
    graph.import_map(settings)
    zones.seed()
    people.seed(settings)
    demand_calibration.seed(settings.lion_dir)
    history.seed_segment_traffic()


def _load_seed(conn, state, week) -> None:
    oltp = {
        "trips": (week.trip_rows, history.store_trips),
        "dispatch_offers": (week.offer_rows, history.store_dispatch_offers),
        "trip_ratings": (week.trip_ratings, history.store_trip_ratings),
    }
    analytics = warehouse.destinations(week)
    manifest = {
        **{f"postgres.{table}": checkpoint.fingerprint(rows) for table, (rows, _) in oltp.items()},
        **{
            f"clickhouse.{table}": checkpoint.fingerprint(destination.rows)
            for table, destination in analytics.items()
        },
    }
    checkpoint.record_manifest(conn, state, manifest)
    verified = state["verified"]
    for table, (rows, load) in oltp.items():
        name = f"postgres.{table}"
        if name not in verified:
            load(rows)
        query = sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table))
        actual = conn.execute(query).fetchone()[0]
        if actual != len(rows):
            raise RuntimeError(f"{name}: expected {len(rows)} seed rows, found {actual}")
        checkpoint.record_verified(conn, name, actual)

    for table, destination in analytics.items():
        name = f"clickhouse.{table}"
        if name not in verified:
            destination.load(table)
        today = clickhouse.client().query("SELECT toDate(now('UTC'))").result_rows[0][0]
        actual = destination.reconcile(table, today)
        if table == "trip_events":
            warehouse.reconcile_trip_facts(destination, today)
        checkpoint.record_verified(conn, name, actual)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as err:  # noqa: BLE001 - the container must fail loudly
        get_logger(__name__).error("bootstrap failed", extra={"error": str(err)})
        raise
