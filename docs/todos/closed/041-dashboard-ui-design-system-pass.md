# 041 - Dashboard UI design system pass

- Status: closed
- Priority: high
- Owner: agent
- Related: `docs/todos/open/038-configured-instances-tabular-rows.md`, `docs/todos/open/040-configured-instances-no-collapse.md`, `docs/dashboard.md`, `dashboard/transducer_dashboard/workspace.py`, `dashboard/transducer_dashboard/grid.py`

## Goal

Improve dashboard readability and visual consistency by introducing a small shared design system for non-canvas pages and shared UI components.

## Scope

- Define shared UI tokens/constants in dashboard code (spacing, type scale, border/radius, neutral palette, semantic status colors) and reuse them across Datasets, Connections/API Endpoints, and Users views.
- Standardize page structure: page title, short purpose text, primary action placement, and consistent section/card headers.
- Add shared presentation helpers/components for:
  - status pills (`Healthy`, `Failed`, `Not checked`, `Missing credentials`, `Disabled`) with text labels (not color-only),
  - table/list headers and rows,
  - empty states,
  - inline info/error banners,
  - field labels/help text/required markers.
- Normalize button hierarchy (primary/secondary/danger) and spacing for existing actions; keep destructive actions confirm-gated.
- Apply the shared patterns to Datasets and Connections first (including the Instances area touched by tickets 038-040); keep the scene canvas behavior/layout unchanged except minimal styling alignment needed for consistency.
- Add/update tests for rendered status/empty-state helpers where practical.

## Non-goals

- No React rewrite or new frontend build system.
- No change to dashboard routes, auth model, API contracts, or state schema.
- No redesign of the GridStack chart canvas interaction model (drag/resize/paint) beyond minor visual alignment.
- No new datasource/dataset features beyond presentation consistency.

## Design questions / assumptions

- Panel remains the UI framework; styles/components should be implemented as reusable Python helpers/constants rather than ad hoc per-view strings.
- Existing Panel version constraints in `dashboard/pyproject.toml` apply.
- Accessibility baseline is part of this pass (readable contrast, visible focus states, status text alongside color), but full WCAG audit is handled separately.

## Acceptance criteria

- [x] Shared style tokens/constants are used by Datasets, Connections, and Users views for spacing/typography/status presentation.
- [x] Status pills render text labels and semantic styling for connection/config states used by the Instances UI.
- [x] Datasets and Connections pages use consistent page header/action placement and table/list row styling.
- [x] Empty-state and inline error/info presentations are consistent across the targeted pages.
- [x] No behavior regression in existing dataset/connection/user flows; canvas drag/resize/selection still works.
- [x] Tests cover any new pure presentation helpers and updated UI snapshots/expectations as needed.

## Evidence

- Added `dashboard/transducer_dashboard/ui_tokens.py` with shared spacing/typography/border/radius/color tokens and pure helpers: `status_pill`, `connection_status_kind/label`, `banner`, `empty_state`, `page_header`, `section_title`, `field_label`, `muted_text`, and table style helpers. Helpers escape text with `html.escape`.
- Applied shared helpers/tokens in `dashboard/transducer_dashboard/workspace.py` for API Endpoints (instances/templates entry), instance rows/header (text-labeled connection pill plus `connection: <status>` text), instance empty state, instance modal test/save redacted banners, Users page header/banners/empty state/buttons, and Datasets page header/section/create/list empty state/buttons/row styles.
- Updated `dashboard/tests/test_dashboard_ui_tokens.py` (new pure helper coverage) and adjusted `dashboard/tests/test_dashboard_workspace.py` expectations for the new status pill/text and missing-bindings text.
- Docs updated: `docs/dashboard.md` notes shared non-canvas UI tokens/helpers and text-labeled status semantics.
- Validation (repo venv, Panel 1.10.0): `.venv\Scripts\python -m pytest dashboard/tests/test_dashboard_ui_tokens.py dashboard/tests/test_dashboard_workspace.py dashboard/tests/test_dashboard_datasets.py -q` → `214 passed, 1308 warnings in 30.32s` (existing Panel deprecation/modal warnings).
- Review notes: no secrets/credentials added; status is not color-only; destructive dataset delete confirm gating preserved. Unrelated pre-existing working-tree files (`docs/architecture.md`, `docs/decisions.md`, `.opencode/`, `docs/external_apis/`, other open ticket backlog) were not modified.

## Files likely touched

- `dashboard/transducer_dashboard/workspace.py`
- `dashboard/transducer_dashboard/grid.py` (only if minor visual alignment is needed)
- `dashboard/tests/test_dashboard_workspace.py`
- `docs/dashboard.md`
