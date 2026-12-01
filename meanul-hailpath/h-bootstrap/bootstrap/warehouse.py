"""Loading the generated week into ClickHouse.

The point of this step is that the dashboards have something to show from
the first minute. Without it, Grafana would be empty until the
services had been running long enough to fill them.

Everything here is inserted in batches. ClickHouse is built for that: one
insert of ten thousand rows costs far less than ten thousand inserts of one.
"""

from dataclasses import dataclass
from datetime import date, timedelta, timezone

from hailpath_common import clickhouse
from hailpath_common.logging import get_logger

log = get_logger(__name__)

# Column orders, kept next to each other so a change in one is obvious in
# the others. They must match the DDL in e-infra-clickhouse/ddl/.
# These must stay in step with clickhouse_sink.batches.COLUMNS: the seeded
# history and the live stream write the same tables, and a column present
# in one writer and not the other is exactly the drift that made four trip
# fields invisible to the warehouse for months.
TRIP_EVENT_COLUMNS = [
    "event_id",
    "trip_id", "rider_id", "driver_id", "status", "pickup_zone_id",
    "dropoff_zone_id", "passenger_count", "requested_vehicle_type",
    "route_km", "predicted_duration_s", "actual_duration_s",
    "duration_delta_s", "took_longer_than_predicted",
    "surge_multiplier", "hotspot_score", "is_hotspot_trip",
    "fare_estimate", "fare_final", "driver_payout",
    "payment_method", "cancellation_reason",
    "requested_at", "matched_at", "accepted_at", "arrived_at",
    "started_at", "ended_at",
    "event_time",
]

DISPATCH_OFFER_COLUMNS = [
    "event_id", "trip_id", "driver_id", "sequence", "status",
    "pickup_zone_id", "eta_seconds", "distance_to_pickup_m",
    "surge_multiplier", "response_s", "offered_at", "event_time",
]

DRIVER_LAST_KNOWN_COLUMNS = [
    "driver_id", "trip_id", "status", "lat", "lon",
    "heading_deg", "speed_kmh", "zone_id", "event_time",
]

DRIVER_POSITION_COLUMNS = [
    "driver_id", "trip_id", "status", "lat", "lon",
    "heading_deg", "speed_kmh", "zone_id", "event_time",
]

RIDER_POSITION_COLUMNS = [
    "rider_id", "trip_id", "lat", "lon", "accuracy_m", "zone_id", "event_time",
]

TRIP_LAST_STATUS_COLUMNS = [
    "trip_id", "rider_id", "driver_id", "status",
    "pickup_zone_id", "dropoff_zone_id",
    "predicted_duration_s", "fare_estimate", "event_time",
]

HOTSPOT_COLUMNS = [
    "event_id",
    "zone_id", "period", "demand_score", "open_requests",
    "available_drivers", "surge_multiplier", "computed_at",
]

BATCH_SIZE = 10000


def _load(table: str, rows: list[list], columns: list[str]) -> int:
    """Insert one table's rows, a batch at a time."""
    total = 0
    client = clickhouse.client()
    for start in range(0, len(rows), BATCH_SIZE):
        batch = rows[start:start + BATCH_SIZE]
        # A previous attempt can write the source before its view fails.
        # Retry the insert so the view receives the same canonical events.
        client.insert(table, batch, column_names=columns, settings={"insert_deduplicate": 0})
        total += len(batch)
        log.info("loaded", extra={"table": table, "done": total, "of": len(rows)})
    return total


@dataclass(frozen=True)
class Destination:
    rows: list[list]
    columns: list[str]
    ttl_days: int | None = None
    ttl_column: str = "event_time"

    def load(self, table: str) -> None:
        _load(f"hailpath.{table}", self.rows, self.columns)

    def reconcile(self, table: str, today: date) -> int:
        """Check canonical counts for rows still inside this table's TTL."""
        where = ""
        parameters = {}
        expected = len(self.rows)
        if self.ttl_days is not None:
            since = today - timedelta(days=self.ttl_days - 1)
            time_column = self.columns.index(self.ttl_column)
            expected = sum(row[time_column].astimezone(timezone.utc).date() >= since for row in self.rows)
            where = f" WHERE toDate({self.ttl_column}) >= {{since:Date}}"
            parameters["since"] = since
        actual = clickhouse.client().query(
            f"SELECT count() FROM hailpath.{table} FINAL{where}", parameters=parameters,
        ).result_rows[0][0]
        if actual != expected:
            raise RuntimeError(f"hailpath.{table}: expected {expected} retained seed rows, found {actual}")
        return actual


def destinations(week) -> dict[str, Destination]:
    return {
        "trip_events": Destination(week.trip_events, TRIP_EVENT_COLUMNS, 30),
        "dispatch_offers": Destination(week.offer_events, DISPATCH_OFFER_COLUMNS, 90, "offered_at"),
        "driver_positions": Destination(week.driver_positions, DRIVER_POSITION_COLUMNS, 2),
        "driver_last_known": Destination(_last_known(week.driver_positions), DRIVER_LAST_KNOWN_COLUMNS),
        "rider_positions": Destination(week.rider_positions, RIDER_POSITION_COLUMNS, 2),
        "hotspot_history": Destination(week.hotspots, HOTSPOT_COLUMNS, 30, "computed_at"),
        "trip_last_status": Destination(_last_status(week.trip_events), TRIP_LAST_STATUS_COLUMNS, 2),
    }


def reconcile_trip_facts(trip_events: Destination, today: date) -> int:
    # Each seeded lifecycle row is terminal and produces one fact.
    return Destination(trip_events.rows, TRIP_EVENT_COLUMNS, 90).reconcile("trip_facts", today)


def _last_known(positions: list[list]) -> list[list]:
    """One last GPS row per driver, same column order as driver_positions."""
    latest: dict = {}
    for row in positions:
        previous = latest.get(row[0])
        if previous is None or row[-1] > previous[-1]:
            latest[row[0]] = row
    return list(latest.values())


def _last_status(events: list[list]) -> list[list]:
    """One last lifecycle row per trip, shaped for trip_last_status."""
    latest: dict = {}
    for row in events:
        latest[row[1]] = [
            row[1], row[2], row[3], row[4], row[5], row[6], row[10], row[17], row[-1],
        ]
    return list(latest.values())
