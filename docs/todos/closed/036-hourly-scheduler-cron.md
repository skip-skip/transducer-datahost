# 036 - Hourly scheduler cron trigger

- Status: closed
- Priority: medium
- Owner: unassigned
- Related: `docs/ingestion.md`, `docker-compose.yml`, `ingest/transducer_ingest/cli.py`, `docs/todos/closed/032-reduce-source-demands-before-scheduling.md`

## Goal

Run the demand scheduler automatically every hour in the background so due dataset-source demand buckets are planned/executed without manual CLI invocation.

## Scope

- Add a background scheduled process (cron/interval runner) that triggers `transducer-ingest scheduler --once` on an hourly cadence by default.
- Run it as a separate compose service (or equivalent background process) using the ingest image/runtime; do not couple scheduler ticks to the spool upload worker loop.
- Ensure it starts after DB migrations/service dependencies are ready and uses existing DB/secret config (no new secrets; no plaintext secrets in logs).
- Provide safe operational logging (tick start/end, planned/executed/skipped counts or JSON summary) and non-zero-exit handling/retry behavior appropriate for a long-running scheduler.
- Make cadence configurable (env/config) with default = hourly; keep manual `scheduler --once` CLI working.
- Document deployment/operations (how to enable/disable, view logs, dry-run/manual run).

## Non-goals

- No change to demand reduction/bucket semantics (tickets 032/035).
- No per-dataset schedule overrides beyond existing refresh interval semantics.
- No side-effecting capability enablement.
- No new UI controls.

## Design questions / assumptions

- "Hourly" means at least once per hour by default; exact minute alignment can be implementation-defined (cron-style scheduling preferred for predictable timing).
- Scheduler ticks are idempotent/safe to re-run because planning uses deterministic windows plus existing success/idempotency guards.
- The process should run with the least-privilege runtime DB role already used for scheduler/ingest access.

## Acceptance criteria

- [x] A background process triggers scheduler ticks automatically every hour by default.
- [x] Ticks execute `scheduler --once` (or equivalent internal call) and emit/log a redacted summary.
- [x] Process runs in compose/deployment background without manual intervention and restarts per service policy.
- [x] Manual `transducer-ingest scheduler --once [--dry-run] [--json]` remains supported.
- [x] Cadence is configurable; default is hourly.
- [x] Docs updated with ops/runbook notes.

## Files likely touched

- `docker-compose.yml`
- `ingest/Dockerfile` or scheduler entrypoint/script (if needed)
- `ingest/transducer_ingest/cli.py` (only if loop/flags needed)
- `docs/ingestion.md`
- `README.md` / deployment docs (as applicable)

## Implementation notes

- Added scheduler --loop / --interval-seconds (default SCHEDULER_INTERVAL_SECONDS, fallback 3600) in ingest/transducer_ingest/cli.py; loop runs un_demand_scheduler_once() per tick and emits JSONL operational events (start/tick/stop) with planned/executed/skipped counts and result summary. Tick errors are logged and the loop continues (next-interval retry); SIGTERM/SIGINT request a clean stop.
- Added demand-scheduler compose service (ingest image/runtime, estart: unless-stopped, depends on migrate completion, existing DB role/env + datasource master-key secret mount, backend network only, no spool coupling).
- Manual scheduler --once [--dry-run] [--json] [--limit] behavior preserved (including --once --json result JSON shape).
- Verification: python -m py_compile ingest/transducer_ingest/cli.py passed; python -m pytest tests/test_demand_scheduler.py tests/test_datasource_cli.py -q passed in ingest/ (11 passed). docker-compose.yml YAML parsed; Docker runtime/compose startup not validated in this environment.