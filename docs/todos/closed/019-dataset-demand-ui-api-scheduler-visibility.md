# 019 - Dataset demand UI/API and scheduler visibility

- Status: closed (first slice)
- Priority: medium
- Owner: unassigned
- Related: `docs/dashboard.md`, `docs/ingestion.md`, tickets 011/016/017/018

## Goal

Expose dataset demand declarations and cache/scheduler status through admin/dashboard surfaces so operators can manage pull-driven datasets without using raw DB access.

## Scope

- Add API/service endpoints (admin or dedicated control-plane) for dataset demand CRUD/list/status:
  - target endpoint/capability selection.
  - refresh frequency (1-hour increments).
  - aggregation method and aggregation window size.
  - downstream canonical-schema filter definition.
  - enabled/disabled and freshness/retention policy fields.
- Add dashboard page/section (owner/editor as appropriate) for managing dataset demand definitions.
- Show scheduler/materialization visibility per dataset:
  - last planned/run time, next due time, last status/error (redacted), last materialized window, stale/retired state.
- Keep secret-safe behavior: endpoint credentials never displayed; only refs/metadata.
- Add tests for API validation/authz and dashboard rendering/role behavior.

## Non-goals

- No direct SQL/editor console.
- No public/unauthenticated endpoints.
- No bypass of scheduler policy (UI must not trigger unsafe side-effecting pulls by default).

## Design questions / assumptions

- **Assumption (locked):** Dataset filtering remains downstream of main DB/cache and based on canonical DB schema.
- **Assumption:** dataset demand editor should use datasource catalog metadata from ticket 015 for endpoint/capability pickers.
- **Question:** place dataset demand UI in existing Datasets page (replace current local-only semantics) vs a new admin-only "Data Demand" page.

## Acceptance criteria

- [x] UI/API can create/edit/disable dataset demand definitions with required fields (endpoint, 1-hour refresh frequency, aggregation method, window size).
- [x] UI/API exposes downstream canonical filter definition editing/validation.
- [x] UI shows scheduler/materialization status and stale/retired indicators per dataset.
- [x] No secrets/credential payloads are returned or rendered.
- [x] Authz is enforced server-side (role-appropriate).
- [x] Tests cover validation, authz, and status rendering.

## Files likely touched

- `dashboard/transducer_dashboard/workspace.py`
- `dashboard/transducer_dashboard/admin_client.py` / new client
- `ingest/transducer_ingest/service/admin_app.py` or new control-plane app
- `docs/dashboard.md`
- `docs/ingestion.md`

## Notes

UI should present dataset demand as the source of scheduled pulls; avoid wording that implies UI-only filters control upstream API fetching.


## Implementation notes (2026-12-15, first slice)

- Added admin API demand visibility endpoint: `GET /admin/v1/dataset-demands/status` (joins demand + datasource run state + latest cache window metadata) in `ingest/transducer_ingest/service/admin_app.py`.
- Extended dashboard admin client with dataset-demand list/status/create/update/delete methods (`dashboard/transducer_dashboard/admin_client.py`).
- Added owner-only "Demand-driven API pulls" section to the existing Datasets page (`dashboard/transducer_dashboard/workspace.py`) to create/enable-disable/delete demand declarations and view scheduler/materialization/stale-retired status.
- UI uses datasource catalog IDs/capability IDs and JSON canonical filter definition input; no secret values shown or accepted.

## Remaining / follow-up

- Richer form-based canonical filter builder (current UI uses JSON input for filter definitions).
- Dedicated non-owner read-only visibility surface if needed (current section is owner-only because admin client is owner-configured).
- Broader dashboard integration tests (Panel UI rendering) beyond admin client/unit API tests.

## Validation

- `cd ingest && ..\.venv\Scripts\python.exe -m pytest -q tests/test_admin_api_dataset_demands.py tests/test_admin_api.py` (4 passed, 1 warning)
- `.venv\Scripts\python.exe -m pytest -q dashboard/tests/test_admin_client.py` (3 passed)
