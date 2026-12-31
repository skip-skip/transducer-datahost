# 058 - Bermad/Generic GraphQL HTTP POST datasource support

- Status: open
- Priority: high
- Owner: unassigned
- Related: `docs/external_apis/bermad.txt`, `docs/todos/closed/006-datasource-module-foundation.md`, `docs/todos/closed/007-mace-webcomm-connector.md`, `docs/todos/closed/008-solsat-rdiws-connector.md`, `docs/todos/closed/015-datasource-endpoint-catalog-v2.md`, `docs/todos/closed/022-datasource-template-instance-admin-api.md`, `docs/todos/closed/025-datasource-template-instance-form-schema.md`, `docs/todos/closed/026-dashboard-instances-add-template-modal-form.md`, `ingest/transducer_ingest/datasources/config.py`, `ingest/transducer_ingest/datasources/models.py`, `ingest/transducer_ingest/datasources/registry.py`, `ingest/transducer_ingest/datasources/runner.py`, `ingest/transducer_ingest/datasources/connectors/http_pull.py`, `ingest/transducer_ingest/datasources/transforms/mace_webcomm.py`, `ingest/transducer_ingest/datasources/transforms/soap_datatable.py`, `ingest/config/datasources/`

## Goal

Add the datasource runtime pieces required to integrate the BERMAD GraphQL API (and similar generic HTTP POST/JSON APIs) through the existing datasource template/instance system, without embedding secrets and without creating a one-off Bermad-only connector.

## Problem / evidence (current state)

`docs/external_apis/bermad.txt` documents a BERMAD GraphQL endpoint (`POST https://api2.bermad.io/graphql`, JSON body `{operationName, query, variables}`, auth header `x-api-key`, response `data.logsWaterMeterTs[]` with fields like `dateTime`, `entityId`, `sumAmount`).

The current datasource system can represent parts of this, but cannot execute it end-to-end:

- **Config shape exists, runtime does not send it:** `endpoint.request.body` is parsed into `RequestConfig.body` (`config.py` `_parse_request` / `models.RequestConfig`), but `HttpPullConnector._request()` only sends `method/url/headers/params` (`client.request(method, url, headers=headers, params=params)`) and `fetch()` records only URL/method/selected headers/params. No JSON/body is rendered or transmitted.
- **HTTP auth/header support is partially sufficient:** `header_api_key` is already supported (`registry.AUTH_TYPES`, `config` auth parsing, `HttpPullConnector.build_headers()` with configurable `auth.params.header_name`, default `X-API-Key`; request metadata redacts `authorization`/`x-api-key`/cookie/set-cookie). This means the `x-api-key` mechanism is representable, but the body is still missing.
- **No generic JSON/GraphQL transform runtime:** `TRANSFORM_TYPES`/models include `mace_webcomm_csv`, `soap_datatable`, `tabular_mapping`, but `runner._transform_for()` only implements `mace_webcomm_csv` and `soap_datatable` and raises `ConfigError("transform runtime not implemented: ...")` for others. There is no JSON payload parser, no record-path extraction for nested responses like `data.logsWaterMeterTs`, and no generic field-mapping transform wired into runtime.
- **`tabular_mapping` is declared but not runnable:** it is present in registry/model/config validation, but there is no transform implementation/module and no runner dispatch.
- **Templating/format gap:** `HttpPullConnector._render_value()` renders `{runtime.now}`, `{cursor.*}`, `{window.*}` into params (and would be the natural mechanism for body variables) but `runtime.now` is emitted as full UTC ISO (`datetime.now(UTC).replace(microsecond=0).isoformat()`), while BERMAD examples use date strings like `"2026-12-25"` and values such as `timeSlice: "1 days"`. The required date/argument formatting must be confirmed against the real API.
- **Bermad-specific semantics still need confirmation (per doc):** whether `x-api-key` is the only auth requirement, required headers, available operations/schema, pagination/rate limits, supported `timeSlice` values, timezone of `dateTime`, and stable identity fields (`entityId`/`unitId`/project + timestamp + interval).

## Scope

1. **HTTP pull request body support (generic, not Bermad-only):**
   - Extend `HttpPullConnector` to render and send `endpoint.request.body` for `http_pull` requests (POST/PUT/PATCH as applicable), using the existing `_render_value` templating semantics for `{runtime.now}`, `{cursor.*}`, `{window.*}`.
   - Support JSON object/list bodies (GraphQL-shaped payloads) with correct `httpx` request argument (`json=`) and content-type behavior; preserve current no-body GET behavior.
   - Keep request metadata/logging redacted (never leak secret headers/values; define safe handling for body capture/preview metadata so secrets are not recorded if a body ever contains sensitive fields).

2. **Generic JSON record extraction + mapping transform:**
   - Implement a runnable JSON transform (either a real `tabular_mapping` implementation or a new explicit transform type such as `json_records`/`json_mapping`; prefer a name that matches actual behavior and update registry/model/config/runner consistently).
   - Support nested record-path extraction (dot-path / JSON-path-lite) for responses shaped like `{ "data": { "logsWaterMeterTs": [ ... ] } }`.
   - Map extracted records into canonical observation records using explicit config mappings (timestamp parse/timezone, numeric/value parsing, parameter/unit/location/constants, source/observation keys), following existing transform/loader contracts.
   - Handle GraphQL error payloads / empty result sets safely (clear redacted errors; no silent success on `errors` without data).

3. **Runner/validation wiring:**
   - Register and dispatch the new transform in `runner._transform_for()` and keep registry/model/config validation in sync.
   - Add/adjust config validation for POST+JSON body usage and any transform-specific required fields (record path, mappings/input schema) with actionable `ConfigError` messages.

4. **Bermad template/instance readiness (after runtime support):**
   - Add a secret-free Bermad example/template config under `ingest/config/datasources/` (and seed/template-record form metadata as appropriate) that models `getLogsWaterMeterTs` using `cred:` / secret-ref auth (no real keys/IDs committed).
   - Document required instance bindings/overrides (e.g. project/user/entity identifiers, window/cursor fields, `timeSlice`) and the confirmed auth header/fields.
   - Keep frequency/cadence as Dataset Demand policy (not a datasource-instance field), consistent with existing architecture.

5. **Tests (no live network):**
   - Connector unit tests covering POST JSON GraphQL request generation, templated variables, header auth redaction, and no-body regression behavior.
   - Transform tests for nested record extraction, mapping/type parsing, key generation, and GraphQL `errors`/empty responses.
   - Config validation tests for the new body/transform schema and a runnable dry-run/load path test using mocked transport/DB fixtures as appropriate.

## Non-goals

- Do not commit real Bermad credentials, project IDs, user IDs, or private endpoint payload captures beyond the sanitized spec in `docs/external_apis/bermad.txt`.
- Do not hardcode Bermad-specific request logic inside `http_pull`; Bermad should be representable as config/template data.
- Do not claim Bermad is production-ready until a real connection test/dry-run confirms auth, field semantics, timezone, and rate/pagination behavior.
- No dashboard UI changes beyond what is needed to expose the new generic fields (if any); template-page UX cleanup is tracked separately.
- No scheduler/dataset-demand semantic changes.

## Design questions / assumptions

- **Auth:** doc shows `x-api-key`; confirm whether this is the only required auth header and whether any additional headers/cookies/session tokens are required.
- **Time semantics:** confirm `dateTime` timezone/format and whether `from`/`to` must be `YYYY-MM-DD` (example) vs ISO datetimes; decide how to format window/cursor values for this API.
- **Identity/dedupe:** define canonical `location_code`/parameter mapping and stable `source_record_key`/`observation_key` (likely entity/unit/project + `dateTime` + `timeSlice`/metric) before enabling load.
- **Value semantics:** confirm what `sumAmount` represents (units, cumulative vs interval total, relation to `timeSlice`).
- **GraphQL behavior:** confirm response shape on no-data windows, partial errors, pagination, and rate limits; decide retry behavior for GraphQL `errors` payloads with HTTP 200.
- **Transform naming:** either implement the existing declared `tabular_mapping` type for JSON/tabular records or introduce a clearer type name; avoid leaving a declared-but-unrunnable transform type.

## Acceptance criteria

- [ ] An `http_pull` datasource config with a templated JSON `endpoint.request.body` sends the rendered JSON body over HTTP POST in a mocked transport test (no real network), while existing GET/no-body configs remain unchanged.
- [ ] Secrets are not logged or stored in request metadata/artifacts for the new body path (auth headers/redacted fields covered by tests).
- [ ] A generic JSON transform can extract nested records (e.g. `data.logsWaterMeterTs`) and map them into canonical observation records with stable keys and parsed timestamps/values.
- [ ] GraphQL/JSON error and empty-response cases produce clear, redacted failures/warnings (no silent bad success).
- [ ] `runner` dry-run/load dispatch supports the new transform; config validation rejects invalid body/transform definitions with actionable field-path errors.
- [ ] A secret-free Bermad example/template config is added with documented required bindings/overrides and passes config validation/tests.
- [ ] Focused ingest datasource tests pass (`pytest ingest/tests -k "datasource and (http_pull or graphql or json or bermad or tabular_mapping)"` or equivalent new test selection) plus existing datasource regression tests.

## Files likely touched

- `ingest/transducer_ingest/datasources/connectors/http_pull.py`
- `ingest/transducer_ingest/datasources/models.py`
- `ingest/transducer_ingest/datasources/config.py`
- `ingest/transducer_ingest/datasources/registry.py`
- `ingest/transducer_ingest/datasources/runner.py`
- `ingest/transducer_ingest/datasources/transforms/` (new JSON transform module; possibly implement `tabular_mapping`)
- `ingest/config/datasources/bermad_graphql.example.yaml` (or similarly named secret-free example)
- `ingest/tests/test_datasource_http_pull_connector.py` (new/expanded)
- `ingest/tests/test_datasource_*transform*.py` (new)
- `ingest/tests/test_datasource_template_instance.py` / config validation tests (as needed)
- `docs/ingestion.md` / `docs/data-model.md` (only if config schema/docs need updating)

## Notes

- `docs/external_apis/bermad.txt` is an initial captured-spec starting point ("observed confirmed by captured dashboard traffic"; auth/schema/pagination/rate limits still to verify). Treat real API confirmation as a gate before scheduled production pulls.
- Existing built-in template seeding/migrations (`tpl-mace-webcomm`, `tpl-solsat-rdiws`) should remain idempotent; decide separately whether Bermad becomes a seeded built-in template or an example-only config first.
