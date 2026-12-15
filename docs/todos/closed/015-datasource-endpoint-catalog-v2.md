# 015 - Datasource endpoint catalog v2 (metadata + mappings)

- Status: closed
- Priority: high
- Owner: unassigned
- Related: `docs/architecture.md`, `docs/data-model.md`, `docs/ingestion.md`, `docs/decisions.md` (ADR-032), tickets 006-010/012

## Goal

Extend datasource configuration from a basic fetch/transform recipe into a validated endpoint catalog that can drive dataset-declared demand planning.

## Scope

- Define datasource config schema v2 (backward-compatible with v1 where practical) for:
  - stable `source.id`, `api_name`, `protocol`, owner/contact, tags/labels, enabled flag.
  - endpoint/capability catalog (operation name/id, generic pull kind, HTTP/SOAP operation details, param schema/defaults, pagination/window/cadence constraints, idempotency/side-effect flags, replayability).
  - credential requirements by reference (`credential_schema` required fields + `cred:` ref binding); no plaintext secret values.
  - API response/input schema metadata and explicit source->canonical DB schema mappings (field type, unit, parameter, timestamp/timezone, location/identity mapping).
- Add validation rules in `transducer_ingest.datasources.config` / models / registry for the new metadata.
- Add/refresh example configs (MACE, SolSat) to v2 shape with documented mapping metadata.
- Update CLI validation/list output to show safe catalog metadata (no secrets).
- Add unit tests for schema validation, backward compatibility, and redaction.

## Non-goals

- No scheduler or automatic pull execution.
- No DB schema changes for dataset demand/cache tables (ticket 016/018).
- No dashboard UI changes (ticket 019).
- No new connector runtime beyond metadata/validation needed for catalog support.

## Design questions / assumptions

- **Assumption (per direction):** Datasets will target endpoint/capability IDs declared in this catalog.
- **Assumption:** `cred:` encrypted-store refs remain the preferred secret source; `credential_schema` validates required payload fields on create/rotate/test.
- **Question:** keep v1 loader-compatible fields alongside v2 capability blocks, or introduce a strict v2 with a migration tool.
- **Question:** canonical mapping target should use observation semantic names first (location/parameter/unit/observed_at/value/quality), not physical table/column coupling.

## Acceptance criteria

- [x] Datasource config schema v2 is documented and validated.
- [x] Config supports explicit API name/protocol, capability catalog, generic pull-kind mapping, and side-effect/replayability metadata.
- [x] Config supports credential schema requirements and secret references only (no plaintext values).
- [x] Config supports explicit API-schema to canonical-DB-schema mappings with type/unit/time rules.
- [x] MACE and SolSat example configs validate under v2 and preserve current safe auth-ref patterns.
- [x] Validation errors are actionable and do not leak secret values.
- [x] Tests cover valid v2, invalid mappings, missing credential schema/ref, bad capability metadata, and v1 compatibility (if retained).

## Files likely touched

- `ingest/transducer_ingest/datasources/models.py`
- `ingest/transducer_ingest/datasources/config.py`
- `ingest/transducer_ingest/datasources/registry.py`
- `ingest/transducer_ingest/datasources/secrets.py`
- `ingest/config/datasources/*.example.yaml`
- `ingest/tests/test_datasource_*.py`
- `docs/ingestion.md`
- `docs/architecture.md`

## Notes

This ticket makes dataset-driven planning possible; it should not change runtime pull behavior by itself except stricter validation/metadata.


## Implementation notes (2026-12-15)

- Added v2 datasource catalog models in `ingest/transducer_ingest/datasources/models.py` (`EndpointCapability`, `CredentialSchema`, `SchemaMapping`, source/api metadata fields).
- Extended config parsing/validation in `ingest/transducer_ingest/datasources/config.py`:
  - accepts v1 and v2 (`version` 1|2), v2 requires `api_name`/`protocol` and `transform.input_schema`+`mappings`.
  - validates capability catalog (IDs unique, allowed generic pull kinds, side-effect/replayability flags) and credential schema required fields (secret refs/cred refs only).
  - validates canonical mapping targets/types/timezone metadata for observation-result mappings.
- Extended registry allowlists (`GENERIC_PULL_KINDS`, canonical target fields) in `ingest/transducer_ingest/datasources/registry.py`.
- Updated CLI safe summary output to include `api_name/protocol/capabilities` (`ingest/transducer_ingest/datasources/cli.py`).
- Refreshed MACE/SolSat example configs to v2 catalog shape with mappings and credential schema; kept secret refs only (`ingest/config/datasources/*.example.yaml`).
- Added v2 config tests and kept v1 compatibility coverage (`ingest/tests/test_datasource_config.py`).

## Validation

- `cd ingest && ..\.venv\Scripts\python.exe -m pytest -q tests/test_datasource_config.py tests/test_datasource_cli.py tests/test_datasource_credential_store.py tests/test_datasource_http_pull.py tests/test_datasource_mace_transform.py tests/test_datasource_solsat_soap.py tests/test_datasource_loader.py` (35 passed, 1 skipped)
- `cd ingest && ..\.venv\Scripts\python.exe -m transducer_ingest.cli source validate --config config/datasources` (2 configs OK)
