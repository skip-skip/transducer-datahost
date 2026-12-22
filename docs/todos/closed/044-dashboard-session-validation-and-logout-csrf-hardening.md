# 044 - Dashboard session validation and logout CSRF hardening

- Status: closed
- Priority: high
- Owner: Codex subagent (follow-up review)
- Related: `docs/todos/closed/013-dashboard-email-password-auth.md`, `docs/todos/closed/014-owner-user-management-ui.md`, `dashboard/transducer_dashboard/app.py`, `dashboard/transducer_dashboard/panel_app.py`, `dashboard/transducer_dashboard/auth.py`, `dashboard/transducer_dashboard/workspace.py`

## Goal

Make dashboard authentication behavior consistent and enforceable across FastAPI routes and live Panel sessions, and close the logout CSRF bypass.

## Scope

- Extract a shared session-resolution/validation helper used by both FastAPI routes and the mounted Panel app.
- Ensure inactive users, role changes, and `session_version` bumps invalidate access consistently:
  - on login-protected FastAPI routes,
  - on Panel app render,
  - before sensitive Panel-triggered mutations/actions where practical.
- Fix logout CSRF handling so a mismatched/invalid CSRF token does not silently perform logout as if validated; use shared CSRF field/route constants and consistent form/action wiring.
- Keep the existing signed cookie model, login rate limiting, and local email/password auth flow.
- Review and harden the header logout form wiring (root-path safe action, correct CSRF token source) without exposing tokens in logs.
- Add tests for deactivated/role-changed/session-version-changed users, Panel view session invalidation, and logout CSRF success/failure behavior.

## Non-goals

- No SSO/OIDC/remote identity provider integration.
- No new user management features.
- No change to read/admin API bearer-token auth.
- No browser-stored secret tokens.

## Design questions / assumptions

- Panel sessions are long-lived; periodic or action-time revalidation is acceptable if it does not add noisy UI failures.
- The safest default is to reject logout mutation on CSRF mismatch and return a clear error/redirect to login as appropriate; final behavior should be explicit and tested.
- Existing cookie names/paths and root-path deployment under Caddy must remain compatible.

## Acceptance criteria

- [x] Session validation logic is shared by `app.py` and `panel_app.py` (no duplicated drift-prone checks).
- [x] Deactivated users, demoted/invalid roles, and bumped `session_version` values cannot continue using an already-established dashboard session after revalidation.
- [x] Logout requires a valid CSRF token; invalid CSRF does not pass as a validated logout action.
- [x] Logout/login forms remain root-path safe and use consistent CSRF field names/constants.
- [x] Tests cover session invalidation cases and logout CSRF behavior.

## Files likely touched

- `dashboard/transducer_dashboard/app.py`
- `dashboard/transducer_dashboard/panel_app.py`
- `dashboard/transducer_dashboard/auth.py`
- `dashboard/transducer_dashboard/workspace.py`
- `dashboard/tests/test_dashboard_auth.py`
- `dashboard/tests/test_dashboard_app.py`
- `dashboard/tests/test_dashboard_workspace.py`

## Evidence

- Follow-up review verified the added privileged-action guards are placed before mutation/API calls and return immediately on invalidation; `_require_active_session()` replaces the view with a sign-in prompt and does not trigger a follow-up workspace `_render()` (`dashboard/transducer_dashboard/workspace_common.py`).
- Confirmed guarded handlers include datasource modal open/save/test/delete/credential/template/validate/toggle paths (`dashboard/transducer_dashboard/workspace_datasources.py`) and dataset create/delete/rename/source-sync/operation mutation paths (`dashboard/transducer_dashboard/workspace_datasets.py`), plus existing scene/settings/user/save-ui guards in the same ticket.
- New regression test present: `test_datasource_and_dataset_mutations_reject_invalidated_session` covers invalidated-session blocking for datasource delete, credential upsert, dataset delete, and dataset rename (`dashboard/tests/test_dashboard_workspace.py`).
- Docs claim matches guarded behavior (`docs/dashboard.md`: Panel actions that mutate dashboard state or users revalidate the session before acting).
- Focused revalidation run: `.venv\Scripts\python -m pytest dashboard/tests/test_dashboard_auth.py dashboard/tests/test_dashboard_app.py dashboard/tests/test_dashboard_workspace.py -k "invalidated_session or logout_rejects_bad_csrf or session_cookie_is_invalidated or build_view_rejects or header_logout_form_uses_shared_csrf" -q -W ignore` -> 14 passed, 256 deselected.
- Parent full-suite validation reported: `.venv\Scripts\python -m pytest dashboard/tests/test_dashboard_auth.py dashboard/tests/test_dashboard_app.py dashboard/tests/test_dashboard_workspace.py dashboard/tests/test_dashboard_workspace_modules.py dashboard/tests/test_dashboard_ui_tokens.py dashboard/tests/test_dashboard_datasets.py -q -W ignore` -> 311 passed.

## Residual risk / notes

- `_ds_validate_unsaved` remains owner-gated/local-only structural validation (no stored-state mutation, no admin API call) and is not session-revalidated; this is low risk and outside the mutation-guard list.
- Review did not stage/commit; unrelated pre-existing working-tree files were left untouched.

