# 047 - Dataset preview and export contract

- Status: closed
- Priority: medium
- Owner: unassigned
- Related: `docs/todos/open/042-dashboard-action-feedback-and-form-clarity.md`, `docs/dashboard.md`, `dashboard/transducer_dashboard/workspace.py`, `dashboard/transducer_dashboard/read_client.py`, `api/transducer_api/app.py`

## Goal

Make dataset preview/export behavior predictable and aligned with dataset filter semantics by defining a shared contract for count, preview, and export.

## Scope

- Define a shared dataset filter compilation/validation contract used by UI preview, count/probe, and export.
- Add a clear preview/count step in the Datasets UI before export (matching rows, capped/uncapped status, applied filters/window summary).
- Surface explicit reasons when an operation cannot be pushed down to the read API and must be applied client-side.
- Improve export messaging around current limits (`ts` date range required, 10,000-row cap, read API window/row limits).
- Add backend/read-API support only if needed for safe counting/preview (prefer small additive endpoint/parameter), documented and tested.
- Add tests for filter compilation parity, count/probe messaging, and export guardrails.

## Non-goals

- No background export job system in this ticket.
- No removal of the 10,000-row synchronous export safety cap.
- No arbitrary SQL/filter language.
- No change to dataset state schema unless required for preview metadata (prefer none).

## Design questions / assumptions

- The read API currently requires bounded time windows for readings; export remains bounded.
- Some dataset operations are client-side only today; UI must not imply server-side enforcement when it is not present.
- Large-export architecture can be a follow-up ticket once contract/UX is clear.

## Acceptance criteria

- [x] Dataset UI shows a preview/count result and active filter/window summary before export.
- [x] Users can see why export is enabled/disabled and whether any filters are client-side only.
- [x] Filter compilation/validation rules are shared and tested for parity between preview and export.
- [x] Existing 10,000-row cap and `ts` date-range requirement remain enforced with clearer messaging.
- [x] Any new read API contract is additive, documented, and covered by tests.

## Files likely touched

- `dashboard/transducer_dashboard/workspace.py`
- `dashboard/transducer_dashboard/datasets.py`
- `dashboard/transducer_dashboard/read_client.py`
- `dashboard/tests/test_dashboard_datasets.py`
- `dashboard/tests/test_dashboard_workspace.py`
- `api/transducer_api/app.py` (only if additive preview/count support is needed)
- `api/tests/` (if API changes)
- `docs/dashboard.md`

## Evidence / close note

- Added shared `dataset_contract.compile_operations()` / `row_matches()` used by preview/count, export eligibility, and CSV collection (`dashboard/transducer_dashboard/dataset_contract.py`), so pushdown/client-side evaluation cannot drift.
- Datasets row now shows `Preview count` plus inline status/tooltip text covering exact vs capped count, active filter/window summary, 10,000-row cap, and client-side-only/invalid-operation explanation (`dashboard/transducer_dashboard/workspace_datasets.py`).
- Export remains bounded to `ts` date range and capped at 10,000 rows; read-API errors are redacted as `Export unavailable: ...` and retryable. No backend/read-API contract change was needed.
- Docs updated (`docs/dashboard.md` "Preview, count, and export contract"). No secrets in UI/messages/logs.
- Validation (parent-reported, `.venv`): `python -m pytest dashboard/tests -q --tb=short -W ignore` => `623 passed, 3 failed` (1 transient Windows `os.replace` PermissionError in unrelated settings test, passed on rerun; 2 known pre-existing unrelated `test_dev_fixtures.py` failures). Targeted: `dashboard/tests/test_dashboard_dataset_contract.py` 7 passed; `dashboard/tests/test_dashboard_workspace.py dashboard/tests/test_dashboard_workspace_modules.py dashboard/tests/test_dashboard_datasets.py` 256 passed. Local shell attempted `python -m pytest dashboard/tests/test_dashboard_dataset_contract.py -q` but failed before exercising 047 due environment Panel/param mismatch (`Button.__init__()` unexpected `label`); not a 047 code failure.
