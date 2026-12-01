# ClickHouse on one host

One process: `hailpath-clickhouse`. Grafana and `clickhouse-sink` use
HTTP 8123 and native 9000 on that process.

A second data copy on this host dies with the host. It does not buy
availability. There is nothing to coordinate.

Query names are the tables (`hailpath.trip_events`,
`hailpath.driver_positions`). There is no `*_local` table. Raw streams
use `MergeTree` or `ReplacingMergeTree` as appropriate for their event
identity. Rollups use `SummingMergeTree` or `AggregatingMergeTree`.
`ch-ddl-init` applies `ddl/` against this one server.

On a fresh volume, trip and offer rollups rebuild once a minute from
`trip_facts FINAL` and `dispatch_offers FINAL`, which resolve duplicates
before aggregation. Refreshes are staggered and each target is
replaced on a successful refresh. Trend panels use the 90-day TTL on
the source facts. Existing volumes require an explicit view migration
and preservation of totals from before the available source history.

Driver utilization merges distinct GPS sample states per hour, driver
and status before it sums fleet totals. The seven-day state TTL bounds
history without lengthening the raw GPS table's two-day TTL.

Container and server memory come from `.env` (`CH_MEM`,
`CH_MAX_SERVER_MEMORY`, `CH_MAX_QUERY_MEMORY`) so the cgroup and the
server ceiling move together. Losing the process loses the warehouse
until the volume is back.
