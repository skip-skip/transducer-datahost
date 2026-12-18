# 029 - Dataset state model for sources and sync settings

- Status: closed
- Priority: high
- Owner: unassigned
- Related: `docs/dashboard.md`, `docs/ingestion.md`, `docs/todos/closed/019-dataset-demand-ui-api-scheduler-visibility.md`, `docs/todos/open/030-datasets-page-sources-sync-filters-ui.md`, `docs/todos/open/031-infer-dataset-source-demands-sync-api.md`

## Goal

Extend dataset configuration to be the source of truth for API pull demand by adding selected API sources and universal sync settings to the dashboard dataset model.

## Scope

- Bump dashboard state schema to v6 (additive migration from v5; v4->v6 path supported the same way existing migrations work).
- Extend dataset shape to include:
  - `sources`: ordered list of unique API endpoint instance `config_id` strings (may be empty).
  - `sync`: object with `enabled` (bool, default `true`), `refresh_interval_hours` (int >= 1, 1-hour increments), `aggregation_method` (`mean|min|max|count|sum|latest|none`), and `aggregation_window` (`{size:int>=1, unit:minute|hour|day}`).
- Keep existing `operations` (column/date/value filters) unchanged.
- Update `datasets.py` helpers/defaults (`create_dataset`, normalization/validation helpers, `update_sources`, `update_sync` or equivalent).
- Update state validation/normalization and migration defaults. Existing v5 datasets migrate with `sources: []` and a safe default sync (`enabled: true`, `refresh_interval_hours: 1`, `aggregation_method: "mean"`, `aggregation_window: {size: 1, unit: "hour"}`).
- Destructive reset of existing local dataset records is acceptable if needed for rollout simplicity, but migration must not corrupt unrelated scene/UI state.

## Non-goals

- No Datasets page UI changes beyond what is required for compatibility (UI is ticket 030).
- No admin API / DB demand table changes (ticket 031).
- No scheduler/planner behavior changes (ticket 032).
- No per-source sync overrides; sync settings are universal for all selected sources in a dataset.

## Design questions / assumptions

- Confirmed: existing operations/datasets may be destroyed during rollout if needed.
- Confirmed: all filters (including unmapped filters) remain downstream-only; they are not translated into pull planning in this model.
- `sources` stores datasource instance config IDs; capability selection is not stored in UI/state.
- A dataset with no sources is valid config and implies no scheduled pulls.

## Acceptance criteria

- [x] State version 6 loads/saves; v5 (and existing supported older) state migrates without losing scenes/UI.
- [x] Dataset validation accepts `sources` and `sync` with the allowed shapes/ranges/enums and rejects invalid values.
- [x] Migrated/default datasets include `sources: []` and default sync values.
- [x] Dataset helper APIs can create/update sources and sync settings while preserving operations and timestamps.
- [x] Tests cover migration, validation, defaults, and helper updates.

## Files likely touched

- `dashboard/transducer_dashboard/state.py`
- `dashboard/transducer_dashboard/datasets.py`
- `dashboard/tests/test_dashboard_workspace.py`
- `dashboard/tests/*datasets*/state*` (new or existing tests as appropriate)
- `docs/dashboard.md`

## Notes

- Keep state migrations additive and consistent with existing dashboard state migration style.
- Do not add secret-bearing fields to dataset config.
