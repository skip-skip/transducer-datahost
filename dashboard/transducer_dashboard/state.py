"""Durable dashboard state stored as a single JSON file on a Docker volume.

The dashboard deliberately keeps its state out of PostgreSQL. Every read-modify-
write cycle takes a process-wide re-entrant lock and a file lock, writes a
temporary file, fsyncs it, keeps the previous version as ``state.json.bak``, and
atomically replaces ``state.json``.

Version 1 documents (personal/shared figures) are archived to ``state.v1.json``.
Version 2 documents (series-based figures) are archived to ``state.v2.json``.
Version 3 documents (mappings without an aggregation method) are archived to
``state.v3.json``. Any of them is replaced with a fresh version 7 document.
Version 4/5/6 documents are migrated additively to version 7 (scenes preserved;
datasets gain window/frame sync fields and drop legacy aggregation_window).
Version 7 documents are migrated additively to version 8 (figures gain
dataset_id and no longer store start_date/end_date/aggregation).
"""

from __future__ import annotations

import json
import math
import os
import shutil
import threading
from collections.abc import Callable, Mapping
from datetime import date
from pathlib import Path
from typing import Any

from filelock import FileLock

from . import chart_sources

STATE_VERSION = 8
STATE_FILENAME = "state.json"
BACKUP_FILENAME = "state.json.bak"
ARCHIVE_V1_FILENAME = "state.v1.json"
ARCHIVE_V2_FILENAME = "state.v2.json"
ARCHIVE_V3_FILENAME = "state.v3.json"
LOCK_FILENAME = ".state.lock"

# Grid configuration for the MVP. Per-scene grids are a follow-up.
GRID_COLUMNS = 12
GRID_ROWS = 6
GRID_ROW_HEIGHT = 110
# Fixed point scale for the canvas: 110 x 110 px cells, so the grid is
# 1320 x 660 px. A narrower viewport scrolls the canvas instead of shrinking
# cards or redistributing columns.
GRID_CELL_WIDTH = GRID_ROW_HEIGHT
GRID_WIDTH = GRID_COLUMNS * GRID_CELL_WIDTH
MIN_FIGURE_WIDTH = 1
MIN_FIGURE_HEIGHT = 1
# Non-interactive callers (demo fixtures, scripts) still get a readable figure.
# The canvas creates whatever span the user paints, down to one cell.
DEFAULT_FIGURE_WIDTH = 3
DEFAULT_FIGURE_HEIGHT = 2

# Columns offered by the grouped points API. X is temporal, Y is a data column,
# and Color is categorical: each distinct value becomes its own chart line.
X_COLUMNS = ("ts", "ts_utc")
Y_COLUMNS = ("value",)
AGGREGATIONS = ("mean", "min", "max", "count", "sum")
DATASET_AGGREGATIONS = ("mean", "min", "max", "count", "sum", "latest", "none")
AGGREGATION_WINDOWS = ("minute", "hour", "day")
WINDOW_END_MODES = ("today", "fixed_date")
DEFAULT_DATASET_FRAME = {"size": 1, "unit": "hour"}
DEFAULT_DATASET_SYNC = {
    "enabled": True,
    "refresh_interval_hours": 1,
    "aggregation_method": "mean",
    "window_days": 1,
    "window_end_mode": "today",
    "window_end_date": None,
    "frame": dict(DEFAULT_DATASET_FRAME),
}
COLOR_COLUMNS = (
    None,
    "location",
    "series",
    "serial",
    "identification",
    "unit",
    "data_kind",
    "channel",
    "source_type",
    "parameter",
    "fraction_type",
    "detection_flag",
    "quality_flag",
    "method",
)
DEFAULT_X_LABEL = "Time"
DEFAULT_Y_LABEL = "Value"
DEFAULT_TEMPLATE = "timeseries"
DEFAULT_AGGREGATION = "mean"
DEFAULT_MAPPINGS = {
    "x": "ts",
    "y": "value",
    "color": "identification",
}

# Generic presentation options shared by every template. Template-specific
# options live under ``template_settings[template_key][field_key]``.
ASPECT_RATIOS = ("auto", "4:3", "3:2", "16:9", "1:1", "2:1")
AXIS_SCALES = ("linear", "log")
# Renderer targets the API can produce. ``matplotlib`` keeps the existing PNG
# path; ``bokeh`` returns an interactive document embedded in a Panel pane.
RENDERERS = ("matplotlib", "bokeh")
DEFAULT_CHART_SETTINGS = {
    "title": "",
    "grid": True,
    "aspect": "auto",
    "xscale": "linear",
    "yscale": "linear",
    "renderer": "matplotlib",
}
CHART_SETTING_KEYS = frozenset(DEFAULT_CHART_SETTINGS)

STATE_KEYS = frozenset({"version", "scenes", "ui", "datasets"})
REQUIRED_STATE_KEYS = frozenset({"version", "scenes", "ui", "datasets"})
SCENE_KEYS = frozenset({"id", "name", "figures", "legends", "created_at", "updated_at"})
# ``legends`` is additive: scenes written before legend panes existed load
# normally and are normalized to an empty list.
REQUIRED_SCENE_KEYS = SCENE_KEYS - {"legends"}
FIGURE_KEYS = frozenset(
    {
        "id",
        "title",
        "x_label",
        "y_label",
        "template",
        "aggregation",
        "mappings",
        "chart_settings",
        "template_settings",
        "layout",
        "created_at",
        "updated_at",
        # Optional dataset link; figure window/aggregation come from dataset sync.
        "dataset_id",
        # Legacy (v7 and earlier): retained for migration/compat reads only.
        "start_date",
        "end_date",
        # Optional: observation-results chart source adapter (ticket 046).
        "chart_source",
        "source_filters",
    }
)
REQUIRED_FIGURE_KEYS = FIGURE_KEYS - {
    "template",
    "aggregation",
    "chart_settings",
    "template_settings",
    "dataset_id",
    "start_date",
    "end_date",
    "chart_source",
    "source_filters",
}
# A legend pane links to one figure in the same scene. ``hidden_channels`` names
# the geofig legend channels (color, marker, style) the pane should leave out;
# the linked figure keeps every channel and every series.
LEGEND_KEYS = frozenset(
    {
        "id",
        "title",
        "figure_id",
        "hidden_channels",
        "layout",
        "created_at",
        "updated_at",
    }
)
REQUIRED_LEGEND_KEYS = LEGEND_KEYS - {"hidden_channels"}
LEGEND_CHANNELS = ("color", "marker", "style")
LAYOUT_KEYS = frozenset({"x", "y", "w", "h"})
PAGE_DASHBOARDS = "dashboards"
PAGE_DATASETS = "datasets"
PAGE_USERS = "users"
PAGE_DATASOURCES = "datasources"
PAGES = (PAGE_DASHBOARDS, PAGE_DATASETS, PAGE_USERS, PAGE_DATASOURCES)

UI_KEYS = frozenset(
    {
        "selected_scene_id",
        "selected_figure_id",
        "selected_legend_id",
        "scenes_tray_collapsed",
        "page",
        "selected_dataset_id",
    }
)

DATASET_KEYS = frozenset(
    {"id", "name", "operations", "sources", "sync", "created_at", "updated_at"}
)
REQUIRED_DATASET_KEYS = frozenset({"id", "name", "operations", "created_at", "updated_at"})
DATASET_SYNC_KEYS = frozenset(
    {
        "enabled",
        "refresh_interval_hours",
        "aggregation_method",
        "window_days",
        "window_end_mode",
        "window_end_date",
        "frame",
        # legacy compat read during migration only
        "aggregation_window",
    }
)
DATASET_FRAME_KEYS = frozenset({"size", "unit"})
DATASET_AGGREGATION_WINDOW_KEYS = frozenset({"size", "unit"})
OPERATION_KEYS = frozenset(
    {"id", "type", "field", "include", "exclude", "start", "end", "min", "max"}
)
OPERATION_TYPES = ("column_filter", "date_range", "value_range")
COLUMN_FILTER_KEYS = frozenset({"id", "type", "field", "include", "exclude"})
DATE_RANGE_KEYS = frozenset({"id", "type", "field", "start", "end"})
VALUE_RANGE_KEYS = frozenset({"id", "type", "field", "min", "max"})


class StateError(RuntimeError):
    pass


def default_ui() -> dict[str, Any]:
    return {
        "selected_scene_id": None,
        "selected_figure_id": None,
        "selected_legend_id": None,
        "scenes_tray_collapsed": False,
        "page": PAGE_DASHBOARDS,
        "selected_dataset_id": None,
    }


def default_dataset_sync() -> dict[str, Any]:
    return {
        "enabled": bool(DEFAULT_DATASET_SYNC["enabled"]),
        "refresh_interval_hours": int(DEFAULT_DATASET_SYNC["refresh_interval_hours"]),
        "aggregation_method": str(DEFAULT_DATASET_SYNC["aggregation_method"]),
        "window_days": int(DEFAULT_DATASET_SYNC["window_days"]),
        "window_end_mode": str(DEFAULT_DATASET_SYNC["window_end_mode"]),
        "window_end_date": DEFAULT_DATASET_SYNC["window_end_date"],
        "frame": dict(DEFAULT_DATASET_SYNC["frame"]),
    }


def default_dataset(name: str, dataset_id: str, now: str) -> dict[str, Any]:
    return {
        "id": dataset_id,
        "name": name,
        "operations": [],
        "sources": [],
        "sync": default_dataset_sync(),
        "created_at": now,
        "updated_at": now,
    }


def default_state() -> dict[str, Any]:
    return {"version": STATE_VERSION, "scenes": [], "ui": {}, "datasets": []}


def _check_keys(
    value: Mapping[Any, Any],
    allowed: frozenset[str],
    where: str,
    *,
    required: bool,
) -> None:
    keys = set(value)
    unknown = sorted(str(key) for key in keys - allowed)
    if unknown:
        raise StateError(f"{where} has unknown keys: {', '.join(unknown)}")
    if required:
        missing = sorted(allowed - keys)
        if missing:
            raise StateError(f"{where} is missing keys: {', '.join(missing)}")


def _non_empty_string(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise StateError(f"{where} must be a non-empty string")
    return value


def _optional_string(value: Any, where: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise StateError(f"{where} must be a non-empty string or null")
    return value


def _string_list(value: Any, where: str) -> list[str]:
    if not isinstance(value, list):
        raise StateError(f"{where} must be a list")
    cleaned: list[str] = []
    for index, item in enumerate(value):
        if not isinstance(item, str) or not item.strip():
            raise StateError(f"{where}[{index}] must be a non-empty string")
        cleaned.append(item)
    return cleaned


def _scalar_list(value: Any, where: str) -> list[Any]:
    if not isinstance(value, list):
        raise StateError(f"{where} must be a list")
    cleaned: list[Any] = []
    for index, item in enumerate(value):
        if not isinstance(item, (str, int, float, bool)) or item is None:
            raise StateError(f"{where}[{index}] must be a string, number, or boolean")
        if isinstance(item, str) and not item.strip():
            raise StateError(f"{where}[{index}] must not be blank")
        if isinstance(item, float) and not math.isfinite(item):
            raise StateError(f"{where}[{index}] must be finite")
        cleaned.append(item)
    return cleaned


def _number_or_string(value: Any, where: str) -> Any:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise StateError(f"{where} must be a number or string")
    if isinstance(value, str):
        if not value.strip():
            raise StateError(f"{where} must not be blank")
        return value
    if isinstance(value, float) and not math.isfinite(value):
        raise StateError(f"{where} must be finite")
    return value


def _integer(value: Any, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise StateError(f"{where} must be an integer")
    return value


def _optional_int(value: Any, where: str) -> int | None:
    if value is None:
        return None
    return _integer(value, where)


def validate_layout(layout: Any, where: str = "layout") -> None:
    if not isinstance(layout, dict):
        raise StateError(f"{where} must be an object")
    _check_keys(layout, LAYOUT_KEYS, where, required=True)

    x = _integer(layout["x"], f"{where}.x")
    y = _integer(layout["y"], f"{where}.y")
    width = _integer(layout["w"], f"{where}.w")
    height = _integer(layout["h"], f"{where}.h")

    if x < 0 or y < 0:
        raise StateError(f"{where}.x and {where}.y must be non-negative")
    if width < MIN_FIGURE_WIDTH:
        raise StateError(f"{where}.w must be at least {MIN_FIGURE_WIDTH}")
    if height < MIN_FIGURE_HEIGHT:
        raise StateError(f"{where}.h must be at least {MIN_FIGURE_HEIGHT}")
    if x + width > GRID_COLUMNS:
        raise StateError(f"{where} must fit within {GRID_COLUMNS} columns")
    if y + height > GRID_ROWS:
        raise StateError(f"{where} must fit within {GRID_ROWS} rows")


def validate_mappings(mappings: Any, where: str = "mappings") -> dict[str, Any]:
    """Validate the shape of a template's mapping dictionary.

    The read API owns the per-template contract (required keys, accepted types,
    and whitelisted columns). The dashboard only enforces JSON-safe column keys
    and values here, so a new geofig template does not require a state version.
    """

    if not isinstance(mappings, dict):
        raise StateError(f"{where} must be an object")
    for key, value in mappings.items():
        if not isinstance(key, str) or not key or len(key) > 120:
            raise StateError(f"{where} keys must be non-empty strings of at most 120 chars")
        if value is not None and (not isinstance(value, str) or not value or len(value) > 120):
            raise StateError(f"{where}.{key} must be a column name or null")
    return mappings


def normalize_chart_settings(settings: Any) -> dict[str, Any]:
    """Return generic chart settings with defaults filled in."""

    normalized = dict(DEFAULT_CHART_SETTINGS)
    if isinstance(settings, dict):
        for key in CHART_SETTING_KEYS:
            value = settings.get(key)
            if value is not None:
                normalized[key] = value
    return normalized


def validate_chart_settings(settings: Any, where: str = "chart_settings") -> dict[str, Any]:
    """Validate the generic presentation settings shared by all templates."""

    if not isinstance(settings, dict):
        raise StateError(f"{where} must be an object")
    _check_keys(settings, CHART_SETTING_KEYS, where, required=False)
    if "title" in settings:
        title = settings["title"]
        if not isinstance(title, str) or len(title) > 120:
            raise StateError(f"{where}.title must be a string of at most 120 chars")
    if "grid" in settings and not isinstance(settings["grid"], bool):
        raise StateError(f"{where}.grid must be a boolean")
    if "aspect" in settings and settings["aspect"] not in ASPECT_RATIOS:
        allowed = ", ".join(ASPECT_RATIOS)
        raise StateError(f"{where}.aspect must be one of {allowed}")
    for key in ("xscale", "yscale"):
        if key in settings and settings[key] not in AXIS_SCALES:
            allowed = ", ".join(AXIS_SCALES)
            raise StateError(f"{where}.{key} must be one of {allowed}")
    if "renderer" in settings and settings["renderer"] not in RENDERERS:
        allowed = ", ".join(RENDERERS)
        raise StateError(f"{where}.renderer must be one of {allowed}")
    return settings


def _validate_setting_value(value: Any, where: str) -> None:
    if value is None or isinstance(value, bool):
        return
    if isinstance(value, (int, float)):
        if not math.isfinite(float(value)):
            raise StateError(f"{where} must be finite")
        return
    if isinstance(value, str) and len(value) <= 500:
        return
    raise StateError(f"{where} must be a string, number, boolean or null")


def validate_template_settings(settings: Any, where: str = "template_settings") -> dict[str, Any]:
    """Validate per-template presentation values without knowing the template."""

    if not isinstance(settings, dict):
        raise StateError(f"{where} must be an object")
    if len(settings) > 64:
        raise StateError(f"{where} has too many templates")
    for template_key, values in settings.items():
        if not isinstance(template_key, str) or not template_key or len(template_key) > 120:
            raise StateError(f"{where} keys must be non-empty strings of at most 120 chars")
        if not isinstance(values, dict):
            raise StateError(f"{where}.{template_key} must be an object")
        if len(values) > 64:
            raise StateError(f"{where}.{template_key} has too many fields")
        for field_key, value in values.items():
            if not isinstance(field_key, str) or not field_key or len(field_key) > 120:
                raise StateError(
                    f"{where}.{template_key} keys must be non-empty strings of at most 120 chars"
                )
            _validate_setting_value(value, f"{where}.{template_key}.{field_key}")
    return settings


def normalize_template_settings(settings: Any) -> dict[str, dict[str, Any]]:
    """Return a copy of per-template values with any malformed entries dropped."""

    if not isinstance(settings, dict):
        return {}
    normalized: dict[str, dict[str, Any]] = {}
    for template_key, values in settings.items():
        if isinstance(template_key, str) and isinstance(values, dict):
            normalized[template_key] = {
                str(field_key): value for field_key, value in values.items()
            }
    return normalized


def normalize_figure(figure: dict[str, Any]) -> dict[str, Any]:
    """Return a normalized figure with defaults/legacy fields reconciled.

    Figures written before template-driven mappings stored ``aggregation``
    inside ``mappings`` and had no ``template`` key. Figures before v8 stored
    per-figure start/end/aggregation; v8 links figures to datasets instead.
    """

    normalized = dict(figure)
    mappings = dict(figure.get("mappings") or {})
    aggregation = normalized.get("aggregation")
    if aggregation is None:
        aggregation = mappings.get("aggregation", DEFAULT_AGGREGATION)
    mappings.pop("aggregation", None)
    normalized["template"] = normalized.get("template") or DEFAULT_TEMPLATE
    # Keep legacy field for migrated/read compat; chart rendering uses dataset.
    normalized["aggregation"] = aggregation
    normalized["mappings"] = mappings
    normalized["chart_settings"] = normalize_chart_settings(figure.get("chart_settings"))
    normalized["template_settings"] = normalize_template_settings(figure.get("template_settings"))
    dataset_id = normalized.get("dataset_id")
    if isinstance(dataset_id, str):
        dataset_id = dataset_id.strip() or None
    normalized["dataset_id"] = dataset_id
    if "source_filters" in normalized:
        try:
            normalized["source_filters"] = chart_sources.normalize_source_filters(
                normalized["source_filters"]
            )
        except chart_sources.ChartSourceError:
            pass
    # v8 figure settings no longer include per-figure date range.
    normalized.pop("start_date", None)
    normalized.pop("end_date", None)
    return normalized


def normalize_legend(legend: dict[str, Any]) -> dict[str, Any]:
    """Return a legend pane with optional fields filled in."""

    normalized = dict(legend)
    channels: list[str] = []
    for channel in legend.get("hidden_channels") or ():
        if channel in LEGEND_CHANNELS and channel not in channels:
            channels.append(channel)
    normalized["hidden_channels"] = channels
    return normalized


def normalize_state(data: dict[str, Any]) -> dict[str, Any]:
    """Return an in-memory state document with legacy/additive fields normalized."""

    normalized = dict(data)
    normalized["scenes"] = [
        {
            **scene,
            "figures": [normalize_figure(figure) for figure in scene["figures"]],
            "legends": [normalize_legend(legend) for legend in scene.get("legends", [])],
        }
        for scene in data["scenes"]
    ]
    normalized["datasets"] = [normalize_dataset(dataset) for dataset in data.get("datasets", [])]
    ui: dict[str, Any] = {}
    for label, entry in data.get("ui", {}).items():
        if isinstance(entry, dict):
            merged = default_ui()
            for key in UI_KEYS:
                if key in entry:
                    merged[key] = entry[key]
            ui[label] = merged
        else:
            ui[label] = entry
    normalized["ui"] = ui
    return normalized


def validate_figure_date(value: Any, where: str) -> str | None:
    """Validate a canonical ``YYYY-MM-DD`` figure date, allowing ``None``."""

    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise StateError(f"{where} must be YYYY-MM-DD or null")
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise StateError(f"{where} must be YYYY-MM-DD") from exc
    if parsed.isoformat() != value:
        raise StateError(f"{where} must be canonical YYYY-MM-DD")
    return value


def validate_figure_date_range(
    start_date: Any, end_date: Any, where: str = "figure"
) -> tuple[str | None, str | None]:
    """Validate both ends of a figure range together."""

    start = validate_figure_date(start_date, f"{where}.start_date")
    end = validate_figure_date(end_date, f"{where}.end_date")
    if (start is None) != (end is None):
        raise StateError(f"{where} requires both start_date and end_date")
    if (
        start is not None
        and end is not None
        and date.fromisoformat(start) > date.fromisoformat(end)
    ):
        raise StateError(f"{where}.end_date must be on or after start_date")
    return start, end


def _validate_figure(figure: Any, where: str, *, dataset_ids: set[str] | None = None) -> None:
    if not isinstance(figure, dict):
        raise StateError(f"{where} must be an object")
    _check_keys(figure, FIGURE_KEYS, where, required=False)
    missing = sorted(REQUIRED_FIGURE_KEYS - set(figure))
    if missing:
        raise StateError(f"{where} is missing keys: {', '.join(missing)}")

    _non_empty_string(figure["id"], f"{where}.id")
    _non_empty_string(figure["title"], f"{where}.title")
    _non_empty_string(figure["x_label"], f"{where}.x_label")
    _non_empty_string(figure["y_label"], f"{where}.y_label")
    if "template" in figure:
        template = _optional_string(figure["template"], f"{where}.template")
        if template is not None and len(template) > 120:
            raise StateError(f"{where}.template must be at most 120 chars")
    if "aggregation" in figure and figure["aggregation"] not in AGGREGATIONS:
        allowed = ", ".join(AGGREGATIONS)
        raise StateError(f"{where}.aggregation must be one of {allowed}")
    if "dataset_id" in figure and figure["dataset_id"] is not None:
        _non_empty_string(figure["dataset_id"], f"{where}.dataset_id")
    validate_mappings(figure["mappings"], f"{where}.mappings")
    if "chart_settings" in figure:
        validate_chart_settings(figure["chart_settings"], f"{where}.chart_settings")
    if "template_settings" in figure:
        validate_template_settings(figure["template_settings"], f"{where}.template_settings")
    validate_layout(figure["layout"], f"{where}.layout")
    # Legacy fields accepted for migration compatibility.
    if "start_date" in figure or "end_date" in figure:
        validate_figure_date_range(figure.get("start_date"), figure.get("end_date"), where)
    if "chart_source" in figure:
        try:
            chart_sources.validate_source(figure["chart_source"])
        except chart_sources.ChartSourceError as exc:
            raise StateError(f"{where}.chart_source is invalid: {exc}") from exc
    if "source_filters" in figure:
        try:
            chart_sources.normalize_source_filters(figure["source_filters"], f"{where}.source_filters")
        except chart_sources.ChartSourceError as exc:
            raise StateError(str(exc)) from exc
    _non_empty_string(figure["created_at"], f"{where}.created_at")
    _non_empty_string(figure["updated_at"], f"{where}.updated_at")


def _validate_legend(legend: Any, where: str, figure_ids: set[str]) -> None:
    if not isinstance(legend, dict):
        raise StateError(f"{where} must be an object")
    _check_keys(legend, LEGEND_KEYS, where, required=False)
    missing = sorted(REQUIRED_LEGEND_KEYS - set(legend))
    if missing:
        raise StateError(f"{where} is missing keys: {', '.join(missing)}")

    _non_empty_string(legend["id"], f"{where}.id")
    _non_empty_string(legend["title"], f"{where}.title")
    figure_id = _non_empty_string(legend["figure_id"], f"{where}.figure_id")
    if figure_id not in figure_ids:
        raise StateError(f"{where}.figure_id must reference a figure in the scene")

    hidden = legend.get("hidden_channels", [])
    if not isinstance(hidden, list):
        raise StateError(f"{where}.hidden_channels must be a list")
    seen: set[str] = set()
    for index, channel in enumerate(hidden):
        if channel not in LEGEND_CHANNELS:
            allowed = ", ".join(LEGEND_CHANNELS)
            raise StateError(f"{where}.hidden_channels[{index}] must be one of {allowed}")
        if channel in seen:
            raise StateError(f"{where}.hidden_channels[{index}] is a duplicate")
        seen.add(channel)

    validate_layout(legend["layout"], f"{where}.layout")
    _non_empty_string(legend["created_at"], f"{where}.created_at")
    _non_empty_string(legend["updated_at"], f"{where}.updated_at")


def _validate_scene(scene: Any, where: str, *, dataset_ids: set[str] | None = None) -> None:
    if not isinstance(scene, dict):
        raise StateError(f"{where} must be an object")
    _check_keys(scene, SCENE_KEYS, where, required=False)
    missing = sorted(REQUIRED_SCENE_KEYS - set(scene))
    if missing:
        raise StateError(f"{where} is missing keys: {', '.join(missing)}")

    _non_empty_string(scene["id"], f"{where}.id")
    _non_empty_string(scene["name"], f"{where}.name")
    _non_empty_string(scene["created_at"], f"{where}.created_at")
    _non_empty_string(scene["updated_at"], f"{where}.updated_at")

    figures = scene["figures"]
    if not isinstance(figures, list):
        raise StateError(f"{where}.figures must be a list")
    seen: set[str] = set()
    for index, figure in enumerate(figures):
        figure_where = f"{where}.figures[{index}]"
        _validate_figure(figure, figure_where, dataset_ids=dataset_ids)
        figure_id = figure["id"]
        if figure_id in seen:
            raise StateError(f"{figure_where}.id is a duplicate")
        seen.add(figure_id)

    legends = scene.get("legends", [])
    if not isinstance(legends, list):
        raise StateError(f"{where}.legends must be a list")
    seen_legends: set[str] = set()
    for index, legend in enumerate(legends):
        legend_where = f"{where}.legends[{index}]"
        _validate_legend(legend, legend_where, seen)
        legend_id = legend["id"]
        if legend_id in seen_legends:
            raise StateError(f"{legend_where}.id is a duplicate")
        seen_legends.add(legend_id)


def _number(value: Any, where: str) -> float | int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise StateError(f"{where} must be a number")
    if isinstance(value, float) and not math.isfinite(value):
        raise StateError(f"{where} must be finite")
    return value


def _validate_operation(operation: Any, where: str) -> None:
    if not isinstance(operation, dict):
        raise StateError(f"{where} must be an object")
    _check_keys(operation, OPERATION_KEYS, where, required=False)
    op_type = operation.get("type")
    if op_type not in OPERATION_TYPES:
        allowed = ", ".join(OPERATION_TYPES)
        raise StateError(f"{where}.type must be one of {allowed}")

    required = {
        "column_filter": COLUMN_FILTER_KEYS,
        "date_range": DATE_RANGE_KEYS,
        "value_range": VALUE_RANGE_KEYS,
    }[op_type]
    _check_keys(operation, required, where, required=True)
    _non_empty_string(operation["id"], f"{where}.id")
    _non_empty_string(operation["field"], f"{where}.field")

    if op_type == "column_filter":
        _scalar_list(operation["include"], f"{where}.include")
        _scalar_list(operation["exclude"], f"{where}.exclude")
    elif op_type == "date_range":
        _number_or_string(operation["start"], f"{where}.start")
        _number_or_string(operation["end"], f"{where}.end")
    else:
        _number(operation["min"], f"{where}.min")
        _number(operation["max"], f"{where}.max")


def _normalize_frame(frame: Any) -> dict[str, Any]:
    normalized = dict(DEFAULT_DATASET_FRAME)
    if not isinstance(frame, dict):
        return normalized
    for key in DATASET_FRAME_KEYS:
        if key in frame and frame[key] is not None:
            normalized[key] = frame[key]
    return normalized


def _legacy_frame_from_aggregation_window(sync: Mapping[str, Any]) -> dict[str, Any] | None:
    window = sync.get("aggregation_window")
    if not isinstance(window, dict):
        return None
    frame = dict(DEFAULT_DATASET_FRAME)
    saw = False
    for key in DATASET_FRAME_KEYS:
        if key in window and window[key] is not None:
            frame[key] = window[key]
            saw = True
    return frame if saw else None


def normalize_dataset_sync(sync: Any) -> dict[str, Any]:
    """Return dataset sync settings with defaults filled in.

    Reads legacy ``aggregation_window`` for migration compatibility, but the
    normalized result always emits ``frame``/window fields and never
    ``aggregation_window``.
    """

    normalized = default_dataset_sync()
    if not isinstance(sync, dict):
        return normalized

    for key in ("enabled", "refresh_interval_hours", "aggregation_method", "window_days", "window_end_mode"):
        if key in sync and sync[key] is not None:
            normalized[key] = sync[key]

    # window_end_date may be explicitly null; preserve explicit key when present.
    if "window_end_date" in sync:
        normalized["window_end_date"] = sync["window_end_date"]

    legacy_frame = _legacy_frame_from_aggregation_window(sync)
    if "frame" in sync and sync["frame"] is not None:
        normalized["frame"] = _normalize_frame(sync["frame"])
    elif legacy_frame is not None:
        normalized["frame"] = _normalize_frame(legacy_frame)
    else:
        normalized["frame"] = dict(DEFAULT_DATASET_FRAME)

    # Preserve explicit values; validation enforces consistency. Defaults already
    # provide a safe today/null window when fields are absent.
    mode = normalized.get("window_end_mode")
    if mode is None:
        normalized["window_end_mode"] = "today"
    if normalized.get("window_end_mode") == "today" and "window_end_date" not in sync:
        normalized["window_end_date"] = None
    return normalized


def _validate_frame(frame: Any, where: str) -> None:
    if not isinstance(frame, dict):
        raise StateError(f"{where} must be an object")
    _check_keys(frame, DATASET_FRAME_KEYS, where, required=False)
    if "size" in frame:
        size = _integer(frame["size"], f"{where}.size")
        if size < 1:
            raise StateError(f"{where}.size must be at least 1")
    if "unit" in frame:
        unit = frame["unit"]
        if unit not in AGGREGATION_WINDOWS:
            allowed = ", ".join(AGGREGATION_WINDOWS)
            raise StateError(f"{where}.unit must be one of {allowed}")


def validate_dataset_sync(sync: Any, where: str = "sync") -> dict[str, Any]:
    if not isinstance(sync, dict):
        raise StateError(f"{where} must be an object")
    _check_keys(sync, DATASET_SYNC_KEYS, where, required=False)

    if "enabled" in sync and not isinstance(sync["enabled"], bool):
        raise StateError(f"{where}.enabled must be a boolean")

    if "refresh_interval_hours" in sync:
        refresh = _integer(sync["refresh_interval_hours"], f"{where}.refresh_interval_hours")
        if refresh < 1:
            raise StateError(f"{where}.refresh_interval_hours must be at least 1")

    if "aggregation_method" in sync:
        method = sync["aggregation_method"]
        if method not in DATASET_AGGREGATIONS:
            allowed = ", ".join(DATASET_AGGREGATIONS)
            raise StateError(f"{where}.aggregation_method must be one of {allowed}")

    if "window_days" in sync:
        window_days = _integer(sync["window_days"], f"{where}.window_days")
        if window_days < 1:
            raise StateError(f"{where}.window_days must be at least 1")

    mode = sync.get("window_end_mode")
    if "window_end_mode" in sync:
        if mode not in WINDOW_END_MODES:
            allowed = ", ".join(WINDOW_END_MODES)
            raise StateError(f"{where}.window_end_mode must be one of {allowed}")

    if "window_end_date" in sync:
        end_date = sync["window_end_date"]
        if end_date is not None:
            if not isinstance(end_date, str):
                raise StateError(f"{where}.window_end_date must be YYYY-MM-DD or null")
            try:
                parsed = date.fromisoformat(end_date)
            except ValueError as exc:
                raise StateError(f"{where}.window_end_date must be YYYY-MM-DD or null") from exc
            if parsed.isoformat() != end_date:
                raise StateError(f"{where}.window_end_date must be canonical YYYY-MM-DD")

    if mode == "fixed_date":
        if not isinstance(sync.get("window_end_date"), str):
            raise StateError(f"{where}.window_end_date is required when window_end_mode is fixed_date")
    elif "window_end_date" in sync and sync["window_end_date"] is not None and mode != "fixed_date":
        # explicit date without fixed mode is inconsistent
        raise StateError(f"{where}.window_end_date must be null when window_end_mode is today")

    if "frame" in sync:
        _validate_frame(sync["frame"], f"{where}.frame")

    # Accept legacy aggregation_window for compat reads, but validate its shape.
    if "aggregation_window" in sync:
        window = sync["aggregation_window"]
        if not isinstance(window, dict):
            raise StateError(f"{where}.aggregation_window must be an object")
        _check_keys(
            window,
            DATASET_AGGREGATION_WINDOW_KEYS,
            f"{where}.aggregation_window",
            required=False,
        )
        _validate_frame(window, f"{where}.aggregation_window")

    return sync


def normalize_dataset_sources(sources: Any) -> list[str]:
    if not isinstance(sources, list):
        return []
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in sources:
        if not isinstance(item, str):
            continue
        value = item.strip()
        if not value or value in seen:
            continue
        seen.add(value)
        cleaned.append(value)
    return cleaned


def validate_dataset_sources(sources: Any, where: str = "sources") -> list[str]:
    if not isinstance(sources, list):
        raise StateError(f"{where} must be a list")
    cleaned: list[str] = []
    seen: set[str] = set()
    for index, item in enumerate(sources):
        value = _non_empty_string(item, f"{where}[{index}]")
        if value in seen:
            raise StateError(f"{where}[{index}] is a duplicate")
        seen.add(value)
        cleaned.append(value)
    return cleaned


def normalize_dataset(dataset: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(dataset)
    normalized["operations"] = list(dataset.get("operations", []))
    normalized["sources"] = normalize_dataset_sources(dataset.get("sources", []))
    normalized["sync"] = normalize_dataset_sync(dataset.get("sync"))
    return normalized


def _validate_dataset(dataset: Any, where: str) -> None:
    if not isinstance(dataset, dict):
        raise StateError(f"{where} must be an object")
    _check_keys(dataset, DATASET_KEYS, where, required=False)
    missing = sorted(REQUIRED_DATASET_KEYS - set(dataset))
    if missing:
        raise StateError(f"{where} is missing keys: {', '.join(missing)}")

    _non_empty_string(dataset["id"], f"{where}.id")
    _non_empty_string(dataset["name"], f"{where}.name")
    _non_empty_string(dataset["created_at"], f"{where}.created_at")
    _non_empty_string(dataset["updated_at"], f"{where}.updated_at")

    operations = dataset["operations"]
    if not isinstance(operations, list):
        raise StateError(f"{where}.operations must be a list")
    seen: set[str] = set()
    for index, operation in enumerate(operations):
        op_where = f"{where}.operations[{index}]"
        _validate_operation(operation, op_where)
        op_id = operation["id"]
        if op_id in seen:
            raise StateError(f"{op_where}.id is a duplicate")
        seen.add(op_id)

    if "sources" in dataset:
        validate_dataset_sources(dataset["sources"], f"{where}.sources")
    if "sync" in dataset:
        validate_dataset_sync(dataset["sync"], f"{where}.sync")


def validate_ui(entry: Any, where: str = "ui") -> None:
    if not isinstance(entry, dict):
        raise StateError(f"{where} must be an object")
    _check_keys(entry, UI_KEYS, where, required=False)

    if "selected_scene_id" in entry:
        _optional_string(entry["selected_scene_id"], f"{where}.selected_scene_id")
    if "selected_figure_id" in entry:
        _optional_string(entry["selected_figure_id"], f"{where}.selected_figure_id")
    if "selected_legend_id" in entry:
        _optional_string(entry["selected_legend_id"], f"{where}.selected_legend_id")
    if "selected_dataset_id" in entry:
        _optional_string(entry["selected_dataset_id"], f"{where}.selected_dataset_id")
    if entry.get("selected_figure_id") is not None and entry.get("selected_legend_id") is not None:
        raise StateError(f"{where} cannot select a figure and a legend at the same time")
    if "scenes_tray_collapsed" in entry and not isinstance(entry["scenes_tray_collapsed"], bool):
        raise StateError(f"{where}.scenes_tray_collapsed must be a boolean")
    if "page" in entry:
        page = entry["page"]
        if page not in PAGES:
            allowed = ", ".join(PAGES)
            raise StateError(f"{where}.page must be one of: {allowed}")


def validate_state(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise StateError("state must be a JSON object")
    if data.get("version") != STATE_VERSION:
        raise StateError(f"unsupported state version {data.get('version')!r}")
    _check_keys(data, STATE_KEYS, "state", required=False)
    missing = sorted(REQUIRED_STATE_KEYS - set(data))
    if missing:
        raise StateError(f"state is missing keys: {', '.join(missing)}")

    scenes = data["scenes"]
    if not isinstance(scenes, list):
        raise StateError("state.scenes must be a list")

    datasets = data.get("datasets", [])
    if not isinstance(datasets, list):
        raise StateError("state.datasets must be a list")
    dataset_ids: set[str] = set()
    for index, dataset in enumerate(datasets):
        where = f"state.datasets[{index}]"
        _validate_dataset(dataset, where)
        dataset_id = dataset["id"]
        if dataset_id in dataset_ids:
            raise StateError(f"{where}.id is a duplicate")
        dataset_ids.add(dataset_id)

    scene_ids: set[str] = set()
    figure_ids: set[str] = set()
    legend_ids: set[str] = set()
    for index, scene in enumerate(scenes):
        where = f"state.scenes[{index}]"
        _validate_scene(scene, where, dataset_ids=dataset_ids)
        scene_id = scene["id"]
        if scene_id in scene_ids:
            raise StateError(f"{where}.id is a duplicate")
        scene_ids.add(scene_id)
        for figure in scene["figures"]:
            figure_id = figure["id"]
            if figure_id in figure_ids:
                raise StateError(f"figure id {figure_id!r} is a duplicate")
            figure_ids.add(figure_id)
        for legend in scene.get("legends", []):
            legend_id = legend["id"]
            if legend_id in legend_ids:
                raise StateError(f"legend id {legend_id!r} is a duplicate")
            legend_ids.add(legend_id)

    ui = data["ui"]
    if not isinstance(ui, dict):
        raise StateError("state.ui must be an object")
    for label, entry in ui.items():
        if not isinstance(label, str) or not label.strip():
            raise StateError("state.ui keys must be non-empty strings")
        validate_ui(entry, f"state.ui[{label!r}]")
        if isinstance(entry, dict):
            selected_dataset_id = entry.get("selected_dataset_id")
            if selected_dataset_id is not None and selected_dataset_id not in dataset_ids:
                raise StateError(
                    f"state.ui[{label!r}].selected_dataset_id must reference a dataset"
                )

    return data


class StateStore:
    """Load, validate, and atomically persist the dashboard state file."""

    def __init__(self, directory: Path | str) -> None:
        self.directory = Path(directory)
        self.path = self.directory / STATE_FILENAME
        self.backup_path = self.directory / BACKUP_FILENAME
        self.archive_v1_path = self.directory / ARCHIVE_V1_FILENAME
        self.archive_v2_path = self.directory / ARCHIVE_V2_FILENAME
        self.archive_v3_path = self.directory / ARCHIVE_V3_FILENAME
        self.lock_path = self.directory / LOCK_FILENAME
        self._lock = FileLock(str(self.lock_path))
        self._mutex = threading.RLock()

    def ensure(self) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.directory, 0o700)
        except OSError:
            pass
        with self._mutex, self._lock:
            if not self.path.exists():
                self._write_unlocked(default_state())
            else:
                self._load_unlocked()

    def load(self) -> dict[str, Any]:
        with self._mutex, self._lock:
            return self._load_unlocked()

    def mutate(self, operation: Callable[[dict[str, Any]], Any]) -> tuple[dict[str, Any], Any]:
        with self._mutex, self._lock:
            data = self._load_unlocked()
            result = operation(data)
            validate_state(data)
            self._write_unlocked(data)
            return data, result

    def _load_unlocked(self) -> dict[str, Any]:
        if not self.path.exists():
            return default_state()
        data = self._read_unlocked()
        version = data.get("version")
        if isinstance(version, int) and not isinstance(version, bool):
            if version == 1:
                self._archive_unlocked(self.archive_v1_path, "version 1")
                fresh = default_state()
                self._write_unlocked(fresh)
                return fresh
            if version == 2:
                self._archive_unlocked(self.archive_v2_path, "version 2")
                fresh = default_state()
                self._write_unlocked(fresh)
                return fresh
            if version == 3:
                self._archive_unlocked(self.archive_v3_path, "version 3")
                fresh = default_state()
                self._write_unlocked(fresh)
                return fresh
            if version == 4:
                migrated = dict(data)
                migrated["version"] = 5
                migrated.setdefault("datasets", [])
                migrated.setdefault("ui", {})
                data = migrated
                version = 5
            if version == 5:
                migrated = dict(data)
                migrated["version"] = 6
                migrated.setdefault("datasets", [])
                migrated.setdefault("ui", {})
                data = migrated
                version = 6
            if version == 6:
                migrated = dict(data)
                migrated["version"] = 7
                migrated.setdefault("datasets", [])
                migrated.setdefault("ui", {})
                data = migrated
                version = 7
            if version == 7:
                migrated = dict(data)
                migrated["version"] = STATE_VERSION
                migrated.setdefault("datasets", [])
                migrated.setdefault("ui", {})
                scenes = migrated.get("scenes")
                if isinstance(scenes, list):
                    for scene in scenes:
                        if not isinstance(scene, dict):
                            continue
                        figures = scene.get("figures")
                        if not isinstance(figures, list):
                            continue
                        for figure in figures:
                            if not isinstance(figure, dict):
                                continue
                            figure.setdefault("dataset_id", None)
                            figure.pop("start_date", None)
                            figure.pop("end_date", None)
                            # aggregation remains tolerated by schema for compat but is no longer a figure setting.
                migrated = normalize_state(validate_state(migrated))
                self._write_unlocked(migrated)
                return migrated
        return normalize_state(validate_state(data))

    def _read_unlocked(self) -> dict[str, Any]:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except OSError as exc:
            raise StateError(f"cannot read {self.path}: {exc}") from exc
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise StateError(f"{self.path} is not valid JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise StateError("state must be a JSON object")
        return data

    def _archive_unlocked(self, destination: Path, label: str) -> None:
        try:
            shutil.copy2(self.path, destination)
        except OSError as exc:
            raise StateError(f"cannot archive {label} state: {exc}") from exc

    def _write_unlocked(self, data: dict[str, Any]) -> None:
        validate_state(data)
        text = json.dumps(data, indent=2, sort_keys=False) + "\n"
        temporary = self.path.with_name(self.path.name + ".tmp")
        with temporary.open("w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())

        if self.path.exists():
            try:
                shutil.copy2(self.path, self.backup_path)
            except OSError:
                pass

        os.replace(temporary, self.path)
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass
