import json
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest

from dispatch_service.pricing import Quote, quote_for
from hailpath_common.geo import day_period, to_millis
from hailpath_common.redis_client import hotspot_key

QUOTED_AT = datetime(2026, 12, 2, 15, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    ("age", "expected"),
    [(30, Quote(1.32, 0.8, True)), (-5, Quote()), (7 * 3600, Quote())],
)
def test_quote_uses_a_dated_pickup_zone_measurement(age, expected):
    observed_at = QUOTED_AT - timedelta(seconds=age)
    redis = Mock()
    redis.get.return_value = json.dumps({
        "demand_score": 0.8,
        "surge_multiplier": 1.32,
        "is_hotspot_trip": True,
        "computed_at": to_millis(observed_at),
    })

    assert quote_for(redis, 42, QUOTED_AT) == expected
    redis.get.assert_called_once_with(hotspot_key(42, day_period(QUOTED_AT)))


def test_quote_preserves_price_during_cache_schema_rollout():
    redis = Mock()
    redis.get.return_value = '{"demand_score": 0.8, "surge_multiplier": 1.32}'
    assert quote_for(redis, 42, QUOTED_AT) == Quote(1.32)
