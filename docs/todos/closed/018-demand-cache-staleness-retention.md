# 018 - Demand-controlled cache materialization, staleness, and retention

- Status: closed (first slice)
- Priority: high
- Owner: unassigned
- Related: `docs/architecture.md`, `docs/data-model.md`, `docs/decisions.md` (ADR-032), tickets 016/017

## Goal

Make the main project DB an intermediate demand-controlled cache: materialize data needed by active datasets, mark unreferenced data stale, stop refreshing it, and retire it under space/age policy.

## Scope

- Define cache/materialization storage model (schema/tables or designated cache tier) for demand-referenced data.
- Materialize pull results into canonical-schema-compatible records/views with aggregation/window provenance.
- Track demand/reference/freshness metadata per series/window (or equivalent): active refs, last referenced/accessed, last refreshed, stale-after, retire-after.
- Implement staleness and GC worker/job:
  - unreferenced data => mark stale and exclude from scheduler refresh.
  - stale/unreferenced data => retire/delete/compact when space/age thresholds require.
  - emit audit metrics (rows/bytes reclaimed, candidates, errors).
- Add replayability guardrails:
  - do not auto-evict non-replayable source data unless explicit archive/retention policy allows.
  - preserve raw payload/archive metadata when required for rebuild/audit.

## Non-goals

- No dataset CRUD UI (ticket 016/019).
- No new external connector protocol implementations.
- No change to canonical downstream filter semantics (filters remain downstream of DB/cache).

## Design questions / assumptions

- **Assumption (locked):** Main DB is an intermediate cache for demand-referenced data.
- **Assumption (locked):** Unreferenced data should become stale, not be API-refreshed, and be retired as space depletes.
- **Question:** implement as separate `cache.*` schema vs policy-driven partitions/tables in `observation.*`.
- **Question:** space-pressure source of truth (Postgres table size, volume free %, or both) and operator thresholds.

## Acceptance criteria

- [ ] Materialized cache rows are linked to dataset demand and aggregation/window metadata.
- [x] Data not referenced by any active dataset is marked stale and excluded from refresh planning.
- [x] GC retires stale/unreferenced data according to configured age/space policy.
- [x] GC never deletes control-plane/audit/config/credential records.
- [x] Non-replayable sources are protected by explicit policy (no silent data loss).
- [x] Metrics/logs/reporting expose stale candidates, refreshed windows, and reclaimed storage.
- [x] Tests cover reference counting/staleness transitions, GC eligibility, and replayability guardrails.

## Files likely touched

- `db/migrations/*cache*.sql` / `db/init/*cache*.sql`
- `ingest/transducer_ingest/datasources/*` (materializer/GC/scheduler hooks)
- `api/transducer_api/*` or read views (cache-backed reads)
- `docs/data-model.md`
- `docs/operations.md`
- `docs/architecture.md`

## Notes

This ticket enforces the "demand-controlled cache" invariant; scheduler and UI must treat cache eligibility as policy-driven, not best-effort.


## Implementation notes (2026-12-15, first slice)

- Added cache metadata schema/migration: `db/init/11_cache_demand.sql`, `db/migrations/0007_cache_demand.sql`.
  - `cache.dataset_window`: demand/window materialization metadata (dataset/source/capability/window/agg/job key), active_ref/stale/retire timestamps, refresh/access metadata, replayable flag.
  - `cache.dataset_window_payload`: provenance links to `observation.source_file` (no observation row deletion by GC).
  - `cache.gc_run`: GC audit/metrics. `cache.v_materialized_window` for visibility.
- Added cache store + GC: `ingest/transducer_ingest/datasources/cache_store.py`, `ingest/transducer_ingest/datasources/cache_gc.py`.
  - Scheduler marks planned/refreshed windows and marks windows for disabled/absent demand as stale/unreferenced.
  - `run_cache_gc_once` retires only stale/unreferenced/replayable cache metadata/link rows; skips non-replayable candidates; never deletes `observation.*`.
- Added CLI command: `transducer-ingest cache-gc [--dry-run] [--limit] [--json]`.

## Remaining / follow-up

- Actual materialized observation-row cache tier/partitioning and query routing (this slice stores window metadata/provenance, not duplicated observation rows).
- Space-pressure-driven thresholds from volume/DB size (current policy is age/retire_after based).
- Dashboard/admin visibility for stale/retired windows (ticket 019).

## Validation

- `cd ingest && ..\.venv\Scripts\python.exe -m py_compile transducer_ingest/datasources/cache_store.py transducer_ingest/datasources/cache_gc.py transducer_ingest/datasources/scheduler.py transducer_ingest/cli.py`
- `cd ingest && ..\.venv\Scripts\python.exe -m pytest -q tests/test_demand_scheduler.py tests/test_demand_planner.py tests/test_cache_gc.py` (12 passed)
