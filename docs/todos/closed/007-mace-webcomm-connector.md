# 007 - Datasource connector runtime and MACE WebComm pull

- Status: closed
- Priority: high
- Owner: unassigned
- Related: `docs/todos/open/006-datasource-module-foundation.md`, `docs/todos/open/012-host-secret-anchor-credential-store.md`, `docs/external_APIs/825-347-003-User guide - Webcomm data protocols (002).pdf`

## Goal

Implement the runtime connector/transform path for MACE WebComm data download, so a configured source can be fetched, parsed, mapped to canonical records, and dry-run end-to-end without bespoke code.

## Scope

- Implement connector protocol/runtime interfaces: `fetch`, `test_connection`, optional `preview_fetch`.
- Implement `http_pull` connector (HTTP GET/POST, templated params/headers, timeout/retry/backoff, 204-empty handling).
- Implement MACE WebComm auth and request windowing:
  - HTTP Basic auth using resolved credential reference (username + site download key) from the secret-provider interface.
  - `start-date` / `end-date` ISO 8601 params with configurable cursor/window behavior.
- Implement MACE CSV/WebComm transform preset:
  - parse header records, data rows, and `*Note` status rows.
  - map timestamps (site-local) and channel values to canonical observation-shaped records.
  - produce stable source/record/observation keys for dedupe.
- Persist fetched raw payload artifacts for audit/replay (content-addressed or run-addressed), with secrets redacted.
- Add dry-run runner/CLI command that executes fetch -> transform and reports counts/validation issues (no DB writes).
- Add a safe connection-test command that resolves credentials in-memory and performs an auth/request check without side effects.

## Non-goals

- No DB load/merge into `observation.*` (covered by loader ticket).
- No worker queue integration or scheduling.
- No UI.
- No MACE push-receiver endpoint (WebComm "upload to your own data server") unless separately requested.
- No plaintext credential material in config or logs.

## Design questions / assumptions

- **Confirmed:** VM credential source is host secure-system master key + encrypted app-managed credential store (via provider interface); connector only receives resolved secret material in memory.
- **Assumption:** first MACE mode is pull (`https://data.macemeters.com/download`); 200=data CSV, 204=no data.
- **Assumption:** timestamps are interpreted in configured site timezone and converted/stored consistently with existing observation rules.
- **Question:** confirm expected MACE location/parameter mapping for the first deployment (single site config vs multi-site config set).
- **Question:** should `*Note` status rows be stored as provenance/audit only, or mapped to observation records/events where possible?

## Acceptance criteria

- [x] A MACE source config can pass connection test against a mock (and real endpoint when credentials are provided via secret provider/ref).
- [x] Dry-run fetches a configured window, stores raw artifact metadata, and outputs canonical mapped records/counts.
- [x] 204/no-data responses are handled as a successful empty run.
- [x] Invalid auth (401), bad request (400), and transient 5xx/429 are surfaced with actionable, redacted errors; retries follow policy.
- [x] Transform handles representative MACE/WebComm CSV rows and `*Note` rows without crashing; malformed rows are reported.
- [x] Unit tests cover request building, auth header construction from resolved refs, cursor/windowing, CSV parsing/mapping, and redaction.

## Files likely touched

- `ingest/transducer_ingest/datasources/connectors/**`
- `ingest/transducer_ingest/datasources/transforms/**`
- `ingest/transducer_ingest/datasources/runner.py`
- `ingest/transducer_ingest/datasources/cli.py`
- `ingest/tests/test_datasource_http_pull.py`
- `ingest/tests/test_datasource_mace_transform.py`
- `docs/external_APIs/` (reference only)

## Notes

Use mocked HTTP tests by default; do not require real credentials in CI/local unit runs.
