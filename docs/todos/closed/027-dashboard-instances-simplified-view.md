# 027 - Simplify dashboard Instances view

- Status: closed
- Priority: high
- Owner: unassigned
- Related: `docs/todos/closed/026-dashboard-instances-add-template-modal-form.md`, `docs/todos/closed/025-seed-builtin-datasource-templates-and-required-field-schema.md`, `docs/todos/closed/024-dashboard-api-endpoint-templates-instances-ui.md`, `docs/dashboard.md`

## Goal

Reduce the owner-only API Endpoints **Instances** section to a simple list of
configured instance rows plus one searchable template selector and an
**Add instance** button. The existing Panel Modal remains the only form for
adding/editing an instance.

## Scope

- Dashboard UI (`dashboard/transducer_dashboard/workspace.py`, or extracted module):
  - In the **Instances** section, keep only:
    1. a searchable template selector (template search/autocomplete),
    2. an **Add instance** button for the selected template,
    3. rows for the configured instances.
  - Remove all existing Instances-section controls, including: instance
    search/tag filters, the “Available templates” template rows with per-template
    Add buttons, the large structured/Advanced JSON instance editor card, the
    template picker/`Start from template` control, the standalone credential
    create/rotate card, one-time test secrets, and all per-row action buttons
    (`Edit in form`, `Load/Edit`, `Validate`, `Test`, `Status/Runs`,
    `Enable/Disable`, `Delete`).
  - Clicking **Add instance** opens the existing instance modal prefilled from
    the selected template. No instance is persisted until modal save succeeds;
    the new row appears after save.
  - Clicking a single instance row opens the same modal prefilled from that
    instance. Editing preserves unknown keys and scoped overrides.
  - Each instance row is one clickable control showing a compact summary:
    instance name, resolved template name (or template id / “standalone”),
    last attempted connection (`status.last_test_at`, else “never”), and
    connection check status (`healthy`, `failed`, or `not checked`).
    Missing required credential bindings remain visible as redacted text inside
    the row, not as a separate control.
  - Rows use the admin list response’s status summary only; do not call
    `datasource_runs()` per row. Panel panes/rows do not expose click events, so
    implement the clickable row as a full-width styled `pn.widgets.Button` (or
    equivalent) that opens the modal.
  - Keep server-side `AdminClient` usage and write-only credential handling in
    the modal. Never render or persist plaintext secrets.

- Templates view remains unchanged. This ticket only rewrites the Instances
  section.

- Tests and docs for the simplified workflow.

## Non-goals

- No “update frequency” / refresh cadence control in API Endpoints or instance
  config. Frequency remains Dataset Demand-owned on the Datasets page.
- No immediate placeholder/persisted instance on Add; the row is created by
  modal save after validation.
- No browser-direct admin API calls/tokens; keep server-side `AdminClient`.
- No secret reveal/export/logging; no one-time unsaved test secrets persisted.
- No scheduler run-now/side-effect controls.
- No full visual schema-mapping builder.
- Validate/Test/Status/Runs/Enable/Disable/Delete lifecycle actions are not
  reintroduced as separate controls in this change.

## Design questions / assumptions

- Confirmed: Add opens the modal; save creates the instance row.
- Confirmed: remove all existing controls in the Instances section and replace
  them with instance rows, the template selector, and the Add button.
- The template selector is a searchable control (`pn.widgets.AutocompleteInput`
  or equivalent) mapping labels to template ids; only enabled templates are
  offered for new instances.
- Connection check status comes from the admin status summary
  (`last_test_ok` / `last_test_at`). Detailed run metadata from
  `datasource_runs()` is intentionally no longer shown in the row.
- Legacy/standalone instances without `template_id` must still be editable:
  derive a fallback form from the instance’s own credential schema/identity
  fields and keep `template_id=null` rather than relying on the removed
  advanced editor.
- This supersedes the ticket 026 acceptance item about “safe status/run
  metadata” in instance rows; the summary above replaces it.

## Acceptance criteria

- [x] Owner sees a searchable template selector, an **Add instance** button, and
      instance rows in the API Endpoints Instances section; editors cannot
      access the section (server-side enforced).
- [x] None of the previous Instances-section filters, template cards, per-row
      action buttons, advanced editor card, template picker, credential card, or
      test-secrets control remain.
- [x] Selecting a template and clicking **Add instance** opens the Panel Modal
      for that template; saving a valid instance creates the row.
- [x] Clicking an instance row opens the modal prefilled from that instance and
      preserves unknown keys/overrides on save.
- [x] Each row displays instance name, template, last attempted connection, and
      connection check status (`healthy`/`failed`/`not checked`), with missing
      required bindings shown as redacted text.
- [x] Rows do not trigger `datasource_runs()`; instance details come from the
      admin list/status summary.
- [x] No update frequency/refresh cadence control appears in the Instances
      section or the modal.
- [x] No secret values or credential payloads are rendered, logged, or stored in
      instance config.
- [x] Tests cover owner/editor access, simplified control set, Add-from-select,
      row-click edit, row summary/status rendering, standalone-instance
      fallback, and redacted errors.

## Files likely touched

- `dashboard/transducer_dashboard/workspace.py`
- `dashboard/tests/test_dashboard_workspace.py`
- `docs/dashboard.md`
- `docs/ingestion.md` (only if workflow text references the Instances UI)

## Notes

- UX copy should be explicit: templates are reusable endpoint contracts;
  instances provide credential/site bindings and are the runnable units.
  Frequency is controlled by Dataset Demand.
- When implementing, close and commit this ticket before starting any
  follow-up work, per the established ticket workflow.

