# 048 - Dashboard settings and environment contract validation

- Status: closed
- Priority: medium
- Owner: unassigned
- Related: `dashboard/transducer_dashboard/settings.py`, `dashboard/transducer_dashboard/app.py`, `dashboard/transducer_dashboard/read_client.py`, `docker-compose.yml`, `.env.example`, `docs/dashboard.md`, `docs/operations.md`

## Goal

Fail fast on invalid dashboard/runtime configuration and make auth/window-limit mismatches diagnosable before users hit confusing UI errors.

## Scope

- Extend `DashboardSettings` validation for runtime-critical numeric values (`session_max_age`, `default_window_days`, `max_points`, `request_timeout`, login rate-limit settings, and any related bounds used by UI/API clients).
- Validate cross-field/config contracts where safe:
  - default figure window/max range do not exceed read API configured window expectations where known,
  - required dashboard read token/admin token settings are present when related features are enabled,
  - cookie/security settings are coherent for local-dev vs deployed modes.
- Improve startup/runtime diagnostics for misconfiguration (clear log/error message; safe UI banner where appropriate).
- Align defaults/docs/examples across `.env.example`, compose, and settings code (notably read window defaults/caps and dashboard-read-token naming/expectations).
- Add tests for invalid numeric config, cross-field validation, and representative env-contract failures.

## Non-goals

- No secret rotation mechanism.
- No change to production secret values.
- No new auth system.
- No auto-migration of deployment environments beyond clearer validation/docs.

## Design questions / assumptions

- Some values are deployment-specific; validation should reject clearly invalid values but avoid breaking valid existing deployments.
- Read API max window may be configured separately; dashboard should warn/fail safely when it can prove incompatibility.
- Startup failures are preferable to silently accepting dangerous/meaningless values.

## Acceptance criteria

- [x] Invalid numeric runtime settings fail with clear `SettingsError`/startup errors.
- [x] Dashboard config/docs/examples are consistent for read token wiring and window-limit expectations.
- [x] Misconfigured read/admin API auth or incompatible window limits produce actionable diagnostics.
- [x] Tests cover invalid values and key cross-field contract cases.
- [x] No secrets are printed in logs/errors.

## Files likely touched

- `dashboard/transducer_dashboard/settings.py`
- `dashboard/transducer_dashboard/app.py`
- `dashboard/tests/test_dashboard_settings.py`
- `dashboard/tests/test_dashboard_app.py`
- `.env.example`
- `docker-compose.yml`
- `docs/dashboard.md`
- `docs/operations.md`
