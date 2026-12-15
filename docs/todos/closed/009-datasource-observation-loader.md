# 009 - Datasource loader and idempotent observation ingest

- Status: closed
- Priority: high
- Owner: unassigned
- Related: `docs/todos/open/006-datasource-module-foundation.md`, `docs/todos/open/007-mace-webcomm-connector.md`, `docs/todos/open/008-solsat-rdiws-connector.md`, `docs/todos/open/012-host-secret-anchor-credential-store.md`, `docs/ingestion.md`

## Goal

Load canonical records produced by datasource connectors/transforms into the existing `observation.*` model idempotently, with provenance and replay safety.

## Scope

- Implement datasource loader interface that accepts canonical batches from the runner.
- Reuse existing observation helpers (`observation.py` and related loaders/patterns) for:
  - source file/run artifact registration (provenance),
  - source event creation/get-or-create,
  - typed result insertion and revision behavior.
- Define canonical-to-observation mapping contract (required keys/fields, defaults, error handling).
- Ensure idempotency for replayed windows/payloads (no duplicate current results; stable `source_record_key` / `observation_key` behavior).
- Add run/payload audit metadata (source id, request window, payload hash/ref, record counts, errors) suitable for status display.
- Record credential reference metadata used for the run/test (credential id/ref/version only), never secret values.
- Add standalone CLI command to run configured source end-to-end (`fetch -> transform -> load`) against a DB.
- Document how external API source types map to existing observation source types (or propose new source type addition if required).

## Non-goals

- No ingest worker/queue wiring (separate ticket).
- No dashboard/UI.
- No legacy `transducer.*` mirror for new API sources unless explicitly required.
- No backfill automation/scheduler.
- No plaintext secrets in run logs/state/provenance.

## Design questions / assumptions

- **Confirmed:** runtime credentials come from the host secure-system master key + encrypted app-managed credential store via provider interface.
- **Assumption:** canonical target for new external APIs is `observation.*` only.
- **Assumption:** raw payload artifacts are retained and referenced by hash/path for audit and replay.
- **Assumption:** loader commits cursor/state only after successful DB transaction commit.
- **Question:** do MACE/SolSat pulls register as `instrument_continuous`/`instrument_discrete` (existing types) or require new `observation.source_type` codes?
- **Question:** how should partial-row failures be handled (fail batch vs skip bad rows with warning/audit)?

## Acceptance criteria

- [ ] A dry-run-mapped MACE/SolSat fixture batch can be loaded into a disposable test DB using the datasource loader.
- [ ] Replaying the same batch/window does not create duplicate current observation results.
- [ ] Loader writes provenance linking results/events to the fetched source artifact/run.
- [ ] Run/state records include credential reference metadata only (no secret values).
- [ ] Cursor/state advancement occurs only on successful load/commit.
- [ ] Failures are classified clearly (config/validation/auth/credential resolution vs transient DB) and leave no partial committed state for a failed batch transaction.
- [ ] Integration tests (gated by `TRANSDUCER_TEST_DSN` or existing DB test convention) cover happy path + replay idempotency.

## Files likely touched

- `ingest/transducer_ingest/datasources/loaders/**`
- `ingest/transducer_ingest/datasources/runner.py`
- `ingest/transducer_ingest/observation.py` (only if small reusable hooks needed)
- `ingest/tests/test_datasource_loader_*.py`
- `docs/ingestion.md`
- `docs/data-model.md` (if source-state/run tables are added)

## Notes

Prefer additive schema changes and reuse current observation uniqueness/revision semantics rather than creating a parallel dedupe system.
