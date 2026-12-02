# Backend acceptance

Record the commit, UTC run time, and laptop profile with the evidence.
Keep the service and store logs for any failure. A passing run requires
the current checked-out revision and live ended routes.

## Isolated stores

Run `make verify-walk` and `make verify-sample` from `meanul-hailpath/`.
The sample suite uses the disposable `hailpath-goal-sample` Compose
project, fixed test ports and its own credentials. Its teardown removes
the sample volumes it created. It refuses to attach to an existing
sample project. It does not need the prepared LION assets.

The sample suite exercises bootstrap retry, the sink's failure between
insert and offset commit, the retained warehouse cutover, the
ClickHouse role boundaries, and missing receipts during pruning.
Collect the suite log and the artifacts from the run's evidence
directory. Set `HAILPATH_SAMPLE_SCRATCH` to choose their parent
directory. The suite creates one child directory per run. It records
`bootstrap-resume.json`, `sink-replay.json`, `warehouse-upgrade.json`,
`cdc-wal-stalled.json`, and `archiver-receipts.json`. The archiver
sample records a one-trip measurement. Use the live backlog run for
laptop-scale timings.

## Live laptop stack

Use an isolated local Docker daemon or an empty lab host. The full stack
uses fixed container names and a shared Docker network, so a different
Compose project name alone does not isolate it. Use a fresh
`HAILPATH_VOLUME_ROOT` with the prepared LION and plugin assets and
the laptop resource profile. Set the role-specific passwords through
the local environment file. Record all container states before starting.

For fresh installation, build and start the checked-out revision using
the root runbook. Once new trips have ended, run `make verify-backend`.
It runs `verify`, `verify-quality`, `verify-reconciliation`, `verify-walk`
and `verify-positions` in order. Collect all five outputs.
`verify-reconciliation` compares the settled time window in both stores.
It checks for missing, duplicated, unexpected, and differing terminal
events and facts, compares the recorded dispatch offers of those trips,
and verifies trip count, fare and payout by closed hour and day plus the
hourly offer funnel by pickup zone.

On a copy of the retained warehouse, run the migration with its dependent
services stopped. Preserve the old catalog and counts, the migration
output, `verify-ch`, and the reconciliation after rollups refresh.
Include the historical archive count and absence of the retired GPS
rollups from the active catalog. See the [warehouse runbook](../e-infra-clickhouse/README.md).

For the CDC outage, sample `make cdc-wal`, stop only Debezium on the
isolated stack, and leave the passenger service generating requests.
Record the failing CDC check, new PostgreSQL trip IDs missing from Redis,
WAL bytes, and time with the slot stalled. Restart Debezium on the same
slot, observe its confirmed LSN move and its pending bytes drain, then
repeat `verify-cdc` and `verify-backend`. Preserve the measured delta and
the retention setting. See the [Debezium runbook](../d-infra-debezium/README.md).

## Evidence to record

| Check | Evidence |
| --- | --- |
| Fresh install | Revision, profile, bootstrap readiness, source and warehouse counts, five gate results |
| Retained upgrade | Catalog comparison, preserved rows and totals, role checks and migration rerun |
| Bootstrap interruption | Last verified destination, failed destination, row counts and readiness after restart |
| Sink replay | Logical trip and offer counts, fares, payouts, and rollup totals before and after replay |
| CDC outage | Failed check, retained WAL delta, catch-up time, recovered Redis row, successful repeat |
| Archiver backlog | Age-eligible, examined, waiting, and pruned trips, child counts, elapsed time |
| Live routes | Count of recent ended routes, all three violation counts, mean route and chord lengths |
