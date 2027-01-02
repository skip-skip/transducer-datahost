# 061 - Link dashboard figures to datasets

- Status: open
- Priority: medium
- Owner: unassigned
- Related: `dashboard/transducer_dashboard/state.py`, `dashboard/transducer_dashboard/scenes.py`, `dashboard/transducer_dashboard/workspace_settings.py`, `dashboard/transducer_dashboard/workspace_scenes.py`, `dashboard/transducer_dashboard/chart_sources.py`, `dashboard/transducer_dashboard/datasets.py`, `dashboard/tests/test_dashboard_state.py`, `dashboard/tests/test_dashboard_workspace.py`

## Goal

Make dashboard figures reference a Dataset definition instead of storing figure-level aggregation/window settings.

## Scope

- Add dataset linkage to figure state (`dataset_id`) and migrate existing state.
- Replace figure settings Start date / End date / Aggregation method with Dataset selection.
- Drive chart query window/aggregation from selected dataset sync settings.
- Handle missing/deleted dataset selections safely (clear selection / prompt user).
- Update tests for new figure schema and settings UI.

## Non-goals

- No changes to dataset sync/export semantics beyond what is needed for figure linkage.
- No new chart data endpoints.
- No redesign of dataset operations editor.

## Acceptance criteria

- [ ] Figure settings show Dataset selection and no Start date / End date / Aggregation method controls.
- [ ] Saving/publishing a figure persists selected dataset linkage.
- [ ] Chart rendering uses dataset-defined window/aggregation (not per-figure start/end/aggregation).
- [ ] Existing state migrates without data loss; deleted dataset references do not break dashboard load.
- [ ] Focused dashboard tests pass.
