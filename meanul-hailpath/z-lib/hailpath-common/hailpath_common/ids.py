"""Integer entity ids. Prefixes exist only on print/log paths.

Stored keys are integers: driver/passenger/vehicle UInt32, trip UInt64.
Display form (`drv-0000001`) is formatting, not identity.
"""

from datetime import datetime, timezone

# UInt32. 106000 licensed vehicles fit; 7-digit display still fits.
DRIVER_ID_MAX = 4_294_967_295
# UInt64 layout: YYYYMMDD * 10_000_000 + seq. 10M trips per calendar day.
TRIP_ID_DAY_SCALE = 10_000_000
LIVE_TRIP_SEQ_START = 5_000_000
SEED_TRIP_DAY_CAPACITY = LIVE_TRIP_SEQ_START // 3


def driver_id(number: int) -> int:
    """The driver number as stored. `number` is 1..UInt32."""
    n = int(number)
    if n < 1 or n > DRIVER_ID_MAX:
        raise ValueError(f"driver_id {n} is outside 1..{DRIVER_ID_MAX}")
    return n


def passenger_id(number: int) -> int:
    """The passenger number as stored. Same range as driver_id."""
    return driver_id(number)


def vehicle_id(number: int) -> int:
    """One vehicle per driver today; the number is the driver number."""
    return driver_id(number)


def _utc(requested_at: datetime) -> datetime:
    if requested_at.tzinfo is None:
        return requested_at.replace(tzinfo=timezone.utc)
    return requested_at.astimezone(timezone.utc)


def trip_utc_day(requested_at: datetime) -> int:
    return int(_utc(requested_at).strftime("%Y%m%d"))


def new_trip_id(requested_at: datetime, seq: int) -> int:
    """UInt64: UTC calendar day * 10_000_000 + seq."""
    day = trip_utc_day(requested_at)
    s = int(seq)
    if not 0 <= s < TRIP_ID_DAY_SCALE:
        raise ValueError(f"trip seq {s} is outside 0..{TRIP_ID_DAY_SCALE - 1}")
    return day * TRIP_ID_DAY_SCALE + s


def seed_trip_id(requested_at: datetime, local_day_index: int) -> int:
    """Give each local calendar day that intersects a UTC day its own range."""
    day_offset = (requested_at.date() - _utc(requested_at).date()).days
    if not -1 <= day_offset <= 1:
        raise ValueError(f"unsupported local day offset: {day_offset}")
    if not 0 <= local_day_index < SEED_TRIP_DAY_CAPACITY:
        raise ValueError(f"seed index {local_day_index} exceeds the local day ID range")
    # Use the first range when the local and UTC dates agree.
    return new_trip_id(requested_at, (day_offset % 3) * SEED_TRIP_DAY_CAPACITY + local_day_index)


def format_driver_id(number: int) -> str:
    return f"drv-{int(number):07d}"


def format_passenger_id(number: int) -> str:
    return f"psg-{int(number):07d}"


def format_vehicle_id(number: int) -> str:
    return f"veh-{int(number):06d}"


def format_trip_id(trip_id: int) -> str:
    n = int(trip_id)
    day, seq = divmod(n, TRIP_ID_DAY_SCALE)
    return f"trp-{day}-{seq:07d}"
