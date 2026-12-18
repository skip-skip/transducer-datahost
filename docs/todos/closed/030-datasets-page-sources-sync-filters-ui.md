# 030 - Datasets page Sources/Sync/Filters UI

- Status: closed
- Priority: high
- Owner: unassigned
- Related: `docs/dashboard.md`, `docs/todos/closed/019-dataset-demand-ui-api-scheduler-visibility.md`, `docs/todos/open/029-dataset-state-sources-sync-model.md`, `docs/todos/open/031-infer-dataset-source-demands-sync-api.md`

## Goal

Redesign the Dataset detail page so users configure dataset pull demand through Sources and Sync settings, with existing Filters applied last as downstream canonical-data operations.

## Scope

- Update `dashboard/transducer_dashboard/workspace.py` dataset detail UI to three ordered sections:
  1. **Sources** (top)
  2. **Sync Settings**
  3. **Filters** (bottom)
- **Sources** section:
  - Use `pn.widgets.MultiChoice` for API endpoint instances (extendable multi-select).
  - Options are runnable API endpoint instances from server-side admin API (`kind=instance`), labeled clearly (e.g. `name (config_id)`), value = instance `config_id`.
  - Empty selection is allowed and means no scheduled pulls for the dataset.
  - Show clear empty/help copy when no instances are available.
- **Sync Settings** section (universal across all selected sources for the dataset):
  - Refresh interval in hours (`IntInput`, min 1, step 1, 1-hour increments).
  - Aggregation method (`Select`: mean/min/max/count/sum/latest/none).
  - Aggregation window size (`IntInput`, min 1).
  - Aggregation window unit (`Select`: minute/hour/day).
- **Filters** section:
  - Keep existing dataset operation editor behavior (add/reorder/delete column filter, date range, value range; ANDed in order; immediate save).
  - Update copy to state filters are applied downstream to canonical DB/cache data after materialization.
- Remove manual dataset demand management UI from the Datasets page:
  - remove "Demand-driven API pulls" section/cards/controls.
  - remove create/update/enable/disable/delete demand form/actions and related notices.
  - do not expose demand IDs, capability pickers, or canonical filter JSON demand editor to users.
- Any editor can make dataset changes (including Sources/Sync) for now; keep authz server-side where applicable.
- Preserve dataset list/create/open/delete flow.

## Non-goals

- No per-source sync overrides.
- No manual demand CRUD/status editor.
- No upstream/pull-time filtering controls.
- No browser-direct admin API calls or secret exposure.
- No new datasource instance creation flow on this page.

## Design questions / assumptions

- Confirmed: any editor can make dataset changes for now.
- Confirmed: sync options apply universally to selected sources for a dataset.
- Confirmed: all filters remain downstream-only.
- Source capability is not user-selected (auto-picked in ticket 031).
- When admin API is unavailable, page should still render local dataset config; source options/sync-status messaging must be redacted and non-secret.

## Acceptance criteria

- [x] Dataset detail page shows Sources, Sync Settings, Filters in that order.
- [x] Sources uses a MultiChoice widget populated with API endpoint instances and persists selections to dataset config.
- [x] Sync settings expose refresh hours, aggregation method, window size, and window unit; values validate/persist.
- [x] Filters remain functional and are labeled/presented as downstream canonical filtering.
- [x] No manual dataset demand UI/controls are rendered on the Datasets page.
- [x] Editors can access and edit dataset Sources/Sync/Filters; owner behavior remains functional.
- [x] No secrets/credential payloads are rendered.
- [x] Tests cover render order/presence, MultiChoice persistence, sync validation, filter behavior, and absence of demand controls.

## Files likely touched

- `dashboard/transducer_dashboard/workspace.py`
- `dashboard/transducer_dashboard/admin_client.py` (only if source-option loading helper needed)
- `dashboard/tests/test_dashboard_workspace.py`
- `docs/dashboard.md`

## Notes

- Keep copy explicit: "Sources/Sync determine what is pulled/materialized; Filters narrow canonical data after materialization."
- Do not reintroduce a per-row frequency control on API Endpoints/Instances.
