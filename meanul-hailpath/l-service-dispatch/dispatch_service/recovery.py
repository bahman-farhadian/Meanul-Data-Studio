"""Persist dispatch state separately from its Redis projection."""

import json
from dataclasses import fields
from datetime import datetime, timedelta
from decimal import Decimal

from psycopg.types.json import Jsonb

from hailpath_common import postgres, redis_client, routing
from hailpath_common.geo import day_period
from dispatch_service.trips import ActiveTrip

_TIMES = ("next_change_at", "requested_at", "matched_at", "accepted_at", "arrived_at", "started_at")

SAVE_ACTIVE = """
    INSERT INTO dispatch_active (trip_id, driver_id, snapshot)
    VALUES (%s, %s, %s)
    ON CONFLICT (trip_id) DO UPDATE SET snapshot = EXCLUDED.snapshot
"""

REMOVE_ACTIVE = "DELETE FROM dispatch_active WHERE trip_id = %s"

LEGACY_ACTIVE = """
    SELECT t.trip_id, t.rider_id, t.driver_id, t.status, t.requested_at,
           t.matched_at, t.accepted_at, t.arrived_at, t.started_at, t.updated_at,
           ST_Y(t.pickup_point) AS pickup_lat, ST_X(t.pickup_point) AS pickup_lon,
           ST_Y(t.dropoff_point) AS dropoff_lat, ST_X(t.dropoff_point) AS dropoff_lon,
           COALESCE(d.last_lat, ST_Y(t.pickup_point)) AS driver_lat,
           COALESCE(d.last_lon, ST_X(t.pickup_point)) AS driver_lon,
           t.pickup_zone_id, t.dropoff_zone_id, t.passenger_count,
           t.requested_vehicle_type, t.route_km, t.predicted_duration_s,
           t.surge_multiplier::double precision AS surge_multiplier, t.fare_estimate,
           ST_AsText(t.route) AS route_wkt
    FROM trips t
    LEFT JOIN drivers d ON d.driver_id = t.driver_id
    LEFT JOIN dispatch_active saved ON saved.trip_id = t.trip_id
    WHERE saved.trip_id IS NULL
      AND t.status IN ('matched', 'accepted', 'en_route_pickup', 'arrived', 'in_progress')
    ORDER BY t.requested_at, t.trip_id
"""

LOCK_LEGACY = """
    SELECT 1 FROM trips t
    WHERE t.trip_id = %s AND t.status = %s
      AND NOT EXISTS (SELECT 1 FROM dispatch_active a WHERE a.trip_id = t.trip_id)
    FOR UPDATE
"""

LEGACY_ACCEPTS = """
    SELECT t.trip_id, t.rider_id, t.requested_at, t.requested_vehicle_type,
           t.passenger_count, t.pickup_zone_id, t.dropoff_zone_id,
           ST_Y(t.pickup_point) AS pickup_lat, ST_X(t.pickup_point) AS pickup_lon,
           ST_Y(t.dropoff_point) AS dropoff_lat, ST_X(t.dropoff_point) AS dropoff_lon,
           o.driver_id, o.eta_seconds, o.distance_to_pickup_m,
           COALESCE(d.last_lat, ST_Y(t.pickup_point)) AS driver_lat,
           COALESCE(d.last_lon, ST_X(t.pickup_point)) AS driver_lon
    FROM trips t
    JOIN dispatch_offers o ON o.trip_id = t.trip_id AND o.status = 'accepted'
    JOIN drivers d ON d.driver_id = o.driver_id
    WHERE t.status = 'requested'
    ORDER BY t.requested_at, t.trip_id
"""


def snapshot(trip: ActiveTrip) -> dict:
    data = {
        field.name: getattr(trip, field.name)
        for field in fields(trip)
        if field.init and field.name != "_trip_path"
    }
    for key in _TIMES:
        value = data[key]
        data[key] = value.isoformat() if value is not None else None
    if trip.fare_estimate is not None:
        data["fare_estimate"] = str(trip.fare_estimate)
    return data


def restore(data: dict) -> ActiveTrip:
    values = dict(data)
    for key in _TIMES:
        raw = values[key]
        values[key] = datetime.fromisoformat(raw) if raw is not None else None
    if values["fare_estimate"] is not None:
        values["fare_estimate"] = Decimal(values["fare_estimate"])
    return ActiveTrip(**values)


def save(cursor, trip: ActiveTrip) -> None:
    cursor.execute(SAVE_ACTIVE, (trip.trip_id, trip.driver_id, Jsonb(snapshot(trip))))


def load_active() -> dict[int, ActiveTrip]:
    with postgres.read_connection() as conn:
        rows = postgres.fetch_all(conn, "SELECT trip_id, snapshot FROM dispatch_active ORDER BY trip_id")
    return {row["trip_id"]: restore(row["snapshot"]) for row in rows}


def load_legacy_accepts() -> list[dict]:
    with postgres.read_connection() as conn:
        return postgres.fetch_all(conn, LEGACY_ACCEPTS)


def recover_legacy_active(redis, grid, now: datetime) -> int:
    """Import valid assignments made before dispatch persisted snapshots."""
    with postgres.read_connection() as conn:
        rows = postgres.fetch_all(conn, LEGACY_ACTIVE)
    recovered = 0
    for row in rows:
        trip = legacy_trip(row, redis, grid, now)
        with postgres.write_connection() as conn, conn.cursor() as cur:
            cur.execute(LOCK_LEGACY, (trip.trip_id, trip.status))
            if cur.fetchone() is not None:
                save(cur, trip)
                recovered += 1
    return recovered


def legacy_trip(row: dict, redis, grid, now: datetime) -> ActiveTrip:
    values = dict(row)
    updated_at = values.pop("updated_at")
    trip_id = values["trip_id"]
    required = ("driver_id", "route_km", "route_wkt", "predicted_duration_s", "surge_multiplier", "fare_estimate")
    missing = [key for key in required if values[key] is None]
    if missing:
        raise ValueError(f"legacy active trip {trip_id} is missing: {', '.join(missing)}")
    for point in ("pickup", "dropoff"):
        zone = f"{point}_zone_id"
        if values[zone] is None:
            values[zone] = grid.zone_of(values[f"{point}_lat"], values[f"{point}_lon"])

    pickup_wkt, pickup_km, pickup_s = None, None, None
    status = values["status"]
    if status in {"matched", "accepted", "en_route_pickup"}:
        raw = redis.get(redis_client.trip_active_key(trip_id))
        if raw:
            previous = json.loads(raw)
            pickup_wkt, pickup_km = previous.get("pickup_route_wkt"), previous.get("pickup_route_km")
        if not pickup_wkt:
            leg = routing.route(
                values["driver_lat"], values["driver_lon"],
                values["pickup_lat"], values["pickup_lon"], day_period(now),
            )
            if leg:
                pickup_km, pickup_s, pickup_wkt = leg

    milestone, delay = {
        "matched": (values["matched_at"], 7),
        "accepted": (values["accepted_at"], 3),
        "en_route_pickup": (updated_at, pickup_s or 30),
        "arrived": (values["arrived_at"], 60),
        "in_progress": (values["started_at"], values["predicted_duration_s"]),
    }[status]
    return ActiveTrip(
        **values,
        pickup_route_wkt=pickup_wkt,
        pickup_route_km=pickup_km,
        pickup_duration_s=pickup_s,
        next_change_at=(milestone or updated_at) + timedelta(seconds=delay),
    )
