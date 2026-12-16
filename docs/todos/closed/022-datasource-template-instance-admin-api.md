# 022 - Datasource template/instance admin API and config store

- Status: closed
- Priority: high
- Owner: unassigned
- Related: `docs/todos/open/021-datasource-template-instance-schema-model.md`, `docs/todos/closed/010-datasource-config-admin-api.md`, `docs/todos/closed/012-host-secret-anchor-credential-store.md`, `docs/todos/closed/020-dashboard-api-endpoints-config-status-page.md`

## Goal

Expose datasource templates and instances through the admin API/config store so the dashboard can create reusable endpoint templates and deploy credentialed instances without duplicating full config JSON.

## Scope

- Config store (`ingest/transducer_ingest/datasources/config_store.py`):
  - CRUD/list/get support for `kind=template|instance` (filtering and backward-compatible default behavior).
  - Persist template/instance fields (`template_id`, bindings/overrides) and preserve unknown metadata safely.
  - Resolve effective instance config for validation/test/runtime callers.
- Admin API (`ingest/transducer_ingest/service/admin_app.py`):
  - Extend datasource endpoints to accept/return template/instance fields; keep backward compatibility for existing instance-style payloads.
  - Add/define operations needed by UI: list templates, list instances, create template, create instance from template (or create with `template_id`), update template/instance.
  - Validate template definitions (no secret values required) and validate/test resolved instances (missing bindings produce clear 4xx errors).
  - Ensure status/runs endpoints apply to runnable instances; templates return "not runnable" / no runtime status semantics as appropriate.
  - Keep all responses secret-safe (metadata/refs only, no secret payloads).
- Admin client/dashboard-facing API contract (only as needed for ticket 024) documented in code/docs.
- Tests for admin auth, CRUD, template-vs-instance validation, secret redaction/safety, and backward compatibility.

## Non-goals

- No dashboard UI implementation (ticket 024).
- No scheduler/worker orchestration changes beyond using resolved instance configs (ticket 023).
- No new secret storage backend.

## Design questions / assumptions

- Existing datasource endpoints remain the base surface where possible to limit churn; add explicit kind/filter params or dedicated endpoints only if clearer.
- Template create/update rejects plaintext secret payloads/binding values except through existing credential write endpoints/refs.
- "Test connection" for a template is definition-only (or disabled) unless a resolved instance test payload is supplied; instance tests resolve template+bindings.
- One-time test secrets remain supported for unsaved instance tests and are never persisted.

## Acceptance criteria

- [x] Admin API can create/list/get/update template and instance datasource records with server-side validation.
- [x] Instance creation from template works without copying full template JSON by hand (template reference + overrides/bindings).
- [x] Template validation does not require secret values; instance validation/test fails clearly when required bindings are missing.
- [x] Status/runs remain available for instances and do not expose secret values.
- [x] Existing datasource admin API consumers remain compatible for current instance-style configs.
- [x] Tests cover auth, redaction, template/instance CRUD, resolution errors, and backward compatibility.

## Files likely touched

- `ingest/transducer_ingest/datasources/config_store.py`
- `ingest/transducer_ingest/service/admin_app.py`
- `ingest/tests/test_datasource_admin_api.py`
- `ingest/tests/test_datasource_*` (new/updated)
- `docs/ingestion.md`

## Notes

- Preserve secret-safe behavior from tickets 010/012/020: no credential payloads in list/get/status/run responses or logs.


## Implementation notes

- Extended admin datasource model (`DatasourceConfigIn`) and endpoints to accept/return `kind`, `template_id`, `instance_bindings`, `instance_overrides`; `GET /admin/v1/datasources?kind=template|instance` supported.
- Config store now supports kind filtering and resolves template-backed instances via `parse_record()`/`resolve_source_dict()` for validation/test callers.
- Template validation is definition-only (no runtime secret refs required); templates are marked non-runnable and template status/runs return safe empty/non-runnable responses. Connection tests require runnable resolved instances and only persist test status for stored instance tests.
- Added admin API test coverage for template create/validate, instance-from-template create (bindings/overrides only), missing-binding validation error, kind filtering, and template status semantics; existing admin/credential redaction tests remain passing.
