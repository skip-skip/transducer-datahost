from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .config import discover_source_configs, load_source_config
from .errors import ConfigError, DatasourceError, SecretResolutionError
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


def test_connection(
    config_path: Path, *, window_start: str | None = None, window_end: str | None = None
) -> dict:
    from .runner import test_connection as _test

    runtime = _runtime_from_window(window_start, window_end)
    try:
        result = _test(config_path, runtime=runtime)
        return {"ok": True, "result": result}
    except DatasourceError as exc:
        return {"ok": False, "error": str(exc), "path": str(config_path)}
    except Exception as exc:
        return {
            "ok": False,
            "error": f"{exc.__class__.__name__}: {exc}",
            "path": str(config_path),
        }


def dry_run(
    config_path: Path,
    *,
    window_start: str | None = None,
    window_end: str | None = None,
    save_artifact: bool = True,
    artifacts_dir: str | None = None,
) -> dict:
    from .runner import dry_run_source as _dry_run

    runtime = _runtime_from_window(window_start, window_end)
    try:
        result = _dry_run(
            config_path,
            runtime=runtime,
            save_artifact=save_artifact,
            artifacts_dir=artifacts_dir,
        )
        return {"ok": True, "result": result}
    except DatasourceError as exc:
        return {"ok": False, "error": str(exc), "path": str(config_path)}
    except Exception as exc:
        return {
            "ok": False,
            "error": f"{exc.__class__.__name__}: {exc}",
            "path": str(config_path),
        }


def load_source(
    config_path: Path,
    *,
    window_start: str | None = None,
    window_end: str | None = None,
    save_artifact: bool = True,
    artifacts_dir: str | None = None,
    dsn: str | None = None,
    state_dir: str | None = None,
) -> dict:
    from .runner import load_source as _load
    from .state import default_state_path, load_state, save_state

    runtime = _runtime_from_window(window_start, window_end)
    state_path = None
    cfg = load_source_config(config_path)
    if cfg.kind != "instance":
        return {"ok": False, "error": "datasource template is not runnable; create an instance from the template", "path": str(config_path)}
    if state_dir:
        state_path = default_state_path(state_dir, cfg.id)
        state = load_state(state_path)
        if state and isinstance(state.get("cursor"), dict):
            runtime.setdefault("cursor", {}).update(state["cursor"])
            # keep explicit window args precedence
            if window_start:
                runtime["cursor"]["last_observed_at"] = window_start
                runtime["cursor"]["start"] = window_start
            if window_end:
                runtime["cursor"]["end"] = window_end
    try:
        result = _load(
            config_path,
            dsn=_resolve_dsn(dsn),
            runtime=runtime,
            save_artifact=save_artifact,
            artifacts_dir=artifacts_dir,
        )
        # persist cursor after successful load
        if state_path is not None:
            cursor = dict(runtime.get("cursor") or {})
            max_observed = (
                (result.get("load") or {}).get("max_observed_at")
                or window_end
                or runtime.get("cursor", {}).get("last_observed_at")
            )
            if max_observed:
                cursor["last_observed_at"] = max_observed
            save_state(state_path, source_id=result["source"]["id"], cursor=cursor)
            result["state_path"] = str(state_path)
        return {"ok": True, "result": result}
    except DatasourceError as exc:
        return {"ok": False, "error": str(exc), "path": str(config_path)}
    except Exception as exc:
        return {
            "ok": False,
            "error": f"{exc.__class__.__name__}: {exc}",
            "path": str(config_path),
        }


def _resolve_dsn(dsn: str | None) -> str:
    if dsn:
        return dsn
    from ..db import DatabaseConfig

    return DatabaseConfig.from_env().dsn()


def _runtime_from_window(window_start: str | None, window_end: str | None) -> dict[str, Any]:
    runtime: dict[str, Any] = {"cursor": {}, "window": {}}
    if window_start:
        runtime["window"]["start"] = window_start
        runtime["cursor"]["last_observed_at"] = window_start
        runtime["cursor"]["start"] = window_start
    if window_end:
        runtime["window"]["end"] = window_end
        runtime["cursor"]["end"] = window_end
    return runtime


def render_sources_table(rows: list[dict]) -> str:
    if not rows:
        return "No datasource configs found."
    headers = ["id", "name", "enabled", "api_name", "protocol", "auth", "capabilities", "transform"]
    widths = {h: len(h) for h in headers}
    normalized = []
    for row in rows:
        r = dict(row)
        caps = r.get("capabilities") or []
        r["capabilities"] = ",".join(caps) if isinstance(caps, list) else str(caps)
        normalized.append(r)
    for row in normalized:
        for h in headers:
            widths[h] = max(widths[h], len(str(row.get(h, ""))))
    line = "  ".join(h.ljust(widths[h]) for h in headers)
    sep = "  ".join("-" * widths[h] for h in headers)
    body = ["  ".join(str(row.get(h, "")).ljust(widths[h]) for h in headers) for row in normalized]
    return "\n".join([line, sep, *body])


def format_json(payload: dict | list) -> str:
    return json.dumps(payload, indent=2)
