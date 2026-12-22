# 039 - API instance reference count

- Status: closed
- Completed: 2026-12-22
- Priority: medium
- Owner: unassigned
- Related: `docs/todos/closed/038-configured-instances-tabular-rows.md`, `docs/todos/closed/029-dataset-state-sources-sync-model.md`, `docs/dashboard.md`

## Goal

Show how many datasets reference each configured API instance in the Instances tabular display.

## Scope

- Compute a reference count per instance by counting active/current dataset state entries whose selected sources reference that instance.
- Use the canonical dataset/source IDs already used by the dashboard state model (for example dataset `sources` / source `target_source_id` or equivalent selected-source field), and avoid counting stale historical rows that are no longer present in state.
- If admin instance list data does not already include the count, compute it dashboard-side from the loaded state alongside the instance rows. Prefer a small helper in `dashboard/transducer_dashboard/datasets.py` if reusable, analogous to `datasets.count_references()` for dataset operations.
- Render the count in the Configured instances row column added by ticket 038. If ticket 038 lands first, wire the data into its references column; if implemented together, include both.
- Count only datasets that reference the instance as a selected source; filters remain downstream-only and do not affect reference counting.
- Keep the count read-only and non-secret; no instance names, credentials, or dataset demand details are exposed beyond what the current Instances view already shows.
- Add tests for zero, one, and multiple dataset references; unknown/stale source IDs; and consistency when a dataset source is removed.

## Non-goals

- No manual dataset demand CRUD or source override UI.
- No admin API schema change unless absolutely necessary; prefer dashboard-side computation from current state.
- No change to scheduler/planner semantics.
- No secret exposure or API calls per row beyond existing list/status data.

## Design questions / assumptions

- An instance corresponds to a datasource config id (`config_id`); dataset selected-source records that equal that id count as references.
- The count is a dashboard-state count, not a scheduler/cache run count.
- Deselecting a source from a dataset should immediately reduce the count on the next render.
- Standalone/migrated instances without a template id are counted the same way when their `config_id` is referenced.

## Acceptance criteria

- [x] A helper computes, for each instance config id, the number of current datasets that reference it as a selected source.
- [x] Configured instances rows display the count in a references column.
- [x] Counts are correct for zero, one, and multiple datasets; stale/unknown source ids do not inflate counts.
- [x] Removing a dataset source reduces the displayed count on rerender.
- [x] No new secret-bearing data is rendered, logged, or persisted.
- [x] Tests cover helper behavior and rendered row count.

## Files likely touched

- `dashboard/transducer_dashboard/datasets.py` (helper, if added)
- `dashboard/transducer_dashboard/workspace.py`
- `dashboard/tests/test_dashboard_datasets.py`
- `dashboard/tests/test_dashboard_workspace.py`
- `docs/dashboard.md`

## Evidence

- `dashboard/transducer_dashboard/datasets.py` adds `count_instance_references(state, instance_ids=None)`. It inspects only current `state["datasets"]` entries (no deleted/history/scheduler demand records), normalizes/filters non-empty string source ids, dedupes per dataset so one dataset contributes at most one reference per config id, seeds known `instance_ids` with zero counts, and ignores unknown/stale/malformed source ids when known ids are provided.
- `dashboard/transducer_dashboard/workspace.py` computes reference counts once per Instances render from `self._state` for the listed instance `config_id`s and passes `refs=` into `_render_instance_row`; the row renders the integer in the existing `Refs` column (no per-row API calls, no secret data).
- `dashboard/tests/test_dashboard_datasets.py` covers zero/one/multiple references, unknown/stale ids, downstream filter ops not affecting counts, removal/delete reducing counts, duplicate source entries counting once, and malformed/historical entries ignored.
- `dashboard/tests/test_dashboard_workspace.py` covers rendered `Refs` values for configured instances (including standalone/non-template instance), increase after dataset source selection, decrease after source removal/deselection, and stale unknown ids not displayed.
- Docs updated: `docs/dashboard.md` and `docs/ingestion.md` describe the `Refs` column as current dashboard-state dataset source references.
- Validation: `.venv\Scripts\python -m pytest dashboard/tests/test_dashboard_datasets.py dashboard/tests/test_dashboard_workspace.py -q` => `208 passed, 1308 warnings in 77.21s (0:01:17)` (existing Panel deprecation/user warnings).
