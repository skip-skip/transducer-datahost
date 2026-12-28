# 052 - Datasets page switch blocks on synchronous row probes and appears not to load until reload

- Status: closed
- Priority: high
- Owner: unassigned
- Related: `docs/todos/closed/047-dataset-preview-and-export-contract.md`, `dashboard/transducer_dashboard/workspace_common.py`, `dashboard/transducer_dashboard/workspace.py`, `dashboard/transducer_dashboard/workspace_datasets.py`, `dashboard/transducer_dashboard/dataset_contract.py`, `dashboard/transducer_dashboard/read_client.py`, `dashboard/dev_fixtures.py`, `docs/dashboard.md`

## Problem

Selecting **Datasets** from the page dropdown often leaves the old Dashboards view on screen while the dropdown already shows `Datasets`, with no busy indicator. Reloading the browser appears to "fix" it and open Datasets.

Root cause (reproduced live against `create_app` in headless Chrome with a `readings`-capable fake client at 150 ms per 1,000-row page and two datasets using a client-side-only `location` filter):

1. `pn.widgets.Select` updates the native `<select>` label to `Datasets` in the browser immediately, but `DashboardShell._render()` (`workspace.py:623`) only assigns `self._view.objects` after `_render_datasets_page()` returns.
2. `_render_datasets_page()` -> `_render_dataset_row()` (`workspace_datasets.py:1078`) calls `_dataset_preview()` synchronously during render for every dataset. For any dataset with a bounded `ts` window, `_dataset_preview` (`:1794`) calls `_collect_dataset_rows(..., max_rows=10_001)` (`:1839-1880`), which pages `ReadClient.readings` (synchronous `httpx.Client`, default `request_timeout=15s` from `settings.py:107`) in 1,000-row chunks up to 51 requests (`offset > 50_000`) per dataset. Non-pushdown filters (`location`, `identification`, `unit`, `value_range`, etc. — only `serial_number`/`channel_no`/`data_kind` are in `dataset_contract.PUSHDOWN_FIELDS`) force client-side filtering over the full 50,000-row scan.
3. This runs on the Bokeh/Panel websocket callback inside the single uvicorn event loop holding the document lock, so it blocks all HTTP routes and websocket sessions process-wide. There is no cancellation/session-liveness check: an abandoned render keeps fetching all pages after the browser reloads or switches away.
4. `_on_page_change` (`workspace_common.py:793-804`) persists `page="datasets"` via `_save_ui()` (`:803`) **before** `self.refresh()` (`:804`). On reload, `_load()` reads that persisted page and renders Datasets as the initial document, while the browser shows its native navigation spinner. In reproduction:
   - Switch without reload: `<select>` showed `Datasets` with Dashboards rail/canvas still visible from t=1.3s to t=15.8s, then Datasets appeared at ~16.6s (`_render_datasets_page` `dt=15.56s`, 102 `readings` calls).
   - Switch then reload after 2.5s: Chrome's `Page.frameNavigated` did not commit until 29.7s after `Page.reload` (old abandoned render ran 15.55s to completion, then the new session's initial render ran another 15.83s; 306 total `readings` calls), after which Datasets rendered.
5. If `_render_datasets_page()` raises, `_render()` never reaches `self._view.objects = objects`, leaving `_selected_page` and `state.json` at `"datasets"` while the old Dashboards canvas remains visible (with `_grid`/`_figure_cards` caches already reset at `workspace.py:601-611`) and `<select>` showing `Datasets`. Re-selecting `Datasets` cannot retrigger `_on_page_change` (`page == self._selected_page` guard at `workspace_common.py:795`), so reload is the only recovery.

Local fake-fixture loops and default unit tests miss this because `dev_fixtures.FakeReadClient` does not define `readings`, causing `_dataset_preview` to short-circuit (`workspace_datasets.py:1783-1792`) without any HTTP probe; tests that do stub `readings` return single tiny pages.

## Goal

Make switching to Datasets (and rendering/refreshing it) immediate and non-blocking on the server event loop, and make preview/count checks explicit, bounded, cancellable background work with visible feedback.

## Scope

- Remove synchronous row fetching from render paths: `_render_datasets_page`, `_render_dataset_row`, and `_render_dataset_detail_page` (and any modal/render helpers they call) must not call `client.readings` or `_collect_dataset_rows`.
  - Render each dataset row from local state only (`name`, operation count, reference count, and pure `dataset_contract.compile_operations` filter/window summary, which performs no I/O).
  - Show last-known preview result from a short-TTL in-memory cache keyed by dataset config/version (or `"Not checked"` / `"Checking..."` placeholder on first render), with `Download` enablement still governed by explicit preview/export guardrails from ticket 047.
- Make `Preview count`, `Retry check`, and post-change eligibility refreshes run asynchronously off the event loop (following existing repo patterns such as `pn.state.execute` / `pn.state.curdoc` + `document.add_next_tick_callback` / `_schedule_document`), showing immediate busy feedback (`Checking...`, disabled buttons via `pending_button_guard`) before any I/O begins.
- Bound probe cost and eliminate redundant full scans:
  - Use a small bounded probe (reuse/replace `DATASET_PROBE_ROWS` concept, e.g. 2,000 rows max) or a cheap count endpoint/parameter if `/readings` already returns a usable total count (`pagination.count`); never scan 50,000 rows just to render or check a row's status label.
  - Keep full row collection exclusively inside the explicit CSV export action (`_dataset_csv`), and avoid calling `_dataset_preview` (extra row fetch) redundantly in `FileDownload` callbacks after an export already succeeded.
- Add cancellation/staleness guards to async preview tasks: a monotonically increasing per-shell generation/epoch counter bumped on page switch, re-render, and dataset mutation; tasks stop paging as soon as their epoch is stale or their document/session is closed, and results are applied only if the target widget set is still current. Cancel/invalidate in-flight tasks when leaving Datasets or destroying the session.
- Harden `_on_page_change` (`workspace_common.py:793-804`) and `_render` (`workspace.py:599-623`) for atomicity:
  - Render the target view immediately (shell/placeholder first if background checks are scheduled), and only persist `page` via `_save_ui()` once the view swap succeeds (or roll back `_selected_page`, `page_selector.value`, and persisted `ui.page` on failure).
  - Catch unexpected render exceptions, restore a consistent visible/persisted page, and surface `_notify(..., error=True)` instead of leaving a stuck dropdown/view mismatch where re-selecting the same page is a no-op.
  - Clear/replace `_grid` and card caches only together with a successful view swap, not before an `_render_page()` call that can fail or stall.
- Update `dev_fixtures.FakeReadClient` (or dev fixture wiring) so fake dev loops implement `readings` and exercise realistic preview/probe code paths instead of silently bypassing them via `getattr(..., None)`. Keep `readings` return shape consistent with `ReadClient.readings` (`{"data": [...]}` and pagination metadata as appropriate).
- Update `docs/dashboard.md` ("Preview, count, and export contract" / navigation) to document that Datasets list render does not scan readings and preview counts are on-demand/cached.

## Non-goals

- No new background job queue or database-backed job table; async execution uses existing Panel/Bokeh server facilities.
- No read API breaking changes (additive count parameter only if already supported/trivial; otherwise bounded probe is sufficient).
- No removal of the `ts` bounded-window requirement, 10,000-row CSV export cap, pushdown/client-side filter parity (`dataset_contract`), or `dataset_contract` compilation rules from ticket 047.
- No change to `state.json` schema (`ui.page` remains as-is).

## Design questions / assumptions

- Whether `Download` should be disabled until a fresh preview completes or enabled when a cached/unexpired eligible result exists (export itself always re-checks/compiles before streaming CSV). Prefer cached result when config unchanged; export remains guarded by `_dataset_csv` / compile checks.
- Threading model for background `readings` calls: confirm Bokeh document updates are marshalled back under the document lock (never mutate Panel models directly from a worker thread) and `ReadClient` thread-safety (use a per-call client/thread-safe `httpx.Client` or lock if sharing `self._client` across worker threads — `ReadClient` currently wraps one `httpx.Client`).
- Verify interaction with existing `_periodic_live_revalidation` and `ChangeBroker` callbacks so background completions do not clobber unsaved form inputs on Datasets (prefer updating only status/button widgets in place rather than full `_render()` on probe completion).

## Acceptance criteria

- [x] Selecting Datasets swaps the visible view from Dashboards to Datasets without waiting on `client.readings`; `_render_datasets_page` and `_render_dataset_row` issue zero `readings` calls.
- [x] With a multi-page slow `readings` fake (e.g. 51 pages per dataset at >=100 ms/call) and several bounded-window datasets, Datasets page shell becomes visible quickly (<0.5s in deterministic unit tests) and `/health` (or a concurrent document callback) responds while preview checks run — proving the event loop is not blocked.
- [x] Switching Datasets -> Dashboards (or closing/reloading the session) while preview checks are running stops further paging promptly and never applies stale results to a newer render's widgets.
- [x] Render failure on switch leaves dropdown value, `_selected_page`, persisted `ui.page`, and visible canvas consistent, shows an error notice, and does not strand the user needing a browser reload.
- [x] Explicit `Preview count` / `Retry check` show immediate busy state, update status/button in place on completion, and preserve ticket 047 messages, pushdown/client-side filter parity, and the 10,000-row export cap.
- [x] CSV export still enforces bounded `ts` window and 10,000-row cap without running redundant extra preview scans.
- [x] `dev_fixtures.FakeReadClient` provides a working `readings` method and fake-mode dev loops render Datasets with realistic status text rather than `"read API client does not support readings export"`.

## Tests to add

- Unit tests (`dashboard/tests/test_dashboard_workspace.py` or dataset-focused test module) using a spy `readings` fake that counts calls and can block on a threading `Event`:
  - Rendering Datasets (list and detail) makes zero `readings` calls.
  - `Preview count` triggers background check, sets busy UI synchronously, and applies result only if still on the same generation/epoch.
  - Switching away or re-rendering invalidates an in-flight check so its completion callback is a no-op and no further pages are fetched after cancellation is observed.
  - Injected exception in `_render_datasets_page` during `_on_page_change` restores selector/`_selected_page`/`state.json` consistency and surfaces an error notice; re-selecting the page works.
- Smoke/mount test (`dashboard/tests/test_dashboard_smoke.py`) switching `page_selector` to Datasets and back with slow multi-page `readings`, asserting prompt view swap and no server starvation.
- Update any existing dataset preview/export tests that assumed implicit probe-on-render to trigger preview explicitly (or seed cache), keeping all ticket 047 contract parity tests green.

## Files likely touched

- `dashboard/transducer_dashboard/workspace_common.py` (`_on_page_change`, selector wiring, busy/pending helpers)
- `dashboard/transducer_dashboard/workspace.py` (`_render`, `_render_page`, session teardown/generation state)
- `dashboard/transducer_dashboard/workspace_datasets.py` (`_render_datasets_page`, `_render_dataset_row`, `_dataset_preview`, `_preview_dataset`, `_retry_export_check`, `FileDownload` callback, `_collect_dataset_rows`)
- `dashboard/transducer_dashboard/read_client.py` (only if thread-safety/client-per-thread helper needed)
- `dashboard/dev_fixtures.py` (`FakeReadClient.readings`)
- `dashboard/tests/test_dashboard_workspace.py`, `dashboard/tests/test_dashboard_smoke.py`, `dashboard/tests/test_dashboard_dataset_contract.py` (as needed)
- `docs/dashboard.md`

## Implementation notes

- `dashboard/transducer_dashboard/workspace_datasets.py`: render paths now use
  `_dataset_preview_for_render` (short-TTL cache keyed by `_dataset_config_key`
  or pure local `_dataset_preview_placeholder`, never `/readings`). Added
  `_start_dataset_probe`, `_execute_dataset_probe`, `_apply_dataset_probe_result`,
  `_schedule_dataset_preview_checks`, `_set_dataset_probe_busy` /
  `_clear_dataset_probe_busy`, `_is_dataset_probe_stale`, and
  `_collect_dataset_rows_ex` with a 2,000-row automatic sample bound, 4-worker
  semaphore, cancellation checks between pages, and document-lock result
  marshalling (`_schedule_document`). Auto checks run only on live Panel
  sessions; explicit `Preview count` / `Retry check` always show synchronous
  busy feedback. `_dataset_csv` does one capped collection (guardrail + rows)
  and the `FileDownload` callback reuses the last result without a redundant
  `_dataset_preview` scan.
- `dashboard/transducer_dashboard/workspace.py` / `workspace_common.py`: added
  per-shell `_dataset_render_epoch`, probe pending/thread/cache state,
  `_invalidate_dataset_probes` on `_invalidate_live_session()` and Bokeh
  `Document.on_session_destroyed`, atomic `_capture_render_caches` /
  `_restore_render_caches` around `_render()`, and `_on_page_change` rollback
  (refresh before `_save_ui()`, restore selector/`_selected_page` and notify on
  error).
- `dashboard/transducer_dashboard/read_client.py`: documented shared
  `httpx.Client` thread-safety for background probe workers.
- `dashboard/dev_fixtures.py`: added paged `FakeReadClient.readings` returning
  `{"data": [...], "pagination": {...}}` consistent with `ReadClient.readings`.
- `docs/dashboard.md`: documented non-scanning Datasets render, cached/on-demand
  counts, bounded cancellable background checks, atomic page switching, and
  single-pass export.
- Tests: added ticket-052 unit tests and a mounted smoke test in
  `dashboard/tests/test_dashboard_workspace.py` and
  `dashboard/tests/test_dashboard_smoke.py`; adapted five ticket-047 tests that
  assumed implicit preview-on-render to trigger preview explicitly.

## Evidence

- `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\check_dashboard.ps1`
  exit `0`: ruff critical rules clean, ruff contract/smoke tests clean, mypy on
  8 pure contract modules clean, `722 passed` in `dashboard/tests` (documented
  `test_dev_fixtures.py` exclusion).
- `.venv\Scripts\python.exe -m py_compile` on all 8 changed Python files: exit `0`.
- Targeted new tests all pass: zero `readings` calls on list/detail render,
  bounded auto probe + busy `Preview count`, switch-away/session-teardown
  cancellation and stale-result rejection, atomic render-failure rollback,
  mounted slow 51-page smoke test (`<0.5s` swap, `/health` responsive),
  `FakeReadClient.readings` preview, single-scan CSV guardrails.
- Live verification against `create_app` in headless Chrome (CDP, slow 51-page
  fake at 150 ms/page, two client-side-only datasets): `_render_datasets_page`
  `dt=0.282s`, first `/readings` call `+1.157s` after render on worker thread,
  `/health` `0.047s` during auto probes and `0.078s` during explicit preview,
  auto probes capped at 4 calls (vs 102 in the pre-fix reproduction), busy
  `Checking...` visible, switch-away cancelled in-flight probe (`5` calls at
  switch, `5` calls 0.7s later), reload returned to persisted `Dashboards` in
  `1.110s`. All temporary uvicorn/Chrome processes and temp dirs were removed;
  no orphan listeners remained.

## Closure notes

- Closed 2026-12-28. All 7 acceptance criteria verified; ticket 047 bounded
  window, 10,000-row cap, pushdown/client-side filter parity, safe error
  messages, and `state.json` schema are unchanged. No new job queue or DB table.
- Residual risk: automatic checks are a 2,000-row sample, so a dataset with
  >10,000 matching rows beyond the sample shows `Export ready` until an explicit
  full `Preview count`; export itself always re-checks the 10,000-row cap before
  streaming.
