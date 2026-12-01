"""Run the simulated riders.

Every tick the service does three things:

  1. create some new ride requests, more of them at busy hours;
  2. read trip news, so it knows which of its riders are travelling;
  3. send a position report for each rider who is on a trip.

Why a trip request is written to PostgreSQL *and* sent to Kafka: the
database is the record that the request exists, and the message is how
dispatch-service hears about it. One is state, the other is news. Sending
only the message would mean a lost message is a lost trip; writing only the
row would mean dispatch has to poll the database.
"""

import json
import random
import sys
import time
from datetime import datetime

from hailpath_common import config, demand_calibration, postgres, redis_client, routing
from hailpath_common.citygrid import CityGrid
from hailpath_common.geo import in_sim_tz, to_millis, utc_now
from hailpath_common.ids import LIVE_TRIP_SEQ_START, new_trip_id, trip_utc_day
from hailpath_common.kafka import AvroTopicConsumer, AvroTopicProducer
from hailpath_common.lifecycle import Shutdown, wait_for, wait_for_bootstrap
from hailpath_common.logging import get_logger, setup_logging

from passenger_service.demand import requests_this_tick

log = get_logger(__name__)

REQUEST_TOPIC = "trip_requests"
POSITION_TOPIC = "rider_location"
LIFECYCLE_TOPIC = "trip_lifecycle"

# Statuses that mean the rider is in the car and their phone should be
# reporting, and statuses that mean the trip is over.
TRAVELLING = {"in_progress"}
FINISHED = {
    "completed", "cancelled_by_passenger", "cancelled_by_driver", "no_driver_found"
}

RESERVE_TRIP_IDS = """
    INSERT INTO live_trip_sequences (utc_day, last_seq)
    VALUES (%(utc_day)s, %(initial_last_seq)s)
    ON CONFLICT (utc_day) DO UPDATE
    SET last_seq = live_trip_sequences.last_seq + %(count)s
    RETURNING last_seq
"""

INSERT_TRIP = """
    INSERT INTO trips (
        trip_id, rider_id, status,
        pickup_point, dropoff_point, pickup_zone_id, dropoff_zone_id,
        requested_vehicle_type, passenger_count, requested_at
    )
    VALUES (
        %(trip_id)s, %(rider_id)s, 'requested',
        ST_SetSRID(ST_MakePoint(%(pickup_lon)s, %(pickup_lat)s), 4326),
        ST_SetSRID(ST_MakePoint(%(dropoff_lon)s, %(dropoff_lat)s), 4326),
        %(pickup_zone_id)s, %(dropoff_zone_id)s,
        %(requested_vehicle_type)s, %(passenger_count)s, %(requested_at)s
    )
"""


def store_requests(requested_at: datetime, trips: list[dict]) -> None:
    """Reserve a range and commit the entire batch before it can be published."""
    count = len(trips)
    if not count:
        return
    with postgres.write_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(RESERVE_TRIP_IDS, {
                "utc_day": trip_utc_day(requested_at),
                "initial_last_seq": LIVE_TRIP_SEQ_START + count - 1,
                "count": count,
            })
            last_seq, = cur.fetchone()
            for seq, trip in enumerate(trips, start=last_seq - count + 1):
                trip["trip_id"] = new_trip_id(requested_at, seq)
            # A conflicting insert aborts the transaction, including the
            # reservation. No request in that batch reaches Kafka.
            cur.executemany(INSERT_TRIP, trips)


# How big the party is. Most rides are one person; five and six are rare
# and they matter, because those are the parties that do not fit in a
# four-seat car. Party size used to stop at four, which made the tier a
# pure preference and meant vehicles.seats was never a real constraint on
# anything.
PARTY_SIZES = [1, 2, 3, 4, 5, 6]
PARTY_WEIGHTS = [66, 19, 7, 4, 2.5, 1.5]

# Most riders take whatever shows up; a minority pay for more room or more
# comfort. This is the preference, and it applies only when the party
# actually fits - see party_and_tier.
VEHICLE_TYPE_WEIGHTS = [70, 20, 10]

# Seats per tier, the same numbers bootstrap/people.py builds the fleet
# with. A party larger than this cannot be carried, whatever the rider
# would have preferred.
TIER_SEATS = {"economy": 4, "xl": 6, "premium": 4}


def party_and_tier(rng) -> tuple[int, str]:
    """How many people are travelling, and what they can therefore ride in.

    Drawn together rather than independently: a party of five in an economy
    car is not a preference, it is a request dispatch would have to refuse.
    Real platforms work the same way - XL exists because the party does not
    fit, not because the rider felt like more room.
    """
    size = rng.choices(PARTY_SIZES, PARTY_WEIGHTS)[0]
    allowed = [tier for tier in redis_client.VEHICLE_TYPES if TIER_SEATS[tier] >= size]
    weights = [
        VEHICLE_TYPE_WEIGHTS[redis_client.VEHICLE_TYPES.index(tier)] for tier in allowed
    ]
    return size, rng.choices(allowed, weights)[0]


def load_rider_ids(redis) -> list[int]:
    """Every passenger id the cache knows about.

    Only the ids are kept. The service does not need names or preferences to
    simulate someone asking for a ride, and holding five thousand full
    profiles in memory would be five thousand things to keep fresh.
    """
    ids = []
    for key in redis.scan_iter(match="passenger:*", count=500):
        # The key is passenger:<id>, so the id can be taken from the name
        # itself - no need to fetch and parse the value.
        ids.append(int(key.split(":", 1)[1]))
    return ids


def main() -> int:
    setup_logging("hailpath-passenger")
    shutdown = Shutdown()
    rng = random.Random(config.integer("RANDOM_SEED", 20250824))
    grid = CityGrid.load()

    tick_seconds = config.number("PASSENGER_TICK_SECONDS", 5.0)
    base_per_minute = config.number("TRIP_REQUESTS_PER_MINUTE", 455.0)
    road_point_pool_size = config.integer("ROAD_POINT_POOL_SIZE", 300)
    road_point_pool_workers = config.integer("ROAD_POINT_POOL_WORKERS", 8)

    # Two connections: passenger:* is this service's own domain (DB_PASSENGER);
    # reporting a travelling rider's live position needs the trip's current
    # state too (DB_TRIP), which dispatch-service - not this one - owns.
    redis_passenger = redis_client.primary(redis_client.DB_PASSENGER)
    redis_trip = redis_client.primary(redis_client.DB_TRIP)
    redis_system = redis_client.primary(redis_client.DB_SYSTEM)
    wait_for_bootstrap(redis_system, shutdown)

    # Same as driver-service: the profiles reach Redis through cache-updater
    # once Debezium has replayed the seeded rows, so an empty cache right
    # after a bootstrap means "not yet", not "broken".
    wait_for(
        lambda: bool(next(redis_passenger.scan_iter(match="passenger:*", count=1), None)),
        description="cache-updater to fill the passenger profiles (Redis passenger:*)",
        attempts=120,
        delay_seconds=5.0,
        shutdown=shutdown,
    )
    rider_ids = load_rider_ids(redis_passenger)
    if not rider_ids:
        log.error("passenger keys appeared but none could be read")
        return 1
    log.info("riders loaded", extra={"riders": len(rider_ids)})

    # grid.all_zone_ids(), not routing.servicable_zone_ids(): grid is what
    # every point lookup below actually uses, so zone ids come from that
    # same in-memory set.
    zone_ids = grid.all_zone_ids()

    # random_road_point_in_zone's own snapping step is a real database
    # round trip - every new trip request calls it twice (pickup and
    # dropoff), forever, at TRIP_REQUESTS_PER_MINUTE. Built once here
    # instead; see hailpath_common.routing.build_road_point_pools's own
    # docstring for the full story.
    routing.build_road_point_pools(grid, road_point_pool_size, road_point_pool_workers)

    request_producer = AvroTopicProducer(REQUEST_TOPIC, "hailpath-passenger")
    position_producer = AvroTopicProducer(POSITION_TOPIC, "hailpath-passenger")
    consumer = AvroTopicConsumer(
        topics=[LIFECYCLE_TOPIC],
        group_id=config.optional("KAFKA_GROUP_ID", "hailpath-passenger"),
        from_beginning=False,
    )

    # Trips this service is currently following, so it knows whose phone
    # should be reporting: trip_id -> rider_id.
    travelling: dict[int, int] = {}
    requested = 0
    positions = 0

    try:
        while not shutdown.requested:
            started = time.monotonic()
            now = utc_now()
            event_time = to_millis(now)
            local = in_sim_tz(now)

            # Real TLC-trip-record weight for the simulation-local hour
            # and day of week (SIM_TIMEZONE, default America/New_York),
            # not UTC. The calibration was built from NYC-local TLC
            # timestamps; indexing it by UTC hour put JFK's morning peak
            # at the wrong wall-clock time.
            zone_weights = [
                demand_calibration.zone_weight(zid, local.hour, local.weekday()) for zid in zone_ids
            ]

            # --- 1. new ride requests ----------------------------------
            count = requests_this_tick(base_per_minute, local.hour, tick_seconds, rng)
            new_trips = []
            for _ in range(count):
                rider_id = rng.choice(rider_ids)
                pickup_zone = rng.choices(zone_ids, weights=zone_weights, k=1)[0]
                # Not independent of the pickup - most real trips are short
                # hops, with a long tail of longer ones. Real OD shares from
                # the same calibration are preferred where they exist;
                # distance decay is the fallback for a pair the sample
                # month never recorded, not a replacement for it.
                decay_weights = grid.distance_decay_weights(pickup_zone, zone_ids, zone_weights)
                dropoff_weights = [
                    demand_calibration.od_share(pickup_zone, zid) or decay_weights[i]
                    for i, zid in enumerate(zone_ids)
                ]
                dropoff_zone = rng.choices(zone_ids, weights=dropoff_weights, k=1)[0]
                pickup_lat, pickup_lon = routing.pooled_road_point_in_zone(grid, pickup_zone, rng)
                dropoff_lat, dropoff_lon = routing.pooled_road_point_in_zone(grid, dropoff_zone, rng)
                passenger_count, vehicle_type = party_and_tier(rng)

                new_trips.append(
                    {
                        "rider_id": rider_id,
                        "pickup_lat": pickup_lat, "pickup_lon": pickup_lon,
                        "dropoff_lat": dropoff_lat, "dropoff_lon": dropoff_lon,
                        "pickup_zone_id": pickup_zone,
                        "dropoff_zone_id": dropoff_zone,
                        "requested_vehicle_type": vehicle_type,
                        "passenger_count": passenger_count,
                        "requested_at": now,
                    }
                )

            if new_trips:
                # The row first, then the message. If the process died in
                # between, dispatch would never hear about a trip that
                # exists - which shows up as a stuck 'requested' row and is
                # findable. The other order would announce a trip that was
                # never recorded, which is not.
                store_requests(now, new_trips)

                for trip in new_trips:
                    request_producer.send(
                        key=trip["trip_id"],
                        value={
                            "trip_id": trip["trip_id"],
                            "rider_id": trip["rider_id"],
                            "pickup_lat": trip["pickup_lat"],
                            "pickup_lon": trip["pickup_lon"],
                            "dropoff_lat": trip["dropoff_lat"],
                            "dropoff_lon": trip["dropoff_lon"],
                            "pickup_zone_id": trip["pickup_zone_id"],
                            "dropoff_zone_id": trip["dropoff_zone_id"],
                            "passenger_count": trip["passenger_count"],
                            "requested_vehicle_type": trip["requested_vehicle_type"],
                            "requested_at": event_time,
                        },
                        correlation_id=trip["trip_id"],
                    )
                    requested += 1

            # --- 2. trip news ------------------------------------------
            handled = 0
            while handled < 500:
                message = consumer.poll_once(timeout=0.0)
                if message is None:
                    break
                handled += 1
                _, _, value = message
                if not value:
                    continue
                trip_id = value.get("trip_id")
                status = value.get("status")
                if trip_id is None:
                    continue
                trip_id = int(trip_id)
                if status in TRAVELLING:
                    rider = value.get("rider_id")
                    if rider is not None:
                        travelling[trip_id] = int(rider)
                elif status in FINISHED:
                    travelling.pop(trip_id, None)

            # --- 3. rider positions ------------------------------------
            for trip_id, rider_id in list(travelling.items()):
                raw = redis_trip.get(redis_client.trip_active_key(trip_id))
                if not raw:
                    # Dispatch has cleared the trip; nothing more to report.
                    travelling.pop(trip_id, None)
                    continue
                trip = json.loads(raw)
                # The rider is in the car, so their phone is wherever the car
                # is. It reports less precisely than the driver's device.
                lat = float(trip.get("current_lat", trip["pickup_lat"]))
                lon = float(trip.get("current_lon", trip["pickup_lon"]))
                position_producer.send(
                    key=rider_id,
                    value={
                        "rider_id": rider_id,
                        "trip_id": trip_id,
                        "lat": lat,
                        "lon": lon,
                        "accuracy_m": float(rng.uniform(4.0, 40.0)),
                        "zone_id": grid.zone_of(lat, lon),
                        "event_time": event_time,
                    },
                )
                positions += 1

            if requested and requested % 100 < count:
                log.info(
                    "tick",
                    extra={
                        "requests_total": requested,
                        "travelling_now": len(travelling),
                        "positions_total": positions,
                    },
                )

            elapsed = time.monotonic() - started
            if shutdown.wait(max(tick_seconds - elapsed, 0.0)):
                break

    finally:
        request_producer.flush()
        position_producer.flush()
        consumer.close()
        log.info("stopped", extra={"requests": requested, "positions": positions})

    return 0


if __name__ == "__main__":
    sys.exit(main())
