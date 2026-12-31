# Dashboard

The dashboard is a separate service that reads the existing read-only API. It
adds no database tables, no database role, and no write routes to the API. The
UI is a HoloViz Panel application mounted inside the FastAPI process
([ADR-028](decisions.md#adr-028-use-holoviz-panel-for-the-dashboard-frontend));
the interaction and state design is in
[dashboard-panel-design.md](dashboard-panel-design.md).

> **Phase 10 (partial):** The grouped logger points API described here remains the
> current chart data path, now rendered server-side as a PNG. Figures name a geofig
> template, and its mapping fields come from the API's template catalog; when that
> metadata is unavailable, the v4 `timeseries` settings are kept as a fallback. The read
> client also has a `result_points()` method over `observation.v_result`, but charts
> still read legacy `/points` buckets. Source-aware chart wiring and browser
> verification are pending. See
> [roadmap.md](roadmap.md#phase-10--unified-results-schema).

Production URL: `https://<INGEST_HOSTNAME>:8443/dashboard/`.

## 1. Topology

```text
Browser
  |  HTTPS :8443/dashboard/*
  v
Caddy (existing TLS front door)
  |  reverse_proxy dashboard:8080 (prefix stripped)
  v
dashboard service (one uvicorn worker)
  |-- FastAPI: login, logout, health, security headers
  |-- Panel app mounted at /
  |
  | httpx + service read token    | JSON state
  v                               v
read-api:8080                 /var/lib/transducer-dashboard/state.json
(read role, existing)         (dashboard_state volume)
```

Panel assets and its runtime JavaScript are served locally by the dashboard
process. There is no client chart library, Node build, or external CDN request. The
dashboard container has no
`POSTGRES_*` environment variables; read API requests use the dashboard's
server-side service token, never a browser-stored credential.

## 2. Authentication

Dashboard users sign in with local email/password accounts stored in
`dashboard_auth.user_account` (Argon2id password hashes; initial owner
bootstrapped from `DASHBOARD_OWNER_EMAIL` / `DASHBOARD_OWNER_PASSWORD*`, or
created via `DASHBOARD_BOOTSTRAP_OWNER=true`).

1. `GET /dashboard/login` renders the sign-in form with a CSRF token in a
   `transducer_dashboard_csrf` cookie and a hidden `csrf_token` field.
2. `POST /dashboard/login` verifies the CSRF token, applies per-IP/email login
   rate limiting, and authenticates against the DB user store.
3. On success, the service stores `{uid, email, role, sv}` in a signed
   session cookie and redirects to the Panel application. The CSRF cookie is
   rotated on login.
4. FastAPI login-protected routes and the mounted Panel app both resolve the
   session through `SessionCodec.validated_session_from_cookies`
   (`dashboard/transducer_dashboard/auth.py`), which decodes the cookie and
   revalidates the user record in the DB. Deactivating a user, changing their
   role to an invalid value, or bumping `session_version` invalidates existing
   sessions. Panel actions that can mutate dashboard state or users also
   revalidate the session before acting; an invalidated session replaces the
   view with a sign-in prompt and drops its live-update subscription.
5. `POST /dashboard/logout` requires a matching CSRF field/cookie token; on
   mismatch it redirects to login without clearing the session cookie. On a
   valid token it clears the session and CSRF cookies (root-path scoped).
   Login and logout forms use shared route/CSRF constants with relative
   actions so they stay under `/dashboard/` behind Caddy.
6. Long-lived Panel websocket sessions revalidate on a bounded interval
   (`DASHBOARD_LIVE_SESSION_REVALIDATE_SECONDS`, default 30s, max 300s) through
   `LiveSessionValidator`: a document periodic callback and `ChangeBroker`
   deliveries reuse a cached DB validation within that interval, while
   sensitive actions always revalidate immediately. On revocation
   (deactivation, invalid role, or `session_version` bump), the shell
   unsubscribes from the broker, clears session-local drafts/pending state,
   replaces its view with a sign-in prompt, and the sign-in page clears the
   stale session cookie. In-process broker delivery is fail-closed if
   revalidation errors.

Cookie properties:

- Session cookie: `HttpOnly`, `Secure` (configurable for local HTTP only),
  `SameSite=lax`; CSRF cookie is readable by the page (`HttpOnly=false`),
  `SameSite=lax`.
- Signed with `DASHBOARD_SECRET_KEY`; changing the key invalidates all sessions.
- Lifetime from `DASHBOARD_SESSION_MAX_AGE` (default 8 hours).
- Path is the app root (`/dashboard` in production).
- Passwords, session tokens, and CSRF values are never logged or returned by
  the read/admin API responses.

The service sends `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`,
`Referrer-Policy: same-origin`, and a self-only Content-Security-Policy. There are
two policies. The Panel document at `/` and its `/static/` assets need
`'unsafe-eval'` and `blob:`:

```text
default-src 'self'; script-src 'self' 'unsafe-inline' 'unsafe-eval' blob:;
style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self' data:;
connect-src 'self' ws: wss:; worker-src 'self' blob:; frame-ancestors 'none';
base-uri 'self'; form-action 'self'; object-src 'none'
```

`/login`, `/logout`, `/health`, and any route added later keep the strict policy,
which omits `'unsafe-eval'` and `blob:` from `script-src`. The relaxed policy is
selected by route path (`/` and `/static/`), with `root_path` stripped first because
uvicorn prepends `--root-path` to `scope["path"]`:

```text
default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline';
img-src 'self' data:; font-src 'self' data:; connect-src 'self' ws: wss:;
worker-src 'self' blob:; frame-ancestors 'none'; base-uri 'self'; form-action 'self';
object-src 'none'
```

The relaxation is required by the UI itself, not by configuration: Panel's
`GridStack` layout is a `ReactiveHTML` component whose scripts Panel compiles with
`new Function`, and the bundled `es-module-shims` loads the Panel runtime's ES
modules from `blob:` URLs. ADR-028 records the sign-off and the compensating
controls.

With devtools open the console still reports blocked requests for
`cdn.jsdelivr.net/*.map`. Those are source-map fetches triggered by
`//# sourceMappingURL=` comments inside the locally served `gridstack-all.js` and
`es-module-shims.min.js`; no code is loaded from the CDN and rendering is
unaffected. Do not add `cdn.jsdelivr.net` to `connect-src`.

## 3. State

State is one JSON file on the `dashboard_state` volume. It is deliberately not
in PostgreSQL.

> **Planned (tickets 015-019):** Datasets will evolve from UI-only subset definitions into
> DB-backed demand declarations that drive external API pull planning/materialization.
> Planned dataset fields include target API endpoint/capability, refresh frequency (1-hour
> increments), aggregation method, coverage window (days + end mode/date), aggregation frame
> (bucket size/unit), and downstream filter definitions evaluated against canonical DB schema.
> Dataset filtering remains downstream of main DB/cache materialization; scheduler pulls are
> planned from dataset demand declarations only.

## 3.1 API Endpoints page (owner-only)

Owners get an **API Endpoints** page (dashboard nav) for datasource endpoint
configuration and safe operational status. It is server-side only: the browser
never calls the admin API and never receives admin/read tokens or secret
values.

- Backed by datasource admin API (`/admin/v1/datasources*`, `/admin/v1/credentials*`)
  via `AdminClient` using `DASHBOARD_ADMIN_API_URL` + `DASHBOARD_ADMIN_API_TOKEN`.
  The browser never calls the admin API directly.
- The page has two views:
  - **Templates**: reusable endpoint/transform definitions (api/protocol/
    connector/request/response/provenance/capabilities/transform/metadata/tags/
    `credential_schema`). Templates are validated as definitions, can be cloned,
    and carry no runtime status or secret values. Search and `key=value` tag
    filters apply to the template list.
  - **Instances**: a compact list of configured instances. Each row opens the
    instance modal; adding or editing still stores only `template_id`,
    `instance_bindings`, and scoped `instance_overrides` — template JSON is
    never copied. Existing/migrated instance-style configs are shown with
    `template_id=null` and remain editable.
- The Templates view uses a compact row-based table and a modal editor (Add template / click name). It has structured fields for name/id/enabled/api name/owner/
  description/tags/protocol/connector/auth/capabilities/transform/metadata plus
  an **Advanced JSON** escape hatch. Unknown config keys are preserved when
  editing templates; the instance modal preserves unknown keys on edit. Template
  auth definitions strip runtime refs; only `credential_schema` field
  names/metadata are stored on templates.
- Credential binding is write-only: the instance modal renders each
  `credential_schema.required_fields` entry as a direct value input (masked for
  password/token/key/secret-like fields). On save, one credential per field is
  created or rotated through the admin API and only `cred:<id>:<field>` refs are
  stored in the instance. Entered values are never displayed or returned. On
  edit, a blank field keeps its current binding; on create all required values
  are mandatory. Missing fields and duplicate names fail validation with
  redacted errors.
- Status/actions: templates validate with definition-only checks. Instance rows
  show only the latest connection attempt from the admin status summary
  (`last_test_at` / `last_test_ok`) as healthy, failed, or not checked; they do
  not query recent runs or expose per-row action buttons. Errors are shown as
  escaped, redacted summaries.
- Dataset-demand pull scheduling controls remain on the Datasets page (ticket 019);
  this page manages endpoint templates, instances, credentials, and status.

#### Adding and editing instances (Instances section)

The **Instances** section is deliberately minimal: a searchable template
dropdown, an **Add instance** button, and a header plus column-aligned rows
for the configured instances (mirroring the Datasets page list rows, with fixed
column widths, muted secondary text, row dividers, and stretch-width layout).
The **Configured instances** pane is always expanded and has no collapse/expand
control. The dropdown lists all available templates (including
disabled ones; a disabled template only blocks instance resolution) and shows
its suggestions on focus with substring matching. Both the displayed label and the underlying
template id can be used by Add. Instance filters, template cards, the advanced
JSON editor, credential listing, one-time test secrets, and per-row action
buttons are no longer shown here.

Select a template (including the seeded `MACE WebComm` / `tpl-mace-webcomm` and
`SolSat 5 / ROM RDIws` / `tpl-solsat-rdiws` templates) and click **Add instance**
to open the `pn.Modal` form rendered from the template's
`metadata.instance_form` (ticket 025). No instance is persisted until the modal
save succeeds; the new row appears after save. Clicking an instance name in the
table opens the same modal prefilled from that instance, preserving unknown keys
and scoped overrides; the other columns are read-only. Standalone/migrated rows
without a template id are edited via a derived form and keep `template_id=null`.

The table columns are `Name`, `Template`, `Connection`, `Last attempted`,
`Missing bindings`, and `Refs`. Each row shows the clickable instance name,
resolved template name (or template id / "standalone"), connection check status
(`healthy`, `failed`, or `not checked` from `last_test_ok`), the last attempted
connection time (`last_test_at`, else "never"), redacted missing required
credential binding field names (or "—" when none are missing), and a read-only
`Refs` count: the number of current datasets whose selected sources include that
instance's config id (from dashboard state, ignoring stale/unknown source ids).
When no instances are configured, the header remains with an empty-state message.
Detailed run history is not queried per row.

The modal shows only a unique instance **name**, optional tags, scoped
`instance_overrides` targets (such as MACE `endpoint.provenance.location_code`
and SolSat `endpoint.request.args.UnitIdent`), and direct write-only value
inputs for the required credential fields. There is no Instance ID field, no
Enabled checkbox, no existing-credential picker, and no optional payload form.
A **Test connection** button checks the current modal values before save:
new instances test the unsaved config with one-time credential values, and
existing instances reuse stored credential bindings (or one-time overrides when
a secret field is edited) without persisting test-only secrets. Results are
shown as a short redacted success/failure summary and the modal stays open.
Save and test buttons show a pending label (`Saving...` / `Testing...`) and are
disabled while running to prevent duplicate submission. Entered credential
inputs are marked required, and on edit the helper explains that leaving a
credential blank keeps its existing binding.
The ID is generated from the name as a slug plus a short random suffix; all
instances are saved as enabled. The Add/Edit instance modal (and the figure
conflict modal) fits inside the browser viewport (`max-height: calc(100vh - 2rem)`
and `max-width: calc(100vw - 2rem)` on `.dialog-content`, `border-box` sizing) and
scrolls internally when its form or Test connection / Save banners grow taller
than the screen. Form inputs stretch to the modal width and the
`Cancel` / `Test connection` / `Save instance` action row wraps on narrow screens,
so every action stays reachable by scrolling inside the dialog without browser
zoom. `Esc` and backdrop click close the dialog without scrolling; `Cancel` also
closes it after scrolling and resets modal state as before.

On save, each entered credential value becomes a separate write-only credential
(`cred-<instance-id>-<field>`, kind from the template credential schema) and the
instance stores only its `cred:<credential-id>:<field>` ref. Blank credential
inputs on edit keep the current ref; on create all required inputs are checked.
Names are required and unique among instances (case-insensitive). Required
fields, uniqueness, and admin validation produce redacted errors that list
field labels only. Saving stores only bindings/overrides/name/tags/enabled plus
the template reference — no template JSON is copied. If instance creation fails
after credentials were written, those new credentials are deleted. There is no
frequency/cadence control: update frequency is Dataset Demand policy on the
Datasets page.

```json
{
  "version": 6,
  "scenes": [
    {
      "id": "6b1e0c...",
      "name": "Water levels",
      "figures": [
        {
          "id": "5f0c8e...",
          "title": "GC-1980 water level",
          "x_label": "Time",
          "y_label": "Level (m)",
          "template": "timeseries",
          "aggregation": "mean",
          "mappings": {"x": "ts", "y": "value", "color": "identification"},
          "chart_settings": {
            "title": "",
            "grid": true,
            "aspect": "auto",
            "xscale": "linear",
            "yscale": "linear"
          },
          "template_settings": {},
          "start_date": "2026-08-01",
          "end_date": "2026-08-13",
           "layout": {"x": 0, "y": 0, "w": 3, "h": 2},
          "created_at": "2026-11-11T13:00:00Z",
          "updated_at": "2026-11-11T13:00:00Z"
        }
      ],
      "created_at": "2026-11-11T13:00:00Z",
      "updated_at": "2026-11-11T13:00:00Z"
    }
  ],
  "ui": {
    "analyst-1": {
      "selected_scene_id": "6b1e0c...",
      "selected_figure_id": "5f0c8e...",
      "scenes_tray_collapsed": false,
      "page": "dashboards",
      "selected_dataset_id": null
    }
  },
  "datasets": [
    {
      "id": "a1b2c3...",
      "name": "GC-1980 January",
      "operations": [
        {
          "id": "op-1...",
          "type": "date_range",
          "field": "ts",
          "start": "2026-01-01T00:00:00",
          "end": "2026-01-31T00:00:00"
        },
        {
          "id": "op-2...",
          "type": "column_filter",
          "field": "serial_number",
          "include": ["GC-1980"],
          "exclude": []
        }
      ],
      "created_at": "2026-11-11T13:00:00Z",
      "updated_at": "2026-11-11T13:00:00Z"
    }
  ]
}
```

Rules:

- Scenes are shared between every valid read token; there are no personal
  scenes and no editor allowlist in the MVP.
- A figure's optional `template` names its chart recipe (default `timeseries`).
  `mappings` bind that template's declared fields to whitelisted grouped-points
  columns; keys are short strings and values are column names or `null`. The read
  API validates each template's required fields and column types, so the dashboard
  does not hard-code a per-template schema. `x_label` and `y_label` label the axes.
- `aggregation` is figure-level: `mean` (default), `min`, `max`, `count`, or `sum`
  reduces the values in each bucket into the `value` field returned by the API.
  Older figures that stored `aggregation` inside `mappings` are normalized on load
  without rewriting the state file.
- `chart_settings` holds generic presentation shared by every template:
  `title` (blank means use the card title), `grid`, `aspect` (`auto`, `4:3`,
  `3:2`, `16:9`, `1:1`, or `2:1`), and `xscale`/`yscale` (`linear` or `log`).
  The optional key is normalized to its defaults on load, so v4 documents written
  before it existed stay valid. `x_label` and `y_label` remain figure-level for
  backwards compatibility.
- `template_settings` stores template-specific values as
  `{template_key: {field_key: value}}`. Grouping by template lets a value survive
  a switch away and back. Only fields declared in the template description are
  stored or sent to the renderer; the key is optional and normalizes to `{}`.
- There are no per-figure location or analyte settings. `start_date` and `end_date`
  are optional canonical `YYYY-MM-DD` values, set together or both null. New
  figures default to the trailing 30 days ending today in `SITE_TIMEZONE`; a
  figure with dates uses that fixed range, and a figure without them (including
  figures created before the default) uses the global window from
  `DASHBOARD_DEFAULT_WINDOW_DAYS`. These keys remain optional so older figures stay
  valid across additive state migrations.
- The selected scene, selected figure, scenes drawer collapse state, selected page,
  and selected dataset are stored per token label under `ui`. The settings drawer
  (Figure settings or Legend settings) defaults to closed on page open/reload; its
  collapse state and unpublished figure drafts are session-only and are not persisted.
- `datasets` are shared between every valid read token. Each dataset stores `id`,
  `name`, `operations`, `sources`, `sync`, `created_at`, and `updated_at`. A dataset
  is a saved definition over the read API's readings, not a copied row set. `sync`
  holds `enabled`, `refresh_interval_hours`, `aggregation_method`, `window_days`,
  `window_end_mode` (`today` or `fixed_date`), `window_end_date` (canonical
  `YYYY-MM-DD` or null), and `frame` (`size`/`unit`). Fixed-date mode requires a
  date; today mode stores a null end date. The coverage **window** is the N-day
  data range the scheduler plans to pull; `frame` is the aggregation bucket size
  inside that range and is metadata/plumbing only in this slice (no frame-based
  materialization is computed). Defaults preserve current behavior: 1 day, `today`,
  and a 1-hour frame. In `today` mode the window end is the UTC hour floor and
  advances with time; in `fixed_date` mode the window is exact and deterministic
  (`[selected day 00:00 UTC - (N-1) days, next day 00:00 UTC)`). Refresh cadence
  remains a separate due-check policy. Operations are ANDed in list order:
  - `column_filter` stores `field`, `include`, and `exclude` lists; a row matches
    when its value is in `include` (when non-empty) and not in `exclude`.
  - `date_range` stores `field`, `start`, and `end` ISO timestamps; a row matches
    when its timestamp is inside the inclusive range.
  - `value_range` stores `field`, `min`, and `max`; a row matches when its numeric
    value is inside the inclusive range.
- Figure and scene IDs are UUIDs because there is no database identity column.
  Dataset IDs are UUIDs for the same reason.

A version 4/5/6 state document is migrated additively to version 7 on first load
(scenes preserved; datasets gain window/frame sync fields and drop legacy
`aggregation_window`). Version 1/2/3 documents are archived as `state.v1.json` /
`state.v2.json` / `state.v3.json` and replaced with a fresh empty version 7
document. No settings from any archive are imported into the shared scenes; they
can only be recreated by hand.

Write safety:

- A process-wide `threading.RLock` plus `filelock` around every read-modify-write.
- Write to a temporary file, `fsync`, copy the current file to `state.json.bak`,
  then `os.replace` the temporary file into place.
- Validate the document on load and before every write. A corrupt file stops the
  service with a clear error instead of silently discarding state.
- One uvicorn worker. A publish writes only the settings the user changed. If
  another session changed one of those settings after the draft started, the
  publish is rejected with a conflict modal instead of silently overwriting it;
  changes to settings the draft does not touch are merged.
- Directory mode `0700`, file mode `0600`.

## 4. UI

Non-canvas pages (Datasets, API Endpoints/Instances, Users) share presentation
tokens and helpers from `dashboard/transducer_dashboard/ui_tokens.py`: consistent
spacing, typography, borders/radius, neutral and semantic status colors, page
headers with short purpose text, text-labeled status pills (for example
`Healthy`, `Failed`, `Not checked`), table header/row styling, empty states,
inline info/error banners, field labels/help text, and primary/secondary/quiet
button hierarchy. Status is never conveyed by color alone; destructive actions
remain confirm-gated. The scene canvas interaction model is unchanged.

A single header banner spans the full width of the viewport in three regions:
a page selector on the left (`Dashboards` / `Datasets`, plus `API Endpoints` and
`Users` for owners), the selected scene name
and its figure count (`Demo · 2 figures`, or `No scene selected`) in the center,
and `Signed in as <user>` with Sign out on the right. It is fixed to the top of
the screen at a constant height: it does not widen with the grid and does not move
when the canvas scrolls. The canvas below the banner is just the grid; the scene
title and count are not repeated there.

The page selector replaces the former brand text and switches between the
Dashboards workspace and the Datasets browser. The selected page is persisted
per token label in `ui[<label>].page` (default `dashboards`), so a reload returns
to the last page. Switching pages swaps the visible view immediately; the page
is persisted only after a successful swap, and a render failure rolls the
selector, visible canvas, and persisted page back with an error notice. The
Datasets list and detail renders use only local state and the pure compiled
operation summary — they never call `/readings` — so switching to or refreshing
Datasets does not block the server event loop. The Datasets page hides the scene
name in the header center because it does not operate on a scene.

Left rail (two independent full-height ribbon drawers):

The rail is a row of vertical tabs docked to the left edge of the page. Scenes
is the leftmost tab and figure settings is immediately to its right. Each title
reads bottom-to-top, and its arrow points right when the drawer is closed and
left when it is open, rotating a full 180 degrees (animated) on toggle. Opening a
drawer reveals a 340 px body to the right; the
tab and the body both span the full height of the viewport below the header, and
the body scrolls when its content is taller than the screen. Drawers stay in
flow left-to-right, so opening scenes pushes the settings drawer and the canvas
to the right, and opening settings pushes the canvas. Both drawers can be open
at once.

Scenes drawer:

- Lists every shared scene; the selected scene is highlighted.
- `+ New scene` creates and selects a scene.
- `Delete scene` takes two clicks (delete, then confirm) and removes its
  figures.
- Its collapse state persists per token label and defaults to open on a clean
  profile (`scenes_tray_collapsed: false`).

Figure settings drawer (four sections, in this order):

- **Figure settings**: `Title`, `Template` from the API catalog, `Aggregation
  method` (`mean` default, `min`, `max`, `count`, or `sum`) applied to the
  bucketed values, and `Start date` and `End date`. New figures start with the
  trailing 30 days ending today in `SITE_TIMEZONE`. Set both dates to choose a
  fixed range, or clear both for the global `DASHBOARD_DEFAULT_WINDOW_DAYS`
  window. The span cannot exceed `DASHBOARD_MAX_RANGE_DAYS`.
- **Chart settings**: presentation shared by every template: an in-figure `Chart
  title` (blank falls back to the card title), `X-label`, `Y-label`, `Show grid`,
  `Aspect ratio` (`auto`, `4:3`, `3:2`, `16:9`, `1:1`, or `2:1`), x/y axis
  scale (`linear` or `log`), and a `Renderer` target. `Matplotlib (PNG)` is the
  default and keeps the existing image path; `Bokeh (interactive)` embeds a live
  Bokeh document in the card with pan, zoom, and hover tools. Changing the
  renderer previews the figure immediately, re-renders its linked legend panes,
  and is published like any other chart setting. `auto` aspect keeps the card's
  existing image shape; a preset sets the rendered image shape and the card
  scales it to fit. Linear is the default and is not forwarded to the renderer,
  so polar templates (`pie`, `radar`) render normally; choosing a log scale for
  one reports an unsupported-setting error.
- **Template settings**: one control per field declared in the selected
  template's geofig `settings.fields`. Values are stored per template, so
  switching templates and back preserves them. The shipped geofig 0.9.0
  catalog declares no fields for any template, so this section currently shows
  an empty-state message instead of inventing controls.
- **Mappings**: one selector per field declared by the selected template. Choices
  are columns the API says the field accepts, plus a blank **Template default**
  for optional fields; literal constants are not offered. Changing templates keeps
  mapping values that the new template still accepts. Without API metadata, the
  drawer falls back to the v4 `timeseries` fields (`X-data` `ts`/`ts_utc`,
  `Y-data` `value`, and categorical `Color`). The former fixed `X-data`, `Y-data`,
  and `Color` attributes are replaced by these dynamic widgets.
- Edits are held in a session-local draft. The form and that figure's chart show
  the draft immediately, and the figure card gets a yellow border (orange while
  selected) to mark it unpublished. The button reads `Publish` and is enabled
  while changes exist; it reads `Published` and is disabled when the figure
  matches the shared state. Reloading the page discards drafts.
- `Publish` writes only the changed settings and rejects a blank title, an
  unsupported mapping, chart, or template setting, or an incomplete/overlong
  date range. If another session changed the same settings after the draft
  started, a modal offers **Overwrite** or **Revert to server state**;
  closing it keeps the draft.
- `Delete figure` takes two clicks (delete, then confirm). Deleting a figure also
  deletes every legend pane linked to it.
- It defaults to closed on page open/reload. Its collapse state is per browser
  session and never written to persisted `ui` state (`settings_collapsed` is not
  stored). An explicit open or close in-session survives drawer content updates
  and selecting or creating figures and scenes; only the drawer tab toggles it,
  and a full reload returns it to closed.

Legend settings drawer (shown when a legend pane is selected):

- **Legend settings**: `Title`, a `Linked figure` selector, and one checkbox per
  legend channel the linked figure actually produces (`Color`, `Marker`, and
  `Style` when present). Checking a channel shows its legend subgroup; clearing
  it hides only that subgroup. Switching the linked figure re-reads its
  supported channels.
- Every change (title, linked figure, or channel) saves immediately; legend panes
  have no draft or Publish step. `Delete legend` takes two clicks.
- It shares the settings drawer's closed-by-default, session-only collapse
  behavior: closed on page open/reload, explicit toggles preserved across
  rebuilds within the session, and no settings-collapse key persisted.

Scene canvas (right of the drawers):

- A fixed 12-column, 6-row grid with 110 x 110 px cells (1320 x 660 px); the
  smallest figure is a single cell. The grid does not scale with the browser: a
  narrower window scrolls the canvas horizontally instead of shrinking cards,
  and creating figures never changes its size or card density.
- The canvas is light gray with 1 px grid lines on the cell boundaries, so
  empty cells read as a working grid behind the white figure cards.
- A native Panel `pn.ui.SpeedDial` fixed to the bottom-right overlays the
  canvas: **Lock**, **Figure**, and **Legend** actions stack above the main FAB
  (`direction="up"`, `persistent_tooltips=True`, accessible names on the FAB and
  each action). In **Figure** and **Legend** modes the FAB is `primary` and
  opens on hover or click; in **Lock** mode it turns `warning` and opens only
  on click (hover and focus are suppressed by a shadow-root capture guard).
  The dial closes natively on mouse-leave, `Escape`, or a click on the FAB;
  selecting an action in hover mode leaves the menu open until the pointer
  leaves. The active tool is session-local: it is not saved and starts on
  **Figure** after a reload. The dial stays visible but is disabled while no
  scene is selected.
- **Figure** is the editing tool: figures move and resize, and painting an empty
  rectangle creates a figure. Hovering an empty cell shows a one-cell preview;
  click to create a single-cell figure, or drag to grow the highlight toward the
  cursor. The span stops at the first occupied cell. Releasing creates a figure
  with exactly that span and selects it. A drag that starts on a figure moves or
  selects it instead.
- **Legend** uses the same painting gestures to create a legend pane. A new pane
  links to the first figure in the scene; its settings drawer can link it to
  another figure and choose which of that figure's legend channels appear.
  Legend panes reuse the same geofig legend generation as the chart, so clearing
  a channel removes only those legend entries while the linked figure keeps
  every series.
- After release, the painted cells immediately show a card-shaped “Creating
  figure…” or “Creating legend…” placeholder while the backend persists the
  item. It is replaced by the real card as soon as the item arrives, without
  rebuilding the rest of the shell.
- **Lock** disables moving, resizing, painting, selection, and both draw tools.
- Each figure and legend pane has a title ribbon and a rendered chart, image, or
  interactive Bokeh figure. Click the ribbon to select and highlight it; drag
  the ribbon to move it; drag the lower-right corner to resize. Resizing snaps
  to whole cells as you drag, so the chart reflows to the cell grid rather than
  to the exact pointer position. Layouts persist immediately and survive reloads
  and restarts. Items stay inside the fixed canvas; when it fills up, creating
  another item reports that the scene has no room instead of growing the grid.

Charts:

- Server-rendered charts for every figure in the selected scene, loaded when the
  scene opens. Cards show a loading placeholder while the requests run. The
  default target is a matplotlib PNG; `Bokeh (interactive)` embeds a rehydrated
  Bokeh document with pan, zoom, and hover. The dashboard constructs no chart data
  in the browser and has no direct geofig import.
- On startup `ReadClient.chart_templates()` fetches `GET /charts/templates`, a
  data-free catalog of supported templates, their mapping fields, and the columns
  available from grouped `/points` rows. Parsing failures leave the built-in v4
  catalog in place. The dashboard has no direct geofig import.
- With catalog metadata, `ReadClient.render_chart_png(...)` calls
  `POST /charts/render.png` with the window, `DASHBOARD_MAX_POINTS`, timezone,
  aggregation, and a JSON body of `template`, `mapping`, `settings`,
  `template_settings`, and `renderer`. `settings` carries the generic
  title/labels/grid/aspect/scale values; `template_settings` is the selected
  template's flat field map. The API validates both against that template's
  description, renders it over the same `/points` buckets, and returns
  `image/png`. With the Bokeh target, `ReadClient.render_chart_bokeh(...)` calls
  `POST /charts/render.bokeh` with the same body and returns a
  `bokeh.embed.json_item` document instead.
- Without metadata (or on an older client), `ReadClient.chart_png(...)` calls
  `GET /charts/timeseries.png` with the figure's color mapping as `group_by` and
  forwards `x`, `y` (`value`), `aggregation`, `x_label`/`y_label`, and the same
  window. That legacy endpoint keeps the fixed `timeseries` template.
- A stored `YYYY-MM-DD` range becomes `YYYY-MM-DDT00:00:00` through
  `YYYY-MM-DDT23:59:59.999999`; the fallback window uses `SITE_TIMEZONE`.
  Identical render requests are cached in the API for 60 seconds.
- A color grouping draws one colored line per distinct group value (values
  `a`/`b`/`c` produce three lines). The figure card never draws a legend: the
  dashboard detaches a Bokeh figure's native legends before embedding it, and
  matplotlib images have no legend. Add a **Legend** pane to show the linked
  figure's groups. The mapped x and y labels are applied to the figure's axes.
  Matplotlib images have no client-side hover tooltips; Bokeh figures keep the
  renderer's tools and hover behavior.
- A matplotlib figure's legend pane renders through
  `ReadClient.render_legend_png(...)`, which calls `POST /charts/legend.png` with
  the linked figure's window, template, mapping, settings, hidden channels, and
  font size. A Bokeh figure's legend pane is built from the chart document: the
  dashboard hosts the detached native legend in a legend-only Bokeh figure in
  the same Panel session document, so the legend's click policy mutes or hides
  the chart's renderers. Hidden channels drop the legend groups whose column is
  named by the figure's mapping; no legend PNG request is made for Bokeh
  figures. `ReadClient.legend_entries(...)` calls `POST /charts/legend` to learn
  which channels that figure actually produces, so the drawer only offers
  relevant checkboxes. A pane with every channel hidden, or with no data,
  renders a legend-shaped empty state.
- `204 No Content` says no data is available; the dashboard draws a chart-shaped
  empty figure with the title, labels, and requested range. A read API failure
  shows an inline error without breaking the rest of the scene.

### Chart data sources (Phase 10 opt-in)

The dashboard has an explicit chart data-source adapter with **legacy logger charts as
the default**. `DASHBOARD_CHART_DATA_SOURCE=observation_results` enables opt-in
observation-result figures without changing existing figures:

- When enabled, the figure settings drawer shows a `Chart data source` selector
  (`Legacy logger charts` / `Observation results`). Selecting `Observation results`
  switches that figure's mapping options to observation columns (`ts`, `value`,
  `parameter`, `location`, `source_type`, `method`, `fraction_type`,
  `detection_flag`, `quality_flag`, `serial`, `channel`, `unit`) and exposes an
  `Observation-result filters` section for those fields plus `location_id`.
- Observation-result queries go through `ReadClient.result_points()` against
  `GET /api/results/points` using the same normalized window, points, aggregation,
  group-by (`Color` mapping), and whitelisted filters. Unsupported legacy fields
  are dropped with an inline note rather than sent to the API.
- `Include nondetects (plot at reporting limit)` maps to `include_nondetects=true`.
  When off, only numeric measurements are plotted; when on, the API uses
  `plot_value` for nondetect rows and the chart title states that nondetects are
  plotted at the reporting limit.
- Observation-result charts render client-side as a Bokeh figure so linked legend
  cards keep working. With the feature flag off (default), a figure saved with
  `observation_results` falls back to the legacy chart path and states why.

**Migration status / remaining backend contract work:** the read API's
`/charts/timeseries.png`, `/charts/render.png`, `/charts/render.bokeh`, and
`/charts/legend` endpoints still render from legacy grouped points over
`transducer.v_reading_utc`. Server-side chart/render parity for
`observation.v_result`, VM verification, and production cutover are still required
before switching the default data source or removing the legacy `/points` path.

### Datasets page

The Datasets page replaces the scene grid with a single list of dataset rows. It
uses the same header and page selector; the header center shows no scene name.
The selected page and selected dataset are persisted per token label
(`ui[<label>].page`, `ui[<label>].selected_dataset_id`).

- Each row shows the dataset name as a link, its operation count, its reference
  count, a `Delete` control, and a `Download` control. Rows are ordered by the
  shared `datasets` list order.
- The `Add dataset` header control and `Create dataset` form control both use the
  same creation form. The form captures the name (blank means a generated name)
  and prefilled sync settings: window length, window end mode, end date (enabled
  and required only for fixed-date mode), refresh hours, aggregation method,
  frame size, and frame unit. Creation persists those settings, selects the new
  dataset, opens its detail page, and triggers the inferred-demand sync with the
  same sync payload. Invalid combinations (for example, fixed-date mode with no
  date) are rejected inline with a non-secret error.
- Clicking a dataset name opens its detail page (see below). The list is hidden
  while a dataset is open, and a back control returns to the list.
- `Delete` takes two clicks (delete, then `Confirm`), matching scene and figure
  deletion. Deleting a dataset does not delete any reading rows.
- Reference count is always `0` for now: no figure-to-dataset binding exists in
  this phase. The count is shown for the eventual binding feature.

Dataset detail page (ordered sections):

1. **Sources** (top): a `MultiChoice` list of API endpoint instances (server-side
   admin API options, labeled `name (config_id)`, value = instance config ID).
   Empty selection is valid and means no scheduled pulls for this dataset.
2. **Sync Settings**: universal settings applied to all selected sources for the
   dataset: window length (days), window end (`Today (sliding)` or `Fixed date`),
   end date (active/required only for fixed-date mode), refresh interval (hours,
   1-hour increments), aggregation method, frame size, and frame unit. Edits save
   immediately and trigger the inferred-demand sync with the full sync payload;
   switching to fixed-date mode stays local until a date is selected. Re-selecting
   settings that match the saved sync configuration is a no-op (no write, demand
   sync, re-render, or notice), and opening a dataset detail never changes its
   sync settings.
3. **Filters** (bottom): existing dataset operations (`column_filter`,
   `date_range`, `value_range`) applied downstream to canonical DB/cache data
   after materialization. Filters do not create upstream pull filters.

Edits save immediately (no Publish step). Dataset demand is inferred from
dataset configuration; users do not manage demand rows directly in the UI.
Editors can edit dataset config for now (server-side admin/API authz still
applies where used).

Preview, count, and export contract:

- `dataset_contract.compile_operations()` is the single compiler shared by the
  preview/count probe, export eligibility check, and CSV row collection. It
  validates operations (ISO `date_range`, numeric `value_range`, scalar
  `column_filter`), returns the bounded `/readings` `start`/`end` plus optional
  pushdown narrowing params, and returns the ordered client-side operations.
  Only a single include-only `column_filter` on `serial_number`, `channel_no`,
  or `data_kind`, plus one `date_range` on `ts`, can be pushed down. Every
  operation is still applied client-side so results match the dataset definition.
- The row shows a `Preview count` action and an inline preview status before
  export: matching row count, exact vs capped status, the applied filters and
  `ts` window summary, the 10,000-row cap, and an explicit statement of which
  operations are applied client-side only (not enforced by the read API) or
  skipped as invalid. The status and `Download` tooltip share the same text.
- Initial render shows `Not checked yet` (or a short-TTL cached result keyed by
  dataset configuration); `Download` stays disabled until an explicit preview or
  a cached eligible result exists. On a live server session, entering Datasets
  schedules bounded background automatic checks (2,000-row sample) and shows
  `Checking...` with disabled controls while they run. All `/readings` checks
  run off the event loop on worker threads, show busy feedback synchronously,
  and marshal widget updates back under the Document lock. A per-shell
  generation counter cancels in-flight checks on page switch, re-render,
  dataset mutation, or session teardown, so stale completions never update a
  newer widget set.
- `Download` produces a CSV named `dataset-<safe-name>-<YYYYmmdd-HHMMSS>.csv`
  containing the reading rows that match the dataset operations, not only the
  dataset definition. It uses the same compiled request as the preview/count
  probe and enforces the same guardrails.
- Export is enabled only when the dataset has a `date_range` operation on `ts`
  (the read API requires a bounded `start`/`end`) and a capped probe finds at
  most 10,000 matching rows. The probe stops at 10,001 rows. An explicit
  `Preview count` / `Retry check` performs that full capped probe; the CSV
  export's single capped collection performs both the guardrail check and row
  gathering without a redundant extra preview scan.
- When the probe exceeds 10,000 rows the button is disabled with
  `Dataset too large to export (>10,000 rows; capped probe)`. When the dataset
  has no `ts` date range it is disabled with a message explaining the bounded
  window requirement and the 10,000-row synchronous cap. Other read API errors
  surface as `Export unavailable: <redacted reason>` with a `Retry check`
  action.
- While exporting, the button shows `Preparing...` and is disabled; admin and
  mutation actions similarly disable/pending-guard their controls and show
  inline success or redacted error banners near the affected workflow.
- Larger-than-memory exports are not attempted; there is no background export
  job. Export only streams rows the capped probe already covered.

## 5. Read API additions

All additions are read-only and require no schema change:

| Endpoint | Purpose |
|---|---|
| `GET /whoami` | Returns the token label as `{"label": "..."}` |
| `GET /series/{id}` | One series with reading count and first/last timestamps |
| `GET /locations/{id}/series` | Series with readings recorded at one location, with location-scoped counts (404 when the location is unknown) |
| `GET /points?start=&end=&points=&tz=&group_by=&y=value&aggregation=mean\|min\|max\|count\|sum` | Buckets readings across all series; optional `group_by` (`location`, `series`, `serial`, `identification`, `unit`, `data_kind`, `channel`) adds a `group` field; `y` selects the data column and `aggregation` selects the per-bucket reducer; optional filters restrict rows |
| `GET /charts/templates` | Data-free geofig template/column catalog for chart settings |
| `POST /charts/render.png?...` | Validates a template mapping and renders the same `/points` buckets as a generic PNG |
| `POST /charts/legend.png?...` | Renders only the legend groups of the same template mapping, honoring hidden channels and a font size |
| `POST /charts/legend?...` | Returns the legend groups plus the channels a linked figure actually produces |
| `GET /charts/timeseries.png?...` | Legacy fixed-template PNG for older clients; returns `204` for an empty window |
| `GET /series/{id}/points?start=&end=&points=&tz=&location_id=` | Same bucketing for one series; kept for compatibility |

Both `/points` endpoints use `date_bin` with a width chosen so the inclusive
window returns at most `points` rows; `/points` shares that budget across groups.
On `/points`, `y` is whitelisted to `value` (the default) and `aggregation` is
validated against `mean` (the default), `min`, `max`, `count`, and `sum`. The
endpoint computes the selected aggregation per bucket and returns it in the `value`
field; the response echoes `y` and `aggregation`. Grouped rows still carry `ts`,
`ts_utc`, `group`, the existing `min_value`, `max_value`, and `n` fields for
compatibility, and series metadata. The existing `READ_MAX_WINDOW_DAYS` and
`READ_MAX_ROWS` limits still apply.

Location scoping and grouping matter because loggers move between wells:
`series` carries no location, and a reading's location comes from its
`import_file`. Both queries filter through `v_reading`/`v_reading_utc`, so the
read role needs no new table grants.

## 6. Configuration

| Variable | Default | Purpose |
|---|---|---|
| `READ_API_URL` | `http://read-api:8080` | Internal read API base URL |
| `DASHBOARD_READ_API_TOKEN` | required | Server-side read API token used by the dashboard (canonical name; `READ_API_TOKEN` is accepted for back-compat only) |
| `DASHBOARD_SECRET_KEY` | required | Signs the session cookie; at least 16 characters |
| `DASHBOARD_STATE_DIR` | `/var/lib/transducer-dashboard` | State directory |
| `DASHBOARD_SESSION_MAX_AGE` | `28800` | Session lifetime (seconds); must be a positive integer |
| `DASHBOARD_LIVE_SESSION_REVALIDATE_SECONDS` | `30` | Bounded DB revalidation interval for live Panel websocket sessions (seconds); must be 1-300 |
| `DASHBOARD_DEFAULT_WINDOW_DAYS` | `7` | Fallback window for figures without dates (new figures default to the past 30 days); must be a positive integer and <= `DASHBOARD_MAX_RANGE_DAYS` |
| `DASHBOARD_MAX_RANGE_DAYS` | `430` | Maximum stored figure date span; must be a positive integer and <= `READ_MAX_WINDOW_DAYS` when that read API cap is configured |
| `DASHBOARD_MAX_POINTS` | `2000` | Chart point cap per figure; must be a positive integer |
| `DASHBOARD_COOKIE_SECURE` | `true` | `false` only for local HTTP development |
| `DASHBOARD_REQUEST_TIMEOUT` | `15` | Read/admin API timeout (seconds); must be > 0 and <= 600 |
| `DASHBOARD_LOGIN_RATE_WINDOW_SECONDS` | `300` | Login rate-limit window (seconds); must be a positive integer |
| `DASHBOARD_LOGIN_RATE_MAX_ATTEMPTS` | `10` | Failed login attempts allowed per window/key; must be a positive integer |
| `SITE_TIMEZONE` | `America/New_York` | Chart window calculation and hover time zone |
| `DASHBOARD_ADMIN_API_URL` | empty | Internal datasource admin API base URL (set for the owner API Endpoints page); must be paired with `DASHBOARD_ADMIN_API_TOKEN` |
| `DASHBOARD_ADMIN_API_TOKEN` | required for owner API Endpoints page | Raw bearer token accepted by the admin API (not a `label:token` pair); must be paired with `DASHBOARD_ADMIN_API_URL` |
| `READ_MAX_WINDOW_DAYS` | optional here | Read API configured max window cap; when set, dashboard window defaults/max must not exceed it (compose example keeps it aligned at 430) |
| `DASHBOARD_CHART_DATA_SOURCE` | `legacy` | Chart data-source feature flag (`legacy` or `observation_results`); see [Chart data sources](#chart-data-sources-phase-10-opt-in) |

Startup/config validation fails fast with `SettingsError` for invalid numeric values and incompatible cross-field window/admin-token contracts. Validation messages name the env vars and never include secret values. Non-fatal coherence warnings (for example insecure cookies outside local-dev assumptions, or incomplete owner bootstrap credentials) are logged at startup.

## 7. Operations

Start or update the service:

```bash
docker compose up -d --build read-api dashboard caddy
docker compose restart caddy      # after any Caddyfile change
docker compose ps
```

`docker compose up -d` recreates a container only when its image or service
definition changed. The Caddyfile is bind-mounted into the caddy container and
read by the caddy process only at start, so after editing it a restart (or
`docker compose up -d --force-recreate caddy`) is required; a rebuild alone
never reloads it.

Open `https://<INGEST_HOSTNAME>:8443/dashboard/` and sign in with a read token.
The bare `/dashboard` without a trailing slash is redirected to `/dashboard/`
by a `redir` in `caddy/Caddyfile`.

### TLS termination

Caddy terminates TLS and proxies to the dashboard over plain HTTP. Without
further configuration uvicorn would see `scheme=http`, and the absolute URLs the
app generates (redirects, static assets, Panel websocket) would be `http://` —
browsers block those as mixed content, so styles and scripts do not load and
the login form cannot submit. The dashboard therefore runs uvicorn with
`--proxy-headers --forwarded-allow-ips "*"`, so Caddy's
`X-Forwarded-Proto: https` sets the scheme and every generated URL is
`https://`.

The wildcard allow-list is safe because the dashboard's port is reachable only
from the internal Compose network, and Caddy overwrites `X-Forwarded-Proto` on
every request it proxies, so a browser cannot spoof the header through the
edge.

Back up the state file:

```bash
docker compose exec dashboard cat /var/lib/transducer-dashboard/state.json \
  > dashboard-state-$(date +%F).json
```

The operations backup script archives the whole volume instead, alongside the
database: `scripts/backup.sh` (see [operations.md](operations.md#3-backups)).

Restore:

1. `docker compose stop dashboard`.
2. Replace `/var/lib/transducer-dashboard/state.json` on the volume.
3. Ensure ownership by uid 10001 (`appuser`).
4. `docker compose start dashboard`.

`scripts/restore.sh --dashboard-state BACKUP.tar.gz --force` automates these
steps and restores ownership. `state.json.bak` holds the previous version. Atomic replace makes a live `cat`
safe. A restored older file is archived and replaced as described in
section 3.

### State load failures

A version 4 document is migrated additively to version 5 on first load. Version 1/2/3
documents are archived to `state.v1.json` / `state.v2.json` / `state.v3.json` and the
dashboard starts with an empty version 5 document (section 3). Any other `StateError`
means the file is genuinely malformed. Inspect `state.json.bak` and restore it as
above rather than deleting the volume.

### Local development

The dashboard can run on a workstation without Docker, PostgreSQL, or the VM
read API:

```powershell
.\scripts\dev_dashboard.ps1                     # fast Panel loop, fake data
.\scripts\dev_dashboard.ps1 -Mode prod          # FastAPI + Panel, fake data
```

The fast loop serves `dashboard/dev_panel.py` with `panel serve --dev` on
`http://127.0.0.1:8081/`. It reloads the browser page when a Python module
changes, but it has no login, CSP, or root-path proxy. The prod-like loop runs
`uvicorn --reload` on `http://127.0.0.1:8080/`, so it exercises login, cookies,
security headers, and the Panel mount; sign in with the fake token `dev`.
`-RealApi` uses `READ_API_URL` instead of fixtures, and `-CaBundle` sets
`SSL_CERT_FILE` for the VM's self-signed certificate. `-Mode prod -RootPath
/dashboard` serves under the production prefix and strips it the way Caddy does;
the fast loop has no proxy and rejects `-RootPath`.

Dev state is written to `%TEMP%\transducer-dashboard-dev`, never to the
production volume. `-ResetState` deletes only that directory; `-NoSeed` starts
with an empty dashboard instead of the demo scene. See
[`../dashboard/README.md`](../dashboard/README.md#development) for all options.

## 8. Verification

Automated coverage in `dashboard/tests` for the current design:

- State v4 validation, round-trip, backup, v3 (and earlier) archive, concurrent
  mutations.
- Scene and figure operations, layout bounds, minimum size, selection cleanup,
  legend CRUD, linked-figure cascade deletion, and mixed item layouts.
- FastAPI auth, health, security headers, the per-route CSP, Panel mount,
  self-hosted resources, and the absence of external CDN URLs.
- Panel shell, native tool SpeedDial, canvas painting for figures and legends,
  settings-drawer callbacks, PNG and Bokeh chart rendering, the per-figure
  renderer selector, legend rendering and channel toggles, and site-time-zone
  windowing.
- Template-catalog parsing, dynamic mapping widgets, generic/legacy chart request
  selection, legend channel discovery, Bokeh document validation, and `ReadClient`
  `204`/invalid-PNG/invalid-Bokeh handling.
- Dev fixtures, the demo seed, and the prod-like login path.
- Live-update broker coalescing, origin suppression, deferred flushes, and
  session cleanup, plus two-session tests for create, delete (including linked
  legends), publish with draft preservation, renderer changes that refresh the
  figure and its linked legends, legend edits, layout moves, and scene delete.

Latest local results on `test/geofig-engine-0.6.0`: the combined suite passed 651
tests with 5 skips using `geofig-engine==0.9.0`. `ruff check api dashboard ingest`,
`mypy dashboard/transducer_dashboard`, `mypy transducer_api` (from `api/`), and
`pip check` are clean. Browser verification remains in the checklist below.

### Frontend contract tests and CI (ticket 051)

- `dashboard/tests/test_dashboard_client_contracts.py` checks `ReadClient` and
  `AdminClient` response contracts against mocked HTTP fixtures: success payloads,
  `204` no-content chart/sync responses, `401/403/404/400/422/429/5xx` error
  envelopes, malformed JSON/payloads, invalid PNG/Bokeh bodies, transport
  timeouts, and redacted admin error messages.
- `dashboard/tests/test_dashboard_view_models.py` covers the pure helpers behind
  tickets 041-045: status/error category mapping, detail redaction, `ui_tokens`
  status rendering, pending-button guards, shared accessible controls, page
  selection state, dataset export status/filter summaries, and redacted
  connection-test errors.
- `dashboard/tests/test_dashboard_smoke.py` exercises mounted FastAPI/Panel
  flows: login, `/dashboard/` mount, dashboards/datasets/connections page
  renders, logout, and a representative scene/figure mutation that persists to
  state and broadcasts to a second live shell. All fixtures are in-memory.
- CI runs `.github/workflows/dashboard.yml` (ruff critical rules across
  `dashboard`, full ruff on the contract/smoke modules, mypy on the pure contract
  modules, and pytest). The local equivalent is
  `.\scripts\check_dashboard.ps1` (see
  [`../dashboard/README.md`](../dashboard/README.md#development)). The pytest
  step excludes `dashboard/tests/test_dev_fixtures.py` because of pre-existing
  `Session`/`DashboardSettings` signature drift in `dashboard/dev_fixtures.py`;
  full-suite runs still report those two baseline failures.

Manual browser checklist:

1. Log in with a valid read token; an invalid token is rejected.
2. Create and delete scenes; a container restart preserves the remaining scenes.
3. With the Figure tool active, drag a ribbon to move a figure and drag its
   corner to resize; the layout survives a reload and a restart.
4. A plain click on an empty cell creates a 1 x 1 figure. Hover to see the
   one-cell preview, then drag to paint a larger footprint and release; the
   painted cells instantly show a “Creating figure…” card that is replaced by
   the real figure with that exact span, selected. Painting stops at an existing
   item, and a drag that starts on a figure moves or selects it. The grid keeps
   the same size, row count, and card density before and after the figure
   appears. Resizing the window does not change card sizes; a narrow window
   scrolls the canvas horizontally while the rail stays in place.
5. Choose Legend and paint an empty span; a “Creating legend…” placeholder is
   replaced by a legend card linked to the first figure. Change the linked figure,
   clear a channel, and edit the title; each change saves immediately and the
   card re-renders with only the chosen subgroups. Deleting the linked figure
   removes the legend pane.
6. Hover the bottom-right FAB in Figure/Legend mode to open the actions without
   clicking; choose Lock. The FAB turns orange (`warning`), figures and legend
   panes no longer move, resize, or respond to selection, and neither painting
   tool is available. Hovering or focusing the warning FAB does not open it;
   click it (or press `Enter`/`Space`, or `ArrowUp` to focus the first action)
   to open. Hovering an open action keeps the menu open; clicking Legend or
   Figure switches back to `primary` and restores editing. `Escape` closes the
   open menu and leaves it closed even though focus returns to the FAB; moving
   the pointer away also closes it. Reload; the tool resets to Figure.
7. Collapse each drawer independently. Both arrows point right when closed and
   left when open after a full 180-degree rotation. The scenes drawer stays
   collapsed after a reload (and open by default for a clean profile); the
   settings drawer defaults to closed on load and on reload.
8. Click a ribbon; the figure highlights and the settings drawer keeps its
   current open/closed state.
9. Set title, chart title, grid/aspect/scale, axis labels, template settings, and
   mappings without publishing; the figure card gets a yellow border (orange
   while selected), the chart previews the draft with the selected template's
   mapping fields and aggregation method, and the button reads `Publish`.
   Reload; the draft is gone and the card is unmarked.
10. Publish; the button changes to `Published`, the border clears, the chart
    refreshes for the global window, and the change survives a reload. With a
    color mapping, confirm one line per group and add a linked Legend pane to
    confirm the matching groups.
11. In a second session, edit the same setting and publish, then publish the first
    session's draft; the conflict modal appears. Overwrite keeps the first
    session's value; Revert restores the second session's value.
12. Delete a figure; the scene updates, the selection clears, and any draft for
    it is dropped.
13. Log in with a second token; the same scenes are visible.
14. Confirm no `POSTGRES_*` variables in the dashboard container.
15. Confirm no external (non-app-origin) network requests in the browser network
    log. Same-origin `/static/extensions/panel-material-ui/` JS/CSS bundles and
    Material icon / Roboto font loads are expected for the native SpeedDial;
    they are local assets, not external CDN calls. The `cdn.jsdelivr.net/*.map`
    messages that appear with devtools open are blocked source-map fetches from
    local bundle comments, not code loads. No CSP change is needed (`CSP_PANEL`
    already allows `'unsafe-eval'` for the Bokeh `jscallback` guard).
16. Confirm the console has no `EvalError`, no `SyntaxError` from the dial
    guard callback, no CSP violations, and no blocked `blob:` script, and that
    `/login` still returns the strict CSP without `'unsafe-eval'`.
17. Open the same scene in two browsers. Create a figure in one; the other adds
    only that card. Publish a change in one; the other updates that figure and
    its linked legends and leaves other charts alone.
18. Delete a figure, a legend, and the viewed scene in one browser; the other
    removes the matching cards, clears a selection that pointed at them, and
    falls back to the first remaining scene.
19. Drag a card in one browser; the other moves it without re-rendering. Edit a
    legend title (no chart re-render) and then a legend channel (that legend
    re-renders). While one browser is mid-drag, move the same card in the other;
    releasing the local drag leaves the last local position.
20. Test backup and restore of the volume.

### Accessibility and responsive manual checks (ticket 049)

Run these checks on the non-canvas pages (`Datasets`, `Connections`/`Data sources`, `Users`) and on canvas controls:

- Left rail drawers: on page open/reload, Figure settings (and Legend settings)
  is closed by default while Scenes respects its persisted per-token-label state
  (open by default). Clicking either the drawer header or its `.card-button`
  toggles the drawer; the arrow animates a full 180-degree turn and points right
  when closed and left when open on both trays, while the vertical title text
  still reads bottom-to-top.

- Keyboard focus is visible on buttons, inputs/selects, row-open controls, drawer toggles, and modal controls (Tab/Shift+Tab).
- Dataset and configured-instance rows can be opened with keyboard (focus row name button, press Enter/Space) and by pointer click.
- Icon/ambiguous controls expose an accessible name/tooltip (page selector, sign-out, canvas tool selector/options, figure/legend ribbon select, retry/delete actions).
- At narrow widths (for example ~900px and ~390px), page header actions wrap without overlap and table/list regions scroll horizontally instead of hiding actions.
- Forms wrap to the available width without forcing off-screen primary actions.
- Modals (conflict, instance create/edit, user disable confirmation) fit the viewport height and keep actions reachable via internal scroll.
- Edit instance modal scrolls internally and exposes Save/Test/Cancel at small viewport heights: check Add and Edit instance on a small template form and a large (10+ field) form at 1400x900, 1366x768, 1280x720, and 1024x600 (and narrow width such as 390x844). `.dialog-content` stays inside `window.innerHeight`/`innerWidth`, scrolls with `scrollTop`/`mouse wheel` when `scrollHeight > clientHeight`, reaches `Cancel` / `Test connection` / `Save instance` at the bottom, and stays bounded after Test connection success/failure and Save validation banners render. Confirm `Esc`, backdrop click, and `Cancel` (after scrolling) close it, and the figure conflict modal still opens/closes and runs Overwrite/Revert.
- Canvas/chart behavior is unchanged: GridStack drag/resize/selection behavior and chart rendering remain the same; only surrounding controls gain focus/responsive affordances.

## 9. Boundaries

Current (implemented):

- No changes to `transducer.logger`, `location`, `series`, `reading`,
  `import_file`, or `ingest.job`.
- No dashboard state in PostgreSQL.
- No write routes on the read API.
- No new user/password system; read API keys remain the credential.
- No personal scenes or editor allowlist in the MVP; scenes are shared.
- One uvicorn worker; concurrent layout edits are last-write-wins.

Planned/in-progress update (tickets 015-019):

- Ticket 016 (implemented): dataset demand definitions now have a durable DB-backed control-plane table (`ingest.dataset_demand`) and admin API CRUD (`/admin/v1/dataset-demands`) for scheduler/planner use. This is the authoritative demand source.
- Ticket 035 (implemented): sync now persists the coverage window spec and frame end-to-end; the planner/scheduler use the spec for deterministic windows and include both in bucket keys, run summaries, and cache metadata. Dashboard config remains the management surface and does not handle secrets.
- Dashboard scenes/UI preferences remain file-backed for now; legacy JSON `state.datasets` remains UI-only/compat until ticket 019 wires UI to DB-backed demand.
- Dataset-driven API pull planning/scheduling is backend/control-plane behavior; dashboard remains a management/visibility surface, not a secret-bearing API caller.
