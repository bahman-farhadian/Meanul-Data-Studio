# Meanul Data Studio — Assessment Standard

This file is the assessment contract for **every version** in this
repository. It is the high-level design rule for how a version may store
data, move data, generate data, and simulate activity. Later versions
inherit §§1–8 unchanged. A version adds a numbered profile at the end; it
does not replace this file.

A version is a sibling directory under the repo root. Today that is
`meanul-hailpath/` (NYC ride-hail). Future versions (streaming, flights,
finance, …) sit next to it and bind the same studio bars to their own
schema, topics, generators, and Makefile.

A bar that cannot be scored is not a bar. Grafana “looks correct” is not a
bar. A ratio without a threshold is not a bar.

Numeric thresholds and closed-set symbols in a version profile are copied
from that version’s shipped sources (SQL, Avro, ClickHouse DDL, Python).
If this file and those sources disagree, the sources win and this file is
wrong. `meanul-hailpath/z-lib/hailpath-common/tests/test_assessment_standard.py`
fails when the studio rules or the version-1 numbers drift from those
sources.

---

## 1. How a bar is scored

Every bar has all four of:

1. **Name** — what is being measured.
2. **Instrument** — an existing Makefile target, SQL file, pytest path, log
   field, HTTP GET, or a shipped source file. Studio-wide bars name the
   *kind* of instrument. A version profile binds that kind to a concrete
   command.
3. **Pass** — a numeric value, a required string, a required count, a
   closed set of symbols, or “exit 0”.
4. **Fail** — the complementary value. Silence, a screenshot, or a ratio
   without a threshold is not a fail line.

Commands named as `make …` in §9 run from `meanul-hailpath/` unless
noted. Other versions name their equivalents in their profile.

---

## 2. Not bars

These exist and may be read for diagnosis. They do **not** pass or fail a
version:

| Signal | Why it is not a bar |
| --- | --- |
| A dashboard “looks right” | Visual only. Tiles, if the domain has a map, are scored by HTTP. Simulation is scored by SQL, Avro, warehouse rows, and generator logs. |
| A heading/axis ratio with no threshold | Geometry relative to true north is not proof of following a network. Version 1’s `axis_share` / `both_axes_pct` are this class. |
| Seed knobs themselves (`SEED_*`, history days, request rate) | Config. The bar is that the stores match whatever those knobs are set to. |
| Empty last-window immediately after bring-up | Generators have not finished a cycle. Zero rows in a one-hour window is “not yet”, not a pass. |
| Cache empty in a domain that only live coordinators write | History is not required there. Version 1 Redis db 3 (live trips) is this class at `up`. |
| OLTP row count << seeded history after the archiver’s first ticks | Seeded history is older than retention. The warehouse keeps it. |
| A store process is down | The process behind that port is down. |

---

## 3. Roles every version implements

A version is a set of Docker components that map onto these roles. The
alphabetic directory prefixes (`a-infra-…`, `j-service-…`) are a version’s
build order, not the studio vocabulary. High-level design is written in
roles. A version profile states the directory that fills each role.

| Role | Responsibility |
| --- | --- |
| `oltp` | One PostgreSQL. Operational source of truth. Generators and coordinators write durable entity state here. |
| `cache` | One Redis. The read path for every service that is not the OLTP owner. |
| `broker` | One Kafka broker in KRaft mode, Schema Registry, ksqlDB, binary Avro. Cross-process events. |
| `cdc` | Debezium. PostgreSQL WAL → `cdc.*` topics. The only path from OLTP to cache. |
| `warehouse` | One ClickHouse. Analytics. Grafana queries this, nothing else. |
| `live-ui` | Grafana. Operational views on the warehouse tables. |
| `bootstrap` | One-shot: migrations, reference data, history, warehouse backfill, bootstrap-done marker. Then it exits. |
| `cache-updater` | Applies `cdc.*` to Redis. Idempotent last-write-wins. Does **not** wait for bootstrap. |
| `generator` | Long-running Faker service. One process, many simulated entities. Writes profiles/state to OLTP and high-frequency events to the broker. |
| `coordinator` | Matches, assigns, prices, or scores using cache + broker. May write OLTP. Must not become the read path for other services. |
| `warehouse-sink` | Broker → cache enrich → warehouse tables. Lookups from Redis, never from OLTP. |
| `archiver` | Deletes aged operational rows from OLTP. Analytics remain in the warehouse. |
| `stack-config` | Load balancer, assessment SQL, stack-wide templates. |
| `shared-lib` | Id minting, clients, clocks, geometry/helpers. One mint, one key name, one client. |

A version may have several `generator` and `coordinator` directories. It
may omit a geographic tile sidecar only when the domain has no map; the
profile must say so. It may not omit `oltp`, `cache`, `broker`, `cdc`,
`warehouse`, `bootstrap`, `cache-updater`, `warehouse-sink`, or
`shared-lib`.

---

## 4. Schema contract

Three copies of the same operational fact exist in a running version:
the OLTP row, the Avro record on the broker, and the warehouse row. They
are one schema in three physical forms. A closed set of symbols, an id
width, and a timestamp policy that disagree across those forms is a fail
even if each store is internally consistent.

### 4.1 OLTP (`oltp` + `bootstrap` migrations)

| # | Bar | Pass | Fail | Instrument kind |
| --- | --- | --- | --- | --- |
| S1 | Source of truth | After bootstrap, core entity tables exist and seeded counts equal the version’s knobs | Empty core tables, or counts that ignore the knobs | Version `verify-data` |
| S2 | Migrations | Plain ordered SQL (`001_*.sql`, `002_*.sql`, …), applied once by bootstrap | A second migration framework, or unordered ad-hoc DDL from generators | `bootstrap` migrations directory |
| S3 | Documents | Semi-structured payloads are PostgreSQL `jsonb`. No document database in compose | MongoDB (or equivalent) as a store for JSON-like payloads | Migrations; version compose |
| S4 | Closed sets | Status / type / period columns have a `CHECK (… IN (…))`. The symbol list is the Avro enum and the warehouse `Enum8` | A symbol accepted in one store and rejected in another | Pytest reads migrations, `.avsc`, warehouse DDL |
| S5 | Minted ids | Entity ids this codebase creates are minted in `shared-lib` only, as integers (`UInt32` / `UInt64`). Display prefixes are formatters, not stored keys | Ad-hoc `uuid4()` / string `drv-` keys in the warehouse | `shared-lib` id module; warehouse integer columns |
| S6 | External ids | TLC zone ids are `smallint` / `UInt16` (1..263). Other external codes stay `text` / `String` | Storing TLC LocationID as `text` or `FixedString` | Warehouse DDL vs the mint module |
| S7 | Foreign keys | Generated references (`REFERENCES`) exist. Bootstrap and live inserts satisfy them | Orphan `rider_id` / equivalent | Migrations; version `verify-data` |
| S8 | Time | Columns are `timestamptz`. Stored values are UTC (`TZ=UTC`). Demand / local calendars use `SIM_TIMEZONE` | Naive local time stored; slim image missing `tzdata` so `ZoneInfo` is silently UTC | Compose `TZ` / `SIM_TIMEZONE`; `shared-lib` clock helper |
| S9 | No tick table | High-frequency playhead / position / progress is **not** an OLTP tick table. OLTP may hold a last-known point on the entity row | `INSERT` per tick into Postgres | Migrations (absence of the tick table); warehouse table for the stream |
| S10 | CDC-unsafe columns | `geometry`, `bytea`, and other types Debezium cannot serialize are listed in the connector `column.exclude.list` | Geometry on a `cdc.*` topic (`DataException`) | CDC connector JSON |

### 4.2 Warehouse (`warehouse`)

| # | Bar | Pass | Fail | Instrument kind |
| --- | --- | --- | --- | --- |
| S11 | Client names | Services and dashboards query the warehouse table names (`hailpath.trip_events`, `hailpath.driver_positions`, …), never `*_local`, never Kafka, never Redis, never OLTP | Grafana SQL on `*_local` or on a `cdc.*` topic | Version dashboard check |
| S12 | Minted id type | Warehouse columns for minted ids are `UInt32` (driver/passenger/vehicle) and `UInt64` (trip). Zone is `UInt16` | `FixedString` / `String` for a mint this codebase controls | Warehouse DDL; `shared-lib` |
| S13 | Closed-set type | Warehouse columns for S4 sets are `Enum8` with the same symbols, same spelling | A new category silently accepted as a string | Warehouse DDL vs Avro vs `CHECK` |
| S14 | Event time | Event timestamps are `DateTime64(3, 'UTC')` (or equivalent UTC DateTime64) | Timezone-less DateTime, or a non-UTC timezone | Warehouse DDL |
| S15 | One server | The one ClickHouse answers, and its tables use a MergeTree engine | Server down, or a queried table missing | Version `verify-ch` |
| S16 | TTL | High-volume playhead tables declare a TTL. Business-event tables keep a longer TTL than playhead | Unbounded playhead growth | Warehouse DDL |

The laptop profile publishes PostgreSQL and ClickHouse on loopback.
Grafana uses a SELECT-only warehouse login. Ingestion uses an identity
with source-table INSERT grants, and schema changes use the separate
migration login. `make verify-ch` checks the live grants, and
`make verify-sample` exercises both permitted and denied operations.

### 4.3 Alignment

| # | Bar | Pass | Fail | Instrument kind |
| --- | --- | --- | --- | --- |
| S17 | Three-copy alignment | For every closed set that exists in more than one store, the symbol lists are equal. For every minted id, the width is equal | Drift between migration, `.avsc`, and DDL | Pytest in `shared-lib` / version tests |
| S18 | Field names | Avro field names that the sink writes are the warehouse column names, or the sink has an explicit rename. Silent mismatch is a fail | Sink insert errors / NULLs where the producer sent a value | `.avsc` vs warehouse DDL vs sink |

---

## 5. Message-broker contract

Cross-process events travel on Kafka as binary Avro. The Schema Registry
is the schema. JSON on a declared topic, or a consumer that joins OLTP to
interpret a message, is a fail.

| # | Bar | Pass | Fail | Instrument kind |
| --- | --- | --- | --- | --- |
| B1 | Encoding | Every declared (non-CDC) topic has a `.avsc` in the broker piece. Producers use the shared Avro producer (`acks=all`, idempotent) | JSON/plaintext on a declared topic; fire-and-forget producer | Broker `schemas/` vs `topics.tsv`; `shared-lib` Kafka client |
| B2 | Topic inventory | Declared topics live in one TSV (or equivalent) the create-topics one-shot reads. `cdc.*` are **not** in that list — Debezium creates them | Hand-created `cdc.*` in the TSV; a producer topic with no `.avsc` | `topics.tsv`; CDC connector |
| B3 | Durability | Declared topics replication factor 1. The one replica is in sync. Write quorum `min.insync.replicas=1` | A declared topic missing, or its replica not in sync, while the broker is up | Version `verify-kafka`; create-topics script |
| B4 | Entity keys | The TSV `key` column is the entity id. All messages about one entity keep order on one partition | Unkeyed high-volume stream; key that is not the entity | `topics.tsv` |
| B5 | CDC | Connector and task `RUNNING`. Replication slot active, `wal_status` `reserved`. One compact `cdc.<table>` topic per included table. New committed trip reaches Redis | Unusable slot, failed task, missing topic, or stalled cache | Version `verify-cdc` |
| B6 | No OLTP reads on the consume path | Consumers of broker events look up enrichment in Redis. They do not `SELECT` OLTP for joins | Sink or coordinator querying Postgres per event | Sink / coordinator source |
| B7 | Cache before announce | If a consumer of an event needs cache state the producer owns, that write happens **before** the produce | Event arrives, cache key empty, generator skips the real path | Coordinator source order; live simulation bars |
| B8 | `cdc.*` vs declared | `cdc.*` carry OLTP row images for the cache. Declared topics carry domain events for coordinators and the warehouse. A generator does not publish a domain event by writing OLTP and hoping CDC fans it out to the warehouse | Warehouse fed only from CDC row images for a high-frequency stream | Connector `table.include.list`; warehouse-sink subscriptions |

The replication slot this bar scores is `hailpath_debezium`.

---

## 6. Cache contract

| # | Bar | Pass | Fail | Instrument kind |
| --- | --- | --- | --- | --- |
| C1 | Read path | Services that are not the OLTP owner read Redis, not PostgreSQL | `PG_HOST` used for a lookup/join in a generator, sink, or dashboard | Source; compose |
| C2 | Fill path | PostgreSQL changes reach Redis only via Debezium CDC over Kafka | A generator writing Redis copies of rows it also wrote to OLTP (split brain) | `cache-updater`; generators |
| C3 | Logical DBs | Entity domains occupy declared Redis logical databases in `shared-lib`. Diagnosis is `DBSIZE` per db, not a scan of db 0 | Ad-hoc db numbers in a service | `shared-lib` Redis client |
| C4 | Idempotent apply | `cache-updater` upserts are last-write-wins per key. Replay is safe | Read-modify-write across two CDC streams into one key | `cache-updater` |
| C5 | Bootstrap exception | `cache-updater` does not wait for the bootstrap marker. Every `generator`, `coordinator`, `warehouse-sink`, and `archiver` does | Updater waits (deadlock: it is what fills the cache). A generator producing against an empty schema | Source: `wait_for_bootstrap` present or absent |
| C6 | Domain fill | After the CDC snapshot has drained, the Redis db for each seeded entity domain is non-zero | Seeded-domain db still 0 after CDC | Version `verify-data` Redis dbsize; `lag` on the updater group |

---

## 7. Data-generation contract

Generation is a studio feature, not a version trick. Faker produces
internally consistent records that satisfy the schema in §4. Pacing is
config. Services simulate *pools*, not one container per person.

| # | Bar | Pass | Fail | Instrument kind |
| --- | --- | --- | --- | --- |
| G1 | Marker first | Generators call `wait_for_bootstrap` (or the version’s equivalent) before producing. The marker is a Redis key set as bootstrap’s last act | Generating against unmigrated / unseeded OLTP | `shared-lib` lifecycle; version `verify-data` marker |
| G2 | Cache then produce | A generator that reads profiles from Redis waits for at least one key in its domain after bootstrap | Process exits or produces while its cache db is empty | Generator source `wait_for`; version `lag` |
| G3 | Seed equals knobs | After bootstrap, OLTP counts for seeded entities equal `SEED_*` (or the version’s names). Reference datasets the version ships (zones, catalog, graph) are non-zero | Count 0 with knobs > 0. Graph/catalog 0 means the import did not run | Version `verify-data` |
| G4 | History then live | Warehouse business-event count after bootstrap is at least the version’s history product (days × per-day). Live traffic then appends | 0 warehouse events after a finished `up` | Version `verify-data` |
| G5 | One process, many entities | One container per generator role, internally multiplexing the pool | One container per simulated person | Compose service list |
| G6 | Independent generators | Two sides of a marketplace (or producer/consumer pair) are separate processes that happen to share ids, not one loop writing both streams | A single loop duplicating one simulation onto two topics | Generator source |
| G7 | Schema-valid Faker | Inserts satisfy `CHECK`, foreign keys, and minted id shape. A write error on warehouse `FixedString` / `Enum8` is a generation bug | Mixed prefixes; status string outside S4 | OLTP errors; warehouse insert errors; unit tests |
| G8 | Pacing is config | Volume, rate, and time-of-day weights come from `.env` / settings, not literals in the service | Hard-coded fleet size or request rate in a generator | Settings modules; `.env.example` |
| G9 | Internally consistent | Where the version has a real reference surface (street graph, catalog, schedule), Faker draws from it. Random points that ignore that surface are a fail of §8, not a style choice | Lat/lon uniform in a bounding box that includes water / off-catalog ids | Version simulation SQL; generator source |
| G10 | Secrets | `.env` is untracked. No passwords, tokens, or connection strings in git | `.env` committed; a secret in a fixture | `.gitignore`; source |

### 7.1 Data-quality bars (version 1: `make verify-quality`)

G1–G10 above prove generation ran and produced rows of the right shape.
These prove the rows can be *trusted*. Every one is **structural** — an
invariant that must hold whatever the seed knobs say. That is the whole
distinction: a bar whose value moves with `SEED_DRIVERS` measures the
seed settings, not the pipeline, and belongs in `make profile`, which is
for reading rather than for passing.

| # | Bar | Pass | Fail |
| --- | --- | --- | --- |
| Q0 | There is data to judge | None of `trip_events`, `dispatch_offers`, `driver_positions`, `trip_facts` is empty | All four empty. A count of violations is 0 on an empty warehouse, and that is not a pass |
| Q1 | Every event id is unique | `count() = uniqExact(event_id)` after `FINAL` on all five event tables | A duplicate event ID survives storage-key deduplication |
| Q2 | No blank event id | Zero all-zero UUIDs | Any. A row the sink cannot dedupe on |
| Q3 | No negative milestone lag | Zero negative `match_s`, `accept_s`, `arrive_s`, `wait_s`, `ride_s`, or `total_s` | Any. A trip whose clock runs backwards |
| Q4 | Arrival follows acceptance | Zero trips arrived-without-accepted, or started-without-arrived | Any |
| Q5 | No-show only after arrival | Zero `rider_no_show`/`wait_too_long` with no `arrived_at` | Any. A driver cannot report a no-show without being there |
| Q6 | One acceptance per trip | Zero trips with more than one accepted offer | Any. Two cars sent to one rider |
| Q7 | Offer chains have no gaps | `count() = max(sequence)` per trip | Any. Dispatch lost track of its own search |
| Q8 | Unmatched trips took no offer | Zero `no_driver_found` trips with an accepted offer | Any |
| Q9 | Party fits the tier's seats | Zero trips with `passenger_count > 4` outside `xl` | Any |
| Q10 | No fare without completion | Zero non-completed trips carrying `fare_final` | Any. Revenue that was never earned |
| Q11 | No completion without fare | Zero completed trips missing `fare_final` | Any |
| Q12 | Payout never exceeds fare | Zero trips where `driver_payout > fare_final` | Any |
| Q13 | Every ended trip has a fact | `uniqExact(trip_id)` over terminal events equals `trip_facts` rows | Any gap. The materialized view is not firing |
| Q14 | No offer for an unknown trip | After the settle window, every `dispatch_offers` trip ID appears in `trip_events` or retained `trip_facts` | Any orphan |

### 7.2 Capacity (version 1: `make capacity`)

Bytes per row is the number that transfers between scales; a current
total does not. The projection multiplies it by full-scale
`SEED_DRIVERS` over the value actually in use, and must leave **30%
headroom** against the one server's quota — a
warehouse planned to exactly fill its disk cannot merge, because a merge
needs room for the new part before it can drop the old ones.

**Partition granularity follows the TTL, not a house style.** A table
expiring in three days partitions by day, so the expiry drops a
directory; under a monthly partition it would rewrite the whole month
minus the expired rows, every time, on the heaviest table in the stack.
A table keeping 90 days partitions by month, because daily would give it
ninety parts for nothing. `test_partition_granularity_follows_the_ttl`
holds both halves.

Retention is measured, not chosen. The business-record tables were set to
365 days by assumption and cut to 90 once `make capacity` put a number on
them: this project's full-scale scope is seven days of history, so a year
of retention provisions for fifty-two times more data than will ever
exist.

`make up` does not rebuild images. A code change is `make build` then
bring-up. Downloads (maps, catalogs) are not required on every destroy.
That is an operations rule, not a data-quality bar; the version Makefile
help must say it.

---

## 8. Simulation-accuracy contract

Simulation is the generators and coordinators walking the schema and the
broker in the real order, on the real constraint surface. The warehouse
must see that walk. A dashboard is not the proof.

| # | Bar | Pass | Fail | Instrument kind |
| --- | --- | --- | --- | --- |
| M1 | Constraint surface | Simulated motion or choice stays on the domain’s network (streets, catalog, schedule, …). The version profile names the surface and a membership/distance test with a numeric fail line | Euclidean hop; off-network point; off-catalog id | Version SQL / pytest named in the profile |
| M2 | State machine | Lifecycle symbols are walked in the declared order. After live traffic, warehouse rows per entity > 1 (the walk, not only the terminal) | Live stack with `rows_per_entity` = 1 forever | Warehouse profile query |
| M3 | Side-effect order | Durable OLTP write and the cache write a consumer needs both happen before the broker announce (B7) | Announce first → empty cache → generator falls off the constraint surface | Coordinator source; M1 live |
| M4 | Empty window is not a pass | A last-window count of 0 means wait and re-run. Off-network = 0 with trips = 0 is not a pass | Treating a silent window as green | Version profile |
| M5 | Playhead on the broker | High-frequency telemetry is Avro on a declared topic → warehouse. OLTP last-known is a timer, not the stream | Per-tick OLTP inserts | S9; warehouse freshness |
| M6 | Dashboards are not the score | Live-ui health is process + HTTP + “queries the warehouse tables”. Generation quality is G* and M* | Screenshot of Grafana | Version `grafana-health` / dashboard check |

A version that has a map additionally scores local tiles (HTTP 200
`image/png` from the version’s tile endpoint, no third-party tile CDN). A version
that does not have a map says so in its profile and skips that bar.

---

## 9. Version 1 — `meanul-hailpath` (NYC ride-hail)

This profile binds §§3–8 to shipped files and Makefile targets in
`meanul-hailpath/`. Commands run from that directory.

### 9.1 Role mapping

| Role | Directory |
| --- | --- |
| `oltp` | `a-infra-postgres` |
| `cache` | `b-infra-redis` |
| `broker` | `c-infra-kafka` |
| `cdc` | `d-infra-debezium` |
| `warehouse` | `e-infra-clickhouse` |
| `live-ui` | `f-infra-grafana` (Grafana **and** `hailpath-tiles`) |
| `bootstrap` | `h-bootstrap` |
| `cache-updater` | `i-service-cache-updater` |
| `generator` | `j-service-driver`, `k-service-passenger` |
| `coordinator` | `l-service-dispatch`, `m-service-city` |
| `warehouse-sink` | `n-service-clickhouse-sink` |
| `archiver` | `o-service-archiver` |
| `stack-config` | `z-config` |
| `shared-lib` | `z-lib` (`hailpath-common`) |

### 9.2 Studio bar → v1 instrument

| Studio | v1 binding |
| --- | --- |
| S1, G3, G4, C6 | `make verify-data` |
| S4, S12, S13, S17, G7 | `make verify-walk`; `test_assessment_standard.py` |
| S5 | `z-lib/hailpath-common/hailpath_common/ids.py` (integer driver/passenger/trip) |
| S8 | Compose `TZ=UTC`, `SIM_TIMEZONE`; `hailpath_common/geo.py` |
| S9, M5 | No `driver_positions` table in `h-bootstrap/migrations/`; ticks on `driver_location` → `hailpath.driver_positions` |
| S10 | `d-infra-debezium/connectors/hailpath-pg.json` `column.exclude.list` includes `hailpath.trips.route` |
| S11 | `make grafana-check` (uid `hailpath-clickhouse`, warehouse table names, no `maptiler`) |
| S15 | `make verify-ch` (one server, MergeTree engines) |
| B1, B2, B4 | `c-infra-kafka/topics/topics.tsv` + `c-infra-kafka/schemas/*.avsc` |
| B3 | `make verify-kafka`; `create-topics.sh` `--replication-factor 1` `min.insync.replicas=1` |
| B5 | `make verify-cdc` (connector `hailpath-pg`, slot `hailpath_debezium`, plugin `pgoutput`, `wal_status` `reserved`) |
| B7, M3 | Dispatch commits its transition and outbox row together. The publisher restores the Redis projection before calling `send_confirmed` to announce the event. |
| C3 | `hailpath_common/redis_client.py` DB 0–4 |
| C5 | `wait_for_bootstrap` in every generator/coordinator/sink/archiver; **absent** from `i-service-cache-updater` |
| G1 | Redis `system:bootstrap:done` = 1 via `make verify-data` |
| G5, G6 | Compose: one `driver-service`, one `passenger-service` |
| M1 | `make verify-positions` running `z-config/check-on-network.sql` |
| M2 | `make profile` section 2 `rows_per_trip` > 1 after live traffic |
| M4 | Last-hour `trips` = 0 → wait; do not pass §9.4 on an empty window |
| M6 + tiles | `make grafana-health`; `make tiles-health`; `make grafana-check` |
| Quality Q0–Q14 | `make verify-quality`; the pass line of each bar is §9.6 |

Version-1 not-bars (in addition to §2): `axis_share` / `both_axes_pct` in
`z-config/check-positions.sql` and `z-config/profile.sql` section 10b
(Manhattan streets are rotated ~29° from true north; ~0.71 is expected on
a real polyline). `make profile` section 1 (warehouse freshness) **is** a
bar (S15 / n-service-clickhouse-sink).

### 9.3 Component clauses

#### `a-infra-postgres`

One PostgreSQL (`hailpath-postgres`). Clients use `hailpath-postgres:5432`. Debezium uses that port.

| Bar | Pass | Fail | Instrument |
| --- | --- | --- | --- |
| Process | `pg_isready` on `nus-pg-1` | not accepting connections | `make verify-pg` |
| Write path | Clients use `hailpath-postgres:5432`. `PG_HOST` is `hailpath-postgres` | A service `PG_HOST` set to a `pg-*` hostname or a proxy | compose `PG_HOST` is `hailpath-postgres` |

#### `b-infra-redis`

One Redis (`hailpath-redis`). `make verify-redis` is a PING. Logical DBs are fixed in `z-lib/hailpath-common/hailpath_common/redis_client.py`:

| DB | Constant | Keys |
| --- | --- | --- |
| 0 | `DB_SYSTEM` | `system:bootstrap:done` |
| 1 | `DB_DRIVER` | `driver:*`, `vehicle:*`, geo available sets |
| 2 | `DB_PASSENGER` | `passenger:*` |
| 3 | `DB_TRIP` | `trip:*`, `trip:*:active` |
| 4 | `DB_DEMAND` | `hotspot:*`, `zone:*` |

| Bar | Pass | Fail | Instrument |
| --- | --- | --- | --- |
| Process | `PONG` from `hailpath-redis` | no reply | `make verify-redis` |
| Cache fill after CDC | db 1 non-zero (drivers+vehicles); db 2 equals seeded passengers once snapshot has drained | db 1 still 0 after CDC | `make verify-data` Redis dbsize line |

#### `c-infra-kafka`

One KRaft broker (`nus-kafka-1`), Schema Registry, and ksqlDB. Avro is under `c-infra-kafka/schemas/`. Topics are in `c-infra-kafka/topics/topics.tsv`. `cdc.*` are created by Debezium, not that TSV. Declared topics use replication factor 1. Partitions stay, so a key still orders on one partition. ksqlDB is how a SQL client reads that broker. Its topic replicas are 1.

| Bar | Pass | Fail | Instrument |
| --- | --- | --- | --- |
| Broker and RF | One broker; declared topics RF 1, ISR 1 | A declared topic missing, or its replica not in sync | `make verify-kafka` |
| ksqlDB | Every stream and table in `c-infra-kafka/ksql/*.sql` is registered, and every persistent query is RUNNING. Names and client settings are §9.6 | A declared object is missing, or a query is not RUNNING | `make verify-ksqldb` |

Version-1 declared topics: `driver_location`, `rider_location`,
`trip_requests`, `trip_lifecycle`, `dispatch_offers`, `city_hotspots`,
`segment_traffic_updates`.

Every record on every one of them carries the same envelope — `event_id`,
`event_version`, `producer`, `correlation_id` — stamped by the producer,
never by a caller. `event_id` is load-bearing rather than decorative:
ClickHouse does not deduplicate on its own (`ReplacingMergeTree` collapses
only eventually, only within a partition, and only on merge), so the sink
refuses an `event_id` it has already written and that is what makes every
count downstream trustworthy.

Money crosses the wire as Avro `decimal(10,2)`, matching `numeric(10,2)`
in Postgres and `Decimal64(2)` in ClickHouse — one representation end to
end, with no `double` in the middle. fastavro rejects a float for such a
field, so this cannot be got wrong quietly.

#### `d-infra-debezium`

Connector `hailpath-pg`, slot `hailpath_debezium`, plugin `pgoutput`.

| Bar | Pass | Fail | Instrument |
| --- | --- | --- | --- |
| Connector | `"state":"RUNNING"` on connector **and** task | Connector RUNNING with task FAILED | `make verify-cdc` |
| Slot | `hailpath_debezium` active `t`, `wal_status` `reserved` | Slot missing or inactive (WAL retains forever) | `make verify-cdc` |
| Geometry | `hailpath.trips.route` is in `column.exclude.list` | Geometry on a CDC topic (Debezium `DataException`) | `d-infra-debezium/connectors/hailpath-pg.json` |
| Topics | Compacted `cdc.drivers`, `cdc.passengers`, `cdc.trips`, `cdc.city_zones`, and `cdc.vehicles` | Any included topic missing or lacking compact cleanup | `make verify-cdc` |
| Cache delivery | A new PostgreSQL trip reaches the matching Redis key at the observed version or newer | New trip absent or stale past the observation deadline | `make verify-cdc` |
| WAL during outage | Record retained and unconfirmed bytes before and during a stall, then confirm backlog drains after recovery | A retention cap chosen without WAL growth and recovery evidence | `make cdc-wal`; recovery steps in the Debezium README |

The slot this section scores is `hailpath_debezium`. Debezium opens it on the same Postgres that takes writes.

#### `e-infra-clickhouse`

One server, `nus-ch-s1r1`. Services and dashboards query the table names (`hailpath.trip_events`, `hailpath.driver_positions`, …). Those names are the tables. Engines are `MergeTree`, `SummingMergeTree`, `AggregatingMergeTree`, or `ReplacingMergeTree`. There is no `*_local` table.

| Bar | Pass | Fail | Instrument |
| --- | --- | --- | --- |
| Tables | `system.tables` lists a MergeTree engine for each `nus` table, including `trip_events` and `driver_positions` | A missing table, or an engine outside the MergeTree family | `make verify-ch` |

#### `f-infra-grafana`

Grafana plus `hailpath-tiles` (piece f is both). Tiles on `hailpath-tiles:8080`.

| Bar | Pass | Fail | Instrument |
| --- | --- | --- | --- |
| Process | Grafana `/api/health` database ok | Unhealthy | `make grafana-health` |
| Tiles file | `lion.mbtiles` non-empty under `HAILPATH_VOLUME_ROOT/hailpath-tiles-data` | Missing file | `make tiles-health` |
| Tiles container | `hailpath-tiles` health `healthy` | not running / unhealthy | `make tiles-health` |
| Tiles HTTP | `GET hailpath-tiles:8080/styles.json` 200, LION TileJSON exposes `ways`, and both PNG scales return 200 `image/png` | Missing routing layer, 404, or non-PNG | `make tiles-health` |
| Panel metrics | Every target returns its expected fields and satisfies its empty-result policy. Live-ops lag is 0–119 seconds for both feeds | Query error, missing field, unexpected silence, or invalid lag | `make verify-grafana` |
| Dashboards | Geomap URL contains `/styles/hailpath/` and `"type": "xyz"`; no `maptiler` / `cartocdn.com`; panels use uid `hailpath-clickhouse` and the warehouse tables | Third-party tile CDN or `*_local` | `make grafana-check` |

`make up` starts `grafana` and `tiles` (`PIECE_F`). `make destroy` keeps
`hailpath-tiles-data`. `make nuke` is what deletes the MBTiles.

#### `h-bootstrap`

One-shot: migrations, LION restore, people, history, warehouse load, then
`system:bootstrap:done`.

| Bar | Pass | Fail | Instrument |
| --- | --- | --- | --- |
| Marker | Redis `system:bootstrap:done` is `1` | `(not set)` | `make verify-data` |
| OLTP seed | `drivers` = `SEED_DRIVERS`; `passengers` = `SEED_PASSENGERS`; `city_zones` = 263 (TLC); `ways` in the hundreds of thousands | `ways` = 0 (`SKIP_MAP_IMPORT` or failed restore) | `make verify-data` |
| Warehouse seed | After bootstrap, `hailpath.trip_events` count is at least `HISTORY_DAYS × HISTORY_TRIPS_PER_DAY` (one warehouse row per seeded trip). Live traffic then adds lifecycle rows. | 0 events after a finished `make up` | `make verify-data` |
| Interrupted seed | A retry uses the recorded UTC anchor and manifest, skips writes to verified destinations, and reconciles every destination before readiness | Incomplete readiness, missing retained rows, or duplicate logical rows after retry | `make verify-sample` |
| History routes | Seeded trips that have a `route` are on-network (same 75 m / long two-point bars as §9.4), produced by `hailpath_common.routing.route()` | Unsnapped harbour points or two-point chords in history | `z-config/check-on-network.sql` (window is last hour for live; all-time `route IS NOT NULL` is the history form) |

#### `i-service-cache-updater`

Applies `cdc.*` to Redis. Does not wait for bootstrap.

| Bar | Pass | Fail | Instrument |
| --- | --- | --- | --- |
| Lag | `make lag` group `cache-updater`: LAG near 0 after snapshot drain | LAG only growing | `make lag` |
| Keys | db 1 and db 2 non-zero after snapshot | db 1 = 0 | `make verify-data` |
| Quiet batch | A lone change flushes on its configured timer and the Kafka offset advances after the Redis write | A pending change requires another Kafka message to become visible | `make verify-sample` |

#### `j-service-driver`

One process, many drivers. Positions go to Kafka `driver_location`, not a
Postgres tick table. `drivers.last_lat` / `last_lon` are last-known, synced
on a timer.

| Bar | Pass | Fail | Instrument |
| --- | --- | --- | --- |
| Movement | `follow()` walks `linestring_vertices` of Redis WKT or `routing.drive_path`; empty path and `is_chord_path` path do not lerp the chord | Euclidean hop between two ends | `make verify-walk` (`j-service-driver/tests`) |
| Live polyline | Latest tick: `path_p50` is not 2 while `online` > 0. `path_chord` is the count of online paths with ≤ 2 vertices (short real LION blocks allowed). | `path_p50` = 2 with a live fleet | `docker logs driver-service` tick JSON (`path_p50`, `path_chord`); `make verify-positions` |
| Stream | `hailpath.driver_positions` `newest` within a minute of now on a live stack | Table empty while the service is up | `make profile` section 1 |

#### `k-service-passenger`

Riders. Independent of driver-service. Requests on `trip_requests`.

| Bar | Pass | Fail | Instrument |
| --- | --- | --- | --- |
| Cache wait | Process waits for `passenger:*` then produces | Group missing forever while db 2 is filled | `make lag` group `passenger-service`; `make verify-data` db 2 |
| Demand | `trip_requests` LOG-END-OFFSET increases at about `TRIP_REQUESTS_PER_MINUTE` | Topic stays 0 after passenger-service is running | `make lag` group `dispatch-service` on `trip_requests` |
| Request delivery | Trip and outbox row commit together. A lost acknowledgement leaves the outbox row pending and retry sends the same event ID. | Committed request disappears before publication or retry creates a second logical request | `k-service-passenger/tests/test_outbox.py`; restart/replay gate in `meanul-hailpath/TODO.md` |

#### `l-service-dispatch`

Match, pgRouting, fare, trip status. **Redis `trip_active` (route WKT)
before Kafka announce.**

| Bar | Pass | Fail | Instrument |
| --- | --- | --- | --- |
| Order | PostgreSQL transition commits, the outbox publisher writes `trip:{id}:active`, and Kafka acknowledges the event before its outbox row is removed | Kafka `matched` / `in_progress` with an empty active-trip cache, or a terminal transition that cannot be replayed after a crash | Source `l-service-dispatch/dispatch_service/outbox.py`; live: `make verify-positions` and the restart gate in `meanul-hailpath/TODO.md` |
| On-network assignment | Last-hour trips with `route IS NOT NULL`: `pickup_off_network` = 0, `dropoff_off_network` = 0, `long_two_point_routes` = 0; `route_km` > `chord_km` when `trips` > 0 | Any off-network count > 0, or long two-point routes > 0 | `make verify-positions` |

#### `m-service-city`

Hotspots and `segment_traffic` updates.

| Bar | Pass | Fail | Instrument |
| --- | --- | --- | --- |
| Process | Container runs steadily; consumes `trip_requests` and `trip_lifecycle` with bounded lag; reconciles waiting riders from committed trips; reads free supply from Redis GEO and recent on-trip speeds from ClickHouse `driver_last_known` | Restart loop, growing lag, waiting trips lost on restart, or expired speed samples used | `make lag` group `hailpath-city`; `make errors`; `make verify-sample` |
| Warehouse | `hailpath.hotspot_history` `newest` current on a live stack | Empty while city-service is up | `make profile` section 1 |

`hot_zones: 0` at 40 req/min over 263 zones is expected (0.6 cutoff). Not a fail.

#### `n-service-clickhouse-sink`

Kafka → ClickHouse tables. Dispatch freezes hotspot context at quote time.

| Bar | Pass | Fail | Instrument |
| --- | --- | --- | --- |
| Freshness | `make profile` section 1: `trip_events` and `driver_positions` `behind_min` small on a live stack | `newest` stuck | `make profile` |
| Lag | `make lag` group `clickhouse-sink` returns toward 0 after a burst | Lag only growing | `make lag` |
| Live rows | After live traffic, `rows_per_trip` on `trip_events` > 1 (lifecycle walk). Bootstrap alone is one row per seeded trip. | Live stack with `rows_per_trip` = 1 forever | `make profile` section 2 |
| Hotspot replay | A replay preserves the quote-time score and classification, even after the city's score changes | A different annotation on the same logical event after a retry | `make verify-walk`; `make verify-sample` |

#### `o-service-archiver`

Prunes terminal trips past the retention window once ClickHouse confirms
the terminal fact and recorded offer outcomes.

| Bar | Pass | Fail | Instrument |
| --- | --- | --- | --- |
| Outage | Trips and their ratings and offers stay in PostgreSQL until warehouse receipt is complete | Any prune with a missing terminal fact, missing offer, or unresolved delivery | `make verify-sample` |
| Backlog | Receipt-confirmed work drains using bounded batches. Record examined, waiting, pruned, and elapsed seconds under the laptop workload | Confirmed backlog grows across ticks without recovery | `archive scan` logs and the age-eligible count in the archiver README |

#### `z-config`

Assessment SQL, `profile.sql`.

| Bar | Pass | Fail | Instrument |
| --- | --- | --- | --- |
| Tiles routing | `hailpath-tiles` serves styles and PNG on 8080 | Tiles only reachable through a proxy that is not in the stack | `f-infra-grafana/docker-compose.yaml`; `make tiles-health` |
| On-network SQL | `z-config/check-on-network.sql` is what `make verify-positions` runs | Different thresholds in this file than in that SQL | §9.4 and `test_assessment_standard.py` |
| Positions SQL | `z-config/check-positions.sql` is diagnostic (not a pass/fail bar) | Using `axis_share` as a gate | §2 |

#### `z-lib`

`hailpath-common`: ids, geo, routing, Redis keys, clients.

| Bar | Pass | Fail | Instrument |
| --- | --- | --- | --- |
| IDs | Integer driver/passenger (`UInt32`) and trip (`UInt64`, UTC day × 10M + sequence). Seed and live trips use disjoint ranges. PostgreSQL reserves live IDs in the request transaction. | String join keys, ID reuse after Redis resets, or a request event for an uncommitted trip | `z-lib/hailpath-common/hailpath_common/ids.py`; migration 017; `make verify-walk` |
| Chord | `is_chord_path(..., min_km=0.2)` is true iff the path has exactly two points ≥ 0.2 km apart | Treating a short two-vertex LION block as a chord | `make verify-walk` |
| Route geometry | `ROUTE_GEOMETRY_SQL` orients edges (`ST_Reverse` when traversed target→source) then `ST_MakeLine` in visit order | `ST_LineMerge(ST_Collect)` without path order | `z-lib/hailpath-common/hailpath_common/routing.py`; live `make verify-positions` |

### 9.4 Constraint surface (M1) — a cab is not a boat

From `z-config/check-on-network.sql`, run by `make verify-positions`, on
trips with `route IS NOT NULL` and `ended_at > now() - interval '1 hour'`:

| Column | Pass | Fail |
| --- | --- | --- |
| `pickup_off_network` | 0 | `ST_Distance(pickup_point, nearest ways.the_geom) > 75` m |
| `dropoff_off_network` | 0 | same, dropoff, **75** m |
| `long_two_point_routes` | 0 | `ST_NPoints(route) <= 2` **and** `ST_Length(route::geography) > 1000` m (1 km) |

Also printed by the same target: `route_km` (mean `ST_Length(route)`) must
be greater than `chord_km` (mean pickup–dropoff distance) when `trips` > 0.
`avg_vertices` is tens or hundreds, not 2.

A last-hour `trips` = 0 is “no live completed trips yet”, not a pass. Wait
and re-run `make verify-positions`.

From `z-lib/hailpath-common/hailpath_common/geo.py`:

```
is_chord_path(path, min_km=0.2)
```

True only when `len(path) == 2` and the geodesic distance is **≥ 0.2 km**.
A two-vertex LION block shorter than 0.2 km is a real street segment, not a
chord.

Live motion:

- Driver installs `linestring_vertices(wkt)` from Redis `trip_active`
  (`route_wkt` / `pickup_route_wkt`).
- If that path is empty or `is_chord_path`, it calls `routing.drive_path`
  (pgRouting). `drive_path` returns `[]` rather than a two-point hop when
  routing fails.
- `follow([])` does not move. `become_idle()` clears the polyline.

Pass: `make verify-walk` exit 0; live tick `path_p50` ≠ 2 while `online` > 0;
§9.4 off-network and long-two-point all zeros.

Fail: `path_p50` = 2 on a live fleet; `long_two_point_routes` > 0;
`verify-walk` non-zero.

### 9.5 Generation, ids, time, tiles

Default small seed used to prove this file: `SEED_DRIVERS=800`,
`SEED_PASSENGERS=5000`, `HISTORY_DAYS=1`, `HISTORY_TRIPS_PER_DAY=2000`,
`TRIP_REQUESTS_PER_MINUTE=40.0`, `SKIP_MAP_IMPORT=false`. Those values are
`.env` knobs, not additional bars.

From `z-lib/hailpath-common/hailpath_common/ids.py` (warehouse integers match):

| Entity | Stored type | Display (logs only) |
| --- | --- | --- |
| Driver | `UInt32` / PG `integer` | `drv-0000001` |
| Passenger | `UInt32` / PG `integer` | `psg-0000001` |
| Vehicle | `UInt32` / PG `integer` | `veh-000001` |
| Trip | `UInt64` = `YYYYMMDD * 10_000_000 + seq` | `trp-20261001-0000042` |

`zone_id` is TLC LocationID 1..263, stored `UInt16` / `smallint` (S6).

Stored timestamps are UTC (`TZ=UTC`, ClickHouse `DateTime64(3, 'UTC')`).
Demand, `day_period`, and TLC `zone_weight` use `SIM_TIMEZONE`
(version-1 default `America/New_York`) via `hailpath_common.geo.in_sim_tz` /
`sim_zoneinfo`.

Browser tiles: hailpath-tiles `/styles/hailpath/{z}/{x}/{y}@2x.png` (and the 1× PNG).

| GET | Pass |
| --- | --- |
| `hailpath-tiles:8080/styles.json` | HTTP 200 |
| `hailpath-tiles:8080/data/lion/11/603/769.pbf` | HTTP 200, nonempty Midtown LION vector tile |
| `hailpath-tiles:8080/styles/hailpath/11/603/769.png` and `769@2x.png` | HTTP 200, `Content-Type` `image/png` |

Fail: tiles container down; MapTiler “API KEY REQUIRED”; `maptiler` in dashboard
JSON.

Instrument: `make tiles-health`; `make grafana-check`.

### 9.6 Closed sets

These bars already have Makefile targets. This section names the pass and the fail. The names are read from `z-config/quality.sql` and `c-infra-kafka/ksql/*.sql`. `test_assessment_standard.py` fails when this section drifts from those files.

#### ksqlDB

Instrument: `make verify-ksqldb`.

| Name | Kind |
| --- | --- |
| `driver_location` | STREAM |
| `rider_location` | STREAM |
| `trip_requests` | STREAM |
| `trip_lifecycle` | STREAM |
| `dispatch_offers` | STREAM |
| `city_hotspots` | STREAM |
| `segment_traffic_updates` | STREAM |
| `offer_funnel_by_zone_1m` | TABLE |

Pass: every name above is registered, and every persistent query is RUNNING. `ksql.query.pull.stream.enabled` is `true`, `ksql.query.pull.table.scan.enabled` is `true`, and `ksql.streams.auto.offset.reset` is `earliest`.

Fail: a declared name is missing, a query is not RUNNING, or one of those settings differs. A server that only answers `/info` is not a pass.

#### Quality

Instrument: `make verify-quality`, which runs `z-config/quality.sql`.

Pass: `measured` is 0 on every row. The verdict column then says `ok`.

Fail: any row says `FAIL`. The target exits 1.

Q3 counts a row when any of `match_s`, `accept_s`, `arrive_s`, `wait_s`, `ride_s`, or `total_s` is negative. Q0 fails when any of the four tables it names is empty, because a count of violations is 0 when there are no rows.

| Bar | Pass line |
| --- | --- |
| `Q0  there is data to judge` | `empty tables = 0` |
| `Q1  every event id is unique` | `duplicates = 0` |
| `Q2  no blank event id` | `blank = 0` |
| `Q3  no negative milestone lag` | `negative = 0` |
| `Q4  arrival follows acceptance` | `out of order = 0` |
| `Q5  no-show only after arrival` | `impossible = 0` |
| `Q6  one acceptance per trip` | `double-matched = 0` |
| `Q7  offer chains have no gaps` | `gapped chains = 0` |
| `Q8  unmatched trips took no offer` | `contradictions = 0` |
| `Q9  party fits the tier seats` | `oversized = 0` |
| `Q10 no fare without completion` | `unearned = 0` |
| `Q11 no completion without fare` | `unpriced = 0` |
| `Q12 payout never exceeds fare` | `overpaid = 0` |
| `Q13 every ended trip has a fact` | `missing = 0` |
| `Q14 no offer for an unknown trip` | `orphans = 0` |

#### Payments

Version 1 stores a payment as two columns on `trips`, `payment_method` and `driver_payout`. A failed or refunded charge cannot be represented. An append-only payments record is not in version 1.

#### Dictionary and diagram

`meanul-hailpath/z-docs/DATA_DICTIONARY.md` and `meanul-hailpath/z-docs/ERD.md` are generated by `z-docs/schema_inventory.py` from `h-bootstrap/migrations`, `e-infra-clickhouse/ddl`, and `c-infra-kafka/topics/topics.tsv`. A column added in a migration and not regenerated fails `make verify-walk`.

---

## 10. Command index (version 1)

Assessment commands named in this file (must exist as Makefile targets
under `meanul-hailpath/`):

| Command | What it scores |
| --- | --- |
| `make verify` | §9.3 bundle (pg, redis, kafka, ksqldb, cdc, ch, dash, data) |
| `make verify-pg` | `a-infra-postgres` |
| `make verify-redis` | `b-infra-redis` |
| `make verify-kafka` | `c-infra-kafka` |
| `make verify-ksqldb` | `c-infra-kafka` |
| `make verify-cdc` | `d-infra-debezium` |
| `make verify-ch` | `e-infra-clickhouse` |
| `make grafana-health` | `f-infra-grafana` |
| `make tiles-health` | `f-infra-grafana`, §9.5 |
| `make grafana-check` | `f-infra-grafana`, §9.5 |
| `make verify-data` | S1, G1, G3, G4, `h-bootstrap` |
| `make verify-dash` | grafana + tiles |
| `make verify-quality` | Q0–Q14, `z-config/quality.sql` |
| `make verify-positions` | M1, M3, `l-service-dispatch`, §9.4 |
| `make verify-walk` | S5, M1 unit, `j-service-driver` |
| `make lag` | C6, `i-service-cache-updater`, `k-service-passenger`, `m-service-city`, `n-service-clickhouse-sink` |
| `make profile` | S9, M2, M5, `j-service-driver`, `m-service-city`, `n-service-clickhouse-sink` |
| `make help` | `make up` does not rebuild; destroy keeps LION graph and tiles |
| `make build` | Images after a code change |
| `make destroy` | Data gone; LION graph and tiles kept |
| `make psql` | `o-service-archiver` |
| `make errors` | `m-service-city` restart / OOM |

SQL and pytest the bars cite:

| Path | Role |
| --- | --- |
| `z-config/quality.sql` | Q0–Q14; pass is `measured` = 0 |
| `z-config/check-on-network.sql` | 75 m, `ST_NPoints` ≤ 2, 1000 m |
| `meanul-hailpath/z-docs/schema_inventory.py` | regenerates the dictionary and the ERD |
| `meanul-hailpath/z-docs/DATA_DICTIONARY.md` | both stores, per column |
| `meanul-hailpath/z-docs/ERD.md` | OLTP foreign keys |
| `z-config/check-positions.sql` | Diagnostic only (§2) |
| `z-config/profile.sql` | Warehouse freshness and ranges |
| `z-lib/hailpath-common/hailpath_common/geo.py` | `is_chord_path` `min_km=0.2` |
| `z-lib/hailpath-common/hailpath_common/ids.py` | `drv-` / `psg-` / `trp-` |
| `z-lib/hailpath-common/tests/` | `make verify-walk`; this contract |
| `j-service-driver/tests/` | polyline walk vs chord |
| `h-bootstrap/migrations/` | S2–S10 |
| `c-infra-kafka/schemas/` | B1 |
| `c-infra-kafka/topics/topics.tsv` | B2, B4 |
| `e-infra-clickhouse/ddl/` | S11–S16 |
| `d-infra-debezium/connectors/hailpath-pg.json` | S10, B5 |

---

## 11. Inheritance

A new studio version:

1. Keeps §§1–8 unchanged.
2. Adds a directory next to `meanul-hailpath/` and a profile section in
   this file with the same table shape as §9: role mapping, studio-bar
   bindings, named instruments, named pass, named fail. Numbers come from
   that version’s shipped SQL, Avro, DDL, and tests — not from a
   screenshot.
3. Names the constraint surface (M1) for that domain. Ride-hail is
   distance-to-`ways`. A catalog domain is membership in the catalog. A
   schedule domain is a feasible leg. The test is numeric or set-valued.
4. Extends `test_assessment_standard.py` (or the version’s equivalent) so
   closed sets, id widths, topic lists, and Makefile target names cannot
   drift.

Version 1 is closed for this file when `make verify`, `make tiles-health`,
`make verify-walk`, and `make verify-positions` (last-hour `trips` > 0)
all pass the tables in §9, and the pytest in `z-lib/hailpath-common/tests/`
exits 0.
