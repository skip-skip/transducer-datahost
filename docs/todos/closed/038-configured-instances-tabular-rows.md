# 038 - Configured instances tabular row display

- Status: closed
- Completed: 2026-12-22
- Priority: medium
- Owner: unassigned
- Related: `docs/todos/closed/027-dashboard-instances-simplified-view.md`, `docs/todos/closed/028-instance-modal-credential-fields.md`, `docs/todos/open/039-api-instance-reference-count.md`, `docs/todos/closed/040-configured-instances-no-collapse.md`, `docs/dashboard.md`

## Goal

Update the Configured instances display to use a tabular row layout consistent with the Datasets page list rows, instead of the current single full-width clickable button per instance.

## Scope

- Replace the current one-full-width-button-per-instance rendering in the Instances view with a header row plus column-aligned instance rows, matching the Datasets page pattern (`_render_dataset_list_header` / `_render_dataset_row`).
- Keep the clickable instance name as the control that opens the instance modal; other columns are read-only display values.
- Columns should include, at minimum:
  - instance name (clickable),
  - template name/id or standalone,
  - connection check status,
  - last attempted connection,
  - missing required credential bindings (redacted field names only),
  - references count (ticket 039; render a placeholder/zero until that data is available if implemented separately).
- Use the same visual conventions as the Datasets page rows: fixed column widths, muted secondary text, row dividers, and stretch-width layout.
- Preserve the searchable template selector and **Add instance** button above the table.
- Preserve owner-only access and write-only credential handling.
- Add/update tests for header/column rendering, row values, row-click behavior, and empty state.

## Non-goals

- No reintroduction of per-row lifecycle actions (Validate/Test/Status/Runs/Enable/Disable/Delete) or advanced editor controls removed in ticket 027.
- No per-source overrides or manual demand controls.
- No secret values or credential payloads in row text, notices, or logs.
- No change to template view layout.
- No removal of the Configured instances pane title/container (collapse removal is ticket 040).

## Design questions / assumptions

- The Datasets page header/row helper pattern (`pn.Row` with fixed-width children and shared styles) is the canonical style to mirror.
- Click events are still implemented with `pn.widgets.Button` for the instance name because Panel panes/rows do not expose click events.
- Status values continue to come from the admin list response (`status.last_test_ok`, `status.last_test_at`); no per-row `datasource_runs()` calls.
- Missing credential bindings are still derived from template required fields and instance bindings, rendered as redacted field names only.

## Acceptance criteria

- [x] Configured instances render a tabular header and column-aligned rows consistent with the Datasets page rows.
- [x] Instance name is a clickable control that opens the same modal prefilled from that instance.
- [x] Rows show template, connection status, last attempted connection, and redacted missing binding field names.
- [x] Rows include a references column (ticket 039 data when available; no secret or unrelated demand controls).
- [x] Template selector and Add instance button remain above the table.
- [x] No removed lifecycle/advanced-editor controls are reintroduced.
- [x] Tests cover header/columns, row values, row-click edit, empty state, and redacted output.

## Files likely touched

- `dashboard/transducer_dashboard/workspace.py`
- `dashboard/tests/test_dashboard_workspace.py`
- `docs/dashboard.md`

## Evidence

- Added `_render_instance_list_header()` and `_render_instance_row()` in `dashboard/transducer_dashboard/workspace.py` (`_render_instance_views`), mirroring the Datasets page header/row pattern (`pn.Row`, fixed column widths 220/190/110/220/280/70, muted secondary text, row dividers, `stretch_width`).
- Header columns: `Name`, `Template`, `Connection`, `Last attempted`, `Missing bindings`, `Refs`; the header remains in the empty state alongside the dashed No configured instances message, template selector, and Add instance button.
- Only the instance name is a `pn.widgets.Button` (`button_type="light"`, `width=220`) whose `on_click` calls `_ds_open_instance_row(record)` to open the same prefilled modal; all other cells are read-only `pn.pane.HTML`.
- Connection status derives from `status.last_test_ok` (green healthy / red failed / muted not checked) and `status.last_test_at` (else never); no per-row `datasource_runs()` calls. Missing bindings render redacted required field names only (or an em dash); `Refs` is a `0` placeholder until ticket 039.
- All dynamic HTML cell text is `html.escape`-d; credential refs/payloads and secret values are never rendered, and no per-row lifecycle/advanced-editor controls were reintroduced. Owner-only gating and write-only credential handling are unchanged.
- Added/updated tests in `dashboard/tests/test_dashboard_workspace.py` for header/column widths and alignment, read-only secondary cells, row values, name-click modal edit, standalone row edit, empty state, owner-only minimality, pane non-collapse (040), and redacted/no-secret output.
- Updated `docs/dashboard.md` to describe the tabular columns, name-only click target, `Refs` placeholder, and empty-state header.
- Validation: `.venv\Scripts\python -m pytest dashboard/tests/test_dashboard_workspace.py -q` (196 passed); `.venv\Scripts\python -m pytest dashboard/tests -q --disable-warnings --tb=line` (512 passed, 2 pre-existing unrelated failures in `test_dev_fixtures.py` from `Session.__init__`/`DashboardSettings.__init__` signature drift in `dev_fixtures.py`); ad-hoc Panel 1.10.0 check confirmed HTML escaping of hostile template/status/field values and absence of secret values.
