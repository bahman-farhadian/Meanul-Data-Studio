"""Persist dispatch state separately from its Redis projection."""

from dataclasses import fields
from datetime import datetime
from decimal import Decimal

from psycopg.types.json import Jsonb

from hailpath_common import postgres
from dispatch_service.trips import ActiveTrip

_TIMES = ("next_change_at", "requested_at", "matched_at", "accepted_at", "arrived_at", "started_at")

SAVE_ACTIVE = """
    INSERT INTO dispatch_active (trip_id, driver_id, snapshot)
    VALUES (%s, %s, %s)
    ON CONFLICT (trip_id) DO UPDATE SET snapshot = EXCLUDED.snapshot
"""

REMOVE_ACTIVE = "DELETE FROM dispatch_active WHERE trip_id = %s"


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
