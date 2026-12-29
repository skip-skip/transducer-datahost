# Panel dashboard design

**Status:** Accepted; v4 mappings implemented locally, browser verification pending ([ADR-028](decisions.md#adr-028-use-holoviz-panel-for-the-dashboard-frontend))

> **Phase 10 (partial):** Source-aware mappings (source type, parameter, fraction, and
> detection flag) are available as read-client and color options over `observation.v_result`,
> but the UI is not wired to `/results/points` yet. The v4 data-column and grouping
> selectors below (`value` plus location/series/serial/identification/unit/data_kind/
> channel) remain the current design. See
> [roadmap.md](roadmap.md#phase-10--unified-results-schema).

> **Template-driven extension:** Figures now carry an optional `template` and
> figure-level `aggregation`; `mappings` fields come from the API's geofig template
> catalog instead of the fixed X/Y/color widgets described below. The fixed widgets
> remain only as the fallback catalog and legacy `/charts/timeseries.png` path. See
> [dashboard.md](dashboard.md#4-ui) for current behavior.

This document defines the replacement dashboard frontend. It supersedes the
FastAPI + Jinja2 + HTMX + Plotly UI described in [dashboard.md](dashboard.md)
once the implementation lands.

## 1. Purpose and scope

The dashboard becomes a Python-only Panel application mounted inside the existing
FastAPI service. The MVP deliberately stays small:

- A left rail of full-height ribbon drawers holds two cards, **scenes** and the
  selected figure's **settings**. Scenes is leftmost; each body opens to the
  right and pushes the next drawer and the canvas right.
- A scene is a named collection of figures placed in a gridded canvas.
- Scenes can be created and deleted.
- **All scenes are shared between all users.** There are no personal scenes.
- Painting empty grid cells creates a figure with the painted span; one cell is
  the smallest figure.
- A figure has a title ribbon. Clicking the ribbon selects the figure; dragging
  the ribbon moves it within the grid.
- Selecting a figure highlights it and populates the settings drawer. The
  drawer opens only from its tab.
- Only time-series figures are implemented.

Non-goals for this MVP:

- Non-time-series figure types (maps, tables, gauges, and so on).
- Personal or private scenes.
- Scene rename.
- Lazy viewport chart loading or request throttling.
- Real-time collaboration or conflict resolution.
- Dashboard state in PostgreSQL.
- React, Node, or a JavaScript build step.

## 2. Architecture

```text
Browser
  |  HTTPS :8443/dashboard/*
  v
Caddy (unchanged; strips /dashboard)
  |
  v
FastAPI service
  |-- /login, /logout, /health
  |-- security headers
  |-- Panel app mounted at "/" via panel.io.fastapi.add_applications
  |       |
  |       | httpx + browser user's read token
  |       v
  |   read-api:8080
  |
  |-- StateStore (JSON + file lock)
          v
      /var/lib/transducer-dashboard/state.json
      (dashboard_state Docker volume)
```

- Panel is mounted in the same process as FastAPI. There is no second service and
  no separate Panel port.
- FastAPI keeps authentication, the health endpoint, the security headers, and
  the `StateStore`/`ReadClient` dependencies.
- Panel owns the dashboard UI and calls the existing read API through
  `ReadClient` using the browser user's token.
- The dashboard still has no database credentials and no write route on the read
  API.
- Panel **>= 1.5** is required for `panel.io.fastapi.add_applications`. The
  development environment was upgraded from 1.4.4 and the mount is verified with
  Panel 1.10 and Bokeh 3.10.

### Mount verification

The mount-stage placeholder confirmed the integration assumptions:

- FastAPI `/login`, `/logout`, and `/health` routes take precedence over the
  Panel application mounted at `/`.
- `pn.state.cookies` exposes the existing signed session cookie to the Panel
  application.
- Security headers wrap Panel responses because the header middleware is added
  after `add_applications`.
- Panel serves its Bokeh and extension JavaScript locally; the page contains no
  CDN references.
- `--root-path /dashboard` preserves the login redirect and cookie path, and the
  relative Panel asset URLs resolve under the prefix.
- The mount-stage placeholder rendered under a policy without `unsafe-eval`. That
  measurement did not survive contact with the real UI: the GridStack layout needs
  `'unsafe-eval'` and `blob:` (see [Content Security Policy](#content-security-policy)).

## 3. Authentication and session flow

The existing read-token login is preserved.

1. `GET /dashboard/login` renders the FastAPI login form.
2. `POST /dashboard/login` calls `GET /api/whoami` with the submitted token.
3. On success, FastAPI stores `{label, token}` in the existing signed,
   `HttpOnly`, `Secure`, `SameSite=Strict` cookie.
4. The Panel app reads that cookie from `pn.state.cookies` and validates it with
   the same `itsdangerous` serializer and `DASHBOARD_SECRET_KEY`.
5. If the cookie is missing or invalid, the Panel app renders a sign-in link to
   `/login` instead of the workspace. FastAPI may also redirect unauthenticated
   page requests before Panel renders.
6. `POST /dashboard/logout` clears the cookie and redirects to the login page.
7. A `401` from the read API clears the session and returns the user to login.

The token is never rendered into the page, written to logs, or exposed through a
query string. The websocket session is only useful when the cookie is valid
because the app refuses to load data without a session.

### Content Security Policy

Panel and Bokeh require a wider policy than the previous `script-src 'self'`. Two
policies are served. The Panel document and its static assets get:

- `default-src 'self'`
- `script-src 'self' 'unsafe-inline' 'unsafe-eval' blob:`
- `style-src 'self' 'unsafe-inline'`
- `img-src 'self' data:`
- `font-src 'self' data:`
- `connect-src 'self' ws: wss:`
- `worker-src 'self' blob:`
- `frame-ancestors 'none'`
- `base-uri 'self'`
- `form-action 'self'`
- `object-src 'none'`

`/login`, `/logout`, `/health`, and every route added later keep the strict policy,
identical except that `script-src` is `'self' 'unsafe-inline'`. The middleware
allowlists the relaxed policy by route path (`/` and `/static/`), stripping the
`root_path` first because uvicorn prepends `--root-path` to `scope["path"]` even
though Caddy already removed the prefix. A new route therefore cannot inherit
`'unsafe-eval'` by accident.

`'unsafe-eval'` and `blob:` are not optional configuration. `pn.layout.GridStack` is
a `ReactiveHTML` subclass, and Panel implements `ReactiveHTML` scripts by compiling
them with `new Function`, which only `'unsafe-eval'` permits. Bokeh's `CustomJS`
does the same. Bokeh 3 ships ES modules and Panel bundles `es-module-shims`, which
executes them from `blob:` URLs, hence `blob:` in `script-src`.

The mount-stage measurement claimed no `unsafe-eval` was needed; it was taken
against a placeholder that never instantiated `ReactiveHTML`. The accepted policy is
recorded in ADR-028 with the compensating controls: every HTML pane escapes
untrusted text, `frame-ancestors 'none'`, `base-uri 'self'`, `object-src 'none'`,
`nosniff`, and no external origins in any directive. Any future component that
widens the policy further needs another ADR amendment.

`X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, and
`Referrer-Policy: same-origin` stay.

Panel resources must be served by the dashboard itself. No CDN request is
acceptable, and the browser network log is part of the verification checklist. With
devtools open, `cdn.jsdelivr.net/*.map` requests are reported as blocked; those are
source-map fetches prompted by `//# sourceMappingURL=` comments inside the locally
served bundles, not code loads. They are expected and must not be "fixed" by adding
the CDN to `connect-src`.

## 4. State model (version 4)

State remains one JSON file on the `dashboard_state` volume.

> **Current state is version 5.** It adds shared `datasets` (name plus ordered
> `column_filter`/`date_range`/`value_range` operations), a `Dashboards` /
> `Datasets` page selector, and `ui` keys `page` (default `dashboards`) and
> `selected_dataset_id` (default `null`). A version 4 document is migrated
> additively on load. The version 4 shape below remains the figure/scene legacy
> reference.

```json
{
  "version": 4,
  "scenes": [
    {
      "id": "7f3c2a...",
      "name": "Aquifer tests",
      "figures": [
        {
          "id": "b91e4d...",
          "title": "GC-1980 water level",
          "x_label": "Time",
          "y_label": "Level (m)",
          "mappings": {"x": "ts", "y": "value", "aggregation": "mean", "color": "identification"},
          "layout": { "x": 0, "y": 0, "w": 3, "h": 2 },
          "created_at": "2026-11-17T13:00:00Z",
          "updated_at": "2026-11-17T13:00:00Z"
        }
      ],
      "created_at": "2026-11-17T13:00:00Z",
      "updated_at": "2026-11-17T13:00:00Z"
    }
  ],
  "ui": {
    "analyst-1": {
      "selected_scene_id": "7f3c2a...",
      "selected_figure_id": "b91e4d...",
      "scenes_tray_collapsed": false
    }
  }
}
```

### Invariants

- `version` is `4`.
- `scenes` is a list. Scene IDs and figure IDs are unique non-empty strings.
- Scene and figure names/titles are non-empty strings; `x_label` and `y_label`
  are strings.
- `mappings` contains `x` (`ts` site-local or `ts_utc`), `y` (a data-column
  selector with only `value`), `aggregation` (`mean`, `min`, `max`, `count`, or
  `sum`), and `color` (`none`, `location`, `series`, `serial`, `identification`,
  `unit`, `data_kind`, or `channel`). Defaults are `ts`, `value`, `mean`, and
  `identification`, giving `{"x": "ts", "y": "value", "aggregation": "mean",
  "color": "identification"}`. There are no `location_id`, `series_id`, or
  `range` fields.
- `layout` contains integer `x`, `y`, `w`, `h` with:
  - `x >= 0`, `y >= 0`
  - `w >= 1`, `h >= 1`
  - `x + w <= 12`
- `ui` is an object keyed by token label. Each entry may contain
  `selected_scene_id`, `selected_figure_id`, and `scenes_tray_collapsed`.
- Deleting a scene or figure clears matching selections for every user.

### Grid constants

- 12 columns.
- 6 rows.
- 110 px row height.
- 110 px column width, so cells are square.
- Minimum figure size: 1 cell (1 column x 1 row).

These are module constants for the MVP. The grid is a single static size:
1320 x 660 px. It never grows when figures are created and does not scale with
the browser; a viewport narrower than the canvas scrolls it horizontally.
Per-scene grid configuration is a follow-up.

Out-of-bounds layouts in a version 4 document are rejected; the fixed canvas is
not grown to fit them.

### Older state versions

There is no automatic migration. On first load of an older document, the file is
archived by its version and replaced with a fresh document:

1. Copy `state.json` to `state.v1.json`, `state.v2.json`, or `state.v3.json` for a
   version 1, 2, or 3 document, respectively.
2. Write a fresh version 4 document with no scenes.
3. Leave the archived file on the volume for manual recovery.

No saved figure settings are published into the shared scenes, so a container
upgraded from v1, v2, or v3 starts with an empty dashboard.

## 5. Domain operations

The domain layer is plain Python and is testable without Panel.

- `create_scene(state, name=None) -> scene`
  - Defaults to the next free `Scene N` name.
- `delete_scene(state, scene_id) -> None`
  - Removes the scene and clears matching UI selections.
- `add_figure(state, scene_id, x, y) -> figure`
  - Creates a default-size (3 x 2) figure at `(x, y)`.
  - Defaults: title `Untitled figure`, axis labels `Time` and `Value`, and
    mappings `x = ts`, `y = value`, `aggregation = mean`, `color =
    identification`.
- `add_figure_at(state, scene_id, x, y, w, h) -> figure`
  - Creates a figure with the exact span painted on the canvas (1 x 1 or
    larger) and never falls back to another slot.
- `update_figure(state, scene_id, figure_id, *, title, x_label, y_label,
  mappings) -> figure`
  - Validates the title and mappings; no series or location lookup is needed.
- `delete_figure(state, scene_id, figure_id) -> None`
  - Clears matching UI selections.
- `update_layout(state, scene_id, layouts) -> None`
  - Accepts a batch keyed by figure ID.
  - Validates bounds and minimum size.
- `set_ui(state, label, **changes) -> None`
  - Stores selection and scenes drawer state per user.

Any valid read token may create or delete scenes and edit figures. There is no
personal/shared split and no editor allowlist in the MVP.

## 6. Panel component tree

```text
Shell (custom pn.Row / pn.Column with self-hosted CSS)
├── Header banner (three-region grid, fixed to the viewport at full width)
│   ├── Left: page selector (Dashboards / Datasets)
│   ├── Center: scene name · figure count ("No scene selected" when none;
│   │   blank on Datasets)
│   └── Right: "Signed in as <user>" and Sign out
├── Left ribbon rail (44 px vertical tabs, two independent right-opening drawers,
│   stacked left-to-right and spanning the viewport height)
│   ├── Scenes drawer (leftmost; collapse persists per token label)
│   │   ├── Scene list (selected scene highlighted)
│   │   ├── + New scene
│   │   └── Delete scene (with confirm step)
│   └── Figure settings drawer (collapse is per session)
│       ├── Empty state: "Select a figure"
│       └── Selected figure
│           ├── Figure settings
│           │   ├── Title
│           │   ├── X-label
│           │   └── Y-label
│           ├── Mappings
│           │   ├── X-data: ts (site-local) / ts_utc
│           │   ├── Y-data: value (only)
│           │   ├── Aggregation method: mean / min / max / count / sum
│           │   └── Color: none / location / series / serial /
│           │       identification / unit / data_kind / channel
│           ├── Publish (disabled and labeled "Published" when synced)
│           └── Delete figure
└── Center scene canvas
    └── SceneGrid (Panel GridStack subclass)
        ├── FigureCard
        │   ├── FigureRibbon (Button; drag handle; click to select)
        │   └── ChartPane (Image or Bokeh pane, or placeholder)
        └── LegendCard
            ├── FigureRibbon (Button; drag handle; click to select)
            └── LegendPane (Image or Bokeh pane, or placeholder)
└── Tool SpeedDial (fixed bottom-right; Lock / Figure / Legend)
```

The header is a single `pn.pane.HTML` using a CSS grid (`1fr auto 1fr`) so the
page selector, scene summary, and user block stay left, center, and right. It is
pinned to the viewport with `position: fixed`, a `100vw` width, and a constant
`HEADER_HEIGHT`, so it always covers the top of the screen at full width and
neither widens with the fixed-size canvas nor moves when that canvas scrolls.
The pane keeps an equal-height slot in the shell flow so the rail and canvas
start below the banner. The canvas below it is just the grid: scene title and
figure count live only in the banner.

A persistent `pn.Modal` is appended to the shell and opened only when a publish
conflicts with another session's change. It offers **Overwrite** and **Revert to
server state**.

A custom shell is preferred over a Panel template for the MVP because it keeps
the rail simple and avoids template resource dependencies. Two independent
`pn.Card`s are used instead of one `pn.Accordion` so the scenes and settings
collapse states stay independent; selecting a figure populates the settings
drawer without changing its open state.

Panel 1.10's only built-in drawer is `pn.ui.Drawer`, a Material UI component
re-exported from `panel-material-ui`. Its `docked` + `inline` mode does not fit
this rail: the dock tab is a 24 x 48 px chevron-only control with no title, a
closed drawer collapses to 0 px of layout width and positions its tab at
`right: -24px` (so two closed drawers overlap), and `dock_icon` is ignored in
inline mode. Using it would also switch the session to the Material design and
raise the dependency floor from Panel 1.5 to 1.10. A hybrid using
`variant="persistent"` for the body with custom tabs was considered too, but it
still pulls in the Material dependency and design for no geometry gain. Each
card is therefore restyled as a full-height ribbon. The rail is a `pn.Row` of
cards docked to the left edge of a full-height flex column: scenes is leftmost
and figure settings sits immediately to its right. Each card's shadow root is a
flex row with a 44 px vertical tab and a 340 px body that opens to the right;
the tab and body stretch to the full height of the rail below the header, and
the body scrolls when its content is taller than the viewport. The tab title is
a custom header pane with `writing-mode: vertical-rl` so it reads bottom-to-top;
Panel's built-in chevron points right while the drawer is closed and down while
it is open. Because the drawers stay in flow left-to-right, opening scenes
pushes the settings drawer and the canvas right, and opening settings pushes the
canvas. The rail gets inline `flex: 0 0 auto`, `width: max-content`, and
`height: 100%`; the canvas uses `sizing_mode="stretch_both"`. A rail stylesheet
overrides Panel's computed `min-width: 300px` so both closed tabs measure 88 px.
Inline styles are required for the rail and canvas because they live inside
nested Bokeh shadow roots, where shell stylesheets do not reach.

## 7. Grid interaction specification

### SceneGrid

`SceneGrid` subclasses `panel.layout.GridStack` and extends its render script to:

- accept a drag only when the mousedown's composed path includes
  `.figure-ribbon` (shared by figure and legend cards), which crosses the card
  shadow roots that a `querySelector`-based `handle` option cannot reach;
- re-target an accepted ribbon event at the grid item before handing it to
  GridStack, because GridStack ignores drags that start on a form control and
  the ribbon is a Button;
- set `minW = 1` and `minH = 1`;
- toggle moving and resizing from the active tool (editable for `figure` and
  `legend`, frozen for `lock`);
- paint a free rectangle while a draw tool is active and report it, with its
  kind, to Python;
- publish the measured cell width and height as CSS variables for the grid
  background.

The grid is fixed at `GRID_ROWS` rows (6) and `GRID_ROWS * GRID_ROW_HEIGHT`
(660 px) tall and `GRID_COLUMNS * GRID_CELL_WIDTH` (1320 px) wide. Both the grid
and its wrapper use `fixed` sizing, so neither dimension follows the browser;
creating figures never changes the canvas or the card density. The canvas fills
the space beside the rail and scrolls horizontally when that space is too
narrow; it sets `min_width=0` explicitly because Panel otherwise infers a
`min_width` from the fixed-width child and refuses to shrink. Card `left` and
`width` stay percentages, but they are now percentages of a fixed canvas, so
every cell remains 110 px wide. The row height is a
server constant (`SceneGrid.cell_height`, defaulting to `GRID_ROW_HEIGHT`) that
the render script passes to GridStack directly. It is never derived from
`model.height`, `offsetHeight`, or any other measurement: a re-render happens
before the new element has been laid out, and a zero measurement makes GridStack
discard its generated geometry stylesheet, which collapses every card to the top
of the canvas. The `after_layout` and `nrows` scripts re-assert the same
constant, and the render script disposes any previous GridStack instance on the
old element before initializing the new one. Panel also sizes each figure card
from the same explicit height.

The same geometry is written into the rendered HTML: every `.grid-stack-item`
carries inline `position`, `left`, `width`, `top`, and `height` computed from
its cells and `cell_height`. GridStack normally positions items from a
per-instance stylesheet generated at init, and Panel discards the shadow-root
element that holds it when it re-renders the component. Inline geometry survives
that replacement, and `sync_item_geometry()` re-applies it from the live
GridStack nodes after init, on `change`, and on every resize or layout pass, so
a drag or resize cannot leave stale pixel geometry behind.

The geometry is never removed while a card is being dragged or resized. Removing
it would hand the layout back to the generated stylesheet, and if a re-render has
discarded that stylesheet every card collapses. The `drag` event calls
`sync_item_geometry(active)` for the other cards, skipping the one under the
pointer so the drag helper can place it freely.

The `resize` event deliberately does **not** skip the active card, so the inline
geometry that survives a re-render always matches its snapped span. That alone
is not enough for the contents: GridStack's `_dragOrResize` returns early when
the rounded `w`/`h` have not changed, so its `resize` callback fires only on cell
crossings. DDResizable writes raw mouse-pixel inline width and height on *every*
move, and the chart uses `sizing_mode="stretch_both"`, so between crossings the
chart follows the pointer while the box appears snapped. The stylesheet therefore
pins each legal span with an author `!important` rule keyed on the `gs-w`/`gs-h`
attributes GridStack writes at each crossing; those declarations beat DDResizable's
non-important inline pixels. The `resize` callback also invalidates the Bokeh
layout, which re-measures the chart at exactly the moment the snapped size changes.

GridStack fires `resizestop` from inside its resize helper's stop callback, and
`DDResizable._cleanHelper()` then restores the inline `width`, `height`, `left`,
and `top` captured when the resize began. The render script therefore re-applies
the snapped node geometry on the next microtask, after that cleanup, and only
then invalidates the layout. Without the deferred pass a horizontal resize can
leave the card box at the pre-resize cell size while the chart has already
reflowed to a larger one, so the figure clips until the card is moved or the
page is reloaded. The drag helper removes its styles *before* firing `dragstop`
and does not restore `width` or `height`, which is why drags never showed the
same symptom.

The row height is also written to `data-cell-height` on `#grid`, and the render
script reads it from there rather than from the data model. It compares
`gridstack.opts.cellHeight` (not `getCellHeight()`, which measures the first item
when the option is zero) and re-applies the constant when they differ.

The grid canvas is light gray (`#f7f8fa`) with 1 px cell lines (`#e2e6ec`).
The rule targets the inner `.grid-stack` element and sizes the background with
two CSS variables, `--td-cell-width` and `--td-cell-height`. The render script
sets them from `gridstack.cellWidth()` and `gridstack.getCellHeight()` and
refreshes them from a `ResizeObserver` and after each layout, so the lines follow
the cell size GridStack actually snaps to rather than a fixed guess. The rule
lives in `GRID_CSS` because the canvas is inside the grid component's shadow
root, where the shell stylesheet cannot reach.

### Tool dial

The bottom-right corner holds a native `pn.ui.SpeedDial` with exactly three
options: **Lock**, **Figure**, and **Legend** (Material icons `lock`,
`insert_chart`, `list`). The active tool is session-local: it is not written to
the state file and resets to **Figure** on reload.

`Figure` and `Legend` are the edit tools: items move and resize, and painting an
empty rectangle creates a figure or a legend pane respectively. `Lock` disables
moving, resizing, painting, selection, and both draw tools.

`SceneGrid.tool` is a `param.Selector` over `figure`, `legend`, and `lock`
(`locked` remains a derived compatibility flag). Its script calls
`gridstack.enableMove()` and `enableResize()` while a draw tool is active and
toggles the `td-mode-edit` / `td-mode-lock` classes that set the cursor and
suppress selection. The shell keeps the authoritative tool and passes it to each
new grid after a refresh, so rebuilding the canvas does not drop it.
`FigureCard.set_locked` and `LegendCard.set_locked` disable their ribbon buttons,
which prevents selection, and `DashboardShell.select_figure` and
`select_legend` also return early while locked.

The dial is a fixed `pn.Column` wrapper (`SPEEDDIAL_CSS` with `position: fixed`,
`right: 1rem`, `bottom: 1rem`, `z-index: 9000`, `width: 64px !important`,
`overflow: visible !important`) around `self.dial = pn.ui.SpeedDial(...)` with
`direction="up"`, `label="Canvas tool"`, and `persistent_tooltips=True`. It is
only in the shell's visible objects on the Dashboards page and is disabled while
no scene is selected. The toast sits to its left at `right: 7.5rem` so the two
do not overlap. `set_locked` remains as a compatibility shim: `True` maps to
`tool="lock"` and `False` to `tool="figure"`.

In Figure/Legend modes `dial.color` is `primary` (`MuiFab-primary`) and MUI's
native hover, focus, and click opening applies. In Lock mode `dial.color` is
`warning` (`MuiFab-warning`) and the dial must open only on click (or keyboard
activation), not on hover or FAB focus. `pn.ui.SpeedDial` does not expose MUI's
`disableHoverListener`/`disableFocusListener` props, so a comment-free
`SPEEDDIAL_GUARD_JS` string is installed via
`self.dial.jscallback(**{"data.color": SPEEDDIAL_GUARD_JS})` during dial
construction (before `get_root()`; the callback path must be `data.color` on the
`ReactComponent` model). A one-time `window.__tdDialGuardStarted` flag installs
capture-phase `mouseover`, `pointerover`, and `focusin` listeners directly on
each SpeedDial `ShadowRoot` discovered by a `MutationObserver` over the document
and shadow roots, so it survives Dashboards -> Datasets -> Dashboards remounts
without another color change. The handler returns immediately unless the shadow
root's `.MuiSpeedDial-fab` has class `MuiFab-warning`. For `focusin` it calls
`stopPropagation()` only when `e.target === fab` (blocking MUI's open-on-focus
and Escape-refocus reopen while leaving action-button focus intact); for
`mouseover`/`pointerover` it stops propagation only when no ancestor `button`
exists or the hovered button is the FAB (so hovering an open lock menu keeps it
open). Native MUI close behavior is preserved: mouse-leave, `Escape`, or a click
on the FAB closes the dial; selecting an action in Lock leaves it open until one
of those close events occurs.

### Canvas painting

1. `pointerdown` on empty canvas converts the pointer position to a cell with
   GridStack's `getCellFromPixel({left, top}, true)`. The handler returns early
   while the tool is `lock`.
2. The anchor cell must be inside the grid and free. Otherwise the gesture is
   ignored. The anchor is a single cell, so a plain click creates a 1 x 1 item.
3. A `.td-paint` overlay shows the footprint. It is absolutely positioned from
   the measured cell width and height, sits behind the cards, and has
   `pointer-events: none`.
4. While dragging, the rectangle grows toward the cursor one row or column at a
   time. It stops at the first occupied cell, so a span never overlaps an item
   or leaves the grid. Growing left or up moves the origin with it.
5. `pointerup` writes the span and its `kind` (`figure` or `legend`) to the
   `figure_span` string parameter as JSON and leaves a card-shaped
   `.td-pending-figure` placeholder in the painted cells. The placeholder has a
   ribbon bar and a “Creating figure…” or “Creating legend…” body with a subtle
   pulse, so the empty grid is not exposed while the item is persisted.
6. A Python watcher clears the parameter and calls
   `DashboardShell.create_span`, which dispatches to `create_figure_span` or
   `create_legend_span`. Each runs `scenes.add_figure_at` or
   `scenes.add_legend_at` inside one `StateStore.mutate`. The new item keeps the
   exact painted layout, is selected, and is persisted immediately.
7. The scene functions validate the bounds, the one-cell minimum, occupancy, and
   (for a legend) that the scene has a figure to link. A painted span never
   falls back to a free slot; a conflicting write reports instead of creating an
   item.
8. The placeholder clears when a real `.grid-stack-item[data-id]` is added to
   the grid, which is detected with a `MutationObserver`. A 15-second fallback
   timeout clears it if the backend never answers. Locking the canvas also
   clears it. New paint gestures and hover previews are ignored while an item
   is pending.

Hovering without pressing shows a one-cell preview.

### Targeted refresh after create

`DashboardShell._refresh_after_create` avoids a full-shell `refresh()` when a
figure or legend is created:

- `_append_figure_card` or `_append_legend_card` places the card directly in the
  live `SceneGrid`, records it in the matching card map and shared grid-id map,
  and leaves every existing card untouched.
- The header is re-rendered for the new figure count, the selection and settings
  drawer are updated, and only the new item is rendered.
- The grid keeps the same row count and height, so creating an item never
  changes the canvas geometry or the card density. Scene operations reject
  layouts that would extend past the fixed grid and fall back to the first free
  slot when a requested cell does not fit.
- A canvas-only `_rebuild_canvas` remains the fallback when no live grid can
  accept the card, and a full `refresh()` remains the fallback if the view
  structure is unexpected.

The targeted path keeps the pending placeholder useful: the placeholder is drawn
in the live grid, and the `MutationObserver` in the render script clears it as
soon as a `grid-stack-item` appears. Because the grid's children changed, Panel
re-renders the `ReactiveHTML` component and GridStack is initialized again on a
fresh element; that re-render is safe because the row height is a server
constant rather than a measurement, and because the previous GridStack instance
is disposed before the new one starts.

### Ribbon click versus drag

- The ribbon is a Panel `Button` styled as the figure title bar.
- GridStack's drag helper is gated on the event path: only a gesture that
  passed through `.figure-ribbon` starts a move, and ribbon events are
  re-targeted at the item so GridStack's form-control guard does not reject the
  Button.
- Clicking selects the figure, updates the highlight, and populates the settings
  drawer. Dragging moves it; both gestures start on the same handle.
- Moving, resizing, and selection are disabled while the layout is locked.

### Selection highlight

The selected figure card receives an extra CSS class. Selection updates the
existing card in place; it does not rebuild the grid.

### Draft and publish

- Settings edits (title, axis labels, mappings) update a session-local draft
  keyed by figure ID. The draft holds only the fields the user changed.
- The settings form and the figure chart render from the stored figure with the
  draft overlaid. No state file write happens on edit.
- A figure with a draft gets `figure-unpublished` (yellow border) and, when also
  selected, `figure-unpublished figure-selected` (orange border). The two flags
  are tracked separately so a selection change cannot drop the unpublished class.
- Reverting a field to its stored value removes that override. An empty draft is
  deleted and the button returns to `Published`.
- `Publish` validates the effective figure (non-blank title and supported
  mappings), then writes only the overridden fields inside one
  `StateStore.mutate`. No read API lookup is required.
- The baseline settings signature is recorded when the draft starts. Inside the
  mutation, only the fields being written are compared with the baseline; a
  difference raises `PublishConflict`, writes nothing, and opens the modal.
  A server change to a field the draft does not write is merged.
- Overwrite reloads state, re-validates against the current figure, and
  force-writes the draft. Revert drops the draft, reloads state, and refreshes.
  Closing the modal keeps the draft. Selecting another figure or scene closes
  the modal and clears the pending target.
- Drafts survive scene switches within the session and are discarded on reload.
  Deleting a figure or scene prunes its drafts.
- Layout drag/resize is not part of a draft; it continues to save immediately.

### Layout persistence

- Panel's `GridStack.state` updates on `dragstop` and `resizestop`.
- A watcher maps Panel object IDs back to figure IDs and calls
  `update_layout`.
- The initial render write is ignored.
- Layout is saved immediately on stop; no debounce is needed because GridStack
  only publishes state at the end of an interaction. Saving is silent.
- Errors and confirmations appear as a fixed toast in the bottom-right corner
  that fades out after 3 seconds. The toast is out of the layout flow, so it
  never moves the canvas.

### Scene switching

Selecting another scene builds a new `SceneGrid` for that scene. The previous
grid is discarded. The selected scene is stored in per-user UI state.

## 8. Chart specification

- The default renderer returns PNG bytes that are wrapped in `pn.pane.Image`
  with `sizing_mode="stretch_both"`. The optional Bokeh renderer returns a
  Bokeh document JSON item (`bokeh.embed.json_item`) that the dashboard rebuilds
  with `Document.from_json`, detaches from its temporary document, and embeds in
  `pn.pane.Bokeh`. No HTML iframe or CDN dependency is involved; the dashboard
  still does not depend on geofig.
- With catalog metadata, `ReadClient.render_chart_png(...)` calls
  `POST /charts/render.png` with the figure's window, template, mapping,
  generic settings, template settings, timezone, aggregation, and
  `DASHBOARD_MAX_POINTS`. When the figure's `chart_settings.renderer` is
  `bokeh`, the shell calls `ReadClient.render_chart_bokeh(...)` and
  `POST /charts/render.bokeh` with the same payload instead. Without metadata,
  `ReadClient.chart_png(...)` keeps the legacy `GET /charts/timeseries.png` path
  with `group_by` and forwards `mappings.x`, `mappings.y` (`value`),
  `mappings.aggregation` (default `mean`), `x_label`/`y_label`, the global
  window, and the site time zone. The points budget is shared across groups.
- Both template endpoints reuse the `/points` whitelists and bucketing:
  `y=value` and `aggregation` in `mean`, `min`, `max`, `count`, `sum`. They
  render the selected `geofig-engine` template in the API process under a lock.
  The PNG endpoint always uses matplotlib and returns `image/png`; the Bokeh
  endpoint uses the Bokeh renderer and returns `application/json`. Both carry a
  60-second private cache lifetime, and their cache keys include the renderer so
  the two representations never collide.
- `mappings.x` chooses the x column, `mappings.y` is `value`, and
  `mappings.aggregation` selects the reducer behind the plotted `value`.
  `x_label` and `y_label` are applied to the axes. Matplotlib images have no
  client-side hover tooltip; Bokeh figures use the renderer's native tools,
  hover, and an interactive legend.
- Color grouping draws one colored line per distinct `group` value: group values
  `a`/`b`/`c` create three lines. Matplotlib images carry no separate legend;
  Bokeh chart payloads carry native legends that the dashboard detaches and
  renders in a linked legend pane. `color = none` draws a single ungrouped line.
- `204 No Content` shows "No data available." A failed chart shows an inline
  error and does not break the scene. A template the Bokeh renderer does not
  support (currently non-cartesian coords and linked child axes) reports a clear
  inline error; the matplotlib target remains available.
- A legend pane is a second card type. For a matplotlib figure,
  `ReadClient.render_legend_png(...)` calls `POST /charts/legend.png` with the
  linked figure's request plus hidden channels and a font size; the API builds
  the same template specs as the chart, feeds them to `LegendAccumulator`
  restricted to the visible channels, and renders them with
  `MatplotlibRenderer.render_legend`. For a Bokeh figure, the dashboard parses
  the chart document, detaches its native legends, and hosts them in a
  legend-only Bokeh figure. Chart and legend panes share the Panel session
  document, so the legend's click policy mutes or hides the chart's renderers;
  each entry pairs a one-row cloned-glyph dummy (which paints the swatch) with
  the real chart renderers. Hidden channels drop legend groups by matching the
  group column against the figure's mapping. `ReadClient.legend_entries(...)`
  calls `POST /charts/legend` to discover which channels the figure actually
  produces. The linked figure keeps every series, and both paths show the same
  legend-shaped empty state when no entries remain.
- Charts and legends for every item in the selected scene are loaded on scene
  open and re-rendered after publishing a linked figure. Lazy viewport loading is
  a follow-up.

## 9. Concurrency and persistence

- Keep the existing atomic JSON writes, fsync, `.bak` copy, validation, and file
  lock.
- Add a process-wide `threading.RLock` to `StateStore` because Panel callbacks
  may run on multiple threads in one process.
- Run one uvicorn worker.
- Concurrent edits are last-write-wins for layout saves and for settings the
  draft does not touch. A publish whose overridden fields changed since the draft
  started raises a conflict and opens the overwrite/revert modal instead of
  overwriting silently.
- Backup and restore remain file-copy operations on the volume.

### Live card updates

Every mutation that changes a card on the grid is pushed to the other live
sessions instead of waiting for a reload. The transport is the Panel/Bokeh
WebSocket each session already has: `notifications.ChangeBroker` holds a weak
reference to each `DashboardShell` and its Bokeh `Document`, queues events per
session, and schedules one `Document.add_next_tick_callback` flush at a time.
There is no SSE endpoint, polling loop, Redis, or second worker.

Events are typed:

- `CardChanged(scene_id, kind, item_id, fields)` — a figure or legend was
  created (`created`), deleted (`deleted`), published (`content`), or edited
  (the changed legend field names). A figure delete also covers the linked
  legends the store cascades away.
- `LayoutChanged(scene_id, layouts)` — the complete GridStack snapshot after a
  drag or resize.
- `SceneDeleted(scene_id)` — a scene and its cards disappeared.

The broker skips the session that published the event, coalesces queued events
per item, and drops everything for a scene that was deleted in the same batch.
`Document.on_session_destroyed` unregisters a closed session. A shell created
outside a server session (`pn.state.curdoc is None`) receives events
synchronously, which keeps direct construction in tests simple.

On flush, `DashboardShell.on_remote_changes` reloads the shared state once,
prunes drafts for figures that vanished, and then:

- diffs the selected scene's card membership, appending missing cards and
  removing stale ones. This single path covers create, delete, cascaded legend
  deletion, and missed events;
- re-renders only the figure whose content event arrived, then refreshes its
  linked legends. A session with an unpublished draft keeps that draft and its
  baseline, previews the merged figure, and still opens the publish-conflict
  modal when the draft is published;
- updates a legend title without re-rendering its image, and re-renders it only
  when `figure_id` or `hidden_channels` changed;
- applies layout patches to the live `SceneGrid` by moving the Python-side
  `objects` keys and sending one `remote_layout` JavaScript patch. A patch is
  ignored mid-gesture so the local dragstop remains the last write;
- clears a selection or delete confirmation whose card disappeared;
- when the selected scene was deleted, falls back to the first remaining
  scene. A deletion elsewhere just refreshes the scene tray.

Card creation, deletion, and scene deletion change only the affected card or
tray entry; publishing and legend edits render only the affected chart. Without
a broker (direct `DashboardShell` construction) behavior is unchanged.

Because the broker lives in the process, live updates assume the documented
single uvicorn worker. Multiple workers would each have their own subscriber
table and would not see each other's events.

## 10. Security

- No `POSTGRES_*` environment variables in the dashboard container.
- No database role or schema changes.
- No write routes on the read API.
- Read tokens remain the only credential.
- The token is never logged or rendered.
- Keep the signed `HttpOnly`, `Secure`, `SameSite=Strict` cookie.
- Keep the security headers and `frame-ancestors 'none'`.
- The CSP relaxation required by Panel/Bokeh is documented in ADR-028.
- Panel resources are served locally; the verification checklist includes a
  network-log check for external requests.

## 11. Testing and verification

Automated:

- State v4 validation, round-trip, backup/restore, and the v3 (plus v1/v2)
  archive behavior.
- Scene and figure domain operations, layout bounds, minimum size, legend CRUD,
  linked-figure cascade deletion, mixed layouts, and UI selection cleanup.
- FastAPI auth, health, security headers, Panel mount, and `root_path`.
- Panel app construction and callbacks with a fake session and read client.
- Read-client `chart_png`/`render_chart_bokeh`/`render_legend_png` parameter
  forwarding, `204`, invalid PNG/Bokeh payloads, and legend channel discovery.
- API renderer normalization, grouping, PNG and Bokeh output, hidden-channel
  handling, legend models, authentication, and cache tests.
- Workspace image-pane and Bokeh-pane rendering, renderer selection, empty-data,
  failed-chart, legend creation, channel toggles, linked-figure switching, and
  legend delete tests.
- Broker coalescing, origin suppression, deferred document flushes, synchronous
  no-document delivery, and session-destroyed cleanup.
- Two-session live-update tests for figure and legend create, figure and legend
  delete (including linked-legend cascade), publish, draft preservation and
  conflict, legend title and channel edits, layout moves, scene delete, and
  non-selected-scene isolation.

Manual browser checklist:

1. Log in with a valid read token; an invalid token is rejected.
2. Create and delete scenes; a restart preserves the remaining scenes.
3. With **Figure** active, drag a ribbon to move a figure and drag its corner to
   resize; the layout survives a reload and a container restart.
4. A plain click on an empty cell creates a 1 x 1 figure. Hover to see the
   one-cell preview, then drag to paint a larger footprint and release. The
   figure appears with exactly that span. Painting stops at an existing item,
   and a drag that starts on a card moves or selects it instead. The grid keeps
   the same size and card density before and after the figure appears.
5. Choose **Legend** and paint an empty span; a legend card appears linked to the
   first figure. Change the linked figure, clear a channel, and edit the title;
   each change saves immediately and re-renders only the chosen subgroups.
6. Choose **Lock**: items no longer move, resize, or respond to selection, and
   neither painting tool is available. Choose **Figure** to edit again. Reload;
   the tool resets to Figure.
7. Click a ribbon; the item highlights and the settings drawer keeps its current
   open/closed state.
8. Set title, axis labels, and mappings; the figure uses the selected x/y fields,
   applies the labels, and draws one line per color group. Add a legend pane to
   confirm the matching groups.
9. Delete a figure; the scene updates, the selection clears, and linked legend
   panes are removed.
10. Log in with a second token; the same scenes are visible.
11. No `POSTGRES_*` variables in the dashboard container.
12. No external CDN requests; the page works under the final CSP.
13. `state.json` backup and restore work.
14. Open two browsers on the same scene. Create a figure in one; the other adds
    exactly that card without reloading. Publish a change in one; the other
    updates that figure and its linked legends only.
15. In one browser delete a figure, a legend, and the selected scene; the other
    removes the matching cards, clears a selection that pointed at them, and
    falls back to the first remaining scene for a deleted scene.
16. In one browser drag a card; the other moves it without re-rendering its
    chart. Change a legend title and then a legend channel in one browser; the
    other updates the title without re-rendering and re-renders only on the
    channel change. Hold a local drag in the other browser while a remote move
    arrives; releasing the drag leaves the last local position.

The `node --check` step is removed because there is no dashboard JavaScript
asset.

## 12. Implementation slices and acceptance criteria

1. **Docs:** ADR-028, this design doc, roadmap phase, and stack references.
2. **Mount Panel:** upgrade to Panel >= 1.5, mount a placeholder app in FastAPI,
   remove Jinja/HTMX/vendor assets, verify `root_path`, cookie access, CSP, and
   local resources.
3. **State v4 and domain:** schema, validation, v3 (plus v1/v2) archive,
   scene/figure CRUD, layout, tests.
4. **Scene shell:** left ribbon rail with full-height vertical scenes and settings
   tabs whose bodies open to the right and push the next drawer, scene
   create/delete.
5. **Grid canvas:** `SceneGrid`, ribbon drag/click, selection, layout
   persistence, the bottom-right tool SpeedDial, and canvas painting for figures
   and legends.
6. **Figure settings and charts:** title/axis labels/mappings/delete, the
   session-local draft and publish/conflict flow, template rendering with
   `ReadClient.render_chart_png(...)` and the legacy `chart_png(...)` fallback,
   linked legend panes with channel toggles, loading and error states.
7. **Hardening:** cookie validation, CSP, in-process lock, restart/restore
   coverage.
8. **Docs closeout:** rewrite `dashboard.md`, update `dashboard/README.md`, and
   record verification results.

Acceptance criteria:

- The MVP interactions in section 1 work in a browser.
- Scenes are shared between two read tokens.
- Layouts survive reload and container restart.
- A figure cannot be published with a blank title or an unsupported mapping.
- The dashboard container still has no database credentials.
- No database schema, role, or read-API write route is added.
- `state.json` v4 loads and validates; a v3 (or v1/v2) file is archived, not
  published.
- The old Jinja/HTMX/Plotly assets and dependencies are removed.
- Python tests, ruff, and mypy pass.

## 13. Risks and open items

- **Panel FastAPI integration:** Panel 1.4.4 lacks `panel.io.fastapi`; the mount
  spike must prove Panel >= 1.5 works with FastAPI, the Caddy `root_path`, and
  the websocket path.
- **Cookie visibility:** `pn.state.cookies` must expose the existing signed
  cookie inside the mounted app. If it does not, authentication needs a small
  redesign before proceeding.
- **GridStack customization:** ribbon-only dragging, the tool dial, and canvas
  painting for figures and legends need a `ReactiveHTML` subclass and
  JavaScript-to-Python bridges. This is the most custom UI work. Painting is pointer-based, so the
  manual browser checklist covers it; headless tests assert the script contents
  and the Python side of the bridge.
- **CSP:** resolved. The GridStack `ReactiveHTML` layout and the ESM shim require
  `'unsafe-eval'` and `blob:` in `script-src`; the strict policy is kept on the
  non-Panel routes. See ADR-028 for the sign-off and compensating controls.
- **Self-hosted resources:** Panel must not fall back to a CDN.
- **Concurrency:** last-write-wins is acceptable for the MVP but should be
  revisited if multiple analysts edit the same scene frequently.
