# 006 - Datasource module foundation

- Status: closed
- Priority: high
- Owner: unassigned
- Related: `docs/external_APIs/825-347-003-User guide - Webcomm data protocols (002).pdf`, `docs/external_APIs/9700-SolSat-5-API-instructions.pdf`, `docs/ingestion.md`, `docs/architecture.md`, `docs/todos/open/012-host-secret-anchor-credential-store.md`

## Goal

Create a standalone `datasources` module that separates data access (endpoint definitions) from schema mapping (transformations), so new external APIs can be onboarded by configuration instead of bespoke loader code.

## Scope

- Add a new package under `ingest/transducer_ingest/datasources/` (standalone; no changes to existing upload/XLE worker flow).
- Define typed config models for:
  - **Endpoint/source definition**: source id/name, connector type, execution engine, base URL/operation target, auth requirements (by credential reference), request parameters/headers/body templates, response format, timeout/retry policy, cursor/window settings, provenance defaults.
  - **Transformation definition**: input selector/format, timestamp parsing/timezone rules, field mappings, constants/defaults, identity keys (`source_event_key`, `source_record_key`, `observation_key`), target schema kind.
- Define a credential-reference model used by endpoint auth (no raw secrets in source config): e.g. `credential_ref` / provider ref + auth kind metadata.
- Implement a secret-provider interface (`resolve`, `describe/test_resolve`; write-capable providers also support `store`/`rotate`/`delete` metadata operations) with read-only providers for `env:`, file/path, and Docker/host-secret refs.
- Design provider interface to support the confirmed VM pattern: host secure-system master key (Docker secret / host file) + encrypted app-managed credential store (write path implemented under ticket 012/010).
- Implement config loading/validation (YAML and/or JSON) with clear error messages.
- Implement registries for connector/transform/loader types (allowlisted names only; no arbitrary code execution).
- Add CLI skeleton (`transducer-ingest source ...` or equivalent) for `list` and `validate` against config files.
- Add example/template configs (no secrets) for MACE WebComm download and SolSat 5 / ROM RDIws based on the PDFs in `docs/external_APIs/`.

## Non-goals

- No network calls or live API integration (covered by later tickets).
- No database writes or worker/queue integration.
- No dashboard/UI changes.
- No credentials committed to the repo.
- No plaintext secret storage in config files.

## Design questions / assumptions

- **Confirmed:** VM credential anchor is a host secure-system master key (Docker secret / host-mounted file) plus an encrypted app-managed credential store; UI can create/rotate credentials without placing plaintext secrets in config.
- **Assumption:** config format is YAML/JSON files in a dedicated directory (e.g. `ingest/config/datasources/`) with credential/secret references.
- **Assumption:** read-only `env:` / file / Docker-secret refs remain supported for bootstrap/local tooling compatibility; Windows host tooling may use Windows Credential Manager-backed refs outside the VM runtime.
- **Assumption:** MACE integration target is the download endpoint (`GET /download`, HTTP Basic auth) described in the PDF; WebComm push-receiver support is deferred.
- **Assumption:** SolSat integration uses SOAP operations over the documented WSDL/ASMX endpoint; `GetUnitData`/`GetLastRecord` are preferred for idempotent pulls, `GetQueuedData` is opt-in because it has delivery side effects.
- **Question:** confirm preferred config format (YAML vs JSON vs TOML) and whether configs live in-repo as templates plus local env-specific overrides.
- **Question:** confirm canonical initial target is `observation.*` only (no legacy `transducer.*` mirror for new API sources).

## Acceptance criteria

- [ ] `datasources` package exists with documented config models for endpoint definitions and transformations.
- [ ] Endpoint auth config uses credential references (no embedded plaintext secrets).
- [ ] Secret-provider interface supports read-only `env:`/file/Docker-secret resolution and is extensible to the confirmed host-key + encrypted-store provider.
- [ ] Sample MACE and SolSat config templates validate successfully.
- [ ] Invalid configs fail with actionable validation errors (missing auth ref, unknown connector/transform type, bad field mapping, etc.).
- [ ] Secret references resolve/describe without exposing raw secret values in CLI output or validation errors.
- [ ] CLI can list and validate configured sources without making network or DB calls.
- [ ] Unit tests cover config parsing/validation and secret-ref resolution/redaction.

## Files likely touched

- `ingest/transducer_ingest/datasources/**`
- `ingest/transducer_ingest/cli.py`
- `ingest/pyproject.toml` (only if deps/entry points are needed)
- `ingest/config/datasources/*.example.*` (or equivalent)
- `ingest/tests/test_datasource_*.py`
- `docs/ingestion.md` (reference/update when implemented)

## Notes

Keep the module runnable standalone (CLI) so it can be exercised before worker/UI integration.

