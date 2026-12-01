"""The life of a trip, from matched to finished.

Dispatch owns the status machine. It is the only service that decides a trip
has moved on, which means there is exactly one place to look when a trip is
stuck, and no two services can ever disagree about what state a trip is in.

    requested -> matched -> accepted -> en_route_pickup -> arrived
              -> in_progress -> completed

and, at the points where they are possible, the three ways a trip ends early:
cancelled_by_driver, cancelled_by_passenger, and no_driver_found (which
happens before any of this, when nobody could be given the trip at all).

Nothing here talks to Kafka, Redis or the database. This file is about when
a trip changes state; __main__.py is about telling everyone that it did.
"""

import random
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from hailpath_common.geo import point_at_fraction, points_along_linestring

# What comes after what, and how long the step normally takes in seconds.
# The pickup drive and the trip itself are worked out per trip, so they are
# not in this table.
STEP_SECONDS = {
    "matched": (3, 12),      # the driver's phone rings, the driver taps accept
    "accepted": (1, 5),      # the car pulls away
}

# How long the rider takes to actually come out and get in, once the car is
# at the kerb. This is the gap the 'arrived' state exists to measure: it is
# what a real platform charges a per-minute wait fee against, and what tells
# a cancellation after the driver was waiting apart from one while the
# driver was still driving over. Skewed low with a long tail - most people
# are already outside, some are still finding their shoes.
WAIT_SECONDS = (20, 180)

# Once the driver is at the kerb, waiting turns into giving up in one of two
# directions: the driver declares a no-show, or the rider decides it has
# taken too long. Both are about the wait itself, so they are separate from
# the en_route_pickup chances, which are about the drive over.
NO_SHOW_CHANCE_SHARE = 0.6


@dataclass
class ActiveTrip:
    trip_id: int
    rider_id: int
    driver_id: int
    pickup_lat: float
    pickup_lon: float
    dropoff_lat: float
    dropoff_lon: float
    driver_lat: float
    driver_lon: float
    pickup_zone_id: int
    dropoff_zone_id: int

    route_km: float
    predicted_duration_s: int
    surge_multiplier: float
    fare_estimate: float

    status: str
    # When this trip should move on to whatever comes next.
    next_change_at: datetime

    # Carried through from the request so the warehouse can group by tier
    # and see party size. requested_vehicle_type was already matched on;
    # passenger_count was produced on the request topic and dropped.
    passenger_count: int = 1
    requested_vehicle_type: str = "economy"
    hotspot_score: float | None = None
    is_hotspot_trip: bool | None = None

    # The trip's own clock. Kept on the trip rather than read back from
    # PostgreSQL every time a message is announced: the milestone times ride
    # on every lifecycle message so the warehouse can hold one row per trip.
    requested_at: datetime | None = None
    matched_at: datetime | None = None
    accepted_at: datetime | None = None
    # When the car reached the kerb. None until it does, which is exactly
    # what makes "was this cancelled after the driver arrived" answerable.
    arrived_at: datetime | None = None
    # Set when the car actually starts moving with the rider in it.
    started_at: datetime | None = None
    route_wkt: str | None = None
    pickup_route_wkt: str | None = None
    pickup_route_km: float | None = None
    pickup_duration_s: int | None = None
    _trip_path: list[tuple[float, float]] | None = field(default=None, repr=False)

    def progress(self, now: datetime) -> float:
        """How far along the journey the car is, from 0.0 to 1.0.

        Used to say where the rider's phone is. It assumes a steady speed,
        which is not true of any real car, but is close enough for a position
        report and costs nothing to compute.
        """
        if self.started_at is None or self.predicted_duration_s <= 0:
            return 0.0
        elapsed = (now - self.started_at).total_seconds()
        return max(0.0, min(elapsed / self.predicted_duration_s, 1.0))

    def current_position(self, now: datetime) -> tuple[float, float]:
        """Where the car is, on the street path, not the chord between ends."""
        if self.status != "in_progress":
            return self.pickup_lat, self.pickup_lon
        share = self.progress(now)
        if self._trip_path is None and self.route_wkt:
            n = max(int((self.route_km or 1.0) / 0.04), 8)
            self._trip_path = points_along_linestring(self.route_wkt, n)
        if self._trip_path:
            return point_at_fraction(self._trip_path, share)
        return (
            self.pickup_lat + (self.dropoff_lat - self.pickup_lat) * share,
            self.pickup_lon + (self.dropoff_lon - self.pickup_lon) * share,
        )


def next_status(
    trip: ActiveTrip,
    now: datetime,
    rng: random.Random,
    pickup_drive_seconds: int,
    cancel_by_driver_chance: float,
    cancel_by_passenger_chance: float,
) -> tuple[str, datetime] | None:
    """Work out what happens to this trip next, or None if not yet.

    Returns the new status and when the one after that is due.
    """
    if now < trip.next_change_at:
        return None

    if trip.status == "matched":
        # The driver can still say no at this point.
        if rng.random() < cancel_by_driver_chance:
            return "cancelled_by_driver", now
        low, high = STEP_SECONDS["accepted"]
        return "accepted", now + timedelta(seconds=rng.randint(low, high))

    if trip.status == "accepted":
        # The car sets off to collect the rider.
        return "en_route_pickup", now + timedelta(seconds=pickup_drive_seconds)

    if trip.status == "en_route_pickup":
        # A rider watching a car crawl towards them is where giving up
        # starts. This chance is about the drive over; the wait at the kerb
        # has its own, below.
        if rng.random() < cancel_by_passenger_chance:
            return "cancelled_by_passenger", now
        # The car is at the kerb. How long the rider takes to come out is
        # the wait this state exists to measure.
        low, high = WAIT_SECONDS
        return "arrived", now + timedelta(seconds=int(rng.triangular(low, high, low + 25)))

    if trip.status == "arrived":
        # The driver has been waiting. Both sides can give up on that, and
        # which one does decides the reason recorded against the trip -
        # rider_no_show reads very differently from wait_too_long, and
        # conflating them would make the data lie about whose problem it is.
        if rng.random() < cancel_by_driver_chance:
            if rng.random() < NO_SHOW_CHANCE_SHARE:
                return "cancelled_by_driver", now
            return "cancelled_by_passenger", now
        # The journey itself takes as long as the route said, give or take.
        real_duration = int(trip.predicted_duration_s * rng.triangular(0.75, 1.6, 1.05))
        return "in_progress", now + timedelta(seconds=max(real_duration, 60))

    if trip.status == "in_progress":
        return "completed", now

    return None


def first_change_at(now: datetime, rng: random.Random) -> datetime:
    """When a freshly matched trip should first move on."""
    low, high = STEP_SECONDS["matched"]
    return now + timedelta(seconds=rng.randint(low, high))
