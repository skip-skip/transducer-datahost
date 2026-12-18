# 031 - Infer dataset-source demands and sync API

- Status: closed
- Priority: high
- Owner: unassigned
- Related: `docs/dashboard.md`, `docs/ingestion.md`, `docs/data-model.md`, `docs/todos/closed/016-dataset-demand-definition-db-model.md`, `docs/todos/closed/019-dataset-demand-ui-api-scheduler-visibility.md`, `docs/todos/open/029-dataset-state-sources-sync-model.md`, `docs/todos/open/030-datasets-page-sources-sync-filters-ui.md`, `docs/todos/open/032-reduce-source-demands-before-scheduling.md`

## Goal

Make dataset configuration the source of truth for demand by inferring per-dataset-source demand declarations and syncing them through an internal admin/control-plane API.

## Scope

- Replace manual user-managed demand CRUD workflow with inferred demand sync derived from dataset config (`sources` + `sync`).
- Define/control-plane model for **dataset-source demand provenance** (one declaration per dataset x selected source):
  - `dataset_id`
  - `target_source_id`
  - `target_capability_id` (auto-picked)
  - `enabled`
  - `refresh_interval_hours`
  - `aggregation_method`
  - `aggregation_window`
  - `filter_definition` = `[]` (downstream-only; not used for pull planning)
  - metadata indicating inferred source (`dataset_config`) and timestamps/actor as appropriate
- DB migration/init updates (destructive migration acceptable): support multiple demand declarations per dataset and per source (do not keep PK=`dataset_id` as sole source-level record when it blocks per-source provenance).
- Admin API/store changes:
  - add a server-side sync operation for a dataset's desired inferred declarations (idempotent upsert + delete stale declarations for that dataset).
  - keep read/status endpoints needed for diagnostics/scheduler visibility; remove/retire manual-create UI dependency.
  - enforce validation/authz and redacted errors.
- Capability auto-pick (deterministic, no UI field):
  - consider enabled, schedulable, non-side-effect capabilities only.
  - prefer pull-window style/default capability when present; otherwise first eligible by stable order.
  - if no eligible capability exists, return a clear redacted validation error naming the source.
- Dashboard sync integration:
  - when a dataset's sources/sync/name/enabled state changes, sync inferred declarations.
  - when a dataset is deleted or a source is removed, delete corresponding inferred declarations.
  - local dataset config save and demand sync failures must not leak secrets; show redacted sync warning when admin API sync fails.

## Non-goals

- No user-facing demand editor/IDs/capability picker.
- No pull-time filtering from dataset operations (filters remain downstream-only).
- No side-effecting capability auto-scheduling.
- No browser-direct admin API access.

## Design questions / assumptions

- Confirmed: any editor can make dataset changes (for now); sync endpoint auth policy must allow this safely via server-side dashboard flow.
- Confirmed: auto-pick default capability for now.
- Confirmed: all filters are downstream-only, including unmapped filters; inferred declarations store no pull filters.
- Confirmed: existing demand rows/datasets may be destroyed during rollout/migration.
- One source may be referenced by many datasets; provenance rows must preserve that many-to-one relationship.

## Acceptance criteria

- [ ] DB/control-plane model stores inferred demand declarations per dataset x source (multiple datasets can reference the same source).
- [ ] Sync API/store operation is idempotent and removes stale declarations for a dataset.
- [ ] Capability is auto-selected deterministically; invalid/no-capability sources fail with clear redacted errors.
- [ ] Dashboard dataset save/delete/source-removal flows trigger inferred-demand sync/cleanup.
- [ ] Manual dataset demand UI is no longer required for normal operation.
- [ ] No secret values appear in API responses, logs, or dashboard messages.
- [ ] Tests cover migration/model shape, sync upsert/delete-stale, capability selection, authz/validation, and dashboard integration behavior.

## Files likely touched

- `db/init/*dataset*demand*.sql`
- `db/migrations/*dataset*demand*.sql`
- `ingest/transducer_ingest/datasources/dataset_demand_store.py`
- `ingest/transducer_ingest/service/admin_app.py`
- `dashboard/transducer_dashboard/admin_client.py`
- `dashboard/transducer_dashboard/workspace.py`
- `dashboard/tests/test_dashboard_workspace.py`
- `ingest/tests/test_admin_api_dataset_demands.py` (or new/renamed tests)
- `docs/data-model.md`
- `docs/dashboard.md`
- `docs/ingestion.md`

## Notes

- Preserve the per-source/per-dataset provenance needed by scheduler reduction (ticket 032); do not collapse provenance before storage.
- Keep demand rows/dtos secret-safe and redacted.
