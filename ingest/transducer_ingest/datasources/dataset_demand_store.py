from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

from .config import parse_source_config, resolve_source_config
from .config_store import DatasourceConfigRecord
from .errors import ConfigError

ALLOWED_AGGREGATION_METHODS = frozenset({"mean", "min", "max", "count", "sum", "latest", "none"})
ALLOWED_FRAME_UNITS = frozenset({"minute", "hour", "day"})
ALLOWED_WINDOW_END_MODES = frozenset({"today", "fixed_date"})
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


def validate_frame(raw: Any, *, field: str = "frame") -> dict[str, Any]:
    # Compat: legacy key aggregation_window is accepted by callers as frame.
    data = _expect_dict(raw, field)
    size = _expect_int(data.get("size"), f"{field}.size", min_value=1)
    unit = _expect_str(data.get("unit"), f"{field}.unit").lower()
    if unit not in ALLOWED_FRAME_UNITS:
        raise ConfigError(
            f"{field}.unit must be one of {sorted(ALLOWED_FRAME_UNITS)}",
            field=f"{field}.unit",
        )
    out = {"size": size, "unit": unit}
    if "align" in data and data["align"] is not None:
        out["align"] = _expect_str(data["align"], f"{field}.align")
    return out


def validate_aggregation_window(raw: Any) -> dict[str, Any]:
    # Legacy alias used by older callers/tests.
    return validate_frame(raw, field="aggregation_window")


def validate_window_spec(payload: dict[str, Any], *, prefix: str = "") -> dict[str, Any]:
    p = f"{prefix}." if prefix else ""
    # Compat defaults for older callers.
    window_days = _expect_int(payload.get("window_days", 1), f"{p}window_days", min_value=1)
    mode = _expect_str(payload.get("window_end_mode", "today"), f"{p}window_end_mode").lower()
    if mode not in ALLOWED_WINDOW_END_MODES:
        raise ConfigError(
            f"{p}window_end_mode must be one of {sorted(ALLOWED_WINDOW_END_MODES)}",
            field=f"{p}window_end_mode",
        )
    raw_date = payload.get("window_end_date", None)
    if mode == "fixed_date":
        if raw_date is None:
            raise ConfigError(f"{p}window_end_date is required when window_end_mode='fixed_date'", field=f"{p}window_end_date")
        if not isinstance(raw_date, str) or not raw_date.strip():
            raise ConfigError(f"{p}window_end_date must be a YYYY-MM-DD string", field=f"{p}window_end_date")
        s = raw_date.strip()
        try:
            # Validate canonical date.
            from datetime import date
            date.fromisoformat(s)
        except Exception as exc:
            raise ConfigError(f"{p}window_end_date must be a valid YYYY-MM-DD date", field=f"{p}window_end_date") from exc
        window_end_date = s
    else:
        # today/sliding mode ignores/forbids fixed date to keep spec canonical.
        if raw_date not in (None, ""):
            raise ConfigError(f"{p}window_end_date is only valid when window_end_mode='fixed_date'", field=f"{p}window_end_date")
        window_end_date = None
    return {"window_days": window_days, "window_end_mode": mode, "window_end_date": window_end_date}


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


@dataclass(init=False)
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
    window_days: int
    window_end_mode: str
    window_end_date: str | None
    frame: dict[str, Any]
    filter_definition: list[dict[str, Any]]
    freshness_policy: dict[str, Any]
    retention_policy: dict[str, Any]
    metadata: dict[str, Any]
    created_at: str | None = None
    updated_at: str | None = None
    created_by: str | None = None
    updated_by: str | None = None

    def __init__(
        self,
        *,
        dataset_id: str,
        name: str,
        enabled: bool,
        owner: str | None,
        description: str | None,
        tags: dict[str, Any],
        target_source_id: str,
        target_capability_id: str,
        refresh_interval_hours: int,
        aggregation_method: str,
        window_days: int = 1,
        window_end_mode: str = "today",
        window_end_date: str | None = None,
        frame: dict[str, Any] | None = None,
        filter_definition: list[dict[str, Any]] | None = None,
        freshness_policy: dict[str, Any] | None = None,
        retention_policy: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
        created_at: str | None = None,
        updated_at: str | None = None,
        created_by: str | None = None,
        updated_by: str | None = None,
        aggregation_window: dict[str, Any] | None = None,
    ) -> None:
        # Compat: legacy constructor key (aggregation_window) meant frame.
        if frame is None:
            frame = aggregation_window if aggregation_window is not None else {"size": 1, "unit": "hour"}
        self.dataset_id = dataset_id
        self.name = name
        self.enabled = enabled
        self.owner = owner
        self.description = description
        self.tags = tags or {}
        self.target_source_id = target_source_id
        self.target_capability_id = target_capability_id
        self.refresh_interval_hours = refresh_interval_hours
        self.aggregation_method = aggregation_method
        self.window_days = window_days
        self.window_end_mode = window_end_mode
        self.window_end_date = window_end_date
        self.frame = frame
        self.filter_definition = filter_definition or []
        self.freshness_policy = freshness_policy or {}
        self.retention_policy = retention_policy or {}
        self.metadata = metadata or {}
        self.created_at = created_at
        self.updated_at = updated_at
        self.created_by = created_by
        self.updated_by = updated_by

    @property
    def aggregation_window(self) -> dict[str, Any]:
        # Back-compat alias: legacy name referred to frame semantics.
        return self.frame

    @property
    def window_spec(self) -> dict[str, Any]:
        return {
            "window_days": self.window_days,
            "window_end_mode": self.window_end_mode,
            "window_end_date": self.window_end_date,
        }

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
            # window spec
            "window_days": self.window_days,
            "window_end_mode": self.window_end_mode,
            "window_end_date": self.window_end_date,
            # frame (canonical) + legacy alias
            "frame": self.frame,
            "aggregation_window": self.frame,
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
    window = validate_window_spec(payload)
    # Compat: accept legacy aggregation_window as frame.
    frame_field = "frame"
    frame_raw = payload.get("frame", None)
    if frame_raw is None:
        frame_raw = payload.get("aggregation_window", None)
        frame_field = "aggregation_window"
    if frame_raw is None:
        frame_raw = {"size": 1, "unit": "hour"}
    frame = validate_frame(frame_raw, field=frame_field)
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
        source = _parse_cfg_record(cfg, config_store=config_store, require_runnable=True)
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
        window_days=window["window_days"],
        window_end_mode=window["window_end_mode"],
        window_end_date=window["window_end_date"],
        frame=frame,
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


def _parse_cfg_record(cfg: Any, *, config_store: Any | None = None, require_runnable: bool = True):
    # DbConfigStore/Fake stores may provide template-aware parse_record().
    parse_record = getattr(config_store, "parse_record", None) if config_store is not None else None
    if callable(parse_record):
        return parse_record(cfg, require_runnable=require_runnable)

    template = None
    template_id = getattr(cfg, "template_id", None)
    kind = getattr(cfg, "kind", "instance")
    if kind == "instance" and template_id and config_store is not None:
        tpl = config_store.get(template_id)
        if tpl is None:
            raise ConfigError(f"template_id {template_id!r} was not found", field="template_id")
        template = tpl.to_source_dict()
    return parse_source_config(
        cfg.to_source_dict(),
        path=f"db:{getattr(cfg, 'config_id', '<config>')}",
        template=template,
        require_runnable=require_runnable,
    )


def default_capability_for_source(cfg, *, config_store: Any | None = None) -> str | None:
    source = _parse_cfg_record(cfg, config_store=config_store, require_runnable=True)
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
            window_days=row[10],
            window_end_mode=row[11],
            window_end_date=row[12].isoformat() if row[12] else None,
            frame=row[13] or {},
            filter_definition=row[14] or [],
            freshness_policy=row[15] or {},
            retention_policy=row[16] or {},
            metadata=row[17] or {},
            created_at=row[18].isoformat() if row[18] else None,
            updated_at=row[19].isoformat() if row[19] else None,
            created_by=row[20],
            updated_by=row[21],
        )

    _SELECT = """
                SELECT dataset_id, name, enabled, owner, description, tags, target_source_id,
                       target_capability_id, refresh_interval_hours, aggregation_method,
                       window_days, window_end_mode, window_end_date, frame,
                       filter_definition, freshness_policy, retention_policy,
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
                    window_days, window_end_mode, window_end_date, frame,
                    filter_definition, freshness_policy, retention_policy,
                    metadata, created_at, updated_at, created_by, updated_by
                ) VALUES (
                    %s,%s,%s,%s,%s,%s::jsonb,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb,%s::jsonb,%s::jsonb,%s::jsonb,%s,%s,%s,%s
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
                    window_days=EXCLUDED.window_days,
                    window_end_mode=EXCLUDED.window_end_mode,
                    window_end_date=EXCLUDED.window_end_date,
                    frame=EXCLUDED.frame,
                    filter_definition=EXCLUDED.filter_definition,
                    freshness_policy=EXCLUDED.freshness_policy,
                    retention_policy=EXCLUDED.retention_policy,
                    metadata=EXCLUDED.metadata,
                    updated_at=EXCLUDED.updated_at,
                    updated_by=EXCLUDED.updated_by
                RETURNING dataset_id, name, enabled, owner, description, tags, target_source_id,
                          target_capability_id, refresh_interval_hours, aggregation_method,
                          window_days, window_end_mode, window_end_date, frame,
                          filter_definition, freshness_policy, retention_policy,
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
                    rec.window_days,
                    rec.window_end_mode,
                    rec.window_end_date,
                    _json(rec.frame),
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
        window = validate_window_spec(sync, prefix='sync')
        frame_raw = sync.get('frame', None)
        if frame_raw is None:
            frame_raw = sync.get('aggregation_window', None)
        if frame_raw is None:
            frame_raw = {'size':1,'unit':'hour'}
        frame = validate_frame(frame_raw, field='sync.frame')

        upserted: list[dict[str, Any]] = []
        for source_id in norm_sources:
            cfg = config_store.get(source_id)
            if cfg is None:
                raise ConfigError(f'target_source_id {source_id!r} does not exist', field='sources')
            if (cfg.kind or 'instance') != 'instance':
                raise ConfigError(f'target_source_id {source_id!r} is not a runnable instance', field='sources')
            if not cfg.enabled:
                raise ConfigError(f'target_source_id {source_id!r} is disabled', field='sources')
            capability_id = default_capability_for_source(cfg, config_store=config_store)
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
                'window_days': window['window_days'],
                'window_end_mode': window['window_end_mode'],
                'window_end_date': window['window_end_date'],
                'frame': frame,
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
