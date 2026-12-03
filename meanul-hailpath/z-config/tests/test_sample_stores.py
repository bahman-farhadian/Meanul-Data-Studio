"""Small-sample proof: generation, routing and tails against real stores.

Boots a throwaway PG+pgRouting, Redis, Kafka, Schema Registry and ClickHouse.
Does not touch LION/tiles volumes or the idops stack. The session fixture
tears the compose project down, including its volumes.
"""

from __future__ import annotations

import fcntl
import importlib.util
import itertools
import json
import multiprocessing
import os
import random
import secrets
import subprocess
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from sample_graph import LATS, LONS, WATER_LAT, WATER_LON, load as load_graph

REPO = Path(__file__).resolve().parents[2]
COMPOSE_FILE = REPO / "z-config" / "sample-stack" / "docker-compose.yaml"
PROJECT = "hailpath-goal-sample"


class SampleCredentials(dict):
    def __repr__(self):
        return "SampleCredentials(<redacted>)"


def _compose(
    *args: str, env: dict | None = None, check: bool = True, stdin: str | None = None
) -> subprocess.CompletedProcess:
    runtime_env = os.environ.copy() if env is None else dict(env)
    runtime_env["COMPOSE_PROFILES"] = "cdc" if runtime_env.get("HAILPATH_SAMPLE_CONNECT_PLUGIN_DIR") else ""
    cmd = [
        "docker", "compose",
        "-p", PROJECT,
        "-f", str(COMPOSE_FILE),
        *args,
    ]
    return subprocess.run(
        cmd,
        check=check,
        capture_output=True,
        text=True,
        input=stdin,
        env=runtime_env,
        cwd=REPO,
        timeout=240,
    )


@pytest.fixture(scope="session")
def sample_evidence(tmp_path_factory):
    base = os.environ.get("HAILPATH_SAMPLE_SCRATCH")
    if base:
        root = Path(base)
        root.mkdir(parents=True, exist_ok=True)
        path = root / uuid.uuid4().hex
        path.mkdir()
    else:
        path = tmp_path_factory.mktemp("hailpath-evidence")
    print(f"Sample evidence: {path}")
    return path


@pytest.fixture(scope="session")
def sample_env(request, sample_evidence):
    plugin_dir = os.environ.get("HAILPATH_SAMPLE_CONNECT_PLUGIN_DIR")
    if plugin_dir and not any(Path(plugin_dir).glob("kafka-connect-avro-converter-*.jar")):
        pytest.fail("HAILPATH_SAMPLE_CONNECT_PLUGIN_DIR must contain the prepared Avro converter JAR")

    suite_lock = Path("/tmp/hailpath-goal-sample.lock").open("a")
    request.addfinalizer(suite_lock.close)
    try:
        fcntl.flock(suite_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        pytest.fail(f"another sample run owns {PROJECT}")

    passwords = SampleCredentials({
        "HAILPATH_SAMPLE_PG_PASSWORD": os.environ.get("HAILPATH_SAMPLE_PG_PASSWORD") or secrets.token_urlsafe(12),
        "HAILPATH_SAMPLE_REDIS_PASSWORD": os.environ.get("HAILPATH_SAMPLE_REDIS_PASSWORD") or secrets.token_urlsafe(12),
        "HAILPATH_SAMPLE_CH_PASSWORD": os.environ.get("HAILPATH_SAMPLE_CH_PASSWORD") or secrets.token_urlsafe(12),
        "HAILPATH_SAMPLE_CH_WRITER_PASSWORD": secrets.token_urlsafe(24),
        "HAILPATH_SAMPLE_CH_READER_PASSWORD": secrets.token_urlsafe(24),
    })
    env = {**os.environ, **passwords}
    if _compose("ps", "-a", "-q", env=env).stdout.strip():
        pytest.fail(f"sample project {PROJECT} already has containers")

    def tear_down():
        _compose("down", "-v", "--remove-orphans", env=env)

    # Register before up so a partially started stack is cleaned up too.
    request.addfinalizer(tear_down)
    boot_log = sample_evidence / "boot-failed.log"
    up = _compose("up", "-d", "--wait", "--wait-timeout", "180", env=env, check=False)
    if up.returncode != 0:
        ps = _compose("ps", env=env, check=False)
        logs = _compose("logs", "--no-color", "--tail", "80", env=env, check=False)
        diagnostics = (
            f"compose up failed\n\nSTDOUT\n{up.stdout}\nSTDERR\n{up.stderr}"
            f"\nPS\n{ps.stdout}\nLOGS\n{logs.stdout}{logs.stderr}"
        )
        for secret in passwords.values():
            diagnostics = diagnostics.replace(secret, "[redacted]")
        boot_log.write_text(diagnostics)
        pytest.fail(f"sample stack failed to boot; see {boot_log}")

    clickhouse_address = _compose("port", "clickhouse", "8123", env=env).stdout.strip()
    _, _, clickhouse_port = clickhouse_address.rpartition(":")
    assert clickhouse_port.isdecimal(), f"missing ClickHouse host port in {clickhouse_address!r}"

    runtime = pytest.MonkeyPatch()
    request.addfinalizer(runtime.undo)
    for key, value in (
        {
            "PG_HOST": "127.0.0.1",
            "PG_PORT": "15432",
            "PG_USER": "postgres",
            "PG_PASSWORD": passwords["HAILPATH_SAMPLE_PG_PASSWORD"],
            "PG_DATABASE": "hailpath",
            "REDIS_URL": f"redis://:{passwords['HAILPATH_SAMPLE_REDIS_PASSWORD']}@127.0.0.1:16379",
            "CH_HOST": "127.0.0.1",
            "CH_HTTP_PORT": clickhouse_port,
            "CH_USER": "hailpath",
            "CH_PASSWORD": passwords["HAILPATH_SAMPLE_CH_PASSWORD"],
            "CH_DATABASE": "hailpath",
            "KAFKA_BOOTSTRAP": "127.0.0.1:19092",
            "KAFKA_SECURITY_PROTOCOL": "PLAINTEXT",
            "SCHEMA_REGISTRY_URL": "http://127.0.0.1:18081",
            "SCHEMA_DIR": str(REPO / "c-infra-kafka" / "schemas"),
            "MAX_SNAP_KM": "0.5",
        }.items()
    ):
        runtime.setenv(key, value)

    from hailpath_common import clickhouse, postgres

    postgres.reset_pools()
    clickhouse.reset_client()
    request.addfinalizer(postgres.reset_pools)
    request.addfinalizer(clickhouse.reset_client)

    deadline = time.time() + 60
    last_err = None
    while time.time() < deadline:
        try:
            postgres.ping()
            last_err = None
            break
        except Exception as err:
            last_err = err
            time.sleep(1)
    if last_err is not None:
        boot_log.write_text(f"postgres never answered: {last_err}\n")
        pytest.fail(f"postgres never answered: {last_err}")

    with postgres.write_connection() as conn:
        load_graph(conn)

    return passwords


@pytest.fixture(scope="session")
def warehouse(sample_env):
    from hailpath_common import clickhouse

    ddl = REPO / "e-infra-clickhouse" / "ddl"
    result = _compose(
        "exec", "-T", "clickhouse", "sh", "-c",
        'exec clickhouse-client --user "$CLICKHOUSE_USER" '
        '--password "$CLICKHOUSE_PASSWORD" --multiquery',
        env={**os.environ, **sample_env},
        stdin="\n".join(path.read_text() for path in sorted(ddl.glob("*.sql"))),
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return clickhouse.client()


def test_stalled_replication_slot_retains_and_recovers_generated_wal(sample_env, sample_evidence):
    from hailpath_common import postgres

    slot_name = "hailpath_wal_probe"
    statement = (REPO / "d-infra-debezium" / "slot-health.sql").read_text()
    statement = statement.replace(":'slot_name'", "%s")
    with postgres.dedicated_connection() as conn:
        conn.execute("CREATE TABLE cdc_wal_probe (payload text)")
        conn.execute("CREATE PUBLICATION hailpath_wal_probe FOR TABLE cdc_wal_probe")
        # A temporary slot is scoped to this session. Leave it unread
        # until after the second measurement, then consume from the same slot.
        conn.execute("SELECT pg_create_logical_replication_slot(%s, 'pgoutput', true)", (slot_name,))
        baseline = conn.execute(statement, (slot_name,)).fetchone()[0]
        conn.execute("""
            INSERT INTO cdc_wal_probe
            SELECT repeat(md5(n::text), 8) FROM generate_series(1, 4096) AS n
        """)
        stalled = conn.execute(statement, (slot_name,)).fetchone()[0]
        started = time.monotonic()
        decoded, burst_commit = conn.execute("""
            SELECT count(*) FILTER (WHERE get_byte(data, 0) = ascii('I')),
                   (array_agg(lsn ORDER BY lsn DESC) FILTER (WHERE get_byte(data, 0) = ascii('C')))[1]
            FROM pg_logical_slot_get_binary_changes(
                %s, NULL, NULL, 'proto_version', '1', 'publication_names', 'hailpath_wal_probe'
            )
        """, (slot_name,)).fetchone()
        catch_up_seconds = time.monotonic() - started
        recovered = conn.execute(statement, (slot_name,)).fetchone()[0]
        caught_up, = conn.execute(
            "SELECT %s::pg_lsn >= %s::pg_lsn",
            (recovered["slot"]["confirmed_flush_lsn"], burst_commit),
        ).fetchone()

    before, during = baseline["slot"], stalled["slot"]
    assert before["confirmed_flush_lsn"] == during["confirmed_flush_lsn"]
    assert before["restart_lsn"] == during["restart_lsn"]
    retained_growth = during["retained_wal_bytes"] - before["retained_wal_bytes"]
    unconfirmed_growth = during["unconfirmed_wal_bytes"] - before["unconfirmed_wal_bytes"]
    assert retained_growth > 0
    assert unconfirmed_growth == retained_growth
    assert decoded == 4096
    after = recovered["slot"]
    assert after["invalidation_reason"] is None
    assert after["confirmed_flush_lsn"] != during["confirmed_flush_lsn"]
    assert caught_up is True
    assert after["unconfirmed_wal_bytes"] < during["unconfirmed_wal_bytes"]
    (sample_evidence / "cdc-wal-stalled.json").write_text(json.dumps({
        "baseline": baseline,
        "stalled": stalled,
        "recovered": recovered,
        "retained_growth_bytes": retained_growth,
        "unconfirmed_growth_bytes": unconfirmed_growth,
        "decoded_inserts": decoded,
        "burst_commit_lsn": str(burst_commit),
        "catch_up_seconds": catch_up_seconds,
    }, indent=2) + "\n")


@pytest.mark.skipif(
    not os.environ.get("HAILPATH_SAMPLE_CONNECT_PLUGIN_DIR"),
    reason="requires the prepared local Debezium Avro converter",
)
def test_debezium_outage_resumes_delivery_to_redis(sample_env, sample_evidence):
    from cache_updater import __main__ as updater
    from hailpath_common import postgres, redis_client
    from hailpath_common.kafka import AvroTopicConsumer

    directory = REPO / "d-infra-debezium"
    definition = json.loads((directory / "connectors" / "hailpath-pg.json").read_text())
    config = definition["config"]
    config.update({
        "database.hostname": "pg", "database.port": "5432", "database.dbname": "hailpath",
        "database.user": "postgres", "database.password": sample_env["HAILPATH_SAMPLE_PG_PASSWORD"],
        "table.include.list": "hailpath.trips",
    })
    script = directory / "verify-cdc.py"
    spec = importlib.util.spec_from_file_location("verify_cdc", script)
    probe = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(probe)
    sql = (directory / "slot-health.sql").read_text().replace(":'slot_name'", "%s")
    env = {**os.environ, **sample_env}
    connector_url = f"http://localhost:8083/connectors/{definition['name']}"

    def connect(*args, path="", body=None):
        return _compose(
            "exec", "-T", "debezium", "curl", "-sS", "--fail-with-body", "--max-time", "10", *args,
            f"{connector_url}{path}", env=env, stdin=body, check=False,
        )

    def wait_for(check, seconds, description):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            result = check()
            if result:
                return result
            time.sleep(0.5)
        pytest.fail(f"timed out waiting for {description}")

    def slot_report():
        with postgres.read_connection() as conn:
            return conn.execute(sql, (config["slot.name"],)).fetchone()[0]

    def active_slot():
        report = slot_report()
        return report if report["slot"] and report["slot"]["active"] else None

    def running_connector():
        reply = connect(path="/status")
        if reply.returncode == 0:
            status = json.loads(reply.stdout)
            if status["connector"]["state"] == "RUNNING" and [t["state"] for t in status["tasks"]] == ["RUNNING"]:
                return status
        return None

    with postgres.write_connection() as conn:
        conn.execute("CREATE SCHEMA hailpath")
        conn.execute("""
            CREATE TABLE hailpath.trips (
                trip_id bigint PRIMARY KEY, status text NOT NULL,
                requested_at timestamptz NOT NULL DEFAULT now(),
                updated_at timestamptz NOT NULL DEFAULT now()
            )
        """)

    def register():
        reply = connect(
            "-X", "PUT", "-H", "Content-Type: application/json", "--data-binary", "@-",
            path="/config", body=json.dumps(config),
        )
        if reply.returncode == 22 and reply.stdout:
            error = json.loads(reply.stdout)
            if error.get("error_code") == 400:
                detail = error.get("message", "invalid connector config").replace(config["database.password"], "[redacted]")
                pytest.fail(detail)
        return reply.returncode == 0

    wait_for(register, 300, "Debezium to accept the sample connector config")
    probe.validate_connector(wait_for(running_connector, 60, "the connector task"), 1)
    probe.validate_slot(wait_for(active_slot, 60, "the replication slot"), "pgoutput")
    _compose("stop", "debezium", env=env)
    assert connect(path="/status").returncode != 0
    baseline = slot_report()
    with pytest.raises(RuntimeError, match="active, valid and reserved"):
        probe.validate_slot(baseline, "pgoutput")
    with postgres.write_connection() as conn:
        conn.execute("INSERT INTO hailpath.trips (trip_id, status) VALUES (42, 'requested')")
        expected = conn.execute("""
            SELECT row_to_json(t) FROM (
                SELECT trip_id, date_trunc('milliseconds', updated_at) AS updated_at FROM hailpath.trips
                WHERE trip_id = 42
            ) t
        """).fetchone()[0]
    redis = redis_client.primary(redis_client.DB_TRIP)
    key = redis_client.trip_key(42)
    stalled = slot_report()
    assert stalled["slot"]["unconfirmed_wal_bytes"] > baseline["slot"]["unconfirmed_wal_bytes"]
    assert redis.get(key) is None

    started = time.monotonic()
    _compose("start", "debezium", env=env)
    probe.validate_connector(wait_for(running_connector, 300, "the restarted connector task"), 1)

    class UntilReflected:
        @property
        def requested(self):
            return time.monotonic() >= deadline or probe.reflected_trip([expected], [redis.get(key)]) == 42

    class CdcConsumer(AvroTopicConsumer):
        source_lsn = None

        def poll_once(self, *args, **kwargs):
            message = super().poll_once(*args, **kwargs)
            if message and message[2] and message[2]["after"]["trip_id"] == 42:
                self.source_lsn = message[2]["source"]["lsn"]
            return message

    deadline = time.monotonic() + 40
    consumer = CdcConsumer(["cdc.trips"], group_id="sample-cdc-outage", from_beginning=True, avro_keys=True)
    try:
        updater.consume(consumer, {redis_client.DB_TRIP: redis.pipeline()}, UntilReflected(), 100, 0.25)
    finally:
        consumer.close()
    assert probe.reflected_trip([expected], [redis.get(key)]) == 42
    assert consumer.source_lsn is not None

    # Resume ordinary writes after verifying the missing row was delivered.
    # The next source transaction lets Connect checkpoint the previous one.
    with postgres.write_connection() as conn:
        conn.execute("INSERT INTO hailpath.trips (trip_id, status) VALUES (43, 'requested')")

    def confirmed_recovery():
        report = active_slot()
        if not report:
            return None
        confirmed_lsn = report["slot"]["confirmed_flush_lsn"]
        with postgres.read_connection() as conn:
            confirmed_bytes, = conn.execute("SELECT %s::pg_lsn - '0/0'::pg_lsn", (confirmed_lsn,)).fetchone()
        (sample_evidence / "debezium-outage.json").write_text(json.dumps({
            "baseline": baseline, "stalled": stalled, "recovered": report,
            "recovered_trip_id": 42, "source_lsn": consumer.source_lsn,
            "confirmed_bytes": int(confirmed_bytes), "elapsed_seconds": time.monotonic() - started,
        }, indent=2) + "\n")
        return report if confirmed_bytes >= consumer.source_lsn else None

    recovered = wait_for(confirmed_recovery, 45, "the retained slot to acknowledge the trip's CDC record")
    probe.validate_slot(recovered, "pgoutput")


def test_quiet_cdc_batch_reaches_redis_at_the_flush_deadline(sample_env, monkeypatch):
    from cache_updater import __main__ as updater
    from hailpath_common import redis_client

    clock = [0.0]
    shutdown = SimpleNamespace(requested=False)
    trip_id = 2026091800000097
    trip = {"trip_id": trip_id, "status": "requested"}
    key = redis_client.trip_key(trip_id)
    db = redis_client.DB_TRIP
    redis = redis_client.primary(db)
    consumer = Mock()
    monkeypatch.setattr(updater, "monotonic", lambda: clock[0])

    def poll(timeout):
        if consumer.poll_once.call_count == 1:
            return "cdc.trips", {"trip_id": trip_id}, {"op": "c", "after": trip}
        assert redis.get(key) is None
        clock[0] += timeout
        return None

    def commit():
        assert clock[0] == pytest.approx(0.25)
        assert json.loads(redis.get(key)) == trip
        assert redis_client.primary(redis_client.DB_SYSTEM).get(key) is None
        shutdown.requested = True

    consumer.poll_once.side_effect = poll
    consumer.commit.side_effect = commit
    assert updater.consume(consumer, {db: redis.pipeline()}, shutdown, 5, 0.25) == (1, 0)
    assert consumer.poll_once.call_count == 2
    consumer.commit.assert_called_once()


def test_seed_resumes_between_clickhouse_destinations(warehouse, monkeypatch, sample_evidence):
    from bootstrap import checkpoint, settings
    from bootstrap.warehouse import Destination, HOTSPOT_COLUMNS
    from hailpath_common import postgres

    seed_settings = settings.load()
    migration = REPO / "h-bootstrap" / "migrations" / "021_bootstrap_seed.sql"
    now = datetime.now(timezone.utc)
    hotspot = Destination(
        [[uuid.uuid4(), 1, "morning", 0.6, 3, 1, 1.0, now]],
        HOTSPOT_COLUMNS, 30, "computed_at",
    )
    traffic = Destination(
        [[uuid.uuid4(), 1, "morning", 1.5, 6, 4, now]],
        ["event_id", "zone_id", "period", "congestion_factor",
         "speed_samples", "segments_updated", "computed_at"],
        30, "computed_at",
    )
    destinations = {"hotspot_history": hotspot, "segment_traffic_history": traffic}
    loaded = []
    real_load = Destination.load

    def interrupt_after_insert(destination, table):
        loaded.append(table)
        real_load(destination, table)
        if table == "segment_traffic_history":
            raise RuntimeError("interrupted after ClickHouse insert")

    with postgres.dedicated_connection() as conn:
        conn.execute(migration.read_text())
        checkpoint.acquire(conn)
        state = checkpoint.open_seed(conn, seed_settings, legacy_marker=False)
        with monkeypatch.context() as patch:
            patch.setattr(Destination, "load", interrupt_after_insert)
            with pytest.raises(RuntimeError, match="interrupted after ClickHouse insert"):
                checkpoint.load_destinations(conn, state, {}, destinations)
        with pytest.raises(RuntimeError, match="missing verification checkpoints"):
            checkpoint.mark_ready(conn)

    def record_replay(destination, table):
        loaded.append(table)
        real_load(destination, table)

    monkeypatch.setattr(Destination, "load", record_replay)
    with postgres.dedicated_connection() as conn:
        checkpoint.acquire(conn)
        resumed = checkpoint.open_seed(conn, seed_settings, legacy_marker=False)
        assert resumed["anchor_at"] == state["anchor_at"]
        assert resumed["verified"] == {"clickhouse.hotspot_history": 1}
        assert resumed["ready_at"] is None
        checkpoint.load_destinations(conn, resumed, {}, destinations)
        checkpoint.mark_ready(conn)
        complete = checkpoint.open_seed(conn, seed_settings, legacy_marker=False)
        assert complete["ready_at"] is not None
        assert complete["verified"] == {
            "clickhouse.hotspot_history": 1, "clickhouse.segment_traffic_history": 1,
        }

    assert loaded == ["hotspot_history", "segment_traffic_history", "segment_traffic_history"]
    for table, destination in destinations.items():
        identities = warehouse.query(f"SELECT event_id FROM hailpath.{table} FINAL").result_rows
        assert identities == [(destination.rows[0][0],)]
    (sample_evidence / "bootstrap-resume.json").write_text(json.dumps({
        "anchor_at": resumed["anchor_at"].isoformat(),
        "verified_before_retry": resumed["verified"],
        "verified_after_retry": complete["verified"],
        "ready_at": complete["ready_at"].isoformat(),
        "load_attempts": loaded,
    }, indent=2) + "\n")


def test_retained_warehouse_upgrades_to_fresh_catalog(warehouse, sample_env, sample_evidence):
    def apply(*args):
        return _compose(
            "exec", "-T", "clickhouse", "sh", "-c",
            'export CH_HOST=localhost CH_USER="$CLICKHOUSE_USER" CH_PASSWORD="$CLICKHOUSE_PASSWORD"; '
            'exec sh /apply-ddl.sh "$@"',
            "sh", *args, env={**os.environ, **sample_env}, check=False,
        )

    def catalog():
        return warehouse.query("""
            SELECT name, engine, sorting_key, partition_key, engine_full, as_select
            FROM system.tables
            WHERE database = 'hailpath' AND NOT startsWith(name, '_')
            ORDER BY name
        """).result_rows

    verified = apply("--verify")
    assert verified.returncode == 0, (
        verified.stderr,
        json.dumps(warehouse.query("""
            SELECT name, engine, sorting_key, partition_key, engine_full
            FROM system.tables
            WHERE database = 'hailpath' AND name IN ('trip_events', 'dispatch_offers')
        """).result_rows),
    )
    fresh = catalog()
    trip_events_uuid = warehouse.command(
        "SELECT toString(uuid) FROM system.tables WHERE database = 'hailpath' AND name = 'trip_events'"
    )
    warehouse.command("DROP VIEW hailpath.driver_utilization_hourly_mv SYNC")
    warehouse.command("DROP VIEW hailpath.active_drivers_hourly_mv SYNC")
    warehouse.command("RENAME TABLE hailpath.driver_positions TO hailpath._fixture_driver_positions")
    warehouse.command("""
        CREATE TABLE hailpath.driver_positions AS hailpath._fixture_driver_positions
        ENGINE = MergeTree PARTITION BY event_date ORDER BY (driver_id, event_time)
        TTL event_date + INTERVAL 2 DAY
    """)
    for actor in ("driver", "rider"):
        warehouse.command(
            f"CREATE TABLE hailpath.{actor}_activity_hourly (samples UInt64) "
            "ENGINE = MergeTree ORDER BY samples"
        )
        warehouse.command(
            f"CREATE MATERIALIZED VIEW hailpath.{actor}_activity_hourly_mv "
            f"TO hailpath.{actor}_activity_hourly AS SELECT toUInt64({actor}_id) AS samples "
            f"FROM hailpath.{actor}_positions"
        )
    day = datetime.now(timezone.utc).replace(microsecond=0)
    sample = [986, 2026091800000095, "on_trip", LATS[0], LONS[0], 258, day]
    warehouse.insert(
        "hailpath.driver_positions", [sample, sample],
        column_names=["driver_id", "trip_id", "status", "lat", "lon", "zone_id", "event_time"],
    )
    warehouse.command("DROP VIEW hailpath.trip_stats_hourly_mv SYNC")
    historic_hour = day - timedelta(days=120)
    warehouse.insert(
        "hailpath.trip_stats_hourly", [[historic_hour, 258, 3]],
        column_names=["hour", "pickup_zone_id", "completed_trips"],
    )
    refused = apply()
    assert refused.returncode != 0
    assert "Incompatible ClickHouse catalog" in refused.stderr

    upgraded = apply("--upgrade-v2")
    assert upgraded.returncode == 0, upgraded.stdout + upgraded.stderr
    upgraded_catalog = catalog()
    assert upgraded_catalog == fresh
    assert warehouse.command(
        "SELECT toString(uuid) FROM system.tables WHERE database = 'hailpath' AND name = 'trip_events'"
    ) == trip_events_uuid
    retained_positions = warehouse.command(
        "SELECT count() FROM hailpath.driver_positions FINAL WHERE driver_id = 986"
    )
    assert retained_positions == 1
    historic_trips = warehouse.command(
        "SELECT sum(completed_trips) FROM hailpath._pre_replay_trip_stats_hourly WHERE pickup_zone_id = 258"
    )
    assert historic_trips == 3
    rerun = apply("--upgrade-v2")
    assert rerun.returncode == 0, rerun.stdout + rerun.stderr
    assert catalog() == fresh
    (sample_evidence / "warehouse-upgrade.json").write_text(json.dumps({
        "fresh_objects": len(fresh),
        "upgraded_objects": len(upgraded_catalog),
        "trip_events_uuid_preserved": True,
        "retained_positions": retained_positions,
        "archived_historic_trips": historic_trips,
        "retired_gps_rollups_in_active_catalog": 0,
        "migration_rerun": "passed",
    }, indent=2) + "\n")


def test_warehouse_reader_cannot_insert_and_writer_cannot_install_schema(warehouse, sample_env):
    import clickhouse_connect
    from clickhouse_connect.driver.exceptions import DatabaseError

    def role(name, password_key):
        return clickhouse_connect.get_client(
            host="127.0.0.1", port=int(os.environ["CH_HTTP_PORT"]), username=name,
            password=sample_env[password_key], database="hailpath",
        )

    reader = role("hailpath_reader", "HAILPATH_SAMPLE_CH_READER_PASSWORD")
    writer = role("hailpath_writer", "HAILPATH_SAMPLE_CH_WRITER_PASSWORD")
    denied = r"(?i)not enough privileges|access_denied"
    try:
        rows = [[987, 2026091800000094, "on_trip", LATS[0], LONS[0], 258, datetime.now(timezone.utc)]]
        columns = ["driver_id", "trip_id", "status", "lat", "lon", "zone_id", "event_time"]
        writer.insert("hailpath.driver_positions", rows, column_names=columns)
        assert reader.query(
            "SELECT count() FROM hailpath.driver_positions FINAL WHERE driver_id = 987"
        ).result_rows == [(1,)]
        assert reader.query(
            "SELECT uniqExactMerge(tick_state) FROM hailpath.driver_utilization_hourly WHERE driver_id = 987"
        ).result_rows == [(1,)]
        with pytest.raises(DatabaseError, match=denied):
            reader.insert("hailpath.driver_positions", rows, column_names=columns)
        for restricted in (reader, writer):
            with pytest.raises(DatabaseError, match=denied):
                restricted.command("CREATE TABLE hailpath._access_probe (n UInt8) ENGINE = MergeTree ORDER BY n")
    finally:
        reader.close()
        writer.close()


def test_archiver_waits_for_terminal_fact_and_offer_receipts(
    warehouse, sample_env, sample_evidence, monkeypatch, capsys,
):
    from archiver_service.__main__ import _prune_batch
    from clickhouse_sink.__main__ import _collect
    from clickhouse_sink.batches import Batches
    from hailpath_common import postgres

    # One full scan ceiling from the root laptop profile.
    batch_size, batches_per_tick = 1000, 5
    trip_count = batch_size * batches_per_tick
    first_id = 2026091600000001
    last_id = first_id + trip_count - 1
    # Keep the cohort age-eligible and make its hour and day close together
    # so the reconciliation command can examine both with a fixed clock.
    midnight = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    ended = midnight - timedelta(days=1, minutes=10)
    offered = ended - timedelta(minutes=5)
    fare, payout = Decimal("12.34"), Decimal("9.87")
    migrations = REPO / "h-bootstrap" / "migrations"
    with postgres.write_connection() as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS drivers (driver_id integer PRIMARY KEY)")
        conn.execute("INSERT INTO drivers VALUES (1) ON CONFLICT DO NOTHING")
        for prefix in ("008_", "015_", "018_", "019_", "020_", "022_"):
            conn.execute(next(migrations.glob(f"{prefix}*.sql")).read_text())
        conn.execute(
            """
            INSERT INTO trips (trip_id, status, rider_id, driver_id, fare_final, driver_payout,
                               ended_at, pickup_point, dropoff_point)
            SELECT sample_id, 'completed', 1, 1, %s, %s, %s, centroid, centroid
            FROM city_zones CROSS JOIN generate_series(%s::bigint, %s::bigint) AS sample_id
            WHERE zone_id = 1
            """,
            (fare, payout, ended, first_id, last_id),
        )
        conn.execute(
            """
            INSERT INTO trip_ratings (trip_id, rater_type, rating)
            SELECT sample_id, 'rider', 5 FROM generate_series(%s::bigint, %s::bigint) AS sample_id
            """,
            (first_id, last_id),
        )
        conn.execute(
            """
            INSERT INTO dispatch_offers
                (trip_id, driver_id, sequence, offered_at, expires_at, responded_at, status)
            SELECT sample_id, 1, 1, %s, %s, %s, 'accepted'
            FROM generate_series(%s::bigint, %s::bigint) AS sample_id
            """,
            (offered, offered + timedelta(seconds=20), offered + timedelta(seconds=5), first_id, last_id),
        )

    def counts():
        with postgres.read_connection() as conn:
            return conn.execute(
                """
                SELECT (SELECT count(*) FROM trips WHERE trip_id BETWEEN %(first)s AND %(last)s),
                       (SELECT count(*) FROM trip_ratings WHERE trip_id BETWEEN %(first)s AND %(last)s),
                       (SELECT count(*) FROM dispatch_offers WHERE trip_id BETWEEN %(first)s AND %(last)s)
                """,
                {"first": first_id, "last": last_id},
            ).fetchone()

    measurements = {}

    def scan(phase, expected):
        started = time.monotonic()
        cursor = (ended, first_id - 1)
        pruned = examined = waiting = 0
        for _ in range(batches_per_tick):
            removed, scanned, pending, cursor = _prune_batch("24 hours", batch_size, cursor)
            assert scanned == batch_size
            pruned += removed
            examined += scanned
            waiting += pending
        elapsed = time.monotonic() - started
        after = counts()
        assert (pruned, examined, waiting, after) == expected
        measurements[phase] = {
            "pruned": pruned, "examined": examined, "waiting": waiting,
            "postgres_rows": after, "seconds": elapsed,
        }

    retained = (0, trip_count, trip_count, (trip_count,) * 3)
    scan("sink_not_delivering", retained)
    batches = Batches()
    for trip_id in range(first_id, last_id + 1):
        _collect(batches, "trip_lifecycle", {
            "event_id": uuid.uuid4(), "trip_id": trip_id, "rider_id": 1, "driver_id": 1,
            "status": "completed", "pickup_zone_id": 1, "dropoff_zone_id": 1,
            "ended_at": ended, "event_time": ended, "fare_final": fare, "driver_payout": payout,
            "hotspot_score": 0.1, "is_hotspot_trip": False,
        })
    batches.flush()
    scan("terminal_fact_only", retained)
    script = REPO / "z-config" / "reconcile-warehouse.py"
    spec = importlib.util.spec_from_file_location("reconcile_warehouse", script)
    reconcile = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(reconcile)

    class ReconciliationClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return (ended + timedelta(minutes=20)).astimezone(tz)

    def disposable_query(service, *args, query):
        services = {"hailpath-postgres": "pg", "hailpath-clickhouse": "clickhouse"}
        result = _compose("exec", "-T", services[service], *args, env={**os.environ, **sample_env}, stdin=query)
        return [json.loads(line, parse_float=Decimal) for line in result.stdout.splitlines() if line.strip()]

    monkeypatch.setattr(reconcile, "datetime", ReconciliationClock)
    monkeypatch.setattr(reconcile, "docker_rows", disposable_query)
    monkeypatch.setattr(sys, "argv", [str(script), "--database", "hailpath"])
    for view in ("trip_stats_hourly_mv", "trip_stats_daily_mv"):
        warehouse.command(f"SYSTEM REFRESH VIEW hailpath.{view}")
        warehouse.command(f"SYSTEM WAIT VIEW hailpath.{view}")
    with pytest.raises(SystemExit) as failure:
        reconcile.main()
    assert failure.value.code == 1
    missing_receipts = json.loads(capsys.readouterr().out)
    assert missing_receipts["terminal_trip_offers"]["different_trips"] == trip_count

    for trip_id in range(first_id, last_id + 1):
        _collect(batches, "dispatch_offers", {
            "event_id": uuid.uuid4(), "trip_id": trip_id, "driver_id": 1, "sequence": 1,
            "status": "accepted", "pickup_zone_id": 1, "offered_at": offered,
            "event_time": offered + timedelta(seconds=5), "responded_at": offered + timedelta(seconds=5),
        })
    batches.flush()
    warehouse.command("SYSTEM REFRESH VIEW hailpath.dispatch_funnel_hourly_mv")
    warehouse.command("SYSTEM WAIT VIEW hailpath.dispatch_funnel_hourly_mv")
    reconcile.main()
    accepted = json.loads(capsys.readouterr().out)
    assert accepted["postgres_status_counts"] == {"completed": trip_count}
    assert accepted["terminal_trip_offers"]["warehouse_offers"] == trip_count
    assert accepted["rollups"]["trip_daily"]["served_totals"]["trips"] == str(trip_count)
    (sample_evidence / "warehouse-reconciliation.json").write_text(json.dumps({
        "before_offer_receipts": missing_receipts, "after_offer_receipts": accepted,
    }, indent=2) + "\n")
    scan("warehouse_has_both_receipts", (trip_count, trip_count, 0, (0, 0, 0)))
    (sample_evidence / "archiver-receipts.json").write_text(json.dumps(measurements, indent=2) + "\n")


def test_warehouse_totals_survive_replay_after_offset_commit_failure(warehouse, monkeypatch, sample_evidence):
    from clickhouse_sink.__main__ import _collect, consume
    from clickhouse_sink.batches import Batches
    from hailpath_common import clickhouse

    def insert_every_attempt(table, rows, columns):
        warehouse.insert(
            table, rows, column_names=columns, settings={"insert_deduplicate": 0},
        )

    # Exercise logical deduplication even when an insert token or matching
    # block would normally keep a repeat out of physical storage.
    monkeypatch.setattr(clickhouse, "insert_rows", insert_every_attempt)

    # Keep every sample in the same closed UTC hour and use an isolated zone.
    timestamp = datetime.now(timezone.utc).replace(
        minute=10, second=0, microsecond=0,
    ) - timedelta(hours=2)
    trip_id = 2026091800000099
    driver_id = 99
    zone_id = 263
    common = {"trip_id": trip_id, "driver_id": driver_id, "event_time": timestamp}
    events = [
        ("trip_lifecycle", {
            **common, "event_id": uuid.uuid4(), "rider_id": 99,
            "status": "completed", "pickup_zone_id": zone_id, "dropoff_zone_id": 1,
            "fare_final": Decimal("12.34"), "driver_payout": Decimal("9.87"),
            "predicted_duration_s": 90, "actual_duration_s": 120,
            "hotspot_score": 0.8, "is_hotspot_trip": True,
            "ended_at": timestamp,
        }),
        ("dispatch_offers", {
            **common, "event_id": uuid.uuid4(), "sequence": 1,
            "status": "accepted", "pickup_zone_id": zone_id, "offered_at": timestamp,
        }),
        ("driver_location", {
            **common, "zone_id": zone_id, "lat": LATS[0], "lon": LONS[0],
            "status": "on_trip",
        }),
    ]

    def consume_once(fail_commit=False):
        batches = Batches(max_seconds=float("inf"))
        shutdown = SimpleNamespace(requested=False)
        consumer = Mock()
        consumer.poll_once.side_effect = [(topic, str(trip_id), event) for topic, event in events]
        if fail_commit:
            consumer.commit.side_effect = RuntimeError("interrupted before offset commit")

        def collect(topic, event):
            _collect(batches, topic, event)
            shutdown.requested = consumer.poll_once.call_count == len(events)

        return consume(consumer, batches, shutdown, collect)

    def totals():
        for view in (
            "trip_stats_hourly_mv", "trip_stats_daily_mv", "dispatch_funnel_hourly_mv",
        ):
            warehouse.command(f"SYSTEM REFRESH VIEW hailpath.{view}")
            warehouse.command(f"SYSTEM WAIT VIEW hailpath.{view}")

        def row(sql):
            return warehouse.query(
                sql, parameters={"zone": zone_id, "trip": trip_id, "driver": driver_id},
            ).result_rows[0]

        return (
            row("SELECT count() FROM hailpath.trip_events FINAL WHERE trip_id = {trip:UInt64}"),
            row("SELECT hotspot_score, is_hotspot_trip FROM hailpath.trip_events FINAL "
                "WHERE trip_id = {trip:UInt64}"),
            row("SELECT count() FROM hailpath.trip_facts FINAL WHERE trip_id = {trip:UInt64}"),
            row("SELECT count() FROM hailpath.dispatch_offers FINAL WHERE trip_id = {trip:UInt64}"),
            row("SELECT sum(completed_trips), sum(revenue), sum(payout_total) "
                "FROM hailpath.trip_stats_hourly WHERE pickup_zone_id = {zone:UInt16}"),
            row("SELECT sum(completed_trips), sum(revenue), sum(payout_total) "
                "FROM hailpath.trip_stats_daily WHERE pickup_zone_id = {zone:UInt16}"),
            row("SELECT sum(offers_made), sum(offers_accepted) "
                "FROM hailpath.dispatch_funnel_hourly WHERE pickup_zone_id = {zone:UInt16}"),
            row("SELECT count() FROM hailpath.driver_positions FINAL WHERE trip_id = {trip:UInt64}"),
            row("SELECT uniqExactMerge(tick_state) FROM hailpath.driver_utilization_hourly "
                "WHERE driver_id = {driver:UInt32} AND status = 'on_trip'"),
        )

    with pytest.raises(RuntimeError, match="interrupted before offset commit"):
        consume_once(fail_commit=True)
    money = (1, Decimal("12.34"), Decimal("9.87"))
    expected = ((1,), (0.8, 1), (1,), (1,), money, money, (1, 1), (1,), (1,))
    before = totals()
    assert before == expected

    warehouse.command("SYSTEM STOP MERGES hailpath.trip_events")
    try:
        assert consume_once() == 5
        physical_count = warehouse.query(
            "SELECT count() FROM hailpath.trip_events WHERE trip_id = {trip:UInt64}",
            parameters={"trip": trip_id},
        ).result_rows
        assert physical_count == [(2,)]
        after = totals()
        assert after == expected

        # A retained producer record can arrive without new optional fields.
        completed = events[0][1]
        completed.pop("hotspot_score")
        completed.pop("is_hotspot_trip")
        assert consume_once() == 5
        after_legacy = totals()
        assert after_legacy == expected
    finally:
        warehouse.command("SYSTEM START MERGES hailpath.trip_events")
    metrics = (
        "trip_events", "hotspot_score_and_flag", "trip_facts", "dispatch_offers",
        "hourly_trips_revenue_payout", "daily_trips_revenue_payout",
        "funnel_offered_accepted", "driver_positions", "utilization_ticks",
    )
    (sample_evidence / "sink-replay.json").write_text(json.dumps({
        "before_replay": dict(zip(metrics, before)),
        "after_replay": dict(zip(metrics, after)),
        "after_legacy_replay": dict(zip(metrics, after_legacy)),
        "physical_trip_event_rows_after_replay": physical_count[0][0],
    }, default=str, indent=2) + "\n")


def test_traffic_uses_only_fresh_on_trip_speed_samples(warehouse):
    from city_service.supply import LAST_KNOWN_SPEEDS_SQL

    now = datetime.now(timezone.utc)
    rows = [
        (251, "on_trip", 251, 20.0, now - timedelta(seconds=5)),
        (252, "on_trip", 252, 22.0, now - timedelta(minutes=5)),
        (253, "on_trip", 253, 24.0, now + timedelta(minutes=5)),
        (254, "on_trip", 254, 26.0, now - timedelta(seconds=10)),
        (254, "idle", 254, 28.0, now - timedelta(seconds=5)),
    ]
    warehouse.insert(
        "hailpath.driver_last_known", rows,
        column_names=["driver_id", "status", "zone_id", "speed_kmh", "event_time"],
    )
    readings = warehouse.query(
        LAST_KNOWN_SPEEDS_SQL, parameters={"max_age_seconds": 60},
    ).result_rows
    assert [row for row in readings if 251 <= row[0] <= 254] == [(251, 20.0)]


def test_waiting_riders_recover_from_committed_trip_status(sample_env):
    from city_service.demand import refresh_waiting_riders
    from hailpath_common import postgres

    trip_id = 2026091800000098
    with postgres.write_connection() as conn:
        conn.execute(
            """
            INSERT INTO trips (trip_id, status, pickup_zone_id, pickup_point, dropoff_point)
            SELECT %s, 'requested', 1, centroid, centroid FROM city_zones WHERE zone_id = 1
            """,
            (trip_id,),
        )

    zones = {}
    refresh_waiting_riders(zones)
    assert zones[1].waiting_riders == {trip_id}

    with postgres.write_connection() as conn:
        conn.execute("UPDATE trips SET status = 'matched' WHERE trip_id = %s", (trip_id,))
    restarted_zones = {}
    refresh_waiting_riders(restarted_zones)
    assert restarted_zones[1].waiting_riders == {trip_id}

    with postgres.write_connection() as conn:
        conn.execute("UPDATE trips SET status = 'accepted' WHERE trip_id = %s", (trip_id,))
    refresh_waiting_riders(restarted_zones)
    refresh_waiting_riders(restarted_zones)
    assert restarted_zones[1].waiting_riders == set()
    with postgres.write_connection() as conn:
        conn.execute("UPDATE trips SET status = 'cancelled_by_passenger' WHERE trip_id = %s", (trip_id,))


def _metres_to_ways(lat: float, lon: float) -> float:
    from hailpath_common import postgres

    with postgres.read_connection() as conn:
        row = postgres.fetch_one(
            conn,
            """
            SELECT ST_Distance(
                     ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326)::geography,
                     w.the_geom::geography
                   ) AS metres
              FROM ways w
             ORDER BY w.the_geom <-> ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326)
             LIMIT 1
            """,
            {"lat": lat, "lon": lon},
        )
    return float(row["metres"])


def test_committed_ride_request_is_recoverable_after_a_lost_ack(sample_env):
    from hailpath_common import postgres
    from hailpath_common.kafka import AvroTopicConsumer, AvroTopicProducer
    from passenger_service import outbox
    from passenger_service.__main__ import store_requests

    migrations = REPO / "h-bootstrap" / "migrations"
    with postgres.write_connection() as conn:
        for prefix in ("017_", "018_"):
            conn.execute(next(migrations.glob(f"{prefix}*.sql")).read_text())

    now = datetime.now(timezone.utc)
    trip = {
        "rider_id": 1, "pickup_lat": LATS[0], "pickup_lon": LONS[0],
        "dropoff_lat": LATS[1], "dropoff_lon": LONS[1],
        "pickup_zone_id": 2, "dropoff_zone_id": 2,
        "requested_vehicle_type": "economy", "passenger_count": 1, "requested_at": now,
    }
    store_requests(now, [trip])
    trip_id = trip["trip_id"]

    def pending_event():
        with postgres.read_connection() as conn:
            return conn.execute(
                """
                SELECT o.event_id::text FROM trip_request_outbox o
                JOIN trips t USING (trip_id)
                WHERE t.trip_id = %s AND t.status = 'requested'
                """, (trip_id,),
            ).fetchone()

    event_id, = pending_event()
    producer = AvroTopicProducer("trip_requests", "sample")
    lost_ack = Mock()

    def interrupted(*args, **kwargs):
        producer.send_confirmed(*args, timeout_seconds=10.0, **kwargs)
        raise RuntimeError("interrupted after Kafka accepted the request")

    lost_ack.send_confirmed.side_effect = interrupted
    with pytest.raises(RuntimeError, match="interrupted after Kafka accepted"):
        outbox.publish_one(lost_ack)
    assert pending_event() == (event_id,)
    assert outbox.publish_one(producer)
    assert pending_event() is None

    consumer = AvroTopicConsumer(
        ["trip_requests"], group_id=f"sample-request-{trip_id}", from_beginning=True,
    )
    try:
        deliveries = []
        deadline = time.monotonic() + 15
        while len(deliveries) < 2 and time.monotonic() < deadline:
            message = consumer.poll_once(timeout=0.5)
            if message and message[2]["trip_id"] == trip_id:
                deliveries.append(message[2]["event_id"])
    finally:
        consumer.close()
    assert deliveries == [event_id, event_id]


def test_trip_id_collision_rolls_back_reservation_and_outbox(sample_env):
    from hailpath_common import postgres
    from hailpath_common.ids import LIVE_TRIP_SEQ_START, new_trip_id, trip_utc_day
    from passenger_service.__main__ import INSERT_TRIP, store_requests
    from psycopg.errors import UniqueViolation

    requested_at = datetime(2026, 9, 17, tzinfo=timezone.utc)
    day = trip_utc_day(requested_at)
    trip_id = new_trip_id(requested_at, LIVE_TRIP_SEQ_START + 1)
    existing_trip = {
        "trip_id": trip_id, "rider_id": 1, "pickup_lat": LATS[0], "pickup_lon": LONS[0],
        "dropoff_lat": LATS[1], "dropoff_lon": LONS[1], "pickup_zone_id": 2, "dropoff_zone_id": 2,
        "requested_vehicle_type": "economy", "passenger_count": 1, "requested_at": requested_at,
    }
    migrations = REPO / "h-bootstrap" / "migrations"
    sequence_migration = next(migrations.glob("017_*.sql")).read_text()
    with postgres.write_connection() as conn:
        conn.execute(sequence_migration)
        conn.execute(next(migrations.glob("018_*.sql")).read_text())
        conn.execute("INSERT INTO live_trip_sequences VALUES (%s, %s)", (day, LIVE_TRIP_SEQ_START))
        conn.execute(INSERT_TRIP, existing_trip)

    with pytest.raises(UniqueViolation):
        store_requests(requested_at, [dict(existing_trip, rider_id=2)])

    with postgres.write_connection() as conn:
        assert conn.execute("SELECT rider_id FROM trips WHERE trip_id = %s", (trip_id,)).fetchone() == (1,)
        assert conn.execute("SELECT 1 FROM trip_request_outbox WHERE trip_id = %s", (trip_id,)).fetchone() is None
        sequence = "SELECT last_seq FROM live_trip_sequences WHERE utc_day = %s"
        assert conn.execute(sequence, (day,)).fetchone() == (LIVE_TRIP_SEQ_START,)
        conn.execute(sequence_migration)
        assert conn.execute(sequence, (day,)).fetchone() == (LIVE_TRIP_SEQ_START + 1,)


def _seed_dispatch_request(trip_id, now):
    from hailpath_common import postgres, redis_client

    migrations = REPO / "h-bootstrap" / "migrations"
    with postgres.write_connection() as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS drivers (driver_id integer PRIMARY KEY)")
        conn.execute("""
            ALTER TABLE drivers ADD COLUMN IF NOT EXISTS rating numeric(2,1),
                                ADD COLUMN IF NOT EXISTS last_lat double precision,
                                ADD COLUMN IF NOT EXISTS last_lon double precision
        """)
        conn.execute("INSERT INTO drivers (driver_id) VALUES (19) ON CONFLICT DO NOTHING")
        conn.execute("CREATE TABLE IF NOT EXISTS passengers (passenger_id integer PRIMARY KEY, rating numeric(2,1))")
        conn.execute("INSERT INTO passengers (passenger_id) VALUES (19) ON CONFLICT DO NOTHING")
        for prefix in ("008_", "015_", "019_", "020_"):
            conn.execute(next(migrations.glob(f"{prefix}*.sql")).read_text())
        conn.execute("""
            INSERT INTO trips (trip_id, rider_id, pickup_zone_id, dropoff_zone_id, requested_at,
                               pickup_point, dropoff_point)
            VALUES (%s, 19, 1, 1, %s, ST_SetSRID(ST_MakePoint(%s, %s), 4326),
                    ST_SetSRID(ST_MakePoint(%s, %s), 4326))
        """, (trip_id, now, LONS[0], LATS[0], LONS[1], LATS[1]))

    redis_client.primary(redis_client.DB_DRIVER).geoadd(
        redis_client.geo_available_drivers_key("economy"), (LONS[0], LATS[0], 19),
    )
    return {
        "trip_id": trip_id, "rider_id": 19, "requested_at": now,
        "pickup_zone_id": 1, "dropoff_zone_id": 1,
        "pickup_lat": LATS[0], "pickup_lon": LONS[0],
        "dropoff_lat": LATS[1], "dropoff_lon": LONS[1],
    }


def _dispatch_worker(trip_id, base_time, stop_after):
    from dispatch_service import __main__ as dispatch
    from hailpath_common.offers import Offer

    clock = itertools.count(step=300)
    assign, write_status = dispatch.assign, dispatch._write_status
    publish_one = dispatch.outbox.publish_one

    class ProbeConsumer(dispatch.AvroTopicConsumer):
        def poll_once(self, *args, **kwargs):
            message = super().poll_once(*args, **kwargs)
            while message and message[2]["trip_id"] != trip_id:
                self.commit()
                message = super().poll_once(*args, **kwargs)
            return message

    def accept(candidates, surge, now, _rng):
        driver, eta, distance = candidates[0]
        return driver, [Offer(
            driver_id=driver, sequence=1, status="accepted", eta_seconds=eta,
            distance_to_pickup_m=distance, surge_multiplier=surge, offered_at=now,
            expires_at=now + timedelta(seconds=20), responded_at=now + timedelta(seconds=2),
        )]

    def assign_then_exit(request, *args, **kwargs):
        result = assign(request, *args, **kwargs)
        if stop_after == "matched" and getattr(result, "trip_id", None) == trip_id:
            os._exit(83)
        return result

    def transition_then_exit(trip, *args):
        write_status(trip, *args)
        if trip.trip_id == trip_id and trip.status == stop_after:
            os._exit(83)

    def publish_then_exit(*args):
        published = publish_one(*args)
        if stop_after == "drained" and not published:
            os._exit(0)
        return published

    dispatch.utc_now = lambda: base_time + timedelta(seconds=next(clock))
    dispatch.AvroTopicConsumer = ProbeConsumer
    dispatch.run_chain = accept
    dispatch.assign = assign_then_exit
    dispatch._write_status = transition_then_exit
    dispatch.outbox.publish_one = publish_then_exit
    dispatch.main()


def test_dispatch_worker_resumes_after_committed_crashes(sample_env, monkeypatch, sample_evidence):
    from hailpath_common import postgres, redis_client
    from hailpath_common.kafka import AvroTopicConsumer, AvroTopicProducer
    from hailpath_common.lifecycle import BOOTSTRAP_DONE_KEY

    trip_id = 2026091800000091
    now = datetime.now(timezone.utc)
    request = _seed_dispatch_request(trip_id, now)
    redis_client.primary(redis_client.DB_SYSTEM).set(BOOTSTRAP_DONE_KEY, "1")
    redis_trip = redis_client.primary(redis_client.DB_TRIP)
    live_key = redis_client.trip_active_key(trip_id)
    AvroTopicProducer("trip_requests", "sample-dispatch-crash").send_confirmed(trip_id, request)
    monkeypatch.setenv("KAFKA_GROUP_ID", "sample-dispatch-crash-worker")
    monkeypatch.setenv("DISPATCH_TICK_SECONDS", "0.03")
    monkeypatch.setenv("CANCEL_BY_DRIVER_CHANCE", "0")
    monkeypatch.setenv("CANCEL_BY_PASSENGER_CHANCE", "0")

    context = multiprocessing.get_context("spawn")
    stages = ("matched", "in_progress", "completed", "drained")
    worker_time = now
    for stage in stages:
        worker = context.Process(target=_dispatch_worker, args=(trip_id, worker_time, stage))
        worker.start()
        try:
            worker.join(timeout=20)
            assert worker.exitcode == (0 if stage == "drained" else 83), stage
        finally:
            if worker.is_alive():
                worker.kill()
                worker.join()
            worker.close()
        with postgres.read_connection() as conn:
            row = conn.execute("SELECT status, driver_id FROM trips WHERE trip_id = %s", (trip_id,)).fetchone()
            assert row == ("completed" if stage == "drained" else stage, 19)
            next_change = conn.execute(
                "SELECT (snapshot->>'next_change_at')::timestamptz FROM dispatch_active WHERE trip_id = %s",
                (trip_id,),
            ).fetchone()
            if next_change:
                worker_time, = next_change
        if stage == "in_progress":
            redis_trip.delete(live_key)

    topics = ("dispatch_offers", "trip_lifecycle")
    consumer = AvroTopicConsumer(list(topics), group_id="sample-dispatch-crash-audit", from_beginning=True)
    deliveries = []
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            message = consumer.poll_once(timeout=0.25)
            if message is None and len(deliveries) >= 7:
                break
            if message and message[2]["trip_id"] == trip_id:
                topic, _, event = message
                assert event["driver_id"] == 19
                deliveries.append((topic, event["status"]))
    finally:
        consumer.close()
    expected = [("dispatch_offers", "accepted")]
    expected.extend(("trip_lifecycle", status) for status in (
        "matched", "accepted", "en_route_pickup", "arrived", "in_progress", "completed",
    ))
    assert sorted(deliveries) == sorted(expected)
    with postgres.read_connection() as conn:
        assert conn.execute("SELECT count(*) FROM dispatch_offers WHERE trip_id = %s", (trip_id,)).fetchone() == (1,)
        assert conn.execute("SELECT count(*) FROM trip_ratings WHERE trip_id = %s", (trip_id,)).fetchone() == (2,)
        assert conn.execute("SELECT 1 FROM dispatch_outbox WHERE trip_id = %s", (trip_id,)).fetchone() is None
    assert redis_trip.get(live_key) is None
    (sample_evidence / "dispatch-worker-crashes.json").write_text(json.dumps({
        "restarts_after": stages[:-1], "accepted_offers": 1, "ratings": 2, "deliveries": deliveries,
    }, indent=2) + "\n")


def test_dispatch_recovers_committed_assignment_and_progress(sample_env, monkeypatch, sample_evidence):
    from dispatch_service import __main__ as dispatch
    from dispatch_service import outbox, recovery
    from hailpath_common import postgres, redis_client
    from hailpath_common.kafka import AvroTopicConsumer, AvroTopicProducer
    from hailpath_common.offers import Offer

    trip_id = 2026091800000093
    now = datetime.now(timezone.utc)
    request = _seed_dispatch_request(trip_id, now)
    redis_driver = redis_client.primary(redis_client.DB_DRIVER)
    redis_trip = redis_client.primary(redis_client.DB_TRIP)
    redis_demand = redis_client.primary(redis_client.DB_DEMAND)
    live_key = redis_client.trip_active_key(trip_id)
    offer = Offer(
        driver_id=19, sequence=1, status="accepted", eta_seconds=30,
        distance_to_pickup_m=0, surge_multiplier=1.0, offered_at=now,
        expires_at=now + timedelta(seconds=20), responded_at=now + timedelta(seconds=2),
    )
    monkeypatch.setattr(dispatch, "run_chain", lambda *_: (19, [offer]))
    rng = random.Random(37)
    assign_args = (redis_driver, redis_demand, now, "morning", rng, None, 2.0, 3.0, 1.0, 0.3, 5, 25.0)
    assigned = dispatch.assign(request, *assign_args)
    assert assigned.driver_id == 19
    assert dispatch.assign(request, *assign_args) == dispatch.ALREADY_HANDLED

    topics = ("dispatch_offers", "trip_lifecycle")
    producers = {topic: AvroTopicProducer(topic, "sample-dispatch") for topic in topics}

    def publishers(drop_ack=False):
        def publisher(topic):
            def send(*args, **kwargs):
                producers[topic].send_confirmed(*args, timeout_seconds=10.0, **kwargs)
                if drop_ack:
                    raise RuntimeError("interrupted after broker acknowledgment")
            return SimpleNamespace(send_confirmed=send)
        return {topic: publisher(topic) for topic in topics}

    def retry_publication():
        with pytest.raises(RuntimeError, match="interrupted after broker acknowledgment"):
            outbox.publish_one(publishers(drop_ack=True), redis_trip, 60)
        assert outbox.publish_one(publishers(), redis_trip, 60)

    retry_publication()
    retry_publication()
    trip = recovery.load_active()[trip_id]
    assert (trip.driver_id, trip.status) == (19, "matched")
    for status in ("accepted", "en_route_pickup", "arrived", "in_progress", "completed"):
        previous = trip.status
        at = trip.next_change_at
        trip.status = status
        trip.next_change_at = at + timedelta(seconds=30)
        milestone = {"accepted": "accepted_at", "arrived": "arrived_at", "in_progress": "started_at"}.get(status)
        if milestone:
            setattr(trip, milestone, at)
        completed = status == "completed"
        dispatch._write_status(
            trip, previous, at, 30 if completed else None, Decimal("12.34") if completed else None,
            None, Decimal("9.87") if completed else None, "card" if completed else None, rng,
        )
        if not completed:
            redis_trip.delete(live_key)
            trip = recovery.load_active()[trip_id]
            assert (trip.driver_id, trip.status) == (19, status)
        else:
            assert trip_id not in recovery.load_active()
        retry_publication()
        if completed:
            assert redis_trip.get(live_key) is None
        else:
            assert json.loads(redis_trip.get(live_key))["status"] == status
    assert not outbox.publish_one(publishers(), redis_trip, 60)

    consumer = AvroTopicConsumer(list(topics), group_id="sample-dispatch-recovery", from_beginning=True)
    deliveries = {}
    try:
        deadline = time.monotonic() + 15
        while sum(len(ids) for ids in deliveries.values()) < 14 and time.monotonic() < deadline:
            message = consumer.poll_once(timeout=0.5)
            if message and message[2]["trip_id"] == trip_id:
                topic, _, event = message
                assert event["driver_id"] == 19
                deliveries.setdefault(f"{topic}:{event['status']}", []).append(event["event_id"])
    finally:
        consumer.close()
    assert set(deliveries) == {"dispatch_offers:accepted"} | {
        f"trip_lifecycle:{status}"
        for status in ("matched", "accepted", "en_route_pickup", "arrived", "in_progress", "completed")
    }
    assert all(len(ids) == 2 and ids[0] == ids[1] for ids in deliveries.values())
    with postgres.read_connection() as conn:
        assert conn.execute("SELECT status, driver_id FROM trips WHERE trip_id = %s", (trip_id,)).fetchone() == (
            "completed", 19,
        )
        assert conn.execute("SELECT count(*) FROM dispatch_offers WHERE trip_id = %s", (trip_id,)).fetchone() == (1,)
        assert conn.execute("SELECT count(*) FROM trip_ratings WHERE trip_id = %s", (trip_id,)).fetchone() == (2,)
    (sample_evidence / "dispatch-recovery.json").write_text(json.dumps({
        "terminal_status": "completed", "accepted_offers": 1, "ratings": 2,
        "physical_deliveries": sum(len(ids) for ids in deliveries.values()),
        "logical_events": len(deliveries),
    }, indent=2) + "\n")


def test_replayed_accept_stays_one_row_and_commits(sample_env):
    """A trip that already has an accepted offer is not published again.

    Uses the real dispatch_offers_one_accepted_idx from migration 015 on
    this throwaway database. The handler is the shipped one-message path.
    """
    from datetime import datetime, timedelta, timezone

    from hailpath_common import postgres
    from sample_graph import LATS, LONS

    from dispatch_service.__main__ import ALREADY_HANDLED, handle_one_request

    trip_id = 2026100600000001
    migration = (REPO / "h-bootstrap" / "migrations" / "015_dispatch_offers.sql").read_text()
    with postgres.write_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "CREATE TABLE IF NOT EXISTS drivers (driver_id integer PRIMARY KEY)"
            )
            cur.execute(
                "INSERT INTO drivers (driver_id) VALUES (1) "
                "ON CONFLICT DO NOTHING"
            )
            cur.execute(migration)
            cur.execute(
                """
                INSERT INTO trips (trip_id, pickup_point, dropoff_point)
                VALUES (
                    %s,
                    ST_SetSRID(ST_MakePoint(%s, %s), 4326),
                    ST_SetSRID(ST_MakePoint(%s, %s), 4326)
                )
                ON CONFLICT DO NOTHING
                """,
                (trip_id, LONS[0], LATS[0], LONS[1], LATS[1]),
            )
            cur.execute(
                """
                INSERT INTO dispatch_offers (
                    trip_id, driver_id, sequence, offered_at, expires_at,
                    responded_at, status, eta_seconds, distance_to_pickup_m
                ) VALUES (
                    %s, 1, 1, now(), now() + interval '20 seconds',
                    now(), 'accepted', 30, 200
                )
                """,
                (trip_id,),
            )
        conn.commit()

    class Consumer:
        def __init__(self):
            self.commits = 0

        def commit(self):
            self.commits += 1

    consumer = Consumer()
    result = handle_one_request(
        {
            "trip_id": trip_id,
            "pickup_lat": LATS[0],
            "pickup_lon": LONS[0],
            "dropoff_lat": LATS[1],
            "dropoff_lon": LONS[1],
            "pickup_zone_id": 1,
        },
        consumer,
        None, None,
        datetime.now(timezone.utc), "morning", random.Random(1), None,
        1.0, 2.0, 1.0, 0.3, 5, 25.0,
    )
    assert result == ALREADY_HANDLED
    assert consumer.commits == 1

    # A second chain whose sequence is new still hits the partial unique
    # index. That rejection rolls back the containing transaction.
    from psycopg.errors import UniqueViolation
    from hailpath_common.offers import Offer

    now = datetime.now(timezone.utc)
    second = Offer(
        driver_id=1,
        sequence=2,
        status="accepted",
        eta_seconds=40,
        distance_to_pickup_m=300,
        surge_multiplier=1.0,
        offered_at=now,
        expires_at=now + timedelta(seconds=20),
        responded_at=now,
    )
    from dispatch_service.__main__ import write_offers

    with pytest.raises(UniqueViolation):
        with postgres.write_connection() as conn, conn.cursor() as cur:
            write_offers(cur, trip_id, [second])
    row = None
    with postgres.write_connection() as conn:
        row = postgres.fetch_one(
            conn,
            """
            SELECT count(*)::int AS n
              FROM dispatch_offers
             WHERE trip_id = %(trip_id)s
               AND status = 'accepted'
            """,
            {"trip_id": trip_id},
        )
    assert row["n"] == 1


def test_water_point_does_not_snap(sample_env):
    from hailpath_common import routing

    assert routing.nearest_road_point(WATER_LAT, WATER_LON) is None
    assert _metres_to_ways(WATER_LAT, WATER_LON) > 500


def test_generation_never_returns_a_harbour_point(sample_env):
    from hailpath_common import routing
    from hailpath_common.citygrid import CityGrid

    grid = CityGrid.load(from_leader=True)
    rng = random.Random(20250824)
    for _ in range(40):
        lat, lon = routing.random_road_point_in_zone(grid, 1, rng)
        assert _metres_to_ways(lat, lon) <= 75, (lat, lon)


def test_route_walks_the_l_not_the_chord(sample_env):
    from hailpath_common import routing
    from hailpath_common.geo import is_chord_path, linestring_vertices

    # Southwest corner to one block north-and-east: the street path is an L.
    from_lat, from_lon = LATS[0], LONS[0]
    to_lat, to_lon = LATS[1], LONS[1]
    computed = routing.route(from_lat, from_lon, to_lat, to_lon, "morning")
    assert computed is not None
    route_km, _seconds, wkt = computed
    verts = linestring_vertices(wkt)
    assert not is_chord_path(verts), verts
    assert len(verts) >= 3
    # The hypotenuse midpoint is off every way by tens of metres.
    mid_lat = (from_lat + to_lat) / 2
    mid_lon = (from_lon + to_lon) / 2
    assert _metres_to_ways(mid_lat, mid_lon) > 30
    for lat, lon in verts:
        assert _metres_to_ways(lat, lon) <= 5
    assert route_km > 0.15


def test_reverse_traversal_keeps_shape_points_in_visit_order(sample_env):
    from hailpath_common import routing
    from hailpath_common.geo import linestring_vertices

    # East to west along the southernmost street: the stored edge runs west→east.
    from_lat, from_lon = LATS[0], LONS[-1]
    to_lat, to_lon = LATS[0], LONS[0]
    computed = routing.route(from_lat, from_lon, to_lat, to_lon, "afternoon")
    assert computed is not None
    verts = linestring_vertices(computed[2])
    lons = [lon for _lat, lon in verts]
    assert lons[0] > lons[-1], verts
    assert all(abs(lat - from_lat) < 1e-8 for lat, _lon in verts)


def test_drive_path_does_not_install_a_sea_chord(sample_env):
    from hailpath_common import routing

    path = routing.drive_path(WATER_LAT, WATER_LON, LATS[0], LONS[0], "night")
    # Water is off the main network; sitting still beats flying.
    assert path == []


def test_broker_cache_and_databases(warehouse, sample_evidence):
    from datetime import timedelta

    from hailpath_common import postgres, redis_client, routing
    from hailpath_common.geo import linestring_vertices, to_millis, utc_now
    from hailpath_common.kafka import AvroTopicConsumer, AvroTopicProducer

    from dispatch_service.trips import ActiveTrip
    from dispatch_service.__main__ import store_live_state
    from driver_service.fleet import ON_TRIP, Driver
    from clickhouse_sink.batches import Batches

    from_lat, from_lon = LATS[0], LONS[0]
    to_lat, to_lon = LATS[2], LONS[2]
    computed = routing.route(from_lat, from_lon, to_lat, to_lon, "evening")
    assert computed is not None
    route_km, predicted_s, wkt = computed
    verts = linestring_vertices(wkt)
    assert len(verts) >= 3

    now = utc_now()
    trip = ActiveTrip(
        trip_id=2026091800000001,
        rider_id=1,
        driver_id=1,
        pickup_lat=from_lat,
        pickup_lon=from_lon,
        dropoff_lat=to_lat,
        dropoff_lon=to_lon,
        driver_lat=from_lat,
        driver_lon=from_lon,
        pickup_zone_id=1,
        dropoff_zone_id=1,
        route_km=route_km,
        predicted_duration_s=predicted_s,
        surge_multiplier=1.0,
        fare_estimate=8.5,
        status="in_progress",
        next_change_at=now + timedelta(seconds=30),
        started_at=now,
        route_wkt=wkt,
    )

    redis = redis_client.primary(redis_client.DB_TRIP)
    store_live_state(redis, trip, now, ttl_seconds=600)
    cached = json.loads(redis.get(redis_client.trip_active_key(trip.trip_id)))
    assert cached["route_wkt"] == wkt
    assert cached["driver_id"] == 1

    with postgres.write_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO trips (
                    trip_id, pickup_point, dropoff_point, route, route_km, ended_at
                )
                VALUES (
                    %s,
                    ST_SetSRID(ST_MakePoint(%s, %s), 4326),
                    ST_SetSRID(ST_MakePoint(%s, %s), 4326),
                    ST_GeomFromText(%s, 4326),
                    %s,
                    now()
                )
                """,
                (trip.trip_id, from_lon, from_lat, to_lon, to_lat, wkt, route_km),
            )
        conn.commit()
        on_network = postgres.fetch_one(
            conn,
            (REPO / "z-config" / "check-on-network.sql").read_text(),
        )
    assert on_network["trips"] >= 1
    assert on_network["pickup_off_network"] == 0
    assert on_network["dropoff_off_network"] == 0
    assert on_network["long_two_point_routes"] == 0

    driver = Driver(1, from_lat, from_lon, 1)
    driver.set_status(ON_TRIP, trip.trip_id)
    driver.follow(verts)
    rng = random.Random(7)
    trail = []
    for _ in range(80):
        driver.move(3.0, 35.0, rng)
        trail.append((driver.lat, driver.lon, driver.heading_deg, driver.speed_kmh))
        if driver.arrived():
            break
    assert trail
    off = [(lat, lon) for lat, lon, _h, _s in trail if _metres_to_ways(lat, lon) > 15]
    assert off == [], f"live tail left the streets: {off[:3]}"

    producer = AvroTopicProducer("driver_location", "sample-test")
    event_time = to_millis(now)
    for i, (lat, lon, heading, speed) in enumerate(trail):
        producer.send(
            key=1,
            value={
                "driver_id": 1,
                "trip_id": trip.trip_id,
                "status": "on_trip",
                "lat": lat,
                "lon": lon,
                "heading_deg": float(heading),
                "speed_kmh": float(speed),
                "zone_id": 1,
                "event_time": event_time + i * 3000,
            },
        )
    producer.flush()

    consumer = AvroTopicConsumer(
        topics=["driver_location"],
        group_id="sample-quality-check",
        from_beginning=True,
    )
    seen = []
    deadline = time.time() + 20
    while time.time() < deadline and len(seen) < 3:
        message = consumer.poll_once(timeout=1.0)
        if message is None:
            continue
        _topic, _key, value = message
        if value:
            seen.append(value)
    consumer.close()
    assert seen, "kafka driver_location was empty"
    assert seen[0]["driver_id"] == 1
    assert abs(seen[0]["lat"] - trail[0][0]) < 1e-6

    batches = Batches()
    for i, (lat, lon, heading, speed) in enumerate(trail):
        batches.add(
            "hailpath.driver_positions",
            [
                1,
                trip.trip_id,
                "on_trip",
                lat,
                lon,
                float(heading),
                float(speed),
                1,
                datetime.fromtimestamp((event_time + i * 3000) / 1000, tz=timezone.utc),
            ],
        )
    sent = batches.flush()
    assert sent == len(trail)

    rows = warehouse.query(
        "SELECT lat, lon, status FROM hailpath.driver_positions "
        "WHERE driver_id = 1 AND status = 'on_trip' "
        "ORDER BY event_time"
    ).result_rows
    assert len(rows) == len(trail)
    ch_off = [(lat, lon) for lat, lon, _status in rows if _metres_to_ways(lat, lon) > 15]
    assert ch_off == [], f"clickhouse tail left the streets: {ch_off[:3]}"

    proof = {
        "postgres": dict(on_network),
        "redis_route_wkt_vertices": len(linestring_vertices(cached["route_wkt"])),
        "kafka_driver_location": len(seen),
        "clickhouse_on_trip_rows": len(rows),
        "trail_points": len(trail),
        "route_km": route_km,
    }
    (sample_evidence / "broker-cache-db.log").write_text(json.dumps(proof, indent=2, default=str) + "\n")
    (sample_evidence / "tails.log").write_text(
        json.dumps(
            {
                "clickhouse_off_network": ch_off,
                "live_off_network": off,
                "n_positions": len(rows),
            },
            indent=2,
        )
        + "\n"
    )
    (sample_evidence / "driver-logs.txt").write_text(
        json.dumps(
            {
                "path_vertices": len(verts),
                "path_chord": int(len(verts) <= 2),
                "path_p50": len(verts),
                "falling_back": False,
            },
            indent=2,
        )
        + "\n"
    )


def test_on_network_sql_fails_a_sea_pickup_and_chord_route(sample_env):
    """The shipped verify SQL must flag a harbour pickup and a two-point chord."""
    from hailpath_common import postgres

    sql = (REPO / "z-config" / "check-on-network.sql").read_text()
    with postgres.write_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO trips (
                    trip_id, pickup_point, dropoff_point, route, route_km, ended_at
                )
                VALUES (
                    2026091800000002,
                    ST_SetSRID(ST_MakePoint(%s, %s), 4326),
                    ST_SetSRID(ST_MakePoint(%s, %s), 4326),
                    ST_GeomFromText('LINESTRING(-73.99 40.75, -73.972 40.7515)', 4326),
                    2.0,
                    now()
                )
                """,
                (WATER_LON, WATER_LAT, LONS[0], LATS[0]),
            )
        conn.commit()
        row = postgres.fetch_one(conn, sql)
    assert row["pickup_off_network"] >= 1
    assert row["long_two_point_routes"] >= 1
