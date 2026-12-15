# 011 - Dashboard datasource config page

- Status: closed
- Priority: medium
- Owner: unassigned
- Related: `docs/todos/open/010-datasource-config-admin-api.md`, `docs/todos/open/012-host-secret-anchor-credential-store.md`, `docs/todos/open/013-dashboard-email-password-auth.md`, `docs/todos/open/014-owner-user-management-ui.md`, `docs/todos/open/001-app-shell-page-selector.md`, `docs/dashboard-panel-design.md`

## Goal

Add an owner-only frontend page for datasource API configuration and operational visibility (status and connection-test results), using the datasource admin API.

## Scope

- Add a `Datasources` (or `API configs`) page to the dashboard shell navigation.
- Implement server-side admin client in dashboard app (same pattern as `ReadClient`) for config/credential/test/status endpoints.
- Build UI for:
  - list sources (name/id, connector type, enabled, last run, last test status),
  - create/edit endpoint definition form,
  - create/edit transformation mapping form (or structured JSON editor as first pass),
  - credential fields as write-only inputs (create/replace/rotate; never display existing secret values),
  - validate action,
  - connection test action with result display (supports stored credential ref or one-time "test before save" input),
  - status/error display (last run, cursor summary, last payload ref/hash).
- Keep secrets redacted in UI (show "configured" / reference / last rotated, never raw secret values).
- Use local dashboard account roles from ticket 013:
  - `owner`: full access to datasource/API config page and actions.
  - `editor`: can access Dashboards/Datasets only; no access to datasource/API config page or actions.
- Dashboard service uses server-side admin API credentials for authorized owner actions (separate from read service token).

## Non-goals

- No direct browser-to-admin-API calls with embedded secrets.
- No raw SQL/DB access from dashboard.
- No scheduler/automation UI beyond manual status/test/run controls.
- No full visual schema-mapping builder if a structured form/JSON editor is sufficient for v1.
- No display-back of stored secrets.
- No editor access to API/user configuration surfaces.

## Design questions / assumptions

- **Confirmed:** VM credential anchor is host secure-system master key (Docker secret / host-mounted file) + encrypted app-managed credential store; UI writes secrets through admin API, not config files.
- **Confirmed:** dashboard login is local email/password auth (ticket 013), admin-created users only, with `owner` and `editor` roles.
- **Assumption:** dashboard remains Panel server-side app; it will call admin API via server-side client.
- **Assumption:** secret inputs are write-only with "configured / replace" UX.
- **Question:** should first-pass transform editing be structured fields or a validated JSON/YAML editor to reduce scope?
- **Question:** do we need manual "Run now" on this page in v1, or only validate/test/status?

## Acceptance criteria

- [x] Dashboard navigation includes a datasource/API config page for owners.
- [x] Owner can list, create, and edit datasource configs through the UI.
- [x] Owner can create/replace credentials through write-only UI flows without seeing stored secret values.
- [x] Connection test can be triggered from the UI and shows structured success/failure result.
- [x] Page shows latest status/run/test information per source.
- [x] No secret values are displayed or returned to the browser after save/test.
- [x] Editor cannot access datasource/API config page or actions (server-side enforced); Dashboards/Datasets remain accessible.
- [x] UI handles API validation/auth errors clearly without breaking existing Dashboards/Datasets pages.
- [x] Dashboard tests cover owner access, editor denial, page rendering/navigation, and admin-client error handling.

## Files likely touched

- `dashboard/transducer_dashboard/app.py`
- `dashboard/transducer_dashboard/workspace.py` (or page module)
- `dashboard/transducer_dashboard/read_client.py` (or new `admin_client.py`)
- `dashboard/transducer_dashboard/settings.py`
- `dashboard/tests/test_dashboard_workspace.py`
- `docs/dashboard.md`
- `docker-compose.yml` / `.env.example` (admin API URL/token wiring, if needed)

## Notes

This ticket depends on the admin API contract from ticket 010, credential-store/bootstrap work from ticket 012, and owner/editor dashboard auth from ticket 013.


## Implementation notes (2026-12-15)

- Added server-side `AdminClient` (`dashboard/transducer_dashboard/admin_client.py`) for datasource admin API (list/create/update/delete/validate/test/status/runs + credential metadata/write-only upsert). No browser-to-admin-API calls.
- Added owner-only `Datasources` page in dashboard shell (`dashboard/transducer_dashboard/workspace.py`) with list/status display, structured JSON create/edit form (first-pass), validate/test/status/delete actions, unsaved test-connection with one-time secrets (not persisted), and write-only credential create/rotate form (payload never shown after submit).
- Enforced owner-only access server-side in page rendering/actions; editors do not see Datasources nav and cannot invoke actions.
- Wired dashboard config/compose for admin API (`DASHBOARD_ADMIN_API_URL/TOKEN`, `ADMIN_API_TOKENS`, datasource-admin service in `docker-compose.yml`, `.env.example`); app/panel pass admin client into workspace.
- Added tests: `dashboard/tests/test_admin_client.py` and owner/editor nav visibility assertion in `dashboard/tests/test_dashboard_app.py`.

## Validation

- `.venv\Scripts\python.exe -m pytest -q dashboard/tests/test_admin_client.py dashboard/tests/test_dashboard_auth.py dashboard/tests/test_dashboard_settings.py dashboard/tests/test_dashboard_app.py` (48 passed, 1 Starlette/httpx deprecation warning)
- `ruff check` passed on changed dashboard Python files (workspace has pre-existing lint debt outside this ticket's scope).
