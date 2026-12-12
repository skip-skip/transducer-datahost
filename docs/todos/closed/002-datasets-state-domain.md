# 002 - Datasets state and domain model

- Status: closed
- Priority: high
- Owner: unassigned
- Related: `001-app-shell-page-selector.md`, `docs/data-model.md`

## Goal

Add a persisted dataset model to dashboard state and a pure-Python domain layer for dataset/operation CRUD.

## Scope

- Add additive state migration `v4 -> v5` (do not archive/reset existing v4 scenes).
- Extend state schema:
  - top-level `datasets: []`
  - `ui[label].page` default `"dashboards"`
  - `ui[label].selected_dataset_id` default `null`
- Add `dashboard/transducer_dashboard/datasets.py` with pure functions (patterned after `scenes.py`):
  - create/list/get/rename/delete dataset
  - add/update/delete/reorder operation
  - counts/helpers for operations and references
- Validate dataset/operation shapes in `state.py` / domain layer.
- Add tests for migration, validation, and domain operations.

## Non-goals

- No datasets UI (covered by tickets 003/004).
- No read-API schema or DB changes.
- No figure-to-dataset binding in this phase (reference counts remain 0).

## Design decisions (from user)

- Three operation types for v1:
  - **Column filter** — user picks a field. UI is an include/exclude CrossSelector. All unique field values start in `include`; user can move values to `exclude`.
  - **Date range** — RangeSlider-based date/time range filter.
  - **Value range** — RangeSlider-based numeric range filter.
- RangeSlider should accept either date or numeric data (implemented as the appropriate date vs numeric range widget/operation).
- Multiple operations are ANDed in order; edits save immediately.
- Figures will **not** bind to datasets yet; all reference counts are `0` for now.
- Download exports a **CSV** only when dataset is under a configured row-count limit; otherwise download is disabled.
- Datasets are shared in `state.json` (like scenes). "Add dataset" creates a default-named dataset and opens it.

## Proposed operation schema (draft)

Column filter (all unique values for `field` start in `include`):

```json
{
  "id": "op_...",
  "type": "column_filter",
  "field": "location",
  "include": ["MCMW-04", "MCMW-05"],
  "exclude": []
}
```

Date range:

```json
{
  "id": "op_...",
  "type": "date_range",
  "field": "ts",
  "start": "2026-01-01T00:00:00",
  "end": "2026-02-01T00:00:00"
}
```

Value range:

```json
{
  "id": "op_...",
  "type": "value_range",
  "field": "value",
  "min": 0.0,
  "max": 10.0
}
```

## Design questions / assumptions

- **Assumption:** "Data-block" means the full transducer readings data currently exposed by the read API (what charts query today). "Dataset" is a named saved subset definition over that data-block, not copied/materialized rows.
- **Column filter fields (confirmed):** include all potential fields for now. Initial candidate set should cover all exposed reading columns (e.g. `location`, `location_id`, `location_name`/location label as available, `serial`, `serial_number`, `channel`, `channel_no`, `identification`, `unit`, `data_kind`, `series_id`, `file_id`, `ts`, `value`, plus any other read-API reading fields). Final allowed list is the set of columns returned by the selected reading export/source query.
- **CrossSelector semantics:** stored as explicit `include`/`exclude` lists. UI shows two groups labeled Include/Exclude; all unique values for the selected field start in Include; moving values updates these lists.
- **Date range field (confirmed):** `ts` (reading timestamp).
- **Value range field (confirmed):** `value` (reading value).
- **Range bounds/defaults:** initial slider bounds come from data min/max (or configured window). Define behavior when bounds are unknown before data load.
- **References:** no dataset binding yet, so `count_references(...)` returns `0`.
- **CSV row-count limit (confirmed):** 10,000-row threshold. Use a capped probe with the current read API (e.g. request up to `limit + 1` rows / capped page probe) to determine whether export is allowed; disable download when result count exceeds 10k.

## Acceptance criteria

- [x] Existing v4 state file loads as v5 with scenes intact and `datasets` defaulting to empty.
- [x] New state validates `datasets` and UI page/selected dataset fields.
- [x] Dataset CRUD + operation CRUD/order functions are tested.
- [x] Operation validation accepts only the three v1 operation types and rejects unknown/malformed fields/values.
- [x] Reference count helper exists and returns `0` (no binding in this phase).
- [x] State migration/validation tests pass.

## Files likely touched

- `dashboard/transducer_dashboard/state.py`
- `dashboard/transducer_dashboard/datasets.py` (new)
- `dashboard/tests/test_dashboard_state.py`
- `dashboard/tests/test_dashboard_datasets.py` (new)
- `docs/data-model.md`
- `docs/dashboard.md`
