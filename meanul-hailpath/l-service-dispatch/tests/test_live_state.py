"""Everything dispatch writes to Redis must survive json.dumps.

This exists because it did not. Making fare_estimate a Decimal - correct
everywhere else, and the whole point of the money change - took
dispatch-service down on every single trip:

    TypeError: Object of type Decimal is not JSON serializable

Nothing caught it. The unit tests never built an ActiveTrip, and the
contract tests only compare schemas across stores, so the first sign was a
restart loop on the server with three messages on a topic that should have
had thousands. A type that is right in PostgreSQL, right in Avro and right
in ClickHouse can still be wrong at a json.dumps, and that boundary now has
a test of its own.
"""

from __future__ import annotations

import json
import sys
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

DISPATCH = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DISPATCH))

from dispatch_service.__main__ import live_state_payload  # noqa: E402
from dispatch_service.recovery import legacy_trip, restore, snapshot  # noqa: E402
from dispatch_service.trips import ActiveTrip  # noqa: E402

NOW = datetime(2026, 9, 25, 12, 0, 0, tzinfo=UTC)


def _trip(**overrides) -> ActiveTrip:
    fields = {
        "trip_id": 1,
        "rider_id": 1,
        "driver_id": 1,
        "pickup_lat": 40.75, "pickup_lon": -73.98,
        "dropoff_lat": 40.71, "dropoff_lon": -74.01,
        "driver_lat": 40.76, "driver_lon": -73.97,
        "pickup_zone_id": 161, "dropoff_zone_id": 237,
        "route_km": 7.4,
        "predicted_duration_s": 880,
        "surge_multiplier": 1.35,
        # The type the live service actually produces - money() returns a
        # Decimal, and assign() puts that straight onto the trip.
        "fare_estimate": Decimal("24.80"),
        "status": "matched",
        "next_change_at": NOW,
    }
    fields.update(overrides)
    return ActiveTrip(**fields)


def test_live_state_is_json_serializable_with_decimal_money():
    payload = live_state_payload(_trip(), NOW)
    # The assertion is that this does not raise. json.dumps is the exact
    # call store_live_state makes.
    encoded = json.dumps(payload)
    assert json.loads(encoded)["trip_id"] == 1


def test_dispatch_snapshot_restores_clock_distance_money_and_quote_context():
    trip = _trip(
        status="in_progress",
        matched_at=NOW - timedelta(minutes=5),
        accepted_at=NOW - timedelta(minutes=4),
        arrived_at=NOW - timedelta(minutes=2),
        started_at=NOW,
        next_change_at=NOW + timedelta(seconds=880),
        hotspot_score=0.8,
        is_hotspot_trip=True,
        route_wkt="LINESTRING(-73.98 40.75, -74.01 40.71)",
        _trip_path=[(40.75, -73.98), (40.71, -74.01)],
    )
    saved = json.loads(json.dumps(snapshot(trip)))
    assert "_trip_path" not in saved
    recovered = restore(saved)
    assert snapshot(recovered) == saved
    assert recovered._trip_path is None
    assert recovered.fare_estimate == Decimal("24.80")
    assert recovered.hotspot_score == 0.8
    assert recovered.is_hotspot_trip is True
    assert recovered.next_change_at == trip.next_change_at
    assert recovered.progress(NOW + timedelta(seconds=440)) == 0.5


def test_legacy_recovery_preserves_the_original_trip_clock():
    row = asdict(_trip(
        status="in_progress", started_at=NOW - timedelta(seconds=40),
        matched_at=NOW - timedelta(minutes=5),
        route_wkt="LINESTRING(-73.98 40.75, -74.01 40.71)",
    ))
    for column in ("_trip_path", "next_change_at", "pickup_route_wkt", "pickup_route_km", "pickup_duration_s"):
        row.pop(column)
    row["updated_at"] = row["started_at"]

    recovered = legacy_trip(row, None, None, NOW)

    assert recovered.matched_at == row["matched_at"]
    assert recovered.started_at == row["started_at"]
    assert recovered.next_change_at == row["started_at"] + timedelta(seconds=880)
    assert recovered.route_wkt == row["route_wkt"]


def test_live_state_money_survives_as_a_number():
    """float, not str: a reader that does arithmetic must not get "24.80"."""
    payload = live_state_payload(_trip(), NOW)
    assert payload["fare_estimate"] == 24.80
    assert isinstance(payload["fare_estimate"], float)


def test_live_state_handles_a_trip_with_no_quote_yet():
    payload = live_state_payload(_trip(fare_estimate=None), NOW)
    assert payload["fare_estimate"] is None
    json.dumps(payload)


def test_no_value_in_the_payload_needs_a_custom_encoder():
    """Catches the next type that is right in a store and wrong on the wire.

    json.dumps(default=...) is deliberately not used in store_live_state: a
    default would have silently stringified the Decimal instead of failing,
    and a fare arriving as "24.80" where a number was expected is a worse
    failure than a loud one.
    """
    payload = live_state_payload(_trip(), NOW)
    allowed = (str, int, float, bool, type(None))
    offenders = {
        key: type(value).__name__
        for key, value in payload.items()
        if not isinstance(value, allowed)
    }
    assert offenders == {}, f"not JSON-native: {offenders}"


def test_a_pre_arrival_cancel_can_never_claim_a_no_show():
    """Two of the six cancellation reasons require the car to be there.

    rider_no_show was in the list dispatch draws from when a trip is
    cancelled BEFORE the driver arrived, so a driver could report a no-show
    for a kerb they never reached. Quality bar Q5 caught it on its first
    real run - one row in a few thousand, which is exactly the rate at
    which a random choice out of three picks one particular value on the
    small number of live cancellations that had happened by then.
    """
    from dispatch_service.__main__ import (  # noqa: PLC0415
        DRIVER_ARRIVED_REASON,
        DRIVER_CANCEL_REASONS,
        PASSENGER_ARRIVED_REASON,
        PASSENGER_CANCEL_REASONS,
    )

    post_arrival_only = {"rider_no_show", "wait_too_long"}
    assert not post_arrival_only & set(DRIVER_CANCEL_REASONS)
    assert not post_arrival_only & set(PASSENGER_CANCEL_REASONS)
    assert DRIVER_ARRIVED_REASON in post_arrival_only
    assert PASSENGER_ARRIVED_REASON in post_arrival_only
    # And the two sides never share a reason, or "whose problem was this"
    # stops being answerable from the column.
    assert not set(DRIVER_CANCEL_REASONS) & set(PASSENGER_CANCEL_REASONS)
    assert DRIVER_ARRIVED_REASON != PASSENGER_ARRIVED_REASON


def test_every_reason_dispatch_can_emit_is_in_the_migration_check():
    """The CHECK constraint is the authority; dispatch must stay inside it."""
    import re  # noqa: PLC0415

    from dispatch_service.__main__ import (  # noqa: PLC0415
        DRIVER_ARRIVED_REASON,
        DRIVER_CANCEL_REASONS,
        PASSENGER_ARRIVED_REASON,
        PASSENGER_CANCEL_REASONS,
    )

    migrations = DISPATCH.parent / "h-bootstrap" / "migrations"
    sql = (migrations / "009_cancellation_reason.sql").read_text()
    allowed = set(re.findall(r"'(\w+)'", sql))
    emitted = set(DRIVER_CANCEL_REASONS) | set(PASSENGER_CANCEL_REASONS) | {
        DRIVER_ARRIVED_REASON, PASSENGER_ARRIVED_REASON,
    }
    assert emitted <= allowed, f"not in the CHECK: {sorted(emitted - allowed)}"
    # Every allowed reason must be reachable, or the vocabulary is fiction.
    assert emitted == allowed, f"never emitted: {sorted(allowed - emitted)}"


def test_the_trip_route_is_computed_before_any_offer_is_made():
    """An offer must never outlive the trip it was made for.

    assign() used to offer the ride first and compute the route second, so
    a route that could not be computed left the trip as no_driver_found
    with an accepted offer already written to PostgreSQL, announced on
    Kafka, and filed in the warehouse. Quality bar Q8 found exactly two of
    those in six hours of live traffic - a trip nobody took, with somebody
    having taken it.

    The ordering is safe because the trip route is pickup to dropoff and
    does not depend on which driver accepts. Only the pickup leg does, and
    that one may fail without invalidating the match.
    """
    source = (DISPATCH / "dispatch_service" / "__main__.py").read_text()
    body = source[source.index("def assign("):]
    body = body[: body.index("\ndef ")]

    route = body.index("computed = routing.route(")
    recorded = body.index("write_offers(cur, trip_id, offers)")
    announced = body.index("announce_offers(outbox.Writer")
    chain = body.index("winner, offers = run_chain(")

    assert route < chain, (
        "the offer chain runs before the trip route is known - a routing "
        "failure then contradicts an offer that was already accepted"
    )
    assert route < recorded and route < announced, (
        "offers are persisted or announced before the route is known"
    )
    assert recorded < body.index("recovery.save(cur, trip)") < announced < body.index("conn.commit()")
