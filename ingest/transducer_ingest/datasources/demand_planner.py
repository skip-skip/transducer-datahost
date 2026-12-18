from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

from .config_store import DatasourceConfigRecord
from .dataset_demand_store import DatasetDemandRecord


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(UTC)
    except Exception:
        return None


def floor_to_hour(dt: datetime) -> datetime:
    dt = dt.astimezone(UTC)
    return dt.replace(minute=0, second=0, microsecond=0)


def normalize_frame(value: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {}
    out: dict[str, Any] = {}
    size = value.get("size")
    unit = value.get("unit")
    if isinstance(size, int):
        out["size"] = size
    if isinstance(unit, str):
        out["unit"] = str(unit).strip().lower()
    align = value.get("align")
    if isinstance(align, str) and align.strip():
        out["align"] = align.strip()
    return out


# Back-compat alias (legacy name in code/tests).
def normalize_aggregation_window(value: dict[str, Any] | None) -> dict[str, Any]:
    return normalize_frame(value)


def normalize_window_spec(*, window_days: int = 1, window_end_mode: str = "today", window_end_date: str | None = None) -> dict[str, Any]:
    days = max(1, int(window_days))
    mode = str(window_end_mode or "today").strip().lower()
    if mode not in {"today", "fixed_date"}:
        mode = "today"
    out: dict[str, Any] = {"window_days": days, "window_end_mode": mode, "window_end_date": None}
    if mode == "fixed_date":
        if isinstance(window_end_date, str) and window_end_date.strip():
            # Validate; keep canonical YYYY-MM-DD.
            out["window_end_date"] = date.fromisoformat(window_end_date.strip()).isoformat()
        else:
            # Invalid fixed-date spec is treated as missing by callers; normalize to explicit None.
            out["window_end_date"] = None
    return out


def window_for_spec(*, now: datetime, window_days: int, window_end_mode: str, window_end_date: str | None = None) -> dict[str, str]:
    """Compute deterministic coverage window [start,end) from spec.

    - today/sliding: end is UTC hour floor of now (deterministic boundary), start is end - N days.
    - fixed_date: end is end-of-selected-day UTC (exclusive midnight next day), start is end - N days.
      This covers the exact N calendar-day range ending on selected day.
    """
    spec = normalize_window_spec(window_days=window_days, window_end_mode=window_end_mode, window_end_date=window_end_date)
    days = int(spec["window_days"])
    mode = spec["window_end_mode"]
    if mode == "fixed_date":
        d = date.fromisoformat(str(spec["window_end_date"]))
        end = datetime(d.year, d.month, d.day, tzinfo=UTC) + timedelta(days=1)
    else:
        end = floor_to_hour(now)
    start = end - timedelta(days=days)
    return {"start": _iso(start), "end": _iso(end)}


def window_for_hourly_cadence(*, now: datetime, refresh_interval_hours: int, lookback_hours: int | None = None) -> dict[str, str]:
    # Back-compat helper (legacy planner/tests). Kept deterministic.
    interval = max(1, int(refresh_interval_hours))
    end = floor_to_hour(now)
    start = end - timedelta(hours=interval)
    lb = interval if lookback_hours is None else max(0, int(lookback_hours))
    start = start - timedelta(hours=lb)
    return {"start": _iso(start), "end": _iso(end)}


def _frame_arg(frame: dict[str, Any] | None, aggregation_window: dict[str, Any] | None) -> dict[str, Any]:
    # Compat: callers may still pass the legacy aggregation_window keyword.
    return normalize_frame(frame if frame is not None else aggregation_window)


def make_job_key(*, dataset_id: str, source_id: str, capability_id: str, window: dict[str, str], aggregation_method: str, frame: dict[str, Any] | None = None, window_spec: dict[str, Any] | None = None, aggregation_window: dict[str, Any] | None = None) -> str:
    payload = {
        "dataset_id": dataset_id,
        "source_id": source_id,
        "capability_id": capability_id,
        "window_start": window.get("start"),
        "window_end": window.get("end"),
        "aggregation_method": str(aggregation_method).strip().lower(),
        "frame": _frame_arg(frame, aggregation_window),
    }
    if window_spec is not None:
        payload["window_spec"] = normalize_window_spec(**window_spec)
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def make_bucket_job_key(*, source_id: str, capability_id: str, window: dict[str, str], aggregation_method: str, frame: dict[str, Any] | None = None, window_spec: dict[str, Any] | None = None, aggregation_window: dict[str, Any] | None = None) -> str:
    payload = {
        "source_id": source_id,
        "capability_id": capability_id,
        "window_start": window.get("start"),
        "window_end": window.get("end"),
        "aggregation_method": str(aggregation_method).strip().lower(),
        "frame": _frame_arg(frame, aggregation_window),
    }
    if window_spec is not None:
        payload["window_spec"] = normalize_window_spec(**window_spec)
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def make_bucket_identity(*, source_id: str, capability_id: str, aggregation_method: str, frame: dict[str, Any] | None = None, window_spec: dict[str, Any] | None = None, aggregation_window: dict[str, Any] | None = None) -> str:
    """Stable bucket identity (no computed window bounds) for due tracking."""
    payload = {
        "source_id": source_id,
        "capability_id": capability_id,
        "aggregation_method": str(aggregation_method).strip().lower(),
        "frame": _frame_arg(frame, aggregation_window),
    }
    if window_spec is not None:
        payload["window_spec"] = normalize_window_spec(**window_spec)
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@dataclass(init=False)
class PlannedPull:
    job_key: str
    dataset_id: str
    source_id: str
    capability_id: str
    window: dict[str, str]
    aggregation_method: str
    frame: dict[str, Any]
    window_spec: dict[str, Any]
    due: bool
    reason: str
    refresh_interval_hours: int | None = None
    bucket_key: str | None = None
    contributing_dataset_ids: list[str] | None = None

    def __init__(
        self,
        *,
        job_key: str,
        dataset_id: str,
        source_id: str,
        capability_id: str,
        window: dict[str, str],
        aggregation_method: str,
        frame: dict[str, Any] | None = None,
        window_spec: dict[str, Any] | None = None,
        due: bool,
        reason: str,
        refresh_interval_hours: int | None = None,
        bucket_key: str | None = None,
        contributing_dataset_ids: list[str] | None = None,
        aggregation_window: dict[str, Any] | None = None,
    ) -> None:
        self.job_key = job_key
        self.dataset_id = dataset_id
        self.source_id = source_id
        self.capability_id = capability_id
        self.window = window
        self.aggregation_method = aggregation_method
        self.frame = frame if frame is not None else (aggregation_window or {})
        self.window_spec = window_spec or {"window_days": 1, "window_end_mode": "today", "window_end_date": None}
        self.due = due
        self.reason = reason
        self.refresh_interval_hours = refresh_interval_hours
        self.bucket_key = bucket_key
        self.contributing_dataset_ids = contributing_dataset_ids

    @property
    def aggregation_window(self) -> dict[str, Any]:
        # Back-compat alias.
        return self.frame

    def to_dict(self) -> dict[str, Any]:
        out = {
            "job_key": self.job_key,
            "dataset_id": self.dataset_id,
            "source_id": self.source_id,
            "capability_id": self.capability_id,
            "window": self.window,
            "aggregation_method": self.aggregation_method,
            "frame": self.frame,
            "aggregation_window": self.frame,  # compat
            "window_spec": self.window_spec,
            "due": self.due,
            "reason": self.reason,
        }
        if self.refresh_interval_hours is not None:
            out["refresh_interval_hours"] = self.refresh_interval_hours
        if self.bucket_key is not None:
            out["bucket_key"] = self.bucket_key
        if self.contributing_dataset_ids is not None:
            out["contributing_dataset_ids"] = list(self.contributing_dataset_ids)
            out["contributing_dataset_count"] = len(self.contributing_dataset_ids)
        return out


def is_due(*, now: datetime, refresh_interval_hours: int, last_success_at: str | None) -> bool:
    last = _parse_iso(last_success_at)
    if last is None:
        return True
    return (now.astimezone(UTC) - last) >= timedelta(hours=max(1, int(refresh_interval_hours)))


def _capability_for(demand: DatasetDemandRecord, source_config: DatasourceConfigRecord | None) -> dict[str, Any] | None:
    caps = (((source_config.endpoint_config or {}).get("capabilities")) if source_config else None) or []
    for item in caps:
        if isinstance(item, dict) and item.get("id") == demand.target_capability_id:
            return item
    return None


def _bucket_identity_tuple(source_id: str, capability_id: str, aggregation_method: str, frame: dict[str, Any], window_spec: dict[str, Any]) -> tuple[str, str, str, str, str]:
    norm_frame = normalize_frame(frame)
    norm_method = str(aggregation_method).strip().lower()
    norm_spec = normalize_window_spec(**window_spec)
    return (source_id, capability_id, norm_method, json.dumps(norm_frame, sort_keys=True, separators=(",", ":")), json.dumps(norm_spec, sort_keys=True, separators=(",", ":")))


def _window_spec_for_demand(demand: DatasetDemandRecord) -> dict[str, Any]:
    return normalize_window_spec(
        window_days=getattr(demand, "window_days", 1),
        window_end_mode=getattr(demand, "window_end_mode", "today"),
        window_end_date=getattr(demand, "window_end_date", None),
    )


def _frame_for_demand(demand: DatasetDemandRecord) -> dict[str, Any]:
    frame = getattr(demand, "frame", None)
    if frame is None:
        frame = getattr(demand, "aggregation_window", None)
    return normalize_frame(frame)


def plan_dataset_pull(
    demand: DatasetDemandRecord,
    *,
    source_config: DatasourceConfigRecord | None,
    source_state: dict[str, Any] | None,
    now: datetime | None = None,
    allow_side_effects: bool = False,
) -> PlannedPull | None:
    now = now or datetime.now(UTC)
    frame = _frame_for_demand(demand)
    window_spec = _window_spec_for_demand(demand)
    agg_method = str(demand.aggregation_method).strip().lower()
    refresh_interval_hours = max(1, int(demand.refresh_interval_hours))
    base = dict(
        job_key="",
        dataset_id=demand.dataset_id,
        source_id=demand.target_source_id,
        capability_id=demand.target_capability_id,
        window={},
        aggregation_method=agg_method,
        frame=frame,
        window_spec=window_spec,
        due=False,
        refresh_interval_hours=refresh_interval_hours,
        contributing_dataset_ids=[demand.dataset_id],
    )
    if not demand.enabled:
        return PlannedPull(**base, reason="dataset_disabled")
    if source_config is None:
        return PlannedPull(**base, reason="source_missing")
    if (getattr(source_config, "kind", "instance") or "instance") != "instance":
        return PlannedPull(**base, reason="template_not_runnable")
    if not source_config.enabled:
        return PlannedPull(**base, reason="source_disabled")

    cap = _capability_for(demand, source_config)
    base["source_id"] = source_config.config_id
    if cap is None:
        return PlannedPull(**base, reason="capability_missing")
    if not bool(cap.get("enabled", True)):
        return PlannedPull(**base, reason="capability_disabled")
    if bool(cap.get("side_effects", False)) and not allow_side_effects:
        return PlannedPull(**base, reason="side_effect_blocked")
    if cap.get("kind") == "push_receive":
        return PlannedPull(**base, reason="push_receive_not_schedulable")

    state = source_state or {}
    due = is_due(now=now, refresh_interval_hours=refresh_interval_hours, last_success_at=state.get("last_success_at"))
    try:
        window = window_for_spec(now=now, **window_spec)
    except Exception:
        return PlannedPull(**base, reason="invalid_window_spec")
    job_key = make_bucket_job_key(
        source_id=source_config.config_id,
        capability_id=demand.target_capability_id,
        window=window,
        aggregation_method=agg_method,
        frame=frame,
        window_spec=window_spec,
    )
    bucket_key = job_key
    return PlannedPull(
        **{**base, "source_id": source_config.config_id, "window": window, "due": due, "job_key": job_key, "bucket_key": bucket_key},
        reason="due" if due else "not_due",
    )


def plan_reduced_source_pulls(
    demands: list[DatasetDemandRecord],
    *,
    source_configs: dict[str, DatasourceConfigRecord | None],
    source_states: dict[str, dict[str, Any] | None],
    now: datetime | None = None,
    allow_side_effects: bool = False,
) -> tuple[list[PlannedPull], list[PlannedPull]]:
    """Reduce eligible dataset-source demands into one planned pull per execution bucket.

    Returns (reduced_plans, skipped_plans). Reduced plans use bucket job keys (no dataset id)
    and include contributing_dataset_ids. Filters are ignored (downstream-only).
    """
    now = now or datetime.now(UTC)
    skipped: list[PlannedPull] = []
    buckets: dict[tuple[str, str, str, str, str], dict[str, Any]] = {}

    for demand in demands:
        cfg = source_configs.get(demand.target_source_id)
        state = source_states.get(demand.target_source_id)
        plan = plan_dataset_pull(demand, source_config=cfg, source_state=state, now=now, allow_side_effects=allow_side_effects)
        if plan is None:
            continue
        if not demand.enabled:
            skipped.append(plan)
            continue
        # Non-executable plans are surfaced per-dataset for visibility.
        if plan.reason in {"source_missing", "template_not_runnable", "source_disabled", "capability_missing", "capability_disabled", "side_effect_blocked", "push_receive_not_schedulable", "invalid_window_spec"}:
            skipped.append(plan)
            continue

        key = _bucket_identity_tuple(plan.source_id, plan.capability_id, plan.aggregation_method, plan.frame, plan.window_spec)
        bucket = buckets.get(key)
        if bucket is None:
            bucket = {
                "source_id": plan.source_id,
                "capability_id": plan.capability_id,
                "aggregation_method": plan.aggregation_method,
                "frame": plan.frame,
                "window_spec": plan.window_spec,
                "refresh_interval_hours": max(1, int(demand.refresh_interval_hours)),
                "dataset_ids": [],
                "source_state": state or {},
            }
            buckets[key] = bucket
        bucket["refresh_interval_hours"] = min(bucket["refresh_interval_hours"], max(1, int(demand.refresh_interval_hours)))
        bucket["dataset_ids"].append(demand.dataset_id)

    reduced: list[PlannedPull] = []
    for bucket in buckets.values():
        dataset_ids = sorted(set(bucket["dataset_ids"]))
        refresh_interval_hours = max(1, int(bucket["refresh_interval_hours"]))
        window = window_for_spec(now=now, **bucket["window_spec"])
        due = is_due(now=now, refresh_interval_hours=refresh_interval_hours, last_success_at=(bucket["source_state"] or {}).get("last_success_at"))
        job_key = make_bucket_job_key(
            source_id=bucket["source_id"],
            capability_id=bucket["capability_id"],
            window=window,
            aggregation_method=bucket["aggregation_method"],
            frame=bucket["frame"],
            window_spec=bucket["window_spec"],
        )
        reduced.append(
            PlannedPull(
                job_key=job_key,
                dataset_id=dataset_ids[0] if dataset_ids else "",
                source_id=bucket["source_id"],
                capability_id=bucket["capability_id"],
                window=window,
                aggregation_method=bucket["aggregation_method"],
                frame=bucket["frame"],
                window_spec=bucket["window_spec"],
                due=due,
                reason="due" if due else "not_due",
                refresh_interval_hours=refresh_interval_hours,
                bucket_key=job_key,
                contributing_dataset_ids=dataset_ids,
            )
        )

    # Deterministic order for tests/logging
    reduced.sort(key=lambda p: (p.source_id, p.capability_id, p.aggregation_method, json.dumps(p.frame, sort_keys=True), json.dumps(p.window_spec, sort_keys=True), p.job_key))
    skipped.sort(key=lambda p: (p.source_id, p.dataset_id, p.reason))
    return reduced, skipped
