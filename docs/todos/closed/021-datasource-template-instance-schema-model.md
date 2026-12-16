# 021 - Datasource template/instance schema and config model

- Status: closed
- Priority: high
- Owner: unassigned
- Related: `docs/todos/closed/010-datasource-config-admin-api.md`, `docs/todos/closed/015-datasource-endpoint-catalog-v2.md`, `docs/todos/closed/020-dashboard-api-endpoints-config-status-page.md`, `docs/ingestion.md`, `docs/data-model.md`

## Goal

Introduce a first-class datasource **template** vs **instance** model so endpoint definitions are reusable and environment-specific credentials/bindings live on instances.

## Scope

- DB migration (`db/migrations/NNN_*`): extend `ingest.datasource_config` for template/instance modeling.
  - Add `kind` (`template` | `instance`, default/backfill `instance` for existing rows).
  - Add `template_id` (nullable FK/reference to `ingest.datasource_config.config_id`, required for instances, null for templates).
  - Add storage for instance-specific bindings/overrides (e.g. `instance_bindings` / `instance_overrides` JSONB; exact shape decided in implementation) while preserving existing `endpoint_config`/`transform_config`/`metadata`.
  - Add constraints/indexes (kind/template_id consistency, template cannot reference template as instance-invalid shape, etc.).
- Backward compatibility: existing datasource configs remain valid as runnable instances with no behavior change.
- Config model/parsing (`ingest/transducer_ingest/datasources/models.py`, `config.py`, `registry.py` as needed):
  - Represent template and instance config shapes.
  - Template validates endpoint/transform/catalog metadata and credential *requirements* (`credential_schema`) but must not require real secret values/plaintext; templates are not runnable.
  - Instance references template and provides credential bindings (secret refs / credential IDs) plus allowed instance overrides (site/base URL/location/provenance/default param values as scoped).
  - Add resolver/merge function that produces an effective runtime `SourceConfig` for an instance (template + overrides + bindings), with clear validation errors for missing bindings/fields.
- Config-store record shape updated to carry new fields; existing API consumers remain compatible where possible.
- Unit tests for migration/model validation, merge/resolution, and backward-compatible parsing of existing configs.

## Non-goals

- No dashboard UI changes (ticket 024).
- No admin API endpoint shape expansion beyond what is needed for model/store compatibility (ticket 022).
- No scheduler/worker execution behavior changes except safe guards enabled by new model (ticket 023).
- No secret value storage format changes; continue using existing secret refs/credential store.

## Design questions / assumptions

- Existing rows migrate as `kind='instance'`, `template_id=null`; their current `endpoint_config` remains the effective config until/unless converted.
- Templates may define `endpoint.auth` as unresolved placeholders only when paired with `credential_schema`/binding slots; instances must resolve required bindings before test/run.
- Effective-config merge precedence is deterministic and explicit (instance overrides/bindings over template defaults; template defines transform/capability catalog unless explicitly allowed override).
- `ingest.datasource_state/run` continue to reference runnable instance config IDs.

## Acceptance criteria

- [x] Migration adds template/instance fields with backward-compatible backfill for existing datasource configs.
- [x] Template configs can be validated/stored without runtime secrets but cannot be resolved as runnable without an instance.
- [x] Instance configs resolve to an effective runtime config by merging template + overrides + credential bindings; missing required bindings fail validation with clear field errors.
- [x] Existing v2 datasource configs/tests still pass (or are updated compatibly).
- [x] New tests cover template validation, instance resolution, merge precedence, and migration/backcompat cases.

## Files likely touched

- `db/migrations/0NN_datasource_template_instance.sql` (new)
- `db/init/` (only if needed for fresh-init parity)
- `ingest/transducer_ingest/datasources/models.py`
- `ingest/transducer_ingest/datasources/config.py`
- `ingest/transducer_ingest/datasources/config_store.py`
- `ingest/transducer_ingest/datasources/registry.py` (if needed)
- `ingest/tests/test_datasource_*.py`
- `docs/data-model.md`
- `docs/ingestion.md`

## Notes

- Prefer additive migration; do not break existing instance-style datasource configs.
- Keep secret safety unchanged: templates/instances store refs/metadata only, never plaintext secret values.


## Implementation notes

- Added `db/migrations/0008_datasource_template_instance.sql` and mirrored fresh-init schema in `db/init/08_datasource_config.sql`.
- `ingest.datasource_config` now includes `kind`, `template_id`, `instance_bindings`, `instance_overrides` with constraints/indexes; existing rows backfill/default as runnable instances.
- Config/model support: `SourceConfig` carries template/instance fields; `resolve_source_config()` merges template + instance overrides + explicit instance endpoint/transform/metadata + credential bindings; templates parse without runtime secret refs but are rejected when `require_runnable=True`.
- `DbConfigStore` records/CRUD now persist template/instance fields and validate instance template references during parse.
- Admin API/runtime wiring beyond model/store compatibility is intentionally deferred to tickets 022/023; dashboard UI deferred to 024.
- Tests: `ingest/tests/test_datasource_template_instance.py` + existing datasource config/admin tests pass (`25 passed, 1 warning`).
