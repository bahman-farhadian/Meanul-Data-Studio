import importlib.util
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[3] / "z-config" / "reconcile-warehouse.py"
SPEC = importlib.util.spec_from_file_location("reconcile_warehouse", SCRIPT)
RECONCILE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(RECONCILE)


def test_reconciliation_separates_missing_and_duplicate_terminal_rows():
    expected = [
        {"trip_id": trip_id, "status": "completed", "ended_ms": 1000, "rider_id": 1,
         "driver_id": 2, "fare_final": "12.34", "driver_payout": "9.87"}
        for trip_id in (1, 2, 3)
    ]
    events = [{"layer": "events", **row} for row in expected]
    duplicate = {"layer": "facts", **expected[0], "trip_id": "1"}
    wrong_fare = {"layer": "facts", **expected[1], "fare_final": "12.35"}
    report = RECONCILE.compare_outcomes(expected, [*events, duplicate, duplicate, wrong_fare])
    assert report["events"]["different"] == 0
    assert report["facts"] == {
        "postgres_trips": 3, "missing": 1, "different": 1, "duplicates": 1,
        "examples": [3, 2, 1],
    }


def test_rollup_reconciliation_catches_a_wrong_zone_even_when_global_totals_match():
    metrics = ("trips", "revenue", "payout")
    values = {"bucket": "2026-12-01", "trips": "1", "revenue": "12.34", "payout": "9.87"}
    expected = [{**values, "pickup_zone_id": 1}]
    served = [{**values, "pickup_zone_id": 2}]
    report = RECONCILE.compare_buckets(expected, served, metrics)
    assert report["different"] == 2
    assert report["expected_totals"] == report["served_totals"]
