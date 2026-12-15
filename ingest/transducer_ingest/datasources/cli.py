from __future__ import annotations

import json
from pathlib import Path

from .config import discover_source_configs, load_source_config
from .errors import ConfigError, SecretResolutionError
from .secrets import SecretResolver


def _collect_secret_refs(source) -> list[tuple[str, object]]:
    refs = []
    auth = source.endpoint.auth
    for label, ref in (
        ("endpoint.auth.username", auth.username),
        ("endpoint.auth.password", auth.password),
        ("endpoint.auth.token", auth.token),
    ):
        if ref is not None:
            refs.append((label, ref))
    for key, ref in auth.args.items():
        refs.append((f"endpoint.auth.args.{key}", ref))
    if auth.credential is not None:
        if auth.credential.ref is not None:
            refs.append(("endpoint.auth.credential_ref.ref", auth.credential.ref))
        for key, ref in auth.credential.refs.items():
            refs.append((f"endpoint.auth.credential_ref.refs.{key}", ref))
    return refs


def list_sources(config_path: Path) -> list[dict]:
    rows = []
    for path in discover_source_configs(config_path):
        cfg = load_source_config(path)
        rows.append(cfg.summary())
    return rows


def validate_sources(config_path: Path, *, resolve_secrets: bool = False) -> dict:
    resolver = SecretResolver(base_dir=config_path if config_path.is_dir() else config_path.parent)
    results = []
    errors = []
    for path in discover_source_configs(config_path):
        try:
            cfg = load_source_config(path)
            secret_results = []
            if resolve_secrets:
                for field, ref in _collect_secret_refs(cfg):
                    try:
                        resolver.test_resolve(ref)  # type: ignore[arg-type]
                        secret_results.append(
                            {"field": field, **resolver.describe(ref), "ok": True}
                        )  # type: ignore[arg-type]
                    except SecretResolutionError as exc:
                        secret_results.append(
                            {
                                "field": field,
                                **resolver.describe(ref),
                                "ok": False,
                                "error": str(exc),
                            }
                        )  # type: ignore[arg-type]
                        errors.append(str(exc))
            results.append(
                {"path": str(path), "ok": True, "source": cfg.summary(), "secrets": secret_results}
            )
        except (ConfigError, SecretResolutionError) as exc:
            results.append({"path": str(path), "ok": False, "error": str(exc)})
            errors.append(str(exc))
    return {"ok": not errors, "count": len(results), "results": results}


def render_sources_table(rows: list[dict]) -> str:
    if not rows:
        return "No datasource configs found."
    headers = ["id", "name", "enabled", "connector", "engine", "auth", "transform"]
    widths = {h: len(h) for h in headers}
    for row in rows:
        for h in headers:
            widths[h] = max(widths[h], len(str(row.get(h, ""))))
    line = "  ".join(h.ljust(widths[h]) for h in headers)
    sep = "  ".join("-" * widths[h] for h in headers)
    body = ["  ".join(str(row.get(h, "")).ljust(widths[h]) for h in headers) for row in rows]
    return "\n".join([line, sep, *body])


def format_json(payload: dict | list) -> str:
    return json.dumps(payload, indent=2)
