# h-bootstrap — prepares the stack, once

One-shot: schema, LION graph restore, zones, people, a seeded history,
ClickHouse load, then Redis `system:bootstrap:done`. Services wait on that
marker. Nothing here writes to Kafka.

Image pins, seed sizes, and memory are in the root `.env`. Laptop seed is
small (`SEED_DRIVERS=1060`, one day). UTC.

History is routed through pgRouting (`HISTORY_ROUTING_WORKERS`). Position
reports are thinned (`HISTORY_POSITIONS_PER_TRIP`). The generator is
seeded, so the same settings produce the same week.

## Files

| File | Purpose |
| --- | --- |
| `docker-compose.yaml` | `hailpath-bootstrap` and `graph-restore`. |
| `Dockerfile` | Python image. Graph restore uses the pgRouting image. |
| `migrations/*.sql` | Schema, in name order. |
| `bootstrap/` | The ten steps. |
| `graph-restore.sh` | Restores `routable-graph.dump`. |
| `lion-prepare/` | Builds that dump once, on the host. |
| `.env.example` | Standalone copy of the settings this piece reads. |

## Verify

From `meanul-hailpath/`:

```bash
make bootstrap
make verify-data
```

PostgreSQL's `bootstrap_seed` records the UTC anchor, manifest and verified
destination counts. Redis receives `system:bootstrap:done` after the loads
and their reconciliation finish. Check the marker and PostgreSQL and
ClickHouse counts with `make verify-data`.

## Running it again

After an interruption, `make bootstrap` regenerates the same window,
checks the manifest, and resumes incomplete destinations. Replaying a
partially written destination uses the original row identities.
ClickHouse reconciliation counts only rows inside each table's TTL.
Retry with the same seed settings, graph and calibration.

On a completed installation, `FORCE_RESEED=true` refreshes reference
data while keeping the recorded history. Bootstrap can restore a lost
Redis marker for the same verified PostgreSQL and ClickHouse volumes.
An older installation with its marker present can retain its original
history. Old seed rows without either readiness record need reconciliation
before migration because their original window and destination coverage
are unknown.

## Teardown

```bash
docker compose --profile init down      # this one-shot is already exited
```
