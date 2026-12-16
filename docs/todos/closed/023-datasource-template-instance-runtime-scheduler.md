# 023 - Runtime/scheduler support for datasource instances

- Status: closed
- Priority: high
- Owner: unassigned
- Related: `docs/todos/closed/021-datasource-template-instance-schema-model.md`, `docs/todos/closed/022-datasource-template-instance-admin-api.md`, `docs/todos/closed/017-demand-planner-scheduler.md`, `docs/todos/closed/018-demand-cache-staleness-retention.md`

## Goal

Ensure datasource execution paths run only resolved, credentialed datasource instances (never templates) so template reuse does not break scheduling, status, or ingest behavior.

## Scope

- Runtime loading/resolution:
  - Runner/worker/datasource execution paths load runnable configs as instances only.
  - Resolve effective runtime config from template + instance overrides + credential bindings before connector/transform execution.
  - Fail safely with clear, redacted errors when an instance is missing required bindings or references an invalid/disabled template.
- Scheduler/planner:
  - Demand planner/scheduler considers enabled runnable instances only; templates are ignored.
  - Status/run/audit records continue to attach to instance config IDs.
- CLI/admin-adjacent runtime commands (if applicable): datasource run/test paths accept/handle instance resolution consistently.
- Tests for instance resolution execution, template non-runnability, and scheduler filtering.

## Non-goals

- No dashboard Templates/Instances UI (ticket 024).
- No new connector/transform types.
- No change to dataset-demand semantics beyond selecting runnable instance configs.

## Design questions / assumptions

- Existing migrated instance rows (no template_id) execute exactly as before.
- Templates may be referenced by instances but are never directly scheduled/executed.
- Disabling a template prevents dependent instances from resolving/running; validation surfaces an explicit redacted error while admin validation of the template definition itself remains available (documented in `docs/ingestion.md`).

## Acceptance criteria

- [x] Scheduler/runner ignore templates and execute only enabled runnable instances.
- [x] Instance execution uses resolved effective config (template+overrides+bindings) and existing secret-ref resolution rules.
- [x] Template execution attempts fail with a clear safe error (or are not invokable as runnable configs).
- [x] Existing instance-style configs continue to run unchanged.
- [x] Tests cover scheduler selection, resolved execution, missing-binding failures, and template non-runnability.

## Files likely touched

- `ingest/transducer_ingest/datasources/runner.py`
- `ingest/transducer_ingest/datasources/scheduler.py`
- `ingest/transducer_ingest/datasources/config_store.py`
- `ingest/transducer_ingest/worker.py` (if needed)
- `ingest/transducer_ingest/cli.py` (if needed)
- `ingest/tests/test_datasource_scheduler.py`
- `ingest/tests/test_datasource_runner.py` / related tests
- `docs/ingestion.md`

## Notes

- Keep logs/errors redacted (no secrets, no credential payloads).


## Implementation notes

- Runner `load_source` now resolves via `DbConfigStore.parse_record(..., require_runnable=True)` for DB-sourced configs; `test_connection`/`dry_run_source` and CLI file-based loads reject `kind=template` with a clear non-runnable error.
- Scheduler passes `cfg_store.resolve_source_dict(cfg)` into the runner so instances execute from the effective template + overrides + bindings config; audit/status runs still key to the instance `config_id`.
- Demand planner and scheduler skip `kind=template` configs with `template_not_runnable` and only plan enabled instances. Instances without a template (including migrated rows) follow the existing path unchanged.
- Resolution rejects missing/disabled/invalid templates and missing required bindings with redacted `ConfigError`s; no secret values are included in errors, logs, or results.
- Tests: scheduler template filtering/planner reason, runner non-runnable templates, template disabling, resolved bindings/overrides, and all prior admin/config/datasource tests remain green (38 passed).
