from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from cache_updater import __main__ as updater
from hailpath_common.redis_client import DB_TRIP


def test_tombstones_count_toward_the_batch_limit():
    consumer = Mock()
    pipeline = Mock()
    shutdown = SimpleNamespace(requested=False)
    consumer.poll_once.return_value = ("cdc.trips", {"trip_id": 42}, None)
    consumer.commit.side_effect = lambda: setattr(shutdown, "requested", True)

    assert updater.consume(consumer, {DB_TRIP: pipeline}, shutdown, 1, 2.0) == (1, 0)
    pipeline.delete.assert_called_once_with("trip:42")
    pipeline.execute.assert_called_once()
    consumer.commit.assert_called_once()


def test_failed_redis_batch_does_not_commit_kafka_offsets():
    consumer = Mock()
    pipeline = Mock()
    shutdown = SimpleNamespace(requested=False)
    consumer.poll_once.return_value = ("cdc.trips", {"trip_id": 42}, None)
    pipeline.execute.side_effect = RuntimeError("Redis unavailable")

    with pytest.raises(RuntimeError, match="Redis unavailable"):
        updater.consume(consumer, {DB_TRIP: pipeline}, shutdown, 1, 2.0)
    consumer.commit.assert_not_called()
