# 056 - Opening a dataset detail breaks page navigation until reload

- Status: closed
- Priority: high
- Owner: unassigned
- Related: `docs/todos/closed/052-datasets-page-switch-blocking-preview-render.md`, `docs/todos/closed/047-dataset-preview-and-export-contract.md`, `dashboard/transducer_dashboard/workspace_datasets.py`, `dashboard/transducer_dashboard/workspace.py`, `dashboard/transducer_dashboard/workspace_common.py`, `dashboard/transducer_dashboard/datasets.py`, `dashboard/tests/test_dashboard_workspace.py`, `dashboard/tests/test_dashboard_smoke.py`, `docs/dashboard.md`

## Problem

On the Datasets page, clicking a dataset name (for example `Dataset 0`) opens its detail view, and after that switching the page dropdown (to Users, API Endpoints, Dashboards, etc.) never loads the new page: the `<select>` in the browser changes label, but the canvas stays on Datasets. A browser refresh (F5) reloads Datasets and navigation works again until the next dataset detail is opened.

Root cause (reproduced live against `create_app` in headless Chrome via CDP and confirmed in Panel 1.10.0 / Bokeh 3.10.2 source):

1. `_render_dataset_sync_section` builds `end_mode` with dict `options=DATASET_END_MODE_OPTIONS` (label -> slug) and label `value` (`"Today (sliding)"`) (`workspace_datasets.py:743-749`). Panel `Select` expects `value` in `self.values` (dict values: `"today"`, `"fixed_date"`), so `Select._process_param_change` (`panel/widgets/select.py:112`) writes `self.value = self.values[0]` (`"today"`) during Bokeh model construction (`ListPanel._get_objects` under `doc.hold('combine')` from `self._view.objects = objects` at `workspace.py:702`), firing `on_end_mode` (`workspace_datasets.py:812-827`, `:877`) even though the user never touched the widget. `_render_dataset_create_section` has the same label/value mismatch at `:398-404` (its watcher is local-only).
2. `on_end_mode` calls `_save_dataset_sync(did, window_end_mode="today", window_end_date=None)` (`:825`), which unconditionally mutates persisted dataset sync via `datasets.update_sync` (also wiping a configured `fixed_date`/`window_end_date` to `"today"`/`None` just from opening the detail), calls `_sync_dataset_demands`, and calls `self.refresh()` (`:672`) — a **re-entrant nested `_render`** while outer `_render` is mid-`_get_objects` and `doc` is held.
3. The nested `_render` #2 overwrites `self.page_selector` (`selector_2`, model `p1604`) and `self.dataset_sync_message` (`message_2`, model `p1703`). When nested render #2 sets `self._view.objects = objects_2`, `ListPanel._get_objects` (`panel/layout/base.py:340-342`) releases `header_1` from `old_objects`; `ListPanel._cleanup` cascades to `selector_1` and `Syncable._cleanup` (`panel/reactive.py:416-419`) sets `model._callbacks = {}` on `selector_1`'s Bokeh model `p1546` and removes it from `selector_1._models`. `_save_dataset_sync` then sets "Dataset sync settings saved." on `self.notice` (`p1124`) and `message_2` (`p1703`) while `doc` is held.
4. Outer `_render` #1 resumes and installs `objects_1` on `self._view`: `p1546` is attached and rendered in the DOM, but with `_callbacks == {}` (so browser `ModelChanged` patches apply on the Bokeh model yet never reach `selector_1._server_change`, `selector_1.value`, or `_on_page_change`), while `selector_2` (`p1604`, still referenced by `self.page_selector`) and `message_2` (`p1703`, `self.dataset_sync_message`) are detached from the document. `_on_page_change` and `_save_ui` never run, so `_selected_page` stays `"datasets"`.
5. On `unhold()`, `ServerSession._serialize_patches` sends each held event as its own `PATCH-DOC`. The two held events on detached `p1703` (`MC(p1703.text)`, `MC(p1703.visible)`) are serialized with zero model definitions (`full_defs=0`, bare `{"id": "p1703"}` refs), producing two uncaught browser `DeserializationError: reference p1703 isn't known` exceptions.

Existing tests missed this because smoke render tests use `SmokeDocument` and workspace tests assign Python widget `.value` directly, never exercising `ListPanel._get_objects` / `_release_model` / `Syncable._cleanup` on a real `bokeh.document.Document` or incoming `Document.apply_json_patch` callbacks.

## Goal

Opening a dataset detail must be a pure view operation: it must not mutate dataset sync config or demands, must not emit a spurious "saved" notice, must not run a nested `refresh()`/`_render`, and must leave the page selector attached, single-instance, and fully wired so switching to any other page works immediately without a browser refresh. Re-entrant render attempts must never interleave widget/model teardown. Ticket 052's non-blocking switch-to-Datasets and `_on_page_change` rollback with error banner behavior must be preserved.

## Scope

1. Eliminate the `Select` label/value mismatch for `dataset_sync_end_mode` (`workspace_datasets.py:743-749`) and `dataset_create_end_mode` (`:398-404`): use label-list options `options=list(DATASET_END_MODE_OPTIONS)` with `value=_dataset_end_mode_label(...)`, so `value` is in `self.values`, `_process_param_change` never assigns `self.value`, and browser round-trips return the same label string. Keep `DATASET_END_MODE_OPTIONS` / `_dataset_end_mode_value` / `_dataset_end_mode_label` for label <-> state-key translation (already used by `on_end_mode` at `:815` and `on_end_date` at `:832`).
2. Make `_save_dataset_sync` (`workspace_datasets.py:655-678`) a no-op (no `store.mutate`, no `_sync_dataset_demands`, no `refresh()`, no saved notice) when the requested `changes` do not change the dataset's current normalized `sync` values (compare against `datasets.normalize_dataset_sync` on current `dataset["sync"]`, also respecting the `_dataset_sync_pending` guard).
3. Make `DashboardShell._render` / `refresh()` non-reentrant (`workspace.py:668-708`): track render depth on the shell (initialized in `__init__`); a nested `refresh()` while `_render_depth > 0` only sets a coalesced `_render_queued` flag and returns without running `_render` body or touching `_view.objects` / render caches. Top-level `_render` runs the existing build/swap and `_capture_render_caches` / `_restore_render_caches` logic unchanged, clears `_render_queued` on exception and re-raises unchanged (preserving `_on_page_change` rollback and error notice), and if it succeeds and `_render_queued` was set, runs one clean trailing `_render()` after the outer render has finished assigning `_view.objects`.
4. Keep the header shell container and `page_selector` widget persistent across renders in `_render_header` (`workspace_common.py:832-936`): create `self.header` (`pn.Column`), `self.header_bar` (`pn.Row`), `self.header_left` (`pn.Row`), `self.page_selector` (with a single `watch(self._on_page_change, "value")`), `self.header_center` (`pn.pane.HTML`), and `self.header_right` (`pn.pane.HTML`) once per shell, and on subsequent renders update `page_selector.options` / `page_selector.value` (only when changed, slug values) and `header_center.object` / `header_right.object` in place rather than constructing a new widget tree. Preserve all existing attributes and HTML shapes asserted by current tests (`shell.view.objects[0] is shell.header`, `shell.header_bar.css_classes`, `header_center.object` / `header_right.object` strings, logout form markup, escaping).
5. Keep `_on_page_change` (`workspace_common.py:939-973`), `select_dataset` / `_open_dataset` non-blocking behavior (`workspace_datasets.py:279-301`), dataset preview check scheduling (`_schedule_dataset_preview_checks` at `workspace.py:706-708`), and rollback/error banner behavior (`_clear_notice` / `_notify`) intact and compatible with the persistent `page_selector` (rollback sets `self.page_selector.value = previous_page` on the live selector).

## Non-goals

- No monkeypatching Bokeh `ServerSession._serialize_patches`, `patch_doc.create`, `Document.apply_json_patch`, or Panel `_cleanup`/`_get_objects` internals in application code.
- No changes to dataset sync state schema, validation rules, or `datasets.update_sync` semantics (schema/state changes remain only what real user edits request).
- No global suppression of Panel/Bokeh `param.watch` or Bokeh `ModelChanged` delivery.
- No changes to dataset preview probe behavior or background row status updates from ticket 052 beyond keeping them working.
- No changes to the benign Bokeh `reference already known` warning behavior.

## Design questions / assumptions

- Label strings remain the Python-side `.value` contract of `dataset_sync_end_mode` and `dataset_create_end_mode` (matches existing tests asserting `"Today (sliding)"` and setting `"Fixed date"`, and `_dataset_end_mode_value` already maps both labels and slugs). Browser `<option>` values and Bokeh `model.value` therefore carry labels for these two Selects, converted at the handler boundary by `_dataset_end_mode_value`.
- Audited sibling widgets in dataset detail and operation editors: `agg_method` (`list(DATASET_AGGREGATIONS)`) and `frame_unit` (`list(AGGREGATION_WINDOWS)`) use list options with matching values; `field_select` uses list `DATASET_COLUMN_FILTER_FIELDS`; `source_input` (`MultiChoice`) pre-filters `value` to `options.values()` so `_MultiSelectBase._process_param_change` does not write `self.value`. None of them triggers render-time value writes.
- A nested `refresh()` deferred by the non-reentrant guard is coalesced into at most one trailing render after the outer render succeeds; if the outer render raises, the queued flag is dropped so a failed page switch cannot render the half-built intermediate view over `_on_page_change`'s rollback.

## Acceptance criteria

- [x] Building a real `bokeh.document.Document` view tree for the dataset detail page (assigning `shell._view.objects` against a real `Document` attached to a `ServerSession` or real `Document` model manager, with a real `ServerSession` / live app session where practical) does not call `_save_dataset_sync`, does not write `store.mutate` for dataset sync, does not change `dataset["sync"]` or `updated_at`, does not call `_sync_dataset_demands` for a settings change, and does not show `"Dataset sync settings saved."` — for both default (`today`) and `fixed_date` sync configs.
- [x] `dataset_sync_end_mode` and `dataset_create_end_mode` retain label `.value`s in Python (`"Today (sliding)"`, `"Fixed date"`), do not change `.value` when their Bokeh models are constructed or re-rendered, and genuine user changes to `dataset_sync_end_mode` (`"Fixed date"` then selecting a date, and switching back to `"Today (sliding)"`) persist the correct `window_end_mode` / `window_end_date` exactly once per user change.
- [x] Re-entrant `refresh()` calls issued from inside a render callback (e.g. a widget watcher or monkeypatched nested call during `_render`) never execute a nested `_render` body and never leave `self.page_selector` detached from `shell._document` or pointing at a widget outside `self._view.objects`. Top-level `_render` exceptions still propagate normally and `_on_page_change` rollback on a forced `_render` exception restores previous page and shows the error banner.
- [x] With a real Bokeh `Document` (not `SmokeDocument`), after navigating Dashboards -> Datasets and opening a dataset detail and rendering through the live document: `shell.page_selector` Bokeh model is attached to the document, present in the `_view` model tree, has non-empty Panel `_callbacks` for `value`, and applying an incoming Bokeh `ModelChangedEvent` / `apply_json_patch` on that model's `value` (e.g. to `"users"` and back to `"dashboards"`) updates `shell._selected_page`, calls `_save_ui` (persisting `ui.page`), and renders the target page.
- [x] Across repeated detail open / close and multi-page switches on a live session, zero uncaught browser JS exceptions or `DeserializationError`s occur, and `shell._selected_page`, `shell.page_selector.value`, attached Bokeh `Select` model `.value`, and the visible DOM `<select>` label all agree after every switch (without any page reload).
- [x] Ticket 052 tests (non-blocking switch to Datasets, preview check epoch invalidation, `_on_page_change` error rollback and banner) and existing dataset sync create/detail persistence tests continue to pass unmodified or with only label-contract-preserving expectations intact.
- [x] Full dashboard CI script `scripts/check_dashboard.ps1` passes.

## Tests to add

1. Real-`Document` render regression tests (in `dashboard/tests/test_dashboard_workspace.py` or a new focused module alongside smoke tests):
   - Use a real `bokeh.document.Document` with `root` attached via Panel's server session/document model path (same pattern Panel uses for `add_root`/`state._views` so `_apply_update` runs `_get_objects` and `_cleanup`) — not `SmokeDocument`.
   - Open a dataset detail (both default `today` and preconfigured `fixed_date` sync with `window_end_date` set). Assert sync dict, `updated_at`, `store.mutate` count for sync, and notices are untouched by opening/rendering the detail.
   - Simulate incoming page dropdown changes via Bokeh model property change on the attached `page_selector` model (or `doc.apply_json_patch` of a `ModelChanged` patch for that model id, running inside the session context/thread pool as in production). Assert navigation to `"users"` / `"dashboards"` / `"datasources"` succeeds repeatedly after opening and closing dataset details, and persisted `ui.page` follows.
2. `_save_dataset_sync` no-op test: calling `_save_dataset_sync` with values equal to current normalized sync produces no state mutation, no `refresh()`, no notice; changing a value saves once; genuine end-mode transitions still require/validate `window_end_date` as before.
3. Non-reentrancy test: trigger `shell.refresh()` from inside a watcher during `_render`; assert max concurrent `_render` depth is 1, at most one trailing render runs after outer completion, outer exceptions still propagate, and `_on_page_change` rollback on a forced `_render` exception restores previous page + error banner with persistent `page_selector` attached.
4. Keep all existing tests at `test_dashboard_workspace.py:3815-3940` (create/detail sync persistence) and ticket 052 tests passing without weakening assertions.

## Files likely touched

- `dashboard/transducer_dashboard/workspace_datasets.py`
- `dashboard/transducer_dashboard/workspace.py`
- `dashboard/transducer_dashboard/workspace_common.py`
- `dashboard/tests/test_dashboard_workspace.py` (and/or `dashboard/tests/test_dashboard_smoke.py` or a focused new test module)
- `docs/dashboard.md` (only if a user-facing behavior note needs clarifying; no config/schema change expected)

## Implementation notes

- `dashboard/transducer_dashboard/workspace_datasets.py`:
  - Both `dataset_create_end_mode` and `dataset_sync_end_mode` now pass
    `options=list(DATASET_END_MODE_OPTIONS)` (labels `["Today (sliding)", "Fixed date"]`)
    with `value=_dataset_end_mode_label(...)`, so `value` is in `self.values` and
    `Select._process_param_change` never rewrites `self.value` during model build.
    Label <-> slug conversion stays at the handler boundary via
    `_dataset_end_mode_value` / `_dataset_end_mode_label`.
  - Added `_dataset_sync_is_unchanged(dataset_id, changes)`: runs
    `datasets.update_sync` against an isolated `deepcopy` probe, compares the
    resulting `sync` dict with `normalize_dataset_sync(current.get("sync"))`
    (ignoring probe `updated_at`), and catches `(DatasetError, StateError)` to
    return `False` so invalid writes still go through `store.mutate` for normal
    validation/error reporting. `_save_dataset_sync` checks it after the
    `_dataset_sync_pending` and `_require_active_session` guards and returns
    before `store.mutate`, `_sync_dataset_demands`, `refresh()`, and notices.
- `dashboard/transducer_dashboard/workspace.py`:
  - `DashboardShell.__init__` initializes `self._render_depth = 0` and
    `self._render_queued = False`.
  - `_render` defers nested calls (`_render_depth > 0` -> `_render_queued = True`,
    return); top-level `_render` sets depth `1`, runs `_render_once()` (the
    previous `_render` body moved unchanged, still including
    `_capture_render_caches` / `_restore_render_caches`, the single
    `self._view.objects = objects` swap, and `_schedule_dataset_preview_checks`),
    clears `_render_queued` and re-raises on exception (`finally` resets
    `_render_depth = 0`), and runs at most one clean trailing `self._render()`
    on success when `_render_queued` was set.
- `dashboard/transducer_dashboard/workspace_common.py`:
  - `_render_header` creates `self.header`, `self.header_bar`, `self.header_left`,
    `self.page_selector` (one `param.watch(self._on_page_change, "value")`),
    `self.header_center`, and `self.header_right` once when uninitialized
    (all pre-initialized to `None` in `__init__`), and on subsequent renders
    updates `page_selector.options`, `page_selector.value` (only when changed;
    `_on_page_change` early-returns because value equals `_selected_page`),
    `header_center.object`, and `header_right.object` only when changed, with
    byte-identical HTML strings and layout parameters.
  - `_on_page_change` (including rollback and error banner), `_save_ui`,
    `select_dataset` / `_open_dataset` non-blocking behavior, and ticket 052
    preview probe scheduling/epoch invalidation are unchanged.
- `dashboard/tests/test_dashboard_workspace.py`:
  - Added `_real_document_session` context manager mounting `shell._view` on a
    real `bokeh.document.Document` via `get_root(doc)` + `doc.add_root(root)`
    under `set_curdoc(doc)` with full teardown cleanup, plus helpers to locate
    attached header `Select` Bokeh models and deliver real incoming
    `ModelChanged` patches via `doc.apply_json_patch`.
  - Added 5 regression tests (4 functions, one parametrized over `today` /
    `fixed_date`) covering pure-view detail open on a real `Document`,
    browser-patch navigation round trips, label-preserving genuine end-mode
    edits persisting exactly once, `_save_dataset_sync` no-op / partial-frame
    no-op / invalid-write fall-through, non-reentrant `_render` coalescing,
    exception propagation, and `_on_page_change` rollback + error banner with
    the persistent attached `page_selector`.
  - Existing tests (including ticket 052 and lines 3815-3940 sync persistence
    tests) are unmodified (`385` insertions, `0` deletions).
- `docs/dashboard.md`: noted that re-saving unchanged sync settings is a no-op
  and opening a dataset detail never changes sync settings.
- Non-goals respected: no Bokeh/Panel internal monkeypatching in application
  code, no `update_sync`/schema changes, no global `param.watch` or
  `ModelChanged` suppression.

## Evidence

- Pre-fix verification: each of the 5 new tests was run against unfixed `HEAD`
  source files (restored in a `try/finally`) and failed, and all pass on the
  fixed code.
- `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\check_dashboard.ps1`
  exit `0`: ruff critical rules clean, ruff contract/smoke tests clean, mypy on
  8 source modules clean, `735 passed` (730 baseline + 5 new tests; documented
  `test_dev_fixtures.py` exclusion) with zero existing test modifications.
- Live verification against `create_app` (real uvicorn server + state on disk +
  headless Chrome driven over CDP with real DOM `<select>` / `<button>` events
  and BokehJS WebSocket patches), seeded with 5 datasets including `today`
  (`Dataset 0`) and `fixed_date` `2026-09-02` (`Dataset 1`):
  - All 41 assertions passed. Switching Dashboards -> Datasets, waiting for
    preview probes, and opening `Dataset 0` detail left `sync` and `updated_at`
    unchanged, emitted no `"Dataset sync settings saved."` notice, and kept
    `dataset_sync_end_mode` Python value and DOM value at `"Today (sliding)"`.
  - Across 7 multi-page switches (Users / API Endpoints / Dashboards / Datasets)
    interleaved with detail opens, `"Back to datasets"` closes, and fresh row
    opens, `shell._selected_page`, `shell.page_selector.value`, attached Bokeh
    model `.value` (`p1022`, `m.document === Bokeh.documents[0]`, non-empty
    `_callbacks`), DOM `<select>` value and label, and persisted `ui.page` all
    agreed after every step without any page reload.
  - Opening `Dataset 1` detail showed `"Fixed date"` in Python and DOM and
    preserved `window_end_mode="fixed_date"`, `window_end_date="2026-09-02"`,
    and `updated_at` unchanged.
  - Genuine browser changes to `end_mode` persisted correctly:
    `"Fixed date"` -> `"Today (sliding)"` saved `window_end_mode="today"`,
    `window_end_date=None`; switching back to `"Fixed date"` and setting end
    date via BokehJS model value saved `window_end_mode="fixed_date"`,
    `window_end_date="2026-09-03"`. Selector stayed attached and healthy after
    both saves, and navigation to Users/Dashboards still worked.
  - `Page.reload` kept the session logged in, restored persisted `Dashboards`,
    and switching to Datasets -> opening detail -> Users worked without reload.
  - Zero uncaught JS exceptions (`Runtime.exceptionThrown` list empty) and zero
    `DeserializationError` console errors across the entire session (only
    pre-existing stylesheet CSP console entries and benign `reference
    already known` BokehJS warnings). All temporary Chrome/uvicorn processes and
    temp directories were cleaned up.

## Closure notes

- Closed 2026-12-30. All 7 acceptance criteria verified; dataset sync state
  schema, `datasets.update_sync` validation/semantics, ticket 052 non-blocking
  Datasets switch and preview probe behavior, and `_on_page_change` rollback
  with error banner are unchanged.
- Pre-commit `@reviewer` subagent could not run because the environment's free
  usage quota was exhausted (`Free usage limit reached`); replaced with manual
  self-review of the full source/test diff, edge-case checks, full CI, and live
  Chrome CDP verification above.
