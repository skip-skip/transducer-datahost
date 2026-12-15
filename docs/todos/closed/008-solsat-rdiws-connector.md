# 008 - SolSat 5 / ROM RDIws connector

- Status: closed
- Priority: medium
- Owner: unassigned
- Related: `docs/todos/open/006-datasource-module-foundation.md`, `docs/todos/open/012-host-secret-anchor-credential-store.md`, `docs/external_APIs/9700-SolSat-5-API-instructions.pdf`

## Goal

Add a SolSat 5 / ROM RDIws connector and transform so configured SolSat sources can be fetched and mapped through the same datasource framework.

## Scope

- Implement SOAP/WSDL connector (`soap_wsdl`) for `https://www.romcomm.net/romrdi/ROMws.asmx` operations.
- Support auth/args pattern required by RDIws (`UserID`, `Password` as operation arguments) resolved via credential references from the secret-provider interface.
- Implement safe connection test using side-effect-free operations (e.g. `CheckServiceStatus`, `GetServerTime` / `GetServerTimeZoneOffset`).
- Implement data fetch operations:
  - `GetUnitData` (windowed, bounded to API limits; default idempotent path).
  - `GetLastRecord` (optional/simple poll mode).
  - `GetQueuedData` only as explicit opt-in mode with clear warnings/guardrails because it marks records delivered.
- Parse ADO.NET `DataTable`/diffgram XML payloads into canonical records.
- Map SolSat fields (`UnitIdent`, `UTC_Date`, lat/long, velocity, heading, etc.) via transform config to target observation schema/keys.
- Handle service protections noted in the PDF (login retry lockout, SQL-injection lockout messaging) with conservative backoff and redacted errors.

## Non-goals

- No DB load/merge into `observation.*` (covered by loader ticket).
- No worker queue integration or scheduling.
- No UI.
- No automatic use of queue-drain mode by default.
- No plaintext credential material in config or logs.

## Design questions / assumptions

- **Confirmed:** VM credential source is host secure-system master key + encrypted app-managed credential store (via provider interface); connector only receives resolved secret material in memory.
- **Assumption:** `GetUnitData`/`GetLastRecord` are the default ingestion modes; `GetQueuedData` requires explicit operator/config opt-in.
- **Assumption:** SolSat timestamps are UTC (`UTC_Date`) and must be normalized using existing observation timestamp rules.
- **Question:** which SolSat fields are required in v1 (position only vs velocity/heading as observation results/metadata)?
- **Question:** what is the canonical location identity for a SolSat unit (`UnitIdent` direct map, or configured location mapping table)?
- **Question:** should queue-drain mode be supported in v1 at all, or deferred until there is an operational need?

## Acceptance criteria

- [x] A SolSat source config validates and can run a side-effect-free connection test using a credential reference.
- [x] `GetUnitData` fetch + transform produces canonical mapped records for sample DataTable XML fixtures.
- [x] 30-day/record-limit constraints are enforced or clearly surfaced before request execution.
- [x] Queue-drain mode (if enabled) is explicit, audited, and documented as side-effectful.
- [x] Auth/lockout/error responses are redacted and actionable; retries avoid credential-lockout amplification.
- [x] Unit tests cover SOAP request arg construction from resolved refs, XML parsing/mapping, and safety guardrails.

## Files likely touched

- `ingest/transducer_ingest/datasources/connectors/soap.py`
- `ingest/transducer_ingest/datasources/transforms/xml_table.py` (or SolSat-specific transform)
- `ingest/transducer_ingest/datasources/runner.py`
- `ingest/tests/test_datasource_solsat_soap.py`
- `ingest/pyproject.toml` (optional SOAP dependency extra, if chosen)

## Notes

Prefer an optional dependency extra for SOAP tooling (e.g. `zeep`) so existing minimal installs are unaffected.
