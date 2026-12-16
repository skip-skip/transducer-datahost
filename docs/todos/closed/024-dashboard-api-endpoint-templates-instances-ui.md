# 024 - Dashboard API endpoint templates/instances UI

- Status: closed
- Priority: high
- Owner: unassigned
- Related: `docs/todos/closed/021-datasource-template-instance-schema-model.md`, `docs/todos/closed/022-datasource-template-instance-admin-api.md`, `docs/todos/closed/023-datasource-template-instance-runtime-scheduler.md`, `docs/todos/closed/020-dashboard-api-endpoints-config-status-page.md`, `docs/dashboard.md`

## Goal

Update the owner-only API Endpoints dashboard page so endpoint definitions are managed as reusable **templates** and deployable **instances** that bind required credentials.

## Scope

- Dashboard UI (`dashboard/transducer_dashboard/workspace.py`, or extracted module):
  - Split/reshape API Endpoints page into **Templates** and **Instances** views/sections (owner-only).
  - Templates: list/search/filter/tag view; create/edit/clone template definition (api/protocol/capabilities/transform/metadata/tags/credential_schema); no secret value inputs; validate definition.
  - Instances: create instance from template picker; show template summary/read-only inherited definition; edit instance identity/enabled/tags and allowed overrides; configure required credentials via credential_schema-driven fields.
  - Credential binding UX: select existing credential ref / create-or-rotate credential (write-only) per required field; save only refs/bindings. No secret values displayed.
  - Instance actions/status: validate resolved config, test saved connection, test unsaved (one-time secrets not persisted), enable/disable, delete, view safe status/recent runs.
  - Preserve Advanced JSON escape hatch where useful; preserve unknown keys on edit.
- Dashboard admin client (`dashboard/transducer_dashboard/admin_client.py`): add template/instance API methods.
- Docs update for template/instance workflow and secret-safe behavior.

## Non-goals

- No browser-direct admin API calls; keep server-side `AdminClient` pattern.
- No secret reveal/export/logging.
- No scheduler run-now/side-effect controls.
- No full visual schema-mapping builder.
- No dataset-demand policy editor changes (Datasets page remains demand-control surface).

## Design questions / assumptions

- Existing instance-style configs appear in Instances list after migration/backcompat (ticket 021/022).
- Template "test" is definition validation only; runtime connection tests are performed on instances.
- Credential creation remains write-only via existing admin credential endpoints; UI stores refs/bindings, not secrets.
- UI should make it obvious when an instance is missing required credential bindings.

## Acceptance criteria

- [x] Owner sees Templates and Instances management on the API Endpoints page; editors cannot access (server-side enforced).
- [x] Owner can create/edit a template without entering secret values and can see required credential schema/fields.
- [x] Owner can create an instance from a template and bind required credentials (existing refs or create/rotate write-only credential) before enabling/testing.
- [x] Instance list shows safe status/run/test metadata; template list shows definition metadata (no runtime status implied).
- [x] Validate/test saved/test unsaved actions work for instances; unsaved one-time secrets are not persisted and never displayed.
- [x] Unknown config keys are preserved when editing templates/instances through the UI.
- [x] Tests cover owner/editor access, template create/edit, instance-from-template create, credential binding write-only flow, and safe status/error rendering.

## Files likely touched

- `dashboard/transducer_dashboard/workspace.py` (or extracted datasource page module)
- `dashboard/transducer_dashboard/admin_client.py`
- `dashboard/transducer_dashboard/panel_app.py` (if wiring needed)
- `dashboard/tests/test_dashboard_workspace.py`
- `dashboard/tests/test_admin_client.py`
- `dashboard/tests/test_dashboard_app.py` (if needed)
- `docs/dashboard.md`

## Notes

- Keep copy explicit: templates define reusable endpoint/transform contracts; instances provide credentials/site bindings and are the runnable/status-tracked units.


## Implementation notes

- API Endpoints page now has Templates/Instances view buttons (both owner-gated); templates list/search/tag-filter definition metadata and support create/edit/clone/validate/enable-disable/delete with no runtime status or secret inputs.
- Instances view lists safe test/run metadata, supports template picker ("Start from template" stores only `template_id`, bindings, and scoped overrides), shows inherited definition read-only, flags missing required credential bindings, and provides per-field ref inputs plus existing-credential picker and write-only create/rotate form.
- `AdminClient.list_datasources(kind=...)` passes `?kind=template|instance`; other datasource/credential methods are reused server-side.
- Template auth definitions are stripped of runtime secret refs on save; unknown config keys are preserved by deep-copy merge for both templates and instances. Saved/unsaved tests remain instance-only with one-time secrets never persisted or displayed.
- Status rendering now matches the admin API's flat `status` payload (with legacy shape fallback) and uses `trigger_source`/string errors; credential metadata uses `status`/`last_rotated_at`.
- Docs updated (`docs/dashboard.md`) for template/instance workflow, write-only binding UX, safe status, page selector, and admin env vars (raw token note).
- Tests: owner/editor access, template create with unknown-key preservation and secret stripping, instance-from-template references/bindings, write-only credential flow, safe status/error rendering, admin-client kind filter; full dashboard workspace + admin-client suite passes (165 passed).
