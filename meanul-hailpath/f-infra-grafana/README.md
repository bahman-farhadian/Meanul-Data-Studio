# f-infra-grafana — the live view

`hailpath-grafana` reads ClickHouse through the warehouse reader role.
Geomaps use LION streets and TLC borough footprints served by `hailpath-tiles`.

Image, plugin pin, and memory are in the root `.env`.

## Files

| File | Purpose |
| --- | --- |
| `docker-compose.yaml` | `hailpath-grafana` and `hailpath-tiles`. |
| `plugin-prepare.sh` | ClickHouse plugin into `hailpath-grafana-plugins`. |
| `provisioning/datasources/clickhouse.yaml` | Native 9000 on `hailpath-clickhouse`. |
| `provisioning/dashboards/json/*.json` | Hailpath dashboards. |
| `tiles/` | LION tile builder and tileserver-gl configuration. |
| `check-dashboards.py` | Datasource uid and warehouse table names. |
| `.env.example` | Standalone copy of the settings this piece reads. |

## Verify

From `meanul-hailpath/`:

```bash
make grafana-health
make tiles-health
make grafana-check
```

`make verify-grafana` runs each provisioned query against ClickHouse and
checks its named fields. Live-ops requires both ingest lag values to be
between 0 and 119 seconds. An empty open-trip result is valid. The probe
declares which other targets may be empty.

`make tiles-prepare` restores routing ways and TLC zones from the local
graph dump. It writes streets, borough footprints, and borough labels to
`hailpath-tiles-data/lion.mbtiles` for zooms 10–14. It reuses the output
when the graph and builder hashes match.
The tile data directory survives `make destroy`.

Use `TILES_MEM=768m` on the laptop profile. The old 384m cap can kill the
renderer while it draws a dense Midtown tile.

## Connecting

User `GRAFANA_ADMIN_USER`, password `GRAFANA_ADMIN_PASSWORD`. Host port
`PROXY_GRAFANA_PORT` (default 3000). Grafana's local XYZ basemap inherits
`PROXY_TILES_PORT` (default 8080). Apply a port change by recreating the
Grafana and tiles services.

Dashboards: **Dashboards → Hailpath**. Home is live operations. The Live
operations, Driver inspector, and Trip inspector maps share the same LION
basemap, NYC starting view, and navigation controls. The inspector
overlays show the selected driver or ride.

## Dashboard decisions

| Dashboard | Audience and decision | ClickHouse source | Window, units and encoding |
| --- | --- | --- | --- |
| Live operations | Operator monitoring current rides, fleet coverage, and pipeline freshness | `trip_last_status`, `trip_events`, `driver_last_known`, `driver_positions` | Last 15 min UTC, refreshed every 30 s. Counts by stage, age in seconds with 30 s and 120 s thresholds, a fleet map of positions younger than 2 min, and counts per minute. Select a trip or driver to drill down. |
| Driver inspector | Operator investigating one driver’s reported state and movement | `driver_last_known`, `driver_positions`, `driver_utilization_hourly` | Last 3 h New York time, refreshed every 10 s. Latest report age in seconds, speed in km/h, timestamped position samples, and hourly busy share. A latest report older than 2 min is labelled stale. |
| Trip inspector | Operator explaining one ride's outcome and forecast | `trip_events`, `rider_positions` | Selected trip in the retained warehouse, displayed in New York time. The line connects rider GPS samples in time order. Summary values use seconds and USD and are empty until completion. |
| City now | Marketplace operator deciding which zones need attention and whether traffic estimates have enough observations | `hotspot_history`, `segment_traffic_history` | Last 3 h New York time, refreshed every 30 s. Compare waiting and available counts, dimensionless score and multipliers, and speed-sample counts. The ranked table uses zone readings from the last 10 min. |
| Historical performance | Analyst comparing volume, revenue, demand geography, and ride reliability | `trip_stats_hourly`, `trip_stats_daily`, `trip_duration_percentiles_hourly`, `driver_utilization_hourly`, `active_entities_hourly`, `od_matrix_daily` | Last 7 days UTC. Daily bars show count and USD, hourly series show volume and duration percentiles in seconds, and ranked tables show today's pickup zones and pairs. Seeded utilization is based on trip-only GPS samples. |
| Marketplace | Analyst comparing fulfilment, offer acceptance, cancellations, and unserved areas | `fulfilment_hourly`, `dispatch_funnel_hourly`, `trip_stats_hourly`, `trip_facts`, `dispatch_offers` | Last 24 h New York time. Percentage KPIs use summed numerators and denominators. Stacked counts show request outcomes. Wait and forecast error use seconds. Surge bands show their offer counts. |

Empty panels represent a quiet window or a selection without matching
observations. The dashboard thresholds describe this simulation's checks.

Standalone (ClickHouse must already be up):

```bash
docker network create hailpath-net
cp .env.example .env
docker compose up -d
```

## Plugin pin

`make grafana-plugin-prepare` installs `GRAFANA_CLICKHOUSE_PLUGIN_VERSION`
into the host plugin directory. A pin change replaces the old plugin.

## Teardown

```bash
docker compose down      # keep Grafana's database and the plugin dir
docker compose down -v   # drop the volume entry; bind-mount files stay until make destroy
```
