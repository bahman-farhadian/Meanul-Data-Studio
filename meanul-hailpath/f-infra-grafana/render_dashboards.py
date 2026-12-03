#!/usr/bin/env python3
"""Write the provisioned Grafana dashboard JSON this piece ships.

The JSON under provisioning/dashboards/json/ is what Grafana loads. This
script is the generator so the query text stays in one place; check-dashboards.py
validates the written files, not this module.
"""

from __future__ import annotations

import json
from pathlib import Path

DS = {"type": "grafana-clickhouse-datasource", "uid": "hailpath-clickhouse"}
PLUGIN = "4.23.5"
ROOT = Path(__file__).resolve().parent
OUT = ROOT / "provisioning" / "dashboards" / "json"


COORDINATES = {"mode": "coords", "latitude": "lat", "longitude": "lon"}


def point_layer(name: str, color: str, size: int, opacity: float, *, ref: str = "", route: bool = False) -> dict:
    style = {"size": {"fixed": size}, "color": {"fixed": color}, "opacity": opacity}
    if not route:
        style["symbol"] = {"mode": "fixed", "fixed": "img/icons/marker/circle.svg"}
    layer = {
        "type": "route" if route else "markers",
        "name": name,
        "config": {"style": style},
        "location": COORDINATES,
        "tooltip": not route,
    }
    if ref:
        layer["filterData"] = {"id": "byRefId", "options": ref}
    return layer


def geomap_options(*layers: dict, fit: bool = False) -> dict:
    view = {"id": "coords", "lat": 40.72, "lon": -73.94, "zoom": 11}
    if fit:
        view.update(id="fit", allLayers=True, zoom=14, padding=12)
    return {
        "view": view,
        "controls": {
            "showZoom": True,
            "mouseWheelZoom": False,
            "showAttribution": True,
            "showScale": True,
        },
        "basemap": {"type": "default", "name": "Hailpath LION", "config": {}},
        "layers": list(layers),
    }

# ClickHouse plugin: format 0 = time series, 1 = table (stat/table/geomap).
FMT_TS, FMT_TABLE = 0, 1


def target(sql: str, ref: str = "A", timeseries: bool = False) -> dict:
    return {
        "datasource": DS,
        "editorType": "sql",
        "format": FMT_TS if timeseries else FMT_TABLE,
        "queryType": "timeseries" if timeseries else "table",
        "rawSql": sql.strip() + "\n",
        "refId": ref,
        "pluginVersion": PLUGIN,
    }


def panel(
    pid: int,
    title: str,
    ptype: str,
    sql: str | list[dict],
    x: int,
    y: int,
    w: int,
    h: int,
    timeseries: bool = False,
    extra: dict | None = None,
    description: str = "",
) -> dict:
    p = {
        "id": pid,
        "title": title,
        "type": ptype,
        "datasource": DS,
        "description": description,
        "gridPos": {"h": h, "w": w, "x": x, "y": y},
        "targets": [target(sql, timeseries=timeseries)] if isinstance(sql, str) else sql,
        "fieldConfig": {"defaults": {}, "overrides": []},
        "options": {},
    }
    if extra:
        p.update(extra)
    return p


# A KPI is read as "is this number where it should be", so it ships with the
# band it is judged against rather than as a bare figure. The thresholds are
# the operating targets this project states, not decoration: steps are read
# bottom-up by Grafana, and the first step's value is always null.
def fields(unit: str, *, decimals: int | None = None, steps: list | None = None,
           minimum: float | None = None, maximum: float | None = None) -> dict:
    defaults: dict = {"unit": unit}
    if decimals is not None:
        defaults["decimals"] = decimals
    if minimum is not None:
        defaults["min"] = minimum
    if maximum is not None:
        defaults["max"] = maximum
    if steps is not None:
        defaults["thresholds"] = {"mode": "absolute", "steps": steps}
    return {"fieldConfig": {"defaults": defaults, "overrides": []}}


def bands(*pairs: tuple[str, float | None]) -> list[dict]:
    return [{"color": colour, "value": value} for colour, value in pairs]


# Higher is better: red below the first bound, green above the last.
def good_high(warn: float, good: float) -> list[dict]:
    return bands(("red", None), ("yellow", warn), ("green", good))


# Lower is better - a cancellation rate, a wait, an error.
def good_low(warn: float, bad: float) -> list[dict]:
    return bands(("green", None), ("yellow", warn), ("red", bad))


def line(unit: str, *, decimals: int | None = None, steps: list | None = None,
         minimum: float | None = None, maximum: float | None = None,
         legend: bool = True) -> dict:
    """A charted series with the unit it is measured in.

    Every charting panel states one. A utilization drawn as 0.42 instead of
    42%, a duration as 900 instead of 15 min, or revenue as 12045 instead of
    $12,045 is the chart making the reader do the conversion - and doing it
    differently on every panel.
    """
    config = fields(unit, decimals=decimals, steps=steps, minimum=minimum, maximum=maximum)
    config["fieldConfig"]["defaults"]["custom"] = {
        "drawStyle": "line",
        "lineWidth": 2,
        "fillOpacity": 10 if legend is False else 0,
    }
    config["options"] = {
        "legend": {"showLegend": legend, "displayMode": "list", "placement": "bottom"},
        "tooltip": {"mode": "multi" if legend else "single"},
    }
    return config


# Colour follows the outcome, never its rank in the result, so a zone filter
# that drops a series cannot repaint the ones that survive. Completed is the
# only good outcome; the three failures are graded by how much of the
# platform's promise was already spent when they happened.
OUTCOME_COLOURS = {
    "completed": "green",
    "cancelled_by_passenger": "yellow",
    "cancelled_by_driver": "orange",
    "no_driver_found": "red",
}


def by_name(colours: dict[str, str]) -> list[dict]:
    return [
        {
            "matcher": {"id": "byName", "options": name},
            "properties": [{"id": "color", "value": {"mode": "fixed", "fixedColor": colour}}],
        }
        for name, colour in colours.items()
    ]


def outcome_overrides() -> list[dict]:
    return [
        {
            "matcher": {"id": "byRegexp", "options": f"/^(?:events )?{name}$/"},
            "properties": [
                {"id": "displayName", "value": name.replace("_", " ").capitalize()},
                {"id": "color", "value": {"mode": "fixed", "fixedColor": color}},
            ],
        }
        for name, color in OUTCOME_COLOURS.items()
    ]


def field_overrides(columns: dict[str, dict], *, empty: str = "—") -> dict:
    return {
        "defaults": {"noValue": empty},
        "overrides": [
            {
                "matcher": {"id": "byName", "options": column},
                "properties": [{"id": key, "value": value} for key, value in settings.items()],
            }
            for column, settings in columns.items()
        ],
    }


def link(label: str, dashboard: str, variable: str) -> list[dict]:
    return [{"title": label, "url": f"/d/{dashboard}?var-{variable}=${{__value.raw}}"}]


STACKED_BARS = {
    "drawStyle": "bars",
    "fillOpacity": 80,
    "lineWidth": 0,
    "stacking": {"mode": "normal", "group": "A"},
}


STAT = {
    "options": {
        "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
        "colorMode": "value",
        "graphMode": "area",
        "justifyMode": "auto",
        "orientation": "auto",
        "textMode": "auto",
    }
}


def stat(pid, title, sql, x, y, w, h, *, unit, steps, decimals=2, description=""):
    """One number with the band it is judged against, and its own sparkline."""
    p = panel(pid, title, "stat", sql, x, y, w, h, description=description)
    p.update(STAT)
    p.update(fields(unit, decimals=decimals, steps=steps))
    return p


def qvar(name: str, label: str, sql: str) -> dict:
    return {
        "name": name,
        "label": label,
        "type": "query",
        "datasource": DS,
        "definition": sql,
        "query": sql,
        "refresh": 2,
        "sort": 1,
        "includeAll": False,
        "multi": False,
        "current": {},
        "hide": 0,
        "regex": "",
        "skipUrlSync": False,
        "options": [],
    }


def dashboard(
    *,
    uid: str,
    title: str,
    tags: list[str],
    time_from: str,
    refresh: str,
    panels: list[dict],
    templating: list[dict] | None = None,
    description: str = "",
    live: bool = False,
    timezone: str = "America/New_York",
) -> dict:
    return {
        "uid": uid,
        "title": title,
        "description": description,
        "tags": tags,
        "timezone": timezone,
        "schemaVersion": 39,
        "version": 11,
        "refresh": refresh,
        "liveNow": live,
        "editable": False,
        "graphTooltip": 1,
        "time": {"from": time_from, "to": "now"},
        "timepicker": {},
        "templating": {"list": templating or []},
        "annotations": {"list": []},
        "panels": panels,
        "links": [
            {"title": "Live ops", "type": "link", "url": "/d/hailpath-live-ops", "keepTime": True},
            {"title": "Driver", "type": "link", "url": "/d/hailpath-driver", "keepTime": True},
            {"title": "Trip", "type": "link", "url": "/d/hailpath-trip", "keepTime": True},
            {"title": "City", "type": "link", "url": "/d/hailpath-city", "keepTime": True},
            {"title": "History", "type": "link", "url": "/d/hailpath-history", "keepTime": True},
            {"title": "Marketplace", "type": "link", "url": "/d/hailpath-marketplace", "keepTime": True},
        ],
    }


# ---------------------------------------------------------------------------
# Live ops
# ---------------------------------------------------------------------------

OPEN_STATUSES = (
    "'requested', 'matched', 'accepted', 'en_route_pickup', 'arrived', 'in_progress'"
)

FLEET_MAP_STATES = (
    ("A", "idle", "Available", "#627887", 2, 0.48),
    ("B", "en_route_pickup", "Heading to pickup", "#b76a13", 4, 0.9),
    ("C", "on_trip", "Carrying a rider", "#0b658f", 4, 0.92),
)
FLEET_MAP_SQL = """
SELECT driver_id, lat, lon, status, event_time AS last_seen
FROM hailpath.driver_last_known FINAL
WHERE status = '{status}' AND event_time >= now() - INTERVAL 2 MINUTE
"""

LIVE_OPS = dashboard(
    uid="hailpath-live-ops",
    title="Hailpath / Live operations",
    description="Watch current rides, locate the fleet, and spot delayed warehouse updates.",
    tags=["hailpath", "live"],
    time_from="now-15m",
    refresh="30s",
    live=True,
    timezone="UTC",
    panels=[
        panel(
            1,
            "Open trips by last status",
            "stat",
            f"""
SELECT replaceAll(toString(status), '_', ' ') AS status, trips
FROM (
    SELECT status, count() AS trips
    FROM hailpath.trip_last_status FINAL
    WHERE status IN ({OPEN_STATUSES})
    GROUP BY status
)
ORDER BY status
""",
            0, 0, 16, 5,
            description="One count per open trip stage from the latest warehouse state.",
            extra={
                "options": {
                    "reduceOptions": {"calcs": ["lastNotNull"], "fields": "trips", "values": True},
                    "colorMode": "none",
                    "graphMode": "none",
                    "justifyMode": "auto",
                    "orientation": "auto",
                    "textMode": "auto",
                }
            },
        ),
        panel(
            2,
            "Trip lag",
            "stat",
            """
SELECT dateDiff('second', maxOrNull(event_time), now()) AS lag_s
FROM hailpath.trip_events
""",
            16, 0, 4, 5,
            description="Seconds since the newest warehouse trip event. Red at two minutes.",
            extra={
                "fieldConfig": {
                    "defaults": {
                        "unit": "s",
                        "thresholds": {
                            "mode": "absolute",
                            "steps": [
                                {"color": "green", "value": None},
                                {"color": "yellow", "value": 30},
                                {"color": "red", "value": 120},
                            ],
                        },
                    },
                    "overrides": [],
                }
            },
        ),
        panel(
            3,
            "Fleet lag",
            "stat",
            """
SELECT dateDiff('second', maxOrNull(event_time), now()) AS lag_s
FROM hailpath.driver_last_known
""",
            20, 0, 4, 5,
            description="Seconds since the newest warehouse position. Red at two minutes.",
            extra={
                "fieldConfig": {
                    "defaults": {
                        "unit": "s",
                        "thresholds": {
                            "mode": "absolute",
                            "steps": [
                                {"color": "green", "value": None},
                                {"color": "yellow", "value": 30},
                                {"color": "red", "value": 120},
                            ],
                        },
                    },
                    "overrides": [],
                }
            },
        ),
        panel(
            4,
            "Trip events per minute",
            "timeseries",
            """
SELECT
    $__timeInterval(event_time) AS time,
    count() AS events
FROM hailpath.trip_events
WHERE $__timeFilter(event_time)
GROUP BY time
ORDER BY time
""",
            0, 33, 12, 8,
            timeseries=True,
            description=(
                "Trip events reaching the warehouse per minute. Compare with trip event age during quiet periods."
            ),
            extra=line("short", legend=False),
        ),
        panel(
            5,
            "Driver positions per minute",
            "timeseries",
            """
SELECT
    $__timeInterval(event_time) AS time,
    count() AS events
FROM hailpath.driver_positions
WHERE $__timeFilter(event_time)
GROUP BY time
ORDER BY time
""",
            12, 33, 12, 8,
            timeseries=True,
            description=(
                "The heaviest stream in the stack, and the first place a "
                "stalled fleet or a stalled sink shows."
            ),
            extra=line("short", legend=False),
        ),
        panel(
            6,
            "Trip outcomes per minute",
            "timeseries",
            """
SELECT
    $__timeInterval(event_time) AS time,
    status,
    count() AS events
FROM hailpath.trip_events FINAL
WHERE $__timeFilter(event_time)
  AND status IN ('completed', 'no_driver_found', 'cancelled_by_passenger', 'cancelled_by_driver')
GROUP BY time, status
ORDER BY time
""",
            17, 12, 7, 10,
            timeseries=True,
            description=(
                "Counts completed trips, unmatched requests, and cancellations in the selected window."
            ),
            extra={
                "fieldConfig": {
                    "defaults": {"unit": "short", "custom": STACKED_BARS},
                    "overrides": outcome_overrides(),
                },
                "options": {
                    "legend": {"showLegend": True, "displayMode": "list", "placement": "bottom"},
                    "tooltip": {"mode": "multi", "sort": "desc"},
                },
            },
        ),
        panel(
            7,
            "Last driver positions",
            "geomap",
            [target(FLEET_MAP_SQL.format(status=status), ref=ref) for ref, status, *_ in FLEET_MAP_STATES],
            0, 5, 17, 17,
            description="One point per online driver with telemetry from the last two minutes. Use the legend to read fleet state.",
            extra={"options": geomap_options(*(
                point_layer(label, color, size, opacity, ref=ref)
                for ref, _, label, color, size, opacity in FLEET_MAP_STATES
            ))},
        ),
        panel(
            8,
            "In-progress trips",
            "table",
            """
SELECT
    trip_id,
    driver_id,
    rider_id,
    pickup_zone_id AS pickup_zone,
    dropoff_zone_id AS dropoff_zone,
    predicted_duration_s AS predicted_s,
    fare_estimate,
    event_time AS last_event
FROM hailpath.trip_last_status FINAL
WHERE status = 'in_progress'
ORDER BY event_time DESC
LIMIT 8
""",
            0, 22, 24, 11,
            description="Eight active rides with the most recent lifecycle events. Select a trip or driver to inspect it.",
            extra={"fieldConfig": field_overrides({
                "trip_id": {"displayName": "Trip", "links": link("Open trip", "hailpath-trip", "trip_id")},
                "driver_id": {"displayName": "Driver", "links": link("Open driver", "hailpath-driver", "driver_id")},
                "rider_id": {"displayName": "Rider"},
                "pickup_zone": {"displayName": "Pickup zone"},
                "dropoff_zone": {"displayName": "Drop-off zone"},
                "predicted_s": {"displayName": "Predicted ride", "unit": "s"},
                "fare_estimate": {"displayName": "Fare estimate", "unit": "currencyUSD", "decimals": 2},
                "last_event": {"displayName": "Last event"},
            })},
        ),
        panel(
            9,
            "Drivers by last status",
            "table",
            """
SELECT status, count() AS drivers
FROM hailpath.driver_last_known FINAL
GROUP BY status
LIMIT 4
""",
            17, 5, 7, 7,
            description="One row per fleet state from the latest recorded position.",
            extra={"fieldConfig": field_overrides({
                "status": {"displayName": "Fleet state"},
                "drivers": {"displayName": "Drivers", "unit": "short", "decimals": 0},
            })},
        ),
    ],
)

# ---------------------------------------------------------------------------
# Driver inspector
# ---------------------------------------------------------------------------

DRIVER = dashboard(
    uid="hailpath-driver",
    title="Hailpath / Driver inspector",
    description="Inspect one driver's last reported state, observed path, speed, and busy time.",
    tags=["hailpath", "live", "driver"],
    time_from="now-3h",
    refresh="10s",
    live=True,
    templating=[
        qvar(
            "driver_id",
            "Driver",
            "SELECT DISTINCT toString(driver_id) FROM hailpath.driver_last_known "
            "ORDER BY 1 LIMIT 500",
        )
    ],
    panels=[
        panel(
            1,
            "Latest driver report",
            "stat",
            """
SELECT
    if(event_time < now() - INTERVAL 2 MINUTE, 'Stale', toString(status)) AS status,
    lat,
    lon,
    speed_kmh,
    trip_id,
    dateDiff('second', event_time, now()) AS age_s
FROM hailpath.driver_last_known FINAL
WHERE driver_id = '${driver_id}'
""",
            0, 0, 24, 5,
            description="The latest position state is labelled stale after two minutes without a new report.",
            extra={
                "options": {
                    "reduceOptions": {"calcs": ["lastNotNull"], "fields": "/^(status|speed_kmh|trip_id|age_s)$/"},
                    "colorMode": "none", "graphMode": "none",
                },
                "fieldConfig": field_overrides({
                    "status": {"displayName": "Reported state"},
                    "speed_kmh": {"displayName": "Reported speed", "unit": "velocitykmh", "decimals": 1},
                    "trip_id": {"displayName": "Trip", "unit": "none", "links": link("Open trip", "hailpath-trip", "trip_id")},
                    "age_s": {"displayName": "Report age", "unit": "s", "decimals": 0},
                }, empty="No report"),
            },
        ),
        panel(
            2,
            "Map trail",
            "geomap",
            """
SELECT event_time, lat, lon, status, speed_kmh, trip_id
FROM hailpath.driver_positions
WHERE driver_id = '${driver_id}'
  AND $__timeFilter(event_time)
ORDER BY event_time
""",
            0, 5, 15, 17,
            description="Driver positions within the selected time range. Gaps remain unconnected.",
            extra={"options": geomap_options(point_layer("Driver samples", "#0b658f", 3, 0.82), fit=True)},
        ),
        panel(
            3,
            "Recent driver reports",
            "table",
            """
SELECT event_time, status, speed_kmh, heading_deg, zone_id, trip_id, lat, lon
FROM hailpath.driver_positions
WHERE driver_id = '${driver_id}'
  AND $__timeFilter(event_time)
ORDER BY event_time DESC
LIMIT 8
""",
            0, 22, 24, 11,
            extra={"fieldConfig": field_overrides({
                "event_time": {"displayName": "Observed at"},
                "status": {"displayName": "State"},
                "speed_kmh": {"displayName": "Speed", "unit": "velocitykmh", "decimals": 1},
                "heading_deg": {"displayName": "Heading", "unit": "degree"},
                "zone_id": {"displayName": "Zone"},
                "trip_id": {"displayName": "Trip", "unit": "none", "links": link("Open trip", "hailpath-trip", "trip_id")},
                "lat": {"displayName": "Latitude", "decimals": 4},
                "lon": {"displayName": "Longitude", "decimals": 4},
            })},
        ),
        panel(
            4,
            "Speed",
            "timeseries",
            """
SELECT event_time AS time, speed_kmh
FROM hailpath.driver_positions
WHERE driver_id = '${driver_id}'
  AND $__timeFilter(event_time)
ORDER BY time
""",
            15, 5, 9, 8,
            timeseries=True,
            description="Straight from the device, as reported.",
            extra=line("velocitykmh", decimals=1, legend=False),
        ),
        panel(
            5,
            "Hourly utilization (busy / online ticks)",
            "timeseries",
            """
SELECT
    hour AS time,
    sumIf(ticks, status = 'on_trip') / sum(ticks) AS utilization
FROM (
    SELECT hour, driver_id, status, uniqExactMerge(tick_state) AS ticks
    FROM hailpath.driver_utilization_hourly
    WHERE driver_id = '${driver_id}' AND $__timeFilter(hour)
    GROUP BY hour, driver_id, status
)
GROUP BY hour
ORDER BY time
""",
            15, 13, 9, 9,
            timeseries=True,
            description=(
                "Ticks spent on a trip out of ticks spent online. A share, so "
                "it is drawn as one - 0.42 is 42% of this driver's shift. "
                "h-bootstrap writes driver positions only along trip paths "
                "and only as on_trip, so the history has no idle telemetry "
                "and this reads 100% across the seeded window, then drops "
                "to the live figure. The cliff is the seam between seeded "
                "and live, not a collapse in efficiency."
            ),
            extra=line("percentunit", decimals=1, minimum=0, maximum=1,
                       steps=good_high(0.35, 0.55), legend=False),
        ),
    ],
)

# ---------------------------------------------------------------------------
# Trip / rider inspector
# ---------------------------------------------------------------------------

TRIP = dashboard(
    uid="hailpath-trip",
    title="Hailpath / Trip inspector",
    description="Follow one ride from request to outcome and compare the completed fare and duration with the quote.",
    tags=["hailpath", "live", "trip"],
    time_from="now-6h",
    refresh="10s",
    live=True,
    templating=[
        qvar(
            "trip_id",
            "Trip",
            "SELECT DISTINCT toString(trip_id) FROM hailpath.trip_events "
            "WHERE event_time >= now() - INTERVAL 2 HOUR ORDER BY 1 DESC LIMIT 500",
        )
    ],
    panels=[
        panel(
            1,
            "Trip lifecycle",
            "table",
            """
SELECT
    event_time,
    status,
    driver_id,
    rider_id,
    pickup_zone_id,
    dropoff_zone_id,
    route_km,
    predicted_duration_s,
    actual_duration_s,
    duration_delta_s,
    surge_multiplier,
    hotspot_score,
    is_hotspot_trip,
    fare_estimate,
    fare_final
FROM hailpath.trip_events FINAL
WHERE trip_id = '${trip_id}'
ORDER BY event_time
LIMIT 12
""",
            0, 15, 24, 16,
            description="Timeline for the selected trip. Fields appear as the trip progresses.",
            extra={"fieldConfig": field_overrides({
                "event_time": {"displayName": "Event time", "custom.width": 175},
                "status": {"displayName": "Stage", "custom.width": 165},
                "driver_id": {"displayName": "Driver", "custom.width": 75, "unit": "none", "links": link("Open driver", "hailpath-driver", "driver_id")},
                "rider_id": {"displayName": "Rider", "custom.width": 75},
                "pickup_zone_id": {"displayName": "Pickup zone", "custom.width": 100},
                "dropoff_zone_id": {"displayName": "Drop-off zone", "custom.width": 110},
                "route_km": {"displayName": "Route", "unit": "lengthkm", "decimals": 2, "custom.width": 90},
                "surge_multiplier": {"displayName": "Surge", "decimals": 2, "custom.width": 75},
                "predicted_duration_s": {"custom.hidden": True},
                "actual_duration_s": {"custom.hidden": True},
                "duration_delta_s": {"custom.hidden": True},
                "hotspot_score": {"custom.hidden": True},
                "is_hotspot_trip": {"custom.hidden": True},
                "fare_estimate": {"custom.hidden": True},
                "fare_final": {"custom.hidden": True},
            })},
        ),
        panel(
            2,
            "Rider GPS trail",
            "geomap",
            """
SELECT event_time, lat, lon, accuracy_m, zone_id
FROM hailpath.rider_positions FINAL
WHERE trip_id = '${trip_id}'
ORDER BY event_time
""",
            0, 0, 15, 15,
            description="The trail appears after the rider's first GPS sample. It connects observed points in time order.",
            extra={"options": geomap_options(
                point_layer("Observed trip path", "#0b658f", 3, 0.92, route=True),
                point_layer("Rider samples", "#0b658f", 2, 0.65),
                fit=True,
            )},
        ),
        panel(
            3,
            "Completed ride summary",
            "stat",
            """
SELECT
    if(count() > 0, 'Completed', 'No completed ride') AS ride_state,
    argMaxOrNull(predicted_duration_s, event_time) AS predicted_duration_s,
    argMaxOrNull(actual_duration_s, event_time) AS actual_duration_s,
    argMaxOrNull(duration_delta_s, event_time) AS duration_delta_s,
    argMaxOrNull(fare_estimate, event_time) AS fare_estimate,
    argMaxOrNull(fare_final, event_time) AS fare_final
FROM hailpath.trip_events FINAL
WHERE trip_id = '${trip_id}'
  AND status = 'completed'
""",
            15, 0, 9, 15,
            description="Duration difference is actual minus predicted. Values appear after completion.",
            extra={
                "options": {
                    "reduceOptions": {"calcs": ["lastNotNull"], "fields": "/.*/", "values": False},
                    "colorMode": "none", "graphMode": "none", "orientation": "horizontal",
                    "text": {"titleSize": 14, "valueSize": 24},
                },
                "fieldConfig": field_overrides({
                    "ride_state": {"displayName": "Summary status"},
                    "predicted_duration_s": {"displayName": "Predicted duration", "unit": "suffix: s", "decimals": 0},
                    "actual_duration_s": {"displayName": "Actual duration", "unit": "suffix: s", "decimals": 0},
                    "duration_delta_s": {"displayName": "Duration difference", "unit": "suffix: s", "decimals": 0},
                    "fare_estimate": {"displayName": "Fare estimate", "unit": "currencyUSD", "decimals": 2},
                    "fare_final": {"displayName": "Final fare", "unit": "currencyUSD", "decimals": 2},
                }),
            },
        ),
    ],
)

# ---------------------------------------------------------------------------
# City now
# ---------------------------------------------------------------------------

CITY = dashboard(
    uid="hailpath-city",
    title="Hailpath / City now",
    description="Zone demand, surge, congestion. Scores near 0 at the small seed are expected.",
    tags=["hailpath", "live", "city"],
    time_from="now-3h",
    refresh="30s",
    live=True,
    templating=[
        qvar(
            "zone_id",
            "Zone",
            "SELECT DISTINCT toString(zone_id) FROM hailpath.hotspot_history "
            "WHERE computed_at >= now() - INTERVAL 1 HOUR ORDER BY 1 LIMIT 300",
        )
    ],
    panels=[
        panel(
            1,
            "Latest demand by zone",
            "table",
            """
SELECT
    zone_id,
    demand_score,
    open_requests,
    available_drivers,
    surge_multiplier,
    period,
    last_computed
FROM (
    SELECT
        zone_id,
        argMax(demand_score, computed_at) AS demand_score,
        argMax(open_requests, computed_at) AS open_requests,
        argMax(available_drivers, computed_at) AS available_drivers,
        argMax(surge_multiplier, computed_at) AS surge_multiplier,
        argMax(period, computed_at) AS period,
        max(computed_at) AS last_computed
    FROM hailpath.hotspot_history
    WHERE computed_at >= now() - INTERVAL 10 MINUTE
    GROUP BY zone_id
) AS latest
ORDER BY demand_score DESC
LIMIT 15
""",
            0, 0, 24, 21,
        ),
        panel(
            2,
            "Demand score, and the surge it sets (selected zone)",
            "timeseries",
            """
SELECT computed_at AS time, demand_score, surge_multiplier
FROM hailpath.hotspot_history
WHERE zone_id = '${zone_id}'
  AND $__timeFilter(computed_at)
ORDER BY time
""",
            0, 21, 12, 8,
            timeseries=True,
            description=(
                "Both are dimensionless, which is the only reason they share "
                "an axis: the score is roughly 0..1 and the multiplier starts "
                "at 1.0. The pair is the point - surge is derived from the "
                "score, so the two lines moving apart means the derivation is "
                "stale, not that demand changed."
            ),
            extra=line("short", decimals=2),
        ),
        panel(
            3,
            "Open requests vs free drivers (selected zone)",
            "timeseries",
            """
SELECT computed_at AS time, open_requests, available_drivers
FROM hailpath.hotspot_history
WHERE zone_id = '${zone_id}'
  AND $__timeFilter(computed_at)
ORDER BY time
""",
            12, 21, 12, 8,
            timeseries=True,
            description=(
                "Both are counts of the same kind of thing, so one axis is "
                "honest. The gap between them is the imbalance surge exists "
                "to close."
            ),
            extra=line("short"),
        ),
        panel(
            4,
            "Congestion factor (selected zone)",
            "timeseries",
            """
SELECT computed_at AS time, congestion_factor
FROM hailpath.segment_traffic_history
WHERE zone_id = '${zone_id}'
  AND $__timeFilter(computed_at)
ORDER BY time
""",
            0, 29, 12, 8,
            timeseries=True,
            description=(
                "1.0 is free-flow and higher is slower. Split from the sample "
                "counts below: a factor that lives between 1 and 2 is a flat "
                "line at the bottom of a chart scaled to hundreds of samples."
            ),
            extra=line("short", decimals=3, minimum=0.9, legend=False),
        ),
        panel(
            5,
            "How much evidence that factor rests on (selected zone)",
            "timeseries",
            """
SELECT computed_at AS time, speed_samples, segments_updated
FROM hailpath.segment_traffic_history
WHERE zone_id = '${zone_id}'
  AND $__timeFilter(computed_at)
ORDER BY time
""",
            12, 29, 12, 8,
            timeseries=True,
            description=(
                "Real position reports behind each reading, and the road "
                "segments it was applied to. A congestion factor computed "
                "from three samples is a guess with a decimal point."
            ),
            extra=line("short"),
        ),
    ],
)

# ---------------------------------------------------------------------------
# Historical / analytical from ClickHouse rollups
# ---------------------------------------------------------------------------

HISTORY = dashboard(
    uid="hailpath-history",
    title="Hailpath / ClickHouse history",
    description=(
        "Hourly and daily rollups. SummingMergeTree panels use sum(); "
        "percentiles use quantileMerge(); distinct counts use uniqMerge()."
    ),
    tags=["hailpath", "history"],
    time_from="now-7d",
    refresh="1m",
    live=False,
    panels=[
        panel(
            1,
            "Completed trips (hourly)",
            "timeseries",
            """
SELECT
    hour AS time,
    sum(completed_trips) AS completed_trips
FROM hailpath.trip_stats_hourly
WHERE $__timeFilter(hour)
GROUP BY hour
ORDER BY time
""",
            0, 0, 12, 8,
            timeseries=True,
            description=(
                "Volume, on its own axis. This chart used to carry revenue "
                "beside it - a count and an amount of money, one in the "
                "thousands and one in the tens of thousands, sharing a scale "
                "that made the smaller one a flat line along the bottom."
            ),
            extra=line("short", legend=False),
        ),
        panel(
            2,
            "Revenue (hourly)",
            "timeseries",
            """
SELECT
    hour AS time,
    sum(revenue) AS revenue
FROM hailpath.trip_stats_hourly
WHERE $__timeFilter(hour)
GROUP BY hour
ORDER BY time
""",
            12, 0, 12, 8,
            timeseries=True,
            description=(
                "The same hours, measured in money. Summed from Decimal64(2), "
                "so it reconciles against Postgres rather than carrying a "
                "float tail."
            ),
            extra=line("currencyUSD", decimals=2, legend=False),
        ),
        panel(
            3,
            "Completed trips (daily, sum)",
            "timeseries",
            """
SELECT
    toDateTime(day) AS time,
    sum(completed_trips) AS completed_trips
FROM hailpath.trip_stats_daily
WHERE day >= toDate($__fromTime) AND day <= toDate($__toTime)
GROUP BY day
ORDER BY time
""",
            0, 8, 12, 8,
            timeseries=True,
            description="The same measure a day at a time, for the weekly shape.",
            extra=line("short", legend=False),
        ),
        panel(
            4,
            "Revenue (daily, sum)",
            "timeseries",
            """
SELECT
    toDateTime(day) AS time,
    sum(revenue) AS revenue
FROM hailpath.trip_stats_daily
WHERE day >= toDate($__fromTime) AND day <= toDate($__toTime)
GROUP BY day
ORDER BY time
""",
            12, 8, 12, 8,
            timeseries=True,
            description="Rolled up from the hourly table, not recomputed from raw events.",
            extra=line("currencyUSD", decimals=2, legend=False),
        ),
        panel(
            5,
            "Trip duration p50 / p95 (quantileMerge)",
            "timeseries",
            """
SELECT
    hour AS time,
    quantileMerge(0.5)(p50_state) AS p50_s,
    quantileMerge(0.95)(p95_state) AS p95_s
FROM hailpath.trip_duration_percentiles_hourly
WHERE $__timeFilter(hour)
GROUP BY hour
ORDER BY time
""",
            0, 16, 12, 8,
            timeseries=True,
            description=(
                "Both percentiles are seconds, which is the only reason they "
                "share an axis. quantileMerge, never quantile: the stored "
                "column is an aggregate state, not a number."
            ),
            extra=line("s"),
        ),
        panel(
            6,
            "Driver utilization (busy / online ticks, sum)",
            "timeseries",
            """
SELECT
    hour AS time,
    sumIf(ticks, status = 'on_trip') / sum(ticks) AS utilization
FROM (
    SELECT hour, driver_id, status, uniqExactMerge(tick_state) AS ticks
    FROM hailpath.driver_utilization_hourly
    WHERE $__timeFilter(hour)
    GROUP BY hour, driver_id, status
)
GROUP BY hour
ORDER BY time
""",
            12, 16, 12, 8,
            timeseries=True,
            description=(
                "Fleet-wide share of online GPS ticks spent on a trip. "
                "Counts unique ticks per driver and status, then divides "
                "fleet totals. "
                "h-bootstrap writes driver positions only along trip paths "
                "and only as on_trip, so the history has no idle telemetry "
                "and this reads 100% across the seeded window, then drops "
                "to the live figure. The cliff is the seam between seeded "
                "and live, not a collapse in efficiency."
            ),
            extra=line("percentunit", decimals=1, minimum=0, maximum=1,
                       steps=good_high(0.35, 0.55), legend=False),
        ),
        panel(
            7,
            "Distinct drivers and riders (uniqMerge)",
            "timeseries",
            """
SELECT
    hour AS time,
    uniqMerge(driver_state) AS drivers,
    uniqMerge(rider_state) AS riders
FROM hailpath.active_entities_hourly
WHERE $__timeFilter(hour)
GROUP BY hour
ORDER BY time
""",
            0, 24, 12, 8,
            timeseries=True,
            description=(
                "Two counts of people, so one axis. uniqMerge, because the "
                "stored column is a sketch: adding two hours' counts would "
                "double anyone who rode in both."
            ),
            extra=line("short"),
        ),
        panel(
            8,
            "Overrun share of completed trips (hourly, sum)",
            "timeseries",
            """
SELECT
    hour AS time,
    sum(overrun_trips) / sum(completed_trips) AS overrun_share
FROM hailpath.trip_stats_hourly
WHERE $__timeFilter(hour)
GROUP BY hour
HAVING sum(completed_trips) > 0
ORDER BY time
""",
            12, 24, 12, 8,
            timeseries=True,
            description=(
                "Trips that took longer than the route promised, as a share "
                "of trips completed. How often the promise was wrong; the "
                "Marketplace dashboard charts by how much."
            ),
            extra=line("percentunit", decimals=1, minimum=0, maximum=1,
                       steps=good_low(0.35, 0.55), legend=False),
        ),
        panel(
            9,
            "Top pickup zones today (daily rollup, sum)",
            "table",
            """
SELECT
    pickup_zone_id,
    sum(completed_trips) AS completed_trips,
    sum(revenue) AS revenue,
    sum(route_km_total) AS route_km
FROM hailpath.trip_stats_daily
WHERE day = today()
GROUP BY pickup_zone_id
ORDER BY completed_trips DESC
LIMIT 15
""",
            0, 32, 24, 20,
        ),
        panel(
            10,
            "Origin-destination (daily, sum)",
            "table",
            """
SELECT
    pickup_zone_id,
    dropoff_zone_id,
    sum(completed_trips) AS completed_trips,
    sum(revenue) AS revenue
FROM hailpath.od_matrix_daily
WHERE day = today()
GROUP BY pickup_zone_id, dropoff_zone_id
ORDER BY completed_trips DESC
LIMIT 15
""",
            0, 52, 24, 20,
        ),
    ],
)



# ---------------------------------------------------------------------------
# Marketplace
#
# The five dashboards before this one answer "is the platform running":
# live ops, the driver and trip inspectors, the city, and the rollups. None
# of them answers "is the marketplace working", which is a different
# question with its own numbers - a platform can have every service healthy
# and still fail three riders in ten.
#
# Two rules hold across every panel here, and check-dashboards.py enforces
# both:
#
#   Every rate is sum(x) / sum(y), never avg(rate). The tables underneath
#   are SummingMergeTree: a row is a partial sum until a merge that may not
#   have happened yet, so an average over rows is an average over an
#   arbitrary grouping. Summing first and dividing once is the only spelling
#   that is correct at every merge state.
#
#   No panel puts two different scales on one chart. Trips and revenue, or a
#   rate and a count, are two charts - the smaller series is invisible
#   otherwise, and a second y-axis just moves the lie.
# ---------------------------------------------------------------------------

MARKETPLACE = dashboard(
    uid="hailpath-marketplace",
    title="Hailpath / Marketplace",
    description=(
        "Fulfilment, cancellations, the matching funnel, take rate and ETA "
        "accuracy. Every rate is sum()/sum() over the rollups, never an "
        "average of rates."
    ),
    tags=["hailpath", "marketplace"],
    time_from="now-24h",
    refresh="1m",
    live=False,
    panels=[
        stat(
            1,
            "Fulfilment rate",
            """
SELECT sum(completed) / sum(trips_ended) AS fulfilment_rate
FROM hailpath.fulfilment_hourly
WHERE $__timeFilter(hour)
HAVING sum(trips_ended) > 0
""",
            0, 0, 6, 5,
            unit="percentunit",
            steps=good_high(0.80, 0.90),
            description=(
                "Completed trips as a share of every request that reached an "
                "ending, bucketed on when the ride was ASKED for. This is the "
                "one number that counts requests nobody served - every other "
                "rollup in this warehouse filters status = 'completed' and so "
                "cannot see them."
            ),
        ),
        stat(
            2,
            "Cancellation rate",
            """
SELECT
    (sum(cancelled_by_passenger) + sum(cancelled_by_driver)) / sum(trips_ended)
        AS cancellation_rate
FROM hailpath.fulfilment_hourly
WHERE $__timeFilter(hour)
HAVING sum(trips_ended) > 0
""",
            6, 0, 6, 5,
            unit="percentunit",
            steps=good_low(0.10, 0.20),
            description=(
                "Both sides together. A trip that ended because nobody could "
                "be found is NOT a cancellation - it is counted separately, "
                "because the fix for it is supply, not behaviour."
            ),
        ),
        stat(
            3,
            "Driver acceptance rate",
            """
SELECT sum(offers_accepted) / sum(offers_made) AS acceptance_rate
FROM hailpath.dispatch_funnel_hourly
WHERE $__timeFilter(hour)
HAVING sum(offers_made) > 0
""",
            12, 0, 6, 5,
            unit="percentunit",
            steps=good_high(0.45, 0.60),
            description=(
                "Offers accepted out of offers made. Dispatch offers a ride "
                "to one candidate at a time with a deadline; this number did "
                "not exist while dispatch simply assigned."
            ),
        ),
        stat(
            4,
            "Take rate",
            """
SELECT
    toFloat64(sum(revenue) - sum(payout_total)) / toFloat64(sum(revenue))
        AS take_rate
FROM hailpath.trip_stats_hourly
WHERE $__timeFilter(hour)
HAVING sum(revenue) > 0
""",
            18, 0, 6, 5,
            unit="percentunit",
            steps=good_low(0.25, 0.30),
            description=(
                "What the platform keeps of every fare. Both sums are "
                "Decimal64(2) and exact; the cast to Float64 happens on the "
                "RATIO, never on the money - Decimal divided by Decimal "
                "truncates to the left operand's scale, which would quietly "
                "round the answer to two places."
            ),
        ),
        panel(
            5,
            "Fulfilment rate by hour",
            "timeseries",
            """
SELECT
    hour AS time,
    sum(completed) / sum(trips_ended) AS fulfilment_rate
FROM hailpath.fulfilment_hourly
WHERE $__timeFilter(hour)
GROUP BY hour
HAVING sum(trips_ended) > 0
ORDER BY time
""",
            0, 5, 12, 8,
            timeseries=True,
            description=(
                "One series, so the title names it and no legend box is "
                "needed. The band behind it is the same one the stat above "
                "is judged against."
            ),
            extra={
                "fieldConfig": {
                    "defaults": {
                        "unit": "percentunit",
                        "min": 0,
                        "max": 1,
                        "custom": {"drawStyle": "line", "lineWidth": 2, "fillOpacity": 10},
                        "thresholds": {"mode": "absolute", "steps": good_high(0.80, 0.90)},
                    },
                    "overrides": [],
                },
                "options": {"legend": {"showLegend": False}, "tooltip": {"mode": "single"}},
            },
        ),
        panel(
            6,
            "How every request ended (hourly)",
            "timeseries",
            """
SELECT
    hour AS time,
    sum(completed)               AS completed,
    sum(cancelled_by_passenger)  AS cancelled_by_passenger,
    sum(cancelled_by_driver)     AS cancelled_by_driver,
    sum(no_driver_found)         AS no_driver_found
FROM hailpath.fulfilment_hourly
WHERE $__timeFilter(hour)
GROUP BY hour
ORDER BY time
""",
            12, 5, 12, 8,
            timeseries=True,
            description=(
                "Counts, stacked, so the height is demand and the colours are "
                "what happened to it. Each outcome keeps its colour whatever "
                "else is on the chart."
            ),
            extra={
                "fieldConfig": {
                    "defaults": {"unit": "short", "custom": STACKED_BARS},
                    "overrides": by_name(OUTCOME_COLOURS),
                },
                "options": {
                    "legend": {"showLegend": True, "displayMode": "list", "placement": "bottom"},
                    "tooltip": {"mode": "multi", "sort": "desc"},
                },
            },
        ),
        panel(
            7,
            "Time to match, and rider wait at the kerb",
            "timeseries",
            """
SELECT
    hour AS time,
    sum(match_s_sum) / sum(matched_trips) AS time_to_match_s,
    sum(wait_s_sum)  / sum(waited_trips)  AS rider_wait_s
FROM hailpath.fulfilment_hourly
WHERE $__timeFilter(hour)
GROUP BY hour
HAVING sum(matched_trips) > 0 AND sum(waited_trips) > 0
ORDER BY time
""",
            0, 13, 12, 8,
            timeseries=True,
            description=(
                "Two series on one axis only because both are seconds. Wait "
                "at the kerb is the gap between the driver arriving and the "
                "rider getting in - the measure the 'arrived' state was added "
                "to make answerable, and what a real platform charges a "
                "per-minute wait fee against."
            ),
            extra={
                "fieldConfig": {
                    "defaults": {
                        "unit": "s",
                        "custom": {"drawStyle": "line", "lineWidth": 2, "fillOpacity": 0},
                    },
                    "overrides": by_name({"time_to_match_s": "blue", "rider_wait_s": "purple"}),
                },
                "options": {
                    "legend": {"showLegend": True, "displayMode": "list", "placement": "bottom"},
                    "tooltip": {"mode": "multi"},
                },
            },
        ),
        panel(
            8,
            "Why trips were cancelled",
            "barchart",
            """
SELECT
    cancellation_reason AS reason,
    count() AS trips
FROM hailpath.trip_facts FINAL
WHERE $__timeFilter(event_time)
  AND final_status IN ('cancelled_by_passenger', 'cancelled_by_driver')
  AND cancellation_reason IS NOT NULL
GROUP BY reason
ORDER BY trips DESC
""",
            12, 13, 12, 8,
            description=(
                "Support and analytics need 'the rider never came out' apart "
                "from 'the driver found something better': very different "
                "problems that look identical without the reason. FINAL is "
                "deliberate - trip_facts is a ReplacingMergeTree, so a count "
                "without it is an upper bound until a background merge "
                "collapses older versions of the same trip."
            ),
            extra={
                "fieldConfig": {
                    "defaults": {"unit": "short", "custom": {"fillOpacity": 80, "lineWidth": 0}},
                    "overrides": [],
                },
                "options": {
                    "orientation": "horizontal",
                    "xTickLabelRotation": 0,
                    "legend": {"showLegend": False},
                    "tooltip": {"mode": "single"},
                },
            },
        ),
        panel(
            9,
            "Driver acceptance rate by hour",
            "timeseries",
            """
SELECT
    hour AS time,
    sum(offers_accepted) / sum(offers_made) AS acceptance_rate
FROM hailpath.dispatch_funnel_hourly
WHERE $__timeFilter(hour)
GROUP BY hour
HAVING sum(offers_made) > 0
ORDER BY time
""",
            0, 21, 8, 8,
            timeseries=True,
            description="Offers accepted out of offers made, per hour.",
            extra={
                "fieldConfig": {
                    "defaults": {
                        "unit": "percentunit",
                        "min": 0,
                        "max": 1,
                        "custom": {"drawStyle": "line", "lineWidth": 2, "fillOpacity": 10},
                        "thresholds": {"mode": "absolute", "steps": good_high(0.45, 0.60)},
                    },
                    "overrides": [],
                },
                "options": {"legend": {"showLegend": False}, "tooltip": {"mode": "single"}},
            },
        ),
        panel(
            10,
            "Offers per accepted match",
            "timeseries",
            """
SELECT
    hour AS time,
    sum(offers_made) / sum(offers_accepted) AS offers_per_match
FROM hailpath.dispatch_funnel_hourly
WHERE $__timeFilter(hour)
GROUP BY hour
HAVING sum(offers_accepted) > 0
ORDER BY time
""",
            8, 21, 8, 8,
            timeseries=True,
            description=(
                "How many drivers dispatch had to ask before one took the "
                "ride. Rising means the chain is working harder for the same "
                "trip, which is the earliest visible sign of thin supply - "
                "well before fulfilment falls."
            ),
            extra={
                "fieldConfig": {
                    "defaults": {
                        "unit": "short",
                        "decimals": 2,
                        "min": 0,
                        "custom": {"drawStyle": "line", "lineWidth": 2, "fillOpacity": 10},
                        "thresholds": {"mode": "absolute", "steps": good_low(2.5, 4.0)},
                    },
                    "overrides": [],
                },
                "options": {"legend": {"showLegend": False}, "tooltip": {"mode": "single"}},
            },
        ),
        panel(
            11,
            "Pickup ETA: every offer vs the accepted one",
            "timeseries",
            """
SELECT
    hour AS time,
    sum(eta_seconds_sum) / sum(eta_offers)      AS eta_offered_s,
    sum(accepted_eta_sum) / sum(offers_accepted) AS eta_accepted_s
FROM hailpath.dispatch_funnel_hourly
WHERE $__timeFilter(hour)
GROUP BY hour
HAVING sum(eta_offers) > 0 AND sum(offers_accepted) > 0
ORDER BY time
""",
            16, 21, 8, 8,
            timeseries=True,
            description=(
                "Both in seconds, so one axis is honest. Read the GAP, not "
                "the levels: dispatch offers nearest-first, so the driver who "
                "accepts is by construction among the furthest asked, and the "
                "accepted line sitting above the offered line is the chain "
                "working as designed rather than a fault."
            ),
            extra={
                "fieldConfig": {
                    "defaults": {
                        "unit": "s",
                        "custom": {"drawStyle": "line", "lineWidth": 2, "fillOpacity": 0},
                    },
                    "overrides": by_name({"eta_offered_s": "blue", "eta_accepted_s": "orange"}),
                },
                "options": {
                    "legend": {"showLegend": True, "displayMode": "list", "placement": "bottom"},
                    "tooltip": {"mode": "multi"},
                },
            },
        ),
        panel(
            12,
            "Does surge lift acceptance",
            "barchart",
            """
SELECT
    multiIf(surge_multiplier < 1.05, '1.00 (flat)',
            surge_multiplier < 1.25, '1.05 - 1.25',
            surge_multiplier < 1.50, '1.25 - 1.50',
            surge_multiplier < 2.00, '1.50 - 2.00',
                                     '2.00 +')       AS surge_band,
    countIf(status = 'accepted') / count()           AS acceptance_rate
FROM hailpath.dispatch_offers
WHERE $__timeFilter(offered_at)
  AND surge_multiplier IS NOT NULL
GROUP BY surge_band
HAVING count() > 0
ORDER BY surge_band
""",
            0, 29, 12, 8,
            description=(
                "The question surge exists to answer. Bucketed at the OFFER, "
                "using the multiplier that was in force when the driver was "
                "asked - not recomputed later. A flat line across the bands "
                "means surge is not buying supply, whatever the price says."
            ),
            extra={
                "fieldConfig": {
                    "defaults": {
                        "unit": "percentunit",
                        "min": 0,
                        "max": 1,
                        "custom": {"fillOpacity": 80, "lineWidth": 0},
                    },
                    "overrides": [],
                },
                "options": {
                    "orientation": "vertical",
                    "xTickLabelRotation": 0,
                    "legend": {"showLegend": False},
                    "tooltip": {"mode": "single"},
                },
            },
        ),
        panel(
            13,
            "Duration error: actual minus predicted",
            "timeseries",
            """
SELECT
    toStartOfHour(ended_at) AS time,
    quantile(0.5)(toInt64(actual_duration_s) - toInt64(predicted_duration_s))
        AS p50_error_s,
    quantile(0.9)(toInt64(actual_duration_s) - toInt64(predicted_duration_s))
        AS p90_error_s
FROM hailpath.trip_facts
WHERE $__timeFilter(event_time)
  AND final_status = 'completed'
  AND predicted_duration_s IS NOT NULL
  AND actual_duration_s IS NOT NULL
GROUP BY time
ORDER BY time
""",
            12, 29, 12, 8,
            timeseries=True,
            description=(
                "pgRouting promises a duration before the trip starts; this "
                "is what it cost. Zero is a perfect promise and positive "
                "means the traffic model is behind the street. Cast to Int64 "
                "before subtracting: both columns are unsigned, and an "
                "unsigned difference wraps a small early arrival into four "
                "billion seconds. No FINAL here on purpose - a duplicate "
                "shifts a quantile by nothing, and FINAL over a raw table "
                "every hour is not free."
            ),
            extra={
                "fieldConfig": {
                    "defaults": {
                        "unit": "s",
                        "custom": {"drawStyle": "line", "lineWidth": 2, "fillOpacity": 0},
                    },
                    "overrides": by_name({"p50_error_s": "blue", "p90_error_s": "red"}),
                },
                "options": {
                    "legend": {"showLegend": True, "displayMode": "list", "placement": "bottom"},
                    "tooltip": {"mode": "multi"},
                },
            },
        ),
        panel(
            14,
            "Where demand goes unserved",
            "table",
            """
SELECT
    pickup_zone_id,
    sum(trips_ended)                       AS requests,
    sum(completed) / sum(trips_ended)      AS fulfilment_rate,
    sum(no_driver_found) / sum(trips_ended) AS no_driver_rate,
    sum(match_s_sum) / sum(matched_trips)  AS time_to_match_s
FROM hailpath.fulfilment_hourly
WHERE $__timeFilter(hour)
GROUP BY pickup_zone_id
HAVING sum(trips_ended) >= 20 AND sum(matched_trips) > 0
ORDER BY fulfilment_rate ASC
LIMIT 15
""",
            0, 37, 24, 20,
            description=(
                "Worst zone first, because that is the one to act on. The "
                "HAVING floor keeps a zone with three requests and one "
                "failure off the top of the list - at 25 zones deep, small "
                "denominators are the only way to get noise up here."
            ),
            extra={
                "fieldConfig": {
                    "defaults": {"unit": "short"},
                    "overrides": [
                        {
                            "matcher": {"id": "byName", "options": "fulfilment_rate"},
                            "properties": [
                                {"id": "unit", "value": "percentunit"},
                                {"id": "decimals", "value": 3},
                                {
                                    "id": "custom.cellOptions",
                                    "value": {"type": "color-background", "mode": "gradient"},
                                },
                                {
                                    "id": "thresholds",
                                    "value": {"mode": "absolute", "steps": good_high(0.80, 0.90)},
                                },
                            ],
                        },
                        {
                            "matcher": {"id": "byName", "options": "no_driver_rate"},
                            "properties": [
                                {"id": "unit", "value": "percentunit"},
                                {"id": "decimals", "value": 3},
                            ],
                        },
                        {
                            "matcher": {"id": "byName", "options": "time_to_match_s"},
                            "properties": [
                                {"id": "unit", "value": "s"},
                                {"id": "decimals", "value": 1},
                            ],
                        },
                    ],
                },
                "options": {"showHeader": True, "footer": {"show": False}},
            },
        ),
    ],
)


ALL = [LIVE_OPS, DRIVER, TRIP, CITY, HISTORY, MARKETPLACE]


def write() -> list[Path]:
    OUT.mkdir(parents=True, exist_ok=True)
    written = []
    for dash in ALL:
        path = OUT / f"{dash['uid']}.json"
        path.write_text(json.dumps(dash, indent=2) + "\n")
        written.append(path)
    return written


if __name__ == "__main__":
    for path in write():
        print(path.relative_to(Path(__file__).resolve().parent))
