from unittest.mock import MagicMock

import pytest

from clickhouse_sink.__main__ import consume


@pytest.mark.parametrize("failure_point", ["collect", "flush", "poll"])
def test_failed_batch_never_commits_offsets(failure_point):
    consumer = MagicMock()
    consumer.poll_once.return_value = ("trip_lifecycle", "42", {"trip_id": 42})
    batches = MagicMock()
    batches.due.return_value = True
    shutdown = MagicMock()
    shutdown.requested = False
    collect = MagicMock()
    target = {"collect": collect, "flush": batches.flush, "poll": consumer.poll_once}[failure_point]
    target.side_effect = ValueError("injected failure")

    with pytest.raises(ValueError, match="injected failure"):
        consume(consumer, batches, shutdown, collect)

    consumer.commit.assert_not_called()
    assert batches.flush.call_count == (1 if failure_point == "flush" else 0)


def test_normal_shutdown_writes_tail_before_committing_offset():
    consumer = MagicMock()
    batches = MagicMock()
    shutdown = MagicMock()
    shutdown.requested = True
    actions = []
    batches.flush.side_effect = lambda: actions.append("flush") or 4
    consumer.commit.side_effect = lambda: actions.append("commit")

    assert consume(consumer, batches, shutdown, MagicMock()) == 4
    assert actions == ["flush", "commit"]
