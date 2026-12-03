# Hailpath task list

Make the single-host backend reliable from PostgreSQL through ClickHouse,
then redesign Grafana to showcase the simulation. Keep one task per change
and record the evidence before checking it off. Use the
[assessment contract](../ASSESSMENT.md) and [stack runbook](README.md).

## 1. Make trips recoverable

- [x] **Unify trip ID allocation.** Give seed and live trips a collision-safe
  contract across time zones and Redis resets. Verify that a duplicate insert
  cannot publish a request for a different ride.
- [x] **Make request delivery durable.** Write the trip and its outbound event
  in the same PostgreSQL transaction. Verify that a crash after the commit and
  before Kafka delivery still results in one logical request.
- [x] **Recover dispatch after restart.** Persist assignment and progress and
  publish lifecycle transitions from committed state. Exercise crashes after
  offer acceptance, assignment, pickup and completion. Trips must resume or
  reach an explicit terminal outcome without a duplicate assignment.

## 2. Make ClickHouse safe to replay

- [x] **Make ingestion and rollups idempotent across restarts.** Replay a batch
  and restart the sink after an insert but before offset commit. Canonical events
  and hourly and daily rollups must retain the same trip, offer, revenue and
  payout totals. This reopens the earlier sink deduplication claims.
- [x] **Define event time for demand and enrichment.** Count waiting riders from
  a stream that includes new requests, recover waiting state after restart,
  exclude stale traffic samples, and make historical hotspot enrichment stable
  under replay. Check the results against known request and telemetry sequences.

## 3. Harden bootstrap, CDC, and retention

- [x] **Make seed loading resumable.** Track progress per destination and set
  readiness only after reconciliation. Interrupt the load between tables,
  restart it, and verify that no rows are missing or duplicated.
- [x] **Make CDC verification fail on actual failures.** Require the connector
  and task to be running, the replication slot to be usable, and cache changes
  to arrive. Measure WAL retained by a stalled slot and document how to recover
  before enforcing a retention limit.
- [x] **Flush Redis batches on schedule.** Verify that a small final CDC batch
  reaches Redis within its flush window even if no more messages arrive.
- [x] **Gate pruning on warehouse receipt.** Simulate a sink outage and verify
  that eligible trips and their child rows stay in PostgreSQL until receipt is
  confirmed. Check backlog and prune costs against the laptop profile.

## 4. Verify schema evolution and clean up leftovers

- [x] **Make schema changes explicit for retained volumes.** Compare a fresh
  ClickHouse catalog with an upgraded one. Check table types, keys, retention,
  materialized views, permissions and data preservation. Confirm that retired
  GPS rollups are absent after an upgrade as well as a fresh install.
- [x] **Separate database privileges.** Give Grafana a read-only ClickHouse
  identity and separate writer and migration permissions. Review PostgreSQL
  service roles and published host ports. Verify that readers can query their
  data and cannot modify it.
- [x] **Remove confirmed leftovers.** Retire the unused `CDC_TOPIC_PATTERN`
  configuration. Check for callers of the legacy OSM builder and water-data
  target before retiring their scripts, settings and documentation.
  Repository search found no remaining callers. Cache updater subscriptions
  use `TOPIC_MAP`, and `make tiles-prepare` uses the LION graph.
- [x] **Pass the backend acceptance gate.** Exercise fresh installation,
  retained-volume upgrade, interrupted bootstrap, CDC outage and sink replay on
  an isolated stack. Reconcile PostgreSQL outcomes with ClickHouse events and
  rollups. Require `make verify`, `make verify-quality`,
  `make verify-walk`, and `make verify-positions` with live ended routes.
  Record counts, discrepancies and recovery results using the
  [backend acceptance runbook](z-docs/backend-acceptance.md).
  Measure prune backlog with the other services running.

## 5. Redesign Grafana after backend acceptance

- [x] **Review the map inside Grafana.** Inspect the basemap and overlays at
  the dashboard's actual viewport and zooms. Verify that streets, routes and
  positions are legible, correctly aligned and responsive on the laptop.
- [x] **Redesign the dashboard set around user questions.** Define the audience,
  decision, metric source, units, time range and visual encoding for each
  dashboard. Verify the panels with live data and check that empty or stale
  data is clear to the viewer. See the [dashboard decisions](f-infra-grafana/README.md#dashboard-decisions)
  and [final acceptance results](z-docs/backend-acceptance.md#december-3-2026-final-acceptance).

## Previous acceptance evidence

The [December 2 sample results](z-docs/backend-acceptance.md#december-2-2026-sample-results)
record the runtime evidence for the completed backend checks above.

On November 28, 2026, the fresh laptop deployment passed `make verify`,
`make tiles-health`, `make verify-walk` (135 tests), and
`make verify-positions` (21 ended routes with zero routing violations).
All 46 Grafana query targets passed and both freshness metrics measured
2 seconds. LION tiles were built from 172,512 routing edges and served
successfully. Those checks established fresh startup, live flow and tile
delivery. The December 2 and 3 runs added retained-volume, failure recovery,
and in-browser map evidence.
