# 060 - Datasource admin test-connection crashes on DbConfigStore.parse_record

- Status: closed
- Priority: high
- Owner: unassigned
- Related: `docs/todos/closed/022-datasource-template-instance-admin-api.md`, `docs/todos/closed/058-bermad-graphql-http-post-datasource-support.md`, `ingest/transducer_ingest/service/admin_app.py`, `ingest/transducer_ingest/datasources/config_store.py`, `dashboard/transducer_dashboard/workspace_datasources.py`, `ingest/tests/test_admin_api.py`

## Goal

Fix datasource-admin API connection-test/validation crash so owner dashboard instance connection tests work for stored datasource instances (including SolSat).

## Problem / evidence

Dashboard Instances page "Test connection" showed:

`Connection test failed; details were redacted.`

`transducer-datasource-admin` logs showed:

- `POST /admin/v1/datasources/solsat-test-5c6a17/test-connection HTTP/1.1" 500 Internal Server Error`
- `AttributeError: 'DbConfigStore' object has no attribute 'parse_record'`
- traceback from `ingest/transducer_ingest/service/admin_app.py` (`test_datasource_connection`) calling `store.parse_record(rec, require_runnable=True)`

The same connector path works when invoked directly from CLI (`transducer_ingest.datasources.runner.test_connection(...)` against a YAML config), confirming the runtime connector can succeed and the failure is in the admin API DB-store path.

## Scope

- Implement missing `DbConfigStore` record-resolution/parsing helpers used by admin API (`parse_record`, and required template resolution helpers) with the same semantics as existing datasource config resolution.
- Clean up misplaced Protocol method bodies in `config_store.py` so `DbConfigStore` is the concrete implementation.
- Add/update focused regression tests for admin datasource test-connection/validate path (and/or DbConfigStore parse behavior).

## Non-goals

- No datasource connector behavior changes (SolSat/HTTP/MACE logic unchanged).
- No dashboard UX changes beyond surfacing existing redacted errors once API succeeds/fails normally.
- No secret/credential model changes.

## Acceptance criteria

- [x] `DbConfigStore` supports `parse_record(...)` for stored template/instance records (including template resolution).
- [x] Admin API validate/test-connection endpoints no longer 500 due to missing `parse_record`.
- [x] Focused tests cover the regression.
- [x] Existing datasource/admin tests remain passing.

## Notes

- Root cause: `parse_record` / `_template_for` / `resolve_source_dict` were accidentally defined as concrete method bodies inside `ConfigStore` (Protocol) instead of `DbConfigStore`; `DbConfigStore` only had CRUD/status methods.
- Fix: moved those methods to `DbConfigStore` and left `ConfigStore` as pure protocol stubs.
- Added `test_db_config_store_parse_record_template_smoke` in `ingest/tests/test_admin_api.py`.
- Verification: `$env:PYTHONPATH='ingest'; .\.venv\Scripts\python.exe -m pytest ingest/tests/test_admin_api.py -q` (5 passed) and focused datasource regression suite (44 passed).
- Deployment note: rebuild/restart `transducer-datasource-admin` so the running container picks up the fix.
