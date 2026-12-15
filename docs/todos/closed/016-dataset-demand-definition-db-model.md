# 016 - Dataset demand definition (DB-backed) for API pull planning

- Status: closed
- Priority: high
- Owner: unassigned
- Related: `docs/dashboard.md`, `docs/data-model.md`, `docs/decisions.md` (ADR-032), tickets 011/015

## Goal

Replace UI-only dataset definitions with durable DB-backed Dataset demand definitions that can be used by the scheduler to plan API pulls and by the dashboard/API for visibility.

## Scope

- Add control-plane schema (migration + init SQL) for dataset demand definitions, including:
  - dataset identity/owner/name/enabled/description/tags.
  - target datasource endpoint/capability reference (from ticket 015 catalog).
  - refresh frequency in 1-hour increments.
  - aggregation method and aggregation window size.
  - downstream filter definition based on canonical DB schema (stored as validated JSON).
  - freshness/retention policy metadata (stale-after/eligible-for-GC behavior hooks).
- Add validation rules:
  - refresh frequency is integer hours >= 1.
  - aggregation method/window are allowed and compatible with target capability.
  - target endpoint/capability exists and is enabled/compatible.
  - filter definition references canonical fields/operators only.
- Add repository/service layer for CRUD/list/get with audit timestamps/actor.
- Define migration path from existing dashboard JSON `state.datasets` into DB-backed dataset records (or dual-read compatibility shim).
- Add tests for validation, CRUD, and migration/compatibility behavior.

## Non-goals

- No scheduler execution yet (ticket 017).
- No cache materialization/GC yet (ticket 018).
- No dashboard editing UX beyond minimal API wiring needed for compatibility (ticket 019).

## Design questions / assumptions

- **Assumption (locked):** Dataset declares endpoint target, refresh frequency (1-hour increments), aggregation method, aggregation window size.
- **Assumption (locked):** Dataset filtering is downstream of main DB/cache handling and based on canonical DB schema.
- **Question:** store filter definition as JSON AST now (flexible) vs normalized rows (strict queryability).
- **Question:** retain JSON-state datasets as a UI mirror/cache after DB migration, or make DB the sole source.

## Acceptance criteria

- [x] DB migration creates durable dataset demand tables/indexes/constraints.
- [x] Dataset CRUD persists endpoint target, 1-hour refresh cadence, aggregation method, and window size.
- [x] Invalid refresh cadence/aggregation/window/endpoint refs are rejected with actionable errors.
- [x] Dataset filter definitions are validated against canonical DB schema field/operator rules.
- [x] Existing dashboard JSON datasets have a documented migration/compat path.
- [x] Tests cover schema constraints and service-level validation.

## Files likely touched

- `db/migrations/0005_dataset_demand.sql` (or next available)
- `db/init/*dataset*.sql` / grants/roles updates as needed
- `ingest/transducer_ingest/*dataset*` (new module/repo/service)
- `dashboard/transducer_dashboard/state.py` / `datasets.py` (compat only)
- `docs/data-model.md`
- `docs/dashboard.md`

## Notes

The DB-backed dataset definition is the authoritative demand source for scheduler planning; dashboard JSON should not remain the execution source of truth.


## Implementation notes (2026-12-15)

- Added DB-backed demand table `ingest.dataset_demand` (init + migration): `db/init/10_dataset_demand.sql`, `db/migrations/0006_dataset_demand.sql`.
  - Includes target source/capability, `refresh_interval_hours >= 1`, aggregation method/window JSON, filter definition JSON, freshness/retention policy hooks, audit timestamps/actors, indexes, and ingest-role grants.
- Added service/store + validation: `ingest/transducer_ingest/datasources/dataset_demand_store.py`.
  - Validates 1-hour cadence, aggregation method/window shape, canonical filter fields/operators, and target source/capability existence/enabled/schedulable against datasource config catalog.
- Added admin control-plane CRUD endpoints (token-protected, no secrets): `GET/POST/PUT/DELETE /admin/v1/dataset-demands` in `ingest/transducer_ingest/service/admin_app.py`.
- Migration/compat path (documented): existing dashboard JSON `state.datasets` remain UI-only filter sets for now; DB `ingest.dataset_demand` is the authoritative demand source for scheduler/planner work (tickets 017-019). A follow-up migration/import can map legacy JSON datasets into demand rows once endpoint/aggregation/window fields are supplied.

## Validation

- `cd ingest && ..\.venv\Scripts\python.exe -m py_compile transducer_ingest/datasources/dataset_demand_store.py transducer_ingest/service/admin_app.py`
- `cd ingest && ..\.venv\Scripts\python.exe -m pytest -q tests/test_dataset_demand_store.py tests/test_admin_api_dataset_demands.py tests/test_admin_api.py` (11 passed, 1 Starlette/httpx deprecation warning)
