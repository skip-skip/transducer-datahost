# 042 - Dashboard action feedback and form clarity

- Status: closed
- Priority: high
- Owner: agent
- Related: `docs/todos/open/037-instance-modal-test-connection.md`, `docs/todos/open/041-dashboard-ui-design-system-pass.md`, `docs/dashboard.md`, `dashboard/transducer_dashboard/workspace.py`

## Goal

Make dashboard actions predictable and explainable by adding clear loading, success, error, and disabled-state feedback, especially for save/test/export/delete flows.

## Scope

- Add consistent pending/disabled states for long-running or mutation actions (dataset create/save/sync, export, instance save, instance test connection, user/admin actions, figure publish/delete where applicable).
- Standardize success/error messaging:
  - inline near the affected form/section for validation/action failures,
  - clear success confirmation with relevant context (name/id/timestamp where safe),
  - redacted/no-secret error summaries for admin/connection actions.
- Improve form clarity for instance and dataset workflows:
  - required vs optional labels/help text,
  - explicit "leave blank to keep existing binding" helper on edit credential inputs,
  - show why an action is disabled (e.g. missing required fields, missing `ts` date range, export row limit exceeded).
- Improve dataset export UX: before download, show probe result/count boundary and the active export constraints/filter summary; keep the existing 10,000-row safety cap.
- Add tests for disabled reasons, loading/pending guards against duplicate submission where feasible, and redacted/error message rendering.

## Non-goals

- No new export job/streaming backend for large datasets beyond existing capped export behavior.
- No change to credential storage model or secret logging/redaction rules.
- No new API endpoints unless required for an existing action already exposed by backend (prefer existing endpoints).
- No broad visual redesign beyond feedback/form clarity (see ticket 041).

## Design questions / assumptions

- Panel callback execution is single-session and synchronous in places; duplicate-submit guards should be implemented in UI state even before any async refactor.
- Test-connection feedback must align with ticket 037 (redacted, no secret persistence, modal remains open).
- Export remains capped and synchronous for now; this ticket improves clarity, not large-export architecture.

## Acceptance criteria

- [x] Mutation/test/export actions show a pending/disabled state while running and prevent obvious duplicate submission.
- [x] Users see clear success/failure feedback near the affected workflow, with redacted messages for secret-bearing/admin actions.
- [x] Instance credential inputs and other key forms include required/optional/help text needed to complete the action safely.
- [x] Dataset export disabled states show an explicit reason (`Add a Date range (ts)...`, `Dataset too large to export (>10,000 rows)`, or API-unavailable reason).
- [x] Existing capped export behavior is unchanged except clearer messaging/guardrails.
- [x] Tests cover disabled reasons and representative success/error feedback paths.

## Evidence

- Reviewed ticket-relevant code in `dashboard/transducer_dashboard/workspace.py`, `dashboard/tests/test_dashboard_workspace.py`, and `docs/dashboard.md` against ticket 042 and related tickets 037/038/039/040/041 constraints.
- Confirmed implementation adds reusable `_pending_button` busy/disabled handling plus action-specific guards for dataset create/delete/sync/export, instance save/test, user admin actions, credential save, and figure publish/delete.
- Confirmed user-facing feedback uses inline `ui.banner` notices/messages (including dataset form/sync/export status, instance modal status, users/credential notices) and redacts secret-bearing/admin failure details (`Connection test failed; details were redacted.`, `Could not save instance; no values were stored.`, credential/user redaction paths).
- Confirmed instance modal form clarity: required/optional labels/help text via `ui.field_label`, credential edit placeholder/help states "Leave blank to keep current value/current stored binding", and modal copy explains write-only credential handling.
- Confirmed dataset export UX/guardrails: probe-based row-count boundary, filter summary, explicit 10,000-row cap messaging, disabled reasons for missing `ts` date range / over-limit / read-API unavailable, and `Preparing...` pending guard. Export cap constant remains `DATASET_EXPORT_ROW_LIMIT = 10000` and capped probe/export logic unchanged.
- Validation (repo venv, per handoff): `.venv\Scripts\python -m pytest dashboard/tests/test_dashboard_ui_tokens.py dashboard/tests/test_dashboard_workspace.py dashboard/tests/test_dashboard_datasets.py -q` → `227 passed` (13 new workspace tests included). Pytest emitted existing Panel deprecation/modal warnings only; no failures.

## Files likely touched

- `dashboard/transducer_dashboard/workspace.py`
- `dashboard/transducer_dashboard/admin_client.py` (only if error/context plumbing is needed)
- `dashboard/transducer_dashboard/read_client.py` (only if error/context plumbing is needed)
- `dashboard/tests/test_dashboard_workspace.py`
- `docs/dashboard.md`
