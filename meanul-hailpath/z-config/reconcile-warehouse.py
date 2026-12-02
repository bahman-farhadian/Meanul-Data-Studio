"""Reconcile settled trip outcomes and closed warehouse rollup buckets."""

import argparse
import json
import subprocess
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TERMINAL = "'completed', 'cancelled_by_passenger', 'cancelled_by_driver', 'no_driver_found'"
PG_OUTCOMES = f"""
    SELECT row_to_json(outcome)
    FROM (
        SELECT t.trip_id, t.status, floor(extract(epoch FROM t.ended_at) * 1000)::bigint AS ended_ms,
               t.rider_id, t.driver_id, t.fare_final, t.driver_payout,
               coalesce((
                   SELECT json_agg(json_build_object(
                       'sequence', d.sequence, 'driver_id', d.driver_id, 'status', d.status,
                       'offered_ms', floor(extract(epoch FROM d.offered_at) * 1000)::bigint,
                       'eta_seconds', d.eta_seconds, 'distance_to_pickup_m', d.distance_to_pickup_m
                   ))
                   FROM dispatch_offers d WHERE d.trip_id = t.trip_id
               ), '[]'::json) AS offers
        FROM trips t
        WHERE t.ended_at >= :'since'::timestamptz AND t.ended_at < :'until'::timestamptz
          AND t.status IN ({TERMINAL})
        ORDER BY t.trip_id
    ) outcome;
"""
CH_BOUNDS = """
    event_date BETWEEN toDate(first_at) AND toDate(last_at)
    AND coalesce(ended_at, event_time) >= first_at
    AND coalesce(ended_at, event_time) < last_at
"""
CH_OUTCOMES = f"""
    WITH fromUnixTimestamp64Milli({{since:Int64}}, 'UTC') AS first_at,
         fromUnixTimestamp64Milli({{until:Int64}}, 'UTC') AS last_at
    SELECT 'events' AS layer, trip_id, toString(status) AS outcome,
           toUnixTimestamp64Milli(ended_at) AS ended_ms, rider_id, driver_id, fare_final, driver_payout
    FROM hailpath.trip_events FINAL
    WHERE {CH_BOUNDS} AND status IN ({TERMINAL})
    UNION ALL
    SELECT 'facts' AS layer, trip_id, toString(final_status) AS outcome,
           toUnixTimestamp64Milli(ended_at) AS ended_ms, rider_id, driver_id, fare_final, driver_payout
    FROM hailpath.trip_facts FINAL
    WHERE {CH_BOUNDS}
    FORMAT JSONEachRow
"""
CH_OFFERS = """
    SELECT trip_id, sequence, driver_id, toString(status) AS status,
           toUnixTimestamp64Milli(offered_at) AS offered_ms, eta_seconds, distance_to_pickup_m
    FROM hailpath.dispatch_offers FINAL
    WHERE trip_id IN {ids:Array(UInt64)}
    FORMAT JSONEachRow
"""


def docker_rows(service: str, *args: str, query: str) -> list[dict]:
    result = subprocess.run(
        ["docker", "compose", "exec", "-T", service, *args],
        cwd=ROOT, input=query, capture_output=True, text=True, timeout=90,
    )
    if result.returncode:
        raise RuntimeError(f"{service} query failed: {result.stderr.strip()}")
    return [json.loads(line, parse_float=Decimal) for line in result.stdout.splitlines() if line.strip()]


def clickhouse(query: str, **params: str) -> list[dict]:
    return docker_rows(
        "hailpath-clickhouse", "sh", "-c",
        'exec clickhouse-client --user "$CLICKHOUSE_USER" --password "$CLICKHOUSE_PASSWORD" "$@"',
        "sh", *(f"--param_{key}={value}" for key, value in params.items()),
        query=query,
    )


def outcome(row: dict) -> tuple:
    return (
        row.get("status", row.get("outcome")),
        int(row["ended_ms"]) if row["ended_ms"] is not None else None,
        int(row["rider_id"]),
        int(row["driver_id"]) if row["driver_id"] is not None else None,
        Decimal(str(row["fare_final"])) if row["fare_final"] is not None else None,
        Decimal(str(row["driver_payout"])) if row["driver_payout"] is not None else None,
    )


def compare_outcomes(expected: list[dict], observed: list[dict]) -> dict:
    expected_ids = {row["trip_id"] for row in expected}
    grouped = defaultdict(list)
    for row in observed:
        grouped[row["layer"], int(row["trip_id"])].append(outcome(row))
    result = {}
    for layer in ("events", "facts"):
        missing, different, duplicates = [], [], []
        for row in expected:
            trip_id = row["trip_id"]
            matching = grouped.get((layer, trip_id), ())
            if not matching:
                missing.append(trip_id)
            elif len(matching) != 1:
                duplicates.append(trip_id)
            elif matching[0] != outcome(row):
                different.append(trip_id)
        actual_ids = {trip_id for store, trip_id in grouped if store == layer}
        unexpected = sorted(actual_ids - expected_ids)
        result[layer] = {
            "postgres_trips": len(expected), "warehouse_trips": len(actual_ids),
            "missing": len(missing), "different": len(different), "duplicates": len(duplicates),
            "unexpected": len(unexpected),
            "examples": (missing + different + duplicates + unexpected)[:10],
        }
    return result


def offer_signature(row: dict) -> tuple:
    return (
        int(row["sequence"]), int(row["driver_id"]), row["status"], int(row["offered_ms"]),
        row["eta_seconds"], row["distance_to_pickup_m"],
    )


def compare_offers(expected: list[dict], observed: list[dict]) -> dict:
    wanted = {row["trip_id"]: Counter(map(offer_signature, row["offers"])) for row in expected}
    served = defaultdict(Counter)
    for row in observed:
        served[int(row["trip_id"])][offer_signature(row)] += 1
    differences = [
        trip_id for trip_id in sorted(wanted.keys() | served.keys())
        if wanted.get(trip_id, Counter()) != served.get(trip_id, Counter())
    ]
    return {
        "postgres_offers": sum(sum(offers.values()) for offers in wanted.values()),
        "warehouse_offers": len(observed),
        "different_trips": len(differences),
        "examples": differences[:10],
    }


def compare_buckets(expected: list[dict], served: list[dict], metrics: tuple[str, ...]) -> dict:
    def keyed(rows):
        return {
            (row["bucket"], row["pickup_zone_id"]): tuple(Decimal(str(row[metric])) for metric in metrics)
            for row in rows
        }

    left, right = keyed(expected), keyed(served)
    differences = sorted(key for key in left.keys() | right.keys() if left.get(key) != right.get(key))
    return {
        "expected_buckets": len(left), "served_buckets": len(right),
        "different": len(differences), "examples": differences[:10],
        "expected_totals": {
            metric: str(sum(values[index] for values in left.values()))
            for index, metric in enumerate(metrics)
        },
        "served_totals": {
            metric: str(sum(values[index] for values in right.values()))
            for index, metric in enumerate(metrics)
        },
    }


def trip_rollup(grain: str, since: str, until: str) -> dict:
    time_type, key, bucket = {
        "hourly": ("DateTime", "hour", "toStartOfHour(event_time)"),
        "daily": ("Date", "day", "toDate(event_time)"),
    }[grain]
    bounds = f"bucket >= {{since:{time_type}}} AND bucket < {{until:{time_type}}}"
    expected = clickhouse(f"""
        SELECT {bucket} AS bucket, pickup_zone_id, count() AS trips,
               sum(ifNull(fare_final, toDecimal64(0, 2))) AS revenue,
               sum(ifNull(driver_payout, toDecimal64(0, 2))) AS payout
        FROM hailpath.trip_facts FINAL
        WHERE final_status = 'completed' AND {bounds}
        GROUP BY bucket, pickup_zone_id FORMAT JSONEachRow
    """, since=since, until=until)
    served = clickhouse(f"""
        SELECT {key} AS bucket, pickup_zone_id, sum(completed_trips) AS trips,
               sum(revenue) AS revenue, sum(payout_total) AS payout
        FROM hailpath.trip_stats_{grain}
        WHERE {bounds} GROUP BY bucket, pickup_zone_id FORMAT JSONEachRow
    """, since=since, until=until)
    return compare_buckets(expected, served, ("trips", "revenue", "payout"))


def offer_rollup(since: str, until: str) -> dict:
    bounds = "bucket >= {since:DateTime} AND bucket < {until:DateTime}"
    expected = clickhouse(f"""
        SELECT toStartOfHour(offered_at) AS bucket, pickup_zone_id,
               count() AS offered, countIf(status = 'accepted') AS accepted
        FROM hailpath.dispatch_offers FINAL WHERE {bounds}
        GROUP BY bucket, pickup_zone_id FORMAT JSONEachRow
    """, since=since, until=until)
    served = clickhouse(f"""
        SELECT hour AS bucket, pickup_zone_id,
               sum(offers_made) AS offered, sum(offers_accepted) AS accepted
        FROM hailpath.dispatch_funnel_hourly WHERE {bounds}
        GROUP BY bucket, pickup_zone_id FORMAT JSONEachRow
    """, since=since, until=until)
    return compare_buckets(expected, served, ("offered", "accepted"))


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--database", required=True, help="PostgreSQL database")
    args = cli.parse_args()
    now = datetime.now(timezone.utc).replace(microsecond=0)
    since = now - timedelta(hours=1)
    settled = now - timedelta(minutes=5)
    hour = settled.replace(minute=0, second=0, microsecond=0)
    day = settled.date()
    fmt_hour = "%Y-%m-%d %H:%M:%S"
    first_hour, last_hour = (hour - timedelta(hours=48)).strftime(fmt_hour), hour.strftime(fmt_hour)
    try:
        expected = docker_rows(
            "hailpath-postgres", "psql", "-XAtq", "-v", "ON_ERROR_STOP=1",
            "-U", "postgres", "-d", args.database,
            "-v", f"since={since.isoformat()}",
            "-v", f"until={settled.isoformat()}", "-f", "-",
            query=PG_OUTCOMES,
        )
        observed = clickhouse(
            CH_OUTCOMES, since=str(int(since.timestamp()) * 1000),
            until=str(int(settled.timestamp()) * 1000),
        )
        outcomes = compare_outcomes(expected, observed)
        offers = []
        trip_ids = [str(row["trip_id"]) for row in expected]
        for start in range(0, len(trip_ids), 500):
            ids = ",".join(trip_ids[start:start + 500])
            offers.extend(clickhouse(CH_OFFERS, ids=f"[{ids}]"))
        offer_report = compare_offers(expected, offers)
        rollups = {
            "trip_hourly": trip_rollup("hourly", first_hour, last_hour),
            "trip_daily": trip_rollup("daily", (day - timedelta(days=7)).isoformat(), day.isoformat()),
            "offer_hourly": offer_rollup(first_hour, last_hour),
        }
    except (OSError, RuntimeError, ValueError, KeyError, subprocess.TimeoutExpired) as err:
        cli.exit(1, f"Warehouse reconciliation failed: {err}\n")
    print(json.dumps({
        "settled_before": settled.isoformat(),
        "postgres_status_counts": Counter(row["status"] for row in expected),
        "outcomes": outcomes, "terminal_trip_offers": offer_report, "rollups": rollups,
    }, indent=2))
    if not expected or any(
        row["missing"] or row["different"] or row["duplicates"] or row["unexpected"]
        for row in outcomes.values()
    ) or offer_report["different_trips"] or any(
        not row["expected_buckets"] or row["different"] for row in rollups.values()
    ):
        cli.exit(1, "Warehouse reconciliation needs nonempty evidence and zero discrepancies.\n")


if __name__ == "__main__":
    main()
