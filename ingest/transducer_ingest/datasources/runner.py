from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from typing import Any

from .config import load_source_config, parse_source_config
from .connectors.http_pull import HttpPullConnector
from .connectors.http_pull import save_raw_artifact as save_http_artifact
from .connectors.soap_wsdl import SoapWsdlConnector
from .connectors.soap_wsdl import save_raw_artifact as save_soap_artifact
from .errors import ConfigError
from .models import SourceConfig
from .runtime import CanonicalBatch, RawBatch
from .transforms.mace_webcomm import MaceWebcommTransform
from .transforms.soap_datatable import SoapDataTableTransform
from .transforms.json_records import JsonRecordsTransform


def _connector_for(source: SourceConfig, *, resolver=None):
    ctype = source.endpoint.connector.type
    if ctype == "http_pull":
        return HttpPullConnector(resolver=resolver)
    if ctype == "soap_wsdl":
        return SoapWsdlConnector(resolver=resolver)
    raise ConfigError(
        f"connector runtime not implemented: {ctype}", field="endpoint.connector.type"
    )


def _transform_for(source: SourceConfig):
    ttype = source.transform.type
    if ttype == "mace_webcomm_csv":
        return MaceWebcommTransform()
    if ttype == "soap_datatable":
        return SoapDataTableTransform()
    if ttype in {"json_records", "tabular_mapping"}:
        return JsonRecordsTransform()
    raise ConfigError(f"transform runtime not implemented: {ttype}", field="transform.type")


def _save_artifact(batch: RawBatch, artifacts_dir: str | Path) -> str:
    if batch.connector_type == "soap_wsdl":
        return str(save_soap_artifact(batch, artifacts_dir))
    return str(save_http_artifact(batch, artifacts_dir))


def _source_from_path_or_obj(config: str | Path | SourceConfig | dict[str, Any], *, require_runnable: bool = False) -> tuple[SourceConfig, Path | None]:
    if isinstance(config, SourceConfig):
        if require_runnable and config.kind != "instance":
            raise ConfigError("datasource template is not runnable; create an instance from the template", field="source.kind")
        return config, None
    if isinstance(config, dict):
        cfg = parse_source_config(config, path=str(config.get("path") or "<memory>"), require_runnable=require_runnable)
        return cfg, None
    p = Path(config)
    cfg = load_source_config(p)
    if require_runnable and cfg.kind != "instance":
        raise ConfigError("datasource template is not runnable; create an instance from the template", path=str(p), field="source.kind")
    return cfg, p


def test_connection(
    config: str | Path | SourceConfig, *, runtime: dict[str, Any] | None = None, resolver=None
) -> dict[str, Any]:
    source, path = _source_from_path_or_obj(config, require_runnable=True)
    connector = _connector_for(source, resolver=resolver)
    result = connector.test_connection(source, runtime=runtime)
    if path is not None:
        result["config_path"] = str(path)
    return result


def dry_run_source(
    config: str | Path | SourceConfig,
    *,
    runtime: dict[str, Any] | None = None,
    save_artifact: bool = True,
    artifacts_dir: str | Path | None = None,
    resolver=None,
) -> dict[str, Any]:
    source, path = _source_from_path_or_obj(config, require_runnable=True)
    connector = _connector_for(source, resolver=resolver)
    transform = _transform_for(source)

    batch: RawBatch = connector.fetch(source, runtime=runtime)
    artifact_path = None
    if save_artifact:
        base = artifacts_dir or ((path.parent / ".artifacts") if path else Path(".artifacts"))
        artifact_path = _save_artifact(batch, base)

    canonical: CanonicalBatch = transform.apply(source, batch, runtime=runtime)
    records = [asdict(r) for r in canonical.records]
    preview = records[:20]
    return {
        "ok": True,
        "source": source.summary(),
        "config_path": str(path) if path else None,
        "request": {
            "url": batch.request.get("url"),
            "method": batch.request.get("method"),
            "operation": batch.request.get("operation"),
            "arg_names": batch.request.get("arg_names"),
            "param_names": sorted((batch.request.get("params") or {}).keys()),
        },
        "fetch": {
            "status_code": batch.status_code,
            "content_type": batch.content_type,
            "byte_size": batch.metadata.get("byte_size"),
            "sha256": batch.metadata.get("sha256"),
            "empty": batch.status_code == 204 or len(batch.payload_bytes) == 0,
            "artifact_path": artifact_path,
        },
        "transform": {
            "type": canonical.transform_type,
            "record_count": len(canonical.records),
            "warning_count": len(canonical.warnings),
            "warnings": canonical.warnings[:50],
            "metadata": canonical.metadata,
        },
        "records_preview": preview,
        "records_preview_count": len(preview),
    }


def _resolve_runtime_source(
    config: str | Path | SourceConfig | dict[str, Any],
    *,
    conn: Any | None = None,
    require_runnable: bool = True,
) -> tuple[SourceConfig, Path | None]:
    if isinstance(config, SourceConfig):
        if require_runnable and config.kind != "instance":
            raise ConfigError("datasource template is not runnable; create an instance from the template", field="source.kind")
        return config, None
    if isinstance(config, dict):
        config = dict(config)
        template = config.pop("_template_config", None) if isinstance(config.get("_template_config"), dict) else None
        # If a DB connection is available and this looks like a stored config reference, resolve via store.
        source_meta = config.get("source") if isinstance(config.get("source"), dict) else {}
        template_id = source_meta.get("template_id")
        kind = source_meta.get("kind", "instance")
        if conn is not None and (template_id or kind == "template"):
            from .config_store import DbConfigStore, DatasourceConfigRecord

            rec = DatasourceConfigRecord(
                config_id=str(source_meta.get("id") or config.get("config_id") or "unknown"),
                name=str(source_meta.get("name") or source_meta.get("id") or "unknown"),
                enabled=bool(source_meta.get("enabled", True)),
                endpoint_config=config.get("endpoint") or {},
                transform_config=config.get("transform") or {},
                metadata=config.get("metadata") if isinstance(config.get("metadata"), dict) else {},
                version=int(config.get("version") or 1),
                kind=str(kind or "instance"),
                template_id=template_id,
                instance_bindings=source_meta.get("instance_bindings") if isinstance(source_meta.get("instance_bindings"), dict) else config.get("instance_bindings"),
                instance_overrides=source_meta.get("instance_overrides") if isinstance(source_meta.get("instance_overrides"), dict) else config.get("instance_overrides"),
            )
            store = DbConfigStore(conn)
            return store.parse_record(rec, require_runnable=require_runnable), None
        return parse_source_config(config, path=str(config.get("path") or "<memory>"), template=template, require_runnable=require_runnable), None
    path = Path(config)
    src = load_source_config(path)
    if require_runnable and src.kind != "instance":
        raise ConfigError("datasource template is not runnable; create an instance from the template", path=str(path), field="source.kind")
    return src, path


def load_source(
    config: str | Path | SourceConfig | dict[str, Any],
    *,
    dsn: str | None = None,
    conn: Any | None = None,
    runtime: dict[str, Any] | None = None,
    save_artifact: bool = True,
    artifacts_dir: str | Path | None = None,
    resolver=None,
) -> dict[str, Any]:
    """Fetch + transform + load a datasource into observation.* (idempotent).

    Requires psycopg and DB access; imported lazily so non-DB datasource commands still work.
    """
    from .credential_store import DatasourceCredentialStore
    from .loaders.observation import load_canonical_batch
    from .secrets import SecretResolver

    path = None
    source: SourceConfig | None = None

    def _run(active_conn):
        nonlocal resolver, source, path
        source, path = _resolve_runtime_source(config, conn=active_conn, require_runnable=True)
        if resolver is None:
            resolver = SecretResolver(credential_store=DatasourceCredentialStore(active_conn))
        connector = _connector_for(source, resolver=resolver)
        transform = _transform_for(source)

        batch: RawBatch = connector.fetch(source, runtime=runtime)
        artifact_path = None
        if save_artifact:
            base = artifacts_dir or ((path.parent / ".artifacts") if path else Path(".artifacts"))
            artifact_path = _save_artifact(batch, base)

        canonical: CanonicalBatch = transform.apply(source, batch, runtime=runtime)

        with active_conn.transaction():
            result = load_canonical_batch(
                active_conn,
                source=source,
                raw_batch=batch,
                canonical=canonical,
                artifact_path=artifact_path,
                runtime=runtime,
            )

        return {
            "ok": True,
            "source": source.summary(),
            "config_path": str(path) if path else None,
            "fetch": {
                "status_code": batch.status_code,
                "sha256": batch.metadata.get("sha256"),
                "artifact_path": artifact_path,
                "byte_size": batch.metadata.get("byte_size"),
            },
            "transform": {
                "record_count": len(canonical.records),
                "warning_count": len(canonical.warnings),
            },
            "load": result,
        }

    if conn is not None:
        return _run(conn)
    # no conn: resolve now (file/object) then connect
    source, path = _resolve_runtime_source(config, conn=None, require_runnable=True)
    if not dsn:
        raise ConfigError("dsn or conn is required for datasource load")
    import psycopg  # local import by design

    with psycopg.connect(dsn) as new_conn:
        return _run(new_conn)
