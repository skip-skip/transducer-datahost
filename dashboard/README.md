# Transducer dashboard

Panel dashboard (FastAPI + HoloViz Panel) over the existing read-only
API. It has **no database credentials** and **no write routes on the read API**.
The browser authenticates with a read API token, and the dashboard forwards that
token on every data request.

Production URL: `https://<INGEST_HOSTNAME>:8443/dashboard/`.

> **Planned (Phase 10):** Source-aware result mappings (source type, parameter,
> fraction, and detection flag) over curated `observation` views are planned but
> **not implemented**. The current v4 mappings below are unchanged. See
> [Phase 10](../docs/roadmap.md#phase-10--unified-results-schema-planned).

## State

Layout state is a single version 4 JSON file on the Compose volume `dashboard_state`,
mounted at `/var/lib/transducer-dashboard/state.json`. It contains:

- `scenes`: shared scenes visible to every read key. Each scene has a name, a
  list of figures, and a list of legend panes.
- Each figure stores `id`, `title`, `x_label`, `y_label`, `mappings` (`x`, `y`,
  `aggregation`, `color`), and a grid layout (`x`, `y`, `w`, `h`), with `created_at`
  and `updated_at`. There are no per-figure location, analyte, or range fields.
- Each legend pane stores its own `id`, `title`, `figure_id`, `hidden_channels`,
  and grid layout. A legend must link to a figure in the same scene; deleting
  the figure deletes its legend panes. `hidden_channels` may name only `color`,
  `marker`, and `style`.
- `ui[<token label>]`: the selected scene, selected figure or legend, and scenes
  drawer collapse state for each user. The settings drawer collapse state and
  unpublished figure drafts are per session and are not stored.

Scenes are shared between all users; there are no personal scenes. The grid is
12 columns wide with 110 px rows, and a figure can be as small as one cell.

In the browser, the bottom-right SpeedDial offers **Lock**, **Figure**, and
**Legend**. Figure and Legend are the editing tools: items move and resize, and
painting an empty rectangle creates a figure or a legend pane. Lock freezes the
layout and disables selection and both draw tools. Click a card's title ribbon to
select it, and drag the ribbon or its lower-right corner. The active tool is per
session and resets to Figure on reload. Layout changes are saved immediately to
the shared state. The settings drawer opens only from its tab; selecting or
creating an item updates its contents without changing whether it is open.

The header banner shows the brand on the left, the selected scene name and figure
count in the center, and the signed-in user with Sign out on the right. The
canvas below it is just the grid.

The two rail drawers (scenes and figure settings) are full-height ribbons on
the left edge. Scenes is the leftmost tab and figure settings sits immediately
to its right. Each title is a vertical 44 px tab; opening a drawer reveals a
340 px body to the right whose content scrolls within the viewport. The drawers
stay in flow left-to-right, so opening scenes pushes the settings drawer and the
canvas right, and opening settings pushes the canvas. Both drawers can be open
at once, and both span the full height below the header.

The settings drawer has four sections. **Figure settings** holds Title, Template,
Aggregation method, and Start date and End date. New figures start with the
trailing 30 days ending today in the site time zone; clear both dates to use the
global `DASHBOARD_DEFAULT_WINDOW_DAYS` window instead. **Chart settings** holds
the in-figure title, X-label, Y-label, grid, aspect ratio, and axis scales.
**Template settings** holds controls declared by the selected template.
**Mappings** holds the template's mapping fields, including X-data (`ts` site-local
or `ts_utc`, default `ts`), Y-data (Value only, default `value`), and Color
(`none`, `location`, `series`, `serial`, `identification`, `unit`, `data_kind`, or
`channel`, default `identification`). Y-data selects only the data column `value`,
while Aggregation method is the separate reducer (the former mean/min/max/count
Y-data choices). Publish and Delete figure remain.

Edits apply to a session-local draft first: the form and that figure's chart preview
the change, and the figure card gets a yellow border (orange while selected) to show
it is unpublished. The drawer button reads `Publish` and is enabled while the figure
has changes; it reads `Published` and is disabled when the figure matches the shared
state. Reloading the page discards drafts.

Publishing writes only the changed settings and rejects a blank title or an unsupported
mapping. If another session changed the same settings after the draft started,
publishing opens a modal that offers **Overwrite** or **Revert to server state**;
closing the modal keeps the draft. Changes to other settings are merged because the
publish only writes the fields that were edited. Layout drags and resizes still save
immediately and are not part of a draft. Deleting a figure takes two clicks (delete,
then confirm) and also deletes legend panes linked to it.

Selecting a legend pane shows a legend settings drawer instead: Title, a Linked
figure selector, and one checkbox per channel the linked figure actually produces
(Color, Marker, Style). Clearing a channel hides only that legend subgroup; the
linked figure keeps every series. Every legend change saves immediately, with no
draft or Publish step. Deleting a legend takes two clicks.

Every figure in the selected scene loads a server-rendered chart. With catalog
metadata, charts use `ReadClient.render_chart_png(...)` and
`POST /charts/render.png` with the template, mapping, settings, template settings,
and window; the legacy `ReadClient.chart_png(...)` path calls
`GET /charts/timeseries.png` with the color mapping as `group_by` and forwards the
mapped `x`, `y` (always `value`), `aggregation` (default `mean`), and axis labels.
The read API reuses its `/points` bucketing and renders the selected
`geofig-engine` template; the dashboard does not construct charts in the browser.
Each figure's Chart settings choose a `Renderer` target: `Matplotlib (PNG)` is the
default and returns `image/png`, while `Bokeh (interactive)` calls
`ReadClient.render_chart_bokeh(...)` (`POST /charts/render.bokeh`) and embeds the
returned Bokeh document in the card with pan, zoom, and hover. Changing the
target previews the figure and refreshes every linked legend card. Color grouping
draws one colored line per distinct group value (values
`a`/`b`/`c` produce three lines). The matplotlib image carries no separate legend,
and Bokeh figures use a native per-figure legend; add a Legend pane to show the
linked figure's legend groups. A legend pane calls
`ReadClient.render_legend_png(...)` (`POST /charts/legend.png`) using the same
template specs and `LegendAccumulator`, and `ReadClient.legend_entries(...)`
(`POST /charts/legend`) to discover the available channels. Charts and legends
start from a loading placeholder; `204` renders a matching "No data in range"
card, and a read-API failure shows an inline error without breaking the rest of
the scene. A stored figure date range is sent as `YYYY-MM-DDT00:00:00` through
`YYYY-MM-DDT23:59:59.999999`; the fallback global window uses `SITE_TIMEZONE`.
Each request is capped at `DASHBOARD_MAX_POINTS`, and a figure range cannot exceed
`DASHBOARD_MAX_RANGE_DAYS`.

Writes take a process-wide lock plus a file lock, fsync a temporary file, copy
the previous version to `state.json.bak`, and atomically replace `state.json`.
The container runs one uvicorn worker.

A version 3 state file is archived to `state.v3.json` and replaced with a fresh
empty version 4 document on first load. Version 1 and version 2 files continue to be
archived as `state.v1.json` and `state.v2.json`, respectively. Archived files are never
published into the shared scenes.

The old `GET /series/{id}/points` endpoint and the grouped JSON `/points` endpoint
are unchanged; the dashboard charts use the PNG endpoint backed by that same
grouped query.

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `READ_API_URL` | `http://read-api:8080` | Internal read API base URL |
| `DASHBOARD_SECRET_KEY` | required | Signs the session cookie |
| `DASHBOARD_STATE_DIR` | `/var/lib/transducer-dashboard` | JSON state directory |
| `DASHBOARD_SESSION_MAX_AGE` | `28800` | Session lifetime (seconds) |
| `DASHBOARD_DEFAULT_WINDOW_DAYS` | `7` | Fallback window for figures without dates (new figures default to the past 30 days) |
| `DASHBOARD_MAX_RANGE_DAYS` | `430` | Maximum stored figure date span |
| `DASHBOARD_MAX_POINTS` | `2000` | Chart point cap |
| `DASHBOARD_COOKIE_SECURE` | `true` | Set `false` only for plain-HTTP local development |
| `SITE_TIMEZONE` | `America/New_York` | Chart window calculation time zone |

## Operations

Back up state while the service is running (atomic replace makes a read safe):

```bash
docker compose exec dashboard cat /var/lib/transducer-dashboard/state.json \
  > dashboard-state-$(date +%F).json
```

Restore by stopping the dashboard, replacing `state.json`, keeping ownership for
the container user (uid 10001), and starting it again. `state.json.bak` holds the
previous version. `state.v3.json` holds the archived version 3 document after a schema
upgrade; `state.v1.json` and `state.v2.json` hold older archives.

## Development

Install the package and test tools once:

```powershell
python -m pip install -e "dashboard[dev]"
```

Two local loops use fake fixtures and a temp state directory, so neither needs
Docker, PostgreSQL, or the VM read API.

Fast loop — Panel only, no login, CSP, or root-path proxy:

```powershell
.\scripts\dev_dashboard.ps1
# http://127.0.0.1:8081/
```

`panel serve --dev` reloads the session and the browser page when a Python
module changes. Layout, card, chart, and CSS edits are visible in about a
second. The stylesheets live in Python strings, so they reload with the module.

Prod-like loop — FastAPI + Panel, real login, cookies, CSP, and mount:

```powershell
.\scripts\dev_dashboard.ps1 -Mode prod
# http://127.0.0.1:8080/ — sign in with token "dev"
```

`uvicorn --reload` restarts the process, so the Panel session drops and the
browser needs a refresh. Use this loop for authentication, security headers,
`root_path`, and integration changes.

To exercise the production URL prefix in the prod-like loop:

```powershell
.\scripts\dev_dashboard.ps1 -Mode prod -RootPath /dashboard
# http://127.0.0.1:8080/dashboard/
```

The dev server strips the prefix the way Caddy does, so login redirects, cookie
paths, static assets, and the Panel websocket all keep the prefix. The fast
Panel loop has no proxy and rejects `-RootPath`.

Real read API instead of fixtures:

```powershell
$env:READ_API_URL = "https://172.19.68.64:8443/api"
.\scripts\dev_dashboard.ps1 -Mode prod -RealApi -CaBundle C:\certs\server.crt
```

`-CaBundle` sets `SSL_CERT_FILE` for the VM's self-signed certificate. The URL
host must match the certificate's subject or SAN; if it does not, use the
hostname in `READ_API_URL`.

Options:

| Option | Purpose |
|---|---|
| `-Mode fast\|prod` | Panel-only loop (default) or FastAPI loop |
| `-Port` | Override 8081 (fast) or 8080 (prod) |
| `-RootPath /dashboard` | Prod mode only: serve under the production prefix |
| `-ResetState` | Delete only `%TEMP%\transducer-dashboard-dev` |
| `-NoSeed` | Start empty instead of creating the demo scene |
| `-RealApi` | Use `READ_API_URL` instead of fake data |
| `-Api URL` | Set `READ_API_URL` for this run |
| `-CaBundle PATH` | Set `SSL_CERT_FILE` for this run |

Dev state is written to `%TEMP%\transducer-dashboard-dev`, never to the
production volume. `state.json` there is independent of the Compose volume, so
production scenes are not visible unless you copy the file.

Tests and lint (same commands as `.github/workflows/dashboard.yml`):

```powershell
.\scripts\check_dashboard.ps1
```

Individual steps (run from the repository root):

```powershell
python -m ruff check --select E9,F63,F7,F82 dashboard
python -m ruff check dashboard/tests/test_dashboard_client_contracts.py dashboard/tests/test_dashboard_view_models.py dashboard/tests/test_dashboard_smoke.py dashboard/tests/test_dashboard_live_authorization.py
python -m mypy --follow-imports=silent --ignore-missing-imports dashboard/transducer_dashboard/api_errors.py dashboard/transducer_dashboard/read_client.py dashboard/transducer_dashboard/admin_client.py dashboard/transducer_dashboard/auth.py dashboard/transducer_dashboard/notifications.py dashboard/transducer_dashboard/settings.py dashboard/transducer_dashboard/ui_tokens.py dashboard/transducer_dashboard/workspace_state.py
python -m pytest dashboard/tests -q --tb=short -W ignore --ignore=dashboard/tests/test_dev_fixtures.py
```

`dashboard/tests/test_dev_fixtures.py` is excluded from the CI/lint check set
because of pre-existing `Session(label=...)` and `DashboardSettings` signature
drift in `dashboard/dev_fixtures.py`; a full `python -m pytest dashboard/tests`
run still reports those two baseline failures. Full repo-wide `ruff check` and
`mypy dashboard/transducer_dashboard` also have pre-existing lint/mixin typing
debt outside the scoped CI check set.
