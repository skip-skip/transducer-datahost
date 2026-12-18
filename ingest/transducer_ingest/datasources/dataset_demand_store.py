from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

from .config import parse_source_config
from .config_store import DatasourceConfigRecord
from .errors import ConfigError

ALLOWED_AGGREGATION_METHODS = frozenset({"mean", "min", "max", "count", "sum", "latest", "none"})
ALLOWED_AGGREGATION_WINDOW_UNITS = frozenset({"minute", "hour", "day"})
ALLOWED_FILTER_OPS = frozenset({"eq", "ne", "in", "not_in", "gt", "gte", "lt", "lte", "between", "contains"})
# Canonical downstream filter fields (schema-facing). These map to observation/query semantics.
CANONICAL_FILTER_FIELDS = frozenset(
    {
        "observed_at",
        "location_code",
        "parameter",
        "unit",
        "value",
        "value_text",
        "detection_flag",
        "reporting_limit",
        "quality_flag",
        "method_code",
        "source_type",
        "source_event_key",
        "source_record_key",
        "observation_key",
    }
)


def _json(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), sort_keys=True, default=str)


def _expect_str(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{field} must be a non-empty string", field=field)
    return value.strip()


def _expect_bool(value: Any, field: str) -> bool:
    if not isinstance(value, bool):
        raise ConfigError(f"{field} must be a boolean", field=field)
    return value


def _expect_int(value: Any, field: str, *, min_value: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{field} must be an integer", field=field)
    if min_value is not None and value < min_value:
        raise ConfigError(f"{field} must be >= {min_value}", field=field)
    return value


def _expect_dict(value: Any, field: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ConfigError(f"{field} must be an object", field=field)
    return value


def _expect_list(value: Any, field: str) -> list[Any]:
    if not isinstance(value, list):
        raise ConfigError(f"{field} must be a list", field=field)
    return value


def validate_aggregation_window(raw: Any) -> dict[str, Any]:
    data = _expect_dict(raw, "aggregation_window")
    size = _expect_int(data.get("size"), "aggregation_window.size", min_value=1)
    unit = _expect_str(data.get("unit"), "aggregation_window.unit")
    if unit not in ALLOWED_AGGREGATION_WINDOW_UNITS:
        raise ConfigError(
            f"aggregation_window.unit must be one of {sorted(ALLOWED_AGGREGATION_WINDOW_UNITS)}",
            field="aggregation_window.unit",
        )
    out = {"size": size, "unit": unit}
    if "align" in data and data["align"] is not None:
        out["align"] = _expect_str(data["align"], "aggregation_window.align")
    return out


def validate_filter_definition(raw: Any) -> list[dict[str, Any]]:
    items = _expect_list(raw, "filter_definition")
    out: list[dict[str, Any]] = []
    for i, item in enumerate(items):
        f = f"filter_definition[{i}]"
        obj = _expect_dict(item, f)
        field = _expect_str(obj.get("field"), f"{f}.field")
        if field not in CANONICAL_FILTER_FIELDS:
            raise ConfigError(
                f"{f}.field must be a canonical field ({sorted(CANONICAL_FILTER_FIELDS)})",
                field=f"{f}.field",
            )
        op = _expect_str(obj.get("op"), f"{f}.op")
        if op not in ALLOWED_FILTER_OPS:
            raise ConfigError(
                f"{f}.op must be one of {sorted(ALLOWED_FILTER_OPS)}", field=f"{f}.op"
            )
        if "value" not in obj and op not in {"eq", "ne"}:
            # allow explicit null checks? keep simple for now
            pass
        if "value" not in obj:
            raise ConfigError(f"{f}.value is required", field=f"{f}.value")
        value = obj["value"]
        if op in {"in", "not_in"} and not isinstance(value, list):
            raise ConfigError(f"{f}.value must be a list for op {op}", field=f"{f}.value")
        if op == "between":
            if not isinstance(value, list) or len(value) != 2:
                raise ConfigError(f"{f}.value must be a 2-item list for between", field=f"{f}.value")
        out.append({"field": field, "op": op, "value": value})
    return out


@dataclass
class DatasetDemandRecord:
    dataset_id: str
    name: str
    enabled: bool
    owner: str | None
    description: str | None
    tags: dict[str, Any]
    target_source_id: str
    target_capability_id: str
    refresh_interval_hours: int
    aggregation_method: str
    aggregation_window: dict[str, Any]
    filter_definition: list[dict[str, Any]]
    freshness_policy: dict[str, Any]
    retention_policy: dict[str, Any]
    metadata: dict[str, Any]
    created_at: str | None = None
    updated_at: str | None = None
    created_by: str | None = None
    updated_by: str | None = None

    @property
    def demand_key(self) -> str:
        return f"{self.dataset_id}::{self.target_source_id}"

    def to_api_dict(self) -> dict[str, Any]:
        return {
            "dataset_id": self.dataset_id,
            "name": self.name,
            "enabled": self.enabled,
            "owner": self.owner,
            "description": self.description,
            "tags": self.tags,
            "target_source_id": self.target_source_id,
            "target_capability_id": self.target_capability_id,
            "refresh_interval_hours": self.refresh_interval_hours,
            "aggregation_method": self.aggregation_method,
            "aggregation_window": self.aggregation_window,
            "filter_definition": self.filter_definition,
            "freshness_policy": self.freshness_policy,
            "retention_policy": self.retention_policy,
            "metadata": self.metadata,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "created_by": self.created_by,
            "updated_by": self.updated_by,
        }


def validate_dataset_demand_payload(
    payload: dict[str, Any], *, config_store: Any | None = None
) -> DatasetDemandRecord:
    dataset_id = _expect_str(payload.get("dataset_id"), "dataset_id")
    name = _expect_str(payload.get("name"), "name")
    enabled = _expect_bool(payload.get("enabled", True), "enabled")
    owner = payload.get("owner")
    owner = _expect_str(owner, "owner") if owner is not None else None
    description = payload.get("description")
    description = _expect_str(description, "description") if description is not None else None
    tags = _expect_dict(payload.get("tags", {}), "tags")
    target_source_id = _expect_str(payload.get("target_source_id"), "target_source_id")
    target_capability_id = _expect_str(payload.get("target_capability_id"), "target_capability_id")
    refresh_interval_hours = _expect_int(
        payload.get("refresh_interval_hours"), "refresh_interval_hours", min_value=1
    )
    aggregation_method = _expect_str(payload.get("aggregation_method"), "aggregation_method")
    if aggregation_method not in ALLOWED_AGGREGATION_METHODS:
        raise ConfigError(
            f"aggregation_method must be one of {sorted(ALLOWED_AGGREGATION_METHODS)}",
            field="aggregation_method",
        )
    aggregation_window = validate_aggregation_window(payload.get("aggregation_window"))
    filter_definition = validate_filter_definition(payload.get("filter_definition", []))
    freshness_policy = _expect_dict(payload.get("freshness_policy", {}), "freshness_policy")
    retention_policy = _expect_dict(payload.get("retention_policy", {}), "retention_policy")
    metadata = _expect_dict(payload.get("metadata", {}), "metadata")

    if config_store is not None:
        cfg = config_store.get(target_source_id)
        if cfg is None:
            raise ConfigError(
                f"target_source_id {target_source_id!r} does not exist", field="target_source_id"
            )
        if not cfg.enabled:
            raise ConfigError(
                f"target_source_id {target_source_id!r} is disabled", field="target_source_id"
            )
        source = parse_source_config(cfg.to_source_dict(), path=f"db:{cfg.config_id}")
        caps = {c.id: c for c in source.endpoint.capabilities}
        if target_capability_id not in caps:
            raise ConfigError(
                f"target_capability_id {target_capability_id!r} not found for source {target_source_id!r}",
                field="target_capability_id",
            )
        cap = caps[target_capability_id]
        if not cap.enabled:
            raise ConfigError("target capability is disabled", field="target_capability_id")
        if cap.kind == "push_receive":
            raise ConfigError(
                "push_receive capabilities cannot be used for demand-scheduled pulls",
                field="target_capability_id",
            )

    return DatasetDemandRecord(
        dataset_id=dataset_id,
        name=name,
        enabled=enabled,
        owner=owner,
        description=description,
        tags=tags,
        target_source_id=target_source_id,
        target_capability_id=target_capability_id,
        refresh_interval_hours=refresh_interval_hours,
        aggregation_method=aggregation_method,
        aggregation_window=aggregation_window,
        filter_definition=filter_definition,
        freshness_policy=freshness_policy,
        retention_policy=retention_policy,
        metadata=metadata,
    )


class DatasetDemandStore(Protocol):
    def list(self) -> list[DatasetDemandRecord]: ...
    def get(self, dataset_id: str) -> DatasetDemandRecord | None: ...
    def upsert(self, rec: DatasetDemandRecord, *, actor: str | None = None) -> DatasetDemandRecord: ...
    def delete(self, dataset_id: str) -> bool: ...


def default_capability_for_source(cfg) -> str | None:
    source = parse_source_config(cfg.to_source_dict(), path=f"db:{cfg.config_id}")
    caps = [c for c in source.endpoint.capabilities if c.enabled and c.kind != "push_receive"]
    if not caps:
        return None
    preferred_kinds = ("pull_window", "get_latest", "pull_discrete")
    for kind in preferred_kinds:
        for cap in caps:
            if cap.kind == kind and not cap.side_effects:
                return cap.id
    for cap in caps:
        if not cap.side_effects:
            return cap.id
    return caps[0].id


class DbDatasetDemandStore:
    def __init__(self, conn):  # psycopg connection
        self.conn = conn

    def _row_to_record(self, row) -> DatasetDemandRecord:
        return DatasetDemandRecord(
            dataset_id=row[0],
            name=row[1],
            enabled=row[2],
            owner=row[3],
            description=row[4],
            tags=row[5] or {},
            target_source_id=row[6],
            target_capability_id=row[7],
            refresh_interval_hours=row[8],
            aggregation_method=row[9],
            aggregation_window=row[10] or {},
            filter_definition=row[11] or [],
            freshness_policy=row[12] or {},
            retention_policy=row[13] or {},
            metadata=row[14] or {},
            created_at=row[15].isoformat() if row[15] else None,
            updated_at=row[16].isoformat() if row[16] else None,
            created_by=row[17],
            updated_by=row[18],
        )

    _SELECT = """
                SELECT dataset_id, name, enabled, owner, description, tags, target_source_id,
                       target_capability_id, refresh_interval_hours, aggregation_method,
                       aggregation_window, filter_definition, freshness_policy, retention_policy,
                       metadata, created_at, updated_at, created_by, updated_by
                FROM ingest.dataset_demand
    """

    def list(self) -> list[DatasetDemandRecord]:
        with self.conn.cursor() as cur:
            cur.execute(self._SELECT + " ORDER BY dataset_id, target_source_id")
            return [self._row_to_record(r) for r in cur.fetchall()]

    def list_for_dataset(self, dataset_id: str) -> list[DatasetDemandRecord]:
        with self.conn.cursor() as cur:
            cur.execute(self._SELECT + " WHERE dataset_id=%s ORDER BY target_source_id", (dataset_id,))
            return [self._row_to_record(r) for r in cur.fetchall()]

    def get(self, dataset_id: str, target_source_id: str | None = None) -> DatasetDemandRecord | None:
        with self.conn.cursor() as cur:
            if target_source_id is None:
                cur.execute(self._SELECT + " WHERE dataset_id=%s ORDER BY target_source_id LIMIT 1", (dataset_id,))
            else:
                cur.execute(self._SELECT + " WHERE dataset_id=%s AND target_source_id=%s", (dataset_id, target_source_id))
            row = cur.fetchone()
            return self._row_to_record(row) if row else None

    def upsert(self, rec: DatasetDemandRecord, *, actor: str | None = None) -> DatasetDemandRecord:
        now = datetime.now(UTC)
        with self.conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO ingest.dataset_demand (
                    dataset_id, name, enabled, owner, description, tags, target_source_id,
                    target_capability_id, refresh_interval_hours, aggregation_method,
                    aggregation_window, filter_definition, freshness_policy, retention_policy,
                    metadata, created_at, updated_at, created_by, updated_by
                ) VALUES (
                    %s,%s,%s,%s,%s,%s::jsonb,%s,%s,%s,%s,%s::jsonb,%s::jsonb,%s::jsonb,%s::jsonb,%s::jsonb,%s,%s,%s,%s
                )
                ON CONFLICT (dataset_id, target_source_id) DO UPDATE SET
                    name=EXCLUDED.name,
                    enabled=EXCLUDED.enabled,
                    owner=EXCLUDED.owner,
                    description=EXCLUDED.description,
                    tags=EXCLUDED.tags,
                    target_capability_id=EXCLUDED.target_capability_id,
                    refresh_interval_hours=EXCLUDED.refresh_interval_hours,
                    aggregation_method=EXCLUDED.aggregation_method,
                    aggregation_window=EXCLUDED.aggregation_window,
                    filter_definition=EXCLUDED.filter_definition,
                    freshness_policy=EXCLUDED.freshness_policy,
                    retention_policy=EXCLUDED.retention_policy,
                    metadata=EXCLUDED.metadata,
                    updated_at=EXCLUDED.updated_at,
                    updated_by=EXCLUDED.updated_by
                RETURNING dataset_id, name, enabled, owner, description, tags, target_source_id,
                          target_capability_id, refresh_interval_hours, aggregation_method,
                          aggregation_window, filter_definition, freshness_policy, retention_policy,
                          metadata, created_at, updated_at, created_by, updated_by
                """,
                (
                    rec.dataset_id,
                    rec.name,
                    rec.enabled,
                    rec.owner,
                    rec.description,
                    _json(rec.tags),
                    rec.target_source_id,
                    rec.target_capability_id,
                    rec.refresh_interval_hours,
                    rec.aggregation_method,
                    _json(rec.aggregation_window),
                    _json(rec.filter_definition),
                    _json(rec.freshness_policy),
                    _json(rec.retention_policy),
                    _json(rec.metadata),
                    now,
                    now,
                    actor,
                    actor,
                ),
            )
            return self._row_to_record(cur.fetchone())

    def delete(self, dataset_id: str, target_source_id: str | None = None) -> bool:
        with self.conn.cursor() as cur:
            if target_source_id is None:
                cur.execute("DELETE FROM ingest.dataset_demand WHERE dataset_id=%s", (dataset_id,))
            else:
                cur.execute("DELETE FROM ingest.dataset_demand WHERE dataset_id=%s AND target_source_id=%s", (dataset_id, target_source_id))
            return cur.rowcount > 0

    def sync_dataset_sources(self, *, dataset_id: str, name: str, sources: list[str], sync: dict[str, Any], config_store: Any, actor: str | None = None) -> dict[str, Any]:
        dataset_id = _expect_str(dataset_id, 'dataset_id')
        name = _expect_str(name, 'name')
        if not isinstance(sources, list):
            raise ConfigError('sources must be a list', field='sources')
        norm_sources: list[str] = []
        seen: set[str] = set()
        for i, item in enumerate(sources):
            sid = _expect_str(item, f'sources[{i}]')
            if sid in seen:
                continue
            seen.add(sid)
            norm_sources.append(sid)
        sync = _expect_dict(sync, 'sync')
        enabled = _expect_bool(sync.get('enabled', True), 'sync.enabled')
        refresh_interval_hours = _expect_int(sync.get('refresh_interval_hours', 1), 'sync.refresh_interval_hours', min_value=1)
        aggregation_method = _expect_str(sync.get('aggregation_method', 'mean'), 'sync.aggregation_method')
        if aggregation_method not in ALLOWED_AGGREGATION_METHODS:
            raise ConfigError(f"aggregation_method must be one of {sorted(ALLOWED_AGGREGATION_METHODS)}", field='sync.aggregation_method')
        aggregation_window = validate_aggregation_window(sync.get('aggregation_window', {'size':1,'unit':'hour'}))

        upserted: list[dict[str, Any]] = []
        for source_id in norm_sources:
            cfg = config_store.get(source_id)
            if cfg is None:
                raise ConfigError(f'target_source_id {source_id!r} does not exist', field='sources')
            if (cfg.kind or 'instance') != 'instance':
                raise ConfigError(f'target_source_id {source_id!r} is not a runnable instance', field='sources')
            if not cfg.enabled:
                raise ConfigError(f'target_source_id {source_id!r} is disabled', field='sources')
            capability_id = default_capability_for_source(cfg)
            if not capability_id:
                raise ConfigError(f'no suitable capability found for source {source_id!r}', field='sources')
            rec = validate_dataset_demand_payload({
                'dataset_id': dataset_id,
                'name': name,
                'enabled': enabled,
                'tags': {'managed_by': 'dataset_sync'},
                'target_source_id': source_id,
                'target_capability_id': capability_id,
                'refresh_interval_hours': refresh_interval_hours,
                'aggregation_method': aggregation_method,
                'aggregation_window': aggregation_window,
                'filter_definition': [],
                'freshness_policy': {},
                'retention_policy': {},
                'metadata': {'managed_by': 'dataset_sync'},
            }, config_store=config_store)
            saved = self.upsert(rec, actor=actor)
            upserted.append(saved.to_api_dict())

        with self.conn.cursor() as cur:
            if norm_sources:
                cur.execute(
                    "DELETE FROM ingest.dataset_demand WHERE dataset_id=%s AND NOT (target_source_id = ANY(%s))",
                    (dataset_id, norm_sources),
                )
            else:
                cur.execute("DELETE FROM ingest.dataset_demand WHERE dataset_id=%s", (dataset_id,))
            deleted = cur.rowcount
        return {'dataset_id': dataset_id, 'upserted': upserted, 'deleted_count': int(deleted), 'source_count': len(norm_sources)}
