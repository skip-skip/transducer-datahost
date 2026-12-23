"""Shared dataset operation compilation contract for preview, count, and export.

Every dataset path (UI preview/count probe, CSV export) compiles operations through
`compile_operations`. That returns one read-API query (bounded window plus optional
pushdown narrowing params) and the ordered client-side operations that must still be
evaluated on each row. Classification is conservative: only a single simple
include-only `column_filter` on a whitelisted field is pushed down, and it is always
applied client-side too for correctness.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

DATASET_EXPORT_ROW_LIMIT = 10_000

# Fields where a single include-only column_filter can safely narrow a /readings
# query. `/readings` accepts one value per field; everything else stays client-side.
PUSHDOWN_FIELDS: dict[str, str] = {
    "serial_number": "serial",
    "channel_no": "channel",
    "data_kind": "data_kind",
}


class DatasetContractError(ValueError):
    """A dataset operation cannot be compiled for preview or export."""


@dataclass(frozen=True)
class CompiledDataset:
    """The single compiled contract consumed by preview/count and export."""

    params: dict[str, Any]
    client_operations: tuple[dict[str, Any], ...]
    pushdown: tuple[str, ...] = ()
    client_only: tuple[str, ...] = ()
    window: tuple[str, str] | None = None
    unavailable_reasons: tuple[str, ...] = ()
    invalid_reasons: tuple[str, ...] = field(default_factory=tuple)

    @property
    def has_bounded_window(self) -> bool:
        return self.window is not None

    @property
    def has_client_only_filters(self) -> bool:
        return bool(self.client_only)

    def filter_summary(self) -> str:
        """Compact, non-secret summary of the applied filters and window."""

        parts: list[str] = []
        for op in self.client_operations:
            kind = str(op.get("type") or "")
            if kind == "date_range":
                field_name = str(op.get("field") or "?")
                parts.append(f"{field_name} {op.get('start')} to {op.get('end')}")
            elif kind == "column_filter":
                field_name = str(op.get("field") or "?")
                inc = op.get("include") if isinstance(op.get("include"), list) else []
                exc = op.get("exclude") if isinstance(op.get("exclude"), list) else []
                if inc:
                    parts.append(f"{field_name} in {len(inc)}")
                if exc:
                    parts.append(f"{field_name} not in {len(exc)}")
            elif kind == "value_range":
                parts.append(f"{op.get('field', '?')} {op.get('min')}..{op.get('max')}")
        if not parts:
            return "No filters applied."
        return "Filters: " + "; ".join(parts[:4]) + ("; ..." if len(parts) > 4 else "")

    def preview_explanation(self) -> str:
        """Describe pushdown vs client-side filtering for the UI."""

        notes: list[str] = []
        if self.pushdown:
            notes.append(
                "Narrowed by read API (" + ", ".join(self.pushdown) + "); filters also checked locally."
            )
        if self.client_only:
            notes.append(
                "Applied client-side only (not enforced by the read API): "
                + ", ".join(self.client_only)
                + "."
            )
        if self.invalid_reasons:
            notes.append(
                "Invalid operations treated as non-matching (fail closed): "
                + "; ".join(self.invalid_reasons)
                + "."
            )
        if self.unavailable_reasons:
            notes.append(" ".join(self.unavailable_reasons))
        return " ".join(notes)


def _op_label(op: dict[str, Any]) -> str:
    kind = str(op.get("type") or "operation")
    field_name = str(op.get("field") or "")
    return f"{kind} on {field_name}" if field_name else kind


def _valid_scalar(value: Any) -> bool:
    return isinstance(value, (str, int, float, bool))


def _is_valid_operation(op: dict[str, Any]) -> str | None:
    kind = op.get("type")
    field_name = str(op.get("field") or "")
    if kind == "column_filter":
        if not field_name:
            return "column_filter without a field"
        for key in ("include", "exclude"):
            values = op.get(key, [])
            if values is None:
                continue
            if not isinstance(values, list) or not all(_valid_scalar(v) for v in values):
                return f"{field_name} {key} must be a list of simple values"
        return None
    if kind == "date_range":
        if not field_name:
            return "date_range without a field"
        if not op.get("start") or not op.get("end"):
            return f"{field_name} date_range requires start and end"
        try:
            start = datetime.fromisoformat(str(op["start"]).replace("Z", "+00:00"))
            end = datetime.fromisoformat(str(op["end"]).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return f"{field_name} date_range must use ISO timestamps"
        if start > end:
            return f"{field_name} date_range start must not be after end"
        return None
    if kind == "value_range":
        if not field_name:
            return "value_range without a field"
        try:
            minimum = float(op.get("min"))
            maximum = float(op.get("max"))
        except (TypeError, ValueError):
            return f"{field_name} value_range requires numeric min and max"
        if minimum > maximum:
            return f"{field_name} value_range min must not exceed max"
        return None
    return f"unsupported operation type {kind!r}"


def compile_operations(
    dataset: dict[str, Any] | None,
    *,
    now: datetime | None = None,
) -> CompiledDataset:
    """Compile dataset operations once for both count/preview and export.

    The returned `params` always include a bounded `start`/`end` so the read API's
    window requirement is satisfied. Callers must reject `has_bounded_window is False`
    before exporting: the compiled fallback window is only defensive for preview.
    """

    operations = (
        dataset.get("operations", []) if isinstance(dataset, dict) and isinstance(dataset.get("operations"), list) else []
    )
    params: dict[str, Any] = {"tz": "local"}
    client_ops: list[dict[str, Any]] = []
    pushdown: list[str] = []
    client_only: list[str] = []
    invalid_reasons: list[str] = []
    window: tuple[str, str] | None = None
    # One pushdown per whitelisted field; a second candidate stays client-side.
    pushdown_seen: set[str] = set()

    for op in operations:
        if not isinstance(op, dict):
            invalid_reasons.append("non-object operation")
            continue
        problem = _is_valid_operation(op)
        if problem is not None:
            invalid_reasons.append(problem)
            # Keep the raw op so row evaluation fails closed on malformed data.
            client_ops.append(op)
            client_only.append(_op_label(op))
            continue

        kind = op.get("type")
        field_name = str(op.get("field", ""))
        if kind == "date_range" and field_name == "ts" and window is None:
            start_value = str(op["start"])
            end_value = str(op["end"])
            window = (start_value, end_value)
            pushdown.append("ts window")
            client_ops.append(op)
            continue

        if kind == "column_filter" and field_name in PUSHDOWN_FIELDS:
            include = [v for v in (op.get("include") or []) if _valid_scalar(v)]
            exclude = [v for v in (op.get("exclude") or []) if _valid_scalar(v)]
            param_key = PUSHDOWN_FIELDS[field_name]
            if (
                len(include) == 1
                and not exclude
                and param_key not in pushdown_seen
                and (field_name != "channel_no" or _int_channel(include[0]) is not None)
                and (field_name != "serial_number" or isinstance(include[0], str))
                and (field_name != "data_kind" or isinstance(include[0], str))
            ):
                value = _int_channel(include[0]) if field_name == "channel_no" else include[0]
                params[param_key] = value
                pushdown_seen.add(param_key)
                pushdown.append(f"{field_name}={value}")
                client_ops.append(op)
                continue

        client_ops.append(op)
        client_only.append(_op_label(op))

    if window is None:
        end_dt = now or datetime.now()
        from datetime import timedelta

        start_dt = end_dt - timedelta(days=30)
        start_value = start_dt.isoformat()
        end_value = end_dt.isoformat()
    else:
        start_value, end_value = window
    params["start"] = start_value
    params["end"] = end_value

    return CompiledDataset(
        params=params,
        client_operations=tuple(client_ops),
        pushdown=tuple(pushdown),
        client_only=tuple(client_only),
        window=window,
        invalid_reasons=tuple(invalid_reasons),
    )


def _norm_channel(value: Any) -> Any:
    """Normalize channel_no values so string UI filters match numeric API rows."""

    if isinstance(value, bool):
        return value
    try:
        return int(value)
    except (TypeError, ValueError):
        return value


def _int_channel(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def row_matches(row: dict[str, Any], operations: Any) -> bool:
    """Apply compiled client-side operations to one reading row (fail closed)."""

    for op in operations:
        if not isinstance(op, dict):
            return False
        op_type = op.get("type")
        if op_type == "column_filter":
            field = str(op.get("field", ""))
            value = row.get(field)
            include = op.get("include", [])
            exclude = op.get("exclude", [])
            if not isinstance(include, list) or not isinstance(exclude, list):
                return False
            if field == "channel_no":
                include = [_norm_channel(v) for v in include]
                exclude = [_norm_channel(v) for v in exclude]
                value = _norm_channel(value)
            if include and value not in include:
                return False
            if value in exclude:
                return False
        elif op_type == "date_range":
            field = str(op.get("field", "ts"))
            raw = row.get(field)
            if raw is None:
                return False
            try:
                dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
                start = datetime.fromisoformat(str(op.get("start")).replace("Z", "+00:00"))
                end = datetime.fromisoformat(str(op.get("end")).replace("Z", "+00:00"))
            except (TypeError, ValueError):
                return False
            if dt.tzinfo is None and start.tzinfo is not None:
                start = start.replace(tzinfo=None)
                end = end.replace(tzinfo=None)
            if dt.tzinfo is not None and start.tzinfo is None:
                dt = dt.replace(tzinfo=None)
            if dt < start or dt > end:
                return False
        elif op_type == "value_range":
            field = str(op.get("field", "value"))
            value = row.get(field)
            min_raw = op.get("min")
            max_raw = op.get("max")
            if value is None or min_raw is None or max_raw is None:
                return False
            try:
                num = float(value)
                min_v = float(min_raw)
                max_v = float(max_raw)
            except (TypeError, ValueError):
                return False
            if num < min_v or num > max_v:
                return False
        else:
            return False
    return True
