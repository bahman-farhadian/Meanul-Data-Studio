#!/usr/bin/env python3
"""Prove provisioned Grafana dashboards only query this stack's ClickHouse.

Loads every JSON under provisioning/dashboards/json/, asserts each panel
uses datasource uid hailpath-clickhouse, and that FROM/JOIN table names are
Warehouse tables declared in e-infra-clickhouse/ddl/ (never Kafka,
Redis, Postgres, or cdc.*).
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
JSON_DIR = HERE / "provisioning" / "dashboards" / "json"
PROVIDER = HERE / "provisioning" / "dashboards" / "provider.yaml"
DDL_DIR = HERE.parent / "e-infra-clickhouse" / "ddl"
COMPOSE = HERE / "docker-compose.yaml"

DS_UID = "hailpath-clickhouse"
FORBIDDEN = re.compile(
    r"\b(kafka|redis|postgres|postgresql|cdc\.[a-z_]+|information_schema)\b",
    re.IGNORECASE,
)
# ClickHouse prefers SELECT aliases over table columns in WHERE (code 184
# when the alias is an aggregate). Never name an output column event_time
# or computed_at.
ALIAS_SHADOWS_COLUMN = re.compile(
    r"(?is)(?:max|min|argMax|argMin|anyLast|any)\s*\([^;]*?\)\s+AS\s+"
    r"(event_time|computed_at|hour)\b"
)
# hailpath.foo after FROM/JOIN, not after a function name.
TABLE_REF = re.compile(
    r"(?i)(?:FROM|JOIN)\s+(?:hailpath\.)?([a-z][a-z0-9_]*)"
)

# SummingMergeTree: a row is a PARTIAL sum until a merge that may not have
# happened yet. Averaging over rows therefore averages over an arbitrary
# grouping, and the answer changes as merges run. Every ratio taken from one
# of these has to sum first and divide once.
ROLLUPS = {
    "trip_stats_hourly",
    "trip_stats_daily",
    "od_matrix_daily",
    "fulfilment_hourly",
    "dispatch_funnel_hourly",
    "driver_utilization_hourly",
    "active_entities_hourly",
}
AGGREGATE = re.compile(
    r"(?i)\b(sum|count|countIf|sumIf|uniq|uniqExact|uniqMerge|quantile|"
    r"quantileMerge|min|max|avgWeighted)\s*\("
)
# An average of a stored rate, or of a partially merged sum. There is no
# correct use of it on these tables, so it is refused outright rather than
# argued about per panel.
AVERAGE = re.compile(r"(?i)\bavg(If|Merge|)\s*\(")

LIVE_REQUIRED = {"trip_events", "driver_last_known", "trip_last_status"}
HISTORICAL_ANY = {
    "trip_stats_daily",
    "trip_duration_percentiles_hourly",
    "driver_utilization_hourly",
    "active_entities_hourly",
}
HISTORICAL_REQUIRED = {"trip_stats_hourly"}


def warehouse_tables() -> set[str]:
    names: set[str] = set()
    for path in DDL_DIR.glob("*.sql"):
        text = path.read_text()
        for match in re.finditer(
            r"CREATE TABLE IF NOT EXISTS hailpath\.([a-z0-9_]+)", text
        ):
            name = match.group(1)
            if name.endswith("_local"):
                continue
            names.add(name)
    return names


def _check_live_ops_open_trips(dash: dict) -> list[str]:
    """Home last-status comes from trip_last_status, not a 6h fold.

    trip_events rows are status changes, not heartbeats. The last-status
    table is one row per trip (ReplacingMergeTree). The stat panel must
    show every GROUP BY status row (values=true).
    """
    errors: list[str] = []
    if dash.get("timezone") != "UTC":
        errors.append("hailpath-live-ops timezone must be UTC")
    if dash.get("refresh") not in {"30s", "1m"}:
        errors.append("hailpath-live-ops refresh must be 30s or slower")
    by_title = {p.get("title"): p for p in dash.get("panels") or []}

    open_panel = by_title.get("Open trips by last status")
    if open_panel is None:
        return ["hailpath-live-ops missing panel 'Open trips by last status'"]
    sql = (open_panel.get("targets") or [{}])[0].get("rawSql") or ""
    if "trip_last_status" not in sql:
        errors.append("Open trips must read hailpath.trip_last_status")
    if re.search(r"INTERVAL\s+6\s+HOUR", sql, re.I):
        errors.append("Open trips must not fold INTERVAL 6 HOUR of trip_events")
    values = (
        (open_panel.get("options") or {})
        .get("reduceOptions", {})
        .get("values")
    )
    if values is not True:
        errors.append(
            "Open trips stat panel must set reduceOptions.values=true "
            "so each status is a stat, not lastNotNull of one count"
        )

    inprog = by_title.get("In-progress trips")
    if inprog is None:
        errors.append("hailpath-live-ops missing panel 'In-progress trips'")
    else:
        sql = (inprog.get("targets") or [{}])[0].get("rawSql") or ""
        if "trip_last_status" not in sql:
            errors.append("In-progress trips must read hailpath.trip_last_status")
        if re.search(r"INTERVAL\s+6\s+HOUR", sql, re.I):
            errors.append("In-progress trips must not fold INTERVAL 6 HOUR")
    return errors


def _check_ratios(uid: str, pid, sql: str) -> list[str]:
    """Every division must have an aggregate on both sides.

    Catches the two ways a rate goes wrong on a SummingMergeTree: dividing
    two raw columns (each a partial sum), and averaging a ratio that was
    stored per row. Both look right and drift with merge history.
    """
    errors: list[str] = []
    if AVERAGE.search(sql):
        errors.append(
            f"{uid} panel {pid}: avg() over a rollup averages partial sums - "
            "use sum(x) / sum(y)"
        )
    for match in re.finditer(r"/", sql):
        before = sql[max(0, match.start() - 80):match.start()]
        after = sql[match.end():match.end() + 80]
        if not (AGGREGATE.search(before) and AGGREGATE.search(after)):
            errors.append(
                f"{uid} panel {pid}: division without an aggregate on both "
                f"sides: ...{sql[max(0, match.start() - 40):match.end() + 40].strip()}..."
            )
    return errors


def _chart_units(panel: dict) -> set[str]:
    """Every unit a charting panel puts on one set of axes."""
    config = panel.get("fieldConfig") or {}
    units = set()
    unit = (config.get("defaults") or {}).get("unit")
    if unit:
        units.add(unit)
    for override in config.get("overrides") or []:
        for prop in override.get("properties") or []:
            if prop.get("id") == "unit" and prop.get("value"):
                units.add(prop["value"])
    return units


CHARTS = {"timeseries", "barchart", "trend"}

# A table panel that asks for more rows than it can draw hides the rest
# behind an inner scrollbar, and a panel nobody scrolls is a panel showing
# a third of its answer. Grafana's grid row is 30px; a table spends about
# 37px on its header and about 36px on each row at the default cell height.
GRID_ROW_PX = 30
TABLE_HEADER_PX = 37
TABLE_ROW_PX = 36
ROW_LIMIT = re.compile(r"(?i)\bLIMIT\s+(\d+)\s*$")


def rows_that_fit(height: int) -> int:
    return (height * GRID_ROW_PX - TABLE_HEADER_PX) // TABLE_ROW_PX


def _check_table_fits(uid: str, panel: dict, sql: str) -> list[str]:
    """Every table states a LIMIT, and the LIMIT fits the panel."""
    errors: list[str] = []
    match = ROW_LIMIT.search(sql.strip())
    height = (panel.get("gridPos") or {}).get("h", 0)
    title = panel.get("title")
    if match is None:
        return [
            f"{uid} panel {panel.get('id')} ({title!r}): a table with no LIMIT "
            "will scroll as soon as the data grows"
        ]
    limit, fits = int(match.group(1)), rows_that_fit(height)
    if limit > fits:
        errors.append(
            f"{uid} panel {panel.get('id')} ({title!r}): LIMIT {limit} in a "
            f"panel {height} rows high, which draws {fits} - the rest is "
            "behind a scrollbar"
        )
    return errors


def _overlaps(a: dict, b: dict) -> bool:
    return (
        a["x"] < b["x"] + b["w"]
        and b["x"] < a["x"] + a["w"]
        and a["y"] < b["y"] + b["h"]
        and b["y"] < a["y"] + a["h"]
    )


def _check_layout(uid: str, panels: list[dict]) -> list[str]:
    """No two panels may claim the same square of the grid.

    Grafana does not refuse overlapping gridPos - it reflows them, so a
    dashboard whose panels were renumbered by hand comes up looking fine on
    one screen width and scrambled on another.
    """
    errors: list[str] = []
    seen_ids: set = set()
    for panel in panels:
        pid = panel.get("id")
        if pid in seen_ids:
            errors.append(f"{uid}: two panels share id {pid}")
        seen_ids.add(pid)
    for i, first in enumerate(panels):
        for second in panels[i + 1:]:
            a, b = first.get("gridPos") or {}, second.get("gridPos") or {}
            if a and b and _overlaps(a, b):
                errors.append(
                    f"{uid}: panels {first.get('id')} and {second.get('id')} "
                    f"overlap at {a} / {b}"
                )
    return errors


def check() -> list[str]:
    errors: list[str] = []
    allowed = warehouse_tables()
    if not allowed:
        errors.append(f"no warehouse tables found under {DDL_DIR}")
        return errors

    if not PROVIDER.is_file():
        errors.append(f"missing dashboards provider {PROVIDER}")
    else:
        text = PROVIDER.read_text()
        if "/etc/grafana/provisioning/dashboards" not in text:
            errors.append("provider.yaml does not point at the dashboards path")

    compose = COMPOSE.read_text()
    if "./provisioning:/etc/grafana/provisioning:ro" not in compose:
        errors.append("docker-compose.yaml does not bind-mount provisioning read-only")

    files = sorted(JSON_DIR.glob("*.json"))
    if not files:
        errors.append(f"no dashboard JSON in {JSON_DIR}")
        return errors

    seen_tables: set[str] = set()
    for path in files:
        dash = json.loads(path.read_text())
        uid = dash.get("uid") or path.stem
        for panel in dash.get("panels") or []:
            ds = panel.get("datasource") or {}
            if isinstance(ds, dict) and ds.get("uid") != DS_UID:
                errors.append(f"{uid} panel {panel.get('id')}: datasource uid {ds.get('uid')!r}")
            for target in panel.get("targets") or []:
                tds = target.get("datasource") or {}
                if isinstance(tds, dict) and tds.get("uid") != DS_UID:
                    errors.append(f"{uid} target {target.get('refId')}: datasource uid {tds.get('uid')!r}")
                sql = target.get("rawSql") or ""
                if FORBIDDEN.search(sql):
                    errors.append(f"{uid} forbids non-ClickHouse store in: {sql[:80]!r}")
                if ALIAS_SHADOWS_COLUMN.search(sql):
                    errors.append(
                        f"{uid} panel {panel.get('id')}: aggregate AS event_time/"
                        f"computed_at/hour shadows the column in WHERE (ClickHouse 184)"
                    )
                if "prefer_column_name_to_alias" in sql:
                    errors.append(
                        f"{uid} panel {panel.get('id')}: prefer_column_name_to_alias "
                        "makes ORDER BY alias match the raw column (ClickHouse 215)"
                    )
                if re.search(r"hailpath\.[a-z0-9_]+_local\b", sql):
                    errors.append(f"{uid} queries a *_local table: {sql[:80]!r}")
                tables = set(TABLE_REF.findall(sql))
                for name in tables:
                    seen_tables.add(name)
                    if name not in allowed:
                        errors.append(f"{uid} unknown table {name!r} (not a warehouse table in ddl/)")
                if tables & ROLLUPS or "/" in sql:
                    errors.extend(_check_ratios(uid, panel.get("id"), sql))

            # A chart with two units is two charts wearing one axis. The
            # smaller series is unreadable and a second y-axis only moves
            # the problem. Tables are exempt: a column carries its own unit.
            if panel.get("type") == "table":
                sql = (panel.get("targets") or [{}])[0].get("rawSql") or ""
                errors.extend(_check_table_fits(uid, panel, sql))

            if panel.get("type") in CHARTS:
                units = _chart_units(panel)
                if not units:
                    errors.append(
                        f"{uid} panel {panel.get('id')} ({panel.get('title')!r}): "
                        "no unit - a share drawn as 0.42, a duration as 900, "
                        "or money as 12045 makes the reader do the conversion"
                    )
                if len(units) > 1:
                    errors.append(
                        f"{uid} panel {panel.get('id')}: {sorted(units)} on one "
                        "chart - split it, never a second axis"
                    )
        errors.extend(_check_layout(uid, dash.get("panels") or []))

        for var in (dash.get("templating") or {}).get("list") or []:
            q = var.get("query") or ""
            if isinstance(q, dict):
                q = q.get("rawSql") or ""
            q = str(q)
            if q:
                if FORBIDDEN.search(q):
                    errors.append(f"{uid} variable {var.get('name')} forbids non-ClickHouse store")
                for name in TABLE_REF.findall(q):
                    seen_tables.add(name)
                    if name not in allowed:
                        errors.append(f"{uid} variable unknown table {name!r}")

    missing_live = LIVE_REQUIRED - seen_tables
    if missing_live:
        errors.append(f"live tables missing from dashboards: {sorted(missing_live)}")
    missing_hourly = HISTORICAL_REQUIRED - seen_tables
    if missing_hourly:
        errors.append(f"historical table missing: {sorted(missing_hourly)}")
    if not (seen_tables & HISTORICAL_ANY):
        errors.append(
            "no historical rollup among "
            + ", ".join(sorted(HISTORICAL_ANY))
        )

    live_ops = JSON_DIR / "hailpath-live-ops.json"
    live_map_options = {}
    if live_ops.is_file():
        live_dashboard = json.loads(live_ops.read_text())
        errors.extend(_check_live_ops_open_trips(live_dashboard))
        live_maps = [panel for panel in live_dashboard.get("panels", []) if panel.get("type") == "geomap"]
        if live_maps:
            live_map_options = live_maps[0].get("options") or {}
    if not live_map_options:
        errors.append("Live operations must provide the shared Hailpath map settings")

    for path in JSON_DIR.glob("*.json"):
        dash = json.loads(path.read_text())
        for panel in dash.get("panels") or []:
            if panel.get("type") != "geomap":
                continue
            options = panel.get("options") or {}
            basemap = options.get("basemap") or {}
            if basemap.get("type") != "default" or basemap.get("config"):
                errors.append(
                    f"{path.name} panel {panel.get('id')}: geomap must inherit the configured Hailpath basemap"
                )
            for setting in ("basemap", "view", "controls"):
                if options.get(setting) != live_map_options.get(setting):
                    errors.append(
                        f"{path.name} panel {panel.get('id')}: geomap {setting} must match Live operations"
                    )

    provisioned_map = re.search(r"GF_GEOMAP_DEFAULT_BASELAYER_CONFIG: '([^']+)'", compose)
    try:
        basemap = json.loads(provisioned_map[1]) if provisioned_map else {}
    except json.JSONDecodeError:
        basemap = {}
    tiles_url = "http://127.0.0.1:${PROXY_TILES_PORT:-8080}/styles/hailpath/{z}/{x}/{y}@2x.png"
    if basemap.get("type") != "xyz" or (basemap.get("config") or {}).get("url") != tiles_url:
        errors.append("Grafana's default basemap must use the published local Hailpath XYZ endpoint")

    marketplace = JSON_DIR / "hailpath-marketplace.json"
    if not marketplace.is_file():
        errors.append("hailpath-marketplace.json is missing - the KPI tier is unprovisioned")
    else:
        dash = json.loads(marketplace.read_text())
        blob = marketplace.read_text()
        for needle in ("fulfilment_hourly", "dispatch_funnel_hourly"):
            if needle not in blob:
                errors.append(f"hailpath-marketplace does not read {needle}")
        for panel in dash.get("panels") or []:
            if not (panel.get("description") or "").strip():
                errors.append(
                    f"hailpath-marketplace panel {panel.get('id')} "
                    f"({panel.get('title')!r}) has no description - a KPI "
                    "nobody can define is a KPI nobody should act on"
                )

    history = JSON_DIR / "hailpath-history.json"
    if history.is_file():
        blob = history.read_text()
        for needle in ("sum(", "quantileMerge(", "uniqMerge("):
            if needle not in blob:
                errors.append(f"hailpath-history.json missing {needle}")

    print(f"dashboards: {len(files)}")
    print(f"warehouse tables in ddl: {len(allowed)}")
    print(f"tables referenced: {', '.join(sorted(seen_tables))}")
    for path in files:
        dash = json.loads(path.read_text())
        print(f"  {dash.get('uid')}: {dash.get('title')} ({len(dash.get('panels') or [])} panels)")
    return errors


def main() -> int:
    errors = check()
    if errors:
        print("FAIL")
        for err in errors:
            print(f"  {err}")
        return 1
    print("OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
