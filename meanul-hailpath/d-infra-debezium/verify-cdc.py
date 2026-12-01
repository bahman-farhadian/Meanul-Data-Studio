"""Verify the live PostgreSQL to Redis path without writing application data."""

import argparse
import json
import re
import subprocess
import time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOPIC_HEADER = re.compile(
    r"^[ \t]*Topic:[ \t]+(\S+).*?\bConfigs:[ \t]*([^\r\n]*)", re.MULTILINE,
)
NEW_TRIPS_SQL = """
    SELECT coalesce(json_agg(t), '[]'::json) FROM (
        SELECT trip_id, date_trunc('milliseconds', updated_at) AS updated_at
        FROM hailpath.trips
        WHERE requested_at >= :'since'::timestamptz
        ORDER BY requested_at DESC
        LIMIT 32
    ) t;
"""


def compose(*args: str, stdin: str | None = None) -> str:
    job = subprocess.run(
        ["docker", "compose", "exec", "-T", *args],
        cwd=HERE.parent, input=stdin, text=True, capture_output=True, timeout=30,
    )
    if job.returncode:
        raise RuntimeError(f"{args[0]} returned {job.returncode}: {job.stderr.strip()}")
    return job.stdout


def postgres(database: str, statement: str, **variables: str) -> str:
    args = [arg for key, value in variables.items() for arg in ("-v", f"{key}={value}")]
    return compose(
        "hailpath-postgres", "psql", "-XAtq", "-v", "ON_ERROR_STOP=1",
        "-U", "postgres", "-d", database, *args, "-f", "-", stdin=statement,
    )


def validate_connector(status: dict, expected_tasks: int) -> None:
    connector = status.get("connector", {}).get("state")
    tasks = {task["id"]: task.get("state") for task in status.get("tasks", [])}
    print(f"Connect state={connector}, tasks={tasks}")
    if connector != "RUNNING" or len(tasks) != expected_tasks or any(
        state != "RUNNING" for state in tasks.values()
    ):
        raise RuntimeError("connector and configured tasks must be RUNNING")


def validate_slot(report: dict, expected_plugin: str) -> None:
    slot = report["slot"]
    if slot is None:
        raise RuntimeError("replication slot is missing")
    if (
        slot["type"] != "logical"
        or slot["database"] != report["database"]
        or slot["plugin"] != expected_plugin
        or slot["active"] is not True
        or slot["wal_status"] != "reserved"
        or slot["invalidation_reason"] is not None
        or not slot["restart_lsn"]
        or not slot["confirmed_flush_lsn"]
    ):
        raise RuntimeError("replication slot must be active, valid and reserved on the configured database")


def validate_topics(description: str, expected: set[str]) -> None:
    compacted = set()
    for topic, configs in TOPIC_HEADER.findall(description):
        properties = dict(
            item.strip().split("=", 1)
            for item in re.split(r",(?=[ \t]*[^,=\s]+=)", configs)
            if "=" in item
        )
        if properties.get("cleanup.policy") == "compact":
            compacted.add(topic)
    if missing := expected - compacted:
        raise RuntimeError(f"topics missing or without compact cleanup: {', '.join(sorted(missing))}")
    print(f"Compacted CDC topics: {', '.join(sorted(expected))}")


def timestamp(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def reflected_trip(trips: list[dict], cached: list[str | None]) -> int | None:
    if len(cached) != len(trips):
        raise RuntimeError("Redis returned an unexpected number of cache results")
    for trip, raw in zip(trips, cached):
        if raw is None:
            continue
        row = json.loads(raw)
        if (
            row.get("trip_id") == trip["trip_id"]
            and isinstance(row.get("updated_at"), str)
            and timestamp(row["updated_at"]) >= timestamp(trip["updated_at"])
        ):
            return trip["trip_id"]
    return None


def verify_cache(database: str, since: str, seconds: int) -> None:
    deadline = time.monotonic() + seconds
    trips = []
    while time.monotonic() < deadline:
        if not trips:
            # Keep the first cohort so a busy generator cannot displace
            # every candidate before the cache has had time to catch up.
            trips = json.loads(postgres(database, NEW_TRIPS_SQL, since=since))
        if trips:
            keys = [f"trip:{trip['trip_id']}" for trip in trips]
            cached = json.loads(compose("hailpath-redis", "redis-cli", "-n", "3", "--json", "MGET", *keys))
            if trip_id := reflected_trip(trips, cached):
                print(f"Redis caught up to a new PostgreSQL trip ({trip_id})")
                return
        time.sleep(min(2, max(0, deadline - time.monotonic())))
    if not trips:
        raise RuntimeError(f"no new PostgreSQL trip arrived in {seconds}s; the live CDC path is unverified")
    raise RuntimeError(f"new PostgreSQL trips did not reach Redis within {seconds}s")


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--database", required=True, help="Debezium's PostgreSQL database")
    cli.add_argument("--cache-timeout", type=int, default=90, metavar="SECONDS")
    cli.add_argument("--wal-only", action="store_true", help="print a WAL sample, even for an inactive slot")
    args = cli.parse_args()
    if args.cache_timeout <= 0:
        cli.error("--cache-timeout must be positive")

    definition = json.loads((HERE / "connectors" / "hailpath-pg.json").read_text())
    config = definition["config"]
    try:
        report = json.loads(postgres(
            args.database, (HERE / "slot-health.sql").read_text(), slot_name=config["slot.name"],
        ))
        print(json.dumps(report, sort_keys=True), flush=True)
        if args.wal_only:
            return
        status = json.loads(compose(
            "hailpath-debezium", "curl", "-fsS", "--max-time", "10",
            f"http://localhost:8083/connectors/{definition['name']}/status",
        ))
        validate_connector(status, int(config["tasks.max"]))
        validate_slot(report, config["plugin.name"])
        description = compose(
            "hailpath-kafka", "/opt/kafka/bin/kafka-topics.sh",
            "--bootstrap-server", "hailpath-kafka:9092",
            "--command-config", "/etc/kafka/secrets/client.properties",
            "--describe", "--topic", r"cdc\..*",
        )
        expected = {f"cdc.{table.rsplit('.', 1)[-1]}" for table in config["table.include.list"].split(",")}
        validate_topics(description, expected)
        verify_cache(args.database, report["sampled_at"], args.cache_timeout)
    except (OSError, RuntimeError, TypeError, ValueError, KeyError, subprocess.TimeoutExpired) as err:
        cli.exit(1, f"CDC verification failed: {err}\n")


if __name__ == "__main__":
    main()
