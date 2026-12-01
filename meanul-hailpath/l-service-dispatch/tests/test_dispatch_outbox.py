from decimal import Decimal
from unittest.mock import MagicMock

import pytest

from dispatch_service import outbox


def test_dispatch_retry_restores_cache_and_preserves_wire_identity(monkeypatch):
    connection = MagicMock()
    cursor = connection.__enter__.return_value.cursor.return_value.__enter__.return_value
    monkeypatch.setattr(outbox.postgres, "write_connection", lambda: connection)
    event_id = "00000000-0000-4000-8000-000000000001"
    cursor.fetchone.return_value = (
        1, 42, "trip_lifecycle", event_id, {"trip_id": 42, "fare_estimate": "13.25"},
        {"trip_id": 42, "status": "matched"},
    )
    broker, cache = MagicMock(), MagicMock()
    attempts = []

    def deliver(key, value, correlation_id):
        assert cache.set.call_count == len(attempts) + 1
        attempts.append((key, value, correlation_id))
        if len(attempts) == 1:
            raise TimeoutError

    broker.send_confirmed.side_effect = deliver
    with pytest.raises(TimeoutError):
        outbox.publish_one({"trip_lifecycle": broker}, cache, 600)
    cursor.execute.assert_called_once_with(outbox.NEXT_EVENT)

    assert outbox.publish_one({"trip_lifecycle": broker}, cache, 600)
    assert attempts[0] == attempts[1]
    assert attempts[0][1]["fare_estimate"] == Decimal("13.25")
    assert attempts[0][1]["event_id"] == event_id
    cursor.execute.assert_called_with(outbox.ACK_EVENT, (1,))
