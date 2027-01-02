"""Shared scene and figure operations over the current state document.

The domain layer is plain Python so it can be tested without Panel. Every
function mutates the state dictionary in place; persistence is the caller's job
through :class:`transducer_dashboard.state.StateStore`.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from . import chart_sources
from .datasets import find_dataset
from .state import (
    AGGREGATIONS,
    DEFAULT_AGGREGATION,
    DEFAULT_CHART_SETTINGS,
    DEFAULT_FIGURE_HEIGHT,
    DEFAULT_FIGURE_WIDTH,
    DEFAULT_MAPPINGS,
    DEFAULT_TEMPLATE,
    DEFAULT_X_LABEL,
    DEFAULT_Y_LABEL,
    GRID_COLUMNS,
    GRID_ROWS,
    LEGEND_CHANNELS,
    MIN_FIGURE_HEIGHT,
    MIN_FIGURE_WIDTH,
    UI_KEYS,
    StateError,
    default_ui,
    normalize_chart_settings,
    validate_chart_settings,
    validate_figure_date_range,
    validate_layout,
    validate_mappings,
    validate_template_settings,
    validate_ui,
)

DEFAULT_FIGURE_TITLE = "Untitled figure"
DEFAULT_LEGEND_TITLE = "Legend"
# Distinguishes "not supplied" from an explicit null when clearing a date.
_UNSET = object()
DEFAULT_SCENE_PREFIX = "Scene"


class SceneError(RuntimeError):
    pass


class SceneNotFound(SceneError):
    pass


class FigureNotFound(SceneError):
    pass


class LegendNotFound(SceneError):
    pass


class SceneFull(SceneError):
    pass


def _now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def new_id() -> str:
    return uuid.uuid4().hex


def _require_label(label: str) -> None:
    if not isinstance(label, str) or not label.strip():
        raise SceneError("token label must be a non-empty string")


def find_scene(state: dict[str, Any], scene_id: str) -> dict[str, Any] | None:
    for scene in state.get("scenes", []):
        if scene.get("id") == scene_id:
            return scene
    return None


def get_scene(state: dict[str, Any], scene_id: str) -> dict[str, Any]:
    scene = find_scene(state, scene_id)
    if scene is None:
        raise SceneNotFound("scene not found")
    return scene


def find_figure(scene: dict[str, Any], figure_id: str) -> dict[str, Any] | None:
    for figure in scene.get("figures", []):
        if figure.get("id") == figure_id:
            return figure
    return None


def get_figure(
    state: dict[str, Any], scene_id: str, figure_id: str
) -> dict[str, Any]:
    scene = get_scene(state, scene_id)
    figure = find_figure(scene, figure_id)
    if figure is None:
        raise FigureNotFound("figure not found")
    return figure


def find_legend(scene: dict[str, Any], legend_id: str) -> dict[str, Any] | None:
    for legend in scene.get("legends", []):
        if legend.get("id") == legend_id:
            return legend
    return None


def get_legend(
    state: dict[str, Any], scene_id: str, legend_id: str
) -> dict[str, Any]:
    scene = get_scene(state, scene_id)
    legend = find_legend(scene, legend_id)
    if legend is None:
        raise LegendNotFound("legend not found")
    return legend


def next_scene_name(state: dict[str, Any]) -> str:
    names = {scene.get("name") for scene in state.get("scenes", [])}
    index = 1
    while f"{DEFAULT_SCENE_PREFIX} {index}" in names:
        index += 1
    return f"{DEFAULT_SCENE_PREFIX} {index}"


def create_scene(state: dict[str, Any], name: str | None = None) -> dict[str, Any]:
    if name is None:
        cleaned = next_scene_name(state)
    else:
        if not isinstance(name, str) or not name.strip():
            raise SceneError("scene name must not be blank")
        cleaned = name.strip()

    now = _now()
    scene = {
        "id": new_id(),
        "name": cleaned,
        "figures": [],
        "legends": [],
        "created_at": now,
        "updated_at": now,
    }
    state.setdefault("scenes", []).append(scene)
    return scene


def delete_scene(state: dict[str, Any], scene_id: str) -> None:
    scenes = state.setdefault("scenes", [])
    for index, scene in enumerate(scenes):
        if scene.get("id") == scene_id:
            removed = scenes.pop(index)
            break
    else:
        raise SceneNotFound("scene not found")

    removed_figures = {
        figure.get("id") for figure in removed.get("figures", [])
    }
    removed_legends = {
        legend.get("id") for legend in removed.get("legends", [])
    }
    for ui in state.setdefault("ui", {}).values():
        if ui.get("selected_scene_id") == scene_id:
            ui["selected_scene_id"] = None
            ui["selected_figure_id"] = None
            ui["selected_legend_id"] = None
        elif ui.get("selected_figure_id") in removed_figures:
            ui["selected_figure_id"] = None
        elif ui.get("selected_legend_id") in removed_legends:
            ui["selected_legend_id"] = None


def _overlaps(first: dict[str, Any], second: dict[str, Any]) -> bool:
    return (
        first["x"] < second["x"] + second["w"]
        and second["x"] < first["x"] + first["w"]
        and first["y"] < second["y"] + second["h"]
        and second["y"] < first["y"] + first["h"]
    )


def _cell_is_free(
    items: list[dict[str, Any]], x: int, y: int, width: int, height: int
) -> bool:
    candidate = {"x": x, "y": y, "w": width, "h": height}
    return not any(_overlaps(candidate, item["layout"]) for item in items)


def _scene_items(scene: dict[str, Any]) -> list[dict[str, Any]]:
    """Every positioned item in a scene: figures first, then legend panes."""

    return [*scene.get("figures", []), *scene.get("legends", [])]


def find_free_slot(
    figures: list[dict[str, Any]],
    width: int = DEFAULT_FIGURE_WIDTH,
    height: int = DEFAULT_FIGURE_HEIGHT,
) -> tuple[int, int] | None:
    """Return the first free cell that fits a figure, scanning top to bottom."""

    if width > GRID_COLUMNS or width < MIN_FIGURE_WIDTH or height < MIN_FIGURE_HEIGHT:
        return None
    if height > GRID_ROWS:
        return None
    for y in range(0, GRID_ROWS - height + 1):
        for x in range(0, GRID_COLUMNS - width + 1):
            if _cell_is_free(figures, x, y, width, height):
                return x, y
    return None


def _validate_span(x: int, y: int, width: int, height: int) -> None:
    if isinstance(x, bool) or not isinstance(x, int) or x < 0:
        raise SceneError("x must be a non-negative integer")
    if isinstance(y, bool) or not isinstance(y, int) or y < 0:
        raise SceneError("y must be a non-negative integer")
    if isinstance(width, bool) or not isinstance(width, int) or width < MIN_FIGURE_WIDTH:
        raise SceneError(f"w must be at least {MIN_FIGURE_WIDTH}")
    if isinstance(height, bool) or not isinstance(height, int) or height < MIN_FIGURE_HEIGHT:
        raise SceneError(f"h must be at least {MIN_FIGURE_HEIGHT}")
    if x + width > GRID_COLUMNS:
        raise SceneError(f"x + w must not exceed {GRID_COLUMNS}")
    if y + height > GRID_ROWS:
        raise SceneError(f"y + h must not exceed {GRID_ROWS}")


def add_figure(
    state: dict[str, Any],
    scene_id: str,
    x: int,
    y: int,
    *,
    dataset_id: str | None = None,
    start_date: Any = None,
    end_date: Any = None,
) -> dict[str, Any]:
    """Add a default-size figure at the cell, falling back to the first free slot."""

    scene = get_scene(state, scene_id)
    if isinstance(x, bool) or not isinstance(x, int) or x < 0:
        raise SceneError("x must be a non-negative integer")
    if isinstance(y, bool) or not isinstance(y, int) or y < 0:
        raise SceneError("y must be a non-negative integer")
    if x >= GRID_COLUMNS:
        raise SceneError(f"x must be less than {GRID_COLUMNS}")

    items = _scene_items(scene)
    width = DEFAULT_FIGURE_WIDTH
    height = DEFAULT_FIGURE_HEIGHT
    if (
        x + width > GRID_COLUMNS
        or y + height > GRID_ROWS
        or not _cell_is_free(items, x, y, width, height)
    ):
        slot = find_free_slot(items, width, height)
        if slot is None:
            raise SceneFull("the scene has no room for another figure")
        x, y = slot

    return _append_figure(
        scene, x, y, width, height, dataset_id=dataset_id, start_date=start_date, end_date=end_date
    )


def add_figure_at(
    state: dict[str, Any],
    scene_id: str,
    x: int,
    y: int,
    width: int,
    height: int,
    *,
    dataset_id: str | None = None,
    start_date: Any = None,
    end_date: Any = None,
) -> dict[str, Any]:
    """Add a figure with the exact layout the user painted."""

    scene = get_scene(state, scene_id)
    _validate_span(x, y, width, height)

    if not _cell_is_free(_scene_items(scene), x, y, width, height):
        raise SceneError("the selected cells are already occupied")
    return _append_figure(
        scene, x, y, width, height, dataset_id=dataset_id, start_date=start_date, end_date=end_date
    )


def _append_figure(
    scene: dict[str, Any],
    x: int,
    y: int,
    width: int,
    height: int,
    *,
    dataset_id: str | None = None,
    start_date: Any = None,
    end_date: Any = None,
) -> dict[str, Any]:
    # Legacy start/end args are accepted for compatibility but v8 figures use dataset_id.
    if start_date is not None or end_date is not None:
        try:
            validate_figure_date_range(start_date, end_date)
        except StateError as exc:
            raise SceneError(str(exc)) from exc
    now = _now()
    figure = {
        "id": new_id(),
        "title": DEFAULT_FIGURE_TITLE,
        "x_label": DEFAULT_X_LABEL,
        "y_label": DEFAULT_Y_LABEL,
        "template": DEFAULT_TEMPLATE,
        "mappings": dict(DEFAULT_MAPPINGS),
        "chart_settings": dict(DEFAULT_CHART_SETTINGS),
        "template_settings": {},
        "dataset_id": dataset_id,
        "layout": {"x": x, "y": y, "w": width, "h": height},
        "created_at": now,
        "updated_at": now,
    }
    scene.setdefault("figures", []).append(figure)
    scene["updated_at"] = now
    return figure


def _default_legend_figure(scene: dict[str, Any]) -> str:
    figures = scene.get("figures", [])
    if not figures:
        raise SceneError("add a figure before adding a legend")
    return figures[0]["id"]


def add_legend(
    state: dict[str, Any],
    scene_id: str,
    x: int,
    y: int,
    *,
    figure_id: str | None = None,
    title: str | None = None,
) -> dict[str, Any]:
    """Add a default-size legend pane linked to a figure in the scene."""

    scene = get_scene(state, scene_id)
    if isinstance(x, bool) or not isinstance(x, int) or x < 0:
        raise SceneError("x must be a non-negative integer")
    if isinstance(y, bool) or not isinstance(y, int) or y < 0:
        raise SceneError("y must be a non-negative integer")
    if x >= GRID_COLUMNS:
        raise SceneError(f"x must be less than {GRID_COLUMNS}")

    items = _scene_items(scene)
    width = DEFAULT_FIGURE_WIDTH
    height = DEFAULT_FIGURE_HEIGHT
    if (
        x + width > GRID_COLUMNS
        or y + height > GRID_ROWS
        or not _cell_is_free(items, x, y, width, height)
    ):
        slot = find_free_slot(items, width, height)
        if slot is None:
            raise SceneFull("the scene has no room for another legend")
        x, y = slot

    return _append_legend(
        scene, x, y, width, height, figure_id=figure_id, title=title
    )


def add_legend_at(
    state: dict[str, Any],
    scene_id: str,
    x: int,
    y: int,
    width: int,
    height: int,
    *,
    figure_id: str | None = None,
    title: str | None = None,
) -> dict[str, Any]:
    """Add a legend pane with the exact layout the user painted."""

    scene = get_scene(state, scene_id)
    _validate_span(x, y, width, height)

    if not _cell_is_free(_scene_items(scene), x, y, width, height):
        raise SceneError("the selected cells are already occupied")
    return _append_legend(
        scene, x, y, width, height, figure_id=figure_id, title=title
    )


def _append_legend(
    scene: dict[str, Any],
    x: int,
    y: int,
    width: int,
    height: int,
    *,
    figure_id: str | None = None,
    title: str | None = None,
) -> dict[str, Any]:
    link = figure_id or _default_legend_figure(scene)
    if find_figure(scene, link) is None:
        raise SceneError("linked figure is not in the scene")
    if title is None:
        cleaned = DEFAULT_LEGEND_TITLE
    else:
        if not isinstance(title, str) or not title.strip():
            raise SceneError("legend title must not be blank")
        cleaned = title.strip()

    now = _now()
    legend = {
        "id": new_id(),
        "title": cleaned,
        "figure_id": link,
        "hidden_channels": [],
        "layout": {"x": x, "y": y, "w": width, "h": height},
        "created_at": now,
        "updated_at": now,
    }
    scene.setdefault("legends", []).append(legend)
    scene["updated_at"] = now
    return legend


def update_legend(
    state: dict[str, Any],
    scene_id: str,
    legend_id: str,
    *,
    title: str | None = None,
    figure_id: str | None = None,
    hidden_channels: list[str] | None = None,
) -> dict[str, Any]:
    scene = get_scene(state, scene_id)
    legend = get_legend(state, scene_id, legend_id)

    if title is not None:
        if not isinstance(title, str) or not title.strip():
            raise SceneError("legend title must not be blank")
        legend["title"] = title.strip()
    if figure_id is not None:
        if find_figure(scene, figure_id) is None:
            raise SceneError("linked figure is not in the scene")
        legend["figure_id"] = figure_id
    if hidden_channels is not None:
        if not isinstance(hidden_channels, list):
            raise SceneError("hidden channels must be a list")
        cleaned: list[str] = []
        for channel in hidden_channels:
            if channel not in LEGEND_CHANNELS:
                allowed = ", ".join(LEGEND_CHANNELS)
                raise SceneError(f"hidden channels must be among {allowed}")
            if channel not in cleaned:
                cleaned.append(channel)
        legend["hidden_channels"] = cleaned

    now = _now()
    legend["updated_at"] = now
    scene["updated_at"] = now
    return legend


def delete_legend(
    state: dict[str, Any], scene_id: str, legend_id: str
) -> None:
    scene = get_scene(state, scene_id)
    legends = scene.setdefault("legends", [])
    for index, legend in enumerate(legends):
        if legend.get("id") == legend_id:
            del legends[index]
            break
    else:
        raise LegendNotFound("legend not found")

    scene["updated_at"] = _now()
    for ui in state.setdefault("ui", {}).values():
        if ui.get("selected_legend_id") == legend_id:
            ui["selected_legend_id"] = None


def update_figure(
    state: dict[str, Any],
    scene_id: str,
    figure_id: str,
    *,
    title: str | None = None,
    x_label: str | None = None,
    y_label: str | None = None,
    template: str | None = None,
    dataset_id: Any = _UNSET,
    aggregation: str | None = None,
    mappings: dict[str, Any] | None = None,
    chart_settings: dict[str, Any] | None = None,
    template_settings: dict[str, Any] | None = None,
    start_date: Any = _UNSET,
    end_date: Any = _UNSET,
    chart_source: str | None = None,
    source_filters: dict[str, Any] | None = None,
) -> dict[str, Any]:
    figure = get_figure(state, scene_id, figure_id)

    for field, value in (("title", title), ("x_label", x_label), ("y_label", y_label)):
        if value is not None:
            if not isinstance(value, str) or not value.strip():
                raise SceneError(f"{field} must not be blank")
            figure[field] = value.strip()
    if template is not None:
        if not isinstance(template, str) or not template.strip():
            raise SceneError("template must not be blank")
        figure["template"] = template.strip()
    if dataset_id is not _UNSET:
        if dataset_id is None or dataset_id == "":
            figure["dataset_id"] = None
        elif not isinstance(dataset_id, str) or not dataset_id.strip():
            raise SceneError("dataset_id must be a dataset id or null")
        else:
            dsid = dataset_id.strip()
            if find_dataset(state, dsid) is None:
                raise SceneError("dataset_id must reference an existing dataset")
            figure["dataset_id"] = dsid
    if aggregation is not None:
        # Legacy compatibility; figure UI no longer exposes this.
        if aggregation not in AGGREGATIONS:
            allowed = ", ".join(AGGREGATIONS)
            raise SceneError(f"aggregation must be one of {allowed}")
        figure["aggregation"] = aggregation
    if start_date is not _UNSET or end_date is not _UNSET:
        candidate_start = (
            start_date if start_date is not _UNSET else figure.get("start_date")
        )
        candidate_end = end_date if end_date is not _UNSET else figure.get("end_date")
        try:
            figure["start_date"], figure["end_date"] = validate_figure_date_range(
                candidate_start, candidate_end
            )
        except StateError as exc:
            raise SceneError(str(exc)) from exc
    if mappings is not None:
        try:
            figure["mappings"] = dict(validate_mappings(mappings))
        except StateError as exc:
            raise SceneError(str(exc)) from exc
    if chart_settings is not None:
        try:
            settings = normalize_chart_settings(
                validate_chart_settings(chart_settings)
            )
            if isinstance(settings["title"], str):
                settings["title"] = settings["title"].strip()
            figure["chart_settings"] = settings
        except StateError as exc:
            raise SceneError(str(exc)) from exc
    if template_settings is not None:
        try:
            figure["template_settings"] = dict(
                validate_template_settings(template_settings)
            )
        except StateError as exc:
            raise SceneError(str(exc)) from exc
    if chart_source is not None:
        try:
            figure["chart_source"] = chart_sources.validate_source(chart_source)
        except chart_sources.ChartSourceError as exc:
            raise SceneError(str(exc)) from exc
    if source_filters is not None:
        try:
            figure["source_filters"] = chart_sources.normalize_source_filters(source_filters)
        except chart_sources.ChartSourceError as exc:
            raise SceneError(str(exc)) from exc

    now = _now()
    figure["updated_at"] = now
    get_scene(state, scene_id)["updated_at"] = now
    return figure


def delete_figure(
    state: dict[str, Any], scene_id: str, figure_id: str
) -> None:
    scene = get_scene(state, scene_id)
    figures = scene.setdefault("figures", [])
    for index, figure in enumerate(figures):
        if figure.get("id") == figure_id:
            del figures[index]
            break
    else:
        raise FigureNotFound("figure not found")

    # A legend pane cannot outlive the figure it describes.
    removed_legends = {
        legend["id"]
        for legend in scene.setdefault("legends", [])
        if legend.get("figure_id") == figure_id
    }
    scene["legends"] = [
        legend
        for legend in scene["legends"]
        if legend.get("figure_id") != figure_id
    ]

    scene["updated_at"] = _now()
    for ui in state.setdefault("ui", {}).values():
        if ui.get("selected_figure_id") == figure_id:
            ui["selected_figure_id"] = None
        if ui.get("selected_legend_id") in removed_legends:
            ui["selected_legend_id"] = None


def update_layout(
    state: dict[str, Any], scene_id: str, layouts: dict[str, Any]
) -> None:
    scene = get_scene(state, scene_id)
    if not isinstance(layouts, dict):
        raise SceneError("layouts must be an object")

    by_id = {item["id"]: item for item in _scene_items(scene)}
    pending: dict[str, dict[str, int]] = {}
    for item_id, layout in layouts.items():
        if item_id not in by_id:
            raise FigureNotFound(f"figure or legend not found: {item_id}")
        try:
            validate_layout(layout, f"layout[{item_id!r}]")
        except StateError as exc:
            raise SceneError(str(exc)) from exc
        pending[item_id] = {
            "x": layout["x"],
            "y": layout["y"],
            "w": layout["w"],
            "h": layout["h"],
        }

    final: dict[str, dict[str, int]] = {
        item_id: dict(item["layout"]) for item_id, item in by_id.items()
    }
    final.update(pending)
    items = list(final.items())
    for index, (item_id, layout) in enumerate(items):
        for other_id, other in items[index + 1 :]:
            if _overlaps(layout, other):
                raise SceneError(f"items {item_id} and {other_id} overlap")

    if not pending:
        return

    now = _now()
    for item_id, layout in pending.items():
        by_id[item_id]["layout"] = layout
        by_id[item_id]["updated_at"] = now
    scene["updated_at"] = now


def get_ui(state: dict[str, Any], label: str) -> dict[str, Any]:
    _require_label(label)
    ui = default_ui()
    stored = state.get("ui", {}).get(label)
    if isinstance(stored, dict):
        for key in UI_KEYS:
            if key in stored:
                ui[key] = stored[key]
    return ui


def set_ui(state: dict[str, Any], label: str, **changes: Any) -> dict[str, Any]:
    _require_label(label)
    unknown = set(changes) - UI_KEYS
    if unknown:
        raise SceneError(f"unknown UI fields: {', '.join(sorted(unknown))}")

    ui = get_ui(state, label)
    ui.update(changes)
    # A figure and a legend are alternative settings-drawer selections.
    if changes.get("selected_figure_id") is not None:
        ui["selected_legend_id"] = None
    elif changes.get("selected_legend_id") is not None:
        ui["selected_figure_id"] = None
    try:
        validate_ui(ui, f"ui[{label!r}]")
    except StateError as exc:
        raise SceneError(str(exc)) from exc

    scene_id = ui["selected_scene_id"]
    figure_id = ui["selected_figure_id"]
    legend_id = ui["selected_legend_id"]
    if scene_id is None:
        if figure_id is not None:
            raise SceneError("a figure cannot be selected without a scene")
        if legend_id is not None:
            raise SceneError("a legend cannot be selected without a scene")
    else:
        scene = find_scene(state, scene_id)
        if scene is None:
            raise SceneError("selected scene not found")
        if figure_id is not None and find_figure(scene, figure_id) is None:
            raise SceneError("selected figure is not in the selected scene")
        if legend_id is not None and find_legend(scene, legend_id) is None:
            raise SceneError("selected legend is not in the selected scene")

    state.setdefault("ui", {})[label] = ui
    return ui
