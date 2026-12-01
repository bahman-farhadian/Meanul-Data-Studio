"""What a trip costs.

    fare = (base + per_km x kilometres + per_minute x minutes) x surge

The estimate is worked out at assignment, from the predicted duration. The
final fare is worked out at the end, from the real duration - so a trip that
ran into traffic costs more than it was quoted, and one that flew through
costs less.

The surge multiplier comes from how busy the pickup zone is, which closes
the loop: city-service scores demand, the score raises the price, and the
price is stored on the trip so it can be explained afterwards.
"""

import json
import math
from dataclasses import dataclass
from datetime import datetime

from hailpath_common import redis_client
from hailpath_common.geo import day_period, to_millis


@dataclass(frozen=True)
class Quote:
    surge: float = 1.0
    hotspot_score: float | None = None
    is_hotspot_trip: bool | None = None


def quote_for(redis, zone_id: int, quoted_at: datetime) -> Quote:
    """Capture the pickup zone's score alongside the fare multiplier."""
    raw = redis.get(redis_client.hotspot_key(zone_id, day_period(quoted_at)))
    if not raw:
        return Quote()
    try:
        hotspot = json.loads(raw)
        score = float(hotspot["demand_score"])
        surge = float(hotspot.get("surge_multiplier", from_score(score)))
    except (KeyError, TypeError, ValueError):
        return Quote()
    if not 0.0 <= score <= 1.0 or not math.isfinite(surge) or surge < 1.0:
        return Quote()

    observed = hotspot.get("computed_at")
    if observed is None:
        # A cache entry from before the event-time rollout can still price
        # the ride until it expires. It has no dated observation to attach.
        return Quote(surge)
    if not isinstance(observed, int):
        return Quote()
    age_ms = to_millis(quoted_at) - observed
    if not 0 <= age_ms <= redis_client.HOTSPOT_TTL_SECONDS * 1000:
        return Quote()
    flag = hotspot.get("is_hotspot_trip")
    return Quote(surge, score, flag if isinstance(flag, bool) else None)


def from_score(score: float) -> float:
    """Turn a demand score into a price multiplier.

    Stays at 1.0 until demand is clearly above normal, then rises gently and
    stops at 2.5. A multiplier that keeps climbing is a bug, not a feature.
    """
    if score <= 0.6:
        return 1.0
    return round(min(1.0 + (score - 0.6) * 1.6, 2.5), 2)


def fare(
    base: float, per_km: float, per_minute: float,
    route_km: float, seconds: int, surge: float,
) -> float:
    """The price of a trip, rounded to whole cents."""
    return round((base + per_km * route_km + per_minute * seconds / 60.0) * surge, 2)
