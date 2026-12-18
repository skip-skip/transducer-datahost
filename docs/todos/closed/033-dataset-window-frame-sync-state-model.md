# 033 - Dataset window/frame sync state model

- Status: closed
- Priority: high
- Owner: unassigned
- Related: `docs/dashboard.md`, `docs/todos/closed/029-dataset-state-sources-sync-model.md`, `docs/todos/open/034-datasets-window-frame-ui.md`, `docs/todos/open/035-demand-window-frame-planner-scheduler.md`

## Goal

Extend dataset sync config so demand declares a coverage window (length in days + configurable end) and an aggregation frame (bucket size), replacing the ambiguous `aggregation_window` field.

## Scope

- Bump dashboard state schema to v7 (additive migration from v6; older supported migrations continue to chain). Destructive reset/migration of existing dataset records is acceptable if needed.
- Extend dataset `sync` shape (universal per dataset, applies to all selected sources):
  - `enabled`: bool (default `true`) (existing)
  - `refresh_interval_hours`: int >= 1 (existing)
  - `aggregation_method`: `mean|min|max|count|sum|latest|none` (existing)
  - `window_days`: int >= 1 (coverage window length, in days)
  - `window_end_mode`: `"today" | "fixed_date"`
  - `window_end_date`: `YYYY-MM-DD` string when `fixed_date`, else `null` (exact end day)
  - `frame`: `{size:int>=1, unit:"minute"|"hour"|"day"}` (aggregation bucket size; default `{size:1, unit:"hour"}`)
- Migration/defaults for existing v6 datasets:
  - `window_days: 1`, `window_end_mode: "today"`, `window_end_date: null`
  - `frame` = migrated from legacy `aggregation_window` (or default `{size:1,unit:"hour"}`)
  - remove/stop writing legacy `aggregation_window` in normalized state (compat read accepted during migration)
- Update `dashboard/transducer_dashboard/datasets.py`: defaults, normalization/validation, `create_dataset(...)`/sync helpers to accept and persist new fields; preserve `sources`/`operations` behavior.
- Update state migration/validation in `dashboard/transducer_dashboard/state.py`.

## Non-goals

- No ingest DB/admin API/scheduler changes (ticket 035).
- No UI layout changes beyond compatibility required by model (ticket 034).
- No per-source overrides.

## Design questions / assumptions

- Destructive migration/reset of existing datasets/demand rows is acceptable for rollout.
- “Today” end mode means a sliding window whose end advances as new data/time becomes available (exact boundary defined in ticket 035; recommended UTC hour-floor for deterministic scheduling).
- “Fixed date” means an exact calendar day end (recommended inclusive end-day semantics, defined in ticket 035).
- `frame` controls aggregation bucket size only; it is distinct from coverage window length.
- Filters remain downstream-only.

## Acceptance criteria

- [x] State v7 loads/saves; v6 migrates with defaults and legacy `aggregation_window -> frame` mapping without corrupting scenes/UI.
- [x] Dataset validation accepts/rejects window/frame fields (days>=1, valid end mode/date, frame size>=1/unit enum, fixed_date requires end_date).
- [x] `create_dataset`/sync helpers persist new fields and preserve sources/operations/timestamps.
- [x] Tests cover migration, defaults, validation, and helper updates.

## Files likely touched

- `dashboard/transducer_dashboard/state.py`
- `dashboard/transducer_dashboard/datasets.py`
- `dashboard/tests/test_dashboard_state.py`
- `dashboard/tests/test_dashboard_datasets.py`
- `docs/dashboard.md`
