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
`cdc-wal-stalled.json`, `archiver-receipts.json`,
`warehouse-reconciliation.json`, and `dispatch-worker-crashes.json`.
The archiver sample
exercises the laptop profile's full scan ceiling of 5,000 candidates.
The live backlog run measures the same work with concurrent services.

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

## December 2, 2026 sample results

The local laptop passed `make verify-walk` (166 tests) and the isolated
store suite (17 tests) at `c436016`. The two suites emitted one dependency
deprecation warning each.

| Sample case | Observed result |
| --- | --- |
| Seed interruption | One destination verified before interruption, two after retry. The original seed window and both canonical event IDs survived. |
| Sink replay | Two physical trip event rows resolved to one logical event and one fact. One logical offer, one driver sample, and one utilization tick remained. Hourly and daily totals stayed at one completed trip, 12.34 revenue, and 9.87 payout. |
| Retained ClickHouse upgrade | Fresh and upgraded catalogs both had 27 objects. One canonical GPS sample and three historic completed trips were preserved. No retired GPS rollups remained in the active catalog. Rerunning the migration passed. |
| ClickHouse permissions | The reader queried source and rollup rows. Its insert was denied, and both reader and writer were denied schema creation. |
| Quiet Redis batch | One change reached the trip database at the test's 250 ms deadline without another Kafka message. The offset advanced after the write. |
| WAL during a sample stall | Retained and unconfirmed WAL grew by 1,322,960 bytes during the bounded write burst against an unread slot. |
| Missing warehouse receipt | One trip, one rating, and one offer stayed in PostgreSQL through missing and partial receipt cases. All three rows were removed after both warehouse receipts. The three passes took approximately 8, 10, and 30 ms. |

The December 3 deployment below records live CDC recovery and pruning
under concurrent service load.

The follow-up run at `a977829` passed all 166 walk tests and 18 sample
tests. The additional test committed a trip and its request in PostgreSQL,
lost the acknowledgment after Kafka accepted the first send, and verified
that the retry produced a second delivery with the same event ID. The
outbox cleared after the acknowledged retry.

The dispatch recovery follow-up passed all 166 walk tests and 19 sample
tests. The sample reloaded committed progress from PostgreSQL, rebuilt
missing Redis state, and retried Kafka publication after losing each
acknowledgment. Fourteen Kafka deliveries carried seven stable event IDs.
The trip completed with one accepted offer, two ratings, and no active
Redis entry.

The trip ID follow-up passed all 166 walk tests and 20 sample tests.
The walk suite checked that simulated dates in three time zones use disjoint
seed IDs within the same UTC day and stay below the live range. PostgreSQL
allocates the live range independently of Redis. In the sample, a forced
collision kept the original rider, rolled back the sequence reservation,
and left no request in the outbox. The sequence migration recovered the
highest existing live ID.

The same run verified that city demand subscribes to both request and
lifecycle events. Rebuilding counts from PostgreSQL recovered one waiting
rider in `requested` and `matched` and cleared the count after `accepted`.
With a 60-second traffic window, only the fresh on-trip sample contributed
speed. The query excluded old and future samples and an older on-trip
sample superseded by an idle reading. The sink kept the saved hotspot
score of 0.8 and flag of 1 after replaying both current and legacy records.

The laptop-profile prune run also passed all 166 walk tests and 20 sample
tests. Each phase examined 5,000 eligible trips in five batches of 1,000.
All 5,000 trips, ratings, and offers stayed in PostgreSQL while the sink
withheld delivery and while only the terminal facts were present. The scans
took approximately 0.19 and 0.21 seconds. Once the offers arrived, the
archiver removed all 15,000 PostgreSQL rows in approximately 0.51 seconds.
These timings came from disposable stores on the laptop.

The WAL catch-up run passed all 166 walk tests and 20 sample tests.
During the disposable PostgreSQL stall, retained and unconfirmed WAL each
grew by 1,322,904 bytes. Reading the same slot through `pgoutput` decoded
all 4,096 inserts in approximately 5 ms, advanced the confirmed LSN through
the burst's commit, and left 96 unconfirmed bytes. Approximately 1.32 MB
was still retained at that instant because the restart LSN lagged the
confirmed LSN.

The reconciliation command ran against the disposable PostgreSQL and
ClickHouse stores with a fixed clock for its closed windows. It rejected
5,000 missing offers for 5,000 completed trips. After the offers arrived,
it matched all 5,000 terminal events, facts and offers with zero
discrepancies. The hourly and daily rollups both matched 5,000 trips,
61,700 in revenue, and 49,350 in payouts. The hourly funnel matched 5,000
offers, all accepted. All 166 walk tests and 20 sample tests passed.

The dispatch worker crash test ran the dispatch entry point in fresh
processes against disposable PostgreSQL, Redis, and Kafka stores. It
terminated the worker after the joint offer and assignment commit, the
pickup commit, and the completion commit. Each replacement process ran
the normal startup recovery. The test removed the Redis projection after
pickup and used an accelerated clock and a deterministic accepting driver.
The ride finished with one accepted offer, two ratings, six lifecycle
events, and an empty outbox. All 166 walk tests and 21 sample tests passed.

## December 3, 2026 laptop deployment

Revision `cb155bb` built eight service images and produced LION tiles from
172,512 routing edges. GDAL reported that at least one tile exceeded its
size limit and was encoded at lower resolution. `make tiles-health` passed
for the style manifest, the 449,503-byte Midtown vector tile, and both
Midtown PNG resolutions.

The fresh install applied 22 PostgreSQL migrations, created the 27-object
ClickHouse catalog, and set the bootstrap readiness flag after loading
6,550 trips, 11,780 offers, and 8,962 ratings. The first quality check passed
Q0–Q14. Under concurrent service load, the first archiver scan examined
3,285 age-eligible trips and pruned all of them after checking receipts in
0.72 seconds. The seeded PostgreSQL counts then stood at 3,265 trips, 5,846
offers, and 4,512 ratings. This accounts for 3,285 trips, 5,934 offers, and
4,450 ratings pruned in the first scan.

During the initial snapshot, `verify-cdc` rejected the inactive slot even
though Connect reported a running task. After streaming began, it passed
all five topic checks and saw a new PostgreSQL trip in Redis. During the
controlled outage, `verify-cdc` failed with Connect stopped. The same slot
held its confirmed LSN for 55 seconds while retained and unconfirmed WAL
each grew by 244,008 bytes. A trip committed during that interval was
absent from Redis. After restart it reached Redis at the observed version
or newer in 130 seconds. At 184 seconds the slot had advanced and
unconfirmed WAL had fallen from 301,848 to 182,528 bytes. Retained WAL was
still 5,491,456 bytes at that sample. The repeat `verify-cdc` passed. The
WAL retention cap remained at `-1` throughout the drill.

The opt-in disposable Debezium run passed all 22 sample tests. Its
restarted task delivered the missing trip through Kafka to Redis and the
slot acknowledged that change's source LSN after approximately 21 seconds.
The sample worker used a one-second offset flush interval. Separately,
the live dashboard query check passed all 46 targets as the read-only
warehouse user, with trip and driver freshness of four and three seconds.

`make verify-backend` passed all five commands in the isolated checkout.
The live comparison covered seven settled outcomes, including two completed
rides, and nine offers. PostgreSQL and ClickHouse agreed on every event,
fact, and offer. All three rollups matched. The closed hourly trip buckets
totalled 4,481 completions, 103,447.58 in revenue, and 79,655.09 in payouts.
The closed daily buckets totalled 3,518 completions, 83,730.34 in revenue,
and 64,472.69 in payouts. The hourly funnel matched 11,780 offers and
5,973 acceptances.

The 166 walk tests passed on local Python 3.13 after copying the root
assessment contract into the checkout and rendering its dashboard JSON
for the isolated tile port. The live route check found 18 ended routes,
zero off-network endpoints, and zero long two-point routes. Mean route and
straight-line distances were 4.86 km and 3.73 km. Routes averaged 132
vertices. The latest driver tick recorded 555 online drivers and a median
path length of 151 vertices.

## December 3, 2026 final acceptance

The local laptop reran `make grafana-check verify-backend` on revision
`637889f` at 21:48 UTC. Static validation and all 48 live Grafana query
targets across six dashboards passed. The tile server returned HTTP 200
for the style manifest and both PNG resolutions. The Midtown vector tile
was 349,133 bytes, and the offline tile archive occupied 7.1 MiB.

The quality checks Q0–Q14 reported zero violations. PostgreSQL and
ClickHouse agreed on 319 settled outcomes, 601 related dispatch offers,
and all three rollups. The walk suite passed 166 tests and emitted one
Authlib dependency deprecation warning. The route gate covered 329 ended
routes with zero off-network pickups, off-network drop-offs, or long
two-point routes. Mean route and straight-line distances were 6.08 km and
4.45 km. Routes averaged 165 vertices.

All six dashboards loaded in Firefox at 1440 × 960. The fleet view showed
distinct available, heading-to-pickup, and carrying-rider markers against
the boroughs and street network. The Trip inspector fit a live GPS trail
to the map for a completed ride with 170 samples. An unfinished trip
displayed “No completed ride” in its summary. The Driver inspector
labelled a report older than two minutes “Stale”.
