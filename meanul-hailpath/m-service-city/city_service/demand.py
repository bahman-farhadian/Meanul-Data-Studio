"""Reconcile waiting riders from committed trip state."""

from hailpath_common import postgres

from city_service.counters import ZoneCounter

WAITING_TRIPS_SQL = """
    SELECT trip_id, pickup_zone_id
    FROM trips
    WHERE status IN ('requested', 'matched')
      AND pickup_zone_id IS NOT NULL
"""


def refresh_waiting_riders(zones: dict[int, ZoneCounter]) -> None:
    """Replace the waiting sets from one PostgreSQL statement snapshot."""
    with postgres.read_connection() as conn:
        rows = postgres.fetch_all(conn, WAITING_TRIPS_SQL)

    for zone in zones.values():
        zone.waiting_riders.clear()
    for row in rows:
        zones.setdefault(row["pickup_zone_id"], ZoneCounter()).waiting_riders.add(
            row["trip_id"],
        )
