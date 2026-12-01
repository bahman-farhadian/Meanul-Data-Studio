# m-service-city — demand scores and traffic factors

Watches `trip_requests` and `trip_lifecycle` for demand changes. Supply
comes from Redis GEO idle positions and ClickHouse `driver_last_known`
speeds.

| Question | Answer goes to | Read by | How often |
| --- | --- | --- | --- |
| Which zones are busy right now? | Redis `hotspot:{zone}:{period}`, and Kafka `city_hotspots` | drivers deciding where to go, dispatch deciding what to charge, the sink for history | every 30 s |
| How slow is each road right now? | PostgreSQL `segment_traffic` | pgRouting, when dispatch computes a route | every 5 min |

Two clocks, because the two are not alike: one is a small write to a cache,
the other touches every road segment inside a zone.

## How a score is worked out

Riders waiting against drivers free, per zone:

```
demand_score = waiting / (waiting + free + 1)
```

The `+1` keeps the arithmetic working in an empty zone and means one rider
with no drivers gives a high score rather than an impossible one. The score
runs from 0.0 to 1.0, and a `surge_multiplier` is derived from it with the
same shape dispatch and bootstrap use: flat at 1.0 until demand is clearly
above normal, then a gentle rise, and a hard stop at 2.5.

Where the two numbers come from:

- **waiting** — committed trips at `requested` or `matched`, grouped by their
  pickup zone. A request or lifecycle event triggers a refresh at the next
  score tick. The score is a snapshot of committed demand at that tick.
- **free** — last idle position per driver in Redis
  `geo:drivers:available:*`, mapped to a zone each score tick.

## How traffic factors are worked out

The traffic tick reads each driver's latest row from
`hailpath.driver_last_known`. On-trip speeds qualify when their UTC
event time is within the configured sample age and at or before the
query time. Averaged per zone, that gives:

```
congestion_factor = free_flow_speed / observed_speed
```

1.0 means free flowing, 2.0 means everything takes twice as long. Three
things keep it sane:

- **speeds of zero are ignored** — a car at a red light says nothing about
  the road, and enough of them would make every street look impassable;
- **the factor is capped** between 0.6 and 3.0, so one unusual car cannot
  tell the router a street is closed;
- **new readings are blended in**, not substituted. A factor that jumped
  with every reading would make routing unstable, and two identical trips a
  minute apart would get different answers.

A zone without qualifying speeds keeps its existing factor. A failed
warehouse read skips the traffic update until the next tick.

## Restart and recovery

The first score tick after restart rebuilds waiting counts from PostgreSQL.
The same indexed read runs at least every five minutes during healthy
operation. Repeated or late events trigger another read of current state,
so a delayed request cannot put an accepted trip back into the waiting count.

The Redis keys carry a six-hour lifetime — the length of one part of the day
— so a stopped `city-service` cannot leave stale scores behind for ever, and
a score can never outlive the period it describes.

## The loop this closes

`city-service` scores demand → drivers drift towards busy zones and dispatch
prices trips higher there → more cars arrive and riders are served → the
score falls. Meanwhile observed speeds change the routing costs, so the best
path itself moves with the traffic.

## Files

| File | Purpose |
| --- | --- |
| `docker-compose.yaml` | The `city-service` service. |
| `Dockerfile` | Two stages; runs as a normal user. |
| `city_service/counters.py` | The running picture of a zone and the arithmetic on it. |
| `city_service/demand.py` | Waiting-trip snapshot from PostgreSQL. |
| `city_service/__main__.py` | The loop and the two clocks. |
| `city_service/supply.py` | Last-per-driver free GEO and last-known speeds. |
| `.env.example` | Template for the untracked `.env`. |

## Environment variables (`.env`)

| Variable | Default | Purpose |
| --- | --- | --- |
| `CITY_SCORE_SECONDS` | `30.0` | How often demand scores are published. |
| `CITY_TRAFFIC_UPDATE_MINUTES` | `5.0` | How often routing costs are refreshed. |
| `CITY_TRAFFIC_SAMPLE_MAX_AGE_SECONDS` | `60` | Maximum event age for an on-trip speed sample. |
| `HOTSPOT_TTL_SECONDS` | `21600` | How long a score stays valid — six hours, one period. |
| `HOTSPOT_SCORE_THRESHOLD` | `0.6` | The score at which a zone counts as hot. |
| `CITY_*` (grid) | a box around New York | Must match every other component. |
| `KAFKA_*`, `REDIS_*`, `PG_*` | see `.env.example` | Connections; passwords must match pieces a, b and c. |

## Verify

```bash
# the scores as the drivers and dispatch see them
docker compose exec hailpath-redis redis-cli --scan --pattern 'hotspot:*' | head
docker compose exec hailpath-redis redis-cli get hotspot:z-03-03:morning

# a score should have a lifetime, counting down
docker compose exec hailpath-redis redis-cli ttl hotspot:z-03-03:morning

# the same scores as history
docker compose exec hailpath-schema-registry kafka-avro-console-consumer \
  --bootstrap-server hailpath-kafka:9092 \
  --property schema.registry.url=http://hailpath-schema-registry:8081 \
  --topic city_hotspots --max-messages 3

# routing costs actually moving away from the seeded baseline
docker compose exec hailpath-postgres psql -U postgres -c \
  "SELECT period, count(*) AS segments,
          round(avg(congestion_factor)::numeric, 3) AS avg_factor,
          max(updated_at) AS last_update
     FROM segment_traffic GROUP BY period ORDER BY period;"
```

If `last_update` never moves, no on-trip last-known row has a usable
speed — check `driver_last_known` and that `clickhouse-sink` is writing it.

If every zone scores 0.0, there are no waiting riders: either
`passenger-service` is not running, or `dispatch-service` is matching every
request instantly, which at low request rates is exactly what should happen.
