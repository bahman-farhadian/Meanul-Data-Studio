#!/usr/bin/env python3
"""Emit SQL that runs every provisioned panel's query against the warehouse.

check-dashboards.py proves a panel's SQL is well-formed and reads the right
tables. It cannot prove the SQL RUNS: a renamed column, a function that does
not exist on this ClickHouse version, an alias ClickHouse resolves before the
column it shadows - each of those is a panel that renders an error to
whoever opens it first, and nothing in the repository would have said so.

A declared panel is not a working one, so every panel's query is run
rather than merely parsed. It writes a SQL
script to stdout; the Makefile pipes it into clickhouse-client, which stops
at the first error - so the last panel name printed is the one that broke.

Every target has expected fields and an explicit policy for empty results.
The freshness panels also check the age of the newest event.

Expand Grafana macros using each dashboard's default time window.

A panel that filters on a template variable gets the variable's own query
substituted as an IN subquery so the probe uses the available selections.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
JSON_DIR = HERE / "provisioning" / "dashboards" / "json"

TIME_UNITS = {"m": "MINUTE", "h": "HOUR", "d": "DAY"}
MACROS = [
    (re.compile(r"\$__timeFilter\(\s*([a-z_][a-z0-9_]*)\s*\)", re.I),
     lambda m, start: f"{m.group(1)} BETWEEN {start} AND now()"),
    (re.compile(r"\$__timeInterval\(\s*([a-z_][a-z0-9_]*)\s*\)", re.I),
     lambda m, _start: f"toStartOfInterval({m.group(1)}, INTERVAL 1 MINUTE)"),
    (re.compile(r"\$__fromTime\b"), lambda _m, start: start),
    (re.compile(r"\$__toTime\b"), lambda _m, _start: "now()"),
]


def variables(dash: dict) -> dict[str, str]:
    """Each template variable's query, ready to use as an IN subquery."""
    found = {}
    for var in (dash.get("templating") or {}).get("list") or []:
        query = var.get("query")
        if isinstance(query, dict):
            query = query.get("rawSql")
        if query and var.get("name"):
            found[var["name"]] = str(query).strip().rstrip(";")
    return found


def window_start(dash: dict) -> str:
    window = dash.get("time") or {}
    match = re.fullmatch(r"now-([1-9]\d*)([mhd])", window.get("from") or "")
    if not match or window.get("to") != "now":
        raise ValueError(f"Unsupported time window for {dash.get('uid')}: {window}")
    amount, unit = match.groups()
    return f"(now() - INTERVAL {amount} {TIME_UNITS[unit]})"


def expand(sql: str, vars_: dict[str, str], start: str) -> str:
    for pattern, replace in MACROS:
        sql = pattern.sub(lambda m: replace(m, start), sql)
    # `col = '${var}'` becomes `col IN (the variable's own query)`, not a
    # scalar subquery. Two reasons, both learned by trying the other way:
    # a scalar subquery of a non-Nullable type RAISES when it comes back
    # empty (code 125) rather than matching nothing, which would turn "this
    # variable has no recent value" into a failed check; and the variable's
    # query already ends in ORDER BY ... LIMIT n, so it cannot simply be
    # suffixed. IN over an empty set is quiet and correct.
    for name, query in vars_.items():
        sql = re.sub(
            r"=\s*'\$\{%s\}'" % re.escape(name),
            lambda _m, q=query: f"IN ({q})",
            sql,
        )
    return sql


def literal(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


# The warehouse is one MergeTree server. An IN subquery does not need a
# product mode.
SUBQUERY_SETTINGS = ""


def settings_for(expanded_sql: str) -> str:
    return SUBQUERY_SETTINGS if re.search(r"(?i)\bIN\s*\(\s*SELECT", expanded_sql) else ""


# Each entry lists the required, non-null fields. Empty results are allowed
# explicitly for drilldowns and metrics whose underlying activity can be absent.
FIELDS = {
    "city": [
        "zone_id demand_score open_requests available_drivers surge_multiplier period last_computed",
        "time demand_score surge_multiplier", "time open_requests available_drivers",
        "time congestion_factor", "time speed_samples segments_updated",
    ],
    "driver": [
        "status lat lon age_s", "event_time lat lon status", "event_time status zone_id lat lon",
        "time", "time utilization",
    ],
    "history": [
        "time completed_trips", "time revenue", "time completed_trips", "time revenue",
        "time p50_s p95_s", "time utilization", "time drivers riders", "time overrun_share",
        "pickup_zone_id completed_trips revenue route_km",
        "pickup_zone_id dropoff_zone_id completed_trips revenue",
    ],
    "live-ops": [
        "status trips", "lag_s", "lag_s", "time events", "time events",
        "time status events", "driver_id lat lon status last_seen",
        "trip_id driver_id rider_id pickup_zone dropoff_zone predicted_s last_event",
        "status drivers",
    ],
    "marketplace": [
        "fulfilment_rate", "cancellation_rate", "acceptance_rate", "take_rate",
        "time fulfilment_rate", "time completed cancelled_by_passenger cancelled_by_driver no_driver_found",
        "time time_to_match_s rider_wait_s", "reason trips", "time acceptance_rate",
        "time offers_per_match", "time eta_offered_s eta_accepted_s", "surge_band acceptance_rate",
        "time p50_error_s p90_error_s", "pickup_zone_id requests fulfilment_rate no_driver_rate time_to_match_s",
    ],
    "trip": [
        "event_time status rider_id pickup_zone_id dropoff_zone_id",
        "event_time lat lon zone_id", "ride_state",
    ],
}
# Nullable fields still have to exist in the result schema.
NULLABLE = {
    ("driver", 1): "speed_kmh trip_id",
    ("driver", 2): "speed_kmh trip_id",
    ("driver", 3): "speed_kmh heading_deg trip_id",
    ("driver", 4): "speed_kmh",
    ("live-ops", 8): "fare_estimate",
    ("trip", 1): (
        "driver_id route_km predicted_duration_s actual_duration_s duration_delta_s "
        "surge_multiplier hotspot_score is_hotspot_trip fare_estimate fare_final"
    ),
    ("trip", 2): "accuracy_m",
    ("trip", 3): "predicted_duration_s actual_duration_s duration_delta_s fare_final fare_estimate",
}
QUIET = {
    "city": {2, 3, 4, 5},
    "driver": {1, 2, 3, 4, 5},
    "history": {9, 10},
    "live-ops": {1, 5, 6, 7, 8},
    "marketplace": {7, 8, 10, 11, 12, 14},
    "trip": {1, 2, 3},
}
PANEL_REFS = {("live-ops", 7): "ABC"}


def checks(dashboard: str, panel_id: int, fields: str) -> list[tuple[str, str]]:
    required = fields.split()
    nullable = NULLABLE.get((dashboard, panel_id), "").split()
    rules = [
        (field, f"countIf(isNull({field})) = 0")
        for field in required
    ]
    # any(toTypeName(...)) also resolves nullable columns when the panel is empty.
    rules.extend((field, f"count() = 0 OR any(toTypeName({field})) != ''") for field in nullable)
    if panel_id not in QUIET.get(dashboard, set()):
        rules.append((required[0], "count() > 0"))
    if dashboard == "live-ops" and panel_id in {2, 3}:
        # Match the red threshold in the dashboard. A future or NULL timestamp
        # is invalid even when the aggregate returns one row.
        rules.append(("lag_s (expected 0–119 seconds)", "countIf(lag_s >= 0 AND lag_s < 120) = 1"))
    if dashboard == "live-ops" and panel_id == 1:
        rules.append(("trips", "countIf(trips < 0) = 0"))
    return rules


def main() -> int:
    files = sorted(JSON_DIR.glob("*.json"))
    if not files:
        print(f"-- no dashboards in {JSON_DIR}", file=sys.stderr)
        return 1

    lines = [
        "SELECT '=== every provisioned panel, run against this warehouse ===' AS section FORMAT TSVRaw;"
    ]
    expected = {
        (f"hailpath-{dash}", panel_id, ref): (dash, fields)
        for dash, panels in FIELDS.items()
        for panel_id, fields in enumerate(panels, start=1)
        for ref in PANEL_REFS.get((dash, panel_id), "A")
    }
    seen = set()
    for path in files:
        dash = json.loads(path.read_text())
        uid = dash.get("uid") or path.stem
        vars_ = variables(dash)
        try:
            start = window_start(dash)
        except ValueError as exc:
            print(exc, file=sys.stderr)
            return 1
        for panel in dash.get("panels") or []:
            for target in panel.get("targets") or []:
                sql = (target.get("rawSql") or "").strip().rstrip(";")
                if not sql:
                    continue
                panel_id = panel.get("id")
                ref = target.get("refId")
                key = (uid, panel_id, ref)
                if key in seen or key not in expected:
                    print(f"Unexpected or duplicate panel target: {key}", file=sys.stderr)
                    return 1
                seen.add(key)
                dash_key, fields = expected[key]
                rules = checks(dash_key, panel_id, fields)
                names = ", ".join(dict.fromkeys(field for field, _ in rules))
                label = f"{uid} panel {panel_id}/{ref} {panel.get('title')} [{names}]"
                expanded = expand(sql, vars_, start)
                failures = ", ".join(
                    f"if(({condition}), '', {literal(field)})" for field, condition in rules
                )
                details = "' rows=', toString(rows)"
                observed = ""
                if dash_key == "live-ops" and panel_id in {2, 3}:
                    details += ", ' lag_s=', lag"
                    observed = ", ifNull(toString(any(lag_s)), 'missing') AS lag"
                lines.append(f"SELECT {literal(label)} AS panel FORMAT TSVRaw;")
                lines.append(
                    "SELECT concat(if(empty(failed), if(rows = 0, 'quiet', 'ok'), "
                    f"concat('FAIL - ', arrayStringConcat(failed, ', '))), {details}) FROM (\n"
                    f"SELECT count() AS rows{observed}, arrayFilter(x -> x != '', [{failures}]) AS failed FROM (\n"
                    + expanded
                    + "\n))" + settings_for(expanded) + " FORMAT TSVRaw;"
                )
    if missing := expected.keys() - seen:
        print(f"Missing dashboard targets: {sorted(missing)}", file=sys.stderr)
        return 1

    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
