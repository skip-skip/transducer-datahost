# 045 - Dashboard client resilience and scoped error handling

- Status: closed
- Priority: high
- Owner: unassigned
- Related: `docs/todos/open/042-dashboard-action-feedback-and-form-clarity.md`, `docs/todos/open/043-workspace-shell-modularization.md`, `dashboard/transducer_dashboard/read_client.py`, `dashboard/transducer_dashboard/admin_client.py`, `dashboard/transducer_dashboard/workspace.py`, `dashboard/transducer_dashboard/app.py`

## Goal

Prevent read/admin API slowness or partial failures from freezing the UI or discarding user context, while making backend errors diagnosable.

## Scope

- Audit and refactor workspace data-loading paths so chart/catalog/admin/list loads fail per component instead of taking down the whole page/selection.
- Replace coarse "recover by clearing selection and full refresh" behavior with scoped error handling where possible (keep current selection, draft, and unaffected cards/tables intact).
- Add per-card/per-section loading and retry affordances for read API failures (charts, catalog, readings export probe, datasource/admin lists/status).
- Improve client error mapping:
  - preserve safe actionable detail for read/admin errors (without leaking secrets),
  - distinguish unauthorized, not found, unreachable, invalid payload, and validation errors,
  - avoid silently coercing malformed payloads into empty success states where it hides backend problems.
- Ensure read/admin clients have clear lifecycle/timeout behavior; close long-lived clients on app shutdown if retained.
- Add tests for partial chart load failure, catalog failure fallback, scoped recovery (no selection/draft loss), and client error mapping.

## Non-goals

- No change to backend API contracts except compatibility-preserving error/detail handling if needed.
- No new polling loops.
- No large async architecture rewrite; use the smallest safe Panel/background execution pattern already compatible with the app.
- No caching layer beyond small request coalescing/caching if needed for responsiveness (can be split).

## Design questions / assumptions

- ReadClient is currently synchronous; background execution may be needed for slow chart/admin calls to keep Panel responsive.
- A global refresh is still acceptable after true state corruption/reload errors, but not for ordinary per-item API failures.
- Error messages shown to users must remain redacted and must not expose tokens, credentials, or raw upstream payloads.

## Acceptance criteria

- [x] A failing chart/legend request renders an error state only for that card and does not break other figures in the scene.
- [x] Catalog/read API failures show actionable UI errors and do not silently blank the workspace without explanation.
- [x] Ordinary API failures do not clear current selection or unpublished draft unless the selected object no longer exists.
- [x] Read/admin client errors are mapped to consistent, safe user-facing categories/messages.
- [x] Long-lived HTTP clients are closed cleanly on app shutdown (or replaced with request-scoped clients).
- [x] Tests cover partial failure isolation and scoped error recovery.

## Evidence

- Verified shared error categorization/redaction in `dashboard/transducer_dashboard/api_errors.py`: `CATEGORY_HINTS`/`CATEGORY_LABELS`, `category_for_status`, `sanitize_detail` (strict opaque-token rejection plus broadened `_SECRET_DETAIL` for quoted/bracketed keys and values, `Bearer <opaque>`, URL userinfo), `format_api_error` (re-sanitizes opt-in detail), and `safe_error_text` (sanitizes non-API exception text; `ReadApiError`/`AdminApiError` now default `safe_detail=False`).
- Verified `dashboard/transducer_dashboard/read_client.py` and `admin_client.py`: categorized errors (401/403 unauthorized, 404 not_found, 400/405/409/422 validation, timeouts 504 unreachable, transport 502 unreachable, bad JSON/shape invalid_payload), explicit connect/read timeouts, client detail fallback (`payload.detail` / `error.detail`), and no silent coercion of malformed list/dict payloads into empty success states.
- Verified scoped UI handling in `workspace_common.py` (`_recover` reloads full state only on `StateError`/explicit `reload`, otherwise keeps selection and drafts and refreshes only if a selected scene/dataset disappeared), `workspace_scenes.py` (per-card chart/legend isolation + retry; error CSS detection constrained to `pn.pane.HTML.object`; all rendered error text passes through `user_message`/`safe_error_text`), `workspace_settings.py` (catalog warning with "Retry catalog"), `workspace_datasets.py` (redacted export probe/error and "Retry check"), `workspace_datasources.py` (redacted notices and datasource list retry), `grid.py` (per-card retry buttons), and `workspace.py` (safe catalog error text).
- Verified `dashboard/transducer_dashboard/app.py` `_lifespan` uses `try: yield finally: _close_http_clients()`. Manual `TestClient` lifespan check with tracking read/admin clients showed `close()` called once each on shutdown (`during lifespan: 0 0`, `after lifespan: 1 1`). Note: the intended `test_create_app_closes_clients_on_shutdown` regression test is not present in `test_dashboard_app.py`; tracked as a follow-up test gap.
- Redaction probes on 13 secret-like detail shapes (quoted password, dict-style token, bearer/JWT, URL userinfo, `Authorization=BASIC`, `api_key`, `credential`, `secret`, `passwd`, newline/traceback text) all returned empty detail from `sanitize_detail` and no secret values in `ReadApiError.user_message` or `safe_error_text`; benign validation detail (`Field required: series_id`) was preserved.
- Validation (repo venv): `.venv\\Scripts\\python -m pytest dashboard/tests/test_dashboard_read_client.py dashboard/tests/test_admin_client.py dashboard/tests/test_dashboard_app.py dashboard/tests/test_dashboard_workspace.py -q --tb=short -W ignore` → `293 passed`; `.venv\\Scripts\\python -m pytest dashboard/tests -q --tb=no -W ignore` → `589 passed, 2 failed`, where the 2 failures are pre-existing unrelated `test_dev_fixtures.py` signature drift (`Session(label=...)` and `DashboardSettings` missing `read_api_token`), with `dev_fixtures.py`, `auth.py`, and `settings.py` untouched.
- No doc drift found in `docs/dashboard.md`, `docs/ingestion.md`, or `docs/data-model.md`. No unrelated working-tree files modified as part of this ticket.

## Files likely touched

- `dashboard/transducer_dashboard/workspace.py`
- `dashboard/transducer_dashboard/read_client.py`
- `dashboard/transducer_dashboard/admin_client.py`
- `dashboard/transducer_dashboard/app.py`
- `dashboard/tests/test_dashboard_workspace.py`
- `dashboard/tests/test_dashboard_read_client.py`
- `dashboard/tests/test_admin_client.py`
