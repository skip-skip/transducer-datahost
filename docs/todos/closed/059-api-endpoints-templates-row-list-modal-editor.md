# 059 - API Endpoints templates page row list and modal editor

- Status: closed
- Priority: medium
- Owner: unassigned
- Related: `docs/todos/closed/024-dashboard-datasource-endpoints-ui.md`, `docs/todos/closed/025-datasource-template-instance-form-schema.md`, `docs/todos/closed/026-dashboard-instances-add-template-modal-form.md`, `docs/todos/closed/058-bermad-graphql-http-post-datasource-support.md`, `docs/dashboard.md`, `dashboard/transducer_dashboard/workspace_datasources.py`, `dashboard/transducer_dashboard/ui.py`, `dashboard/tests/test_dashboard_workspace.py`

## Goal

Make the owner-only API Endpoints **Templates** view match the compact, scannable interaction pattern used by **Instances**: show templates as rows and move template create/edit into a scrolling modal, so the page no longer renders a large inline template editor beneath the template list.

## Problem / evidence (current state)

The Templates view currently renders two stacked cards in `_render_template_views()` (`dashboard/transducer_dashboard/workspace_datasources.py`): a template list card and a persistent "Create / edit template (definition only; no secrets)" form card.

- **Template list is not row-aligned like Instances:** templates are rendered as `info + button Row + Divider` blocks per template, with per-row action buttons (`Load/Edit`, `Clone`, `Validate`, `Enable/Disable`, `Delete`). Instances instead use a fixed-width column header plus compact `ui.table_row(...)` rows where the name opens the modal.
- **Editor is a full inline section under the table:** the form includes many fields/JSON text areas (`Connector/Auth/Request/Response/Provenance/Capabilities/Credential schema/Transform/Metadata`) and action buttons directly on the page (`Load by ID`, `Create template`, `Update template`, `Validate definition`). This makes the page long and pushes the working context below the list.
- **Modal pattern already exists for instances:** Instances already use `pn.Modal` (`_ds_open_instance_modal` / `_ds_build_instance_modal`) with internal scrolling (`max-height: calc(100vh - 2rem)`, `overflow-y:auto`), close behavior, and session/auth checks. Templates should reuse the same UX pattern and CSS conventions where sensible.
- **Behavior/ownership split is already established:** templates remain definition-only/no-secret values; instances remain runnable/binding-focused. This ticket is a UX/structure cleanup, not a datasource-model redesign.

## Scope

1. **Templates table layout (match Instances style):**
   - Replace the current template card/list blocks with a compact table: sticky/clear header + fixed-width columns + `ui.table_row(...)` rows.
   - Show key template metadata in columns (e.g. Name, ID/API, Protocol/connector, Capabilities count, Required credential fields, Enabled/version or similar concise status) with muted secondary text and row dividers.
   - Keep the template search/tag filter controls, but place them with the table in a way that does not reintroduce a large always-visible editor.

2. **Modal-based template create/edit flow:**
   - Add a primary "Add template" / "Create template" action that opens a scrolling `pn.Modal` for a new template definition.
   - Make the template name (or explicit row action) open the same modal prefilled for editing an existing template.
   - Move the current inline template form fields into the modal (including advanced JSON sections and metadata/tags); preserve unknown keys on save/update as today.
   - Keep template actions available with clear placement (in-row and/or modal footer): edit/load, clone, validate definition, enable/disable, delete, save/create/update/cancel. Avoid duplicating confusing actions.

3. **Modal ergonomics and safety:**
   - Modal fits viewport and scrolls internally (`dialog-content` max height/width, internal overflow) so actions remain reachable on small screens.
   - Preserve existing redacted error/success notices and session/owner guards.
   - Do not expose or require secret runtime values in template forms (templates define `credential_schema` field names/metadata only; runtime secret refs/bindings remain instance concerns).
   - Keep "Cancel"/escape/backdrop-close behavior consistent with existing datasource modals.

4. **Tests/docs:**
   - Update/add dashboard workspace tests for template row rendering, open/add/edit modal flow, save/update/clone/validate/delete actions, and viewport-scrollable modal structure.
   - Update `docs/dashboard.md` to describe the templates table + modal workflow (replacing "inline section under templates table").

## Non-goals

- No changes to datasource template/instance schema, credential storage semantics, admin API contracts, or connector/transform runtime behavior.
- No change to instance modal behavior except incidental shared helper refactors needed for consistency.
- No new secret-entry UX for templates (no credential values/secret refs stored on templates).
- No Bermad/GraphQL runtime implementation (tracked by ticket 058).

## Design questions / assumptions

- **Row actions vs modal actions:** keep destructive/toggle actions discoverable but not noisy. Preferred direction is row click/name opens edit modal; keep Clone/Delete/Enable-Disable either as compact row actions or inside modal/footer with confirmation-safe behavior (decide during implementation, but avoid the current five-button row clutter).
- **Clone UX:** cloning should open a prefilled "new template" modal (new ID/name) rather than silently mutating selection state only.
- **Validation feedback:** validate-definition can remain available from modal (and optionally row action) and should show redacted results in the existing notice/banner area without closing the modal unexpectedly.
- **Advanced JSON:** retain advanced JSON escape hatches for power users, but group them so the modal is usable for common cases.

## Acceptance criteria

- [x] Templates view renders a compact row-based table (header + aligned rows) similar in structure to the Instances table; no large inline create/edit template form is shown below the list.
- [x] "Add template" opens a viewport-fit, internally scrolling modal; selecting/editing a template opens the same modal prefilled with that template.
- [x] Template create/update/clone/validate/delete/enable-disable flows still work with existing admin API methods and preserve unknown config keys/definition-only (no secret value) rules.
- [x] Modal actions remain reachable at small viewport sizes (scroll inside modal), and close behavior (Cancel/Escape/backdrop) is consistent with existing datasource modals.
- [x] Dashboard workspace tests cover the new templates row+modal UX and pass.
- [x] `docs/dashboard.md` is updated to match the new Templates UI.

## Files likely touched

- `dashboard/transducer_dashboard/workspace_datasources.py`
- `dashboard/transducer_dashboard/ui.py` (only if shared table/modal helpers are needed)
- `dashboard/tests/test_dashboard_workspace.py`
- `docs/dashboard.md`

## Notes

- Keep all user-visible error text redacted via existing `safe_error_text(...)` / admin client error handling patterns.
- Preserve owner-only/server-side enforcement (`_is_owner()`, `_require_active_session()`, no browser direct admin calls).

## Implementation notes

- Reworked Templates view to a compact fixed-column row table (name/id, API/protocol, capabilities, required credential fields, enabled) with search/tag filters and `Add template` action; removed the large inline create/edit template section.
- Added template create/edit modal (`pn.Modal`, internally scrolling via modal CSS/max-height) with structured fields plus grouped Advanced JSON sections. Row name opens prefilled edit modal; clone opens a prefilled new-template modal.
- Template modal actions (save/create/update, validate definition, clone-as-new, enable/disable, delete, cancel) use existing admin API methods and preserve definition-only/no-secret behavior and unknown-key merge/preservation.
- Dashboard workspace datasource tests updated for the new template table+modal UX; docs updated.
- Verification (venv): `py_compile dashboard/transducer_dashboard/workspace_datasources.py dashboard/transducer_dashboard/workspace_state.py dashboard/transducer_dashboard/workspace.py` PASS; `pytest dashboard/tests/test_dashboard_workspace.py -q` => 239 passed, 0 failed.
- Manual Panel UI smoke (small viewport/modal scroll/close, real owner session) not run in this environment.
