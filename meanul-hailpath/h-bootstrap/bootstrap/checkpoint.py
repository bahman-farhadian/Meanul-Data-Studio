"""Persist the seed window and verified destinations in PostgreSQL."""

import hashlib
import json
from collections.abc import Callable
from dataclasses import asdict

from psycopg import sql
from psycopg.types.json import Jsonb

from hailpath_common import clickhouse, postgres
from hailpath_common.geo import sim_zoneinfo

from bootstrap import warehouse

LOCK_ID = 617941145778986879


def acquire(conn) -> None:
    """Serialize schema application and seed runs for this database."""
    if not conn.execute("SELECT pg_try_advisory_lock(%s)", (LOCK_ID,)).fetchone()[0]:
        raise RuntimeError("another bootstrap session is already running")


def warehouse_uuid() -> str:
    rows = clickhouse.client().query("""
        SELECT toString(uuid) FROM system.tables
        WHERE database = 'hailpath' AND name = 'trip_events'
    """).result_rows
    if len(rows) != 1 or rows[0][0] == "00000000-0000-0000-0000-000000000000":
        raise RuntimeError("bootstrap requires the ClickHouse catalog from make ch-ddl")
    return rows[0][0]


def open_seed(conn, settings, *, legacy_marker: bool) -> dict:
    """Read the recorded seed or freeze its clock before any destination writes."""
    current_warehouse = warehouse_uuid()
    seed_settings = asdict(settings)
    seed_settings.pop("force_reseed")
    seed_settings["simulation_timezone"] = str(sim_zoneinfo())
    state = postgres.fetch_one(conn, "SELECT * FROM bootstrap_seed WHERE singleton")
    if state is None:
        references_exist = conn.execute(
            "SELECT EXISTS (SELECT 1 FROM city_zones)"
        ).fetchone()[0]
        old_history = (
            conn.execute("SELECT EXISTS (SELECT 1 FROM trips)").fetchone()[0]
            or bool(clickhouse.client().command("SELECT count() FROM hailpath.trip_events"))
        )
        if legacy_marker and not references_exist:
            raise RuntimeError("bootstrap marker exists without the PostgreSQL reference data")
        if old_history and not legacy_marker:
            raise RuntimeError(
                "seed data predates bootstrap checkpoints and has no readiness marker; "
                "reconcile the retained volumes before resuming"
            )
        state = postgres.fetch_one(
            conn,
            """
            INSERT INTO bootstrap_seed (singleton, anchor_at, warehouse_uuid, settings, ready_at)
            VALUES (
                TRUE, date_trunc('hour', now(), 'UTC'), %s, %s,
                CASE WHEN %s THEN now() END
            )
            RETURNING *
            """,
            (current_warehouse, Jsonb(seed_settings), legacy_marker),
        )
    if str(state["warehouse_uuid"]) != current_warehouse:
        raise RuntimeError("the ClickHouse trip table no longer matches the recorded seed destination")
    if state["ready_at"] is None and state["settings"] != seed_settings:
        raise RuntimeError("bootstrap settings changed during an incomplete seed run")
    return state


def fingerprint(rows: list) -> dict:
    """Record both the generated row count and a digest of its ordered payload."""
    digest = hashlib.sha256()
    for row in rows:
        text = json.dumps(row, sort_keys=True, default=str, separators=(",", ":"), allow_nan=False)
        digest.update(text.encode())
        digest.update(b"\n")
    return {"rows": len(rows), "sha256": digest.hexdigest()}


def record_manifest(conn, state: dict, manifest: dict) -> None:
    previous = state["manifest"]
    if previous is None:
        conn.execute("UPDATE bootstrap_seed SET manifest = %s WHERE singleton", (Jsonb(manifest),))
    elif previous != manifest:
        raise RuntimeError("regenerated bootstrap rows differ from the recorded seed manifest")


def record_verified(conn, destination: str, rows: int) -> None:
    conn.execute(
        """
        UPDATE bootstrap_seed
        SET verified = verified || jsonb_build_object(%s::text, %s::bigint)
        WHERE singleton
        """,
        (destination, rows),
    )


def mark_ready(conn) -> None:
    updated = conn.execute(
        """
        UPDATE bootstrap_seed SET ready_at = now()
        WHERE singleton AND manifest IS NOT NULL AND verified ?& ARRAY(
            SELECT jsonb_object_keys(manifest)
        )
        """
    )
    if updated.rowcount != 1:
        raise RuntimeError("bootstrap destinations are missing verification checkpoints")


def load_destinations(
    conn, state: dict,
    oltp: dict[str, tuple[list[dict], Callable]],
    analytics: dict[str, warehouse.Destination],
) -> None:
    """Write unfinished destinations and reconcile all of them before readiness."""
    manifest = {
        **{f"postgres.{table}": fingerprint(rows) for table, (rows, _) in oltp.items()},
        **{
            f"clickhouse.{table}": fingerprint(destination.rows)
            for table, destination in analytics.items()
        },
    }
    record_manifest(conn, state, manifest)

    verified = state["verified"]
    for table, (rows, load) in oltp.items():
        name = f"postgres.{table}"
        if name not in verified:
            load(rows)
        query = sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table))
        actual = conn.execute(query).fetchone()[0]
        if actual != len(rows):
            raise RuntimeError(f"{name}: expected {len(rows)} seed rows, found {actual}")
        record_verified(conn, name, actual)

    for table, destination in analytics.items():
        name = f"clickhouse.{table}"
        if name not in verified:
            destination.load(table)
        today = clickhouse.client().query("SELECT toDate(now('UTC'))").result_rows[0][0]
        actual = destination.reconcile(table, today)
        if table == "trip_events":
            warehouse.reconcile_trip_facts(destination, today)
        record_verified(conn, name, actual)
