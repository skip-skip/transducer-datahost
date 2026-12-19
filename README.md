# Transducer Data Warehouse

Centralized PostgreSQL store for uncompensated time-series transducer exports, with a
TLS-protected upload gateway, a read-only API, and a dashboard for internal analysts.

> **Status: Phase 4 (VM deployment) pending verification.**
> The schema, roles, views, grants, `.xle` parser/report, PostgreSQL loader, ingest
> gateway (upload API + queue worker), read API, dashboard, and Phase 7 operations
> scripts are implemented. Unit tests pass and the Compose topology is defined. What
> remains is bringing the stack up on the Linux VM, generating the TLS certificate,
> running the acceptance checks, and exercising the backup/alert/certificate runbook.
> See [docs/roadmap.md](docs/roadmap.md).

> **Roadmap note:** Phase 10 adds a unified `observation` results schema — typed
> values, generic provenance, and lab/sampler collection lineage — plus JSON field
> and lab loaders and a `GET /api/results/points` endpoint. It is **implemented
> locally (uncommitted)**. Still pending: verification on the VM, production
> re-ingest and legacy-table cutover, and wiring dashboard charts to the new
> endpoint (they still call `/points`). Logger loads temporarily dual-write the
> legacy `transducer` tables, so the existing v4 dashboard and grouped logger
> points API over `transducer.reading` remain in force meanwhile. See
> [Phase 10](docs/roadmap.md#phase-10--unified-results-schema).

## Why this exists

Transducer exports currently arrive as individual Solinst `.xle` XML files (one file per
logger download). Each download contains the logger's full memory, so successive files
overlap heavily and are frequently duplicated (`- Copy`, `(2)`, `_jh`, `REFERENCE BARO_`).
This project provides a single, deduplicated, queryable store on the internal network.

## Scope (v1)

In scope:

- Accept **uncompensated** `.xle` exports and typed observation `.json` files (field,
  discrete, automated-sampler, and lab results) uploaded manually from Windows.
- Parse, validate, deduplicate, and load on the same VM as PostgreSQL.
- Preserve native sample intervals (4-hour long-term monitoring, 2 Hz aquifer tests).
- Record per-file provenance and validation status.
- Serve read-only data to internal consumers through a bearer-token HTTP API.
- Return timestamps as local time or UTC on request.
- Provide a dashboard of shared scenes, each a gridded collection of time-series figures,
  that uses the read API keys.

Out of scope for v1:

- Compensated data (excluded from ingestion, but the schema is designed to accept it later).
- Barometric compensation calculations.
- Dashboard write access to data or dashboard state in PostgreSQL.
- Public internet exposure or SSO.
- Automated/scheduled uploads (uploads are manual in v1).
- Direct analyst SQL access to PostgreSQL.

## Architecture at a glance

Only Caddy publishes a port. PostgreSQL, the ingest API, the worker, the read API, and the
dashboard stay on an internal Compose network with no route to the host or the internet.
Caddy joins a second, non-internal `edge` network (no other service does) because Docker
will not publish host ports for a container attached only to internal networks.

```
 OneDrive export folder (Windows): .xle and observation .json
            |
            |  transducer-ingest upload (HTTPS + bearer token)
            v
 +------------------------------+
 | Caddy :8443 (TLS)            |
 |  /ingest/* /api/* /dashboard |
 +----+------------------+-----+
      |                  |
      v                  v
 +----------+     +-------------+     +--------------------------+
 | ingest   |     | read API    |<----| dashboard (no DB role)   |
 | API      |     | (read role) |     | read token + JSON state  |
 +----+-----+     +------+------+     +--------------------------+
      |  enqueue         | read
      v                  v
 +--------------------------------------------+
 | PostgreSQL 16 (internal only)              |
 | observation + transducer (legacy) + ingest |
 +--------------------------------------------+
      ^
      | claim / load (single worker)
 +----+-------------------+
 | ingest worker          |
 | parse / validate / load|
 +------------------------+
```

The parser and loader run on the VM, next to the database. The Windows workstation only
needs HTTPS and an upload token; it never receives a database credential. The browser
dashboard signs in with a read API token and never receives a database credential either.

## Repository map

| Path | Purpose | Status |
|---|---|---|
| `docs/` | Architecture, data model, ingestion, dashboard, network/security, decisions, roadmap | Written |
| `db/init/` | Ordered SQL that creates roles, schemas, views, grants, and the ingest queue on first start, including `06_observations.sql` | Implemented (locally) |
| `db/migrations/` | Versioned SQL applied to existing databases by the migrate runner, including `0002_observations.sql` | Implemented (locally) |
| `db/tests/` | Phase 1 and observation acceptance checks (`verify_phase1.sh`, `verify_observations.sh`) | Implemented (locally) |
| `ingest/` | `.xle` parser/loader plus observation typed-result loaders, upload API, queue worker, uploader CLI, and migration runner | Implemented |
| `api/` | Read-only FastAPI service, including `GET /api/results/points` and optional server-rendered PNG or Bokeh charts | Implemented |
| `dashboard/` | Dashboard service: read-token auth, JSON scene state, Panel figures showing API-rendered PNG or Bokeh charts with v4 mappings and a per-figure renderer target | Implemented (browser verification pending) |
| `caddy/` | TLS reverse proxy configuration and image | Implemented |
| `certs/` | Local TLS certificate instructions (certificates not committed) | Instructions |
| `scripts/` | Manual upload, migration, backup, restore, and healthcheck helpers | Implemented |
| `deploy/systemd/` | Backup and healthcheck timers plus the ops environment template | Implemented |
| `docker-compose.yml` | Full stack: db, migrate, ingest-api, ingest-worker, demand-scheduler, datasource-admin, read-api, dashboard, caddy | Implemented |
| `.env.example` | Environment template | Template |

## Quick start (on the Linux VM)

```bash
cp .env.example .env
# Fill in role passwords, INGEST_API_TOKENS, READ_API_TOKENS, and
# DASHBOARD_SECRET_KEY.

# Put a certificate for INGEST_HOSTNAME in certs/ (see certs/README.md).

docker compose up -d --build
db/tests/run_phase1.sh
```

`db/tests/run_phase1.sh` runs both `verify_phase1.sh` and
`db/tests/verify_observations.sh`. The latter checks the observation schema,
typed values, provenance triggers, curated view, and role boundaries.

Then, from the Windows upload host:

```powershell
$env:INGEST_API_TOKEN = "<token from INGEST_API_TOKENS>"
.\scripts\upload_xle.ps1 -Source "C:\path\to\OneDrive_1_11-9-2026"
```

And from a browser on the internal network:

```
https://<INGEST_HOSTNAME>:8443/dashboard/
```

Sign in with any `READ_API_TOKENS` value.

See [docs/ingestion.md](docs/ingestion.md) for the full upload flow,
[docs/dashboard.md](docs/dashboard.md) for the dashboard, and
[docs/network-security.md](docs/network-security.md) for the security model.

## Source data

The current export is at:

```
OneDrive_1_11-9-2026/
```

It is intentionally **not** committed (see `.gitignore`). It contains 147 `.xle` files:
101 uncompensated and 46 compensated. Compensated files are identified by the
`<CompensationInfo>`/`<Compensation_info>` metadata block in the file body; filenames are
only a consistency check. The sibling `.zip` is the same content zipped and is also
ignored. The uploader also accepts observation `.json` files (field, discrete,
automated-sampler, and lab results); their JSON contracts are in
[docs/ingestion.md](docs/ingestion.md).

## Configuration

Copy `.env.example` to `.env`. The main groups are:

- **PostgreSQL:** `POSTGRES_DB`, `POSTGRES_USER`/`POSTGRES_PASSWORD` (admin, provisioning
  only), and the three application roles:
  - `UPLOAD_USER`/`UPLOAD_PASSWORD` — upload API; `ingest.job` only.
  - `INGEST_USER`/`INGEST_PASSWORD` — worker/loader; domain tables plus the queue.
  - `READ_USER`/`READ_PASSWORD` — read API; read-only.
- **TLS:** `INGEST_HOSTNAME` (must match the certificate) and `CADDY_HTTPS_PORT`.
- **Tokens:** `INGEST_API_TOKENS` and `READ_API_TOKENS` as comma-separated
  `label:token` pairs. The upload host also sets `INGEST_API_TOKEN` and
  `INGEST_API_URL`. The dashboard uses the same read tokens for login.
- **Dashboard:** `DASHBOARD_SECRET_KEY` signs the session cookie. Scenes are shared
  between all read tokens. The dashboard has no database credentials.
- **Limits:** `MAX_UPLOAD_BYTES`, `READ_MAX_ROWS`, `READ_MAX_WINDOW_DAYS`,
  `DASHBOARD_MAX_RANGE_DAYS`, `DASHBOARD_MAX_POINTS`, worker retry/heartbeat
  settings, and spool retention.

The database passwords are only read on first initialization. Changing them in `.env`
later does not rotate them; use `ALTER ROLE ... PASSWORD` or rerun the `migrate` service
with new values.

Run the Phase 1 checks inside the Compose project:

```bash
docker compose up -d db
db/tests/run_phase1.sh
```

## Documentation

- [Architecture summary](docs/architecture.md)
- [Data model](docs/data-model.md)
- [Ingestion design](docs/ingestion.md)
- [Dashboard](docs/dashboard.md)
- [Operations runbook](docs/operations.md)
- [Network and security](docs/network-security.md)
- [Architecture decisions](docs/decisions.md)
- [Roadmap and acceptance criteria](docs/roadmap.md)
