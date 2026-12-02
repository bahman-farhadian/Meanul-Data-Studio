"""Verify terminal trip facts and matching offer outcomes in ClickHouse."""

from hailpath_common import clickhouse
from hailpath_common.geo import to_millis

TRIP_FACTS = """
    SELECT trip_id, toString(final_status), toUnixTimestamp64Milli(ended_at),
           rider_id, driver_id, fare_final, driver_payout
    FROM hailpath.trip_facts FINAL
    WHERE trip_id IN {trip_ids:Array(UInt64)}
      AND event_date BETWEEN {first_day:Date} AND {last_day:Date}
"""

OFFER_OUTCOMES = """
    SELECT trip_id, groupUniqArray((sequence, driver_id, toString(status)))
    FROM hailpath.dispatch_offers FINAL
    WHERE trip_id IN {trip_ids:Array(UInt64)}
      AND event_date BETWEEN {first_day:Date} AND {last_day:Date}
    GROUP BY trip_id
"""

# Bound each array parameter as well as the PostgreSQL candidate batch.
QUERY_BATCH_SIZE = 500


def confirmed(candidates: list[dict]) -> list[dict]:
    """Return only trips whose retained facts and offer outcomes match."""
    client = clickhouse.client()
    received = []
    for start in range(0, len(candidates), QUERY_BATCH_SIZE):
        batch = candidates[start:start + QUERY_BATCH_SIZE]
        facts = {
            trip_id: tuple(fact)
            for trip_id, *fact in client.query(TRIP_FACTS, parameters={
                "trip_ids": [row["trip_id"] for row in batch],
                "first_day": min(row["ended_day"] for row in batch),
                "last_day": max(row["ended_day"] for row in batch),
            }).result_rows
        }
        matched = [row for row in batch if facts.get(row["trip_id"]) == (
            row["status"], to_millis(row["ended_at"]), row["rider_id"],
            row["driver_id"], row["fare_final"], row["driver_payout"],
        )]
        with_offers = [row for row in matched if row["offers"]]
        offers = {}
        if with_offers:
            offers = {
                trip_id: sorted(outcomes)
                for trip_id, outcomes in client.query(OFFER_OUTCOMES, parameters={
                    "trip_ids": [row["trip_id"] for row in with_offers],
                    "first_day": min(row["first_offer_day"] for row in with_offers),
                    "last_day": max(row["last_offer_day"] for row in with_offers),
                }).result_rows
            }
        received.extend(
            row for row in matched
            if not row["offers"] or [tuple(offer) for offer in row["offers"]] == offers.get(row["trip_id"])
        )
    return received
