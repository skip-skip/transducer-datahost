# 020 - Dashboard API endpoints config/status page

- Status: closed
- Priority: high
- Owner: unassigned
- Related: `docs/todos/closed/011-dashboard-datasource-config-page.md`, `docs/todos/closed/012-host-secret-anchor-credential-store.md`, `docs/todos/closed/013-dashboard-email-password-auth.md`, `docs/todos/closed/015-datasource-endpoint-catalog-v2.md`, `docs/todos/closed/019-dataset-demand-ui-api-scheduler-visibility.md`, `docs/dashboard.md`

## Goal

Add a reachable owner-only frontend page for API endpoint configuration and operational status. Owners can add/edit API endpoints, tag them, configure required credentials (write-only), and inspect safe connection/run status without using raw DB access or exposing secrets.

## Current gap

- Ticket 011 delivered a first-pass owner-only datasources page and server-side admin client, but the page is not wired into dashboard navigation/routing (`PAGE_DATASOURCES` exists in state; owner nav/page routing does not expose it).
- Current editor is JSON-first and does not provide first-class UX for endpoint tagging, API/catalog metadata, capability editing, or auth-driven required credential fields.
- Dataset-demand controls exist separately on the Datasets page (ticket 019); this ticket should focus on endpoint/config/credential/status management and avoid duplicating demand-scheduling controls.

## Scope

- Wire an owner-only `API Endpoints` page into dashboard navigation/routing (`PAGE_DATASOURCES`) with server-side role enforcement.
- Endpoint list/status view (from admin API):
  - config id/name, enabled, api_name/protocol/connector/auth/transform, tags.
  - safe status: last test result/time, last run status/time, rows/records counts, duration, payload hash, cursor summary (safe subset), last error summary (redacted/safe).
  - actions: refresh, view/edit, validate, test connection, enable/disable, delete (confirm), view recent runs.
- Endpoint add/edit form (structured + advanced JSON):
  - structured fields for common config: config_id, name, enabled, api_name, owner, description, tags (key/value), protocol, connector settings, auth type/settings, request/response/cursor/provenance basics.
  - capability catalog editor (add/remove/edit capability id/kind/operation/method/path/enabled/side_effects/replayable and nested params/cadence/constraints JSON fields as needed).
  - transform section with structured basics plus JSON editor for mappings/input/identity/target/options; preserve v2 mapping metadata.
  - Advanced JSON editor/preview for full `endpoint_config` / `transform_config` / `metadata` as escape hatch; structured edits must sync to payload.
  - Preserve unknown fields when loading/editing existing configs (do not drop catalog/metadata keys).
- Credential configuration (write-only, secret-safe):
  - list credential metadata only (id/name/kind/provider/scope/active/created/updated/rotated; never secret values/payloads).
  - create/rotate credential flow; no display-back of stored secret values.
  - auth-driven required credential inputs based on auth type / `endpoint.credential_schema.required_fields` (e.g. basic username/password, bearer token, SOAP args user/pass), with advanced JSON payload fallback when needed.
  - allow selecting/entering supported secret refs (`cred:...` / existing refs) for endpoint auth bindings; UI must not require plaintext secrets for already-stored credentials.
  - unsaved "test connection" supports one-time secrets (not persisted) and clearly labels them as not saved.
- Status/test UX:
  - validate saved config, test saved config, test unsaved config.
  - show structured success/failure results and recent runs; handle admin API auth/validation/unreachable errors without breaking Dashboards/Datasets pages.
- Docs/tests updates for the new page and UX.

## Non-goals

- No direct browser-to-admin-API calls or exposing admin/read tokens to the browser.
- No secret reveal/export, no plaintext secret logging, no master-key handling in UI.
- No scheduler run-now/unsafe side-effect execution controls.
- No full visual schema-mapping builder (structured + JSON is sufficient for v1).
- No dataset-demand scheduler policy editor on this page (keep Datasets page as demand-control surface; linking is optional).

## Design decisions / assumptions (defaults)

- Page name: `API Endpoints` (owner nav), backed by existing `PAGE_DATASOURCES`.
- Editing UX: structured form for common fields/tags/auth/capabilities + Advanced JSON escape hatch (raw JSON is not the only UX).
- Credential UX: auth-type/credential-schema-driven required fields + existing credential ref selection/entry + create/rotate write-only credential action.
- Tags are stored canonically in datasource config metadata/source fields already supported by config parsing/store (`metadata.source.tags` / compatible source metadata), preserving unknown keys on round-trip.
- Dataset filtering remains downstream of DB/cache materialization (per ADR/tickets); endpoint config UI must not imply upstream filter controls.

## Acceptance criteria

- [ ] Owner sees `API Endpoints` in dashboard navigation; page renders and is routable; editors cannot access it (server-side enforced) and existing pages remain unaffected.
- [ ] Owner can list API endpoint configs with tags and safe status/run/test metadata.
- [ ] Owner can add and edit endpoint configs via structured fields (including tags, api_name/protocol, capabilities) with Advanced JSON available; unknown config fields are preserved on edit.
- [ ] Owner can configure required credentials using write-only flows; stored secret values are never displayed/returned to browser; one-time test secrets are not persisted.
- [ ] Owner can validate, test saved config, and test unsaved config; UI shows structured results and recent run/status info.
- [ ] Enable/disable/delete actions work through admin API and refresh visible status.
- [ ] No secrets/credential payloads appear in UI, logs, or client responses added by this change.
- [ ] Tests cover owner/editor access, routing/nav visibility, config create/edit payload shape (including tags/capabilities/auth refs), credential write-only behavior, and admin API error handling.

## Files likely touched

- `dashboard/transducer_dashboard/workspace.py` (or extracted datasource page module)
- `dashboard/transducer_dashboard/admin_client.py`
- `dashboard/transducer_dashboard/panel_app.py`
- `dashboard/transducer_dashboard/state.py`
- `dashboard/transducer_dashboard/app.py` (only if wiring needed)
- `dashboard/tests/test_dashboard_app.py`
- `dashboard/tests/test_dashboard_workspace.py`
- `dashboard/tests/test_admin_client.py`
- `docs/dashboard.md`
- `.env.example` / `docker-compose.yml` (only if config wiring gaps are found)

## Notes

- Reuse existing admin API endpoints (`/admin/v1/datasources*`, `/admin/v1/credentials*`) and server-side `AdminClient`; do not add browser-side admin calls.
- Keep demand-driven pull semantics visible in copy: dataset demand controls scheduled pulls; endpoint page manages endpoint definitions/credentials/status.
- If implementation is split, create follow-up tickets for advanced schema-mapping builder or non-owner read-only status view.


## Implementation notes (2026-05-15)

- Wired owner-only `API Endpoints` nav/routing (`PAGE_DATASOURCES`) in dashboard workspace; editors cannot access the page.
- Added structured + Advanced JSON endpoint editor (tags/api_name/protocol/capabilities/connector/auth/request/response/provenance/credential schema/transform/metadata) with unknown-field-preserving merges on edit.
- Added status/actions: validate, test saved connection, test unsaved config (one-time secrets, not persisted), recent runs/status summary, enable/disable, delete, refresh.
- Credential panel remains write-only (metadata list + create/rotate payload submit; payload cleared after submit); no secret values rendered.
- Tests added for owner/editor routing visibility, unknown-field/tag-preserving save payload, and unsaved-test no-persist behavior; existing dashboard app/admin client tests pass.
