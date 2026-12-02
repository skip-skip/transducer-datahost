"""Shared scene and figure operations over the current state document.

The domain layer is plain Python so it can be tested without Panel. Every
function mutates the state dictionary in place; persistence is the caller's job
through :class:`transducer_dashboard.state.StateStore`.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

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
# Distinguishes "not supplied" from an explicit null when clearing a date.
_UNSET = object()
DEFAULT_SCENE_PREFIX = "Scene"


class SceneError(RuntimeError):
    pass


class SceneNotFound(SceneError):
    pass


class FigureNotFound(SceneError):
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
    for ui in state.setdefault("ui", {}).values():
        if ui.get("selected_scene_id") == scene_id:
            ui["selected_scene_id"] = None
            ui["selected_figure_id"] = None
        elif ui.get("selected_figure_id") in removed_figures:
            ui["selected_figure_id"] = None


def _overlaps(first: dict[str, Any], second: dict[str, Any]) -> bool:
    return (
        first["x"] < second["x"] + second["w"]
        and second["x"] < first["x"] + first["w"]
        and first["y"] < second["y"] + second["h"]
        and second["y"] < first["y"] + first["h"]
    )


def _cell_is_free(
    figures: list[dict[str, Any]], x: int, y: int, width: int, height: int
) -> bool:
    candidate = {"x": x, "y": y, "w": width, "h": height}
    return not any(_overlaps(candidate, figure["layout"]) for figure in figures)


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


def add_figure(
    state: dict[str, Any],
    scene_id: str,
    x: int,
    y: int,
    *,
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

    figures = scene.setdefault("figures", [])
    width = DEFAULT_FIGURE_WIDTH
    height = DEFAULT_FIGURE_HEIGHT
    if (
        x + width > GRID_COLUMNS
        or y + height > GRID_ROWS
        or not _cell_is_free(figures, x, y, width, height)
    ):
        slot = find_free_slot(figures, width, height)
        if slot is None:
            raise SceneFull("the scene has no room for another figure")
        x, y = slot

    return _append_figure(
        scene, x, y, width, height, start_date=start_date, end_date=end_date
    )


def add_figure_at(
    state: dict[str, Any],
    scene_id: str,
    x: int,
    y: int,
    width: int,
    height: int,
    *,
    start_date: Any = None,
    end_date: Any = None,
) -> dict[str, Any]:
    """Add a figure with the exact layout the user painted."""

    scene = get_scene(state, scene_id)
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

    figures = scene.setdefault("figures", [])
    if not _cell_is_free(figures, x, y, width, height):
        raise SceneError("the selected cells are already occupied")
    return _append_figure(
        scene, x, y, width, height, start_date=start_date, end_date=end_date
    )


def _append_figure(
    scene: dict[str, Any],
    x: int,
    y: int,
    width: int,
    height: int,
    *,
    start_date: Any = None,
    end_date: Any = None,
) -> dict[str, Any]:
    try:
        start_date, end_date = validate_figure_date_range(start_date, end_date)
    except StateError as exc:
        raise SceneError(str(exc)) from exc
    now = _now()
    figure = {
        "id": new_id(),
        "title": DEFAULT_FIGURE_TITLE,
        "x_label": DEFAULT_X_LABEL,
        "y_label": DEFAULT_Y_LABEL,
        "template": DEFAULT_TEMPLATE,
        "aggregation": DEFAULT_AGGREGATION,
        "mappings": dict(DEFAULT_MAPPINGS),
        "chart_settings": dict(DEFAULT_CHART_SETTINGS),
        "template_settings": {},
        "start_date": start_date,
        "end_date": end_date,
        "layout": {"x": x, "y": y, "w": width, "h": height},
        "created_at": now,
        "updated_at": now,
    }
    scene.setdefault("figures", []).append(figure)
    scene["updated_at"] = now
    return figure


def update_figure(
    state: dict[str, Any],
    scene_id: str,
    figure_id: str,
    *,
    title: str | None = None,
    x_label: str | None = None,
    y_label: str | None = None,
    template: str | None = None,
    aggregation: str | None = None,
    mappings: dict[str, Any] | None = None,
    chart_settings: dict[str, Any] | None = None,
    template_settings: dict[str, Any] | None = None,
    start_date: Any = _UNSET,
    end_date: Any = _UNSET,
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
    if aggregation is not None:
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

    scene["updated_at"] = _now()
    for ui in state.setdefault("ui", {}).values():
        if ui.get("selected_figure_id") == figure_id:
            ui["selected_figure_id"] = None


def update_layout(
    state: dict[str, Any], scene_id: str, layouts: dict[str, Any]
) -> None:
    scene = get_scene(state, scene_id)
    if not isinstance(layouts, dict):
        raise SceneError("layouts must be an object")

    figures = scene.setdefault("figures", [])
    by_id = {figure["id"]: figure for figure in figures}
    pending: dict[str, dict[str, int]] = {}
    for figure_id, layout in layouts.items():
        if figure_id not in by_id:
            raise FigureNotFound(f"figure not found: {figure_id}")
        try:
            validate_layout(layout, f"layout[{figure_id!r}]")
        except StateError as exc:
            raise SceneError(str(exc)) from exc
        pending[figure_id] = {
            "x": layout["x"],
            "y": layout["y"],
            "w": layout["w"],
            "h": layout["h"],
        }

    final: dict[str, dict[str, int]] = {
        figure_id: dict(figure["layout"]) for figure_id, figure in by_id.items()
    }
    final.update(pending)
    items = list(final.items())
    for index, (figure_id, layout) in enumerate(items):
        for other_id, other in items[index + 1 :]:
            if _overlaps(layout, other):
                raise SceneError(f"figures {figure_id} and {other_id} overlap")

    if not pending:
        return

    now = _now()
    for figure_id, layout in pending.items():
        by_id[figure_id]["layout"] = layout
        by_id[figure_id]["updated_at"] = now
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
    try:
        validate_ui(ui, f"ui[{label!r}]")
    except StateError as exc:
        raise SceneError(str(exc)) from exc

    scene_id = ui["selected_scene_id"]
    figure_id = ui["selected_figure_id"]
    if scene_id is None:
        if figure_id is not None:
            raise SceneError("a figure cannot be selected without a scene")
    else:
        scene = find_scene(state, scene_id)
        if scene is None:
            raise SceneError("selected scene not found")
        if figure_id is not None and find_figure(scene, figure_id) is None:
            raise SceneError("selected figure is not in the selected scene")

    state.setdefault("ui", {})[label] = ui
    return ui
