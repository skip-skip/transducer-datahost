"""Scenes / dashboards canvas page and live scene synchronization."""

from __future__ import annotations

import html
import json
from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta
from typing import Any

import panel as pn

from . import chart_sources, chart_templates, scenes, time_windows
from .grid import (
    GRID_BACKGROUND,
    GRID_CSS,
    FigureCard,
    LegendCard,
    SceneGrid,
    chart_placeholder,
    empty_chart_placeholder,
    grid_height,
)
from .notifications import (
    CardChanged,
    ChangeEvent,
    LayoutChanged,
    SceneDeleted,
)
from .api_errors import safe_error_text
from .read_client import ReadApiError
from .state import (
    GRID_COLUMNS,
    GRID_ROW_HEIGHT,
    GRID_ROWS,
    GRID_WIDTH,
    LEGEND_CHANNELS,
    StateError,
    normalize_chart_settings,
    validate_figure_date_range,
)
from .workspace_charts import BokehChartView, linked_legend_figure, observation_chart_view
from .workspace_common import (
    DRAWER_CSS,
    FOCUS_CSS,
    RAIL_CSS,
    SPEEDDIAL_CSS,
    SPEEDDIAL_GUARD_JS,
    TOOL_OPTIONS,
    drawer_title,
)


def _bokeh_chart_view(item: Any, *, mapping: Mapping[str, str] | None = None) -> Any:
    """Resolve the chart parser through the compatibility module.

    Existing tests patch ``transducer_dashboard.workspace.bokeh_chart_view``;
    routing through that module preserves the patch target during the split.
    """

    from . import workspace

    return workspace.bokeh_chart_view(item, mapping=mapping)


class WorkspaceScenesMixin:
    """Workspace mixin: scenes helpers and callbacks."""

    def select_scene(self, scene_id: str, event: Any = None) -> None:
        label = self.session.label

        def operation(data: dict[str, Any]) -> None:
            scenes.set_ui(
                data,
                label,
                selected_scene_id=scene_id,
                selected_figure_id=None,
                selected_legend_id=None,
            )

        try:
            self._state, _ = self.store.mutate(operation)
        except (scenes.SceneError, StateError) as exc:
            self._recover(str(exc), exc=exc)
            return

        self._selected_scene_id = scene_id
        self._selected_figure_id = None
        self._selected_legend_id = None
        self._cancel_pending_publish()
        self._delete_confirm = False
        self._clear_notice()
        self.refresh()


    def _on_create_scene(self, event: Any = None) -> None:
        self.create_scene()


    def create_scene(self, event: Any = None, *, name: str | None = None) -> dict[str, Any] | None:
        if not self._require_active_session(action="create scene"):
            return None
        label = self.session.label

        def operation(data: dict[str, Any]) -> dict[str, Any]:
            scene = scenes.create_scene(data, name)
            scenes.set_ui(
                data,
                label,
                selected_scene_id=scene["id"],
                selected_figure_id=None,
                selected_legend_id=None,
            )
            return scene

        try:
            self._state, scene = self.store.mutate(operation)
        except (scenes.SceneError, StateError) as exc:
            self._recover(str(exc), exc=exc)
            return None

        self._selected_scene_id = scene["id"]
        self._selected_figure_id = None
        self._selected_legend_id = None
        self._delete_confirm = False
        self._clear_notice()
        self.refresh()
        return scene


    def request_delete_scene(self, event: Any = None) -> None:
        if self._selected_scene_id is None:
            self._notify("Select a scene to delete.", error=True)
            self.refresh()
            return
        self._delete_confirm = True
        self._clear_notice()
        self.refresh()


    def cancel_delete_scene(self, event: Any = None) -> None:
        self._delete_confirm = False
        self._clear_notice()
        self.refresh()


    def confirm_delete_scene(self, event: Any = None) -> None:
        if not self._require_active_session(action="delete scene"):
            return
        scene_id = self._selected_scene_id
        if scene_id is None:
            self._delete_confirm = False
            self.refresh()
            return

        label = self.session.label

        def operation(data: dict[str, Any]) -> str | None:
            scenes.delete_scene(data, scene_id)
            remaining = data.get("scenes", [])
            next_id = remaining[0]["id"] if remaining else None
            scenes.set_ui(
                data,
                label,
                selected_scene_id=next_id,
                selected_figure_id=None,
                selected_legend_id=None,
            )
            return next_id

        try:
            self._state, next_id = self.store.mutate(operation)
        except (scenes.SceneError, StateError) as exc:
            self._recover(str(exc), exc=exc)
            return

        self._selected_scene_id = next_id
        self._selected_figure_id = None
        self._selected_legend_id = None
        self._delete_confirm = False
        self._clear_notice()
        self._publish_change(SceneDeleted(scene_id))
        self.refresh()


    def toggle_scenes_tray(self, event: Any = None) -> None:
        card = self.tray_card
        if card is None:
            self._tray_collapsed = not self._tray_collapsed
            self._save_ui()
            return
        card.collapsed = not card.collapsed


    def _on_tray_toggle(self, event: Any) -> None:
        self._tray_collapsed = bool(event.new)
        self._save_ui()


    def _on_settings_toggle(self, event: Any) -> None:
        self._settings_collapsed = bool(event.new)


    def select_figure(self, figure_id: str, event: Any = None) -> None:
        scene_id = self._selected_scene_id
        if scene_id is None or self._locked:
            return
        label = self.session.label

        def operation(data: dict[str, Any]) -> None:
            scenes.set_ui(
                data,
                label,
                selected_scene_id=scene_id,
                selected_figure_id=figure_id,
            )

        try:
            self._state, _ = self.store.mutate(operation)
        except (scenes.SceneError, StateError) as exc:
            self._recover(str(exc), exc=exc)
            return

        self._selected_figure_id = figure_id
        self._selected_legend_id = None
        self._cancel_pending_publish()
        self._clear_notice()
        self._update_selection()


    def select_legend(self, legend_id: str, event: Any = None) -> None:
        scene_id = self._selected_scene_id
        if scene_id is None or self._locked:
            return
        label = self.session.label

        def operation(data: dict[str, Any]) -> None:
            scenes.set_ui(
                data,
                label,
                selected_scene_id=scene_id,
                selected_legend_id=legend_id,
            )

        try:
            self._state, _ = self.store.mutate(operation)
        except (scenes.SceneError, StateError) as exc:
            self._recover(str(exc), exc=exc)
            return

        self._selected_figure_id = None
        self._selected_legend_id = legend_id
        self._cancel_pending_publish()
        self._clear_notice()
        self._update_selection()


    def _default_range(self) -> str:
        days = self.settings.default_window_days
        if days <= 1:
            return "24h"
        if days <= 7:
            return "7d"
        return "30d"


    def create_figure(self, x: int, y: int) -> dict[str, Any] | None:
        scene_id = self._selected_scene_id
        if scene_id is None or self._locked:
            return None
        label = self.session.label

        def operation(data: dict[str, Any]) -> dict[str, Any]:
            figure = scenes.add_figure(
                data,
                scene_id,
                x,
                y,
            )
            scenes.set_ui(
                data,
                label,
                selected_scene_id=scene_id,
                selected_figure_id=figure["id"],
            )
            return figure

        try:
            self._state, figure = self.store.mutate(operation)
        except (scenes.SceneError, StateError) as exc:
            self._recover(str(exc), exc=exc)
            return None

        self._refresh_after_create("figure", figure)
        return figure


    def create_figure_span(self, x: int, y: int, width: int, height: int) -> dict[str, Any] | None:
        """Create a figure with the exact span painted on the canvas."""

        return self.create_span("figure", x, y, width, height)


    def create_legend_span(self, x: int, y: int, width: int, height: int) -> dict[str, Any] | None:
        """Create a legend pane with the exact span painted on the canvas."""

        return self.create_span("legend", x, y, width, height)


    def create_span(
        self, kind: str, x: int, y: int, width: int, height: int
    ) -> dict[str, Any] | None:
        """Create the pane the active tool painted: a figure or a legend."""

        if kind == "figure":
            return self._create_figure_span(x, y, width, height)
        if kind == "legend":
            return self._create_legend_span(x, y, width, height)
        return None


    def _create_figure_span(self, x: int, y: int, width: int, height: int) -> dict[str, Any] | None:
        scene_id = self._selected_scene_id
        if scene_id is None or self._locked:
            return None
        label = self.session.label

        def operation(data: dict[str, Any]) -> dict[str, Any]:
            figure = scenes.add_figure_at(
                data,
                scene_id,
                x,
                y,
                width,
                height,
            )
            scenes.set_ui(
                data,
                label,
                selected_scene_id=scene_id,
                selected_figure_id=figure["id"],
            )
            return figure

        try:
            self._state, figure = self.store.mutate(operation)
        except (scenes.SceneError, StateError) as exc:
            self._recover(str(exc), exc=exc)
            return None

        self._refresh_after_create("figure", figure)
        return figure


    def _create_legend_span(self, x: int, y: int, width: int, height: int) -> dict[str, Any] | None:
        scene_id = self._selected_scene_id
        if scene_id is None or self._locked:
            return None
        label = self.session.label

        def operation(data: dict[str, Any]) -> dict[str, Any]:
            legend = scenes.add_legend_at(data, scene_id, x, y, width, height)
            scenes.set_ui(
                data,
                label,
                selected_scene_id=scene_id,
                selected_legend_id=legend["id"],
            )
            return legend

        try:
            self._state, legend = self.store.mutate(operation)
        except (scenes.SceneError, StateError) as exc:
            self._recover(str(exc), exc=exc)
            return None

        self._refresh_after_create("legend", legend)
        return legend


    def _refresh_after_create(self, kind: str, item: dict[str, Any]) -> None:
        """Show a new figure or legend without rebuilding the whole shell."""

        if self._selected_scene_id is not None:
            self._publish_change(
                CardChanged(
                    self._selected_scene_id,
                    "legend" if kind == "legend" else "figure",
                    item["id"],
                    frozenset({"created"}),
                )
            )
        if kind == "legend":
            self._selected_figure_id = None
            self._selected_legend_id = item["id"]
            appended = self._append_legend_card(item)
        else:
            self._selected_figure_id = item["id"]
            self._selected_legend_id = None
            appended = self._append_figure_card(item)
        self._delete_confirm = False
        self._legend_delete_confirm_id = None
        self._clear_notice()
        if not appended:
            self._rebuild_canvas()
            return
        self._view.objects = [self._render_header(), *self._view.objects[1:]]
        self._update_selection()
        if kind == "legend":
            self._schedule_legend_load(item["id"])
        else:
            self._schedule_figure_chart_load(item["id"])


    def _append_figure_card(self, figure: dict[str, Any]) -> bool:
        """Add the card to the live grid without rebuilding it."""

        if self._grid is None or self._selected_scene_id is None:
            return False
        display = dict(self._effective_figure(figure))
        display["title"] = self._figure_title(display)
        card = FigureCard(display, on_select=self.select_figure)
        card.set_selected(figure["id"] == self._selected_figure_id)
        card.set_unpublished(figure["id"] in self._drafts)
        card.set_locked(self._locked)
        layout = figure["layout"]
        self._grid[
            layout["y"] : layout["y"] + layout["h"],
            layout["x"] : layout["x"] + layout["w"],
        ] = card
        self._figure_cards[figure["id"]] = card
        self._grid_item_ids[str(id(card))] = figure["id"]
        return True


    def _append_legend_card(self, legend: dict[str, Any]) -> bool:
        """Add a legend pane to the live grid without rebuilding it."""

        if self._grid is None or self._selected_scene_id is None:
            return False
        card = LegendCard(legend, on_select=self.select_legend)
        card.set_selected(legend["id"] == self._selected_legend_id)
        card.set_locked(self._locked)
        layout = legend["layout"]
        self._grid[
            layout["y"] : layout["y"] + layout["h"],
            layout["x"] : layout["x"] + layout["w"],
        ] = card
        self._legend_cards[legend["id"]] = card
        self._grid_item_ids[str(id(card))] = legend["id"]
        return True


    def _rebuild_canvas(self) -> None:
        """Fall back to a canvas-only rebuild when no live grid can be used."""

        objects = list(self._view.objects)
        if len(objects) < 2 or not isinstance(objects[1], pn.Row):
            self.refresh()
            return
        row = objects[1]
        if len(row.objects) < 2:
            self.refresh()
            return
        row.objects = [row.objects[0], self._render_canvas()]
        objects[0] = self._render_header()
        self._view.objects = objects
        self._update_selection()


    def _schedule_figure_chart_load(self, figure_id: str) -> None:
        pn.state.execute(lambda: self._refresh_figure_chart(figure_id))


    def _schedule_legend_load(self, legend_id: str) -> None:
        pn.state.execute(lambda: self._refresh_legend_chart(legend_id))


    def _on_grid_state(self, event: Any) -> None:
        self.apply_grid_state(event.new or [])


    def apply_grid_state(self, items: list[dict[str, Any]]) -> None:
        """Persist the layouts reported by the browser after a drag or resize."""

        scene_id = self._selected_scene_id
        if self._grid is None or scene_id is None:
            return

        layouts: dict[str, dict[str, int]] = {}
        for item in items:
            try:
                item_id = self._grid_item_ids.get(str(item["id"]))
                x0 = int(item["x0"])
                y0 = int(item["y0"])
                x1 = int(item["x1"])
                y1 = int(item["y1"])
            except (KeyError, TypeError, ValueError):
                continue
            if item_id is None:
                continue
            layouts[item_id] = {"x": x0, "y": y0, "w": x1 - x0, "h": y1 - y0}

        scene = scenes.find_scene(self._state, scene_id)
        if scene is None or not layouts:
            return
        current = {figure["id"]: dict(figure["layout"]) for figure in scene["figures"]}
        current.update(
            {legend["id"]: dict(legend["layout"]) for legend in scene.get("legends", [])}
        )
        if layouts == current:
            return

        try:
            self._state, _ = self.store.mutate(
                lambda data: scenes.update_layout(data, scene_id, layouts)
            )
        except (scenes.SceneError, StateError) as exc:
            self._recover(str(exc), exc=exc)
            return

        self._publish_change(
            LayoutChanged(
                scene_id,
                tuple((item_id, dict(layout)) for item_id, layout in layouts.items()),
            )
        )


    def _selected_figure(self) -> dict[str, Any] | None:
        if self._selected_scene_id is None or self._selected_figure_id is None:
            return None
        scene = scenes.find_scene(self._state, self._selected_scene_id)
        if scene is None:
            return None
        return scenes.find_figure(scene, self._selected_figure_id)


    def _selected_legend(self) -> dict[str, Any] | None:
        if self._selected_scene_id is None or self._selected_legend_id is None:
            return None
        scene = scenes.find_scene(self._state, self._selected_scene_id)
        if scene is None:
            return None
        return scenes.find_legend(scene, self._selected_legend_id)


    @staticmethod
    def _figure_title(figure: dict[str, Any]) -> str:
        return str(figure.get("title") or "Untitled figure")


    @staticmethod
    def _settings_signature(figure: dict[str, Any]) -> tuple[Any, ...]:
        mappings = tuple(
            sorted((str(key), value) for key, value in figure.get("mappings", {}).items())
        )
        chart_settings = json.dumps(
            normalize_chart_settings(figure.get("chart_settings")),
            sort_keys=True,
            separators=(",", ":"),
        )
        template_settings = json.dumps(
            figure.get("template_settings") or {},
            sort_keys=True,
            separators=(",", ":"),
        )
        return (
            figure.get("title"),
            figure.get("x_label"),
            figure.get("y_label"),
            figure.get("template"),
            figure.get("dataset_id"),
            mappings,
            chart_settings,
            template_settings,
            figure.get("chart_source"),
            json.dumps(
                figure.get("source_filters") or {},
                sort_keys=True,
                separators=(",", ":"),
                default=str,
            ),
        )


    def _find_figure(self, figure_id: str) -> dict[str, Any] | None:
        for scene in self._state.get("scenes", []):
            figure = scenes.find_figure(scene, figure_id)
            if figure is not None:
                return figure
        return None


    def _find_legend(self, legend_id: str) -> dict[str, Any] | None:
        for scene in self._state.get("scenes", []):
            legend = scenes.find_legend(scene, legend_id)
            if legend is not None:
                return legend
        return None


    @staticmethod
    def _legend_title(legend: dict[str, Any]) -> str:
        return str(legend.get("title") or "Legend")


    def _effective_figure(self, figure: dict[str, Any]) -> dict[str, Any]:
        """Overlay the session-local draft on a stored figure."""

        draft = self._drafts.get(figure["id"])
        if not draft:
            return figure
        effective = dict(figure)
        effective.update(draft)
        return effective


    def has_unpublished_changes(self, figure_id: str) -> bool:
        return figure_id in self._drafts


    def _drop_draft(self, figure_id: str) -> None:
        self._drafts.pop(figure_id, None)
        self._draft_baselines.pop(figure_id, None)
        if self._pending_publish is not None and self._pending_publish[1] == figure_id:
            self._pending_publish = None


    def _cancel_pending_publish(self) -> None:
        if self._pending_publish is None:
            return
        self._pending_publish = None
        if self.conflict_modal is not None:
            self.conflict_modal.open = False


    def _set_draft_field(
        self, figure_id: str, *, refresh_chart: bool = False, **fields: Any
    ) -> None:
        stored = self._find_figure(figure_id)
        if stored is None:
            return
        if figure_id not in self._drafts:
            self._draft_baselines[figure_id] = self._settings_signature(stored)
        self._drafts.setdefault(figure_id, {}).update(fields)
        self._sync_draft(figure_id, refresh_chart=refresh_chart)


    def _sync_draft(self, figure_id: str, *, refresh_chart: bool = False) -> None:
        """Drop overrides that match the stored figure and update the card."""

        draft = self._drafts.get(figure_id)
        stored = self._find_figure(figure_id)
        if draft is None or stored is None:
            self._drafts.pop(figure_id, None)
            self._draft_baselines.pop(figure_id, None)
        else:
            cleaned = {
                key: value
                for key, value in draft.items()
                if self._stored_field_value(stored, key) != value
            }
            if cleaned:
                self._drafts[figure_id] = cleaned
            else:
                self._drafts.pop(figure_id, None)
                self._draft_baselines.pop(figure_id, None)

        self._update_figure_indicators()
        if refresh_chart:
            self._refresh_figure_chart(figure_id)
            self._refresh_linked_legends(figure_id)


    @staticmethod
    def _stored_field_value(figure: dict[str, Any], key: str) -> Any:
        """Compare optional draft fields against their in-memory defaults."""

        if key == "chart_settings":
            return normalize_chart_settings(figure.get(key))
        if key == "template_settings":
            return figure.get(key) or {}
        return figure.get(key)


    def _update_figure_indicators(self) -> None:
        for figure_id, card in self._figure_cards.items():
            card.set_unpublished(figure_id in self._drafts)
            figure = self._find_figure(figure_id)
            if figure is not None:
                card.set_title(self._figure_title(self._effective_figure(figure)))
        self._update_publish_button()


    def _update_publish_button(self) -> None:
        button = self.settings_publish
        if button is None:
            return
        unpublished = (
            self._selected_figure_id is not None and self._selected_figure_id in self._drafts
        )
        if unpublished:
            button.label = "Publish"
            button.color = "primary"
            button.disabled = False
        else:
            button.label = "Published"
            button.color = "default"
            button.disabled = True


    def _set_figure_chart(self, card: FigureCard, figure: dict[str, Any]) -> None:
        """Render one figure card, adding a per-card retry button on failure."""

        figure_id = str(figure.get("id") or "")
        chart = self._render_chart(figure)
        retry = None
        if isinstance(chart, pn.pane.HTML):
            if "figure-chart-error" in str(getattr(chart, "object", "") or ""):
                retry = lambda: self._refresh_figure_chart(figure_id)
        card.set_chart(chart, retry=retry)


    def _set_legend_chart(self, card: LegendCard, legend: dict[str, Any]) -> None:
        """Render one legend card, adding a per-card retry button on failure."""

        legend_id = str(legend.get("id") or "")
        chart = self._render_legend(legend)
        retry = None
        if isinstance(chart, pn.pane.HTML):
            if "legend-chart-error" in str(getattr(chart, "object", "") or ""):
                retry = lambda: self._refresh_legend_chart(legend_id)
        card.set_chart(chart, retry=retry)


    def _refresh_figure_chart(self, figure_id: str) -> None:
        card = self._figure_cards.get(figure_id)
        stored = self._find_figure(figure_id)
        if card is None or stored is None:
            return
        self._set_figure_chart(card, self._effective_figure(stored))


    def _refresh_linked_legends(self, figure_id: str) -> None:
        """Re-render every legend pane that describes ``figure_id``."""

        for scene in self._state.get("scenes", []):
            for legend in scene.get("legends", []):
                if legend.get("figure_id") == figure_id:
                    self._refresh_legend_chart(legend["id"])


    def _refresh_legend_chart(self, legend_id: str) -> None:
        card = self._legend_cards.get(legend_id)
        legend = self._find_legend(legend_id)
        if card is None or legend is None:
            return
        self._set_legend_chart(card, legend)


    def _prune_drafts(self) -> None:
        if not self._drafts:
            return
        existing: set[str] = set()
        for scene in self._state.get("scenes", []):
            for figure in scene.get("figures", []):
                existing.add(figure["id"])
        for figure_id in list(self._drafts):
            if figure_id not in existing:
                self._drafts.pop(figure_id, None)
                self._draft_baselines.pop(figure_id, None)
        if self._pending_publish is not None and self._pending_publish[1] not in existing:
            self._pending_publish = None
            if self.conflict_modal is not None:
                self.conflict_modal.open = False


    def _update_selection(self) -> None:
        for figure_id, figure_card in self._figure_cards.items():
            figure_card.set_selected(figure_id == self._selected_figure_id)
        for legend_id, legend_card in self._legend_cards.items():
            legend_card.set_selected(legend_id == self._selected_legend_id)
        if self.settings_body is not None:
            self._fill_settings()
        if self.settings_card is not None:
            self.settings_card.header = drawer_title(
                "Legend settings" if self._selected_legend_id is not None else "Figure settings"
            )


    def _build_tool_dial(self) -> pn.Column:
        items = [
            {"label": option["label"], "icon": option["icon"], "tool": tool}
            for tool, option in TOOL_OPTIONS.items()
        ]
        self.dial = pn.ui.SpeedDial(
            items=items,
            direction="up",
            size="medium",
            color="primary",
            label="Canvas tool",
            margin=0,
            persistent_tooltips=True,
        )
        self.dial.on_click(self._on_tool_select)
        self.dial.jscallback(**{"data.color": SPEEDDIAL_GUARD_JS})
        self.tool_dial = pn.Column(
            self.dial,
            css_classes=["td-speeddial"],
            stylesheets=[SPEEDDIAL_CSS, FOCUS_CSS],
            margin=0,
        )
        self._refresh_tool()
        return self.tool_dial


    def _on_tool_select(self, value: Any) -> None:
        if not isinstance(value, dict):
            return
        tool = value.get("tool")
        if tool not in TOOL_OPTIONS or self._selected_scene_id is None:
            return
        self.set_tool(tool)


    def set_tool(self, tool: str) -> None:
        if tool not in TOOL_OPTIONS:
            raise ValueError(f"unknown tool: {tool}")
        self._tool = tool
        self._locked = tool == "lock"
        if self._grid is not None:
            self._grid.tool = self._tool
            self._grid.locked = self._locked
        for figure_card in self._figure_cards.values():
            figure_card.set_locked(self._locked)
        for legend_card in self._legend_cards.values():
            legend_card.set_locked(self._locked)
        self._refresh_tool()


    def set_locked(self, locked: bool) -> None:
        """Backward-compatible lock toggle that drives the tool dial."""

        if locked:
            self.set_tool("lock")
        elif self._tool == "lock":
            self.set_tool("figure")


    def _refresh_tool(self) -> None:
        self.dial.disabled = self._selected_scene_id is None
        self.dial.color = "warning" if self._locked else "primary"
        tool_index = list(TOOL_OPTIONS).index(self._tool)
        if self.dial.active != tool_index:
            self.dial.active = tool_index


    def on_remote_changes(self, events: Sequence[ChangeEvent]) -> None:
        """Apply a batch of changes made by another live session."""

        if not events:
            return
        if not self.authorize_live_update():
            return
        try:
            self._state = self.store.load()
        except StateError as exc:
            self._notify(f"Could not apply a live update: {exc}", error=True)
            return

        self._prune_drafts()

        deleted_scenes = {event.scene_id for event in events if isinstance(event, SceneDeleted)}
        if self._selected_scene_id in deleted_scenes:
            self._remote_scene_deleted(self._selected_scene_id)
            return
        if deleted_scenes:
            # Another scene disappeared. Its cards are off-screen, but the
            # scene tray lists every scene, so rebuild to drop the stale tab.
            self.refresh()
            return
        if self._selected_scene_id is None:
            return
        scene = scenes.find_scene(self._state, self._selected_scene_id)
        if scene is None:
            self._remote_scene_deleted(self._selected_scene_id)
            return

        relevant = [event for event in events if event.scene_id == self._selected_scene_id]
        if not relevant:
            return

        added_figures, added_legends, removed, selection_changed = self._sync_scene_cards(scene)

        figure_content: set[str] = set()
        legend_changes: dict[str, set[str]] = {}
        layout_entries: list[tuple[str, dict[str, int]]] = []
        for event in relevant:
            if isinstance(event, CardChanged):
                if event.kind == "figure":
                    if (
                        "content" in event.fields
                        and event.item_id in self._figure_cards
                        and event.item_id not in added_figures
                    ):
                        figure_content.add(event.item_id)
                elif event.item_id in self._legend_cards and event.item_id not in added_legends:
                    legend_changes.setdefault(event.item_id, set()).update(event.fields)
            elif isinstance(event, LayoutChanged):
                layout_entries.extend(event.layouts)

        for figure_id in sorted(figure_content):
            self._apply_remote_figure(figure_id)
        for legend_id, fields in legend_changes.items():
            self._apply_remote_legend(legend_id, fields)
        if layout_entries:
            self._apply_remote_layout(layout_entries)

        for figure_id in sorted(added_figures):
            self._schedule_document(
                lambda figure_id=figure_id: self._refresh_figure_chart(figure_id)
            )
        for legend_id in sorted(added_legends):
            self._schedule_document(
                lambda legend_id=legend_id: self._refresh_legend_chart(legend_id)
            )

        if added_figures or added_legends or removed:
            objects = list(self._view.objects)
            if objects:
                objects[0] = self._render_header()
                self._view.objects = objects
        if selection_changed or added_figures or added_legends:
            self._update_selection()


    def _remote_scene_deleted(self, scene_id: str) -> None:
        previous = self._selected_scene_id
        self._selected_scene_id = self._resolve_scene(None)
        self._selected_figure_id = None
        self._selected_legend_id = None
        self._delete_confirm = False
        self._figure_delete_confirm_id = None
        self._legend_delete_confirm_id = None
        self._cancel_pending_publish()
        if previous == scene_id:
            self._notify("This scene was deleted by another user.", error=True)
        self.refresh()


    def _sync_scene_cards(self, scene: dict[str, Any]) -> tuple[set[str], set[str], bool, bool]:
        """Match the live cards to the scene state; return added/removed info."""

        figures = {figure["id"]: figure for figure in scene["figures"]}
        legends = {legend["id"]: legend for legend in scene.get("legends", [])}

        removed_figures = [
            figure_id for figure_id in self._figure_cards if figure_id not in figures
        ]
        removed_legends = [
            legend_id for legend_id in self._legend_cards if legend_id not in legends
        ]
        for figure_id in removed_figures:
            figure_card = self._figure_cards.pop(figure_id)
            self._bokeh_views.pop(figure_id, None)
            self._grid_item_ids.pop(str(id(figure_card)), None)
            if self._grid is not None:
                self._grid.remove_card(figure_card)
        for legend_id in removed_legends:
            legend_card = self._legend_cards.pop(legend_id)
            self._grid_item_ids.pop(str(id(legend_card)), None)
            if self._grid is not None:
                self._grid.remove_card(legend_card)

        selection_changed = False
        if self._selected_figure_id in removed_figures:
            self._selected_figure_id = None
            selection_changed = True
        if self._selected_legend_id in removed_legends:
            self._selected_legend_id = None
            selection_changed = True
        if self._figure_delete_confirm_id in removed_figures:
            self._figure_delete_confirm_id = None
            selection_changed = True
        if self._legend_delete_confirm_id in removed_legends:
            self._legend_delete_confirm_id = None
            selection_changed = True

        added_figures = {figure_id for figure_id in figures if figure_id not in self._figure_cards}
        added_figures = {
            figure_id for figure_id in added_figures if self._append_figure_card(figures[figure_id])
        }
        added_legends = {legend_id for legend_id in legends if legend_id not in self._legend_cards}
        added_legends = {
            legend_id for legend_id in added_legends if self._append_legend_card(legends[legend_id])
        }

        removed = bool(removed_figures or removed_legends)
        return added_figures, added_legends, removed, selection_changed


    def _apply_remote_figure(self, figure_id: str) -> None:
        stored = self._find_figure(figure_id)
        card = self._figure_cards.get(figure_id)
        if stored is None or card is None:
            return
        effective = self._effective_figure(stored)
        card.set_title(self._figure_title(effective))
        self._set_figure_chart(card, effective)
        self._refresh_linked_legends(figure_id)
        if figure_id in self._drafts:
            self._notify(
                "Another user changed this figure; your unpublished changes are still here."
            )
            self._update_figure_indicators()
        elif self._selected_figure_id == figure_id:
            self._fill_settings()
            self._update_publish_button()


    def _apply_remote_legend(self, legend_id: str, fields: set[str]) -> None:
        stored = self._find_legend(legend_id)
        card = self._legend_cards.get(legend_id)
        if stored is None or card is None:
            return
        card.set_title(self._legend_title(stored))
        if not fields or fields & {"figure_id", "hidden_channels", "content"}:
            self._refresh_legend_chart(legend_id)
        if self._selected_legend_id == legend_id:
            self._fill_settings()


    def _apply_remote_layout(self, layouts: Sequence[tuple[str, dict[str, int]]]) -> None:
        if self._grid is None:
            return
        entries: list[tuple[Any, dict[str, int]]] = []
        for item_id, layout in layouts:
            figure_card = self._figure_cards.get(item_id)
            if figure_card is not None:
                entries.append((figure_card, layout))
                continue
            legend_card = self._legend_cards.get(item_id)
            if legend_card is not None:
                entries.append((legend_card, layout))
        self._grid.apply_spans(entries)


    def _render_rail(self) -> pn.Row:
        self.rail = pn.Row(
            self._render_tray(),
            self._render_settings(),
            css_classes=["td-rail"],
            stylesheets=[RAIL_CSS],
            margin=(0, 0, 0, 0),
            styles={
                "position": "relative",
                "z-index": "2",
                "overflow": "visible",
                "flex": "0 0 auto",
                "width": "max-content",
                "height": "100%",
            },
        )
        return self.rail


    def _render_tray(self) -> pn.Card:
        self.tray_body = pn.Column(
            self._render_scene_list(),
            self._render_scene_actions(),
            sizing_mode="stretch_width",
            css_classes=["td-card-body"],
        )
        card = pn.Card(
            self.tray_body,
            header=drawer_title("Scenes"),
            collapsed=self._tray_collapsed,
            header_background="#fff",
            header_color="#1d2433",
            css_classes=["td-rail-card"],
            stylesheets=[DRAWER_CSS],
            margin=(0, 0, 0, 0),
        )
        card.param.watch(self._on_tray_toggle, "collapsed")
        self.tray_card = card
        return card


    def _render_scene_list(self) -> pn.Column:
        self._scene_buttons = {}
        items: list[Any] = []
        for scene in self._state.get("scenes", []):
            selected = scene["id"] == self._selected_scene_id
            button = pn.widgets.Button(
                label=scene["name"],
                description=f"Select scene {scene['name']}",
                color="primary" if selected else "default",
                sizing_mode="stretch_width",
                css_classes=["td-scene-button"] + (["td-scene-selected"] if selected else []),
            )
            scene_id = scene["id"]

            def handler(event: Any, selected_id: str = scene_id) -> None:
                self.select_scene(selected_id)

            button.on_click(handler)
            self._scene_buttons[scene["id"]] = button
            items.append(button)

        if not items:
            items.append(pn.pane.HTML('<p class="td-muted">No scenes yet.</p>'))

        self.scene_list = pn.Column(
            *items,
            sizing_mode="stretch_width",
        )
        return self.scene_list


    def _render_scene_actions(self) -> pn.Column:
        self.new_scene_button = pn.widgets.Button(
            label="+ New scene",
            description="Create a new scene",
            color="primary",
            sizing_mode="stretch_width",
        )
        self.new_scene_button.on_click(self._on_create_scene)

        self.delete_scene_button = pn.widgets.Button(
            label="Delete scene",
            description="Delete the selected scene",
            color="danger",
            sizing_mode="stretch_width",
            disabled=self._selected_scene_id is None,
        )
        self.delete_scene_button.on_click(self.request_delete_scene)

        items: list[Any] = [self.new_scene_button]
        scene = (
            scenes.find_scene(self._state, self._selected_scene_id)
            if self._selected_scene_id is not None
            else None
        )
        if self._delete_confirm and scene is not None:
            self.confirm_delete_button = pn.widgets.Button(
                label="Delete",
                description="Confirm scene deletion",
                color="danger",
                width=90,
            )
            self.confirm_delete_button.on_click(self.confirm_delete_scene)
            self.cancel_delete_button = pn.widgets.Button(
                label="Cancel",
                description="Cancel scene deletion",
                color="default",
                width=90,
            )
            self.cancel_delete_button.on_click(self.cancel_delete_scene)
            items.append(
                pn.Column(
                    pn.pane.HTML(
                        '<p class="td-muted">'
                        f"Delete “{html.escape(scene['name'])}” and its figures?"
                        "</p>"
                    ),
                    pn.Row(self.confirm_delete_button, self.cancel_delete_button),
                    sizing_mode="stretch_width",
                )
            )
        else:
            self.confirm_delete_button = None
            self.cancel_delete_button = None
            items.append(self.delete_scene_button)

        return pn.Column(*items, sizing_mode="stretch_width")


    def _render_canvas(self) -> pn.Column:
        scene = (
            scenes.find_scene(self._state, self._selected_scene_id)
            if self._selected_scene_id is not None
            else None
        )
        if scene is None:
            self.canvas_body = pn.pane.HTML(
                '<div class="td-empty">Create a scene to get started.</div>',
                sizing_mode="stretch_width",
            )
        else:
            self.canvas_body = self._render_grid(scene)

        return pn.Column(
            self.canvas_body,
            css_classes=["td-canvas"],
            sizing_mode="stretch_both",
            # Panel would otherwise infer min_width from the fixed-width grid
            # and refuse to let the canvas shrink, so no scrollbar could appear.
            min_width=0,
            styles={
                "position": "relative",
                "z-index": "1",
                "min-height": "0",
                "min-width": "0",
                "overflow-x": "auto",
                "overflow-y": "auto",
                "background": GRID_BACKGROUND,
                "padding-bottom": "5rem",
            },
        )


    def _render_grid(self, scene: dict[str, Any]) -> pn.Column:
        figures = scene["figures"]
        legends = scene.get("legends", [])
        rows = GRID_ROWS
        grid = SceneGrid(
            ncols=GRID_COLUMNS,
            nrows=rows,
            cell_height=GRID_ROW_HEIGHT,
            tool=self._tool,
            locked=self._locked,
            height=grid_height(rows),
            width=GRID_WIDTH,
            sizing_mode="fixed",
            css_classes=["scene-grid"],
            stylesheets=[GRID_CSS],
        )

        cards: dict[str, FigureCard] = {}
        for figure in figures:
            display = dict(self._effective_figure(figure))
            display["title"] = self._figure_title(display)
            card = FigureCard(display, on_select=self.select_figure)
            card.set_selected(figure["id"] == self._selected_figure_id)
            card.set_unpublished(figure["id"] in self._drafts)
            card.set_locked(self._locked)
            layout = figure["layout"]
            grid[
                layout["y"] : layout["y"] + layout["h"],
                layout["x"] : layout["x"] + layout["w"],
            ] = card
            cards[figure["id"]] = card

        legend_cards: dict[str, LegendCard] = {}
        for legend in legends:
            legend_card = LegendCard(legend, on_select=self.select_legend)
            legend_card.set_selected(legend["id"] == self._selected_legend_id)
            legend_card.set_locked(self._locked)
            layout = legend["layout"]
            grid[
                layout["y"] : layout["y"] + layout["h"],
                layout["x"] : layout["x"] + layout["w"],
            ] = legend_card
            legend_cards[legend["id"]] = legend_card

        grid.param.watch(self._on_grid_state, "state")
        grid.set_span_handler(self.create_span)
        self._grid = grid
        self._figure_cards = cards
        self._legend_cards = legend_cards
        self._grid_item_ids = {str(id(card)): figure_id for figure_id, card in cards.items()}
        self._grid_item_ids.update(
            {str(id(card)): legend_id for legend_id, card in legend_cards.items()}
        )
        self._schedule_chart_load(scene["id"])
        return pn.Column(
            grid,
            width=GRID_WIDTH,
            height=grid_height(rows),
            sizing_mode="fixed",
            margin=(0, 0, 0, 0),
        )


    def _schedule_chart_load(self, scene_id: str) -> None:
        """Load every chart in the scene after the shell has rendered.

        Outside a server session (tests, scripts) ``pn.state.execute`` runs the
        callback immediately, so charts are ready when the shell is built. In
        the browser the cards first show their loading placeholder and are
        filled in on the next document tick.
        """

        if not self._figure_cards and not self._legend_cards:
            return
        pn.state.execute(lambda: self.load_charts(scene_id))


    def load_charts(self, scene_id: str) -> None:
        """Fetch and render every figure chart and legend pane in ``scene_id``."""

        if scene_id != self._selected_scene_id:
            return
        scene = scenes.find_scene(self._state, scene_id)
        if scene is None:
            return
        for figure in scene["figures"]:
            card = self._figure_cards.get(figure["id"])
            if card is None:
                continue
            try:
                self._set_figure_chart(card, self._effective_figure(figure))
            except Exception as exc:
                fid = figure["id"]
                card.set_chart(
                    chart_placeholder(
                        f"Could not load chart: {safe_error_text(exc, service='read API')}",
                        error=True,
                    ),
                    retry=lambda fid=fid: self._refresh_figure_chart(fid),
                )
        for legend in scene.get("legends", []):
            legend_card = self._legend_cards.get(legend["id"])
            if legend_card is None:
                continue
            try:
                self._set_legend_chart(legend_card, legend)
            except Exception as exc:
                lid = legend["id"]
                legend_card.set_chart(
                    chart_placeholder(
                        f"Could not load legend: {safe_error_text(exc, service='read API')}",
                        error=True,
                        kind="legend",
                    ),
                    retry=lambda lid=lid: self._refresh_legend_chart(lid),
                )


    def _observation_results_enabled(self) -> bool:
        """Feature gate for observation-result charts; legacy is the default."""

        return (
            getattr(self.settings, "chart_data_source", chart_sources.SOURCE_LEGACY)
            == chart_sources.SOURCE_OBSERVATION_RESULTS
        )


    def _chart_query(self, figure: dict[str, Any]) -> chart_sources.ChartQuery | str:
        """Build the normalized chart query, or a message explaining a problem."""

        dataset_id = figure.get("dataset_id")
        aggregation = str(figure.get("aggregation") or "mean")
        if not dataset_id:
            # Backward-compatible fallback for legacy/unlinked figures.
            start, end = time_windows.window(
                self._default_range(), site_timezone=self.settings.site_timezone
            )
            return chart_sources.build_chart_query(
                figure,
                start=start,
                end=end,
                points=self.settings.max_points,
                observation_enabled=self._observation_results_enabled(),
                aggregation=aggregation,
            )
        dataset = None
        for item in self._state.get("datasets", []):
            if isinstance(item, dict) and item.get("id") == dataset_id:
                dataset = item
                break
        if dataset is None:
            return "Selected dataset was not found. Choose another dataset."

        sync = dataset.get("sync") or {}
        try:
            # Dataset sync settings define the figure window/aggregation.
            window_days = int(sync.get("window_days") or self.settings.default_window_days)
            if window_days < 1:
                return "Dataset sync window is invalid."
            end_mode = str(sync.get("window_end_mode") or "today")
            end_date = sync.get("window_end_date")
            if end_mode in {"date", "fixed_date"}:
                if not end_date:
                    return "Dataset sync end date is required."
                # Use dataset end date as inclusive local day end.
                end_local = date.fromisoformat(str(end_date))
                start_local = end_local.fromordinal(end_local.toordinal() - (window_days - 1))
                start = f"{start_local.isoformat()}T00:00:00"
                end = f"{end_local.isoformat()}T23:59:59.999999"
            else:
                # "today"/"now": use current site-local time as end.
                # Keep window semantics aligned with dashboard default window helper.
                from zoneinfo import ZoneInfo
                zone = ZoneInfo(self.settings.site_timezone)
                end_dt = datetime.now(zone).replace(tzinfo=None, microsecond=0)
                start_dt = end_dt - timedelta(days=window_days)
                start = start_dt.isoformat(sep="T")
                end = end_dt.isoformat(sep="T")
        except Exception:
            return "Dataset sync window is invalid."

        # Validate max range guard against selected dataset window.
        try:
            start_d = date.fromisoformat(start[:10])
            end_d = date.fromisoformat(end[:10])
            span_days = (end_d - start_d).days
            if span_days + 1 > self.settings.max_range_days:
                return f"Date range exceeds the {self.settings.max_range_days}-day limit."
        except Exception:
            pass

        aggregation = str(sync.get("aggregation_method") or "mean")
        if aggregation not in {"mean","min","max","count","sum","median"}:
            return f"Dataset aggregation '{aggregation}' is not supported by chart rendering."

        return chart_sources.build_chart_query(
            figure,
            start=start,
            end=end,
            points=self.settings.max_points,
            observation_enabled=self._observation_results_enabled(),
            aggregation=aggregation,
        )


    @staticmethod
    def _with_query_notes(pane: Any, query: chart_sources.ChartQuery) -> Any:
        if not query.unsupported:
            return pane
        notes = " ".join(html.escape(note) for note in query.unsupported)
        return pn.Column(
            pane,
            pn.pane.HTML(
                f'<p class="td-status td-status-warn">{notes}</p>',
                sizing_mode="stretch_width",
            ),
            sizing_mode="stretch_both",
        )


    def _template_chart_payload(self, figure: dict[str, Any]) -> tuple[str, dict[str, Any]] | None:
        """Build the template request shared by charts and legend panes."""

        template = str(figure.get("template") or chart_templates.DEFAULT_TEMPLATE)
        if self._catalog.get("source") == "fallback" or template not in self._catalog.get(
            "templates", {}
        ):
            return None
        chart_settings = normalize_chart_settings(figure.get("chart_settings"))
        resolved = chart_templates.default_mapping(
            self._catalog, template, current=figure.get("mappings", {})
        )
        template_settings = figure.get("template_settings", {}).get(template) or {}
        renderer = chart_settings["renderer"]
        payload = {
            "template": template,
            "mapping": {key: value for key, value in resolved.items() if value},
            "settings": {
                "title": chart_settings["title"] or figure["title"],
                "x_label": figure["x_label"],
                "y_label": figure["y_label"],
                "grid": chart_settings["grid"],
                "aspect": chart_settings["aspect"],
                "xscale": chart_settings["xscale"],
                "yscale": chart_settings["yscale"],
            },
            "template_settings": dict(template_settings),
            "renderer": renderer,
        }
        return template, payload


    def _render_chart(self, figure: dict[str, Any]) -> Any:
        figure_id = str(figure.get("id") or "")
        # A chart re-render invalidates any legend pane built from its models.
        self._bokeh_views.pop(figure_id, None)
        query = self._chart_query(figure)
        if isinstance(query, str):
            return chart_placeholder(query, error=True)
        start, end = query.start, query.end

        if query.source == chart_sources.SOURCE_OBSERVATION_RESULTS:
            try:
                points = self.client.result_points(
                    self.settings.read_api_token, **chart_sources.result_points_params(query)
                )
            except Exception as exc:
                message = (
                    exc.user_message
                    if isinstance(exc, ReadApiError)
                    else safe_error_text(exc, service="read API")
                )
                return chart_placeholder(f"Could not load chart: {message}", error=True)
            try:
                chart_settings = normalize_chart_settings(figure.get("chart_settings"))
                view = observation_chart_view(
                    points,
                    title=chart_settings["title"] or figure["title"],
                    x_label=figure["x_label"],
                    y_label=figure["y_label"],
                    group_by=query.group_by,
                    include_nondetects=query.include_nondetects,
                )
            except Exception as exc:
                return chart_placeholder(
                    f"Could not load chart: {safe_error_text(exc, service='read API')}",
                    error=True,
                )
            if view is None:
                return self._with_query_notes(
                    empty_chart_placeholder(figure, start, end), query
                )
            if figure_id:
                self._bokeh_views[figure_id] = view
            return self._with_query_notes(view.pane, query)

        params = chart_sources.legacy_chart_params(
            query, x_label=figure["x_label"], y_label=figure["y_label"]
        )
        template_payload = self._template_chart_payload(figure)
        renderer = (
            template_payload[1].get("renderer", "matplotlib")
            if template_payload is not None
            else "matplotlib"
        )
        render_bokeh = getattr(self.client, "render_chart_bokeh", None)
        render_template = getattr(self.client, "render_chart_png", None)
        image: bytes | None = None
        document: dict[str, Any] | None = None
        try:
            if template_payload is not None and renderer == "bokeh" and render_bokeh is not None:
                _template, payload = template_payload
                document = render_bokeh(
                    self.settings.read_api_token, params=params, payload=payload
                )
            elif render_template is not None and template_payload is not None:
                _template, payload = template_payload
                image = render_template(
                    self.settings.read_api_token, params=params, payload=payload
                )
            else:
                image = self.client.chart_png(self.settings.read_api_token, params=params)
        except Exception as exc:
            message = exc.user_message if isinstance(exc, ReadApiError) else safe_error_text(exc, service="read API")
            return chart_placeholder(f"Could not load chart: {message}", error=True)
        if renderer == "bokeh" and render_bokeh is not None and template_payload:
            if document is None:
                if figure_id:
                    self._bokeh_views[figure_id] = None
                return self._with_query_notes(
                    empty_chart_placeholder(figure, start, end), query
                )
            _template, payload = template_payload
            try:
                view = _bokeh_chart_view(document, mapping=payload.get("mapping") or {})
            except Exception as exc:
                if figure_id:
                    self._bokeh_views[figure_id] = None
                return chart_placeholder(
                    f"Could not load chart: {safe_error_text(exc, service='read API')}",
                    error=True,
                )
            if figure_id:
                self._bokeh_views[figure_id] = view
            return self._with_query_notes(view.pane, query)
        if image is None:
            return self._with_query_notes(empty_chart_placeholder(figure, start, end), query)
        return self._with_query_notes(
            pn.pane.Image(image, sizing_mode="stretch_both"), query
        )


    def _legend_channels_for(self, figure: dict[str, Any]) -> tuple[str, ...]:
        """Return the legend channels the read API says this figure produces.

        The API renders the figure's specs to discover which categorical
        channels actually have entries. When that inspection is unavailable
        (tests, an older API, or an empty range) every known channel is offered
        so the pane keeps its controls.
        """

        key = (str(figure.get("id")), self._settings_signature(figure))
        cached = self._legend_channel_support.get(key)
        if cached is not None:
            return cached
        inspect = getattr(self.client, "legend_entries", None)
        if inspect is None:
            return LEGEND_CHANNELS
        query = self._chart_query(figure)
        template_payload = self._template_chart_payload(figure)
        if isinstance(query, str) or template_payload is None:
            return LEGEND_CHANNELS
        if query.source == chart_sources.SOURCE_OBSERVATION_RESULTS:
            return ("color",)
        params = chart_sources.legacy_chart_params(
            query, x_label=figure["x_label"], y_label=figure["y_label"]
        )
        _template, payload = template_payload
        try:
            data = inspect(self.settings.read_api_token, params=params, payload=payload)
        except ReadApiError:
            return LEGEND_CHANNELS
        available = data.get("channels") if isinstance(data, dict) else None
        if not isinstance(available, list):
            return LEGEND_CHANNELS
        supported = tuple(channel for channel in LEGEND_CHANNELS if channel in available)
        if not supported:
            return LEGEND_CHANNELS
        self._legend_channel_support[key] = supported
        return supported


    def _render_legend(self, legend: dict[str, Any]) -> Any:
        """Render a legend pane from its linked figure's template request."""

        stored = self._find_figure(legend.get("figure_id", ""))
        if stored is None:
            return chart_placeholder("The linked figure is missing.", error=True, kind="legend")
        figure = self._effective_figure(stored)
        query = self._chart_query(figure)
        if isinstance(query, str):
            return chart_placeholder(query, error=True, kind="legend")
        if query.source == chart_sources.SOURCE_OBSERVATION_RESULTS:
            figure_id = str(figure.get("id") or "")
            if figure_id not in self._bokeh_views:
                return chart_placeholder("Loading legend.", kind="legend")
            view = self._bokeh_views[figure_id]
            if view is None:
                return chart_placeholder("No legend entries in this range.", kind="legend")
            return self._linked_legend_pane(view, legend)
        params = chart_sources.legacy_chart_params(
            query, x_label=figure["x_label"], y_label=figure["y_label"]
        )

        render_legend = getattr(self.client, "render_legend_png", None)
        template_payload = self._template_chart_payload(figure)
        if template_payload is None:
            return chart_placeholder(
                "Legend rendering is unavailable for this figure.",
                error=True,
                kind="legend",
            )
        _template, payload = template_payload
        if (
            payload.get("renderer") == "bokeh"
            and getattr(self.client, "render_chart_bokeh", None) is not None
        ):
            figure_id = str(figure.get("id") or "")
            if figure_id not in self._bokeh_views:
                # The chart pane loads first; its document carries the legend.
                return chart_placeholder("Loading legend.", kind="legend")
            view = self._bokeh_views[figure_id]
            if view is None:
                return chart_placeholder("No legend entries in this range.", kind="legend")
            return self._linked_legend_pane(view, legend)
        if render_legend is None:
            return chart_placeholder(
                "Legend rendering is unavailable for this figure.",
                error=True,
                kind="legend",
            )
        payload = dict(payload)
        payload["hidden_channels"] = list(legend.get("hidden_channels") or [])
        try:
            image = render_legend(self.settings.read_api_token, params=params, payload=payload)
        except Exception as exc:
            message = exc.user_message if isinstance(exc, ReadApiError) else safe_error_text(exc, service="read API")
            return chart_placeholder(
                f"Could not load legend: {message}",
                error=True,
                kind="legend",
            )
        if image is None:
            return chart_placeholder("No legend entries in this range.", kind="legend")
        return pn.pane.Image(image, sizing_mode="stretch_both")


    def _linked_legend_pane(self, view: BokehChartView, legend: dict[str, Any]) -> Any:
        """Render a Bokeh legend hosted in a figure linked to the chart."""

        try:
            host = linked_legend_figure(view, hidden_channels=legend.get("hidden_channels") or [])
        except Exception as exc:
            return chart_placeholder(
                f"Could not load legend: {safe_error_text(exc, service='read API')}",
                error=True,
                kind="legend",
            )
        if host is None:
            return chart_placeholder("No legend entries in this range.", kind="legend")
        return pn.pane.Bokeh(host, sizing_mode="stretch_both")
