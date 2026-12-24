# 050 - Dashboard live-update authorization

- Status: closed
- Priority: medium
- Owner: unassigned
- Related: `docs/todos/closed/044-dashboard-session-validation-and-logout-csrf-hardening.md`, `dashboard/transducer_dashboard/notifications.py`, `dashboard/transducer_dashboard/panel_app.py`, `dashboard/transducer_dashboard/app.py`, `dashboard/transducer_dashboard/workspace.py`

## Goal

Ensure long-lived Panel websocket sessions cannot continue receiving or acting on dashboard updates after a user's access has been revoked.

## Scope

- Define and implement an authorization refresh strategy for live Panel sessions (e.g., periodic revalidation and/or revalidation before applying remote change events/actions).
- Integrate session invalidation with the live update broker so closed/revoked sessions stop receiving card/layout/scene updates.
- Handle revoked-session UX safely (clear session state/cookie as appropriate and return to sign-in on next interaction or forced refresh).
- Avoid excessive DB load by using a bounded revalidation interval/cache strategy.
- Add tests for deactivated/role-changed/session-version-bumped users with active websocket/live-update subscriptions.

## Non-goals

- No replacement of Panel's websocket transport.
- No multi-worker distributed broker.
- No new auth provider.

## Design questions / assumptions

- Ticket 044 establishes shared session-resolution primitives; this ticket applies them to long-lived live sessions.
- Immediate revocation on next server action is acceptable if continuous push revocation is too invasive; behavior must be explicit and tested.
- Broker remains in-process and single-worker.

## Acceptance criteria

- [x] Live sessions are revalidated on a bounded interval and/or before applying sensitive updates/actions.
- [x] Revoked/deactivated/demoted sessions no longer receive live UI updates after revalidation.
- [x] Revoked-session UX is explicit and safe (no stale privileged workspace interaction).
- [x] Revalidation strategy has bounded DB overhead.
- [x] Tests cover revoked-session live-update behavior.

## Files likely touched

- `dashboard/transducer_dashboard/notifications.py`
- `dashboard/transducer_dashboard/panel_app.py`
- `dashboard/transducer_dashboard/workspace.py`
- `dashboard/transducer_dashboard/app.py`
- `dashboard/transducer_dashboard/auth.py`
- `dashboard/tests/test_dashboard_workspace.py`
- `dashboard/tests/test_dashboard_app.py`

## Evidence

- Bounded revalidation: `LiveSessionValidator` (`dashboard/transducer_dashboard/auth.py`) caches one DB lookup per `DASHBOARD_LIVE_SESSION_REVALIDATE_SECONDS` (default 30, max 300), caching failures closed; `DashboardShell` registers `_periodic_live_revalidation` via `document.add_periodic_callback` (`dashboard/transducer_dashboard/workspace.py`).
- Broker enforcement: `ChangeBroker` checks `authorize_live_update()` before queuing and before flushing deferred updates, unsubscribing revoked/erroring sinks (`dashboard/transducer_dashboard/notifications.py`); `on_remote_changes` rechecks before applying (`dashboard/transducer_dashboard/workspace_scenes.py`); sensitive actions continue to call `_require_active_session()` for fresh validation (`dashboard/transducer_dashboard/workspace_common.py`).
- Revocation UX: `_invalidate_live_session()` drops the broker subscription, clears drafts/pending state, and replaces the view with a sign-in prompt; `/dashboard/login` clears a stale session cookie (`dashboard/transducer_dashboard/app.py`).
- Tests: `dashboard/tests/test_dashboard_live_authorization.py` (13 tests) and updated `test_dashboard_app.py` / `test_dashboard_settings.py`. Focused run `.venv\Scripts\python -m pytest dashboard/tests/test_dashboard_live_authorization.py -q --tb=short -W ignore` -> 13 passed; prior targeted dashboard run -> 321 passed.
- Docs updated: `docs/dashboard.md`, `.env.example`, `docs/architecture.md`/`docs/decisions.md` left as pre-existing unrelated working-tree changes.