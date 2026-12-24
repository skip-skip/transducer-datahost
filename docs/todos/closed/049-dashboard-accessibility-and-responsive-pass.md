# 049 - Dashboard accessibility and responsive pass

- Status: closed (reviewed)
- Priority: medium
- Owner: unassigned
- Related: `docs/todos/open/041-dashboard-ui-design-system-pass.md`, `docs/todos/open/038-configured-instances-tabular-rows.md`, `docs/dashboard.md`, `dashboard/transducer_dashboard/workspace.py`, `dashboard/transducer_dashboard/grid.py`

## Goal

Make the dashboard usable by keyboard and on smaller screens for non-canvas workflows, with baseline accessibility semantics and contrast.

## Scope

- Add visible focus styles for interactive controls (buttons, inputs, row open actions, drawer toggles, modal controls).
- Ensure icon-only or ambiguous controls have accessible names/labels/tooltips where appropriate.
- Make table/list rows keyboard-operable (Enter/Space where row click opens detail/modal) and preserve semantic labeling.
- Improve non-canvas page responsiveness:
  - tables/lists scroll horizontally with readable sticky headers where feasible,
  - forms/modals fit viewport height with internal scroll,
  - header/filters/actions wrap without overlap.
- Keep the chart canvas behavior intact; canvas may remain fixed-width/horizontally scrollable, but surrounding controls must remain reachable.
- Add a lightweight accessibility checklist to dashboard docs/tests (manual checklist plus any automatable assertions).

## Non-goals

- No full WCAG 2.2 AA certification effort.
- No canvas interaction redesign for GridStack drag/resize semantics.
- No React rewrite.
- No visual redesign beyond accessibility/responsive fixes (see ticket 041).

## Design questions / assumptions

- Panel/Bokeh shadow DOM limits some styling; use supported hooks/wrappers and avoid brittle deep selectors where possible.
- Manual browser checks will still be needed for keyboard/focus behavior in Panel-rendered components.

## Acceptance criteria

- [x] Interactive controls have visible focus and accessible names/labels.
- [x] Dataset/instance rows can be opened by keyboard as well as pointer.
- [x] Datasets/Connections/Users pages are usable at narrow widths without hidden actions.
- [x] Modals remain usable on small viewport heights.
- [x] Canvas remains functional and unchanged in behavior.
- [x] Docs include an accessibility/responsive manual verification checklist.

## Closure notes (2026-12-23)

- Added shared visible keyboard-focus styling (`FOCUS_CSS`) and responsive/modal helpers (`RESPONSIVE_CSS`, `MODAL_CSS`, `scrollable_table()`, `row_open_button()`), and exported them from the workspace package.
- Made dataset/configured-instance row-open actions real keyboard-operable buttons with accessible descriptions; wrapped dataset/instance tables and detail filter-operation rows in horizontal-scroll containers; added responsive form-row wrapping.
- Added accessible names/descriptions for key non-canvas controls (page selector, canvas tool dial/options, scene/figure/legend/delete/retry actions, datasource/user admin actions) and kept modal actions reachable on small viewports via scrollable modal bodies.
- Kept GridStack/chart canvas behavior unchanged (no drag/resize/chart-rendering behavior changes; only control semantics/stylesheets).
- Added `dashboard/tests/test_dashboard_accessibility.py` (focus/modal CSS, row-open button behavior, scroll wrapper, dataset/instance row/modal/control contracts).
- Added manual accessibility/responsive checklist to `docs/dashboard.md`.
- Verification: `.venv\Scripts\python -m pytest dashboard/tests/test_dashboard_accessibility.py dashboard/tests/test_dashboard_workspace.py dashboard/tests/test_dashboard_workspace_modules.py -q --tb=short -W ignore` (226 passed) plus targeted accessibility/module runs during implementation; full-suite baseline unchanged (known pre-existing `dashboard/tests/test_dev_fixtures.py` signature-drift failures only).


## Files likely touched

- `dashboard/transducer_dashboard/workspace.py`
- `dashboard/transducer_dashboard/grid.py` (only if control semantics/styles need alignment)
- `dashboard/tests/test_dashboard_workspace.py`
- `docs/dashboard.md`
