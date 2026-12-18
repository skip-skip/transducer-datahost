# 034 - Datasets creation/detail UI for window/frame sync settings

- Status: closed
- Priority: high
- Owner: unassigned
- Related: `docs/dashboard.md`, `docs/todos/open/033-dataset-window-frame-sync-state-model.md`, `docs/todos/open/035-demand-window-frame-planner-scheduler.md`

## Goal

Expose dataset coverage window and aggregation frame controls in the Datasets frontend, including dataset creation.

## Scope

- Update dataset **creation** section/UI to capture sync settings at creation time (in addition to name), with defaults prefilled:
  - window length (days)
  - window end mode (`Today (sliding)` / `Fixed date`)
  - window end date (date picker/input; required+enabled only for Fixed date)
  - refresh interval (hours, 1-hour increments)
  - aggregation method
  - frame size
  - frame unit
- Update dataset **detail** “Sync Settings” section to show/edit the same fields (universal across selected sources):
  - Window length (days) (`IntInput`, min 1)
  - Window end (`Select`: Today (sliding) / Fixed date)
  - End date (date control, only active/required for Fixed date)
  - Refresh (hours) (`IntInput`, min 1, step 1)
  - Aggregation method (`Select`: mean/min/max/count/sum/latest/none)
  - Frame size (`IntInput`, min 1)
  - Frame unit (`Select`: minute/hour/day)
- Keep Sources -> Sync Settings -> Filters order; Filters remain downstream-only.
- Persist via dataset state helpers and trigger existing demand-sync flow (ticket 031 plumbing) with the new sync payload.
- Validate/guard invalid combos in UI (e.g., fixed date missing) with clear, non-secret errors.

## Non-goals

- No per-source window/frame overrides.
- No manual demand CRUD UI.
- No pull-time filter controls.
- No secret exposure.

## Design questions / assumptions

- Any editor may edit dataset settings (current behavior).
- “Today (sliding)” means the window end follows current data/time (sliding window).
- Fixed date is an exact day selected by the user.
- Frame is the aggregation bucket size within the window (default 1 hour).

## Acceptance criteria

- [x] Dataset creation flow includes window length/end (today or fixed date)/frame size+unit (and other sync params) and creates dataset with those values.
- [x] Dataset detail Sync Settings shows and persists window length/end mode/end date/frame size/frame unit.
- [x] Fixed-date mode requires a date; today mode does not require a date.
- [x] Sources -> Sync Settings -> Filters order preserved; no manual dataset demand controls added.
- [x] Tests cover create/detail render, persistence, validation, and mode switching.

## Files likely touched

- `dashboard/transducer_dashboard/workspace.py`
- `dashboard/transducer_dashboard/datasets.py` (if helper signature/defaults needed)
- `dashboard/tests/test_dashboard_datasets.py`
- `dashboard/tests/test_dashboard_workspace.py` (where feasible)
- `docs/dashboard.md`
