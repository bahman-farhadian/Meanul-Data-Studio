# o-service-archiver — keeps `trips` down to what is still transactional

The archiver keeps operational PostgreSQL storage bounded once ClickHouse
has received the analytical history.

## What it does

Each tick scans terminal trips past `ARCHIVER_RETENTION_HOURS` without
active dispatch or pending outbox work. The indexed order is `ended_at`
then `trip_id`. Full scans continue from their last cursor on the next tick.

The archiver reads ClickHouse for the terminal status, end time, rider,
driver, fare, and payout, plus the outcome of each recorded dispatch offer.
It locks and rechecks confirmed PostgreSQL rows before deleting the trip,
its ratings and its offers in one transaction. If a warehouse query fails
or a receipt is missing, the affected trips and children stay in PostgreSQL.
Restore delivery and let the next pass recheck those rows. If the required
warehouse history has expired, investigate recovery before removing any
retained PostgreSQL data.

## What is lost on prune

Pruning removes the exact route and point geometries, the operational
attributes, and individual ratings. Driver and passenger rating summaries
remain in PostgreSQL. ClickHouse retains the published trip and offer
metrics for their warehouse retention windows.

## Files

| File | Purpose |
| --- | --- |
| `docker-compose.yaml` | The `archiver-service` service. |
| `Dockerfile` | Two stages; runs as a normal user. |
| `archiver_service/__main__.py` | The loop and the prune query. |
| `archiver_service/receipts.py` | ClickHouse receipt queries. |
| `.env.example` | Template for the untracked `.env`. |

## Environment variables (`.env`)

| Variable | Default | Purpose |
| --- | --- | --- |
| `ARCHIVER_TICK_MINUTES` | `15.0` | How often a prune pass runs. |
| `ARCHIVER_RETENTION_HOURS` | `24` | Minimum post-trip age before receipt verification. |
| `ARCHIVER_BATCH_SIZE` | `5000` | Candidates examined per batch. |
| `ARCHIVER_MAX_BATCHES_PER_TICK` | `20` | Ceiling on one tick's own work. |
| `PG_*` | see `.env.example` | Connection; password must match piece a. |
| `CH_*` | see `.env.example` | Warehouse connection for receipt reads. |

## Verify

```bash
# Age-eligible and active counts. Receipt status is in the archive log.
docker compose exec hailpath-postgres psql -U postgres -d hailpath -c \
  "SELECT
     count(*) FILTER (WHERE ended_at IS NOT NULL AND ended_at < now() - interval '24 hours') AS past_retention,
     count(*) FILTER (WHERE ended_at IS NULL) AS still_active,
     count(*) AS total
   FROM trips;"

docker compose logs hailpath-archiver --since 20m
```

The laptop template examines at most 5,000 candidates every 15 minutes.
The configured base rate is 4.55 requests per minute, or roughly 68 per
tick before demand weighting. This is a configuration comparison. Measure
actual cost using `examined`, `waiting_for_receipt`, `this_tick`, and
`seconds` in the archive log during an isolated backlog and recovery run.

`make verify-sample` records the same counts and elapsed time for one
trip in `archiver-receipts.json`. It covers a missing receipt, a partial
receipt, and pruning after both warehouse writes. A laptop-scale backlog
run is needed to measure throughput.
