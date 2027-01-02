"""Shared dataset operations over the dashboard state document.

Datasets are named subset definitions over the transducer data-block. They are
stored in dashboard state (not materialized rows) and mutated in place; the
caller persists through :class:`transducer_dashboard.state.StateStore`.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

from .state import (
    OPERATION_TYPES,
    STATE_VERSION,
    StateError,
    default_dataset_sync,
    normalize_dataset_sources,
    normalize_dataset_sync,
    validate_dataset_sync,
    validate_state,
)

DEFAULT_DATASET_PREFIX = "Dataset"


class DatasetError(RuntimeError):
    pass


class DatasetNotFound(DatasetError):
    pass


class OperationNotFound(DatasetError):
    pass


def _now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def new_id(prefix: str = "ds") -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


def next_dataset_name(state: dict[str, Any]) -> str:
    names = {dataset.get("name") for dataset in state.get("datasets", [])}
    index = 1
    while f"{DEFAULT_DATASET_PREFIX} {index}" in names:
        index += 1
    return f"{DEFAULT_DATASET_PREFIX} {index}"


def list_datasets(state: dict[str, Any]) -> list[dict[str, Any]]:
    return list(state.get("datasets", []))


def find_dataset(state: dict[str, Any], dataset_id: str) -> dict[str, Any] | None:
    for dataset in state.get("datasets", []):
        if dataset.get("id") == dataset_id:
            return dataset
    return None


def get_dataset(state: dict[str, Any], dataset_id: str) -> dict[str, Any]:
    dataset = find_dataset(state, dataset_id)
    if dataset is None:
        raise DatasetNotFound("dataset not found")
    return dataset


def create_dataset(
    state: dict[str, Any],
    name: str | None = None,
    sync: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if name is None:
        cleaned = next_dataset_name(state)
    else:
        if not isinstance(name, str) or not name.strip():
            raise DatasetError("dataset name must not be blank")
        cleaned = name.strip()

    if sync is None:
        normalized_sync = default_dataset_sync()
    else:
        try:
            normalized_sync = normalize_dataset_sync(sync)
            validate_dataset_sync(normalized_sync)
        except StateError as exc:
            raise DatasetError(str(exc)) from exc

    now = _now()
    dataset = {
        "id": new_id("ds"),
        "name": cleaned,
        "operations": [],
        "sources": [],
        "sync": normalized_sync,
        "created_at": now,
        "updated_at": now,
    }
    state.setdefault("datasets", []).append(dataset)
    return dataset


def rename_dataset(state: dict[str, Any], dataset_id: str, name: str) -> dict[str, Any]:
    dataset = get_dataset(state, dataset_id)
    if not isinstance(name, str) or not name.strip():
        raise DatasetError("dataset name must not be blank")
    dataset["name"] = name.strip()
    dataset["updated_at"] = _now()
    return dataset


def delete_dataset(state: dict[str, Any], dataset_id: str) -> None:
    datasets = state.setdefault("datasets", [])
    for index, dataset in enumerate(datasets):
        if dataset.get("id") == dataset_id:
            del datasets[index]
            break
    else:
        raise DatasetNotFound("dataset not found")

    for ui in state.setdefault("ui", {}).values():
        if isinstance(ui, dict) and ui.get("selected_dataset_id") == dataset_id:
            ui["selected_dataset_id"] = None

    # Figures are linked to datasets; deleting a dataset must not break scenes.
    for scene in state.get("scenes", []):
        if not isinstance(scene, dict):
            continue
        for figure in scene.get("figures", []):
            if isinstance(figure, dict) and figure.get("dataset_id") == dataset_id:
                figure["dataset_id"] = None
                figure["updated_at"] = _now()


def find_operation(dataset: dict[str, Any], operation_id: str) -> dict[str, Any] | None:
    for operation in dataset.get("operations", []):
        if operation.get("id") == operation_id:
            return operation
    return None


def get_operation(dataset: dict[str, Any], operation_id: str) -> dict[str, Any]:
    operation = find_operation(dataset, operation_id)
    if operation is None:
        raise OperationNotFound("operation not found")
    return operation


def _normalize_field(field: Any) -> str:
    if not isinstance(field, str) or not field.strip():
        raise DatasetError("operation field must not be blank")
    return field.strip()


def make_column_filter(
    field: str,
    *,
    include: list[Any] | None = None,
    exclude: list[Any] | None = None,
) -> dict[str, Any]:
    return {
        "id": new_id("op"),
        "type": "column_filter",
        "field": _normalize_field(field),
        "include": [] if include is None else list(include),
        "exclude": [] if exclude is None else list(exclude),
    }


def make_date_range(field: str, *, start: Any, end: Any) -> dict[str, Any]:
    return {
        "id": new_id("op"),
        "type": "date_range",
        "field": _normalize_field(field),
        "start": start,
        "end": end,
    }


def make_value_range(field: str, *, minimum: Any, maximum: Any) -> dict[str, Any]:
    return {
        "id": new_id("op"),
        "type": "value_range",
        "field": _normalize_field(field),
        "min": minimum,
        "max": maximum,
    }


def _validate_dataset_state(dataset: dict[str, Any]) -> None:
    try:
        validate_state(
            {
                "version": STATE_VERSION,
                "scenes": [],
                "ui": {},
                "datasets": [dataset],
            }
        )
    except StateError as exc:
        raise DatasetError(str(exc)) from exc


def add_operation(
    state: dict[str, Any], dataset_id: str, operation: dict[str, Any]
) -> dict[str, Any]:
    dataset = get_dataset(state, dataset_id)
    if not isinstance(operation, dict):
        raise DatasetError("operation must be an object")
    candidate = dict(operation)
    if not candidate.get("id"):
        candidate["id"] = new_id("op")
    op_type = candidate.get("type")
    if op_type not in OPERATION_TYPES:
        allowed = ", ".join(OPERATION_TYPES)
        raise DatasetError(f"operation type must be one of {allowed}")

    operations = dataset.setdefault("operations", [])
    operations.append(candidate)
    dataset["updated_at"] = _now()
    try:
        _validate_dataset_state(dataset)
    except DatasetError:
        operations.pop()
        raise
    return candidate


def update_operation(
    state: dict[str, Any],
    dataset_id: str,
    operation_id: str,
    **changes: Any,
) -> dict[str, Any]:
    dataset = get_dataset(state, dataset_id)
    operation = get_operation(dataset, operation_id)
    before = dict(operation)

    allowed = {"field", "include", "exclude", "start", "end", "min", "max"}
    unknown = set(changes) - allowed
    if unknown:
        raise DatasetError(f"unknown operation fields: {', '.join(sorted(unknown))}")
    if "field" in changes:
        changes["field"] = _normalize_field(changes["field"])

    operation.update(changes)
    operation["id"] = before["id"]
    operation["type"] = before["type"]
    dataset["updated_at"] = _now()
    try:
        _validate_dataset_state(dataset)
    except DatasetError:
        operation.clear()
        operation.update(before)
        raise
    return operation


def delete_operation(state: dict[str, Any], dataset_id: str, operation_id: str) -> None:
    dataset = get_dataset(state, dataset_id)
    operations = dataset.setdefault("operations", [])
    for index, operation in enumerate(operations):
        if operation.get("id") == operation_id:
            del operations[index]
            dataset["updated_at"] = _now()
            return
    raise OperationNotFound("operation not found")


def reorder_operation(
    state: dict[str, Any], dataset_id: str, operation_id: str, new_index: int
) -> dict[str, Any]:
    dataset = get_dataset(state, dataset_id)
    operations = dataset.setdefault("operations", [])
    if isinstance(new_index, bool) or not isinstance(new_index, int):
        raise DatasetError("new_index must be an integer")

    old_index = None
    for index, operation in enumerate(operations):
        if operation.get("id") == operation_id:
            old_index = index
            break
    if old_index is None:
        raise OperationNotFound("operation not found")
    if new_index < 0 or new_index >= len(operations):
        raise DatasetError("new_index out of range")

    operation = operations.pop(old_index)
    operations.insert(new_index, operation)
    dataset["updated_at"] = _now()
    return operation


def update_sources(
    state: dict[str, Any], dataset_id: str, sources: list[str]
) -> dict[str, Any]:
    dataset = get_dataset(state, dataset_id)
    before = list(dataset.get("sources", []))
    # Validate strictly (no silent drops) then store normalized unique values.
    if not isinstance(sources, list):
        raise DatasetError("sources must be a list")
    cleaned: list[str] = []
    seen: set[str] = set()
    for index, item in enumerate(sources):
        if not isinstance(item, str) or not item.strip():
            raise DatasetError(f"sources[{index}] must be a non-empty string")
        value = item.strip()
        if value in seen:
            raise DatasetError(f"sources[{index}] is a duplicate")
        seen.add(value)
        cleaned.append(value)
    dataset["sources"] = cleaned
    dataset["updated_at"] = _now()
    try:
        _validate_dataset_state(dataset)
    except DatasetError:
        dataset["sources"] = before
        raise
    return dataset


def update_sync(
    state: dict[str, Any], dataset_id: str, sync: dict[str, Any]
) -> dict[str, Any]:
    dataset = get_dataset(state, dataset_id)
    before = dict(dataset.get("sync") or {})
    if not isinstance(sync, dict):
        raise DatasetError("sync must be an object")
    candidate = normalize_dataset_sync(before)
    for key in (
        "enabled",
        "refresh_interval_hours",
        "aggregation_method",
        "window_days",
        "window_end_mode",
        "window_end_date",
    ):
        if key in sync:
            candidate[key] = sync[key]
    if "frame" in sync:
        frame = sync["frame"]
        if isinstance(frame, dict):
            base_frame = dict(candidate.get("frame") or {})
            base_frame.update(frame)
            candidate["frame"] = base_frame
        else:
            candidate["frame"] = frame
    # Legacy compat input: allow aggregation_window and map into frame.
    if "aggregation_window" in sync and "frame" not in sync:
        window = sync["aggregation_window"]
        if isinstance(window, dict):
            base_frame = dict(candidate.get("frame") or {})
            base_frame.update(window)
            candidate["frame"] = base_frame
        else:
            candidate["frame"] = window
    dataset["sync"] = normalize_dataset_sync(candidate)
    dataset["updated_at"] = _now()
    try:
        _validate_dataset_state(dataset)
    except DatasetError:
        dataset["sync"] = before
        raise
    return dataset


def count_operations(dataset: dict[str, Any]) -> int:
    operations = dataset.get("operations", [])
    return len(operations) if isinstance(operations, list) else 0


def count_references(state: dict[str, Any], dataset_id: str) -> int:
    # No figure-to-dataset binding exists yet; references are intentionally 0.
    _ = state
    _ = dataset_id
    return 0


def count_instance_references(
    state: dict[str, Any], instance_ids: Iterable[str] | None = None
) -> dict[str, int]:
    """Count current datasets selecting each instance config id as a source.

    Only ``state["datasets"]`` entries are inspected; historical rows or
    scheduler demand records are never consulted. When ``instance_ids`` is given,
    every known id is included with a zero count and unknown/stale source ids in
    state are ignored. Each dataset contributes at most one reference per id.
    """
    known: set[str] | None = None
    counts: dict[str, int] = {}
    if instance_ids is not None:
        known = {
            str(cid).strip()
            for cid in instance_ids
            if isinstance(cid, str) and str(cid).strip()
        }
        counts = {cid: 0 for cid in known}

    datasets = state.get("datasets", [])
    if not isinstance(datasets, list):
        return counts
    for dataset in datasets:
        if not isinstance(dataset, dict):
            continue
        sources = dataset.get("sources", [])
        if not isinstance(sources, list):
            continue
        selected = {
            str(source).strip()
            for source in sources
            if isinstance(source, str) and str(source).strip()
        }
        if known is not None:
            selected &= known
        for source_id in selected:
            counts[source_id] = counts.get(source_id, 0) + 1
    return counts
