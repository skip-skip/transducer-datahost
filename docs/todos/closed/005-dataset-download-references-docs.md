# 005 - Dataset download, references, and docs

- Status: closed
- Priority: medium
- Owner: unassigned
- Related: `002-datasets-state-domain.md`, `003-datasets-list-page.md`, `004-dataset-operations-subpage.md`

## Goal

Complete dataset download/reference behavior and document the new multi-page datasets feature.

## Scope

- Implement download action for a dataset row: **download CSV**.
- Implement/confirm reference counting semantics shown on Datasets list.
- Update docs for state model, UI behavior, and roadmap/todo status.

## Non-goals

- No figure-to-dataset binding in this phase (all reference counts are `0`).
- No bulk export of all datasets.
- No new write API/DB storage.
- No background export job system unless explicitly requested.

## Design decisions (from user)

- Download should download a **CSV**.
- Only allow export for datasets that are **under a certain row length**. Otherwise keep download disabled.
- Do **not** add the ability to bind figures to a dataset yet.
- All reference counts will be `0` to start.

## Design decisions (details confirmed)

- **CSV content:** CSV contains matching reading rows (the subset of the data-block), not just the dataset definition.
- **Row source/grain:** use reading rows from the current read API (`/readings`) as the export source. Compile dataset operations into existing read-API filters where possible; apply any remaining operation constraints client-side only if necessary (document clearly). Existing API is paged and capped (`limit/offset`, server max rows).
- **Row-count limit:** 10,000 rows. Use a capped probe with the current API (e.g. fetch/probe up to 10,001 matching rows) to determine eligibility; if count > 10,000, disable download.
- **UX when disabled:** show disabled download button with reason/tooltip (e.g. "Dataset too large to export (>10,000 rows)").
- **Safety bounds:** even under limit, enforce bounded fetches, timeout/error handling, and respect API max-row caps.
- **Filename:** proposed `dataset-<name>-<timestamp>.csv`.
- **References:** `count_references()` returns `0` until a future ticket introduces dataset bindings. Delete does not need reference-blocking yet.

## Acceptance criteria

- [x] Download action produces a CSV for the selected dataset.
- [x] CSV contains rows matching the dataset operations (per confirmed data source).
- [x] Export respects agreed safety bounds (row/time/size limit) and surfaces errors clearly.
- [x] Reference count remains `0` and is documented as "no dataset binding yet".
- [x] Docs updated: `docs/dashboard.md`, `docs/data-model.md`, and roadmap/design docs as needed.
- [x] Ticket(s) moved to `closed/` when complete.

## Files likely touched

- `dashboard/transducer_dashboard/datasets_page.py`
- `dashboard/transducer_dashboard/datasets.py`
- `dashboard/transducer_dashboard/read_client.py` (CSV/export query support)
- `api/transducer_api/app.py` (only if a new export endpoint is chosen)
- `dashboard/tests/*`
- `docs/dashboard.md`
- `docs/data-model.md`
- `docs/roadmap.md`
- `docs/dashboard-panel-design.md`
