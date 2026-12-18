# 032 - Reduce source demands before scheduling

- Status: closed
- Priority: high
- Owner: unassigned
- Related: `docs/ingestion.md`, `docs/data-model.md`, `docs/todos/closed/017-cache-demand-planner-scheduler.md`, `docs/todos/closed/018-materialization-cache-gc.md`, `docs/todos/open/031-infer-dataset-source-demands-sync-api.md`

## Goal

Resolve and reduce inferred dataset-source demands per source before scheduler execution so redundant pulls are avoided while every active dataset demand is still satisfied.

## Scope

- Update demand planning/scheduling to consume inferred dataset-source demand declarations (ticket 031).
- Group declarations by execution bucket before pulling:
  - bucket key: `target_source_id`, `target_capability_id`, `aggregation_method`, `aggregation_window` (normalized).
  - different aggregation/window/method => separate buckets (no merge).
- Reduce each bucket:
  - contributing `dataset_ids` = all active datasets referencing that bucket.
  - effective `refresh_interval_hours` = minimum refresh interval across contributing declarations (most frequent wins).
  - enabled when any contributing declaration is enabled.
  - compute due/window from the reduced bucket, not per dataset row.
- Execute at most one pull per reduced due bucket/window (dedup/idempotency by bucket job key, not dataset id).
- Preserve per-source safety/rate-limit behavior but do not starve distinct required buckets incorrectly.
- Record run/cache metadata with satisfied dataset IDs/count and bucket key/window (redacted, no secrets).
- Filters remain downstream-only and must not affect pull planning/bucket keys.
- Keep "no active demand => no pull" invariant.

## Non-goals

- No pull-time filter evaluation.
- No per-source override UI.
- No side-effecting capability scheduling by default.
- No change to canonical read/query semantics except scheduler/materialization inputs.

## Design questions / assumptions

- Confirmed: a single API source can have multiple demands across multiple datasets.
- Confirmed: reduce/collapse redundant demands before entering scheduler execution.
- Confirmed: separate buckets for different agg/window/method across datasets.
- Confirmed: all filters are downstream-only.
- For equal bucket keys, min refresh interval satisfies all datasets. Larger-window/lower-frequency datasets are covered by more frequent pulls.
- Cache freshness/GC should treat a bucket window as referenced while any contributing dataset declaration remains active.

## Acceptance criteria

- [x] Multiple datasets referencing the same source+capability+aggregation+window collapse to one reduced pull plan/execution per window.
- [x] Reduced refresh interval is the minimum across contributing dataset declarations.
- [x] Different aggregation/window/method for the same source produce separate reduced buckets/plans.
- [x] A source referenced by multiple datasets is pulled no more than necessary for reduced due buckets.
- [x] No active declarations means no pull planned/executed.
- [x] Run summaries/cache metadata record satisfied dataset IDs/count for reduced executions (no secrets).
- [x] Tests cover reduction, min-refresh selection, bucket separation, dedupe/idempotency, multi-dataset same-source behavior, and no-demand behavior.

## Files likely touched

- `ingest/transducer_ingest/datasources/demand_planner.py`
- `ingest/transducer_ingest/datasources/scheduler.py`
- `ingest/transducer_ingest/datasources/cache_store.py`
- `ingest/transducer_ingest/datasources/dataset_demand_store.py`
- `ingest/tests/test_datasource_demand_planner_scheduler.py`
- `ingest/tests/test_datasource_cache_gc.py` (or new reduction tests)
- `docs/ingestion.md`
- `docs/data-model.md`

## Notes

- This ticket depends on ticket 031 provenance shape; do not implement by discarding per-dataset provenance.
- The reducer is the place to make "same source, multiple datasets" efficient without losing demand ownership.


## Implementation notes (2026-05)

- demand_planner.plan_reduced_source_pulls() reduces enabled, schedulable dataset-source demands by bucket (	arget_source_id + 	arget_capability_id + normalized aggregation_method/window). Min 
efresh_interval_hours wins; deterministic hourly window is computed from reduced interval.
- Scheduler executes one pull per reduced due bucket (bucket job key, no dataset id) and records contributing dataset IDs/count in run summary; it records planned/refreshed cache windows per contributing dataset for provenance/linkage.
- Per-source tick rate limit still applies (distinct deferred buckets remain due on later ticks); no active demand => no planned/executed pulls.
- Filters remain downstream-only (not part of bucket key/planning).
