# 051 - Dashboard frontend contract tests and CI

- Status: closed
- Priority: medium
- Owner: unassigned
- Related: `dashboard/tests/`, `dashboard/README.md`, `dashboard/transducer_dashboard/read_client.py`, `dashboard/transducer_dashboard/admin_client.py`, `dashboard/transducer_dashboard/workspace.py`, `docs/dashboard.md`, `.github/workflows/dashboard.yml`, `scripts/check_dashboard.ps1`

## Goal

Make frontend refactors and interoperability changes safer by adding contract-focused tests and a clear CI check set for the dashboard.

## Scope

- Add contract tests for `ReadClient` and `AdminClient` against representative fixtures/responses:
  - success payloads,
  - 204 no-content chart responses,
  - 401/404/422/5xx error envelopes,
  - malformed/invalid payloads,
  - redacted admin error handling.
- Add focused tests for view-model/pure helper logic introduced by tickets 041-045 (status mapping, disabled reasons, filter/export summaries, scoped error decisions).
- Add a small number of end-to-end dashboard smoke tests (FastAPI/Panel mount) for critical flows: login, dashboards page render, datasets page render, connections page render, and one representative mutation path.
- Define/adjust CI commands for dashboard lint/type/test checks (ruff/mypy/pytest) and document local equivalents.
- Keep tests deterministic (no external network, no real API/DB dependency except existing test fixtures/mocks).

## Non-goals

- No browser automation framework rollout unless already present and trivial.
- No live VM/integration environment requirement in CI.
- No snapshot-testing system that is overly brittle for Panel HTML.

## Design questions / assumptions

- Existing pytest suite is the base; new tests should be fast and isolated.
- Some Panel behavior is hard to unit test; prefer pure helpers plus a few mount/smoke tests.

## Acceptance criteria

- [x] Read/admin client contract tests cover success and failure shapes relevant to dashboard UX.
- [x] New pure UI helper/view-model logic has unit tests.
- [x] Smoke tests cover critical mounted dashboard routes/pages.
- [x] CI/local command set for dashboard checks is documented and runnable.
- [x] Tests remain deterministic and do not require external services.

## Implementation notes

- `dashboard/tests/test_dashboard_client_contracts.py`: mocked `httpx.MockTransport`
  contract matrix for `ReadClient`/`AdminClient` (success, `204`, status categories,
  malformed JSON/body shapes, transport errors, redacted messages).
- `dashboard/tests/test_dashboard_view_models.py`: pure unit tests for
  `api_errors`, `ui_tokens`, `dataset_contract` summaries, `pending_button_guard`,
  shared accessible controls, `workspace_state`, and redacted connection-test errors.
- `dashboard/tests/test_dashboard_smoke.py`: FastAPI/Panel mount smoke tests
  (`/health`, `/dashboard/login`, `/dashboard/`, dashboards/datasets/API Endpoints
  page renders, `/dashboard/logout`, and scene/figure mutation that persists and
  broadcasts to a second live shell). All clients/auth/state are in-memory fixtures.
- `.github/workflows/dashboard.yml` and `scripts/check_dashboard.ps1`: same
  ruff/mypy/pytest command set for CI and local use. `docs/dashboard.md` and
  `dashboard/README.md` document the checks and the pre-existing baseline
  exclusions (`test_dev_fixtures.py` signature drift, repo-wide lint/typing debt).

## Evidence

- `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\check_dashboard.ps1`:
  ruff critical rules + new module lint clean, mypy on pure contract modules clean
  (8 source files), `714 passed` in `dashboard/tests` (with the documented
  `test_dev_fixtures.py` exclusion).
- Full suite `python -m pytest dashboard/tests -q --tb=short -W ignore`:
  `726 passed, 2 failed` (only the two known pre-existing `test_dev_fixtures.py`
  signature-drift failures).
- No external network, DB, or VM dependencies; no secret values in rendered UI,
  test fixtures, or logged output.
