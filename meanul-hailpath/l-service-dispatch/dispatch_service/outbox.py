"""Publish committed dispatch events in order, preserving IDs on retry."""

import json
from decimal import Decimal

from psycopg.types.json import Jsonb

from hailpath_common import postgres, redis_client

INSERT_EVENT = """
    INSERT INTO dispatch_outbox (trip_id, topic, payload, cache_state)
    VALUES (%s, %s, %s, %s)
"""
NEXT_EVENT = """
    SELECT outbox_id, trip_id, topic, event_id::text, payload, cache_state
    FROM dispatch_outbox ORDER BY outbox_id LIMIT 1 FOR UPDATE
"""
ACK_EVENT = "DELETE FROM dispatch_outbox WHERE outbox_id = %s"
MONEY_FIELDS = ("fare_estimate", "fare_final", "driver_payout")


class Writer:
    """The event sink used inside the caller's PostgreSQL transaction."""

    def __init__(self, cursor, topic: str, cache_state: dict | None = None):
        self.cursor = cursor
        self.topic = topic
        self.cache_state = Jsonb(cache_state) if cache_state is not None else None

    def send(self, key: int, value: dict, correlation_id: int) -> None:
        payload = {**value, "correlation_id": str(correlation_id)}
        for field in MONEY_FIELDS:
            if payload.get(field) is not None:
                payload[field] = str(payload[field])
        self.cursor.execute(INSERT_EVENT, (key, self.topic, Jsonb(payload), self.cache_state))


def publish_one(producers, redis, active_ttl: int) -> bool:
    """Refresh the event's Redis projection before sending and acknowledging it."""
    with postgres.write_connection() as conn, conn.cursor() as cur:
        cur.execute(NEXT_EVENT)
        row = cur.fetchone()
        if row is None:
            return False
        outbox_id, trip_id, topic, event_id, payload, cache_state = row
        for field in MONEY_FIELDS:
            if payload.get(field) is not None:
                payload[field] = Decimal(payload[field])
        if cache_state is not None:
            redis.set(redis_client.trip_active_key(trip_id), json.dumps(cache_state), ex=active_ttl)
        producers[topic].send_confirmed(
            trip_id, {**payload, "event_id": event_id}, correlation_id=trip_id,
        )
        if topic == "trip_lifecycle" and cache_state is None:
            redis.delete(redis_client.trip_active_key(trip_id))
        cur.execute(ACK_EVENT, (outbox_id,))
    return True
