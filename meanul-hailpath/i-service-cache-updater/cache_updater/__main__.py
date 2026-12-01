"""Apply PostgreSQL changes to Redis.

This service closes the loop that makes the cache trustworthy. Debezium turns
every insert, update and delete in the database into a message on a cdc.*
topic; this service applies it to Redis. Nothing else has to remember to keep
the two in step.

Three properties matter, and each one is a decision in the code below:

**It is safe to replay.** Every change is written as "the row now looks like
this", not "add one to this". Applying the same message twice leaves exactly
the same result, so a restart that repeats a few messages is harmless.

**It does not wait for bootstrap.** Every other service waits for the marker
in Redis before doing anything. This one starts consuming at once, because it
is the thing that fills the cache the others will read. Waiting would be a
service waiting for itself.

**It commits after writing, not before.** Kafka is told how far we have got
only once Redis has accepted the batch. A crash in between repeats work,
which is harmless here; committing first would lose it, which is not.
"""

import json
import math
import sys
from time import monotonic

from hailpath_common import config, redis_client
from hailpath_common.kafka import AvroTopicConsumer
from hailpath_common.lifecycle import Shutdown
from hailpath_common.logging import get_logger, setup_logging

log = get_logger(__name__)

# Which cdc topic feeds which Redis key, and which of the numbered
# databases (hailpath_common.redis_client.DB_*) that key belongs to. This is the
# one service that writes across every domain - everyone else's own cache
# reads live in one db, but cache-updater is the thing that puts them
# there, straight from whichever table changed.
TOPIC_MAP = {
    "cdc.drivers": ("driver_id", redis_client.driver_key, redis_client.DB_DRIVER),
    "cdc.vehicles": ("driver_id", redis_client.vehicle_key, redis_client.DB_DRIVER),
    "cdc.passengers": ("passenger_id", redis_client.passenger_key, redis_client.DB_PASSENGER),
    "cdc.trips": ("trip_id", redis_client.trip_key, redis_client.DB_TRIP),
    "cdc.city_zones": ("zone_id", redis_client.zone_key, redis_client.DB_DEMAND),
}

# Debezium's word for what happened: created, updated, deleted, or read
# during the first pass over the existing rows.
WRITE_OPERATIONS = {"c", "u", "r"}
DELETE_OPERATION = "d"


def key_for(topic: str, key_value, row: dict | None) -> tuple[str, int] | None:
    """Work out which Redis key a message is about, and which db it lives in.

    The message key is the row's primary key, so it is the reliable source.
    The row itself is used as a fallback, because a tombstone has no row.
    """
    if topic not in TOPIC_MAP:
        return None
    id_column, build, db = TOPIC_MAP[topic]

    if isinstance(key_value, dict) and id_column in key_value:
        return build(str(key_value[id_column])), db
    if row and id_column in row:
        return build(str(row[id_column])), db
    return None


def main() -> int:
    setup_logging("hailpath-cache-updater")
    shutdown = Shutdown()

    # The mapped topics, not a regex over every cdc.* name. A regex
    # subscription does not pick up topics Debezium creates after the
    # first metadata fetch, so vehicles never reached Redis while
    # drivers did. A table with no reader is not in TOPIC_MAP.
    topics = list(TOPIC_MAP)
    batch_size = config.integer("CACHE_BATCH_SIZE", 500)
    flush_seconds = config.number("CACHE_FLUSH_SECONDS", 2.0)
    if batch_size <= 0 or not math.isfinite(flush_seconds) or flush_seconds <= 0:
        raise ValueError("CACHE_BATCH_SIZE and CACHE_FLUSH_SECONDS must be positive and finite")

    # One connection and one pipeline per db this service writes to - it is
    # the only one that spans every domain, so it is the only one that
    # needs more than one.
    dbs = sorted({db for _id_column, _build, db in TOPIC_MAP.values()})
    connections = {db: redis_client.primary(db) for db in dbs}
    pipelines = {db: connections[db].pipeline() for db in dbs}
    consumer = AvroTopicConsumer(
        topics=topics,
        group_id=config.optional("KAFKA_GROUP_ID", "hailpath-cache-updater"),
        from_beginning=True,
        # Debezium encodes its keys as Avro, unlike the stack's own producers.
        avro_keys=True,
    )

    log.info("watching the change stream", extra={"topics": topics, "dbs": dbs})

    try:
        applied, skipped = consume(consumer, pipelines, shutdown, batch_size, flush_seconds)
    finally:
        consumer.close()
    log.info("stopped", extra={"applied": applied, "skipped": skipped})
    return 0


def consume(consumer, pipelines: dict, shutdown: Shutdown,
            batch_size: int, flush_seconds: float) -> tuple[int, int]:
    pending_dbs = set()
    pending = 0
    applied = 0
    skipped = 0
    deadline = None

    def flush() -> None:
        nonlocal pending, deadline
        if not pending:
            return
        for db in pending_dbs:
            pipelines[db].execute()
        consumer.commit()
        log.info("applied to cache", extra={"changes": pending, "total": applied})
        pending_dbs.clear()
        pending = 0
        deadline = None

    while not shutdown.requested:
        timeout = 1.0
        if deadline is not None:
            remaining = deadline - monotonic()
            if remaining <= 0:
                flush()
                continue
            timeout = min(timeout, remaining)
        message = consumer.poll_once(timeout=timeout)
        if message is None:
            continue
        db = queue_change(pipelines, *message)
        if db is None:
            skipped += 1
            continue
        if deadline is None:
            deadline = monotonic() + flush_seconds
        pending_dbs.add(db)
        pending += 1
        applied += 1
        if pending >= batch_size:
            flush()

    # A failed poll, decode or Redis insert bypasses this commit. Kafka
    # can replay the uncommitted changes when the updater restarts.
    flush()
    return applied, skipped


def queue_change(pipelines: dict, topic: str, message_key, value: dict | None) -> int | None:
    row = None if value is None else value.get("after") or value.get("before")
    found = key_for(topic, message_key, row)
    if found is None:
        return None
    target, db = found
    if value is None or value.get("op") == DELETE_OPERATION:
        pipelines[db].delete(target)
    elif value.get("op") in WRITE_OPERATIONS and value.get("after"):
        pipelines[db].set(target, json.dumps(value["after"], default=str))
    else:
        return None
    return db


if __name__ == "__main__":
    sys.exit(main())
