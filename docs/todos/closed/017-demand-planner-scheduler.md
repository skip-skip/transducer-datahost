# 017 - Demand planner and scheduler for dataset-driven API pulls

- Status: closed (first slice)
- Priority: high
- Owner: unassigned
- Related: `docs/architecture.md`, `docs/ingestion.md`, `docs/decisions.md` (ADR-032), tickets 015/016/018

## Goal

Plan and execute external API pulls based on active Dataset demand declarations, with no scheduled refresh for unreferenced data.

## Scope

- Implement demand compiler/planner:
  - read active dataset demand definitions.
  - resolve target endpoint/capability + mapping metadata.
  - compute pull windows and aggregation/materialization instructions.
  - emit deterministic pull jobs keyed by dataset/source/window/aggregation.
- Implement scheduler loop/service (or worker mode) that:
  - runs on a fixed tick (e.g. every 5 minutes) but schedules only datasets whose 1-hour increment cadence is due.
  - skips disabled datasets and datasets with no valid demand.
  - records planned/started/success/failed/skipped runs with audit metadata (no secrets).
- Integrate with datasource connectors/transforms/load path using existing secret-ref resolution.
- Add safety guards:
  - side-effecting operations are not auto-scheduled unless explicitly allowed by config/policy.
  - per-source concurrency/rate limiting/backoff.
  - idempotent job keys to avoid duplicate pulls/materializations.

## Non-goals

- No downstream dataset filter evaluation changes in chart/query path (must remain downstream of DB/cache).
- No dashboard editor UI (ticket 019).
- No eviction/space GC logic beyond marking stale eligibility hooks (ticket 018).

## Design questions / assumptions

- **Assumption (locked):** Scheduler plans API pulls based on Dataset API declarations.
- **Assumption (locked):** Refresh frequency is in 1-hour increments.
- **Assumption:** scheduler uses DB state (`ingest.datasource_state`/run tables + dataset demand tables), not local JSON cursor files.
- **Question:** deploy as separate compose service vs mode inside existing ingest worker.

## Acceptance criteria

- [x] Active dataset demand produces planned pull jobs with endpoint, window, aggregation method, and aggregation window size.
- [x] No active demand => no scheduled API pull for that source/dataset.
- [x] Refresh cadence honors 1-hour increments and due-time calculation.
- [x] Runs are audited with status/timestamps/counts/errors; no secrets in logs/records.
- [x] Side-effecting capabilities are blocked from auto-scheduling by default.
- [x] Duplicate scheduling is prevented by idempotent planning/job keys.
- [x] Tests cover planning, due/skip logic, disabled/no-demand cases, and side-effect guardrails.

## Files likely touched

- `ingest/transducer_ingest/datasources/*` (planner/scheduler/runner integration)
- `ingest/transducer_ingest/cli.py` (scheduler command/mode)
- `ingest/transducer_ingest/service/*` (worker/service wiring)
- `db/migrations/*` (run/plan tables if needed)
- `docker-compose.yml` / env docs
- `docs/ingestion.md`
- `docs/operations.md`

## Notes

The scheduler is demand-driven only. Manual `source load` may remain for debugging but should not be the primary production path.


## Implementation notes (2026-12-15, first slice)

- Added demand planner (`ingest/transducer_ingest/datasources/demand_planner.py`): compiles active dataset demand + datasource capability metadata into deterministic hourly-aligned pull jobs (window, agg method/window, job key) with due/skip reasons.
- Added scheduler executor (`ingest/transducer_ingest/datasources/scheduler.py`): one-tick run (`dry_run` supported), per-source single-job-per-tick guard, side-effect capability blocking by default, duplicate-job skip via existing success `job_key` in `ingest.datasource_run.summary`, and run/status auditing in `ingest.datasource_run`/`ingest.datasource_state`.
- Integrated manual command: `transducer-ingest scheduler --once [--dry-run] [--json] [--limit]` (`ingest/transducer_ingest/cli.py`).
- Extended datasource runner to load from in-memory/source-dict configs and accept an existing DB connection for scheduler use (`ingest/transducer_ingest/datasources/runner.py`).
- Preserved v2 catalog metadata when loading DB-stored datasource configs (`ingest/transducer_ingest/datasources/config_store.py`).

## Remaining / follow-up

- Daemon/loop mode or compose service wiring (currently `--once` command only).
- Explicit per-source concurrency/backoff policy beyond one-job-per-source-per-tick.
- Cache/materialization + stale/GC behavior (ticket 018) and dashboard control/visibility UI (ticket 019).

## Validation

- `cd ingest && ..\.venv\Scripts\python.exe -m py_compile transducer_ingest/datasources/demand_planner.py transducer_ingest/datasources/scheduler.py transducer_ingest/datasources/runner.py transducer_ingest/datasources/config_store.py transducer_ingest/cli.py`
- `cd ingest && ..\.venv\Scripts\python.exe -m pytest -q tests/test_demand_planner.py tests/test_demand_scheduler.py tests/test_dataset_demand_store.py tests/test_datasource_config.py tests/test_datasource_loader.py` (29 passed, 1 skipped)
