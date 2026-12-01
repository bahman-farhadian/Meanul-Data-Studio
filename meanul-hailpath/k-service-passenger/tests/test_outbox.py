from unittest.mock import MagicMock

import pytest

from passenger_service import outbox


def test_retry_after_missing_ack_reuses_the_committed_event(monkeypatch):
    connection = MagicMock()
    cursor = connection.__enter__.return_value.cursor.return_value.__enter__.return_value
    event_id = "00000000-0000-4000-8000-000000000001"
    cursor.fetchone.return_value = (42, event_id, {"trip_id": 42, "requested_at": 123})
    monkeypatch.setattr(outbox.postgres, "write_connection", lambda: connection)
    broker = MagicMock()
    broker.send_confirmed.side_effect = [TimeoutError, None]

    with pytest.raises(TimeoutError):
        outbox.publish_one(broker)
    cursor.execute.assert_called_once_with(outbox.NEXT_REQUEST)

    assert outbox.publish_one(broker)
    assert broker.send_confirmed.call_args_list[0] == broker.send_confirmed.call_args_list[1]
    cursor.execute.assert_called_with(outbox.ACK_REQUEST, (42, event_id))
