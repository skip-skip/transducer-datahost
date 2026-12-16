from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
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


def window_for_hourly_cadence(*, now: datetime, refresh_interval_hours: int, lookback_hours: int | None = None) -> dict[str, str]:
    # Deterministic hourly-aligned window. End is current hour boundary; start is end - interval.
    # lookback_hours allows controlled overlap for late-arriving data (idempotent loads required).
    interval = max(1, int(refresh_interval_hours))
    end = floor_to_hour(now)
    start = end - timedelta(hours=interval)
    lb = interval if lookback_hours is None else max(0, int(lookback_hours))
    start = start - timedelta(hours=lb)
    return {"start": _iso(start), "end": _iso(end)}


def make_job_key(*, dataset_id: str, source_id: str, capability_id: str, window: dict[str, str], aggregation_method: str, aggregation_window: dict[str, Any]) -> str:
    payload = {
        "dataset_id": dataset_id,
        "source_id": source_id,
        "capability_id": capability_id,
        "window_start": window.get("start"),
        "window_end": window.get("end"),
        "aggregation_method": aggregation_method,
        "aggregation_window": aggregation_window,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@dataclass
class PlannedPull:
    job_key: str
    dataset_id: str
    source_id: str
    capability_id: str
    window: dict[str, str]
    aggregation_method: str
    aggregation_window: dict[str, Any]
    due: bool
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_key": self.job_key,
            "dataset_id": self.dataset_id,
            "source_id": self.source_id,
            "capability_id": self.capability_id,
            "window": self.window,
            "aggregation_method": self.aggregation_method,
            "aggregation_window": self.aggregation_window,
            "due": self.due,
            "reason": self.reason,
        }


def is_due(*, now: datetime, refresh_interval_hours: int, last_success_at: str | None) -> bool:
    last = _parse_iso(last_success_at)
    if last is None:
        return True
    return (now.astimezone(UTC) - last) >= timedelta(hours=max(1, int(refresh_interval_hours)))


def plan_dataset_pull(
    demand: DatasetDemandRecord,
    *,
    source_config: DatasourceConfigRecord | None,
    source_state: dict[str, Any] | None,
    now: datetime | None = None,
    allow_side_effects: bool = False,
) -> PlannedPull | None:
    now = now or datetime.now(UTC)
    if not demand.enabled:
        return PlannedPull(
            job_key="",
            dataset_id=demand.dataset_id,
            source_id=demand.target_source_id,
            capability_id=demand.target_capability_id,
            window={},
            aggregation_method=demand.aggregation_method,
            aggregation_window=demand.aggregation_window,
            due=False,
            reason="dataset_disabled",
        )
    if source_config is None:
        return PlannedPull("", demand.dataset_id, demand.target_source_id, demand.target_capability_id, {}, demand.aggregation_method, demand.aggregation_window, False, "source_missing")
    if (getattr(source_config, "kind", "instance") or "instance") != "instance":
        return PlannedPull("", demand.dataset_id, demand.target_source_id, demand.target_capability_id, {}, demand.aggregation_method, demand.aggregation_window, False, "template_not_runnable")
    if not source_config.enabled:
        return PlannedPull("", demand.dataset_id, demand.target_source_id, demand.target_capability_id, {}, demand.aggregation_method, demand.aggregation_window, False, "source_disabled")

    # Validate capability existence / schedulability via parsed config metadata in endpoint_config
    caps = ((source_config.endpoint_config or {}).get("capabilities") or [])
    cap = None
    for item in caps:
        if isinstance(item, dict) and item.get("id") == demand.target_capability_id:
            cap = item
            break
    if cap is None:
        return PlannedPull("", demand.dataset_id, source_config.config_id, demand.target_capability_id, {}, demand.aggregation_method, demand.aggregation_window, False, "capability_missing")
    if not bool(cap.get("enabled", True)):
        return PlannedPull("", demand.dataset_id, source_config.config_id, demand.target_capability_id, {}, demand.aggregation_method, demand.aggregation_window, False, "capability_disabled")
    if bool(cap.get("side_effects", False)) and not allow_side_effects:
        return PlannedPull("", demand.dataset_id, source_config.config_id, demand.target_capability_id, {}, demand.aggregation_method, demand.aggregation_window, False, "side_effect_blocked")
    if cap.get("kind") == "push_receive":
        return PlannedPull("", demand.dataset_id, source_config.config_id, demand.target_capability_id, {}, demand.aggregation_method, demand.aggregation_window, False, "push_receive_not_schedulable")

    state = source_state or {}
    due = is_due(now=now, refresh_interval_hours=demand.refresh_interval_hours, last_success_at=state.get("last_success_at"))
    window = window_for_hourly_cadence(now=now, refresh_interval_hours=demand.refresh_interval_hours)
    job_key = make_job_key(
        dataset_id=demand.dataset_id,
        source_id=source_config.config_id,
        capability_id=demand.target_capability_id,
        window=window,
        aggregation_method=demand.aggregation_method,
        aggregation_window=demand.aggregation_window,
    )
    return PlannedPull(
        job_key=job_key,
        dataset_id=demand.dataset_id,
        source_id=source_config.config_id,
        capability_id=demand.target_capability_id,
        window=window,
        aggregation_method=demand.aggregation_method,
        aggregation_window=demand.aggregation_window,
        due=due,
        reason="due" if due else "not_due",
    )
