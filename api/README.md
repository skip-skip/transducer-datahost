# Read API

Read-only FastAPI service over the `transducer_read` role. It exposes the `transducer`
schema and curated `observation.v_result` data to internal dashboards and analysts without
distributing database credentials and without publishing PostgreSQL.

## Endpoints

Base URL in production: `https://<INGEST_HOSTNAME>:8443/api`.

| Method | Path | Purpose |
|---|---|---|
| GET | `/health` | Liveness/readiness (unauthenticated) |
| GET | `/whoami` | Token label lookup (used by the dashboard login) |
| GET | `/loggers` | Logger inventory with series and latest reading |
| GET | `/locations` | Locations and time zones |
| GET | `/series?serial=&identification=&unit=&data_kind=` | Channel/series metadata |
| GET | `/series/{id}` | One series with reading count and first/last timestamps |
| GET | `/points?start=&end=&points=&tz=local\|utc&group_by=&y=value&aggregation=mean\|min\|max\|count\|sum` | Bucketed, aggregated points across all series, optionally grouped |
| GET | `/charts/templates` | Data-free geofig template descriptions plus whitelisted grouped-points columns |
| POST | `/charts/render.png?start=&end=&points=&tz=local\|utc&aggregation=mean\|min\|max\|count\|sum&...` | Server-rendered PNG for a validated template mapping sent as JSON |
| GET | `/charts/timeseries.png?start=&end=&points=&tz=local\|utc&x=ts\|ts_utc&group_by=&y=value&aggregation=mean\|min\|max\|count\|sum&width=&height=&title=&x_label=&y_label=` | Legacy fixed-template PNG of the same `/points` buckets |
| GET | `/series/{id}/points?start=&end=&points=&tz=local\|utc` | Bucketed points for one series; kept for compatibility |
| GET | `/readings?start=&end=&serial=&channel=&identification=&unit=&location=&series_id=&data_kind=&tz=local\|utc` | Time-series data |
| GET | `/readings/latest?serial=&channel=&data_kind=` | Most recent reading per series |
| GET | `/imports?status=&serial=&location=&start=&end=` | Ingest audit trail |
| GET | `/series/{id}/summary?start=&end=&interval=hour\|day&tz=local\|utc` | Aggregation |
| GET | `/results/points?start=&end=&points=&tz=local\|utc&group_by=&y=value&aggregation=mean\|min\|max\|count\|sum&include_nondetects=false&...` | Bucketed observation results from `observation.v_result` |

`start` and `end` are required for `/readings`, `/points`, `/series/{id}/points`,
`/series/{id}/summary`, and `/results/points`. All endpoints except `/health` require
`Authorization: Bearer <token>`.

`/points` buckets readings with `date_bin` across all series into at most `points` rows
(default 2000, capped by `READ_MAX_ROWS`), with the budget shared across groups.
`group_by` is one of `location`, `series`, `serial`, `identification`, `unit`,
`data_kind`, or `channel`; omit it for ungrouped rows. Optional filters (for example
`serial`, `identification`, `unit`, `location`, and `data_kind`) restrict rows before
bucketing. `y` is a data-column selector and accepts only `value` (the default);
`aggregation` accepts `mean` (the default), `min`, `max`, `count`, or `sum`, and is
whitelisted and validated. The endpoint computes the selected aggregation per bucket and
returns it in the `value` field; the response also echoes `y` and `aggregation`. Each row
still carries `ts`, `ts_utc`, `group`, and the existing `min_value`, `max_value`, and `n`
fields for compatibility, plus series metadata. `tz` selects the timestamp representation
(`local` or `utc`). The usual `READ_MAX_WINDOW_DAYS` limit applies.

`/charts/timeseries.png` reuses that exact `/points` query, then renders one
`geofig-engine` `timeseries` figure in the API process and returns it as
`image/png`. It accepts the `/points` window, filters, `group_by`, `y`, and
`aggregation`, plus `x` (`ts` or `ts_utc`), `width` (320–2400), `height`
(160–1600), and optional `title`/`x_label`/`y_label` (at most 120 characters).
Rendering is serialized behind a process-wide lock because matplotlib shares
global state. There is no caller-supplied template or renderer. The response
carries `Cache-Control: private, max-age=60`, and an identical request is cached
in memory for 60 seconds in a 64-entry LRU; the cache key never includes the
bearer token. An empty or unplottable window returns `204 No Content`, invalid
parameters return `400`, and renderer failures return a generic `500` without
leaking internals. The JSON endpoints are unchanged.

Template-driven rendering is available through three additional endpoints:

- `GET /charts/templates` returns `geofig-engine==0.9.0`'s data-free template
  descriptions, each field's accepted types, and the whitelisted grouped-points
  columns. It returns `503` when template descriptions are unavailable.
- `POST /charts/render.png` takes the same window, filters, `points`, `tz`, and
  `aggregation` query parameters as `/charts/timeseries.png`, plus a JSON body of
  `template`, `mapping`, `settings`, `template_settings`, and `renderer`.
  Supported generic settings are `title`, `x_label`, `y_label`, `width`
  (320–2400, default 900), `height` (160–1600, default 300), `grid` (boolean,
  default `true`), `aspect` (`auto`, `4:3`, `3:2`, `16:9`, `1:1`, or `2:1`), and
  `xscale`/`yscale` (`linear` or `log`). An aspect preset overrides the requested
  height while staying inside the height bounds. Linear scales are matplotlib's
  default and are not sent explicitly, so polar templates such as `pie` and
  `radar` render normally; asking them for a log scale returns `400`. Mapping
  values must be whitelisted column names; `null` on an optional field applies the
  template default. `template_settings` is a flat `{field: value}` map validated
  against the selected template's `settings.fields`; unknown fields, unsupported
  options, and missing required values without a default return `400`. Both
  settings objects are part of the 60-second cache key. This endpoint always
  returns a matplotlib PNG, even if `renderer` is supplied as `bokeh`, so older
  clients keep their image path. `renderer` is validated (`matplotlib` or
  `bokeh`) and included in the cache key.
- `POST /charts/render.bokeh` accepts the same body and query parameters but
  requires `renderer: "bokeh"`. It renders the template with geofig's Bokeh
  backend and returns `bokeh.embed.json_item` JSON (`target_id`, `root_id`,
  `doc`, `version`) instead of an image. The dashboard rehydrates the document
  and embeds it in a Panel `Bokeh` pane. Bokeh figures use
  `sizing_mode="stretch_both"`, native tools/hover, and a per-figure legend.
  Each renderer has its own cache key so PNG and document responses never
  collide. A renderer that is not installed returns `503`; geometry the Bokeh
  backend does not support (non-cartesian coords, linked child axes) returns
  `400`; other failures stay generic `500`s.

The template endpoints use grouped `/points` rows and the same cache, lock,
`204` empty-window result, `400` validation errors, and generic `500` failure
behavior as the legacy endpoint.

`/series/{id}/points` keeps the same bucketing for one series (with an optional
`location_id` scope) and remains available for compatibility.

> **Phase 10 (implemented locally):** `GET /results/points` reads `observation.v_result`
> and exposes source, parameter, fraction, and detection metadata. The dashboard client
> has a matching method and extra color options, but charts still render legacy `/points`
> buckets through `/charts/timeseries.png`; source-aware chart wiring is pending. See
> [Phase 10](../docs/roadmap.md#phase-10--unified-results-schema).

`/results/points` uses the same bucketing, point budget, and local/UTC handling as
`/points`, but `group_by` is one of `location`, `parameter`, `unit`, `source_type`,
`method`, `fraction_type`, `detection_flag`, `quality_flag`, `serial`, or `channel`.
Optional filters are `location_id`, `location`, `parameter`, `source_type`, `serial`,
`channel`, `fraction_type`, `detection_flag`, `method`, and `quality_flag`.
`include_nondetects=true` adds nondetects using `plot_value` (reporting limit); by default
only numeric values are included. Invalid whitelisted parameters return HTTP 400. The
response echoes the request and returns bucketed rows:

```json
{
  "group_by": "source_type",
  "groups": ["logger", "lab"],
  "y": "value",
  "aggregation": "mean",
  "points": 100,
  "bucket_seconds": 1764,
  "tz": "utc",
  "data": [
    {
      "ts": "2026-01-01T00:00:00",
      "ts_utc": "2026-01-01T05:00:00+00:00",
      "value": 1.5,
      "min_value": 1.0,
      "max_value": 2.0,
      "n": 2,
      "group": "logger"
    }
  ]
}
```

## Example

```bash
curl -H "Authorization: Bearer $READ_API_TOKEN" \
  "https://transducer.internal:8443/api/loggers"
```

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `READ_USER` / `READ_PASSWORD` | `transducer_read` / required | Database role |
| `POSTGRES_HOST` / `POSTGRES_PORT` / `POSTGRES_DB` | `db` / `5432` / `transducer` | Connection |
| `READ_API_TOKENS` | required | Comma-separated `label:token` pairs |
| `READ_MAX_ROWS` | `10000` | Maximum page size |
| `READ_MAX_WINDOW_DAYS` | `31` | Maximum `start`..`end` span (Compose defaults it to `430` for the imported history) |
| `API_CORS_ORIGINS` | empty | Comma-separated allowed browser origins |
| `API_DOCS_ENABLED` | `false` | Serve `/docs` and `/openapi.json` |
| `SITE_TIMEZONE` | `America/New_York` | Default interpretation zone |

## Security and constraints

- Uses only the `transducer_read` role; no write or DDL capability. It can read
  `observation` reference tables and `v_result`, but not base `observation.result`.
- Bearer authentication is applied at the router level, before any database connection.
- Chart rendering uses whitelisted templates, mappings, generic settings, and
  template settings under a process-wide lock; renderer errors are never returned
  to the caller.
- Parameterized queries; no string interpolation.
- Pagination and maximum time-window limits enforced.
- CORS is empty by default; set `API_CORS_ORIGINS` for browser dashboards.
- Interactive docs are off by default on the internal VM.
- PostgreSQL is not published; the only entry point is Caddy on 8443.

## Run locally

```bash
cd api
python -m pip install -e ".[dev]"
READ_API_TOKENS=local:token READ_PASSWORD=... POSTGRES_HOST=127.0.0.1 \
  uvicorn transducer_api.app:create_app --factory --reload --port 8080
```

Compose uses the same factory command on port 8080 behind Caddy. Geofig is an
optional extra, not part of that default install. To exercise the chart endpoint,
install it from TestPyPI (the published wheel is `geofig-engine==0.9.0`, SHA-256
`0d03e8b174b53f3c71cfdc3e236ed14f7d7f35496969e55068fe1f335a9341aa`):

```bash
python -m pip install --no-cache-dir \
  --index-url https://test.pypi.org/simple/ \
  --extra-index-url https://pypi.org/simple/ \
  "geofig-engine[full]==0.9.0"
```

Keep this as a separate install. Do not combine it with `-e ".[geofig]"` in one
`pip` command: TestPyPI hosts an unrelated `FASTAPI 1.0` sdist that can shadow
the real FastAPI package from PyPI when TestPyPI is the primary index. The
test-only container image installs the API dependencies from PyPI first and
then installs geofig with `--no-deps`. Because `--no-deps` also skips the
`[full]` extras, that image installs `bokeh>=3.4` explicitly for the interactive
renderer target; without it, `/charts/render.bokeh` returns `503`.

The chart endpoints need this extra (`/charts/templates` specifically requires
0.9.0); all other endpoints work without it. The default `api/Dockerfile` is
unchanged. For a container test build, use
`api/Dockerfile.geofig` through the repository overlay:

```bash
docker compose -f docker-compose.yml -f docker-compose.geofig.yml config
docker compose -f docker-compose.yml -f docker-compose.geofig.yml build
docker compose -f docker-compose.yml -f docker-compose.geofig.yml up -d
```

To roll back, rebuild with the default Compose file and point the dashboard back
at the JSON `/points` client method; no schema or data changes are involved.

## Tests

```bash
python -m pytest -q
```

## Design reference

See [`../docs/network-security.md`](../docs/network-security.md) and
[`../docs/data-model.md`](../docs/data-model.md).
