from __future__ import annotations

import argparse
from pathlib import Path

from .cli import (
    dry_run,
    format_json,
    list_sources,
    render_sources_table,
    test_connection,
    validate_sources,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="transducer-datasources")
    sub = parser.add_subparsers(dest="command", required=True)

    p_list = sub.add_parser("list")
    p_list.add_argument("--config", type=Path, required=True)
    p_list.add_argument("--json", action="store_true")

    p_val = sub.add_parser("validate")
    p_val.add_argument("--config", type=Path, required=True)
    p_val.add_argument("--resolve-secrets", action="store_true")
    p_val.add_argument("--json", action="store_true")

    p_test = sub.add_parser("test-connection")
    p_test.add_argument("--config", type=Path, required=True)
    p_test.add_argument("--start", default=None)
    p_test.add_argument("--end", default=None)
    p_test.add_argument("--json", action="store_true")

    p_dry = sub.add_parser("dry-run")
    p_dry.add_argument("--config", type=Path, required=True)
    p_dry.add_argument("--start", default=None)
    p_dry.add_argument("--end", default=None)
    p_dry.add_argument("--artifacts-dir", type=Path, default=None)
    p_dry.add_argument("--no-save-artifact", action="store_true")
    p_dry.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)

    if args.command == "list":
        rows = list_sources(args.config)
        if args.json:
            print(format_json({"ok": True, "sources": rows, "count": len(rows)}))
        else:
            print(render_sources_table(rows))
        return 0

    if args.command == "validate":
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
            state = "ok" if result["ok"] else "errors found"
            print(f"Validated {result['count']} config(s): {state}")
        return 0 if result["ok"] else 1

    if args.command == "test-connection":
        result = test_connection(args.config, window_start=args.start, window_end=args.end)
        if args.json:
            print(format_json(result))
        else:
            if result["ok"]:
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

    if args.command == "dry-run":
        result = dry_run(
            args.config,
            window_start=args.start,
            window_end=args.end,
            save_artifact=not args.no_save_artifact,
            artifacts_dir=str(args.artifacts_dir) if args.artifacts_dir else None,
        )
        if args.json:
            print(format_json(result))
        else:
            if result["ok"]:
                r = result["result"]
                f = r["fetch"]
                t = r["transform"]
                print(
                    "[OK] "
                    f"{r['source']['id']} status={f['status_code']} "
                    f"records={t['record_count']} warnings={t['warning_count']}"
                )
                print(f"  url: {r['request']['url']}")
                print(f"  artifact: {f.get('artifact_path')}")
                if t["warnings"]:
                    for w in t["warnings"][:10]:
                        print(f"  - warning: {w}")
            else:
                print(f"[ERROR] {result.get('path')}")
                print(f"  - {result['error']}")
        return 0 if result["ok"] else 1

    raise SystemExit(2)


if __name__ == "__main__":
    raise SystemExit(main())
