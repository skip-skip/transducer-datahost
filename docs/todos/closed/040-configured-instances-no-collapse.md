# 040 - Remove Configured instances pane collapse

- Status: closed
- Completed: 2026-12-22
- Priority: low
- Owner: unassigned
- Related: `docs/todos/closed/027-dashboard-instances-simplified-view.md`, `docs/todos/open/038-configured-instances-tabular-rows.md`, `docs/dashboard.md`

## Goal

Remove the collapse affordance from the **Configured instances** pane so it is always expanded.

## Scope

- Update the Configured instances container in the Instances view so it cannot be collapsed or expanded by the user.
- Keep the pane title, header text, template selector, Add instance button, and instance rows unchanged aside from removing the collapse control/state.
- Remove any local state/parameter watches or tests that assume the pane can be collapsed.
- If the container is a `pn.Card`, disable its collapse header/control (for example with the appropriate Panel configuration) rather than relying on a hidden toggle; if a plain container is sufficient, use it while preserving the title/visual styling.
- Add/update tests asserting the Configured instances pane is always visible and has no collapse control.

## Non-goals

- No removal of the Instances section itself.
- No change to Templates view collapse/accordion behavior.
- No layout changes beyond what is needed to remove the Configured instances collapse affordance (tabular row redesign is ticket 038).
- No secret or credential behavior changes.

## Design questions / assumptions

- The Instances view has only one main section, so a collapse control adds no value.
- Existing instance rows and Add flow must remain accessible without extra interaction.
- Panel version constraints in `dashboard/pyproject.toml` should be respected; avoid APIs incompatible with supported Panel versions.

## Acceptance criteria

- [x] Configured instances pane is always expanded and has no user-facing collapse/expand control.
- [x] Title, header text, template selector, Add instance button, and rows remain present.
- [x] No collapse-related state or watcher remains for this pane.
- [x] Tests verify the pane is visible and not collapsible.

## Files likely touched

- `dashboard/transducer_dashboard/workspace.py`
- `dashboard/tests/test_dashboard_workspace.py`
- `docs/dashboard.md`

## Evidence

- Set `collapsible=False` and `collapsed=False` on the `Configured instances` `pn.Card` in `dashboard/transducer_dashboard/workspace.py` (`_render_instances`); title, header text, template selector, Add instance button, and instance rows are unchanged.
- No collapse-related shell state or parameter watchers were added for this pane; existing scenes-tray and settings-card collapse behavior is untouched.
- Added `test_configured_instances_pane_is_always_expanded_without_collapse_control` in `dashboard/tests/test_dashboard_workspace.py`: verifies the pane is visible, `collapsible=False`, `collapsed=False`, Bokeh Card model has `collapsible=False`/`collapsed=False`/`hide_header=False`, no `DashboardShell` watchers on the pane or instance-collapse shell state, and that title, header text, template search, Add instance button, and instance rows remain present.
- Updated `docs/dashboard.md` to state that the Configured instances pane is always expanded and has no collapse/expand control.
- Validation: `.venv\Scripts\python -m pytest dashboard/tests/test_dashboard_workspace.py -q` (194 passed); Panel 1.10.0 (per `dashboard/pyproject.toml`, `panel>=1.5,<2`) supports `Card.collapsible` and `Card.collapsed` with Bokeh's collapse-button guard.
