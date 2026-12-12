# 004 - Dataset operations sub-page

- Status: closed
- Priority: high
- Owner: unassigned
- Related: `002-datasets-state-domain.md`, `003-datasets-list-page.md`

## Goal

Provide a dataset operations sub-page where a user can define the subset of the main data-block for a selected dataset.

## Scope

- Sub-page opened by clicking a dataset row on the Datasets page.
- Show dataset name and editable metadata (at minimum name).
- Show ordered list of operations for the dataset.
- Support add/edit/remove/reorder operations.
- Persist changes to dashboard state using dataset domain functions.
- Provide back navigation to the Datasets list.
- Validate operations before save/apply.

## Non-goals

- No SQL editor / arbitrary code execution.
- No cross-dataset joins/composition in v1.
- No background materialization jobs.
- No figure-to-dataset binding.

## Design decisions (from user)

- Three operation types available to start:
  1. **Column filter** — user picks a field. `CrossSelector` with Include and Exclude groups. All unique field values start in Include; user can move values to Exclude.
  2. **Date range** — range filter for date/time data (RangeSlider-style control; use Panel date range slider widget appropriate for timestamps).
  3. **Value range** — range filter for numeric data (`RangeSlider`).
- Operations are ANDed in order.
- Edits save immediately.
- Add dataset creates a default-named dataset and opens it.

## Proposed UI/behavior

- **Column filter**
  - Field selector (column).
  - `CrossSelector` showing Include/Exclude groups; all unique values for the selected field start in Include.
  - Moving values to Exclude removes them from the subset.
  - Stored as: `{type:"column_filter", field, include:[...], exclude:[...]}` (exact shape finalized in ticket 002).
- **Date range**
  - Field selector (default/initial `ts`).
  - Date/time range slider.
  - Stored as: `{type:"date_range", field, start, end}`.
- **Value range**
  - Field selector (default/initial `value`).
  - Numeric `RangeSlider`.
  - Stored as: `{type:"value_range", field, min, max}`.

## Design decisions (details confirmed)

- **Column filter fields:** include all potential fields for now (all exposed reading columns available from the export/source query; e.g. location/location_id, serial/serial_number, channel/channel_no, identification, unit, data_kind, series_id, file_id, ts, value, etc.).
- **Date range field:** `ts`.
- **Value range field:** `value`.
- **CrossSelector value source:** options come from read API distinct values for the chosen field. Needs a data source/client method (may use existing endpoints where possible, or a bounded distinct-values probe/query).
- **Range bounds:** initial min/max come from data range for the selected field; define fallback when unavailable.
- **Preview/count:** show matching row count/status needed for CSV export eligibility (10k threshold, capped probe with current API). Optional small preview table can follow.

## Acceptance criteria

- [x] Clicking a dataset row opens its operations sub-page.
- [x] Sub-page shows dataset name and ordered operations.
- [x] User can add a Column filter (CrossSelector include/exclude) and a Range filter (RangeSlider).
- [x] User can edit, remove, and reorder operations.
- [x] Invalid operations are blocked with clear feedback.
- [x] Operation count updates after changes.
- [x] Back navigation returns to Datasets list and preserves changes.
- [x] State persists across reload.

## Files likely touched

- `dashboard/transducer_dashboard/datasets_page.py` (new)
- `dashboard/transducer_dashboard/datasets.py`
- `dashboard/transducer_dashboard/state.py`
- `dashboard/transducer_dashboard/read_client.py` (if distinct values/preview needed)
- `dashboard/transducer_dashboard/workspace.py` / shell
- `dashboard/tests/test_dashboard_datasets.py`
- `dashboard/tests/test_dashboard_workspace.py` (or new page tests)
- `docs/dashboard.md`
