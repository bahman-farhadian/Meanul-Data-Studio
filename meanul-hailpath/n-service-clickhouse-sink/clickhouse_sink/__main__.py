"""Write every event into ClickHouse, with the parts Kafka does not carry.

The sink is the last step of the pipeline and the only writer the analytics
database has. It does three things:

**Collects.** Rows are gathered and inserted in batches. ClickHouse rewards
large inserts and punishes small ones, so a row at a time would turn a
healthy cluster into a merge queue.

**Enriches.** A trip event arrives knowing its own numbers but not the
context around it: how busy the pickup zone was, and therefore whether it
counts as a hotspot trip. That comes from Redis - never from the OLTP
database, which is the rule the whole stack is built on.

**Commits last.** Kafka offsets advance only after collection and inserts
succeed. After a crash, ClickHouse may see the same rows again. Its
replacement keys identify those replays even when the process cache is empty.
"""

import json
import sys
import time
from collections.abc import Callable

from hailpath_common import config, redis_client
from hailpath_common.geo import day_period, utc_now
from hailpath_common.kafka import AvroTopicConsumer
from hailpath_common.lifecycle import Shutdown, wait_for_bootstrap
from hailpath_common.logging import get_logger, setup_logging

from clickhouse_sink.batches import Batches
from clickhouse_sink.seen import SeenEvents

log = get_logger(__name__)

TOPICS = [
    "driver_location",
    "rider_location",
    "trip_requests",
    "trip_lifecycle",
    "dispatch_offers",
    "city_hotspots",
    "segment_traffic_updates",
]


class HotspotCache:
    """The demand score of each zone, refreshed on a timer.

    Looking a score up in Redis for every trip event would be one round trip
    per message. The scores only change every half minute anyway, so they are
    read in one go and reused until they are stale.
    """

    def __init__(self, redis, refresh_seconds: float) -> None:
        self._redis = redis
        self._refresh_seconds = refresh_seconds
        self._scores: dict[int, float] = {}
        self._loaded_at = 0.0

    def score(self, zone_id: int | str | None) -> float | None:
        if zone_id is None or zone_id == "":
            return None
        if time.monotonic() - self._loaded_at >= self._refresh_seconds:
            self._reload()
        return self._scores.get(int(zone_id))

    def _reload(self) -> None:
        period = day_period(utc_now())
        scores: dict[int, float] = {}
        for key in self._redis.scan_iter(match=f"hotspot:*:{period}", count=200):
            raw = self._redis.get(key)
            if not raw:
                continue
            try:
                zone_id = int(key.split(":")[1])
                scores[zone_id] = float(json.loads(raw)["demand_score"])
            except (IndexError, KeyError, ValueError, TypeError):
                continue
        self._scores = scores
        self._loaded_at = time.monotonic()


def main() -> int:
    setup_logging("hailpath-clickhouse-sink")
    shutdown = Shutdown()

    batches = Batches(
        max_rows=config.integer("SINK_BATCH_ROWS", 5000),
        max_seconds=config.number("SINK_FLUSH_SECONDS", 5.0),
    )
    hotspot_threshold = config.number("HOTSPOT_SCORE_THRESHOLD", 0.6)
    # Offsets are committed after a batch is written, so a crash in between
    # replays that batch. This is what refuses the replay - ClickHouse will
    # not, see clickhouse_sink.seen. Sized well above the largest window
    # that can be in flight, which is what makes it a guarantee.
    seen = SeenEvents(config.integer("SINK_SEEN_EVENTS", 500_000))

    # This service's only Redis read is hotspot scores, to decide whether a
    # trip counts as a hotspot trip - its whole domain is DB_DEMAND.
    redis = redis_client.primary(redis_client.DB_DEMAND)
    wait_for_bootstrap(redis_client.primary(redis_client.DB_SYSTEM), shutdown)

    hotspots = HotspotCache(redis, config.number("SINK_HOTSPOT_REFRESH_SECONDS", 30.0))
    consumer = AvroTopicConsumer(
        topics=TOPICS,
        group_id=config.optional("KAFKA_GROUP_ID", "hailpath-clickhouse-sink"),
        # From the beginning: anything that reached Kafka belongs in
        # ClickHouse, including whatever arrived while the sink was down.
        from_beginning=True,
    )

    try:
        def collect(topic, value):
            if value and seen.accept(value.get("event_id")):
                _collect(batches, topic, value, hotspots, hotspot_threshold)

        written = consume(consumer, batches, shutdown, collect)
    finally:
        consumer.close()

    log.info("stopped", extra={"rows_written": written, "replays_refused": seen.rejected})
    return 0


def consume(consumer: AvroTopicConsumer, batches: Batches, shutdown: Shutdown,
            collect: Callable[[str, dict | None], None]) -> int:
    """Commit only after collection and inserts succeed, including on shutdown."""
    written = 0
    while not shutdown.requested:
        message = consumer.poll_once(timeout=1.0)
        if message is not None:
            topic, _, value = message
            collect(topic, value)
        if batches.due():
            written += batches.flush()
            consumer.commit()

    # This path is reached by a normal shutdown only. On any poll, decode,
    # collection or insert failure the consumer must replay its batch.
    written += batches.flush()
    consumer.commit()
    return written


def _collect(batches: Batches, topic: str, value: dict,
             hotspots: HotspotCache, threshold: float) -> None:
    """Turn one message into one row waiting to be inserted."""
    if topic == "driver_location":
        zone_id = _zone(value.get("zone_id"))
        if zone_id is None:
            return
        trip_id = value.get("trip_id")
        event_time = _moment(value["event_time"])
        last_known = [
            value["driver_id"], trip_id, value.get("status"),
            value["lat"], value["lon"],
            value.get("heading_deg"), value.get("speed_kmh"),
            zone_id, event_time,
        ]
        batches.add("hailpath.driver_last_known", last_known)
        # Idle GPS stays on last-known. MergeTree only holds on-trip ticks.
        if trip_id is not None:
            batches.add("hailpath.driver_positions", [
                value["driver_id"], trip_id, value.get("status"),
                value["lat"], value["lon"],
                value.get("heading_deg"), value.get("speed_kmh"),
                zone_id, event_time,
            ])
        return

    if topic == "rider_location":
        trip_id = value.get("trip_id")
        zone_id = _zone(value.get("zone_id"))
        if trip_id is None or zone_id is None:
            return
        batches.add("hailpath.rider_positions", [
            value["rider_id"], trip_id,
            value["lat"], value["lon"], value.get("accuracy_m"),
            zone_id, _moment(value["event_time"]),
        ])
        return

    if topic == "city_hotspots":
        batches.add("hailpath.hotspot_history", [
            value["event_id"],
            value["zone_id"], value["period"], value["demand_score"],
            value["open_requests"], value["available_drivers"],
            value["surge_multiplier"], _moment(value["computed_at"]),
        ])
        return

    if topic == "segment_traffic_updates":
        batches.add("hailpath.segment_traffic_history", [
            value["event_id"],
            value["zone_id"], value["period"], value["congestion_factor"],
            value["speed_samples"], value["segments_updated"],
            _moment(value["computed_at"]),
        ])
        return

    if topic == "trip_lifecycle":
        predicted = value.get("predicted_duration_s")
        actual = value.get("actual_duration_s")
        # The number the whole "was the route right" question rests on.
        delta = None if (predicted is None or actual is None) else actual - predicted
        longer = None if delta is None else int(delta > 0)

        score = hotspots.score(value.get("pickup_zone_id"))
        is_hotspot = None if score is None else int(score >= threshold)

        pickup_zone = _zone(value.get("pickup_zone_id"))
        dropoff_zone = _zone(value.get("dropoff_zone_id"))
        event_time = _moment(value["event_time"])
        batches.add("hailpath.trip_events", [
            value["event_id"],
            value["trip_id"], value["rider_id"], value.get("driver_id"),
            value["status"], pickup_zone or 0,
            dropoff_zone or 0,
            value.get("passenger_count") or 1,
            value.get("requested_vehicle_type") or "economy",
            value.get("route_km"), predicted, actual, delta, longer,
            value.get("surge_multiplier"), score, is_hotspot,
            value.get("fare_estimate"), value.get("fare_final"),
            value.get("driver_payout"),
            value.get("payment_method"), value.get("cancellation_reason"),
            _moment_or_none(value.get("requested_at")),
            _moment_or_none(value.get("matched_at")),
            _moment_or_none(value.get("accepted_at")),
            _moment_or_none(value.get("arrived_at")),
            _moment_or_none(value.get("started_at")),
            _moment_or_none(value.get("ended_at")),
            event_time,
        ])
        batches.add("hailpath.trip_last_status", [
            value["trip_id"], value["rider_id"], value.get("driver_id"),
            value["status"], pickup_zone or 0, dropoff_zone or 0,
            predicted, value.get("fare_estimate"), event_time,
        ])
        return

    if topic == "dispatch_offers":
        # How long the driver took to answer, worked out here rather than
        # carried: the two timestamps it comes from are both on the message,
        # and a stored duration that disagrees with them would be worse than
        # no stored duration at all.
        responded = value.get("responded_at")
        offered = value["offered_at"]
        response_s = None
        if responded is not None:
            response_s = int((_moment(responded) - _moment(offered)).total_seconds())
        batches.add("hailpath.dispatch_offers", [
            value["event_id"], value["trip_id"], value["driver_id"],
            value["sequence"], value["status"],
            _zone(value.get("pickup_zone_id")) or 0,
            value.get("eta_seconds"), value.get("distance_to_pickup_m"),
            value.get("surge_multiplier"), response_s,
            _moment(offered), _moment(value["event_time"]),
        ])
        return

    # trip_requests is consumed but not stored on its own: every request also
    # appears on trip_lifecycle, either as a match or as no_driver_found, and
    # storing both would count the same trip twice.


def _zone(value) -> int | None:
    """TLC LocationID as int. Avro int, Redis string, or missing."""
    if value is None or value == "":
        return None
    return int(value)


def _moment_or_none(millis) -> object | None:
    """`_moment`, but a missing milestone stays missing.

    A trip that was never matched has no matched_at, and storing the epoch
    or the event time in its place would put a fictional milestone into
    every funnel measurement.
    """
    return None if millis is None else _moment(millis)


def _moment(millis) -> object:
    """Turn Avro's millisecond timestamp into something ClickHouse accepts.

    The Avro decoder already hands back a datetime for a timestamp field, so
    usually there is nothing to do; the fallback is here for the case where a
    producer sent a plain number.
    """
    if isinstance(millis, (int, float)):
        from datetime import datetime, timezone

        return datetime.fromtimestamp(millis / 1000.0, tz=timezone.utc)
    return millis


if __name__ == "__main__":
    sys.exit(main())
