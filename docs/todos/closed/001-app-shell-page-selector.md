# 001 - App shell page selector

- Status: closed
- Priority: high
- Owner: unassigned
- Related: `docs/dashboard.md`, `docs/dashboard-panel-design.md`

## Goal

Introduce a multi-page dashboard shell. A page selector in the upper-left of all dashboard pages replaces the current "Transducer dashboard" header text and switches between pages.

## Scope

- Replace the left header brand text in `DashboardShell._render_header()` with a page selector control.
- Initial pages:
  - `Dashboards` — existing scene/grid workspace (current behavior).
  - `Datasets` — new datasets page (implemented in later tickets; ticket 001 may stub/route to placeholder).
- Keep the signed-in user label and Sign out action visible on all pages.
- Preserve selected page per user in dashboard UI state (`ui[label].page`, default `dashboards`) so reload restores it.
- Keep Panel-internal routing (no new FastAPI/Panel URL mount required for v1) to avoid CSP/root-path changes.

## Non-goals

- No new public URL routes (`/datasets`) unless explicitly requested.
- No changes to scene/figure/legend behavior.
- No redesign of the right-side header/session controls beyond layout fit.

## Design questions / assumptions

- **Assumption:** the selector is the navigation control in the upper-left; the product name may move to browser/title/login page only. Confirm desired label shown in selector (`Dashboards` / `Datasets` vs include "Transducer dashboard").
- **Assumption:** "all pages" means all signed-in dashboard workspace pages (and login page keeps a simple title). Confirm whether login page should also show navigation/branding changes.
- **Assumption:** internal page state is enough for v1; deep links like `/dashboard/datasets` are deferred.
- **Question:** should page selection be per browser session only, or persisted per read-token label in `state.json` (recommended, matches existing UI-state pattern)?

## Acceptance criteria

- [ ] Upper-left header area shows a page selector on Dashboards and Datasets pages (no "Transducer dashboard" text there).
- [ ] Selecting `Dashboards` shows the existing grid workspace with unchanged behavior.
- [ ] Selecting `Datasets` switches the main content to the Datasets page.
- [ ] Selected page is restored on reload for the same user (if persisted decision is accepted).
- [ ] Sign out works from both pages.
- [ ] Existing workspace tests updated/added for header + navigation.

## Files likely touched

- `dashboard/transducer_dashboard/workspace.py` (or new shell module)
- `dashboard/transducer_dashboard/panel_app.py`
- `dashboard/transducer_dashboard/state.py` (UI default/validation for `page`)
- `dashboard/transducer_dashboard/app.py` (login title copy only if needed)
- `dashboard/tests/test_dashboard_workspace.py`
- `dashboard/tests/test_dashboard_state.py`
- `docs/dashboard.md`
