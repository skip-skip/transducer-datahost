# Architecture Summary

## 1. Purpose

Provide a single, deduplicated, network-accessible database for uncompensated transducer
logger exports, and a read-only interface for internal dashboards and analysts.

The source of truth remains the OneDrive export folder. The database is a derived,
queryable copy with provenance back to the originating `.xle` file.

**Current status:** the legacy schema, parser, loader, VM-hosted ingest gateway, read API,
and dashboard service are implemented. The Phase 10 `observation` schema, typed JSON
loaders, queue integration, and `/results/points` endpoint are implemented locally
(uncommitted). Unit tests pass locally; Docker/Compose verification, VM SQL application,
production backfill, and legacy cutover remain. See [docs/roadmap.md](roadmap.md).

## 2. Scope

### In scope (v1)

- Accept all uncompensated `.xle` files and typed observation `.json` files from the
  export folder via manual HTTPS upload.
- Parse, validate, deduplicate, and load on the VM next to PostgreSQL.
- Preserve native timestamps and sample intervals.
- Deduplicate repeated files and overlapping logger downloads.
- Track every imported file and its validation status.
- Expose data through a bearer-token read-only API.
- Support local-time and UTC representations of timestamps.
- Provide a dashboard of shared scenes, each a gridded collection of time-series figures,
  backed by the read API.

### Out of scope (v1)

- Compensated exports and barometric compensation math.
- Write access for dashboards.
- Public internet exposure, SSO, or per-user authorization.
- Real-time streaming; ingestion is batch and manually triggered.
- Direct SQL access for analysts.
- Scheduled/automated uploads.
- Dashboard state in PostgreSQL, personal or private scenes, or non-time-series figures.

## 4. External datasource credentials (ticket 012)

External API datasource connectors (MACE/SolSat etc.) use config-declared secret references
(`env:`, `file:`, `docker_secret:`, and `cred:`). `cred:` references resolve through an
encrypted DB-backed store (`ingest.datasource_credential`) using a host-anchored 32-byte
master key mounted as a Docker secret (`/run/secrets/datasource_master_key`,
`DATASOURCE_MASTER_KEY_FILE`). Plaintext secret values are decrypted in memory only for
connector execution and are never logged or returned by APIs.

## 5. Datasource config admin API (ticket 010)

Datasource config/credential management is a separate admin control plane (not the read API).
It stores datasource endpoint/transform configs and run/status state in `ingest.datasource_*`
tables, validates configs, and runs side-effect-free connection tests. Admin endpoints require
separate admin tokens (`ADMIN_API_TOKENS`) and never accept read/upload tokens. Credential
write endpoints accept secret payloads for store/rotate flows only; list/get/status/test
responses return metadata/redacted summaries and never plaintext secret values.

## 6. Planned: demand-controlled cache and dataset-driven API pulls (tickets 015-019)

**Status:** planned (documentation/tickets only; no implementation yet).

The current datasource runtime is manual/pull-first (`source load` / admin test-connection) and
loads canonical records into durable `observation.*`. The planned model makes the main project
database a demand-controlled intermediate cache:

- **Datasets are the demand source.** A Dataset declares which datasource endpoint/capability is
  targeted, refresh frequency (1-hour increments), value aggregation method, and aggregation
  window size. Datasets may also declare downstream query filters over the canonical DB schema.
- **Scheduler plans pulls from Dataset demand.** Only data referenced by active Dataset demand is
  refreshed. If no Dataset references a series/window, it is not scheduled for cron/API pulls.
- **Main DB/cache is intermediate.** Materialized API data is stored for query performance but is
  demand-owned: unreferenced data becomes stale, stops refreshing, and is retired when space/age
  policy requires reclamation.
- **Dataset filtering is downstream.** API pull/materialization is driven by Dataset demand
  declarations; Dataset filter operations are applied after materialization against canonical DB
  schema (query-time), not by changing source-of-truth API semantics.

### Planned control-plane / cache split

| Plane | Purpose | Durability |
|---|---|---|
| Control plane (`ingest`/catalog tables) | Datasource catalog/config, encrypted credentials, dataset definitions, demand plans, scheduler/run state, audit | Durable |
| Canonical cache/materialization (`cache` or designated observation-cache tier) | Windowed/aggregated data materialized for active dataset demand | Ephemeral by policy (rebuildable where API allows) |
| Raw payload/archive (object/file + metadata) | Optional replay/audit for non-replayable or side-effecting sources | Durable per retention policy |

### Safety constraints

- No plaintext secrets in datasource configs or dataset defs; credential payloads remain in the
  encrypted store (`ingest.datasource_credential`) and are referenced by `cred:` IDs.
- Side-effecting API operations (e.g. queue-consuming reads) remain opt-in and must not be used by
  automatic demand refresh unless explicitly configured.
- Non-replayable sources must be marked as such; eviction/GC must not discard the only copy of
  data that cannot be re-pulled unless an explicit retention/archive policy allows it.
- Scheduler and loader runs record audit/status in DB (`datasource_run`/planned demand-run tables);
  no secrets in logs or run summaries.

## 3. System context

```
+-----------------------------+
| OneDrive export folder      |
| (Windows host, .xle files)  |
+--------------+--------------+
               |
               | HTTPS + bearer token
               | (manual uploader CLI)
               v
+-----------------------------+          +-----------------------------+
| Caddy TLS front door        |          | PostgreSQL 16               |
| Linux VM, :8443             |          | Linux VM, Docker            |
| /ingest/* -> ingest API     |          | schemas: transducer, ingest |
| /api/*    -> read API       |          | no published port           |
| /dashboard/* -> dashboard   |          +--------------+--------------+
+------+----------------------+                         ^
       |                                                |
       | internal Compose network                       |
       v                                                |
+-----------------------------+   enqueue / claim / load |
| ingest API + single worker  |-------------------------+
| upload role (queue only)    |    ingest role (domain + queue)
| worker role (domain+queue)  |
+-----------------------------+

+-----------------------------+          +-----------------------------+
| read API (read role)        |--------->| Dashboard service           |
| Linux VM, internal network  |  HTTP    | JSON state volume           |
+-----------------------------+          | read token only, no DB role |
                                         +--------------+--------------+
                                                        | HTTPS /dashboard/*
                                                        v
                                         +-----------------------------+
                                         | Browser / analysts          |
                                         +-----------------------------+
```

All inbound traffic enters through Caddy on port 8443. PostgreSQL and both application
containers are on an internal Compose network with no published ports and no route to the
host or the internet. Caddy joins that network and a separate non-internal `edge` network,
used by no other service, because Docker does not publish host ports for a container
attached only to internal networks.

## 4. Components

| Component | Responsibility | Runtime |
|---|---|---|
| Source export | Authoritative `.xle` and observation `.json` files delivered via OneDrive | Windows host |
| Uploader CLI | Scan, settle-check, hash, `HEAD`, and `POST` files with `source_type`; poll jobs | Windows host |
| Caddy | Terminate TLS and route `/ingest/*` and `/api/*` | Linux VM, Docker |
| Ingest API | Authenticate uploads, stream to spool, enqueue `ingest.job` | Linux VM, Docker |
| Ingest worker | Claim jobs, parse/validate/load, update job and spool | Linux VM, Docker |
| Migrate | Create/update roles and apply `db/migrations` | Linux VM, Docker (one-shot) |
| PostgreSQL | Durable store, deduplication keys, queue, audit trail | Linux VM, Docker |
| Read API | Read-only REST access with local/UTC handling and curated observation results | Linux VM, Docker |
| Dashboard | Panel scene workspace over the read API; shared JSON state | Linux VM, Docker |
| Consumers | Analysts using the read API or the dashboard | Internal network |

## 5. Data flow

1. A new `.xle` export or observation `.json` file lands in the OneDrive folder.
2. An operator runs the uploader, which scans for eligible files past the settle window
   and not already known by SHA-256.
3. The uploader sends `POST /ingest/v1/uploads` with a bearer token and `source_type`.
   The ingest API streams the body into a spool volume, enforces the size limit and
   extension/type pairing, validates JSON or the `</Body_xle>` marker for `.xle`, and
   inserts an `ingest.job` with `source_type`.
4. The single worker claims a queued job with `SELECT ... FOR UPDATE SKIP LOCKED` and
   dispatches by source type to the `.xle`, field/sampler JSON, or lab JSON loader.
5. Loaders create `observation.source_file` plus typed `source_event` provenance and
   results; `.xle` files also create instrument/channel metadata.
6. Validation classifies files as imported, warning, empty, error, duplicate, or
   skipped_compensated (compensated `.xle` files are audited but contribute no results).
7. New results are revisioned by `observation_key`/`replicate_no`; a newer source record
   retires the current row and inserts a new one instead of overwriting it.
8. The job records the final status and `file_id`; the spool file moves to
   `processed/` or `failed/`.
9. Consumers read legacy endpoints or `/results/points` over `v_result` with their own
   bearer token. The dashboard asks the read API for finished charts via
   `POST /charts/render.png` (matplotlib PNG) or `POST /charts/render.bokeh` (a
   Bokeh document JSON item), using template metadata from `GET /charts/templates`;
   both render legacy `/points` buckets with the optional `geofig-engine` extra
   inside the API process. Older clients keep using `/charts/timeseries.png`.

## 6. Deployment topology

### Linux VM

- Docker Engine + Compose.
- `db`: PostgreSQL 16 with a named volume. `db/init` creates the legacy and observation
  schemas, roles, views, grants, and `ingest` queue on first start. Authentication is
  SCRAM-only. No published port.
- `migrate`: one-shot runner that creates/updates application roles and applies
  `db/migrations`. It runs on every `up` and is idempotent.
- `ingest-api`: FastAPI upload endpoint using `transducer_upload`; reads and writes only
  `ingest.job` and `ingest.worker_heartbeat`.
- `ingest-worker`: single-writer queue worker using `transducer_ingest`; reuses
  `parse_xle`, `validate`, `load`, and dispatches to the observation JSON loaders.
- `read-api`: FastAPI read-only service using `transducer_read`, including
  `/results/points` over `observation.v_result` and optional server-side rendering
  through `/charts/render.png`, `/charts/render.bokeh`, and the legacy
  `/charts/timeseries.png` with `geofig-engine`.
- `dashboard`: FastAPI + HoloViz Panel service with no database role and no client chart
  code. It displays PNG bytes or rehydrated Bokeh documents returned by `read-api`,
  forwards the browser's read token, and persists shared scenes and per-user UI state in
  `state.json` on the `dashboard_state` volume.
- `caddy`: TLS terminator and path router for `/ingest/*`, `/api/*`, and `/dashboard/*`.
  The only service with a published port, and the only member of the non-internal `edge`
  network.
- Named volumes: `pgdata`, `spool`, `dashboard_state`, `caddy_data`, `caddy_config`.
- Internal Compose network `backend` with `internal: true`, plus the non-internal `edge`
  network for Caddy's published port.
- Nightly `pg_dump` to a network share (planned).

### Windows host

- OneDrive syncs the export folder.
- The operator runs `scripts/upload_xle.ps1` manually.
- The host holds only the ingest API URL and bearer token, never a database password.

### Why ingestion moved onto the VM

Running the parser and loader on the VM keeps large reads, parsing, and bulk `COPY` on the
same host as PostgreSQL. The Windows host only streams files over HTTPS. This also means
the database is never published to the LAN and analysts never connect to PostgreSQL
directly.

## 7. Technology choices

| Concern | Choice | Rationale |
|---|---|---|
| Database | PostgreSQL 16 | Free, robust, strong concurrency, easy network access, good time-series support without extensions |
| Packaging | Docker Compose | Reproducible deployment on the VM |
| Ingest API | FastAPI + Uvicorn | Typed endpoints, multipart uploads, easy auth dependency |
| Queue | `ingest.job` table | Durable, transactional, no extra broker; `SKIP LOCKED` gives safe claiming |
| Worker | Single Python process | Preserves the proven single-writer loader; simple failure recovery |
| TLS | Caddy | Automatic HTTPS plumbing, simple reverse proxy, only published port |
| Uploader | Python + `httpx` | Reuses hashing/scanning code; HTTPS and retries |
| XML parsing | `defusedxml` / `lxml` | Safe parsing of external files |
| DB driver | `psycopg` 3 | Fast bulk `COPY`, modern API |
| Read API | FastAPI | Typed endpoints, OpenAPI docs, easy read-only surface |
| Dashboard | FastAPI + Panel | Python-only gridded UI mounted in FastAPI; no client chart code or Node build step |
| Dashboard state | JSON file on a volume | No new tables or roles; atomic writes and a file lock |
| Time zone handling | Postgres `AT TIME ZONE` | Correct local/UTC conversion at query time |
| Migrations | Small SQL runner | Versioned, checksummed, no heavy dependency |

No TimescaleDB extension is required at the current data volume (~113k unique samples,
233,855 reading rows). A BRIN index on `ts` is sufficient. TimescaleDB can be added later
without schema changes.

## 8. Source data profile

| Attribute | Observation |
|---|---|
| File count | 147 `.xle` files: 101 uncompensated, 46 compensated |
| Format | XML (`<Body_xle>`), no namespace, UTF-8 (current export; cp1252 fallback) |
| Generations | `DataGrabber V3.001` (compact XML) and `Version 4.7.0` (indented, extra fields) |
| Channels | `LEVEL`, `TEMPERATURE`, optional `CONDUCTIVITY`; barometers report level in kPa |
| Long-term interval | 4 hours |
| Aquifer-test (`_AT_`) interval | 2 Hz (`ms` = 0 / 500) |
| Uncompensated rows | 173,508 |
| Unique samples `(serial, ts)` | 113,177 |
| Series readings `(serial, channel, timestamp, ms)` | 233,855 |
| Fully redundant files | 31 (ordered by `download_time`, then filename) |
| Anomalous files | 13 files with header/data anomalies (12 `Stop_time < Start_time`, one of which also has zero logs; 1 malformed XML file) |
| Location mismatches | 2 files (reported separately from anomalies) |
| Compensated marker | `<Compensation_info>` metadata block in the body (authoritative); filename `Compensated` is a consistency check only |

## 9. Design principles

1. **Idempotent ingestion.** Re-running the uploader or worker must not create duplicates.
2. **Provenance.** Every result points to a typed source event and its source file.
3. **Native resolution.** Never resample during ingest; aggregation belongs in views/queries.
4. **Narrow series model (legacy).** The `transducer` model keeps 2- and 3-channel loggers
   unambiguous; new data uses the generic `observation.result` fact table.
5. **Write/read separation.** Only the worker writes domain data; consumers use the read
   API with a read-only token.
6. **Compensated-ready, not compensated-enabled.** `data_kind` allows a future compensated
   series to coexist with raw data without key collisions.
7. **Least privilege by role.** Upload, worker, and read roles have disjoint grants.
8. **One front door.** Only Caddy is reachable; everything else stays on an internal
   network. Caddy's published port lives on a non-internal `edge` network that no other
   service joins.
9. **Dashboard state stays out of the domain schema.** The dashboard has no database
   credentials and stores its own layout JSON on a dedicated volume.

## 10. Non-goals

- No compensation calculations, barometric correction, or data editing.
- No public endpoints.
- No streaming or event-driven ingest.
- No direct SQL or published PostgreSQL port for analysts.
- No dashboard state in PostgreSQL and no write routes on the read API.

## 11. Assumptions and constraints

- The OneDrive export folder is the authoritative source.
- `.xle` files carry no timezone offset; legacy timestamps are logger local time.
  Observation JSON timestamps may carry offsets or use the site timezone.
- All sites share one timezone unless a per-location override is added.
- The VM is reachable only from the internal network.
- A Linux VM with Docker is available.
- Data volume is small enough for a single Postgres instance.
- TLS certificates are issued by an internal CA or mkcert and trusted by clients.

## 12. Known risks

| Risk | Mitigation |
|---|---|
| Partial OneDrive sync | Uploader only sends files whose content ends with `</Body_xle>` and honors a settle-time delay |
| File locked during upload | Uploader retries transport errors; skip and retry next run |
| Filename/header location mismatch | Store the header location and flag mismatches in `import_file` |
| Logger moved mid-file | Header location may mislabel older rows; flag location changes per serial for review |
| DST ambiguity in naive local time | Document the fall-back hour; conversion follows Postgres rules |
| Source format drift | Parser is tolerant of both known generations; validation surfaces unknown shapes |
| Worker dies mid-job | Stale locks are requeued after `WORKER_LOCK_TIMEOUT_SECONDS`; spool reconciliation handles orphans |
| Token leakage | Per-client ingest tokens, per-analyst read tokens, TLS-only, rotation documented |
| Certificate expiry | Internal CA/mkcert; monitor and rotate per `certs/README.md` |
