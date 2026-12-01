"""Reduce duplicate writes within one sink process.

Kafka may redeliver events after a crash. Warehouse replacement keys and
rollup definitions preserve logical uniqueness when this cache is empty.
"""

from __future__ import annotations

from collections import OrderedDict


class SeenEvents:
    """Recently collected event IDs, with the oldest evicted first."""

    def __init__(self, capacity: int = 500_000) -> None:
        assert capacity > 0, capacity
        self.capacity = capacity
        self._ids: OrderedDict[str, None] = OrderedDict()
        self.rejected = 0

    def accept(self, event_id: str | None) -> bool:
        """True when this event is new and should be written.

        A message with no event_id is accepted rather than dropped. Losing
        real data because a producer is on an older schema is the worse
        failure of the two, and the quality bar that counts null event_ids
        is where that shows up loudly instead of silently.
        """
        if not event_id:
            return True
        if event_id in self._ids:
            self.rejected += 1
            return False
        self._ids[event_id] = None
        if len(self._ids) > self.capacity:
            self._ids.popitem(last=False)
        return True

    def __len__(self) -> int:
        return len(self._ids)
