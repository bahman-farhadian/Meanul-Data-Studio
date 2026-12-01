from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest
from psycopg.errors import UniqueViolation

from hailpath_common.ids import (
    LIVE_TRIP_SEQ_START,
    SEED_TRIP_DAY_CAPACITY,
    new_trip_id,
    seed_trip_id,
    trip_utc_day,
)
from passenger_service import __main__ as passenger


def test_seed_days_that_overlap_one_utc_day_have_disjoint_ids():
    utc_day = datetime(2026, 12, 2, tzinfo=timezone.utc)
    west = (utc_day + timedelta(hours=2)).astimezone(timezone(timedelta(hours=-5)))
    east = (utc_day + timedelta(hours=22)).astimezone(timezone(timedelta(hours=3)))
    assert len({west.date(), utc_day.date(), east.date()}) == 3
    assert trip_utc_day(west) == trip_utc_day(east) == 20261202
    ids = {seed_trip_id(moment, SEED_TRIP_DAY_CAPACITY - 1) for moment in (west, utc_day, east)}
    assert len(ids) == 3
    assert max(ids) < new_trip_id(utc_day, LIVE_TRIP_SEQ_START)


def test_request_batch_uses_the_range_reserved_by_postgres(monkeypatch):
    connection = MagicMock()
    cursor = connection.__enter__.return_value.cursor.return_value.__enter__.return_value
    cursor.fetchone.return_value = (LIVE_TRIP_SEQ_START + 22,)
    monkeypatch.setattr(passenger.postgres, "write_connection", lambda: connection)
    requested_at = datetime(2026, 12, 2, tzinfo=timezone.utc)
    trips = [{"rider_id": rider, "requested_at": requested_at} for rider in (1, 2)]

    passenger.store_requests(requested_at, trips)

    cursor.execute.assert_called_once_with(passenger.RESERVE_TRIP_IDS, {
        "utc_day": 20261202,
        "initial_last_seq": LIVE_TRIP_SEQ_START + 1,
        "count": 2,
    })
    assert [trip["trip_id"] for trip in trips] == [
        new_trip_id(requested_at, LIVE_TRIP_SEQ_START + 21),
        new_trip_id(requested_at, LIVE_TRIP_SEQ_START + 22),
    ]
    assert cursor.executemany.call_args_list[0].args == (passenger.INSERT_TRIP, trips)
    assert cursor.executemany.call_args_list[1].args[0] == passenger.outbox.INSERT_REQUEST


def test_duplicate_trip_does_not_return_a_publishable_batch(monkeypatch):
    connection = MagicMock()
    cursor = connection.__enter__.return_value.cursor.return_value.__enter__.return_value
    cursor.fetchone.return_value = (LIVE_TRIP_SEQ_START,)
    cursor.executemany.side_effect = UniqueViolation("duplicate trip id")
    monkeypatch.setattr(passenger.postgres, "write_connection", lambda: connection)

    assert "ON CONFLICT" not in passenger.INSERT_TRIP
    with pytest.raises(UniqueViolation):
        passenger.store_requests(datetime(2026, 12, 2, tzinfo=timezone.utc), [{"rider_id": 1}])
    assert cursor.executemany.call_count == 1
    assert connection.__exit__.call_args.args[0] is UniqueViolation
