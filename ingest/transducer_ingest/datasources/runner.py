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
    raise ConfigError(f"transform runtime not implemented: {ttype}", field="transform.type")


def _save_artifact(batch: RawBatch, artifacts_dir: str | Path) -> str:
    if batch.connector_type == "soap_wsdl":
        return str(save_soap_artifact(batch, artifacts_dir))
    return str(save_http_artifact(batch, artifacts_dir))


def _source_from_path_or_obj(config: str | Path | SourceConfig) -> tuple[SourceConfig, Path | None]:
    if isinstance(config, SourceConfig):
        return config, None
    p = Path(config)
    return load_source_config(p), p


def test_connection(
    config: str | Path | SourceConfig, *, runtime: dict[str, Any] | None = None, resolver=None
) -> dict[str, Any]:
    source, path = _source_from_path_or_obj(config)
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
    source, path = _source_from_path_or_obj(config)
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
    if isinstance(config, SourceConfig):
        source = config
    elif isinstance(config, dict):
        source = parse_source_config(config, path=str(config.get("path") or "<memory>"))
    else:
        path = Path(config)
        source = load_source_config(path)

    def _run(active_conn):
        nonlocal resolver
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
    if not dsn:
        raise ConfigError("dsn or conn is required for datasource load")
    import psycopg  # local import by design

    with psycopg.connect(dsn) as new_conn:
        return _run(new_conn)
