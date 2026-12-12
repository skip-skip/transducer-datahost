# 003 - Datasets list page

- Status: closed
- Priority: high
- Owner: unassigned
- Related: `001-app-shell-page-selector.md`, `002-datasets-state-domain.md`

## Goal

Add the top-level `Datasets` page showing defined datasets and actions to manage them.

## Scope

- Top-level Datasets page content when no dataset sub-page is selected.
- Show rows for each dataset with columns (left to right):
  - Dataset name
  - Number of operations
  - Number of references
  - Delete icon/button
  - Download icon/button
- Add "Add dataset" action.
- Clicking a dataset row opens the dataset operations sub-page (ticket 004).
- Delete uses a safe confirm interaction (two-click or modal), consistent with existing dashboard delete behavior.
- Download triggers CSV export for the dataset (ticket 005).

## Non-goals

- No dataset operation editor (ticket 004).
- No advanced filtering/sorting/pagination of datasets unless needed.
- No bulk operations.
- No figure-to-dataset binding (reference counts will show `0` in this phase).

## Design decisions (from user)

- References are not wired to figures yet; reference count displays `0` for all datasets for now.
- Download exports CSV.

## Design questions / assumptions

- **Assumption:** row click navigates to sub-page except when delete/download controls are clicked.
- **Assumption:** "Add dataset" creates a default-named dataset (e.g. `Dataset 1`) and optionally opens it. Confirm preferred behavior.
- **Question:** since references are always 0 for now, delete can be a normal confirm-delete. When binding is added later, should delete be blocked when references > 0?
- **Question:** should the list show created/updated timestamps? Not requested; default is no.

## Acceptance criteria

- [x] Datasets page displays dataset rows with required columns in the specified order.
- [x] "Add dataset" creates a dataset and updates the list.
- [x] Operation count reflects dataset operations; reference count shows `0` for now.
- [x] Clicking a row opens that dataset's operations sub-page (placeholder detail view; full editor in ticket 004).
- [x] Delete control removes dataset only after confirmation.
- [x] Download control downloads a CSV for that dataset (definition/metadata CSV for now; matching-row export + 10k cap enforced in ticket 005).
- [x] Empty state is shown when no datasets exist.

## Files likely touched

- `dashboard/transducer_dashboard/workspace.py` or new `dashboard/transducer_dashboard/datasets_page.py`
- `dashboard/transducer_dashboard/datasets.py`
- `dashboard/transducer_dashboard/state.py`
- `dashboard/tests/test_dashboard_workspace.py` (or new datasets page tests)
- `docs/dashboard.md`
