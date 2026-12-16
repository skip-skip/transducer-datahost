# 026 - Dashboard Instances add-template modal form

- Status: closed
- Priority: high
- Owner: unassigned
- Related: `docs/todos/closed/025-seed-builtin-datasource-templates-and-required-field-schema.md`, `docs/todos/closed/024-dashboard-api-endpoint-templates-instances-ui.md`, `docs/todos/closed/020-dashboard-api-endpoints-config-status-page.md`, `docs/dashboard.md`

## Goal

Make the owner-only API Endpoints **Instances** section the place where available endpoint templates (SolSat/MACE) can be added as instance rows, with required settings entered in a Panel Modal form.

## Scope

- Dashboard UI (`dashboard/transducer_dashboard/workspace.py`, or extracted module):
  - In the **Instances** section, show available datasource templates as rows/cards (at minimum SolSat 5 / ROM RDIws and MACE WebComm) with template metadata and an **Add instance** action.
  - “Add instance” opens a **Panel Modal** (`pn.Modal`) form for the selected template.
  - The modal form renders **all template-declared required fields** (from ticket 025 schema), including:
    - instance identity/settings: instance id/name, enabled, tags;
    - required credential fields (per template `credential_schema`) as write-only binding inputs;
    - required connection/site fields required by the template.
  - Credential UX remains write-only and server-side via `AdminClient`: select existing credential ref or create/rotate credential; store only refs/bindings. Never display secret values or credential payloads.
  - Save creates an instance row referencing `template_id` with bindings/overrides/tags/name/enabled (no template JSON copy). Edit opens the same modal prefilled; preserve unknown keys/advanced overrides.
  - Instance rows/list continue to show safe status/run metadata and clear missing-binding/validation errors.
- Validation UX: required fields enforced client-side for usability and server-side for correctness; show clear, redacted errors.
- Tests and docs for the new add-instance workflow.

## Non-goals

- No “update frequency” / refresh cadence control in the API Endpoints/Instances UI or instance config. Update frequency remains in Datasets/Dataset Demand.
- No browser-direct admin API calls/tokens; keep server-side `AdminClient`.
- No secret reveal/export/logging; no one-time unsaved test secrets persisted.
- No scheduler run-now/side-effect controls.
- No full visual schema-mapping builder.

## Design questions / assumptions

- Template required-field schema comes from ticket 025; UI renders from that schema rather than hardcoding field lists per template.
- Templates remain manageable in the Templates view, but the add-instance flow requested by users is anchored in the Instances section.
- The modal may include an Advanced JSON/overrides escape hatch, but required fields must be visible as normal form controls.

## Acceptance criteria

- [ ] Owner sees SolSat and MACE WebComm templates listed in the API Endpoints Instances section with an Add instance action; editors cannot access (server-side enforced).
- [ ] Clicking Add instance opens a Panel Modal form containing all template-declared required fields.
- [ ] The form does not include update frequency/refresh cadence; frequency remains only in Datasets.
- [ ] Owner can provide required connection fields, bind required credentials (existing ref or write-only create/rotate), set name/tags/enabled, and save; the saved instance references the template (no template JSON copy).
- [ ] Created instances appear as rows in the Instances section with safe status/run metadata; missing required bindings are clearly indicated.
- [ ] Editing an instance uses the same modal/form pattern and preserves unknown keys/overrides.
- [ ] No secret values/credential payloads are rendered, logged, or stored in instance config.
- [ ] Tests cover owner/editor access, template-row visibility, modal required-field rendering, create-from-template save payload (bindings/overrides/template_id), write-only credential binding, and redacted validation errors.

## Files likely touched

- `dashboard/transducer_dashboard/workspace.py`
- `dashboard/transducer_dashboard/admin_client.py` (only if needed)
- `dashboard/tests/test_dashboard_workspace.py`
- `dashboard/tests/test_admin_client.py` (only if needed)
- `dashboard/tests/test_dashboard_app.py` (only if needed)
- `docs/dashboard.md`
- `docs/ingestion.md` (only if workflow text references UI)

## Notes

- UX copy should be explicit: templates define reusable endpoint contracts; instances provide credentials/site bindings and are the runnable/status-tracked units. Frequency is controlled by Dataset Demand.

