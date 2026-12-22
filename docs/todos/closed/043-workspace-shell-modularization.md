# 043 - Workspace shell modularization

- Status: closed
- Priority: high
- Owner: agent
- Related: `docs/todos/open/041-dashboard-ui-design-system-pass.md`, `docs/todos/open/042-dashboard-action-feedback-and-form-clarity.md`, `dashboard/transducer_dashboard/workspace.py`, `dashboard/tests/`

## Goal

Reduce frontend change risk by splitting the monolithic `DashboardShell` into feature-scoped modules with typed view state, without changing user-visible behavior.

## Scope

- Refactor `dashboard/transducer_dashboard/workspace.py` into smaller modules organized by responsibility, for example:
  - shell/orchestration and shared state loading/persistence,
  - scenes/dashboard canvas page,
  - datasets page,
  - connections/API endpoints page,
  - users page,
  - shared UI components/helpers (status/notice/table/form helpers).
- Introduce typed per-page view-state objects/dataclasses for selected IDs, drafts, pending actions, modal/widget state, and notices.
- Keep `DashboardShell` as the composition/orchestration entry point used by `panel_app.py` unless a small compatibility wrapper is clearer.
- Preserve existing routes, Panel mount behavior, state schema, and feature behavior.
- Update/add tests to target extracted pure helpers/view-model builders where possible, while keeping existing workspace behavior tests passing.

## Non-goals

- No new user-facing features.
- No state schema migration.
- No React rewrite or Panel replacement.
- No backend API changes.

## Design questions / assumptions

- This should be behavior-preserving; tickets 037-040 and 041-042 may land before/after but should avoid broad conflicts by using extracted modules.
- Panel widget object identity is currently important in some flows; refactor must not accidentally recreate widgets in ways that break callbacks/selection.
- Existing tests may be tightly coupled to `workspace.py`; minimal compatibility exports/shims are acceptable during the split.

## Acceptance criteria

- [x] `workspace.py` is reduced to a thin compatibility/orchestration module or a substantially smaller shell module.
- [x] Scenes, datasets, connections, and users UI logic live in separate modules with clear boundaries.
- [x] Shared view-state is represented by typed structures rather than ad hoc undeclared attributes where practical.
- [x] Existing dashboard tests pass with no user-visible behavior changes.
- [x] New/updated tests cover extracted pure helpers or page-state transitions.

## Evidence

- Reviewed the split `DashboardShell` composition in `dashboard/transducer_dashboard/workspace.py` and extracted modules (`workspace_state.py`, `workspace_common.py`, `workspace_charts.py`, `workspace_scenes.py`, `workspace_settings.py`, `workspace_datasources.py`, `workspace_users.py`, `workspace_datasets.py`), plus `panel_app.py`, `docs/dashboard.md`, `dashboard/tests/test_dashboard_workspace.py`, and `dashboard/tests/test_dashboard_workspace_modules.py`.
- `workspace.py` reduced from 7,048 lines to 600 lines of composition/orchestration, typed-state initialization, `_load`/`_save_ui`/`_render`, compat `__all__` (53 exports), and `secrets` monkeypatch import. Feature mixins hold the page/UI logic with clear boundaries (scenes, datasets, datasources/connections, users, settings, common helpers, charts).
- AST parity check against `HEAD:dashboard/transducer_dashboard/workspace.py`: all 238 methods preserved (233 AST-identical; no duplicates, no `super()` calls, no missing globals); the 5 intentional changes are `__init__` (adds `ShellViewState` backing), `_load` (`coerce_page` helper), `_notify` (`NoticeState.next()`), `_pending_button` (`pending_button_guard` helper), and `_render_chart` (`_bokeh_chart_view` indirection preserving the `workspace.bokeh_chart_view` monkeypatch seam). All 31 original module-level constants are AST-identical.
- Typed view state: `ShellViewState` aggregates 7 dataclasses with 60 fields; `ViewStateMixin` exposes 60 1:1 property aliases for historical shell attribute names, preserving object identity/assignment semantics and mutable containers. `__init__` assigns the same 126 attributes as the original plus `_view_state`.
- Compatibility verified for `panel_app.py` (`DashboardShell(...).view`) and existing tests: all imported helpers/constants and both monkeypatch seams (`transducer_dashboard.workspace.secrets.token_hex`, `transducer_dashboard.workspace.bokeh_chart_view`) resolve correctly.
- New `dashboard/tests/test_dashboard_workspace_modules.py` adds 20 test functions (24 collected cases) covering composition/exports, typed state/dataclasses/mixin properties, `pending_button_guard`, dataset date/end-mode helpers, common option/tag/JSON helpers, datasource path/secret/redaction/id helpers, dataset row-matching helpers, and scene settings signature helpers. No plaintext secret leakage introduced; no user-visible behavior change and no `docs/dashboard.md` drift required.
- Validation (repo venv, Panel 1.10.0): `.venv\Scripts\python -m pytest dashboard/tests/test_dashboard_workspace_modules.py dashboard/tests/test_dashboard_workspace.py dashboard/tests/test_dashboard_ui_tokens.py dashboard/tests/test_dashboard_datasets.py -q --disable-warnings --tb=line` → `251 passed`; `.venv\Scripts\python -m pytest dashboard/tests -q --disable-warnings --tb=line` → `559 passed, 2 failed`. The 2 failures are pre-existing unrelated `test_dev_fixtures.py` signature drift (`Session(label=...)` / `DashboardSettings` missing `read_api_token`), with `dev_fixtures.py`, `auth.py`, and `settings.py` untouched by this change.

## Files likely touched

- `dashboard/transducer_dashboard/workspace.py`
- `dashboard/transducer_dashboard/panel_app.py`
- `dashboard/transducer_dashboard/` (new workspace/page modules)
- `dashboard/tests/test_dashboard_workspace.py`
- `dashboard/tests/` (new focused unit tests)
