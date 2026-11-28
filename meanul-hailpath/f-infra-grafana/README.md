# f-infra-grafana — the live view

One Grafana: `hailpath-grafana`. It is the only front end. Dashboards read
`hailpath-clickhouse`. Geomaps use LION roads served by `hailpath-tiles`.

Image, plugin pin, and memory are in the root `.env`. UTC.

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

`make tiles-prepare` restores `ways` from `routable-graph.dump` in a
disposable database and builds `hailpath-tiles-data/lion.mbtiles` for
zooms 10–14. It reuses the output when the graph and builder hashes match.
The tile data directory survives `make destroy`.

Use `TILES_MEM=768m` on the laptop profile. The old 384m cap can kill the
renderer while it draws a dense Midtown tile.

## Connecting

User `GRAFANA_ADMIN_USER`, password `GRAFANA_ADMIN_PASSWORD`. Host port
`PROXY_GRAFANA_PORT` (default 3000). Tiles: `PROXY_TILES_PORT` (default
8080; this laptop uses 18080). Geomap XYZ is
`http://127.0.0.1:<PROXY_TILES_PORT>/styles/hailpath/{z}/{x}/{y}@2x.png`.
After changing that port, run `python3 f-infra-grafana/render_dashboards.py`.

Dashboards: **Dashboards → Hailpath**. Home is live operations.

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
