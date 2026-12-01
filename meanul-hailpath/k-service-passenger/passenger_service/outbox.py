"""Publish committed ride requests and acknowledge them in PostgreSQL."""

from psycopg.types.json import Jsonb

from hailpath_common import postgres
from hailpath_common.geo import to_millis

INSERT_REQUEST = """
    INSERT INTO trip_request_outbox (trip_id, payload) VALUES (%s, %s)
"""
NEXT_REQUEST = """
    SELECT trip_id, event_id::text, payload
    FROM trip_request_outbox
    ORDER BY trip_id
    LIMIT 1
    FOR UPDATE SKIP LOCKED
"""
ACK_REQUEST = "DELETE FROM trip_request_outbox WHERE trip_id = %s AND event_id = %s"


def enqueue_requests(cursor, trips: list[dict]) -> None:
    cursor.executemany(INSERT_REQUEST, [
        (trip["trip_id"], Jsonb({**trip, "requested_at": to_millis(trip["requested_at"])}))
        for trip in trips
    ])


def publish_one(producer) -> bool:
    with postgres.write_connection() as conn, conn.cursor() as cur:
        cur.execute(NEXT_REQUEST)
        row = cur.fetchone()
        if row is None:
            return False
        trip_id, event_id, payload = row
        # A crash after Kafka accepts the event can replay it. Persisting
        # the same event ID gives both attempts one logical identity.
        producer.send_confirmed(trip_id, {**payload, "event_id": event_id}, correlation_id=trip_id)
        cur.execute(ACK_REQUEST, (trip_id, event_id))
    return True
