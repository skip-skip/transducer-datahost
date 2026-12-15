# 013 - Dashboard email/password auth and bootstrap owner

- Status: closed
- Priority: high
- Owner: unassigned
- Related: `docs/todos/open/011-dashboard-datasource-config-page.md`, `docs/todos/open/014-owner-user-management-ui.md`, `dashboard/transducer_dashboard/app.py`, `docs/dashboard.md`

## Goal

Replace the current read-token dashboard login with local email/password authentication, bootstrapped by a single owner account configured in `.env`, with admin-created users only.

## Scope

- Add local dashboard auth with **email + password** login identifier (email normalized; case-insensitive uniqueness).
- Roles for v1: `owner` and `editor`.
  - `editor`: can access Dashboards and Datasets pages.
  - `owner`: full top-level control, including datasource/API configuration and user management.
- No public/self-serve registration. No domain allowlist in v1.
- Bootstrap a single owner/dev account from `.env` on first startup (e.g. `DASHBOARD_OWNER_EMAIL`, `DASHBOARD_OWNER_PASSWORD` or `DASHBOARD_OWNER_PASSWORD_FILE` / Docker secret).
  - Create owner only when no owner account exists.
  - Do not overwrite an existing owner password on normal restart.
  - Fail startup with an actionable error when no users exist and owner bootstrap config is missing/invalid.
- Add additive auth schema/migration and narrow dashboard auth DB role/grants (dashboard currently has no DB role).
- Store password hashes with Argon2id; never store or log plaintext passwords.
- Implement login/logout with server-side signed session cookie (`HttpOnly`, `Secure`, `SameSite=Lax`) and CSRF protection for state-changing requests.
- Remove read-token prompt from dashboard UX; dashboard uses server-configured service read token for read API calls after user login.
- Add role gating for existing pages (Dashboards/Datasets require signed-in editor or owner).
- Migrate dashboard UI-state keying from read-token label to stable user id.
- Add basic login abuse protection (generic failures, rate limit/backoff per IP/account).

## Non-goals

- No self-serve registration or email-domain restrictions.
- No email verification, SMTP, or forgot-password email flow in v1.
- No SSO/OAuth.
- No browser-exposed service/read/admin API tokens.
- No fine-grained permissions beyond owner/editor.

## Design questions / assumptions

- **Assumption:** email is the canonical login identifier.
- **Assumption:** bootstrap owner password is provided via env/file for initial setup; owner changes password afterward through a management flow.
- **Assumption:** dashboard remains server-side Panel/FastAPI; sessions identify users, not API tokens.
- **Question:** should env support both `DASHBOARD_OWNER_PASSWORD` and `DASHBOARD_OWNER_PASSWORD_FILE` in v1? (recommended yes for VM/prod secrets).
- **Question:** should bootstrap owner be forced to change password on first login? (optional hardening).
- **Question:** should auth state live in a new `auth`/`dashboard_auth` schema with DB-backed sessions, or signed-cookie sessions plus user version checks? (DB-backed sessions give immediate revocation.)

## Acceptance criteria

- [x] Dashboard login uses email/password; read-token login is removed from the UI.
- [x] Owner account can be bootstrapped from `.env` on a fresh install.
- [x] Existing owner account is not overwritten on restart.
- [x] Only signed-in users can access Dashboards/Datasets.
- [x] `editor` can access Dashboards/Datasets but cannot access owner-only user/API configuration surfaces.
- [x] `owner` has full top-level access.
- [x] Passwords are stored as Argon2id hashes; plaintext passwords are never logged or returned.
- [x] Login/logout uses secure session cookie and CSRF protection.
- [x] UI state is keyed by stable user identity (not read-token label).
- [x] Tests cover bootstrap, login/logout, role gating, CSRF, and password-hash handling.

## Files likely touched

- `dashboard/transducer_dashboard/app.py`
- `dashboard/transducer_dashboard/auth.py`
- `dashboard/transducer_dashboard/panel_app.py`
- `dashboard/transducer_dashboard/workspace.py`
- `dashboard/transducer_dashboard/state.py`
- `dashboard/transducer_dashboard/settings.py`
- `dashboard/transducer_dashboard/read_client.py` (service-token wiring)
- `dashboard/tests/*auth*`
- `db/migrations/*_dashboard_auth*.sql`
- `docker-compose.yml`
- `.env.example`
- `docs/dashboard.md`
- `docs/architecture.md`
- `docs/data-model.md`
- `docs/operations.md`

## Notes

This ticket is a prerequisite for owner-only datasource configuration and user-management UI.


## Implementation notes (2026-12-15)

- Replaced read-token dashboard login with local email/password auth (`dashboard/transducer_dashboard/auth.py`, `app.py`, `panel_app.py`, `settings.py`, `workspace.py`).
- Added DB-backed user store (`dashboard_auth.user_account`) + migrations/init (`db/migrations/0005_dashboard_auth.sql`, `db/init/09_dashboard_auth.sql`) and narrow `transducer_dashboard` DB role/grants.
- Bootstrap owner from `DASHBOARD_OWNER_EMAIL` + `DASHBOARD_OWNER_PASSWORD`/`_FILE` only when no users exist; no overwrite on restart.
- Server-side signed session cookie (HttpOnly/SameSite=Lax/Secure configurable) + CSRF token cookie/form check for login/logout; read API uses server-side `DASHBOARD_READ_API_TOKEN`.
- UI state key is stable `user:{id}` session label.
- Added role fields (`owner`/`editor`) and DB role checks on session load; owner-only surfaces will be enforced in tickets 011/014 as those surfaces are added.
- Tests updated/added: `dashboard/tests/test_dashboard_auth.py`, `dashboard/tests/test_dashboard_settings.py`, `dashboard/tests/test_dashboard_app.py`.
