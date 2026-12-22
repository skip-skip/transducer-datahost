# 037 - Instance modal test connection button

- Status: closed
- Completed: 2026-12-22
- Priority: high
- Owner: unassigned
- Related: `docs/todos/closed/028-instance-modal-credential-fields.md`, `docs/todos/closed/027-dashboard-instances-simplified-view.md`, `docs/dashboard.md`, `docs/ingestion.md`

## Goal

Add a **Test connection** action to the API instance modal that performs a basic connection/ping to the configured API using the modal's current configuration and credentials, and shows a short redacted error summary when the check fails.

## Scope

- Add a **Test connection** button to the instance modal used for both Add and Edit flows.
- The test must use the current modal field values:
  - For a new instance, test the unsaved instance config plus the credential values currently entered in the modal.
  - For an existing instance, test the stored instance with its resolved credential bindings, with entered changes/overrides taking precedence without persisting them.
- Reuse existing server-side `AdminClient` test-connection plumbing and admin API endpoints where possible (`test_connection` / `test_connection_unsaved`). Do not add browser-direct admin API calls.
- Keep credentials write-only:
  - never prefill secret inputs;
  - never render, log, audit, or persist plaintext secret values;
  - any displayed failure summary must be short, redacted, and safe.
- Show a clear success indication when the ping succeeds and a concise error summary when it fails (for example HTTP status, connectivity/auth category, or normalized error text; no stack traces or secret-bearing payloads).
- Keep the modal open after testing so the user can correct fields; testing must not save/create the instance.
- Add tests covering success, failed connection, missing credentials, and redacted error output for both Add and Edit flows where practical.

## Non-goals

- No full lifecycle Test/Status/Runs action set in the Configured instances list; this ticket is only for the modal action.
- No credential reveal/export or secret persistence from test input.
- No change to connector behavior beyond using the existing basic `test_connection` ping.
- No scheduler side effects or capability enablement.
- No new admin API secrets.

## Design questions / assumptions

- The existing admin API already supports stored-config and unsaved-config connection tests; the dashboard should reuse them rather than adding a new endpoint.
- On Edit, blank credential inputs continue to mean "keep the current credential" and should resolve from the stored binding refs for the test.
- Test results may update the instance's `last_test_at` / `last_test_ok` status only when the stored instance is tested with stored credentials; unsaved/one-time-secret tests must not persist status or secrets.
- The button is available only to users who can access the instance modal (owner-only section per current behavior).

## Acceptance criteria

- [x] Instance modal has a **Test connection** button in both Add and Edit flows.
- [x] Testing an unsaved/new instance sends the current config and entered credentials to the existing unsaved test endpoint without persisting the instance, credentials, or secrets.
- [x] Testing an existing instance uses stored resolved credentials and entered overrides without persisting test-only secrets.
- [x] Success displays a clear confirmation and failure displays a short redacted error summary.
- [x] No plaintext secret value appears in notices, logs, audit events, saved config, or rendered modal text.
- [x] The modal remains open and user-entered values are preserved after a test.
- [x] Tests cover success, failure, missing credentials, secret redaction, and no-persist behavior.

## Evidence

- Added instance-modal **Test connection** action for Add/Edit in `dashboard/transducer_dashboard/workspace.py`.
- New/unsaved tests call `AdminClient.test_connection_unsaved(...)` with one-time secret overrides only (no credential-store writes, no instance save).
- Edit tests: entered secrets => unsaved test with one-time overrides; changed non-secret fields with no entered secrets => unsaved test using stored credential refs and no secret overrides; unchanged modal => stored `AdminClient.test_connection(config_id)` so admin status may be recorded.
- Modal remains open after test; success/failure shown as short redacted status text.
- Added workspace coverage in `dashboard/tests/test_dashboard_workspace.py`.
- Validation: `.venv\Scripts\python -m pytest dashboard/tests/test_dashboard_workspace.py -q -k "add_instance_modal or instance_row_click_opens_modal_prefilled or modal_edit_prefills_and_preserves_unknown_keys or modal_edit_rotates_only_changed_credentials or failed_instance_save_cleans_up_created_credentials or standalone_instance_row_editable_via_modal or instance_name_must_be_unique or generated_id_retries_on_collision or editor_cannot_open_add_instance or test_instance_modal_test_connection"` (18 passed, 175 deselected).
