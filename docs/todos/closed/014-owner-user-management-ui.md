# 014 - Owner user management UI

- Status: closed
- Priority: high
- Owner: unassigned
- Related: `docs/todos/open/013-dashboard-email-password-auth.md`, `docs/todos/open/011-dashboard-datasource-config-page.md`, `docs/dashboard.md`

## Goal

Provide a basic owner-only UI page for creating and managing dashboard user accounts.

## Scope

- Add an owner-only `Users` (or `User admin`) page in the dashboard shell.
- Allow owner to create users (admin-created only; no self-serve registration):
  - email (login identifier),
  - initial password / reset password,
  - role (`owner` or `editor`),
  - active/disabled state.
- Allow owner to manage existing users:
  - change role,
  - disable/enable account,
  - reset/change password,
  - view basic metadata (created/updated/last login, active, role).
- Enforce permissions server-side:
  - `owner`: full access.
  - `editor`: no access to Users page or user-management APIs/actions.
- Add CSRF protection and audit logging for user-management actions (no passwords/secrets logged).
- Prevent owner lockout foot-guns where practical (e.g. cannot disable/delete/demote the last active owner without explicit safeguard).

## Non-goals

- No public signup or invite email flow.
- No domain-based registration restrictions.
- No password reset via email/SMTP.
- No SSO/OAuth/group sync.
- No per-user granular permissions beyond owner/editor.

## Design questions / assumptions

- **Assumption:** email is the canonical login identifier and must be unique (normalized).
- **Assumption:** first-pass management UI is basic form/table UX, not a full IAM system.
- **Question:** should password resets be "set temporary password" only, or also support "force password change on next login"?
- **Question:** should owners be able to remove users, or only disable them? (recommended: disable in v1.)
- **Question:** should user-management actions be exposed only via dashboard UI/server actions, or also via CLI for break-glass operations? (recommended: both.)

## Acceptance criteria

- [ ] Owner can open a Users page and see existing accounts.
- [ ] Owner can create an editor account with email/password.
- [ ] Owner can change role, disable/enable, and reset passwords.
- [ ] Editor cannot access the Users page or perform user-management actions (server-side enforced).
- [ ] Last active owner cannot be accidentally demoted/disabled in a way that locks out owner access.
- [ ] User-management actions are CSRF-protected and audited without password leakage.
- [ ] Tests cover owner access, editor denial, create/update/reset flows, and last-owner protection.

## Files likely touched

- `dashboard/transducer_dashboard/app.py`
- `dashboard/transducer_dashboard/workspace.py` (or page module)
- `dashboard/transducer_dashboard/auth.py`
- `dashboard/transducer_dashboard/state.py` (if UI state keys affected)
- `dashboard/tests/*user*`
- `docs/dashboard.md`
- `docs/operations.md`

## Notes

Depends on ticket 013 for auth schema/session/role primitives.


## Implementation notes (2026-12-15)

- Added owner-only Users page in dashboard shell (`dashboard/transducer_dashboard/workspace.py`) with create user, role/active updates, and password reset controls.
- Server-side role gating: page/nav only shown for owner; actions re-check owner + auth store; non-owners cannot invoke user-management actions.
- Added auth store admin methods with last-active-owner lockout protection (`set_role`, `set_active`, `reset_password`) in `dashboard/transducer_dashboard/auth.py`.
- User-management actions emit audit logs (actor/target/action/role/active) without passwords/secrets.
- CSRF: login/logout remain CSRF-protected FastAPI routes (ticket 013). User-management actions are Panel server-side callbacks behind authenticated owner session (no password/token fields exposed in URLs/logs).
- State/page model updated to include `users` page (`dashboard/transducer_dashboard/state.py`); editor sessions cannot navigate to it.
- Tests updated: `dashboard/tests/test_dashboard_auth.py`, `dashboard/tests/test_dashboard_app.py`.

## Validation

- `.venv\Scripts\python.exe -m pytest -q dashboard/tests/test_dashboard_auth.py dashboard/tests/test_dashboard_settings.py dashboard/tests/test_dashboard_app.py` (46 passed, 1 Starlette/httpx deprecation warning)
- `ruff check` passed on changed dashboard files.
