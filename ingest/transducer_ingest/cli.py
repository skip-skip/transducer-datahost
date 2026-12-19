"""Command-line interface for loading .xle exports into PostgreSQL.

``ingest`` is the Phase 3 loader. ``report`` delegates to the database-free
Phase 2 report so a single entry point covers both workflows. The loader and
psycopg are imported lazily, so ``report`` still works without a database
driver.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import asdict
from pathlib import Path

# rich is optional for datasource config commands; imported lazily for ingest summary rendering.


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="transducer-ingest",
        description=("Parse Solinst .xle exports and load uncompensated readings into PostgreSQL."),
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    ingest = subparsers.add_parser(
        "ingest",
        help="Load .xle files into PostgreSQL",
    )
    ingest.add_argument(
        "--source",
        type=Path,
        required=True,
        help="Folder to scan recursively for .xle files",
    )
    ingest.add_argument(
        "--dry-run",
        action="store_true",
        help="Report what would be loaded, then roll back",
    )
    ingest.add_argument(
        "--since",
        help="Only files with header download time on or after this value",
    )
    ingest.add_argument(
        "--json",
        action="store_true",
        help="Emit the load summary as JSON",
    )
    ingest.add_argument(
        "--all",
        action="store_true",
        help="Show every file result",
    )

    report = subparsers.add_parser(
        "report",
        help="Parse .xle files and report validation results without a database",
    )
    report.add_argument(
        "--source",
        type=Path,
        required=True,
        help="Folder to scan recursively for .xle files",
    )
    report.add_argument("--json", action="store_true", help="Emit JSON")
    report.add_argument(
        "--check",
        action="store_true",
        help="Exit non-zero when totals differ from the expected export",
    )
    report.add_argument(
        "--all",
        action="store_true",
        help="Show every file and every redundant filename",
    )

    upload = subparsers.add_parser(
        "upload",
        help="Upload .xle or observation .json files to the VM-hosted ingest API (HTTPS)",
    )
    upload.add_argument(
        "--source",
        type=Path,
        required=True,
        help="Folder to scan recursively for .xle and .json files",
    )
    upload.add_argument(
        "--source-type",
        choices=(
            "instrument_continuous",
            "instrument_discrete",
            "direct_observation",
            "automated_sampler",
            "lab_order",
        ),
        default="instrument_continuous",
        help="Provenance source type for uploaded files",
    )
    upload.add_argument(
        "--api",
        default=os.environ.get("INGEST_API_URL"),
        help="API base URL, for example https://transducer.internal:8443/ingest",
    )
    upload.add_argument(
        "--ca",
        default=os.environ.get("INGEST_CA_CERT") or None,
        help="Path to the CA certificate used to verify the API (optional)",
    )
    upload.add_argument(
        "--token",
        help="Bearer token. Prefer INGEST_API_TOKEN or the interactive prompt.",
    )
    upload.add_argument(
        "--settle-seconds",
        type=int,
        default=None,
        help="Skip files modified within this many seconds (default: env or 120)",
    )
    upload.add_argument(
        "--wait",
        dest="wait",
        action="store_true",
        default=True,
        help="Wait for each job to finish (default)",
    )
    upload.add_argument(
        "--no-wait",
        dest="wait",
        action="store_false",
        help="Enqueue only and return immediately",
    )
    upload.add_argument("--timeout", type=float, default=60.0, help="HTTP timeout")
    upload.add_argument(
        "--wait-timeout",
        type=float,
        default=300.0,
        help="Maximum seconds to wait for a job",
    )
    upload.add_argument("--retries", type=int, default=3, help="Retries for 429/5xx")
    upload.add_argument(
        "--client-name",
        default="",
        help="Label sent with uploads (default: hostname)",
    )
    upload.add_argument("--json", action="store_true", help="Emit the summary as JSON")
    upload.add_argument(
        "--all",
        action="store_true",
        help="Show every file result",
    )

    source = subparsers.add_parser(
        "source",
        help="Manage datasource endpoint/transform configs (standalone, no network/DB)",
    )
    source_sub = source.add_subparsers(dest="source_command", required=True)

    source_list = source_sub.add_parser("list", help="List datasource config files")
    source_list.add_argument(
        "--config",
        type=Path,
        required=True,
        help="Config file or directory containing datasource configs (.json/.yaml/.yml)",
    )
    source_list.add_argument("--json", action="store_true", help="Emit JSON")

    source_validate = source_sub.add_parser("validate", help="Validate datasource config files")
    source_validate.add_argument(
        "--config",
        type=Path,
        required=True,
        help="Config file or directory containing datasource configs (.json/.yaml/.yml)",
    )
    source_validate.add_argument(
        "--resolve-secrets",
        action="store_true",
        help="Also verify secret references can be resolved (values are never printed)",
    )
    source_validate.add_argument("--json", action="store_true", help="Emit JSON")

    source_test = source_sub.add_parser(
        "test-connection",
        help="Resolve secrets in memory and perform a safe read-only connection test",
    )
    source_test.add_argument("--config", type=Path, required=True, help="Datasource config file")
    source_test.add_argument("--start", default=None, help="Optional window start (ISO 8601)")
    source_test.add_argument("--end", default=None, help="Optional window end (ISO 8601)")
    source_test.add_argument("--json", action="store_true", help="Emit JSON")

    source_dry = source_sub.add_parser(
        "dry-run",
        help="Fetch + transform without DB writes; optionally save raw artifact",
    )
    source_dry.add_argument("--config", type=Path, required=True, help="Datasource config file")
    source_dry.add_argument("--start", default=None, help="Optional window start (ISO 8601)")
    source_dry.add_argument("--end", default=None, help="Optional window end (ISO 8601)")
    source_dry.add_argument(
        "--artifacts-dir",
        type=Path,
        default=None,
        help="Directory for raw artifacts (default: <config-dir>/.artifacts)",
    )
    source_dry.add_argument(
        "--no-save-artifact",
        action="store_true",
        help="Do not persist raw payload artifact",
    )
    source_dry.add_argument("--json", action="store_true", help="Emit JSON")

    source_load = source_sub.add_parser(
        "load",
        help="Fetch, transform, and load a datasource into observation.* (idempotent)",
    )
    source_load.add_argument("--config", type=Path, required=True, help="Datasource config file")
    source_load.add_argument("--start", default=None, help="Optional window start (ISO 8601)")
    source_load.add_argument("--end", default=None, help="Optional window end (ISO 8601)")
    source_load.add_argument(
        "--artifacts-dir",
        type=Path,
        default=None,
        help="Directory for raw artifacts (default: <config-dir>/.artifacts)",
    )
    source_load.add_argument(
        "--no-save-artifact",
        action="store_true",
        help="Do not persist raw payload artifact",
    )
    source_load.add_argument("--dsn", default=None, help="PostgreSQL DSN (default: INGEST_* env)")
    source_load.add_argument(
        "--state-dir",
        type=Path,
        default=None,
        help="Directory for datasource cursor/state JSON (default: <config-dir>/.state)",
    )
    source_load.add_argument("--json", action="store_true", help="Emit JSON")

    scheduler = subparsers.add_parser(
        "scheduler",
        help="Plan/execute datasource pulls from active dataset demand definitions",
    )
    scheduler.add_argument("--once", action="store_true", help="Run one scheduler tick and exit")
    scheduler.add_argument(
        "--loop",
        action="store_true",
        help="Run scheduler ticks continuously (default cadence: hourly)",
    )
    scheduler.add_argument("--dry-run", action="store_true", help="Plan due jobs without executing pulls")
    scheduler.add_argument("--limit", type=int, default=None, help="Max jobs to execute this tick")
    scheduler.add_argument(
        "--interval-seconds",
        type=int,
        default=None,
        help="Loop cadence in seconds (default: SCHEDULER_INTERVAL_SECONDS or 3600)",
    )
    scheduler.add_argument("--json", action="store_true", help="Emit JSON")

    cache_gc = subparsers.add_parser(
        "cache-gc",
        help="Retire stale/unreferenced cache materialization metadata (no observation row deletion)",
    )
    cache_gc.add_argument("--dry-run", action="store_true", help="Show candidates without retiring")
    cache_gc.add_argument("--limit", type=int, default=100, help="Max candidates to process")
    cache_gc.add_argument("--json", action="store_true", help="Emit JSON")

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if args.command == "report":
        from . import report as report_module

        report_argv = ["--source", str(args.source)]
        if args.json:
            report_argv.append("--json")
        if args.check:
            report_argv.append("--check")
        if args.all:
            report_argv.append("--all")
        return report_module.main(report_argv)

    if args.command == "upload":
        return _run_upload(args)

    if args.command == "source":
        return _run_source(args)

    if args.command == "scheduler":
        return _run_scheduler(args)

    if args.command == "cache-gc":
        return _run_cache_gc(args)

    return _run_ingest(args)


def _run_upload(args: argparse.Namespace) -> int:
    if not args.api:
        print(
            "--api or INGEST_API_URL is required (for example "
            "https://transducer.internal:8443/ingest)",
            file=sys.stderr,
        )
        return 2
    if not args.source.is_dir():
        print(f"source folder not found: {args.source}", file=sys.stderr)
        return 2

    from .upload import UploadOptions, resolve_token
    from .upload import main as upload_main

    settle_seconds = args.settle_seconds
    if settle_seconds is None:
        try:
            settle_seconds = int(os.environ.get("INGEST_SETTLE_SECONDS", "120"))
        except ValueError:
            print("INGEST_SETTLE_SECONDS must be an integer", file=sys.stderr)
            return 2

    try:
        token = resolve_token(args.token)
    except SystemExit as exc:
        print(str(exc), file=sys.stderr)
        return 2

    options = UploadOptions(
        source=args.source,
        api=args.api,
        token=token,
        source_type=args.source_type,
        ca=args.ca,
        settle_seconds=settle_seconds,
        wait=args.wait,
        timeout=args.timeout,
        wait_timeout=args.wait_timeout,
        retries=args.retries,
        client_name=args.client_name,
    )
    return upload_main(options, show_json=args.json, show_all=args.all)


def _run_ingest(args: argparse.Namespace) -> int:
    if not args.source.is_dir():
        print(f"source folder not found: {args.source}", file=sys.stderr)
        return 2

    from .db import connect, site_timezone
    from .load import load_export, parse_since, prepare_files

    try:
        since = parse_since(args.since, site_timezone=site_timezone())
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    from .report import scan

    prepared = prepare_files(scan(args.source), since=since)

    try:
        conn = connect()
    except Exception as exc:  # noqa: BLE001 - connection errors are user-facing
        print(f"database connection failed: {exc}", file=sys.stderr)
        return 2

    try:
        summary = load_export(
            conn,
            prepared,
            dry_run=args.dry_run,
            site_timezone=site_timezone(),
        )
    finally:
        conn.close()

    if args.json:
        json.dump(asdict(summary), sys.stdout, indent=2, default=str)
        sys.stdout.write("\n")
    else:
        from rich.console import Console

        _render_summary(summary, Console(), show_all=args.all, since=since)

    return 0


def _render_summary(summary, console, *, show_all: bool, since) -> None:
    from rich.table import Table

    from .validate import EXPECTED

    title = "Ingest dry run" if summary.dry_run else "Ingest complete"
    console.print(f"[bold]{title}[/bold]")
    console.print(
        f"Files selected: {summary.files_total:,} "
        f"({summary.compensated_files:,} compensated, "
        f"{summary.uncompensated_files:,} uncompensated)"
    )
    console.print()

    table = Table(show_header=True, header_style="bold")
    table.add_column("Result")
    table.add_column("Count", justify="right")

    rows = (
        ("Imported files", summary.imported_files),
        ("Warning files", summary.warning_files),
        ("Empty files", summary.empty_files),
        ("Error files", summary.error_files),
        ("Duplicate files (skipped)", summary.duplicate_files),
        ("Fully redundant files", summary.redundant_files),
        ("New reading rows", summary.new_readings),
        ("Overlapping reading rows", summary.overlapping_readings),
        ("Unique samples", summary.unique_samples),
    )
    for label, value in rows:
        table.add_row(label, f"{value:,}")
    console.print(table)

    if show_all:
        console.print()
        files = Table(
            title=f"Files ({len(summary.results):,})",
            show_header=True,
            header_style="bold",
        )
        files.add_column("File")
        files.add_column("Status")
        files.add_column("Logs", justify="right")
        files.add_column("Readings", justify="right")
        files.add_column("New", justify="right")
        files.add_column("Overlap", justify="right")
        for result in summary.results:
            files.add_row(
                result.filename,
                result.status.value,
                f"{result.log_count:,}",
                f"{result.reading_count:,}",
                f"{result.new_rows:,}",
                f"{result.overlapping_rows:,}",
            )
        console.print(files)

    if since is None:
        console.print()
        console.print(
            "[bold]Full-export reference[/bold]: "
            f"{EXPECTED['series_readings']:,} reading rows, "
            f"{EXPECTED['unique_samples']:,} unique samples, "
            f"{EXPECTED['compensated_files']:,} compensated files"
        )


def _scheduler_interval_seconds(args: argparse.Namespace) -> int:
    raw = args.interval_seconds
    if raw is None:
        raw_env = os.environ.get("SCHEDULER_INTERVAL_SECONDS", "3600")
        try:
            raw = int(raw_env)
        except ValueError as exc:
            raise ValueError("SCHEDULER_INTERVAL_SECONDS must be an integer") from exc
    if raw < 1:
        raise ValueError("scheduler interval must be >= 1 second")
    return raw


def _run_scheduler(args) -> int:
    import time
    from datetime import UTC, datetime

    from .datasources.scheduler import run_demand_scheduler_once
    from .db import connect

    if args.once and args.loop:
        print("scheduler accepts either --once or --loop, not both", file=sys.stderr)
        return 2
    if not args.once and not args.loop:
        print("scheduler requires --once or --loop", file=sys.stderr)
        return 2

    stop = {"value": False}

    def _request_stop(signum, _frame):
        stop["value"] = True
        print(
            json.dumps(
                {
                    "event": "scheduler_stop_requested",
                    "signal": int(signum),
                    "ts": datetime.now(UTC).isoformat(),
                }
            ),
            flush=True,
        )

    if args.loop:
        try:
            interval_seconds = _scheduler_interval_seconds(args)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        import signal

        signal.signal(signal.SIGTERM, _request_stop)
        signal.signal(signal.SIGINT, _request_stop)

    def _run_tick() -> dict[str, object]:
        conn = connect()
        try:
            return run_demand_scheduler_once(
                conn, dry_run=args.dry_run, limit=args.limit
            ).to_dict()
        finally:
            conn.close()

    def _emit(result: dict[str, object], *, tick_started_at: str, tick_finished_at: str, ok: bool, error: str | None = None) -> None:
        payload = {
            "event": "scheduler_tick",
            "ok": ok,
            "dry_run": bool(args.dry_run),
            "tick_started_at": tick_started_at,
            "tick_finished_at": tick_finished_at,
            "planned": len(result.get("planned", [])),
            "executed": len(result.get("executed", [])),
            "skipped": len(result.get("skipped", [])),
            "result": result,
        }
        if error:
            payload["error"] = error
        if args.loop:
            # Loop mode: JSONL event stream for operational logging.
            print(json.dumps(payload, default=str), flush=True)
            return
        if args.json:
            # Preserve historical --once --json shape (scheduler result object).
            print(json.dumps(result, indent=2, default=str))
            return
        print(
            f"planned={payload['planned']} executed={payload['executed']} skipped={payload['skipped']} dry_run={args.dry_run}"
        )
        for item in result.get("executed", []):
            print(
                f"- {item.get('status')} dataset={item.get('dataset_id')} source={item.get('source_id')} window={item.get('window')}"
            )
        for item in result.get("skipped", []):
            if item.get("reason") not in {"not_due"}:
                print(
                    f"- skip {item.get('reason')} dataset={item.get('dataset_id')} source={item.get('source_id')}"
                )

    if args.once:
        tick_started = datetime.now(UTC)
        try:
            result = _run_tick()
        except Exception as exc:
            tick_finished = datetime.now(UTC)
            if args.json:
                print(json.dumps({"ok": False, "error": str(exc), "planned": [], "executed": [], "skipped": []}, indent=2))
            else:
                print(f"scheduler tick failed: {exc}", file=sys.stderr)
            return 2
        tick_finished = datetime.now(UTC)
        _emit(
            result,
            tick_started_at=tick_started.isoformat(),
            tick_finished_at=tick_finished.isoformat(),
            ok=True,
        )
        return 0

    print(
        json.dumps(
            {
                "event": "scheduler_loop_started",
                "interval_seconds": interval_seconds,
                "dry_run": bool(args.dry_run),
                "limit": args.limit,
                "ts": datetime.now(UTC).isoformat(),
            }
        ),
        flush=True,
    )
    while not stop["value"]:
        tick_started = datetime.now(UTC)
        try:
            result = _run_tick()
            tick_finished = datetime.now(UTC)
            _emit(
                result,
                tick_started_at=tick_started.isoformat(),
                tick_finished_at=tick_finished.isoformat(),
                ok=True,
            )
        except Exception as exc:
            tick_finished = datetime.now(UTC)
            _emit(
                {"planned": [], "executed": [], "skipped": []},
                tick_started_at=tick_started.isoformat(),
                tick_finished_at=tick_finished.isoformat(),
                ok=False,
                error=str(exc),
            )
            # keep running; next tick acts as retry after sleep

        if stop["value"]:
            break
        slept = 0
        while slept < interval_seconds and not stop["value"]:
            remaining = interval_seconds - slept
            time.sleep(min(1.0, remaining))
            slept += min(1.0, remaining)

    print(
        json.dumps({"event": "scheduler_loop_stopped", "ts": datetime.now(UTC).isoformat()}),
        flush=True,
    )
    return 0


def _run_cache_gc(args) -> int:
    from .datasources.cache_gc import run_cache_gc_once
    from .db import connect

    try:
        conn = connect()
    except Exception as exc:
        print(f"database connection failed: {exc}", file=sys.stderr)
        return 2
    try:
        result = run_cache_gc_once(conn, dry_run=args.dry_run, limit=args.limit)
    finally:
        conn.close()
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(
            f"candidates={result['candidates']} retired={result['windows_retired']} links_deleted={result['links_deleted']} bytes_reclaimed={result['bytes_reclaimed']} dry_run={result['dry_run']}"
        )
    return 0


def _run_source(args) -> int:
    from .datasources.cli import (
        dry_run,
        format_json,
        list_sources,
        render_sources_table,
        test_connection,
        validate_sources,
    )

    if args.source_command == "list":
        rows = list_sources(args.config)
        if args.json:
            print(format_json({"ok": True, "sources": rows, "count": len(rows)}))
        else:
            print(render_sources_table(rows))
        return 0

    if args.source_command == "validate":
        result = validate_sources(args.config, resolve_secrets=args.resolve_secrets)
        if args.json:
            print(format_json(result))
        else:
            for item in result["results"]:
                status = "OK" if item["ok"] else "ERROR"
                print(f"[{status}] {item['path']}")
                if not item["ok"]:
                    print(f"  - {item['error']}")
                elif args.resolve_secrets:
                    for secret in item.get("secrets", []):
                        mark = "ok" if secret.get("ok") else "missing"
                        ref = secret.get("ref", "(unknown)")
                        print(f"  - secret {secret['field']}: {mark} ({ref})")
            print(
                f"Validated {result['count']} config(s): {'ok' if result['ok'] else 'errors found'}"
            )
        return 0 if result["ok"] else 1

    if args.source_command == "test-connection":
        result = test_connection(args.config, window_start=args.start, window_end=args.end)
        if args.json:
            print(format_json(result))
        elif result["ok"]:
            r = result["result"]
            print(
                "[OK] "
                f"{r['source_id']} status={r['status_code']} bytes={r['byte_size']} "
                f"empty={r['empty']}"
            )
            print(f"  url: {r['url']}")
        else:
            print(f"[ERROR] {result.get('path')}")
            print(f"  - {result['error']}")
        return 0 if result["ok"] else 1

    if args.source_command == "dry-run":
        result = dry_run(
            args.config,
            window_start=args.start,
            window_end=args.end,
            save_artifact=not args.no_save_artifact,
            artifacts_dir=str(args.artifacts_dir) if args.artifacts_dir else None,
        )
        if args.json:
            print(format_json(result))
        elif result["ok"]:
            r = result["result"]
            f = r["fetch"]
            t = r["transform"]
            print(
                "[OK] "
                f"{r['source']['id']} status={f['status_code']} records={t['record_count']} "
                f"warnings={t['warning_count']}"
            )
            print(f"  url: {r['request']['url']}")
            print(f"  artifact: {f.get('artifact_path')}")
            for w in t.get("warnings", [])[:10]:
                print(f"  - warning: {w}")
        else:
            print(f"[ERROR] {result.get('path')}")
            print(f"  - {result['error']}")
        return 0 if result["ok"] else 1

    if args.source_command == "load":
        from .datasources.cli import load_source

        state_dir = args.state_dir or (args.config.parent / ".state")
        result = load_source(
            args.config,
            window_start=args.start,
            window_end=args.end,
            save_artifact=not args.no_save_artifact,
            artifacts_dir=str(args.artifacts_dir) if args.artifacts_dir else None,
            dsn=args.dsn,
            state_dir=str(state_dir),
        )
        if args.json:
            print(format_json(result))
        elif result["ok"]:
            r = result["result"]
            load_result = r["load"]
            print(
                "[OK] "
                f"{r['source']['id']} fetched={r['fetch']['status_code']} "
                f"records={r['transform']['record_count']} "
                f"created={load_result.get('created_results', 0)} "
                f"skipped={load_result.get('skipped_results', 0)} "
                f"dup_payload={load_result.get('duplicate_payload')}"
            )
            print(f"  source_file_id: {load_result.get('source_file_id')}")
            print(f"  artifact: {r['fetch'].get('artifact_path')}")
            if r.get("state_path"):
                print(f"  state: {r['state_path']}")
        else:
            print(f"[ERROR] {result.get('path')}")
            print(f"  - {result['error']}")
        return 0 if result["ok"] else 1

    print(f"unknown source command: {args.source_command}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
