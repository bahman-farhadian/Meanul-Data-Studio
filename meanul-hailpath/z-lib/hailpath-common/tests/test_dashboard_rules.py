"""The dashboard rules refuse what they are supposed to refuse.

check-dashboards.py gained two structural rules with the marketplace tier:
every rate is sum(x)/sum(y), and no chart carries two units. A rule that
only ever runs against files that already pass is a rule nobody has seen
work - the same vacuous-pass problem Q0 exists to stop in the quality bars,
so both are exercised here in the failing direction as well as the passing
one.

Also checked: the committed JSON is exactly what render_dashboards.py
produces. The JSON is generated, and a panel edited in the browser and
pasted back would pass every other check while quietly becoming the source
of truth.
"""

from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

TESTS = Path(__file__).resolve().parent
# this file lives at meanul-hailpath/z-lib/hailpath-common/tests/
HAILPATH = TESTS.parents[2]
GRAFANA = HAILPATH / "f-infra-grafana"
JSON_DIR = GRAFANA / "provisioning" / "dashboards" / "json"


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, GRAFANA / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


CHECK = _load("hailpath_check_dashboards", "check-dashboards.py")
RENDER = _load("hailpath_render_dashboards", "render_dashboards.py")
PROBE = _load("hailpath_panel_probe", "panel-probe.py")


def test_a_rate_of_raw_columns_is_refused() -> None:
    """Two partial sums divided is not a rate, whatever it looks like."""
    bad = "SELECT completed / trips_ended AS r FROM hailpath.fulfilment_hourly"
    assert CHECK._check_ratios("x", 1, bad), "dividing raw rollup columns was accepted"


def test_an_average_of_a_rate_is_refused() -> None:
    bad = "SELECT avg(utilization) AS u FROM hailpath.driver_utilization_hourly"
    errors = CHECK._check_ratios("x", 1, bad)
    assert any("avg()" in e for e in errors), errors


def test_sum_over_sum_is_accepted() -> None:
    good = (
        "SELECT sum(completed) / sum(trips_ended) AS r "
        "FROM hailpath.fulfilment_hourly"
    )
    assert CHECK._check_ratios("x", 1, good) == []


def test_a_cast_around_the_sums_is_still_accepted() -> None:
    """Take rate divides a Float64 cast of two exact Decimal sums."""
    good = (
        "SELECT toFloat64(sum(revenue) - sum(payout_total)) / "
        "toFloat64(sum(revenue)) AS take_rate FROM hailpath.trip_stats_hourly"
    )
    assert CHECK._check_ratios("x", 1, good) == []


def test_two_units_on_one_chart_are_visible_to_the_checker() -> None:
    mixed = {
        "type": "timeseries",
        "fieldConfig": {
            "defaults": {"unit": "s"},
            "overrides": [
                {
                    "matcher": {"id": "byName", "options": "revenue"},
                    "properties": [{"id": "unit", "value": "currencyUSD"}],
                }
            ],
        },
    }
    assert CHECK._chart_units(mixed) == {"s", "currencyUSD"}


def test_overlapping_panels_are_refused() -> None:
    """Grafana reflows an overlap instead of refusing it, so the check must."""
    panels = [
        {"id": 1, "gridPos": {"x": 0, "y": 0, "w": 12, "h": 8}},
        {"id": 2, "gridPos": {"x": 6, "y": 4, "w": 12, "h": 8}},
    ]
    assert CHECK._check_layout("x", panels), "an overlap was accepted"


def test_panels_side_by_side_are_accepted() -> None:
    panels = [
        {"id": 1, "gridPos": {"x": 0, "y": 0, "w": 12, "h": 8}},
        {"id": 2, "gridPos": {"x": 12, "y": 0, "w": 12, "h": 8}},
        {"id": 3, "gridPos": {"x": 0, "y": 8, "w": 24, "h": 8}},
    ]
    assert CHECK._check_layout("x", panels) == []


def test_two_panels_with_one_id_are_refused() -> None:
    panels = [
        {"id": 1, "gridPos": {"x": 0, "y": 0, "w": 12, "h": 8}},
        {"id": 1, "gridPos": {"x": 12, "y": 0, "w": 12, "h": 8}},
    ]
    assert any("share id" in e for e in CHECK._check_layout("x", panels))


def test_every_charting_panel_states_a_unit() -> None:
    """Across every dashboard, not only the new one."""
    for path in sorted(JSON_DIR.glob("*.json")):
        dash = json.loads(path.read_text())
        for panel in dash.get("panels") or []:
            if panel.get("type") not in CHECK.CHARTS:
                continue
            assert CHECK._chart_units(panel), (
                f"{dash['uid']} panel {panel['id']} ({panel['title']!r}) "
                "declares no unit"
            )


def test_every_marketplace_panel_states_what_it_means() -> None:
    dash = json.loads((JSON_DIR / "hailpath-marketplace.json").read_text())
    panels = dash.get("panels") or []
    assert panels, "hailpath-marketplace has no panels"
    for panel in panels:
        assert (panel.get("description") or "").strip(), (
            f"panel {panel['id']} ({panel['title']!r}) has no description"
        )


def test_utilization_panels_say_the_seed_has_no_idle_time() -> None:
    """The seeded week is on_trip only, so these three panels read 100%.

    Labeling them is the step 11b decision. Seeding idle positions was
    the other option, and driver_positions is the heaviest table in the
    stack. The sentence has to stay on the panel a person actually reads.
    """
    note = (
        "h-bootstrap writes driver positions only along trip paths "
        "and only as on_trip"
    )
    history = json.loads((JSON_DIR / "hailpath-history.json").read_text())
    driver = json.loads((JSON_DIR / "hailpath-driver.json").read_text())

    def description(dash: dict, panel_id: int) -> str:
        panel = next(p for p in dash["panels"] if p["id"] == panel_id)
        return panel.get("description") or ""

    for text in (description(history, 6), description(driver, 5)):
        assert note in text, text


def test_the_committed_json_is_what_the_generator_writes() -> None:
    """The JSON is generated. Hand-editing it makes the generator a lie."""
    for dash in RENDER.ALL:
        path = JSON_DIR / f"{dash['uid']}.json"
        assert path.is_file(), f"{path.name} was never rendered"
        assert json.loads(path.read_text()) == dash, (
            f"{path.name} differs from render_dashboards.py - "
            "run it rather than editing the JSON"
        )


def test_the_marketplace_dashboard_passes_the_full_check() -> None:
    assert CHECK.check() == []


def test_the_probe_covers_every_panel_that_carries_a_query() -> None:
    """A prober that silently skips panels is worse than none."""
    expected = 0
    for path in sorted(JSON_DIR.glob("*.json")):
        dash = json.loads(path.read_text())
        for panel in dash.get("panels") or []:
            for target in panel.get("targets") or []:
                if (target.get("rawSql") or "").strip():
                    expected += 1
    assert expected > 0

    import contextlib
    import io

    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        assert PROBE.main() == 0
    sql = out.getvalue()
    assert sql.count("AS panel FORMAT TSVRaw;") == expected
    assert sql.count(" AS failed FROM (") == expected


def test_no_grafana_macro_survives_expansion() -> None:
    """A macro left in place is a syntax error, not a panel that runs."""
    import contextlib
    import io

    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        PROBE.main()
    sql = out.getvalue()
    for macro in ("$__timeFilter", "$__timeInterval", "$__fromTime", "$__toTime", "${"):
        assert macro not in sql, f"{macro} was not expanded"


def test_open_trips_may_be_empty_and_include_arrived() -> None:
    live = json.loads((JSON_DIR / "hailpath-live-ops.json").read_text())
    assert "'arrived'" in live["panels"][0]["targets"][0]["rawSql"]
    assert "count() > 0" not in dict(PROBE.checks("live-ops", 1, "status trips")).values()
    assert "count() > 0" in dict(PROBE.checks("history", 1, "time completed_trips")).values()


def test_probe_uses_dashboard_default_time_window() -> None:
    live = json.loads((JSON_DIR / "hailpath-live-ops.json").read_text())
    history = json.loads((JSON_DIR / "hailpath-history.json").read_text())
    query = "SELECT event_time FROM events WHERE $__timeFilter(event_time)"
    start = PROBE.window_start(live)
    assert "INTERVAL 15 MINUTE" in PROBE.expand(query, {}, start)
    start = PROBE.window_start(history)
    assert "INTERVAL 7 DAY" in PROBE.expand(query, {}, start)


def test_freshness_panels_require_a_timestamp_and_bound_the_lag() -> None:
    live = json.loads((JSON_DIR / "hailpath-live-ops.json").read_text())
    for panel_id in (2, 3):
        assert "maxOrNull(event_time)" in live["panels"][panel_id - 1]["targets"][0]["rawSql"]
        rules = PROBE.checks("live-ops", panel_id, "lag_s")
        assert ("lag_s", "countIf(isNull(lag_s)) = 0") in rules
        assert any("lag_s >= 0 AND lag_s < 120" in rule for _, rule in rules)


def test_the_panel_probe_is_wired_into_verification() -> None:
    root = (HAILPATH / "Makefile").read_text()
    assert re.search(r"^verify-dash:.*\bverify-grafana\b", root, re.M), (
        "make verify-dash does not run the panel probe"
    )
    grafana_make = (HAILPATH / "f-infra-grafana" / "Makefile").read_text()
    assert "panel-probe.py" in grafana_make


def test_a_substituted_variable_needs_no_shard_setting() -> None:
    """The probe still expands template variables. One server needs no product mode."""
    import contextlib
    import io

    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        PROBE.main()
    statements = [s for s in out.getvalue().split(";") if s.strip()]

    with_subquery = [s for s in statements if re.search(r"(?i)\bIN\s*\(\s*SELECT", s)]
    assert with_subquery, "no panel substituted a template variable"
    for statement in statements:
        assert "distributed_product_mode" not in statement


def test_the_probe_adds_no_product_mode() -> None:
    """The warehouse is one MergeTree. The probe does not add a shard setting."""
    assert PROBE.SUBQUERY_SETTINGS == ""


def test_no_grafana_table_asks_for_more_rows_than_it_draws() -> None:
    """A panel nobody scrolls is a panel showing a third of its answer."""
    for path in sorted(JSON_DIR.glob("*.json")):
        dash = json.loads(path.read_text())
        for panel in dash.get("panels") or []:
            if panel.get("type") != "table":
                continue
            sql = (panel.get("targets") or [{}])[0].get("rawSql") or ""
            assert CHECK._check_table_fits(dash["uid"], panel, sql) == [], (
                f"{dash['uid']} panel {panel['id']} ({panel['title']!r}) overflows"
            )


def test_a_table_that_overflows_is_refused() -> None:
    """The failing direction, and the arithmetic behind it."""
    tall_enough = {"id": 1, "title": "x", "gridPos": {"h": 20},
                   "targets": [{"rawSql": "SELECT 1 LIMIT 15"}]}
    assert CHECK._check_table_fits("x", tall_enough, "SELECT 1 LIMIT 15") == []

    too_short = {"id": 2, "title": "y", "gridPos": {"h": 8},
                 "targets": [{"rawSql": "SELECT 1 LIMIT 100"}]}
    assert CHECK._check_table_fits("x", too_short, "SELECT 1 LIMIT 100")

    no_limit = {"id": 3, "title": "z", "gridPos": {"h": 20},
                "targets": [{"rawSql": "SELECT 1"}]}
    assert CHECK._check_table_fits("x", no_limit, "SELECT 1")
