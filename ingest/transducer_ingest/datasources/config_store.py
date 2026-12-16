from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

from .config import parse_source_config
from .errors import ConfigError


def _json(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), sort_keys=True, default=str)


@dataclass
class DatasourceConfigRecord:
    config_id: str
    name: str
    enabled: bool
    endpoint_config: dict[str, Any]
    transform_config: dict[str, Any]
    metadata: dict[str, Any]
    version: int
    kind: str = "instance"
    template_id: str | None = None
    instance_bindings: dict[str, Any] | None = None
    instance_overrides: dict[str, Any] | None = None
    created_at: str | None = None
    updated_at: str | None = None
    updated_by: str | None = None

    def to_source_dict(self) -> dict[str, Any]:
        meta = dict(self.metadata or {})
        source_meta = meta.get("source") if isinstance(meta.get("source"), dict) else {}
        source: dict[str, Any] = {
            "id": self.config_id,
            "name": self.name,
            "enabled": self.enabled,
            "kind": self.kind or "instance",
            "template_id": self.template_id,
            "instance_bindings": self.instance_bindings or {},
            "instance_overrides": self.instance_overrides or {},
        }
        # Preserve v2/catalog metadata when present.
        for k in ("api_name", "owner", "description", "tags", "metadata"):
            if k in source_meta:
                source[k] = source_meta[k]
            elif k in meta and k != "source":
                source[k] = meta[k]
        # Carry template instance-form schema from top-level metadata when present.
        source_meta_dict = source.get("metadata") if isinstance(source.get("metadata"), dict) else {}
        carried = dict(source_meta_dict)
        for k in ("instance_form", "require_instance_form"):
            if k in meta and k not in carried:
                carried[k] = meta[k]
        if carried:
            source["metadata"] = carried
        return {
            "version": int(self.version or 1),
            "source": source,
            "endpoint": self.endpoint_config,
            "transform": self.transform_config,
            "metadata": meta,
        }

    def to_api_dict(self) -> dict[str, Any]:
        return {
            "config_id": self.config_id,
            "name": self.name,
            "enabled": self.enabled,
            "kind": self.kind or "instance",
            "template_id": self.template_id,
            "endpoint_config": self.endpoint_config,
            "transform_config": self.transform_config,
            "metadata": self.metadata,
            "instance_bindings": self.instance_bindings or {},
            "instance_overrides": self.instance_overrides or {},
            "version": self.version,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "updated_by": self.updated_by,
        }


class ConfigStore(Protocol):
    def list(self, *, kind: str | None = None) -> list[DatasourceConfigRecord]: ...
    def get(self, config_id: str) -> DatasourceConfigRecord | None:
        with self.conn.cursor() as cur:
            cur.execute(
                """
                SELECT config_id, name, enabled, endpoint_config, transform_config, metadata,
                       version, kind, template_id, instance_bindings, instance_overrides,
                       created_at, updated_at, updated_by
                  FROM ingest.datasource_config
                 WHERE config_id = %s
                """,
                (config_id,),
            )
            row = cur.fetchone()
        return self._row(row) if row else None

    def _template_for(self, record: DatasourceConfigRecord) -> dict[str, Any] | None:
        if (record.kind or "instance") != "instance" or not record.template_id:
            return None
        tpl = self.get(record.template_id)
        if tpl is None:
            raise ConfigError(f"template_id {record.template_id!r} was not found", field="template_id")
        if (tpl.kind or "instance") != "template":
            raise ConfigError("template_id must reference a config with kind='template'", field="template_id")
        return tpl.to_source_dict()

    def resolve_source_dict(self, record: DatasourceConfigRecord) -> dict[str, Any]:
        """Return resolved effective source dict (templates normalize; instances merge template+bindings)."""
        return resolve_source_config(record.to_source_dict(), path=f"db:{record.config_id}", template=self._template_for(record))

    def parse_record(self, record: DatasourceConfigRecord, *, require_runnable: bool = False):
        return parse_source_config(
            record.to_source_dict(),
            path=f"db:{record.config_id}",
            template=self._template_for(record),
            require_runnable=require_runnable,
        )

    def create(
        self, record: DatasourceConfigRecord, *, actor: str | None = None
    ) -> DatasourceConfigRecord: ...
    def update(
        self,
        record: DatasourceConfigRecord,
        *,
        actor: str | None = None,
        expected_version: int | None = None,
    ) -> DatasourceConfigRecord: ...
    def delete(self, config_id: str) -> bool: ...


class DbConfigStore:
    def __init__(self, conn: Any):
        self.conn = conn

    def _row(self, row: tuple[Any, ...]) -> DatasourceConfigRecord:
        return DatasourceConfigRecord(
            config_id=str(row[0]),
            name=str(row[1]),
            enabled=bool(row[2]),
            endpoint_config=row[3] if isinstance(row[3], dict) else json.loads(row[3]),
            transform_config=row[4] if isinstance(row[4], dict) else json.loads(row[4]),
            metadata=row[5] if isinstance(row[5], dict) else json.loads(row[5] or "{}"),
            version=int(row[6]),
            kind=str(row[7] or "instance"),
            template_id=row[8],
            instance_bindings=row[9] if isinstance(row[9], dict) else json.loads(row[9] or "{}"),
            instance_overrides=row[10] if isinstance(row[10], dict) else json.loads(row[10] or "{}"),
            created_at=row[11].isoformat() if row[11] else None,
            updated_at=row[12].isoformat() if row[12] else None,
            updated_by=row[13],
        )

    def list(self, *, kind: str | None = None) -> list[DatasourceConfigRecord]:
        where = ""
        params: list[Any] = []
        if kind:
            if kind not in {"template", "instance"}:
                raise ConfigError("kind filter must be 'template' or 'instance'")
            where = "WHERE kind = %s"
            params.append(kind)
        with self.conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT config_id, name, enabled, endpoint_config, transform_config, metadata,
                       version, kind, template_id, instance_bindings, instance_overrides,
                       created_at, updated_at, updated_by
                  FROM ingest.datasource_config
                  {where}
                 ORDER BY config_id
                """,
                tuple(params),
            )
            return [self._row(r) for r in cur.fetchall()]

    def get(self, config_id: str) -> DatasourceConfigRecord | None:
        with self.conn.cursor() as cur:
            cur.execute(
                """
                SELECT config_id, name, enabled, endpoint_config, transform_config, metadata,
                       version, kind, template_id, instance_bindings, instance_overrides,
                       created_at, updated_at, updated_by
                  FROM ingest.datasource_config
                 WHERE config_id = %s
                """,
                (config_id,),
            )
            row = cur.fetchone()
        return self._row(row) if row else None

    def create(
        self, record: DatasourceConfigRecord, *, actor: str | None = None
    ) -> DatasourceConfigRecord:
        self._validate(record)
        now = datetime.now(UTC)
        with self.conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO ingest.datasource_config
                    (config_id, name, enabled, kind, template_id, endpoint_config, transform_config, metadata,
                     instance_bindings, instance_overrides, version, created_at, updated_at, updated_by)
                VALUES (%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb,%s::jsonb,%s::jsonb,%s::jsonb,1,%s,%s,%s)
                RETURNING config_id, name, enabled, endpoint_config, transform_config, metadata,
                          version, kind, template_id, instance_bindings, instance_overrides,
                          created_at, updated_at, updated_by
                """,
                (
                    record.config_id,
                    record.name,
                    record.enabled,
                    record.kind or "instance",
                    record.template_id,
                    _json(record.endpoint_config),
                    _json(record.transform_config),
                    _json(record.metadata or {}),
                    _json(record.instance_bindings or {}),
                    _json(record.instance_overrides or {}),
                    now,
                    now,
                    actor,
                ),
            )
            row = cur.fetchone()
            cur.execute(
                """
                INSERT INTO ingest.datasource_state (config_id, updated_at)
                VALUES (%s, %s)
                ON CONFLICT (config_id) DO NOTHING
                """,
                (record.config_id, now),
            )
        if row is None:
            raise ConfigError("failed to create datasource config")
        return self._row(row)

    def update(
        self,
        record: DatasourceConfigRecord,
        *,
        actor: str | None = None,
        expected_version: int | None = None,
    ) -> DatasourceConfigRecord:
        self._validate(record)
        now = datetime.now(UTC)
        with self.conn.cursor() as cur:
            if expected_version is not None:
                cur.execute(
                    """
                    UPDATE ingest.datasource_config
                       SET name=%s, enabled=%s, kind=%s, template_id=%s,
                           endpoint_config=%s::jsonb, transform_config=%s::jsonb,
                           metadata=%s::jsonb, instance_bindings=%s::jsonb, instance_overrides=%s::jsonb,
                           version=version+1, updated_at=%s, updated_by=%s
                     WHERE config_id=%s AND version=%s
                 RETURNING config_id, name, enabled, endpoint_config, transform_config, metadata,
                           version, kind, template_id, instance_bindings, instance_overrides,
                           created_at, updated_at, updated_by
                    """,
                    (
                        record.name,
                        record.enabled,
                        record.kind or "instance",
                        record.template_id,
                        _json(record.endpoint_config),
                        _json(record.transform_config),
                        _json(record.metadata or {}),
                        _json(record.instance_bindings or {}),
                        _json(record.instance_overrides or {}),
                        now,
                        actor,
                        record.config_id,
                        expected_version,
                    ),
                )
            else:
                cur.execute(
                    """
                    UPDATE ingest.datasource_config
                       SET name=%s, enabled=%s, kind=%s, template_id=%s,
                           endpoint_config=%s::jsonb, transform_config=%s::jsonb,
                           metadata=%s::jsonb, instance_bindings=%s::jsonb, instance_overrides=%s::jsonb,
                           version=version+1, updated_at=%s, updated_by=%s
                     WHERE config_id=%s
                 RETURNING config_id, name, enabled, endpoint_config, transform_config, metadata,
                           version, kind, template_id, instance_bindings, instance_overrides,
                           created_at, updated_at, updated_by
                    """,
                    (
                        record.name,
                        record.enabled,
                        record.kind or "instance",
                        record.template_id,
                        _json(record.endpoint_config),
                        _json(record.transform_config),
                        _json(record.metadata or {}),
                        _json(record.instance_bindings or {}),
                        _json(record.instance_overrides or {}),
                        now,
                        actor,
                        record.config_id,
                    ),
                )
            row = cur.fetchone()
        if row is None:
            # distinguish not found vs version conflict
            existing = self.get(record.config_id)
            if existing is None:
                raise ConfigError(
                    f"datasource config not found: {record.config_id}", field="config_id"
                )
            raise ConfigError(
                "version conflict for "
                f"{record.config_id}: expected {expected_version}, current {existing.version}",
                field="version",
            )
        return self._row(row)

    def delete(self, config_id: str) -> bool:
        with self.conn.cursor() as cur:
            cur.execute("DELETE FROM ingest.datasource_config WHERE config_id=%s", (config_id,))
            return cur.rowcount > 0

    def get_status(self, config_id: str) -> dict[str, Any] | None:
        with self.conn.cursor() as cur:
            cur.execute(
                """
                SELECT config_id, cursor_state, last_run_at, last_success_at, last_error_at,
                       last_error, last_test_at, last_test_ok, last_test_summary,
                       last_payload_sha256, last_rows_fetched, last_records_loaded,
                       last_duration_ms, updated_at
                  FROM ingest.datasource_state
                 WHERE config_id=%s
                """,
                (config_id,),
            )
            row = cur.fetchone()
        if not row:
            return None
        return {
            "config_id": row[0],
            "cursor_state": row[1] if isinstance(row[1], dict) else json.loads(row[1] or "{}"),
            "last_run_at": row[2].isoformat() if row[2] else None,
            "last_success_at": row[3].isoformat() if row[3] else None,
            "last_error_at": row[4].isoformat() if row[4] else None,
            "last_error": row[5],
            "last_test_at": row[6].isoformat() if row[6] else None,
            "last_test_ok": row[7],
            "last_test_summary": row[8] if isinstance(row[8], dict) else json.loads(row[8] or "{}"),
            "last_payload_sha256": row[9],
            "last_rows_fetched": row[10],
            "last_records_loaded": row[11],
            "last_duration_ms": row[12],
            "updated_at": row[13].isoformat() if row[13] else None,
        }

    def record_test(self, config_id: str, *, ok: bool, summary: dict[str, Any]) -> None:
        now = datetime.now(UTC)
        with self.conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO ingest.datasource_state
                    (config_id, last_test_at, last_test_ok, last_test_summary, updated_at)
                VALUES (%s,%s,%s,%s::jsonb,%s)
                ON CONFLICT (config_id) DO UPDATE SET
                    last_test_at=EXCLUDED.last_test_at,
                    last_test_ok=EXCLUDED.last_test_ok,
                    last_test_summary=EXCLUDED.last_test_summary,
                    updated_at=EXCLUDED.updated_at
                """,
                (config_id, now, ok, _json(summary), now),
            )

    def list_runs(self, config_id: str, *, limit: int = 50) -> list[dict[str, Any]]:
        with self.conn.cursor() as cur:
            cur.execute(
                """
                SELECT run_id, config_id, status, trigger_source, started_at, finished_at,
                       duration_ms, payload_sha256, rows_fetched, records_loaded, warnings_count,
                       cursor_state, summary, error
                  FROM ingest.datasource_run
                 WHERE config_id=%s
                 ORDER BY started_at DESC
                 LIMIT %s
                """,
                (config_id, limit),
            )
            rows = cur.fetchall()
        out = []
        for r in rows:
            out.append(
                {
                    "run_id": int(r[0]),
                    "config_id": r[1],
                    "status": r[2],
                    "trigger_source": r[3],
                    "started_at": r[4].isoformat() if r[4] else None,
                    "finished_at": r[5].isoformat() if r[5] else None,
                    "duration_ms": r[6],
                    "payload_sha256": r[7],
                    "rows_fetched": r[8],
                    "records_loaded": r[9],
                    "warnings_count": r[10],
                    "cursor_state": r[11] if isinstance(r[11], dict) else json.loads(r[11] or "{}"),
                    "summary": r[12] if isinstance(r[12], dict) else json.loads(r[12] or "{}"),
                    "error": r[13],
                }
            )
        return out

    def _validate(self, record: DatasourceConfigRecord) -> None:
        # Validate by parsing into SourceConfig (ensures endpoint/transform shape and refs)
        template = None
        if record.kind == "instance" and record.template_id:
            template_rec = self.get(record.template_id)
            if template_rec is None:
                raise ConfigError(f"template_id {record.template_id!r} was not found")
            if template_rec.kind != "template":
                raise ConfigError("template_id must reference a config with kind='template'")
            template = template_rec.to_source_dict()
        parse_source_config(record.to_source_dict(), path=f"db:{record.config_id}", template=template)
