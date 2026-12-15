# 010 - Datasource config store and admin API

- Status: closed
- Priority: high
- Owner: unassigned
- Related: `docs/todos/open/006-datasource-module-foundation.md`, `docs/todos/open/009-datasource-observation-loader.md`, `docs/todos/open/012-host-secret-anchor-credential-store.md`, `api/transducer_api/app.py`

## Goal

Provide a management/control-plane API for datasource configurations, credential references, connection tests, and run/status visibility so a frontend config page can fully configure API access safely.

## Scope

- Add a config-store abstraction for datasource definitions:
  - file-backed store for standalone/local CLI use;
  - DB-backed store for shared/service use (recommended for UI).
- Define persisted config record shape (id, name, enabled, endpoint_config, transform_config, version, timestamps, updated_by/label metadata).
- Define credential metadata record shape (id, name, kind, provider, scope, created/updated, last_rotated, status/last_test metadata) with no secret value fields in API responses.
- Add source-state/run persistence for UI status:
  - last run/success/error timestamps,
  - cursor/state summary,
  - last test result summary,
  - last payload hash/ref and row counts,
  - credential reference/version used (metadata only).
- Add admin/management endpoints (separate from read-only API) for:
  - list/create/get/update/delete datasource configs,
  - list/create/update/rotate/delete credential metadata/secret material (write-only secret payloads),
  - validate config,
  - test connection (side-effect-free; supports stored credential ref or one-time secret payload for "test before save"),
  - manual run trigger (optional, can be stubbed if runner not wired),
  - status/run history.
- Enforce admin auth (separate token/role from read and upload tokens).
- Redact secrets in all API responses/logs; return secret references/presence only.

## Non-goals

- No dashboard page implementation (covered by UI ticket).
- No public/anonymous access.
- No direct DB credential exposure to browser clients.
- No scheduler/cron automation (manual trigger/status first).
- No returning or logging plaintext credentials.

## Design questions / assumptions

- **Confirmed:** VM credential anchor is host secure-system master key (Docker secret / host-mounted file) + encrypted app-managed credential store.
- **Assumption:** the read API remains read-only; config/credential/test endpoints live in a separate management surface (new service or clearly separated admin router/app).
- **Assumption:** DB-backed config/credential metadata is the source of truth for shared UI edits; file configs remain import/export/standalone dev inputs.
- **Assumption:** "test before save" is supported via one-time secret payloads that are not persisted unless explicitly saved.
- **Question:** should the admin surface be a new `config-api` service, or an admin-only router mounted in an existing internal service?
- **Question:** should config/credential edits require optimistic concurrency/version checks (recommended) to prevent silent overwrites?
- **Question:** where should manual runs execute in service mode (inline request, background job, or enqueue to worker)?

## Acceptance criteria

- [x] Datasource configs can be created/listed/updated/deleted via API using admin auth.
- [x] Credentials can be created/rotated/deleted via write-only API flows; list/get return metadata only.
- [x] Validation and connection-test endpoints return structured, redacted results.
- [x] Connection test supports stored credential refs and one-time "test before save" secrets without persisting them by default.
- [x] Status endpoint returns last run/test state and cursor summary for each source.
- [x] Read tokens and upload tokens cannot access admin config/credential endpoints.
- [x] Secret values are never returned by list/get/test/status endpoints or logs.
- [x] API tests cover auth boundaries, CRUD validation, redaction, and status responses.

## Files likely touched

- `ingest/transducer_ingest/datasources/config_store.py` (new)
- `ingest/transducer_ingest/datasources/models.py`
- `ingest/transducer_ingest/datasources/secrets.py` / provider modules (new)
- `api/` or new service package for admin endpoints
- `db/migrations/*_datasource_config*.sql` (if DB-backed store chosen)
- `docs/architecture.md`
- `docs/data-model.md`
- `docs/operations.md`

## Notes

Design this API so the dashboard can call it server-side through an admin client (same pattern as existing `ReadClient`).


## Implementation notes (2026-12-15)

- Added DB-backed config/state/run store: `ingest/transducer_ingest/datasources/config_store.py` plus migrations/init `0004/08_datasource_config.sql`.
- Added separate admin FastAPI app in ingest service package: `ingest/transducer_ingest/service/admin_app.py` (`create_admin_app`) with `ADMIN_API_TOKENS` auth (separate from read/upload tokens).
- Endpoints: datasource CRUD, validate, test-connection (stored config + unsaved/test-before-save with one-time secret overrides not persisted), status, runs; credential list/create/get/rotate(put)/delete (metadata only).
- `parse_source_config()` added for in-memory/DB config validation; secrets redaction preserved.
- Manual run trigger endpoint intentionally deferred (not required for UI config/status/test v1); run history read endpoint included.
- Tests: `ingest/tests/test_admin_api.py` (auth boundary, CRUD, credential redaction, no payload exposure).
