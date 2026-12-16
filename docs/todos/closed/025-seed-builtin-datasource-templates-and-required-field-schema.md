# 025 - Seed built-in datasource templates and required-field schema

- Status: closed
- Priority: high
- Owner: unassigned
- Related: `docs/todos/closed/021-datasource-template-instance-schema-model.md`, `docs/todos/closed/022-datasource-template-instance-admin-api.md`, `docs/todos/closed/015-datasource-endpoint-catalog-v2.md`, `docs/ingestion.md`, `docs/data-model.md`

## Goal

Provide built-in, reusable datasource template records for **MACE WebComm** and **SolSat 5 / ROM RDIws** and make each template declare the required fields needed to create a runnable instance.

## Scope

- Add idempotent DB seed for canonical `kind='template'` datasource config rows (migration + fresh-init parity):
  - `MACE WebComm` (HTTP pull, `mace_webcomm_csv`, basic auth) based on `ingest/config/datasources/mace_webcomm.example.yaml` contract.
  - `SolSat 5 / ROM RDIws` (SOAP/WSDL, `soap_datatable`, soap_args auth) based on `ingest/config/datasources/solsat_rdiws.example.yaml` contract.
- Templates must be definition-only and secret-safe:
  - no plaintext secrets / no runtime secret refs;
  - `endpoint.credential_schema` present with required credential fields (`username`,`password` for MACE basic; `UserID`,`Password` for SolSat soap_args);
  - templates remain non-runnable by existing template guards.
- Declare template-driven required instance fields for the add-instance form (additive schema/metadata validated by config parsing). Required fields must cover what is needed to connect/configure an instance, including:
  - identity/config: instance id (`config_id`), instance name, enabled, tags;
  - credentials/bindings: every field required by `endpoint.credential_schema` (write-only binding targets, no values);
  - connection/site fields required by the connector/request/transform contract (e.g. SolSat `UnitIdent` and any required endpoint/request args; MACE required site/location/request fields needed for a runnable pull) mapped to explicit allowed `instance_bindings` / `instance_overrides` targets.
- Validation (create/update/validate):
  - non-`none` auth templates require `credential_schema` and non-empty `required_fields` (strengthen existing rule as needed);
  - every credential schema required field is represented by a required credential instance-form field/binding target;
  - required instance-form field definitions are well-formed (known type/target, unique keys, required flag honored);
  - missing required instance fields/bindings produce clear redacted `ConfigError`/validation errors on instance resolution/save.
- Keep SolSat side-effectful operations non-default (`GetQueuedData` not enabled as default pull capability).
- Tests for seeded template validation, required-field schema validation, and instance resolution with required bindings/overrides.

## Non-goals

- No dashboard UI changes (ticket 026).
- No “update frequency” / refresh cadence field on datasource instances or API endpoint config; cadence remains Dataset Demand (`ingest.dataset_demand`) only.
- No scheduler/runner behavior changes beyond existing template/instance resolution rules.
- No new secret-storage mechanism or plaintext secret handling.

## Design questions / assumptions

- Source of truth for seeded templates is DB migration/init rows (idempotent), not ad-hoc runtime file imports.
- Field schema may be carried as validated template metadata/config (exact key/name decided in implementation) but must be machine-readable by admin API/dashboard.
- Required-field validation applies to built-in templates first; existing user-created templates remain backward compatible unless/until edited into an invalid state (decide/encode in implementation).

## Acceptance criteria

- [ ] Fresh DB init and existing migrated DBs contain canonical MACE WebComm and SolSat RDIws template rows (idempotent; no duplicates).
- [ ] Both templates validate without secrets and include correct `credential_schema.required_fields` for their auth type.
- [ ] Both templates declare all required instance-creation fields (identity + credential bindings + required connection/site fields) in a machine-readable schema.
- [ ] Template validation fails with clear errors when required credential schema / required connection-field declarations are missing or malformed.
- [ ] Instance resolution/save fails with clear redacted errors when required template-declared fields/bindings are missing; succeeds when provided.
- [ ] Tests cover seed presence/shape, template validation, and required-field/binding enforcement.

## Files likely touched

- `db/migrations/0009_seed_datasource_templates.sql` (new)
- `db/init/08_datasource_config.sql` or `db/init/12_seed_datasource_templates.sql` (fresh-init parity)
- `ingest/config/datasources/mace_webcomm.example.yaml` (reference/alignment only, if needed)
- `ingest/config/datasources/solsat_rdiws.example.yaml` (reference/alignment only, if needed)
- `ingest/transducer_ingest/datasources/config.py`
- `ingest/transducer_ingest/datasources/models.py`
- `ingest/transducer_ingest/datasources/config_store.py`
- `ingest/transducer_ingest/service/admin_app.py` (validation pass-through as needed)
- `ingest/tests/test_datasource_template_instance.py`
- `ingest/tests/test_datasource_config.py`
- `ingest/tests/test_admin_api.py`
- `docs/ingestion.md`
- `docs/data-model.md`

## Notes

- Keep secret safety unchanged: templates store refs/metadata/schema only, never plaintext secret values.
- “Update frequency” remains owned by Dataset Demand; do not add refresh cadence to template/instance config or the API Endpoints UI.

