# Ingestion Design

## 1. Source profile

| Attribute | Value |
|---|---|
| File type | Solinst `.xle` XML (`<Body_xle>`) |
| Encoding | UTF-8 without BOM (current export); Windows-1252 fallback for older files; `°C`, `µS/cm`; numeric values are ASCII |
| Namespace | None |
| Generations | `DataGrabber V3.001` (compact) and `Version 4.7.0` (indented, extra fields) |
| Channel metadata | `<ChN_data_header>` with `<Identification>` and `<Unit>` |
| Data records | `<Log id="N">` with `<Date>`, `<Time>`, `<ms>`, `<ch1>`, `<ch2>`, optional `<ch3>` |
| Long-term interval | 4 hours |
| Aquifer-test interval | 2 Hz (`ms` 0 / 500) |
| Compensation marker | `<Compensation_info>` metadata block in the body (authoritative); filename `Compensated` token is advisory |
| Observation JSON | UTF-8 JSON object for `direct_observation`, `instrument_discrete`, `automated_sampler`, and `lab_order` sources |

The `.xle` parser must not assume indentation, field presence, channel count, or a fixed
interval. Observation JSON contracts are in [section 15](#15-observation-json-contracts).

## 2. Ingestion architecture

The parser and loader run on the VM next to PostgreSQL. The Windows host only moves files
over HTTPS.

```
Windows uploader                 VM
-----------------                ------------------------------------------
scan / settle / hash  --HTTPS--> Caddy :8443 -> ingest API (upload role)
HEAD /v1/files/{sha}                 |  stream to spool
POST /v1/uploads                     |  insert ingest.job
                                     v
                                  ingest worker (ingest role)
                                     |  claim with FOR UPDATE SKIP LOCKED
                                     |  dispatch by source_type:
                                     |  .xle / field JSON / lab JSON
                                     v
                                  PostgreSQL: observation + transducer (legacy) + ingest
```

The upload API enforces transport-level rules: the size limit, a valid file-extension and
`source_type` pairing, the `</Body_xle>` marker for `.xle`, and UTF-8 JSON decoding plus a
minimal JSON shape check for `.json`. It stores the file under its SHA-256 in the spool
and enqueues a job. Parsing, compensation detection, full validation, revisioning, and
loading happen in the worker.

### 2.1 External datasource pulls (current)

External API datasources are configured separately from file uploads (`ingest.datasource_*`
control-plane tables + `transducer_ingest.datasources` module). Current runtime is manual /
operator-triggered (`source validate/test-connection/dry-run/load`, admin test-connection).
Successful loads write canonical observation results and record run/status metadata.

Datasource configs support schema v1 (legacy) and v2 (catalog) formats. v2 adds safe catalog
metadata for planning: `api_name`/`protocol`, endpoint capability catalog (`kind`, operation,
param schema, cadence/constraints, side-effect/replayability flags), `credential_schema`
(required fields; values remain secret refs), and explicit `transform.mappings` from source
fields to canonical observation targets (type/unit/timezone metadata). See
`ingest/config/datasources/*.example.yaml`.

HTTP pull datasource notes (generic): `endpoint.request.body` is supported for JSON object/list
POST/PUT/PATCH/DELETE requests and is rendered with the same `{runtime.now}` / `{cursor.*}` /
`{window.*}` templating used by params. JSON responses can be mapped with
`transform.type: json_records` (or `tabular_mapping`, alias) using `transform.input.record_path`
(dot path) + `transform.mappings`; GraphQL `errors` payloads with no usable records fail with a
redacted error. Request metadata captures only redacted body shape/keys (never body values).

### 2.2 Planned demand-controlled pull model (tickets 015-019)

**Ticket 017 (implemented, first slice):** `transducer-ingest scheduler --once [--dry-run] [--json]` plans pulls from active DB dataset-demand rows (`ingest.dataset_demand`) and executes due jobs using existing datasource connector/transform/loader. It uses hourly-aligned windows, 1-hour cadence due checks, per-source single-job-per-tick limiting, deterministic job keys, and skips side-effecting capabilities by default. Runs are recorded in `ingest.datasource_run/state` (no secrets).

**Ticket 036 (implemented):** a separate long-running `demand-scheduler` compose service runs `transducer-ingest scheduler --loop` (default `SCHEDULER_INTERVAL_SECONDS=3600`, hourly). Each tick invokes the same scheduler-once logic and emits a JSONL tick summary (`planned/executed/skipped`, tick timestamps, dry-run flag; per-item details come from scheduler result and do not include secret values). The loop keeps running after a tick error (next interval acts as retry) and exits cleanly on SIGTERM/SIGINT. Manual `transducer-ingest scheduler --once [--dry-run] [--json] [--limit N]` remains supported for operators. The scheduler uses the ingest DB role and existing datasource secret resolver; no new secret types are introduced. Daemonized cache/materialization beyond current window metadata, staleness/GC automation, and dashboard UI remain planned.

**Ticket 018 (implemented, first slice):** scheduler records planned/refreshed demand windows in `cache.dataset_window` and marks windows for disabled/absent demand as stale/unreferenced. `transducer-ingest cache-gc [--dry-run]` retires stale unreferenced cache metadata/link rows (`cache.*` only; no `observation.*` deletions) and records `cache.gc_run` audit rows. Non-replayable candidates are skipped by GC.

**Ticket 032 (implemented):** scheduler reduces inferred dataset-source demands before execution. Demands are grouped by bucket (`target_source_id` + `target_capability_id` + normalized aggregation method/window); different agg/window/method stay separate. Per bucket: `refresh_interval_hours` is the minimum across contributing datasets, due is computed from that reduced interval, and one pull executes per due bucket window (bucket job key, not dataset id). Run summaries/cache metadata record contributing dataset IDs/count; per-dataset cache windows are recorded for provenance/materialization linkage. Filters are downstream-only and do not affect pull planning.

**Ticket 035 (implemented):** inferred demand carries an explicit coverage window and frame. The **window spec** is `window_days` (>=1), `window_end_mode` (`today` or `fixed_date`), and `window_end_date` (required only for `fixed_date`). The **frame** is a normalized `{size,unit}` object (default 1 hour); the legacy `aggregation_window` name is accepted as a frame alias on input and output but storage/API canonical naming is `frame`. Coverage window computation is now spec-driven, not cadence-driven: `today` uses the UTC hour floor as end and subtracts N days for start, so boundary advancement produces new job keys; `fixed_date` uses the selected day's end-of-day UTC exclusive boundary and subtracts N days, so the same window/job key is idempotently satisfied after success. `refresh_interval_hours` remains the due-check cadence and the minimum wins per reduced bucket. Bucket identity and job keys include source, capability, aggregation method, frame, window spec, and computed window bounds; different specs/frames/methods never collapse. Scheduler summaries, runtime demand metadata, and cache windows include window spec, frame, and contributing dataset IDs/count (no secrets). Frames are plumbing/metadata only; no frame-based materialization or pull-time filtering is performed.

Planned behavior (not implemented yet):

- **Datasets declare demand**: target API endpoint/capability, refresh frequency in 1-hour
  increments, aggregation method, and aggregation window size.
- **Scheduler plans pulls** from active dataset demand only. No active dataset reference means
  no scheduled API refresh.
- **Main DB is an intermediate cache/materialization tier** for demand-referenced data.
  Unreferenced data becomes stale, is excluded from refresh, and is retired by GC under
  space/age policy.
- **Dataset filtering is downstream** of main DB materialization and is evaluated against
  canonical DB schema (query/read layer), not by bespoke per-dataset source fetch logic.

This keeps external API access auditable and bounded while making storage/refresh cost follow
actual dataset demand.

## 3. Upload selection

A file is eligible for upload when all of the following are true:

1. Extension is `.xle` or `.json` (case-insensitive). `.xle` requires
   `source_type=instrument_continuous`; `.json` requires a field, sampler, or lab type.
2. Content is complete: `.xle` ends with `</Body_xle>`; `.json` decodes as a UTF-8 JSON
   object with `location`, `results`, and the required fields for its declared source type.
   Full contract validation still happens in the worker.
3. The file's last-write time is older than `INGEST_SETTLE_SECONDS` (default 120s), to
   avoid reading a file mid-sync.
4. Its SHA-256 is not already known to the API (`HEAD /v1/files/{sha}` returns 404).

The `.zip` archive is ignored. Subdirectories are scanned recursively. Compensated `.xle`
files are still uploaded: the worker records them as `skipped_compensated` source-file
rows, which keeps the provenance complete.

### Compensation detection

Detection uses file contents, not the filename:

```
is_compensated = body contains <Compensation_info>
```

The filename token `Compensated` (case-insensitive, and not the `uncompensated` prefix) is
used only as a consistency check and is never used to include or exclude a file. In the
current export the two signals agree on all 147 files: 46 have both, 101 have neither. If
they ever disagree, metadata wins and the discrepancy is recorded in the source-file
audit row (`transducer.import_file.error` during legacy cutover).

Why not use the numeric values? Compensated `ch1` is the compensated result and is often
near zero or slightly negative, but 36 of 46 compensated files contain no negative value,
and some aquifer-test compensated files reach `ch1` ≈ 28. One uncompensated file has all
`abs(ch1) < 1`. Value-based rules therefore produce both false negatives and false
positives. `Created_by` is also not a discriminator: compensated files use `Version 4.6.3`
or `Version 4.7.0`, and 20 uncompensated files also use `Version 4.7.0`.

## 4. Parse steps

1. Read bytes; decode as UTF-8, falling back to Windows-1252 for older exports. UTF-8 is
   tried first because cp1252 accepts every byte sequence and would silently mis-decode a
   UTF-8 file.
2. Parse XML with a hardened parser (`defusedxml`); reject malformed documents.
3. Extract file metadata: `<File_info>` date/time, creator/version.
4. Extract instrument metadata: serial, type, model, firmware, project, channel count.
5. Extract data header: location, latitude, longitude, sample rate, start/stop, num log.
6. Extract channel headers into `(channel_no, identification, unit)`.
7. Extract every `<Log>`: combine `Date`, `Time`, and `ms` into a `timestamp(3)`.
8. Emit normalized observation records: one `observation.source_file`, an
   `instrument_continuous` `source_event` with `source_instrument`/channel metadata, and one
   typed numeric `result` per `(channel, timestamp)`. JSON files emit field, sampler, or lab
   provenance instead; see [section 15](#15-observation-json-contracts).

## 5. Validation matrix

| Check | Severity | Action |
|---|---|---|
| XML parses | Fatal | `status = error`, no rows |
| Serial number present | Fatal | `status = error` |
| At least one `<Log>` | Fatal | `status = empty` |
| Date/time/ms parseable | Fatal for that record | Record skipped; file `warning` |
| Channel value numeric | Fatal for that record | Record skipped; file `warning` |
| `<Num_log>` differs from parsed count | Warning | Import; note in `error` |
| `Stop_time < Start_time` | Warning | Import log data; note in `error` |
| Filename/header location mismatch | Warning | Import header location; note in `error` |
| Duplicate `(series, ts)` within one file | Warning | Keep last occurrence; note count |
| Unknown channel count or unit | Warning | Import what is known; note in `error` |
| Blank channel identification or unit | Fatal | `status = error`, no readings |
| `<Compensation_info>` present | Skip | `status = skipped_compensated`, no readings |
| Filename/metadata compensation mismatch | Warning | Metadata wins; note in `error` |
| SHA-256 already imported | Skip | `status = skipped_duplicate` |

Rationale: header fields are frequently unreliable in this export (12 files have
`Stop_time < Start_time`), but their log data is still valid. Only reject when the data
itself cannot be read.

## 6. Identity and deduplication

### File level

- `sha256` is unique in `observation.source_file`, `ingest.job`, and the legacy
  `transducer.import_file`. Exact copies (`- Copy`, `(2)`, `(3)`, `_jh`,
  `REFERENCE BARO_` prefix) are skipped after the first import.
- The uploader asks `HEAD /v1/files/{sha}` before sending a file, so a hash known to any
  of those three sources never transfers again.
- A duplicate that races past the `HEAD` check returns the existing job with HTTP 200 and
  does not create a second job.
- A duplicate `sha256` is **report-only** at the loader: the file is counted and listed in
  the run summary, but no second source-file row is written. On the current export this
  skips 29 byte-identical files (28 uncompensated, 1 compensated) and leaves 118 audit rows
  on a fresh full load.
- 31 of the 101 uncompensated files are fully redundant in the current export when files are
  ordered by `download_time` then filename: 28 are exact duplicates and 3 contain only
  readings already seen in earlier files. Redundancy is computed from the prepared files
  with the same `(serial, channel, ts)` rule as the database-free report, so the loader and
  report agree.

### Row level

- Result identity is `observation_key` (`instrument:<serial>:<channel>:<observed_at UTC
  ISO>` for `.xle`); the `ms` field is essential because aquifer-test files contain two
  samples per second.
- Files are processed in ascending `download_time` (`<File_info>` date/time), then by
  filename as a tiebreaker.
- One current row is allowed per `(observation_key, replicate_no)` by trigger
  `result_current_unique`. A new source record for the same key retires the old row
  (`is_current = false`), increments `revision_no`, and sets `supersedes_result_id`. A
  repeat of the same `(source_event_id, source_record_key)` is a no-op. Partial or
  superseded rows remain available in base `observation.result`; `v_result` exposes only
  current rows. A re-run of the same export inserts zero rows.

## 7. Load strategy

1. Parse the file fully in memory (largest `.xle` is ~3.8 MB, so this is safe).
2. Begin a transaction.
3. Insert `observation.source_file` with SHA-256, size, received time, and source type.
4. Upsert location and, for `.xle`, instrument/channel metadata.
5. Insert the typed `source_event` and exactly one matching subtype.
6. Insert or revision one typed `observation.result` per reading; deferred triggers check
   source/subtype, unit compatibility, and current-row uniqueness at commit.
7. Mirror the same logger file into `transducer.import_file`, `transducer.series`, and
   `transducer.reading` in the same transaction. This is a temporary compatibility write
   for `/points` and `/imports`, removed at the curated cutover.
8. Update `source_file.status`, `error`, and `parsed_log` in both schemas.
9. Commit. On any failure, roll back and record `status = error` in a separate transaction.

Compensated `.xle` files are recorded with `status = 'skipped_compensated'`,
`data_kind = 'compensated'`, and no results. They are audit rows in their own transaction.

A dry run executes the same per-file transactions inside one outer transaction and rolls
the whole thing back at the end, so the reported new/overlap counts are exact without
leaving persistent changes. `--since <date>` filters on the header `<File_info>` download
time before loading; files without a download time use their modification time.

The worker calls `load_one()` for `.xle`, `load_field_one()` for `direct_observation`,
`instrument_discrete`, and `automated_sampler`, and `load_lab_one()` for `lab_order`.
Deterministic source-data failures are classified as terminal: the file is moved to the
failed spool, `ingest.job` is marked failed without consuming retries, and a `source_file`
audit row is written where one could be created. Transient database failures are recorded
only in `ingest.job`, so the file can be retried without a misleading audit row.

## 8. Status model

| Status | Meaning |
|---|---|
| `pending` | Source file recorded; load not finished |
| `imported` | Parsed cleanly; rows loaded |
| `warning` | Rows loaded, but a non-fatal anomaly was recorded |
| `empty` | File contained no records |
| `error` | File could not be parsed or loaded; `error` has details |
| `skipped_duplicate` | SHA-256 already present |
| `skipped_compensated` | `<Compensation_info>` present; audited, no results loaded |

`observation.source_file` is the canonical audit log, with `extra` carrying location and
parsed-log details. Logger loads also mirror import-file and reading rows into the legacy
schema in the same transaction, so the dry-run report, `GET /imports`, and `/points` keep
working until cutover.

The queue has its own lifecycle: `queued` → `processing` → `done`/`failed`. A job's
`import_status` mirrors the final source-file status, and `source_type` is recorded on
every job.

## 9. Dry-run report

`ingest --dry-run` prints, without writing:

- Selected files split by compensated/uncompensated, plus imported, warning, empty, error,
  duplicate, and redundant counts.
- Aggregate new reading rows, overlapping rows, and unique samples.
- With `--all`, every per-file status, log count, reading count, new rows, and overlaps.
- A comparison against expected full-export totals.

Expected current-export results:

| Metric | Expected |
|---|---|
| Files selected | 147 (101 uncompensated, 46 compensated) |
| Imported files | 59 |
| Warning files | 12 |
| Empty files | 1 |
| Error files | 1 |
| Duplicate files (skipped) | 29 |
| Fully redundant files | 31 |
| New `reading` rows | 233,855 |
| Overlapping rows replaced | 75,117 |
| Unique samples `(serial, ts)` | 113,177 |
| Compensated rows | 0 |
| `import_file` audit rows | 118 (45 `skipped_compensated`) |

The 13 anomalies from the Phase 2 report are all recorded: 12 `Stop_time < Start_time`
files (one of which is also empty) and 1 malformed XML file. The pure location-mismatch
warning is counted among the 12 loader warning files but is reported separately by the
Phase 2 report.

## 10. Ingest gateway

### Spool

The spool is a named volume mounted at `SPOOL_DIR` in both `ingest-api` and
`ingest-worker`:

| Directory | Contents |
|---|---|
| `incoming/` | Uploads being streamed; removed on failure |
| `queued/` | Complete files named `<sha256>.xle` or `<sha256>.json`, waiting for the worker |
| `processed/` | Successfully loaded files, retained for `SPOOL_PROCESSED_RETENTION_DAYS` (30) |
| `failed/` | Terminal failures, retained for `SPOOL_FAILED_RETENTION_DAYS` (90) |

Files are content-addressed by SHA-256, so a retry or duplicate cannot overwrite another
file's bytes. The worker reconciles spool and queue on startup: queued files without a job
are enqueued, and jobs without a queued file are completed or failed.

### Queue

`ingest.job` is the durable queue. Key behavior:

- The upload API inserts a job with `status = 'queued'`.
- The worker claims one job at a time with
  `SELECT ... FOR UPDATE SKIP LOCKED`, setting `status = 'processing'`, `locked_at`, and
  incrementing `attempt_count`.
- On success it records `import_status`, `file_id`, and `finished_at`.
- On a transient failure it requeues with exponential backoff until
  `WORKER_MAX_ATTEMPTS` (default 3), then marks the job `failed`.
- A lock older than `WORKER_LOCK_TIMEOUT_SECONDS` (default 600) is requeued on worker start.
- The worker writes `ingest.worker_heartbeat` on every poll; `/health` reports `degraded`
  and Compose marks the worker unhealthy when the heartbeat is stale.

### API endpoints

The ingest API is reachable at `https://<INGEST_HOSTNAME>:8443/ingest`:

| Method | Path | Purpose |
|---|---|---|
| POST | `/v1/uploads` | Multipart `file` plus `source_type`; returns the job |
| HEAD | `/v1/files/{sha256}` | 204 if the hash is known in any source, 404 otherwise |
| GET | `/v1/uploads/{job_id}` | Job status |
| GET | `/v1/uploads` | List jobs, optional `status` filter |
| POST | `/v1/uploads/{job_id}/retry` | Requeue a failed job |
| GET | `/health` | Database, spool, and worker heartbeat |

All endpoints except `/health` require a bearer token.

`POST /v1/uploads` accepts `.xle` only with `source_type=instrument_continuous`, and
`.json` only with `instrument_discrete`, `direct_observation`, `automated_sampler`, or
`lab_order`. Invalid types, mismatched pairings, incomplete `.xle`, or non-UTF-8/invalid
JSON return HTTP 400; oversized files return 413. Job responses include `source_type`.
The worker dispatches by that field, and `HEAD` uses `ingest.file_known()` across
`ingest.job`, `observation.source_file`, and `transducer.import_file`. The Phase 10
migration clears legacy `ingest.job.file_id` values before repointing that FK to
`observation.source_file`; it deliberately does not copy `transducer.import_file` rows
into `observation.source_file`, because those placeholders would make the required
logger re-ingest look like a duplicate while leaving `observation.result` empty.

## 11. Manual upload workflow (v1)

On the Windows host:

```powershell
$env:INGEST_API_TOKEN = "<token from INGEST_API_TOKENS>"
$env:INGEST_API_URL = "https://transducer.internal:8443/ingest"

.\scripts\upload_xle.ps1 -Source "C:\path\to\OneDrive_1_11-9-2026"
```

The wrapper:

- Acquires a machine-wide mutex so uploads cannot overlap.
- Appends timestamped output to `logs/upload-yyyyMMdd.log`.
- Delegates scanning, settle/completeness checks, hashing, `HEAD`, upload, retries, and
  optional waiting to `transducer-ingest upload`.

Useful options:

```powershell
# Enqueue only, do not wait for the worker
.\scripts\upload_xle.ps1 -Source "C:\path\to\export" -NoWait

# Use a private CA bundle for the internal certificate
.\scripts\upload_xle.ps1 -Source "C:\path\to\export" -Ca "C:\certs\rootCA.pem"

# Override the API and token for one run
.\scripts\upload_xle.ps1 -Source "C:\path\to\export" `
    -Api "https://transducer.internal:8443/ingest" -Token "<token>"
```

By default the uploader waits for each job and reports the final `import_status`. Files
newer than `INGEST_SETTLE_SECONDS` (120) or missing `</Body_xle>` are skipped. Transient
HTTP 429/5xx and transport errors are retried with backoff; a 401 aborts immediately.

File uploads are manual in v1 (no Task Scheduler upload job). Demand-driven datasource pulls run automatically when the `demand-scheduler` compose service is enabled (hourly by default); see section 2.2.

## 12. Failure handling

| Failure | Behavior |
|---|---|
| Database unavailable | Health reports unavailable; worker retries; uploads may still spool |
| Upload interrupted | Partial file removed from `incoming/`; retry the upload |
| File locked by OneDrive | Uploader reports the error; retry next run |
| Partial file | Skipped by the uploader or rejected by the API; retry next run |
| Malformed XML | Worker records `observation.source_file.status = 'error'`; job finishes |
| Duplicate series definition | Reuse existing series |
| Worker crashes mid-job | Stale lock requeued after the timeout; spool reconciled on restart |
| Disk full on VM | Health reports the spool unavailable; ingest fails cleanly; alert |
| Token rejected | Uploader exits non-zero with a 401 message; fix or rotate the token |

## 13. Backfill procedure

1. Start the stack and run `db/tests/run_phase1.sh`, which runs `verify_phase1.sh` and
   `db/tests/verify_observations.sh`. The latter checks partitioning, typed values,
   provenance triggers, `v_result`, role boundaries, and hash coverage. These checks are
   implemented locally but still need a VM run.
2. Run `python -m transducer_ingest.report --source <folder> --check` locally to confirm
   the parser totals.
3. Upload the full export with `upload_xle.ps1` (wait for jobs).
4. Verify source-file counts by status, `observation.result`/`v_result` counts, legacy
   `import_file`/`reading` counts, and `ingest.job` outcomes.
5. Re-run the uploader; confirm zero new uploads and zero new rows.
6. Review the 13 anomalous files and the 2 location mismatches.

## 14. CLI contract

The database-free report:

```
python -m transducer_ingest.report --source <folder> [--json] [--check] [--all]
```

The database loader (development/direct use), also reachable through the installed
`transducer-ingest` entry point:

```
python -m transducer_ingest.cli ingest --source <folder> [--dry-run] [--since <date>] [--json] [--all]
python -m transducer_ingest.cli report --source <folder> [--json] [--check] [--all]
```

The manual HTTPS uploader:

```
python -m transducer_ingest.cli upload --source <folder> --api <url> \
    [--source-type instrument_continuous|instrument_discrete|direct_observation|automated_sampler|lab_order] \
    [--token <token>] [--ca <bundle>] [--settle-seconds N] \
    [--wait|--no-wait] [--timeout S] [--wait-timeout S] [--retries N] \
    [--client-name NAME] [--json] [--all]
```

`--source` scans `.xle` and `.json`; `.xle` uses `instrument_continuous`, and JSON files
use the chosen `--source-type`. `--dry-run` rolls back at the end; `--since` filters on
header download time; `--json` emits the summary as JSON; `--all` lists every per-file
result. The `report` subcommand delegates
to the database-free Phase 2 report, and the loader/`psycopg` imports are lazy, so the
report still runs without a database driver installed.

The direct loader reads `POSTGRES_HOST`, `POSTGRES_PORT`, `POSTGRES_DB`, `INGEST_USER`,
`INGEST_PASSWORD`, `SITE_TIMEZONE`, and `INGEST_SETTLE_SECONDS`. The uploader reads
`INGEST_API_URL`, `INGEST_API_TOKEN`, `INGEST_CA_CERT` (optional), and
`INGEST_SETTLE_SECONDS`. The services read
`UPLOAD_*`, `INGEST_*`, `READ_*`, token lists, and the worker/spool limits documented in
`.env.example`. Passwords are never accepted as command-line arguments in scheduled runs.

## 15. Observation JSON contracts

JSON files are UTF-8 objects. `source_type` may be declared in the file, but if present it
must match the multipart/CLI `source_type`. Timestamps may include an offset or use
`SITE_TIMEZONE`; ambiguous or nonexistent local times are rejected. All results in a
field/sampler/discrete file must share one observation time, so use one file per visit.

Shared result fields: `parameter`, `unit`, `value_kind` (`numeric` default, `text`,
`categorical`, `nondetect`), `value`, `value_text`, `detection_flag`, `reporting_limit`,
`observation_key`, `source_record_key`, `method_code`, `fraction_type`, `quality_flag`,
`replicate_no` (default `1`), and `extra`. A `numeric` result uses `value`; `text` and
`categorical` use `value_text`; `nondetect` requires a detection flag and reporting
limit.

### 15.1 Field, discrete, and sampler files

`source_type` is `direct_observation`, `instrument_discrete`, or `automated_sampler`.

| Field | Requirement |
|---|---|
| `location` | Required; `timezone`, `latitude`, `longitude`, and `received_at` optional |
| `event_at` or `results[].observed_at` | At least one required; all supplied times must be equal |
| `observer` | Required for `direct_observation` |
| `serial_number` | Required for `instrument_discrete` and `automated_sampler`; optional for `direct_observation` |
| `program_code`, `bottle_no` | Optional sampler metadata |
| `method_code`, `notes` | Optional source-level metadata; result fields override source-level values |
| `results` | Non-empty list of result objects |

Defaults are `source_key = "<source_type>:<sha256>"`,
`observation_key = "<source_type>:<source_key>:<parameter>:<unit>:<index>"`, and
`source_record_key = "<sha256>:field:<index>"`.

### 15.2 Lab files

`source_type` is `lab_order`.

| Field | Requirement |
|---|---|
| `location` | Required; `timezone`, coordinates, `matrix`, and `depth_m` optional |
| `collected_at`, `sample_reference` | Required |
| `lab_order` | Object with required `order_number`; `laboratory`, `ordered_at`, `received_at` optional |
| `analyzed_at`, `reported_at`, `notes`, `method_code`, `fraction_type`, `quality_flag` | Optional |
| `collection_source` | Required object describing who/what collected the sample |
| `results` | Non-empty list; `observed_at`, if supplied, must equal `collected_at` |

`collection_source.source_type` must be `direct_observation` or `automated_sampler`. A
direct collection requires `observer`; a sampler collection requires `serial_number`.
Optional fields are `source_key`, `location` (must match the sample location if given),
`event_at` (must equal `collected_at` if given), `notes`, `method_code`, `program_code`,
and `bottle_no`. Defaults are `source_key = "lab:<order_number>:<sample_reference>"`,
`observation_key = "lab:<order_number>:<sample_reference>:<parameter>:<unit>:<index>"`, and
`source_record_key = "<sha256>:lab:<index>"`. If a lab result declares
`reporting_limit` without `value_kind`, `value_kind` is inferred as `nondetect`;
nondetect results default to `detection_flag = "not_detected"`, and lab results default to
`method_code = "lab_default"`.

The read-side query surface for these results is documented in
[`../api/README.md`](../api/README.md) under `GET /results/points`.

## Datasource template/instance model (ticket 021 foundation)

`ingest.datasource_config` rows now have `kind` (`template` or `instance`, default `instance`),
optional `template_id` (instance -> template), and JSONB `instance_bindings` / `instance_overrides`.

- **Template** (`kind=template`): reusable endpoint/transform definition. It carries connector/request/
  response/capabilities/transform/mappings/provenance defaults and `endpoint.credential_schema`.
  Templates can be validated without runtime secret refs, but are not runnable.
- **Instance** (`kind=instance`): runnable datasource config. It may reference a template and provides
  instance identity/tags plus `instance_bindings` (secret refs / credential refs applied to endpoint auth)
  and scoped `instance_overrides` (merged over template endpoint/transform/metadata). Effective runtime
  config resolution is `template + overrides + instance config + bindings`.
- Existing configs migrate/backfill as instances with `template_id=null` and unchanged behavior.

DB migration: `db/migrations/0008_datasource_template_instance.sql` (fresh init: `db/init/08_datasource_config.sql`).
Admin API template/instance CRUD/filtering/validation semantics are implemented in ticket 022; scheduler/runner execution now resolves runnable instances only (templates are non-runnable) in ticket 023; dashboard UI follows in ticket 024.

Runtime enforcement (ticket 023): demand planner/scheduler ignore `kind=template` configs and execute only enabled resolved instances. Instance execution resolves template + overrides + bindings before connector/transform/load; templates fail with a clear non-runnable error. A template's `enabled` flag controls reuse: disabling a template prevents dependent instances from resolving (explicit redacted config error), while the template definition can still be validated/edited by an admin. Instances without `template_id` (including migrated configs) execute exactly as before.

Template validation (ticket 025): templates with non-`none` auth must declare `endpoint.credential_schema.required_fields`, and templates that opt in via `metadata.require_instance_form=true` (or built-in `tpl-*` templates) must declare a machine-readable `metadata.instance_form` covering required identity fields and every required credential binding; required declared instance fields are enforced on instance resolution/save with clear redacted errors. Update frequency remains Dataset Demand-owned (`ingest.dataset_demand`), not an instance field.

Dashboard Instances workflow (tickets 026/027/028/037/038): the owner-only API Endpoints Instances view is a tabular list of configured instance rows plus a searchable template selector and an **Add instance** button. Selecting a template and clicking Add opens a `pn.Modal` form built from `metadata.instance_form`; saving creates the row. Clicking an instance name opens the same modal prefilled for editing. Rows show name (clickable), template, healthy/failed/not-checked connection status, last connection attempt, missing required credential bindings (field names only), and a `Refs` column showing the number of current datasets in dashboard state that select the instance config id as a source (stale/unknown source ids do not count). The modal asks only for a unique name, scoped overrides, and direct credential values, and provides a **Test connection** action; on save each credential is created/rotated write-only through `AdminClient` and only `cred:` refs are stored with `template_id`/overrides/identity fields. IDs are generated from the name and instances are always enabled. See [dashboard.md](dashboard.md#adding-and-editing-instances-instances-section).
