# ruff: noqa: B008
from __future__ import annotations

from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from .admin_settings import AdminApiSettings
from .auth import TokenRegistry, make_bearer_dependency


class DatasourceConfigIn(BaseModel):
    config_id: str
    name: str
    enabled: bool = True
    kind: str = "instance"
    template_id: str | None = None
    endpoint_config: dict[str, Any] = Field(default_factory=dict)
    transform_config: dict[str, Any] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)
    instance_bindings: dict[str, Any] = Field(default_factory=dict)
    instance_overrides: dict[str, Any] = Field(default_factory=dict)
    version: int | None = None


class CredentialIn(BaseModel):
    credential_id: str
    name: str
    kind: str = "generic"
    provider: str = "manual"
    scope: str | None = None
    payload: dict[str, Any]


class TestConnectionIn(BaseModel):
    # Optional unsaved config; if omitted, uses stored config by config_id.
    config: DatasourceConfigIn | None = None
    # One-time secrets for "test before save" only. Never persisted.
    # Map secret ref/name -> value, e.g. {"cred:temp:password": "..."}.
    secrets: dict[str, str] = Field(default_factory=dict)


class DatasetDemandIn(BaseModel):
    dataset_id: str
    name: str
    enabled: bool = True
    owner: str | None = None
    description: str | None = None
    tags: dict[str, Any] = Field(default_factory=dict)
    target_source_id: str
    target_capability_id: str
    refresh_interval_hours: int
    aggregation_method: str
    # Window spec (ticket 035)
    window_days: int = 1
    window_end_mode: str = "today"
    window_end_date: str | None = None
    # Frame (canonical). Legacy aggregation_window accepted for compat.
    frame: dict[str, Any] | None = None
    aggregation_window: dict[str, Any] | None = None
    filter_definition: list[dict[str, Any]] = Field(default_factory=list)
    freshness_policy: dict[str, Any] = Field(default_factory=dict)
    retention_policy: dict[str, Any] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)

class DatasetDemandSyncIn(BaseModel):
    dataset_id: str
    name: str
    sources: list[str] = Field(default_factory=list)
    sync: dict[str, Any] = Field(default_factory=dict)


def create_admin_app(settings: AdminApiSettings | None = None) -> FastAPI:
    settings = settings or AdminApiSettings.from_env()
    registry = TokenRegistry(settings.tokens)
    require_admin = make_bearer_dependency(registry)

    app = FastAPI(
        title="Transducer datasource admin API",
        version="0.1.0",
        docs_url="/docs" if settings.docs_enabled else None,
        redoc_url=None,
    )

    def get_conn():
        import psycopg

        conn = psycopg.connect(settings.dsn())
        try:
            yield conn
        finally:
            conn.close()

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/admin/v1/datasources")
    def list_datasources(
        kind: str | None = Query(None),
        _identity=Depends(require_admin),
        conn=Depends(get_conn),
    ):
        from ..datasources.config_store import DbConfigStore
        from ..datasources.errors import ConfigError

        store = DbConfigStore(conn)
        try:
            records = store.list(kind=kind)
        except ConfigError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        rows = []
        for rec in records:
            row = rec.to_api_dict()
            if rec.kind == "instance":
                row["status"] = store.get_status(row["config_id"])
            else:
                row["status"] = None
                row["runnable"] = False
            rows.append(row)
        return {"items": rows, "count": len(rows)}

    def _record_from_body(body: DatasourceConfigIn, *, version: int) -> "DatasourceConfigRecord":
        from ..datasources.config_store import DatasourceConfigRecord

        return DatasourceConfigRecord(
            config_id=body.config_id,
            name=body.name,
            enabled=body.enabled,
            kind=body.kind or "instance",
            template_id=body.template_id,
            endpoint_config=body.endpoint_config,
            transform_config=body.transform_config,
            metadata=body.metadata,
            instance_bindings=body.instance_bindings or {},
            instance_overrides=body.instance_overrides or {},
            version=version,
        )

    @app.post("/admin/v1/datasources", status_code=201)
    def create_datasource(
        body: DatasourceConfigIn, _identity=Depends(require_admin), conn=Depends(get_conn)
    ):
        from ..datasources.config_store import DbConfigStore
        from ..datasources.errors import ConfigError

        store = DbConfigStore(conn)
        rec = _record_from_body(body, version=1)
        try:
            with conn.transaction():
                created = store.create(rec, actor=_identity.label)
        except ConfigError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            if "duplicate key" in str(exc).lower():
                raise HTTPException(
                    status_code=409, detail="datasource config already exists"
                ) from exc
            raise
        out = created.to_api_dict()
        if created.kind == "template":
            out["runnable"] = False
        return out

    @app.get("/admin/v1/datasources/{config_id}")
    def get_datasource(config_id: str, _identity=Depends(require_admin), conn=Depends(get_conn)):
        from ..datasources.config_store import DbConfigStore

        store = DbConfigStore(conn)
        rec = store.get(config_id)
        if rec is None:
            raise HTTPException(status_code=404, detail="datasource config not found")
        out = rec.to_api_dict()
        if rec.kind == "instance":
            out["status"] = store.get_status(config_id)
            out["runnable"] = True
        else:
            out["status"] = None
            out["runnable"] = False
        return out

    @app.put("/admin/v1/datasources/{config_id}")
    def update_datasource(
        config_id: str,
        body: DatasourceConfigIn,
        _identity=Depends(require_admin),
        conn=Depends(get_conn),
    ):
        from ..datasources.config_store import DbConfigStore
        from ..datasources.errors import ConfigError

        if body.config_id != config_id:
            raise HTTPException(status_code=400, detail="config_id in path and body must match")
        store = DbConfigStore(conn)
        rec = _record_from_body(body, version=body.version or 0)
        try:
            with conn.transaction():
                updated = store.update(rec, actor=_identity.label, expected_version=body.version)
        except ConfigError as exc:
            msg = str(exc)
            status = (
                404
                if "not found" in msg.lower()
                else 409
                if "version conflict" in msg.lower()
                else 400
            )
            raise HTTPException(status_code=status, detail=msg) from exc
        out = updated.to_api_dict()
        out["runnable"] = updated.kind == "instance"
        return out

    @app.delete("/admin/v1/datasources/{config_id}")
    def delete_datasource(config_id: str, _identity=Depends(require_admin), conn=Depends(get_conn)):
        from ..datasources.config_store import DbConfigStore

        store = DbConfigStore(conn)
        with conn.transaction():
            ok = store.delete(config_id)
        if not ok:
            raise HTTPException(status_code=404, detail="datasource config not found")
        return {"deleted": True, "config_id": config_id}

    @app.post("/admin/v1/datasources/{config_id}/validate")
    def validate_datasource(
        config_id: str, _identity=Depends(require_admin), conn=Depends(get_conn)
    ):
        from ..datasources.config_store import DbConfigStore
        from ..datasources.errors import DatasourceError

        store = DbConfigStore(conn)
        rec = store.get(config_id)
        if rec is None:
            raise HTTPException(status_code=404, detail="datasource config not found")
        try:
            cfg = store.parse_record(rec, require_runnable=False)
            return {
                "ok": True,
                "config_id": config_id,
                "kind": rec.kind,
                "runnable": rec.kind == "instance",
                "source": cfg.summary(),
            }
        except DatasourceError as exc:
            return {"ok": False, "config_id": config_id, "kind": rec.kind, "error": str(exc)}

    @app.post("/admin/v1/datasources/{config_id}/test-connection")
    def test_datasource_connection(
        config_id: str,
        body: TestConnectionIn | None = None,
        _identity=Depends(require_admin),
        conn=Depends(get_conn),
    ):
        from ..datasources.config_store import DbConfigStore
        from ..datasources.credential_store import DatasourceCredentialStore
        from ..datasources.errors import DatasourceError
        from ..datasources.runner import _connector_for
        from ..datasources.secrets import SecretResolver

        store = DbConfigStore(conn)
        rec = store.get(config_id)
        body = body or TestConnectionIn()
        if body.config is not None:
            if body.config.config_id != config_id:
                raise HTTPException(status_code=400, detail="config_id in path and body must match")
            rec = _record_from_body(body, version=body.config.version or 1)
        if rec is None:
            raise HTTPException(status_code=404, detail="datasource config not found")
        base = SecretResolver(credential_store=DatasourceCredentialStore(conn))
        resolver = base.with_overrides(body.secrets) if body.secrets else base
        try:
            source = store.parse_record(rec, require_runnable=True)
            connector = _connector_for(source, resolver=resolver)
            result = connector.test_connection(source)
            summary = {
                "ok": bool(result.get("ok")),
                "checks": result.get("checks", []),
                "source_id": source.id,
                "kind": rec.kind,
            }
            # Persist status only for stored-config tests (not unsaved/one-time-secret tests).
            if body.config is None and not body.secrets and rec.kind == "instance":
                with conn.transaction():
                    store.record_test(config_id, ok=summary["ok"], summary=summary)
            return summary
        except DatasourceError as exc:
            summary = {"ok": False, "error": str(exc), "source_id": config_id, "kind": rec.kind}
            if body.config is None and not body.secrets and rec.kind == "instance" and store.get(config_id) is not None:
                with conn.transaction():
                    store.record_test(config_id, ok=False, summary=summary)
            return summary

    @app.post("/admin/v1/datasources/test-connection")
    def test_datasource_connection_unsaved(
        body: TestConnectionIn, _identity=Depends(require_admin), conn=Depends(get_conn)
    ):
        """Test unsaved config (test-before-save). One-time secrets are never persisted."""
        from ..datasources.config_store import DbConfigStore
        from ..datasources.credential_store import DatasourceCredentialStore
        from ..datasources.errors import DatasourceError
        from ..datasources.runner import _connector_for
        from ..datasources.secrets import SecretResolver

        if body.config is None:
            raise HTTPException(status_code=400, detail="config is required")
        store = DbConfigStore(conn)
        rec = _record_from_body(body.config, version=body.config.version or 1)
        base = SecretResolver(credential_store=DatasourceCredentialStore(conn))
        resolver = base.with_overrides(body.secrets) if body.secrets else base
        try:
            source = store.parse_record(rec, require_runnable=True)
            connector = _connector_for(source, resolver=resolver)
            result = connector.test_connection(source)
            return {
                "ok": bool(result.get("ok")),
                "checks": result.get("checks", []),
                "source_id": source.id,
                "kind": rec.kind,
            }
        except DatasourceError as exc:
            return {"ok": False, "error": str(exc), "source_id": rec.config_id, "kind": rec.kind}

    @app.get("/admin/v1/datasources/{config_id}/status")
    def datasource_status(config_id: str, _identity=Depends(require_admin), conn=Depends(get_conn)):
        from ..datasources.config_store import DbConfigStore

        store = DbConfigStore(conn)
        rec = store.get(config_id)
        if rec is None:
            raise HTTPException(status_code=404, detail="datasource config not found")
        if rec.kind == "template":
            return {"config_id": config_id, "kind": "template", "runnable": False, "status": None}
        return {"config_id": config_id, "kind": rec.kind, "runnable": True, "status": store.get_status(config_id)}

    @app.get("/admin/v1/datasources/{config_id}/runs")
    def datasource_runs(
        config_id: str,
        limit: int = Query(50, ge=1, le=200),
        _identity=Depends(require_admin),
        conn=Depends(get_conn),
    ):
        from ..datasources.config_store import DbConfigStore

        store = DbConfigStore(conn)
        rec = store.get(config_id)
        if rec is None:
            raise HTTPException(status_code=404, detail="datasource config not found")
        if rec.kind == "template":
            return {"config_id": config_id, "kind": "template", "runnable": False, "items": []}
        return {"config_id": config_id, "kind": rec.kind, "runnable": True, "items": store.list_runs(config_id, limit=limit)}

    @app.get("/admin/v1/credentials")
    def list_credentials(_identity=Depends(require_admin), conn=Depends(get_conn)):
        from ..datasources.credential_store import DatasourceCredentialStore

        store = DatasourceCredentialStore(conn)
        items = [m.to_dict() for m in store.list_metadata()]
        return {"items": items, "count": len(items)}

    def _put_credential(body: CredentialIn, _identity, conn):
        from ..datasources.credential_store import DatasourceCredentialStore
        from ..datasources.crypto import CredentialStoreError

        store = DatasourceCredentialStore(conn)
        try:
            with conn.transaction():
                meta = store.put_secret(
                    credential_id=body.credential_id,
                    name=body.name,
                    payload=body.payload,
                    kind=body.kind,
                    provider=body.provider,
                    scope=body.scope,
                    actor=_identity.label,
                )
        except CredentialStoreError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return meta.to_dict()

    @app.post("/admin/v1/credentials", status_code=201)
    def create_credential(
        body: CredentialIn, _identity=Depends(require_admin), conn=Depends(get_conn)
    ):
        return _put_credential(body, _identity, conn)

    @app.put("/admin/v1/credentials/{credential_id}")
    def rotate_credential(
        credential_id: str,
        body: CredentialIn,
        _identity=Depends(require_admin),
        conn=Depends(get_conn),
    ):
        if body.credential_id != credential_id:
            raise HTTPException(status_code=400, detail="credential_id in path and body must match")
        return _put_credential(body, _identity, conn)

    @app.get("/admin/v1/credentials/{credential_id}")
    def get_credential(
        credential_id: str, _identity=Depends(require_admin), conn=Depends(get_conn)
    ):
        from ..datasources.credential_store import DatasourceCredentialStore

        store = DatasourceCredentialStore(conn)
        meta = store.get_metadata(credential_id)
        if meta is None:
            raise HTTPException(status_code=404, detail="credential not found")
        return meta.to_dict()

    @app.delete("/admin/v1/credentials/{credential_id}")
    def delete_credential(
        credential_id: str, _identity=Depends(require_admin), conn=Depends(get_conn)
    ):
        from ..datasources.credential_store import DatasourceCredentialStore

        store = DatasourceCredentialStore(conn)
        with conn.transaction():
            ok = store.delete(credential_id)
        if not ok:
            raise HTTPException(status_code=404, detail="credential not found")
        return {"deleted": True, "credential_id": credential_id}

    @app.exception_handler(HTTPException)
    async def http_exc(_request, exc: HTTPException):
        return JSONResponse(status_code=exc.status_code, content={"error": {"message": exc.detail}})

    @app.get("/admin/v1/dataset-demands")
    def list_dataset_demands(_identity=Depends(require_admin), conn=Depends(get_conn)):
        from ..datasources.dataset_demand_store import DbDatasetDemandStore

        store = DbDatasetDemandStore(conn)
        items = [r.to_api_dict() for r in store.list()]
        return {"items": items, "count": len(items)}

    @app.get("/admin/v1/dataset-demands/status")
    def list_dataset_demand_status(_identity=Depends(require_admin), conn=Depends(get_conn)):
        # Read-only visibility: demand + last datasource run/state + latest cache window.
        sql = (
            "SELECT d.dataset_id, d.name, d.enabled, d.target_source_id, d.target_capability_id, "
            "d.refresh_interval_hours, d.aggregation_method, d.window_days, d.window_end_mode, d.window_end_date, d.frame, d.filter_definition, "
            "s.last_success_at, s.last_error_at, s.last_error, s.last_run_at, "
            "w.last_refreshed_at, w.window_start, w.window_end, w.stale, w.retired_at, w.active_ref "
            "FROM ingest.dataset_demand d "
            "LEFT JOIN ingest.datasource_state s ON s.config_id = d.target_source_id "
            "LEFT JOIN LATERAL (SELECT cw.last_refreshed_at, cw.window_start, cw.window_end, cw.stale, cw.retired_at, cw.active_ref "
            "FROM cache.dataset_window cw WHERE cw.dataset_id = d.dataset_id AND cw.source_id = d.target_source_id ORDER BY cw.updated_at DESC LIMIT 1) w ON true "
            "ORDER BY d.dataset_id, d.target_source_id"
        )
        with conn.cursor() as cur:
            cur.execute(sql)
            rows = cur.fetchall()
        items = []
        for r in rows:
            frame = r[11] or {}
            items.append({
                "dataset_id": r[0], "name": r[1], "enabled": r[2], "target_source_id": r[3], "target_capability_id": r[4],
                "refresh_interval_hours": r[5], "aggregation_method": r[6],
                "window_days": r[7], "window_end_mode": r[8], "window_end_date": r[9].isoformat() if r[9] else None,
                "frame": frame, "aggregation_window": frame,  # compat alias
                "filter_definition": r[12],
                "last_success_at": r[13].isoformat() if r[13] else None,
                "last_error_at": r[14].isoformat() if r[14] else None,
                "last_error": r[15],
                "last_run_at": r[16].isoformat() if r[16] else None,
                "last_materialized_at": r[17].isoformat() if r[17] else None,
                "last_window_start": r[18].isoformat() if r[18] else None,
                "last_window_end": r[19].isoformat() if r[19] else None,
                "stale": r[20],
                "retired_at": r[21].isoformat() if r[21] else None,
                "active_ref": r[22],
            })
        return {"items": items, "count": len(items)}

    @app.post("/admin/v1/dataset-demands/sync")
    def sync_dataset_demands(
        body: DatasetDemandSyncIn, _identity=Depends(require_admin), conn=Depends(get_conn)
    ):
        from ..datasources.config_store import DbConfigStore
        from ..datasources.dataset_demand_store import DbDatasetDemandStore
        from ..datasources.errors import ConfigError

        cfg_store = DbConfigStore(conn)
        store = DbDatasetDemandStore(conn)
        try:
            with conn.transaction():
                result = store.sync_dataset_sources(
                    dataset_id=body.dataset_id,
                    name=body.name,
                    sources=body.sources,
                    sync=body.sync,
                    config_store=cfg_store,
                    actor=_identity.label,
                )
        except ConfigError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return result

    @app.post("/admin/v1/dataset-demands", status_code=201)
    def create_dataset_demand(
        body: DatasetDemandIn, _identity=Depends(require_admin), conn=Depends(get_conn)
    ):
        from ..datasources.config_store import DbConfigStore
        from ..datasources.dataset_demand_store import DbDatasetDemandStore, validate_dataset_demand_payload
        from ..datasources.errors import ConfigError

        cfg_store = DbConfigStore(conn)
        store = DbDatasetDemandStore(conn)
        try:
            rec = validate_dataset_demand_payload(body.model_dump(), config_store=cfg_store)
        except ConfigError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        try:
            with conn.transaction():
                saved = store.upsert(rec, actor=_identity.label)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return saved.to_api_dict()

    @app.get("/admin/v1/dataset-demands/{dataset_id}")
    def get_dataset_demand(
        dataset_id: str,
        target_source_id: str | None = Query(None),
        _identity=Depends(require_admin),
        conn=Depends(get_conn),
    ):
        from ..datasources.dataset_demand_store import DbDatasetDemandStore

        store = DbDatasetDemandStore(conn)
        rec = store.get(dataset_id, target_source_id=target_source_id)
        if rec is None:
            raise HTTPException(status_code=404, detail="dataset demand not found")
        return rec.to_api_dict()

    @app.put("/admin/v1/dataset-demands/{dataset_id}")
    def put_dataset_demand(
        dataset_id: str,
        body: DatasetDemandIn,
        _identity=Depends(require_admin),
        conn=Depends(get_conn),
    ):
        if body.dataset_id != dataset_id:
            raise HTTPException(status_code=400, detail="dataset_id in path and body must match")
        from ..datasources.config_store import DbConfigStore
        from ..datasources.dataset_demand_store import DbDatasetDemandStore, validate_dataset_demand_payload
        from ..datasources.errors import ConfigError

        cfg_store = DbConfigStore(conn)
        store = DbDatasetDemandStore(conn)
        try:
            rec = validate_dataset_demand_payload(body.model_dump(), config_store=cfg_store)
        except ConfigError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        try:
            with conn.transaction():
                saved = store.upsert(rec, actor=_identity.label)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return saved.to_api_dict()

    @app.delete("/admin/v1/dataset-demands/{dataset_id}")
    def delete_dataset_demand(
        dataset_id: str,
        target_source_id: str | None = Query(None),
        _identity=Depends(require_admin),
        conn=Depends(get_conn),
    ):
        from ..datasources.dataset_demand_store import DbDatasetDemandStore

        store = DbDatasetDemandStore(conn)
        with conn.transaction():
            deleted = store.delete(dataset_id, target_source_id=target_source_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="dataset demand not found")
        return {"deleted": True, "dataset_id": dataset_id, "target_source_id": target_source_id}

    return app
