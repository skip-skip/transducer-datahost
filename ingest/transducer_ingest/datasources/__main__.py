from __future__ import annotations

import argparse
from pathlib import Path

from .cli import format_json, list_sources, render_sources_table, validate_sources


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
    args = parser.parse_args(argv)

    if args.command == "list":
        rows = list_sources(args.config)
        if args.json:
            print(format_json({"ok": True, "sources": rows, "count": len(rows)}))
        else:
            print(render_sources_table(rows))
        return 0

    result = validate_sources(args.config, resolve_secrets=args.resolve_secrets)
    if args.json:
        print(format_json(result))
    else:
        for item in result["results"]:
            status = "OK" if item["ok"] else "ERROR"
            print(f"[{status}] {item['path']}")
            if not item["ok"]:
                print(f"  - {item['error']}")
        state = "ok" if result["ok"] else "errors found"
        print(f"Validated {result['count']} config(s): {state}")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
