import importlib.util
import json
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "d-infra-debezium" / "verify-cdc.py"
SPEC = importlib.util.spec_from_file_location("verify_cdc", SCRIPT)
CDC = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CDC)


@pytest.mark.parametrize(
    ("connector", "tasks", "healthy"),
    [
        ("RUNNING", ["RUNNING"], True),
        ("RUNNING", [], False),
        ("RUNNING", ["FAILED"], False),
        ("PAUSED", ["RUNNING"], False),
    ],
)
def test_connector_and_task_must_both_run(connector, tasks, healthy):
    status = {
        "connector": {"state": connector},
        "tasks": [{"id": number, "state": state} for number, state in enumerate(tasks)],
    }
    if healthy:
        CDC.validate_connector(status, 1)
    else:
        with pytest.raises(RuntimeError, match="must be RUNNING"):
            CDC.validate_connector(status, 1)


@pytest.mark.parametrize(
    "problem",
    [{"active": False}, {"wal_status": "lost"}, {"invalidation_reason": "wal_removed"}],
)
def test_slot_health_rejects_stalled_or_invalid_slots(problem):
    slot = {
        "type": "logical", "database": "hailpath", "plugin": "pgoutput",
        "active": True, "wal_status": "reserved", "invalidation_reason": None,
        "restart_lsn": "0/1234", "confirmed_flush_lsn": "0/1240",
    }
    CDC.validate_slot({"database": "hailpath", "slot": slot}, "pgoutput")
    with pytest.raises(RuntimeError, match="active, valid and reserved"):
        CDC.validate_slot({"database": "hailpath", "slot": {**slot, **problem}}, "pgoutput")


def test_topics_must_exist_with_compact_cleanup():
    description = (
        "Topic: cdc.trips\tPartitionCount: 3\tConfigs: cleanup.policy=compact,min.insync.replicas=1\n"
        "\tTopic: cdc.trips\tPartition: 0\tLeader: 1\n"
        "Topic: cdc.drivers\tPartitionCount: 3\tConfigs: cleanup.policy=delete,compact\n"
    )
    CDC.validate_topics(description, {"cdc.trips"})
    with pytest.raises(RuntimeError, match=r"cdc.drivers, cdc.vehicles"):
        CDC.validate_topics(description, {"cdc.trips", "cdc.drivers", "cdc.vehicles"})


def test_cached_row_must_be_the_same_trip_and_at_least_the_observed_version():
    trips = [{"trip_id": 42, "updated_at": "2026-12-02T10:00:00.001+00:00"}]
    stale = {"trip_id": 42, "updated_at": "2026-12-02T10:00:00Z"}
    version = "2026-12-02T13:30:00.002+03:30"
    assert CDC.reflected_trip(trips, [None]) is None
    assert CDC.reflected_trip(trips, [json.dumps(stale)]) is None
    assert CDC.reflected_trip(trips, [json.dumps({"trip_id": 43, "updated_at": version})]) is None
    assert CDC.reflected_trip(trips, [json.dumps({"trip_id": 42, "updated_at": version})]) == 42
