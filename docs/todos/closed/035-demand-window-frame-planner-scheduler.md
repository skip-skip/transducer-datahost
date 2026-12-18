# 035 - Demand window/frame schema, planner, and scheduler

- Status: closed
- Priority: high
- Owner: unassigned
- Related: `docs/ingestion.md`, `docs/data-model.md`, `docs/todos/closed/031-infer-dataset-source-demands-sync-api.md`, `docs/todos/closed/032-reduce-source-demands-before-scheduling.md`, `docs/todos/open/033-dataset-window-frame-sync-state-model.md`, `docs/todos/open/034-datasets-window-frame-ui.md`

## Goal

Make inferred API demand use a configurable coverage window (days + today/fixed end date) and an explicit aggregation frame, and propagate both through sync, planning, dedup, scheduling, and cache metadata.

## Scope

- DB schema/migration/init updates (destructive acceptable): extend `ingest.dataset_demand` (and any cache metadata as needed) to store window spec + frame explicitly (replace/compat-map legacy `aggregation_window` naming to `frame`).
  - Suggested fields: `window_days int>=1`, `window_end_mode text`, `window_end_date date nullable`, `frame jsonb` (or equivalent normalized shape).
- `dataset_demand_store`:
  - validate/normalize new window/frame fields; accept legacy `aggregation_window` as `frame` for compat where practical.
  - persist/return fields in upsert/list/get/sync; keep per-dataset-source provenance PK `(dataset_id,target_source_id)`.
  - sync payload accepts new `sync` shape from dashboard.
- Admin API/client: pass through new sync fields; keep redacted/safe validation errors.
- Planner (`demand_planner.py`):
  - compute data coverage window from window spec (not from refresh interval):
    - `today` (sliding): end = UTC hour floor (deterministic) (or equivalent deterministic “now” boundary), start = end - `window_days` days.
    - `fixed_date`: end = end-of-selected-day UTC (exclusive), start = end - `window_days` days (covers exact N-day range ending on selected day).
  - keep refresh cadence (`refresh_interval_hours`) for due calculation; min refresh wins per reduced bucket.
  - bucket identity/job key includes `source + capability + aggregation_method + frame + window_spec` (normalized) plus computed window start/end for job key as appropriate; different window spec/frame/method => separate bucket.
- Scheduler (`scheduler.py`): carry window spec/frame in planned/executed/skipped summaries and runtime demand metadata; record cache windows per contributing dataset with frame/window metadata; preserve “no active demand => no pull”, per-source rate limiting, and idempotent success guard.
- Cache store/GC metadata: align field naming/storage for frame/window metadata (destructive migration acceptable).
- Docs: update `docs/dashboard.md`, `docs/ingestion.md`, `docs/data-model.md` to define window vs frame semantics.

## Non-goals

- No actual frame-based aggregation/materialization computation beyond config/plumbing unless already supported.
- No pull-time filtering.
- No per-source overrides.
- No new secret-bearing config.

## Design questions / assumptions

- Destructive DB migration/data reset acceptable.
- Fixed-date windows are deterministic and become idempotently “already satisfied” for the same computed window/job key after success (refresh cadence may re-check but should not duplicate pulls).
- Sliding (“today”) windows advance over time, producing new due windows/job keys as the boundary moves.
- Frame default remains 1 hour (`{size:1,unit:"hour"}`) to preserve current behavior.

## Acceptance criteria

- [x] Demand sync/store persists window spec + frame for inferred dataset-source demands.
- [x] Planner computes coverage window from `window_days` + end mode/date; today mode slides, fixed mode is exact/deterministic.
- [x] Reduced bucket identity separates different window specs/frames/methods and collapses identical ones (min refresh wins).
- [x] Scheduler summaries/cache metadata include window spec + frame + contributing dataset IDs/count (no secrets).
- [x] No active demand => no planned/executed pulls; idempotency/due behavior covered by tests.
- [x] Tests cover fixed/today window computation, frame normalization/compat, bucket separation, min-refresh reduction, and scheduler metadata/idempotency.
- [x] Docs updated for window vs frame semantics.

## Files likely touched

- `db/init/10_dataset_demand.sql`
- `db/migrations/0010+` (new migration)
- `db/init/11_cache_demand.sql` / cache migration as needed
- `ingest/transducer_ingest/datasources/dataset_demand_store.py`
- `ingest/transducer_ingest/datasources/demand_planner.py`
- `ingest/transducer_ingest/datasources/scheduler.py`
- `ingest/transducer_ingest/datasources/cache_store.py`
- `ingest/transducer_ingest/service/admin_app.py`
- `dashboard/transducer_dashboard/admin_client.py`
- `ingest/tests/test_dataset_demand_store.py`
- `ingest/tests/test_admin_api_dataset_demands.py`
- `ingest/tests/test_demand_planner.py`
- `ingest/tests/test_demand_scheduler.py`
- `docs/ingestion.md`
- `docs/data-model.md`
- `docs/dashboard.md`

## Implementation notes

- Added db/migrations/0011_dataset_demand_window_frame.sql (destructive, no psql meta-commands/explicit transaction) to backfill/rename demand window/frame fields and recreate cache.v_materialized_window.
- Persisted/validated window spec + frame in store/API/scheduler planner; legacy ggregation_window accepted as frame alias on input and exposed as compat alias in API output.
- Coverage windows are spec-driven (	oday = UTC hour floor, ixed_date = end-of-selected-day UTC exclusive, N-day range). Refresh cadence remains due-check policy; bucket/job identity includes source/capability/method/frame/window spec + computed bounds.
- Verification (not DB-applied): python -m py_compile on changed Python files; python -m pytest -q tests/test_dataset_demand_store.py tests/test_admin_api_dataset_demands.py tests/test_demand_planner.py tests/test_demand_scheduler.py in ingest/ (37 passed).
