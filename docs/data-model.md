# Data Model

> **Status:** Sections 1–10 describe the implemented `transducer` model, the `ingest`
> queue, and the v5 dashboard state. Section 11 describes the Phase 10 `observation`
> results schema, which is **implemented locally (uncommitted)** but not yet verified
> on the VM or cut over from the legacy tables. See
> [ADR-029](decisions.md#adr-029-unified-observation-results-schema-with-typed-provenance).

## 1. Entity relationships

```
+-----------+        +-----------+        +-----------+
|  logger   | 1    * |  series   | 1    * |  reading  |
|-----------|--------|-----------|--------|-----------|
| serial PK |--------| series PK |--------| series FK |
+-----------+        | serial FK |        | ts        |
                     | channel   |        | value     |
                     | ident     |        | file FK   |
                     | unit      |        +-----+-----+
                     | data_kind |              |
                     +-----------+              | *
                                                |
+-----------+        +--------------+            |
| location  | 1    * | import_file  | 1         *|
|-----------|--------|--------------|------------+
| loc PK    |--------| file PK      |
| name      |        | sha256       |
| base      |        | serial FK    |
| is_at     |        | location FK  |
| tz        |        | start/stop   |
+-----------+        | status       |
                     +--------------+
```

- `logger` identifies the physical instrument by serial number.
- `location` identifies the monitoring point (and whether it is an aquifer test).
- `series` identifies one channel of one logger in one unit for one data kind.
- `reading` is the time-series fact table.
- `import_file` is both the ingest audit trail and the provenance anchor for readings.
- `ingest.job` is the durable upload/processing queue; it references `import_file` once a
  job completes. It lives in a separate `ingest` schema so the upload role never touches
  domain tables.

## 1a. Datasource config templates/instances (implemented)

`ingest.datasource_config` stores reusable endpoint templates and runnable instances (`kind`, `template_id`, `instance_bindings`, `instance_overrides`; migration `0008`, fresh init `08_datasource_config.sql`). Built-in templates are seeded idempotently (`0009` / `12_seed_datasource_templates.sql`): `tpl-mace-webcomm` and `tpl-solsat-rdiws`.

Template records are secret-free definitions: they carry `endpoint.credential_schema` and a machine-readable `metadata.instance_form` declaring required instance fields (identity, write-only credential bindings, and required connection/site override targets). Instances reference a template and supply only bindings/overrides; runtime resolution merges `template + overrides + instance config + bindings` and enforces required declared fields. Update frequency is not stored on datasource instances; it remains Dataset Demand policy (`ingest.dataset_demand`).

## 2. Tables

### `transducer.logger`

| Column | Type | Notes |
|---|---|---|
| `serial_number` | `text` PK | From `<Serial_number>` |
| `instrument_type` | `text` | e.g. `L5_LTC`, `L5_LT` |
| `model_number` | `text` | e.g. `M5/C80` |
| `firmware` | `text` | e.g. `1.006` |
| `project_id` | `text` | From `<Project_ID>` |
| `first_seen` | `timestamptz` | Default `now()` |
| `last_seen` | `timestamptz` | Updated on import |

### `transducer.location`

| Column | Type | Notes |
|---|---|---|
| `location_id` | `integer` identity PK | |
| `name` | `text` UNIQUE | Header `<Location>`, e.g. `SC-2560`, `MCDMW-04_AT` |
| `base_location` | `text` | Name without `_AT`, e.g. `MCDMW-04` |
| `is_aquifer_test` | `boolean` | True when name ends with `_AT` |
| `latitude` | `numeric(9,6)` | From header |
| `longitude` | `numeric(9,6)` | From header (misspelled `Longtitude` in source) |
| `timezone` | `text` | Default `America/New_York`; per-location override |

### `transducer.series`

| Column | Type | Notes |
|---|---|---|
| `series_id` | `bigint` identity PK | |
| `serial_number` | `text` FK → `logger` | |
| `channel_no` | `smallint` | 1, 2, 3 |
| `identification` | `text` | `LEVEL`, `TEMPERATURE`, `CONDUCTIVITY` |
| `unit` | `text` | `m`, `°C`, `µS/cm`, `kPa` |
| `data_kind` | `text` | `uncompensated` or `compensated`; only uncompensated series are loaded in v1 |

Unique key: `(serial_number, channel_no, identification, unit, data_kind)`.

### `transducer.import_file`

| Column | Type | Notes |
|---|---|---|
| `file_id` | `bigint` identity PK | Monotonic processing order |
| `filename` | `text` | Original filename |
| `sha256` | `char(64)` UNIQUE | Content hash for exact-duplicate detection |
| `download_time` | `timestamp(3)` | `<File_info><Date> + <Time>`; ingest priority; falls back to the file mtime when the header is unreadable |
| `serial_number` | `text` FK → `logger` | Nullable when the file cannot be parsed |
| `location_id` | `integer` FK → `location` | From header; nullable when the file cannot be parsed |
| `start_time` | `timestamp(3)` | Header `<Start_time>` |
| `stop_time` | `timestamp(3)` | Header `<Stop_time>` |
| `num_log` | `integer` | Header `<Num_log>` |
| `parsed_log` | `integer` | Actual parsed `<Log>` count |
| `is_compensated` | `boolean` | Presence of `<Compensation_info>` metadata (filename is advisory only) |
| `data_kind` | `text` | `uncompensated`, or `compensated` for skipped compensated files |
| `status` | `text` | `imported`, `warning`, `empty`, `error`, `skipped_duplicate`, `skipped_compensated` |
| `error` | `text` | Validation/parse detail |
| `imported_at` | `timestamptz` | Default `now()` |

`is_compensated` and `data_kind` are kept consistent by a check constraint:
`is_compensated = (data_kind = 'compensated')`. A `skipped_compensated` row must have
`parsed_log = 0` because no readings are loaded for it.

### `transducer.reading`

| Column | Type | Notes |
|---|---|---|
| `series_id` | `bigint` FK → `series` | |
| `ts` | `timestamp(3)` | Naive local logger time, millisecond precision |
| `value` | `double precision` | Raw channel value |
| `file_id` | `bigint` FK → `import_file` | Provenance |

Primary key: `(series_id, ts)`.

## 3. Operational `ingest` schema

The `ingest` schema is intentionally separate from the `transducer` domain schema. It is
owned by the admin role and granted only to `transducer_upload` and `transducer_ingest`;
`transducer_read` has no access.

### `ingest.job`

Durable queue for uploaded files. The upload API inserts a row; the worker claims it with
`SELECT ... FOR UPDATE SKIP LOCKED`.

| Column | Type | Notes |
|---|---|---|
| `job_id` | `bigint` identity PK | |
| `sha256` | `char(64)` UNIQUE | Content hash; one job per file content |
| `filename` | `text` | Sanitized original filename |
| `byte_size` | `bigint` | Bytes written to the spool |
| `source_client` | `text` | Bearer-token label (or `recovered`) |
| `source_ip` | `inet` | Client address, when available |
| `source_type` | `text` | One of five observation source codes; defaults to `instrument_continuous` |
| `status` | `text` | `queued`, `processing`, `done`, `failed` |
| `import_status` | `text` | Final source-file status, when done |
| `file_id` | `bigint` FK → `observation.source_file` | Set when the loader writes an audit row |
| `attempt_count` | `integer` | Incremented on each claim |
| `next_attempt_at` | `timestamptz` | Backoff gate for retries |
| `locked_at` | `timestamptz` | Claim time; stale locks are requeued |
| `received_at` | `timestamptz` | Default `now()` |
| `started_at` | `timestamptz` | First claim time |
| `finished_at` | `timestamptz` | Terminal time |
| `error` | `text` | Last error, when failed or retrying |

Constraints enforce a lowercase 64-hex `sha256`, a non-blank filename, a positive byte
size, non-negative attempts, and the allowed status values.

### `ingest.worker_heartbeat`

One row per running worker. The worker updates `last_seen` while polling. `/health` and the
Compose healthcheck report `degraded`/unhealthy when the heartbeat is older than
`WORKER_HEARTBEAT_TIMEOUT_SECONDS`.

| Column | Type | Notes |
|---|---|---|
| `worker_id` | `text` PK | Hostname + PID, or `WORKER_ID` |
| `last_seen` | `timestamptz` | Updated on every claim attempt |

### `ingest.file_known(text)`

`SECURITY DEFINER` function returning a boolean: whether the hash already exists in
`transducer.import_file`. It lets `transducer_upload` answer `HEAD /v1/files/{sha}`
without `SELECT` on `import_file` and cannot expose row contents.

## 4. Design notes

### Narrow `reading` instead of a wide table

A wide table (`level`, `temperature`, `conductivity` columns) would need NULLs for
2-channel loggers, separate columns for kPa barometers, and would collide when a future
compensated series shares the same serial/channel. The narrow model handles all of these
with one shape and keeps unit semantics explicit in `series`.

At the current volume the narrow table is roughly 250k–340k rows, which is trivial.

### Naive local time with explicit conversion

The source has no timezone offset. Storing `timestamptz` would require inventing an offset
at ingest and would silently change meaning across DST boundaries. Instead:

- `reading.ts` is `timestamp(3) without time zone`, exactly the logger clock.
- `location.timezone` (or the `SITE_TIMEZONE` default) records how to interpret it.
- The API converts with `ts AT TIME ZONE timezone` when UTC is requested.

Known caveat: during the DST fall-back hour, naive local times are ambiguous. Postgres
resolves them deterministically; this is documented rather than corrected.

### Per-file location attribution

Each file's `<Location>` header is stored on `import_file`. Readings join through `file_id`
for provenance. Filename/header mismatches are recorded in `import_file.error` for review
rather than silently preferred. A future curated deployment table can refine attribution
without changing the reading key.

### `data_kind` future-proofing

Compensated exports reuse the same serial and channels but carry different values. Adding
`data_kind` to `series` and its unique key means a compensated series gets its own
`series_id`, so `(series_id, ts)` never collides with raw data. v1 writes only
`uncompensated`.

## 5. Indexes

| Index | Purpose |
|---|---|
| `reading` PK `(series_id, ts)` | Range scans per series, dedup key |
| `reading` BRIN on `ts` | Broad time-range filtering |
| `reading` btree on `file_id` | Provenance joins and FK maintenance |
| `import_file` UNIQUE on `sha256` | Exact-duplicate detection |
| `import_file` on `(serial_number, download_time)` | Per-logger audit and priority |
| `import_file` on `location_id` | Location joins and FK maintenance |
| `series` UNIQUE on identity | Idempotent series creation |
| `ingest.job` UNIQUE on `sha256` | One job per file content |
| `ingest.job` on `(status, next_attempt_at, job_id)` | Queue claim and backoff |
| `ingest.job` on `received_at DESC` | Recent-job listing |
| `ingest.job` on `file_id` | Join to `import_file` |

## 6. Views

The read role queries curated views instead of `import_file`:

| View | Purpose |
|---|---|
| `transducer.v_reading` | `reading` → `series` → `import_file` → `location`; exposes `series_id`, `serial_number`, `location_id`, `location`, `is_aquifer_test`, `timezone`, `data_kind`, `channel_no`, `identification`, `unit`, `ts`, `value`, `file_id`, `filename`, `download_time`. |
| `transducer.v_reading_utc` | Everything in `v_reading` plus `ts_utc = ts AT TIME ZONE timezone`; local `ts` is retained for comparison. |
| `transducer.v_import` | Audit view with `file_id`, `filename`, `sha256`, `download_time`, `serial_number`, `location_id`, `location`, `is_aquifer_test`, `start_time`, `stop_time`, `num_log`, `parsed_log`, `is_compensated`, `data_kind`, `status`, `error`, `imported_at`. |

The views are owned by the admin role, so the read role does not need direct access to
`import_file` (and does not have it).

## 7. Estimated volume

| Measure | Value |
|---|---|
| Uncompensated files | 101 |
| Log records across files | 173,508 |
| Unique samples `(serial, ts)` | 113,177 |
| Series readings `(serial, channel, ts)` | 233,855 |
| Estimated database size | Well under 100 MB |

## 8. Example queries (illustrative)

Latest level per logger:

```sql
SELECT DISTINCT ON (s.serial_number)
       s.serial_number, r.ts, r.value, s.unit
FROM transducer.reading r
JOIN transducer.series s USING (series_id)
WHERE s.identification = 'LEVEL'
ORDER BY s.serial_number, r.ts DESC;
```

Readings for one logger over a window, in UTC (read role):

```sql
SELECT v.ts_utc, v.identification, v.value, v.unit
FROM transducer.v_reading_utc v
WHERE v.serial_number = '1096042'
  AND v.ts >= '2026-01-01' AND v.ts < '2026-02-01'
ORDER BY v.ts;
```

## 9. Compensated extension (future)

- Ingest compensated files with `data_kind = 'compensated'`.
- Series are created separately by the extended unique key.
- A view can pivot raw and compensated values side by side by timestamp.
- No change to `reading` primary key is required.

## 10. Dashboard state (not SQL)

### 10.1 Datasource credential store (ticket 012)

`ingest.datasource_credential` stores **encrypted** datasource secret blobs (AES-256-GCM,
app-side) plus non-secret metadata (`credential_id`, name/kind/provider/scope, status,
version, timestamps). Plaintext secret payloads are never stored; decryption requires the
host-anchored master key (`DATASOURCE_MASTER_KEY_FILE` / Docker secret). Runtime resolution
is by `cred:<credential_id>[:<field>]`.

### 10.2 Datasource config/status store (ticket 010, 021)

`ingest.datasource_config` stores datasource endpoint/transform config JSON + metadata/version.
Ticket 021 adds template/instance modeling:

- `kind` (`template` | `instance`, default/backfill `instance`) and nullable `template_id`
  (self-FK to `ingest.datasource_config.config_id`; templates must not set it).
- `instance_bindings` / `instance_overrides` JSONB objects for instance-specific credential
  bindings and scoped config overrides.
- Existing rows backfill as runnable instances with no template reference/behavior change.

Templates are reusable endpoint/transform definitions (including `credential_schema`) and are
not runnable; instances may reference a template and resolve to an effective runtime config by
merging template + overrides + credential bindings. Secret values are still never stored in
these tables (only refs/metadata/bindings).

`ingest.datasource_state` stores runtime/status summary (cursor state, last run/success/error,
last test result summary, last payload hash/counts). `ingest.datasource_run` stores run history.
Secret values are not stored in these tables (only refs/metadata).

The dashboard deliberately adds no tables and no database role. Its layout state is a
single JSON document on the `dashboard_state` Docker volume, owned by the dashboard
service:

- `scenes`: shared scenes visible to every valid read token. Each scene has a name and a
  list of figures.
- Each figure stores `id`, `title`, `x_label`, `y_label`, optional `template`,
  optional figure-level `aggregation`, `mappings`, a grid `layout` (`x`, `y`, `w`,
  `h`), `created_at`, and `updated_at`.
- `ui[<read-token label>]`: selected scene, selected figure, scenes drawer collapse
  state (`scenes_tray_collapsed`), selected page (`page`, default `dashboards`), and
  selected dataset (`selected_dataset_id`, default `null`).
- `datasets`: shared named subset definitions over the transducer data-block. Each
  dataset stores `id`, `name`, `operations`, `created_at`, and `updated_at`. Operations
  are ANDed in order and currently support `column_filter` (`field`, `include`,
  `exclude`), `date_range` (`field`, `start`, `end`), and `value_range` (`field`,
  `min`, `max`). Datasets are not materialized row copies; no figure-to-dataset binding
  exists yet, so every reference count is `0`.
- A dataset can be downloaded as CSV of its matching reading rows. Export reads
  `/readings` with `limit`/`offset`, requires a `date_range` on `ts` for the API's
  bounded window, and is allowed only when a capped probe (10,001 rows) finds at most
  10,000 matching rows. It compiles simple single-value column filters and the date
  range into API parameters, then applies every operation client-side for correctness.
  No rows or export state are persisted; the CSV is generated on demand and no
  background export job exists.

Unpublished figure edits are not part of the document. They live in the browser session
as a per-figure draft and are discarded on reload; publishing writes the changed figure
fields back to the shared scene.

Figures no longer bind to a single `series_id` and `location_id`. `template` names
a chart recipe (default `timeseries`), and `mappings` bind that template's declared
fields to whitelisted grouped-points columns. The API catalog supplies the fields
and accepted column types, so state validation only requires short string keys with
column-name-or-null values. Older figures that kept `aggregation` inside `mappings`
are normalized in memory on load without a state version bump or file rewrite.
Figure-level `aggregation` selects `mean` (the default), `min`, `max`, `count`, or
`sum` and reduces each bucket into the `value` field. The dashboard reads bucketed,
optionally grouped rows from `GET /api/points` with `y` and `aggregation` query
params; the endpoint returns the aggregated `value` and echoes both params. Those
rows draw from `v_reading` and `v_reading_utc`, so the read role needs no new grants.
New figures start with a `start_date`/`end_date` for the trailing 30 days ending
today in the site time zone. A figure may override that range, and a figure with
both dates cleared uses the global `DASHBOARD_DEFAULT_WINDOW_DAYS` window.

A version 3 document is archived as `state.v3.json` and replaced with a fresh empty
version 5 document on first load; version 1 and version 2 documents are archived as
`state.v1.json` and `state.v2.json` under the same rule. Version 4 documents are
migrated additively to version 5 (scenes preserved, `datasets` added, UI defaults
filled). Archived files are never published into the shared scenes. See
[dashboard-panel-design.md](dashboard-panel-design.md#4-state-model-version-4) for
the legacy document shape, atomic-write behavior, and backup procedure. Migrating this
state into PostgreSQL later would not change the timeseries schema.

## 11. Unified results schema (Phase 10)

> **Status: implemented locally (uncommitted).** The `observation` schema, loaders,
> ingest-queue integration, curated view, and `/results/points` endpoint exist in the
> working tree. Sections 1–10 still describe the legacy `transducer` model used by the
> current dashboard. VM verification, production re-ingest/cutover, and source-aware
> dashboard charts remain pending. See
> [ADR-029](decisions.md#adr-029-unified-observation-results-schema-with-typed-provenance)
> and [Phase 10](roadmap.md#phase-10--unified-results-schema).

### 11.1 ERD

```
  +------------+       +-----------------------+       +-------------------+
  |  location  | 1   * | observation.result    | *   1 | parameter_unit    |
  |------------|-------|-----------------------|-------|-------------------|
  | location_id|       | result_id (PK part)   |       | parameter_id (PK) |
  | name       |       | observed_at (PK/key)  |       | unit_id (PK)      |
  +------------+       | location_id FK        |       +---------+---------+
                       | parameter_id/unit_id  +-----------------+
                       | typed value columns   |
                       | detection_flag_id     |
                       | reporting_limit       |
                       | source_event_id FK    |
                       | source_file_id FK     |
                       | observation_key       |
                       | revision fields       |
                       | source_record_key     |
                       | extra jsonb           |
                       +----------+------------+
                                  | *
                                  | 1
                       +----------+------------+
                       | observation.source_event |  (supertype)
                       |--------------------------|
                       | source_event_id PK       |
                       | source_type_id FK        |
                       | source_key               |
                       | source_file_id FK        |
                       | event_at / recorded_at   |
                       | notes / extra            |
                       +--+-----+------+-----+
                          |     |      |     |  exactly one matching subtype
             +------------+     |      |     +-----------+
             |                  |      |                 |
      +------+-----+   +--------+--+  +-+-------+   +-----+------+
      |source_field |  |source_instr|  |source_  |   |source_lab  |
      +-------------+  +------------+  +---------+   +------------+
```

### 11.2 Table list

These tables exist in `db/init/06_observations.sql` and `db/migrations/0002_observations.sql`:

| Table | Role |
|---|---|
| `result` | Single fact table; one row per measured or observed result |
| `source_type` | Source code directory (`direct_observation`, `instrument_continuous`, `instrument_discrete`, `automated_sampler`, `lab_order`) |
| `source_event` | Provenance supertype for result sources and sample-collection sources |
| `source_field` | Subtype: observer/person, optional instrument, method |
| `source_instrument` | Subtype: channel/deployment for logger and discrete measurements |
| `source_sampler` | Subtype: instrument/deployment/program/bottle for automated samplers |
| `source_lab` | Subtype: lab order/sample/laboratory, analysis and report times |
| `location` | Monitoring location |
| `instrument` | Physical instrument |
| `instrument_channel` | Channel metadata for an instrument |
| `instrument_deployment` | Instrument at a location over a time range |
| `lab_order` | Lab order header |
| `lab_sample` | Lab sample with collection source and `collected_at` |
| `laboratory` | Laboratory directory |
| `person` | People such as observers and sample collectors |
| `parameter` | Measured parameter/analyte |
| `unit` | Unit of measure |
| `parameter_unit` | Allowed parameter/unit pairs; composite FK target |
| `method` | Method catalog |
| `fraction_type` | Fraction (for example total or dissolved) |
| `detection_flag` | Detection flags for nondetect results |
| `quality_flag` | Quality flags |
| `qualifier` | Qualifier catalog |
| `result_qualifier` | Qualifiers attached to results |
| `source_file` | Generic source file for all source types |

### 11.3 `observation.result`

Single fact table: one row per measured or observed result. It is range-partitioned by
`observed_at` (yearly partitions 2015–2030 plus `result_default`), with primary key
`(result_id, observed_at)`.

| Column | Notes |
|---|---|
| `result_id` | Identity key; part of the primary key |
| `location_id` | FK → `location` |
| `observed_at` | `timestamptz`; part of the primary key and the partition key |
| `parameter_id` | FK → `parameter` |
| `unit_id` | FK → `unit`; paired with `parameter_id` by composite FK `result_unit_allowed` → `parameter_unit` |
| `value_kind` | `numeric`, `text`, `categorical`, or `nondetect`; CHECK `result_value_shape` |
| `value_num` | Numeric value; only for `numeric` |
| `value_text` | Text or category value; only for `text` / `categorical` |
| `detection_flag_id` | FK → `detection_flag`; required for `nondetect` |
| `reporting_limit` | `numeric`; required for `nondetect` |
| `method_id` / `fraction_type_id` / `quality_flag_id` | Optional FK columns |
| `source_event_id` | FK → `source_event` |
| `source_file_id` | FK → `source_file` |
| `observation_key` | Logical identity of the observation |
| `replicate_no` / `revision_no` / `is_current` / `supersedes_result_id` | Revision tracking; one current row per `(observation_key, replicate_no)` |
| `source_record_key` | Stable key from the upstream record |
| `extra` | `jsonb` for unmapped source attributes |
| `created_at` | Insert timestamp |

### 11.4 Value typing in PostgreSQL

Value typing is enforced by the database, not only by application code. `value_kind` is
one of `numeric`, `text`, `categorical`, or `nondetect`, and CHECK constraint
`result_value_shape` restricts the typed columns:

- `numeric`: `value_num` only — no `value_text`, detection flag, or reporting limit.
- `text` and `categorical`: `value_text` only — no numeric value, detection flag, or
  reporting limit.
- `nondetect`: detection flag and reporting limit required — no numeric or text value.

### 11.5 Provenance: `source_event` and subtypes

`observation.source_event` is the provenance supertype. It renames the earlier proposed
`source` table so it can represent both result sources and sample-collection sources.
Columns: `source_event_id`, `source_type_id`, `source_key`, `location_id`, `source_file_id`,
`event_at`, `recorded_at`, `notes`, and `extra`. The seeded source type codes are
`direct_observation`, `instrument_continuous`, `instrument_discrete`, `automated_sampler`,
and `lab_order`.

Matching subtype tables carry the details:

- `source_field` — observer/person, optional instrument, and method.
- `source_instrument` — instrument and channel/deployment, with `acquisition_mode`
  `continuous` or `discrete`.
- `source_sampler` — instrument, deployment, program, and bottle, for automated samplers.
- `source_lab` — lab order, sample, and laboratory, with analysis and report times.

### 11.6 Enforcement rules

- CHECK constraint `result_value_shape` implements the value-typing rules in section 11.4.
- Composite FK `result_unit_allowed` on `(parameter_id, unit_id)` → `parameter_unit`
  enforces parameter/unit compatibility.
- Deferrable constraint triggers enforce the cross-table rules so loaders may insert a
  source and its subtype in either order within a transaction:
  - `source_event_subtype_required`: a source must have a matching subtype;
  - `source_field_type_matches`, `source_instrument_type_matches`,
    `source_sampler_type_matches`, `source_lab_type_matches`: the subtype must match the
    source type, with delete triggers keeping that invariant;
  - `result_source_consistent`: a result must be consistent with its source;
  - `lab_sample_collection_source_typed`: a lab sample's collection source has the right
    subtype;
  - `result_current_unique`: one current row per `(observation_key, replicate_no)`.
- Non-deferred triggers `source_event_immutable` and `lab_sample_immutable` protect keys.

### 11.7 Lab sample collection lineage

Lab samples are traceable to who or what collected them via
`lab_sample.collection_source_id` → `source_event`. Field staff use a
`direct_observation` source event with a `source_field` subtype; automated samplers use an
`automated_sampler` source event with a `source_sampler` subtype. Several samples can share
one field-visit source event. For results from a `lab_order` source, `source_lab` links the
result to the lab order, sample, and laboratory and carries the analysis and report times.
`result_source_consistent` requires a lab result's `location_id` to match the sample and
its `observed_at` to equal `lab_sample.collected_at`.

### 11.8 Migration and cutover strategy

The current `transducer.logger`, `location`, `series`, `import_file`, and `reading`
tables will become legacy. Existing logger readings will be **re-ingested** into
`observation.result`; old data may be destroyed and re-integrated, so no row-by-row
migration is required. `transducer` compatibility views will be kept only during
cutover and then dropped along with the old tables.

The SQL files `db/init/06_observations.sql` for fresh volumes and
`db/migrations/0002_observations.sql` for existing volumes now exist in the working tree.
The init copy uses `ON_ERROR_STOP` and an explicit transaction; the migration copy relies
on the runner's transaction. Applying them on fresh and existing volumes still needs VM
verification. `db/migrations/0001_ingest.sql` must not be edited because the migration
runner tracks applied files by checksum. The migration clears legacy `ingest.job.file_id`
values before repointing the FK to `observation.source_file`; it deliberately does **not**
create placeholder `source_file` rows from `transducer.import_file`, because those rows
would make the subsequent file re-ingest look like a duplicate and leave `observation.result`
empty. The SHA remains the stable cross-schema link through `ingest.file_known()`.

### 11.9 Ingest queue, API, and dashboard

`ingest.job.source_type` now records one of the five source codes, `ingest.job.file_id`
references `observation.source_file`, and `ingest.file_known()` checks `ingest.job`,
`observation.source_file`, and `transducer.import_file`. The curated `observation.v_result`
view and `GET /api/results/points` exist. The dashboard client has a `result_points()`
method and extra color options, but charts still render legacy `/points` buckets through
`GET /charts/timeseries.png`; source-aware chart wiring is pending.

### 11.10 Timestamps

New-schema timestamps are `timestamptz`, superseding the old naive-local-time convention
for new data. The loader rejects ambiguous or nonexistent local times explicitly instead
of relying on PostgreSQL's conversion rules. ADR-005 remains the historical record for
`transducer.reading.ts` and the API's local/UTC conversion; it is not retroactively changed.

## 12. Demand-controlled cache model (tickets 015-019, 031+)

**Ticket 016/031/035 (implemented):** `ingest.dataset_demand` stores DB-backed inferred dataset-source demand declarations (PK `(dataset_id, target_source_id)`: target source/capability, refresh_interval_hours >=1, aggregation method, canonical filter_definition JSON, policy metadata, audit fields). Rows are synced from dashboard dataset config (`sources` + `sync`) via admin sync endpoint; capability is auto-picked deterministically per source. Manual per-row UI CRUD is not the primary workflow. Ticket 035 replaces the legacy `aggregation_window` column with an explicit **window spec** (`window_days integer >=1`, `window_end_mode` in `today`/`fixed_date`, `window_end_date date` required only for `fixed_date`) and a normalized **frame** JSONB object (`frame`, default `{"size":1,"unit":"hour"}`). Input payloads still accept `aggregation_window` as a frame alias; APIs return `frame` plus the legacy alias. This is a destructive fresh-init/migration change; no demand rows are preserved across the migration.

**Ticket 018/035 (implemented, first slice):** `cache.dataset_window` / `cache.dataset_window_payload` / `cache.gc_run` (+ `cache.v_materialized_window`) store demand-window materialization metadata/provenance and GC audit. Ticket 035 aligns cache metadata naming with demand: `aggregation_window` is replaced by `frame` JSONB and `window_spec` JSONB records the normalized window spec; `metadata` carries the frame/window spec and contributing dataset IDs for scheduler-run provenance. GC retires stale unreferenced cache metadata/links only; it never deletes `observation.*` source/result rows.

**Status:** planned. This section defines the target model for dataset-driven API ingestion;
tables/migrations are not implemented yet.

### 12.1 Design intent

- `observation.*` remains the canonical typed result schema/semantics.
- The "main project DB" used by active dashboard/API reads becomes a demand-controlled cache of
  materialized data (windowed/aggregated where configured).
- Datasets declare demand (which API endpoint/capability, refresh cadence, aggregation/window).
- Scheduler pulls only active demand. Data with no active dataset reference becomes stale, stops
  refreshing, and is eligible for retirement/GC under policy.

### 12.2 Control-plane entities (planned)

- `catalog.datasource_endpoint` (or extension of `ingest.datasource_config`): stable endpoint id,
  API name/protocol, connector/capability descriptors, credential schema/refs, schema mapping
  metadata, tags, replayability/side-effect flags.
- `catalog.dataset` (DB-backed): owner, name, enabled flag, target endpoint/capability refs,
  refresh frequency (1-hour increments), aggregation method, aggregation window size, downstream
  canonical-schema filter definition, retention/freshness policy.
- `catalog.dataset_demand`: normalized demand rows compiled from datasets (series/source key,
  window policy, aggregation policy, next refresh due, active refs).
- `ingest.datasource_run` / `catalog.dataset_refresh_run`: planned/actual run audit, rows fetched,
  rows materialized, errors, duration, no secrets.

### 12.3 Cache/materialization entities (planned)

- `cache.series_registry`: canonical series identity (location/parameter/unit/source/aggregation).
- `cache.series_window` (or chunk): materialized window metadata, demand refcount/lease,
  `last_accessed_at`, `last_refreshed_at`, `stale_after`, `retire_after`, `rebuildable`.
- `cache.observation_*` materialized rows: canonical-schema-compatible rows (or view-compatible
  projection) carrying aggregation/window provenance.

### 12.4 Invariants (planned)

- No plaintext secrets in control-plane tables; only credential refs/ids and encrypted blobs.
- Dataset demand declarations are validated against datasource capability/mapping metadata.
- Refresh frequency is an integer number of hours (`>= 1`).
- Aggregation method/window are explicit and validated per capability/target type.
- Unreferenced cache rows are never refreshed by scheduler; they may be GC'd only by retention
  policy.
- Dataset filter operations are applied downstream of materialized canonical data (query layer),
  not as ad-hoc source API semantic changes.
