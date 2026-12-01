# n-service-clickhouse-sink — every event into the analytics database

The last step of the pipeline, and the only writer ClickHouse has while the
stack runs. It reads domain events, derives duration errors, and inserts
in batches.

Built last on purpose: it is the piece that needs data from every other
service before it is worth running at all.

## What it writes where

| Topic | ClickHouse table |
| --- | --- |
| `driver_location` | `hailpath.driver_positions` |
| `rider_location` | `hailpath.rider_positions` |
| `trip_lifecycle` | `hailpath.trip_events` |
| `city_hotspots` | `hailpath.hotspot_history` |
| `trip_requests` | nothing — see below |

`trip_requests` is consumed but not stored. Every request also appears on
`trip_lifecycle`, either as a match or as `no_driver_found`, so storing both
would count the same trip twice.

## The enrichment

Dispatch captures the pickup-zone score and its hotspot classification at
quote time and persists them with the lifecycle events. The sink uses those
fields unchanged. During replay, a legacy event without quote context keeps
any annotation already stored for its event ID. An unseen event without quote
context gets null hotspot fields.

The sink derives `duration_delta_s` and `took_longer_than_predicted` from the
predicted and actual durations on the event.

## Batching, and why the timer matters

ClickHouse rewards large inserts and punishes small ones: every insert
creates a part on disk that later has to be merged away. Rows are therefore
collected and sent when the batch is big enough **or** when it has waited
long enough.

The time limit is not a detail. At three in the morning a batch might take
minutes to fill, and a dashboard should not be minutes behind the city.

## Position is saved last

The position in Kafka is committed only after ClickHouse has accepted the
batch. A crash in between repeats a batch, which shows up as a few duplicated
rows; committing first would lose those rows silently, which is far worse in
a table nobody ever re-reads.

If duplicates ever matter for a particular table, the fix belongs in
ClickHouse — a `ReplacingMergeTree` on a key — not in a weaker commit rule
here.

## Files

| File | Purpose |
| --- | --- |
| `docker-compose.yaml` | The `clickhouse-sink` service. |
| `Dockerfile` | Two stages; runs as a normal user. |
| `clickhouse_sink/batches.py` | The waiting rows, the column orders, and when to send. |
| `clickhouse_sink/__main__.py` | The loop: read, enrich, collect, insert, commit. |
| `.env.example` | Template for the untracked `.env`. |

## Environment variables (`.env`)

| Variable | Default | Purpose |
| --- | --- | --- |
| `SINK_BATCH_ROWS` | `5000` | Rows collected before an insert. |
| `SINK_FLUSH_SECONDS` | `5.0` | How long rows may wait, whatever the count. |
| `CH_*` | `hailpath-clickhouse`, `hailpath` | The one ClickHouse; password must match piece e. |
| `KAFKA_*`, `REDIS_*` | see `.env.example` | Connections; passwords must match pieces b and c. |

## Verify

```bash
# rows arriving in the last five minutes
docker compose exec hailpath-clickhouse clickhouse-client --user hailpath --password "$CH_PASSWORD" \
  --query "SELECT 'positions' AS what, count() FROM hailpath.driver_positions
             WHERE event_time > now() - INTERVAL 5 MINUTE
           UNION ALL
           SELECT 'trip events', count() FROM hailpath.trip_events
             WHERE event_time > now() - INTERVAL 5 MINUTE"

# the enrichment actually happened
docker compose exec hailpath-clickhouse clickhouse-client --user hailpath --password "$CH_PASSWORD" \
  --query "SELECT status, count(), avg(duration_delta_s), avg(hotspot_score)
             FROM hailpath.trip_events
            WHERE event_time > now() - INTERVAL 1 HOUR
            GROUP BY status"

# is it keeping up?
docker compose exec hailpath-kafka /opt/kafka/bin/kafka-consumer-groups.sh \
  --bootstrap-server hailpath-kafka:9092 --describe --group clickhouse-sink
```

Healthy looks like row counts rising steadily, `duration_delta_s` filled in
when both durations are available, `hotspot_score` consistent across
lifecycle rows with quote context, and consumer lag that settles after a burst.

Lag that only grows means one of two things: the batch settings are too
small for the message rate, or ClickHouse is refusing inserts — check its
logs for a memory limit before changing anything here.

## Where the numbers end up

ClickHouse refreshes the hourly summary from canonical trip facts.
Grafana queries aggregate `hailpath.trip_stats_hourly` at the requested
grain. See the [ClickHouse design](../e-infra-clickhouse/clickhouse-design.md).
