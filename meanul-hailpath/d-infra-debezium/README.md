# d-infra-debezium — PostgreSQL CDC into Kafka

Kafka Connect with the Debezium PostgreSQL connector. WAL changes become
Avro messages on `cdc.<table>`. `cache-updater` applies those to Redis.

The worker can start as soon as Kafka and Schema Registry are up. Register
the connector only after `h-bootstrap` has created the OLTP tables.

## Connector

Definition: `connectors/hailpath-pg.json`. Password is injected at
`make cdc-register`. Slot `hailpath_debezium`, publication `hailpath_pub`,
`pgoutput`. Geometry column `hailpath.trips.route` is excluded. Topics
`cdc.*` are compacted, RF 1.

While the slot exists, Postgres keeps WAL the slot has not read. If this
piece is removed for good, delete the connector, then drop the slot and
publication.

## Files

| File | Purpose |
| --- | --- |
| `docker-compose.yaml` | `hailpath-debezium` and `connector-register`. |
| `converter-prepare.sh` | Downloads Avro converter jars matching `AVRO_CONVERTER_VERSION`. |
| `connectors/hailpath-pg.json` | Connector config, no password. |
| `connectors/register.py` | Register the connector and wait for its task. |
| `verify-cdc.py`, `slot-health.sql` | Live CDC gate and WAL samples. |
| `.env.example` | Standalone copy of the settings this piece reads. |

Host port: `127.0.0.1:${PROXY_DEBEZIUM_PORT:-8083}` (loopback only). Image,
cgroup, and heap are in the root `.env`. Laptop `DEBEZIUM_MEM=1280m` with
heap `-Xmx384m`: RSS after the CDC cut is ~830 MiB, which filled a 640m
cgroup. Do not shrink the heap to chase a percentage.

## Verify the live path

```bash
make verify-cdc
```

Run this after `cdc-register` with the passenger generator producing live
requests. It checks the connector and task state, validates the PostgreSQL
slot, and checks the broker's topic configuration. It then waits for a new
committed trip and checks its ID and version in Redis DB 3. The probe reads
existing traffic. A quiet stack reports that the live path could not be
verified. Set `CDC_CACHE_TIMEOUT` in the Make invocation to change the
90-second observation window.

## Measure and recover stalled WAL

Run `make cdc-wal` before an isolated outage, during the stall, and after
the connector resumes. Record the UTC sampling times and these fields:

- `slot.retained_wal_bytes` estimates retained history from the
  slot's restart LSN to the current WAL position. Compare successive
  samples to measure bytes retained per minute.
- `slot.unconfirmed_wal_bytes` measures the distance from the position
  acknowledged by Debezium. Check that the gap drains after recovery.
- `pg_wal_bytes` measures file sizes in the WAL directory. Check filesystem
  headroom separately. Record `max_slot_wal_keep_size` and `safe_wal_size`
  with each sample.

`make verify-sample` leaves a temporary logical slot unread during a bounded
write burst on isolated PostgreSQL. It then reads the same slot through
`pgoutput`, verifies all inserted rows were decoded, and checks that the
confirmed LSN covers the burst's commit. The scratch artifact
`cdc-wal-stalled.json` records the before, stalled, and recovered readings.
Use the deployed Connect task and workload for the live outage measurement.

For a disposable connector outage test, set
`HAILPATH_SAMPLE_CONNECT_PLUGIN_DIR` to the prepared
`hailpath-connect-plugins/confluent-avro-converter` directory and run
`make verify-sample`. The Debezium image must already be present locally.
The test stops and starts the sample connector and checks WAL catch-up and
the corresponding trip in Redis. It writes `debezium-outage.json` when it
passes. The default sample suite skips this test.

If a usable slot stops advancing, inspect the Connect task status and logs
for the source of the stall. Restore the database, broker, converter, or
credentials as appropriate. Resume a paused connector or restart its failed
task on the same slot and offsets, then watch its confirmed LSN advance.
Run `make verify-cdc` once the backlog drains.

If PostgreSQL reports a lost slot or an invalidation reason, identify the
missing LSN range and treat the cache as potentially stale. Plan a fresh
Debezium snapshot and cache reconciliation together. A snapshot of current
rows cannot recreate missing deletes, so the recovery must also remove
keys for rows that no longer exist. Compare the rebuilt Redis domains with
PostgreSQL and pass the live probe before relying on the cache.

Keep the WAL limit unchanged until the expected outage duration and
measured WAL growth fit within the available disk headroom and the recovery
has been exercised.

References: [PostgreSQL replication slot metrics](https://www.postgresql.org/docs/18/view-pg-replication-slots.html),
[Debezium snapshots](https://debezium.io/documentation/reference/stable/connectors/postgresql.html#postgresql-snapshots).

## Teardown

```bash
docker compose down
```

To remove CDC for good (Postgres running):

```bash
docker compose exec hailpath-debezium curl -X DELETE http://localhost:8083/connectors/hailpath-pg
docker compose exec hailpath-postgres psql -U postgres -c "select pg_drop_replication_slot('hailpath_debezium');"
docker compose exec hailpath-postgres psql -U postgres -c "drop publication if exists hailpath_pub;"
```
