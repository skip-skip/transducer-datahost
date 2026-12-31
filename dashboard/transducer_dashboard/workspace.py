"""Panel scene workspace: full-height ribbon drawers plus the canvas.

The shell owns one browser session's view of the shared scene state. Scenes are
shared between every read token, while the selected scene, selected figure, and
scene-card collapse state are stored per token label in ``state["ui"]``. The
settings-card collapse state is session-only and never persisted.

Figure edits are kept in a session-local draft until the user presses Publish.
The draft previews in the settings form and the figure chart, and the card gets
a yellow (unselected) or orange (selected) border while it has unpublished
changes. Publishing writes only the changed fields; a conflicting server-side
edit opens a modal offering overwrite or revert.

Both cards are ``pn.Card`` ribbons in a row on the left edge of the screen.
Their vertical headers stay docked as 44px tabs while their bodies open to the
right and span the full viewport height. The scenes ribbon is leftmost; opening
it pushes the figure settings ribbon (and the canvas) to the right.
"""

from __future__ import annotations

# Imported for backward-compatible ``transducer_dashboard.workspace.secrets``
# monkeypatch targets; generated instance IDs live in workspace_datasources.py.
import secrets  # noqa: F401
import threading
from typing import Any

import panel as pn

from . import chart_templates, datasets, scenes
from .auth import DEFAULT_LIVE_SESSION_REVALIDATE_SECONDS, LiveSessionValidator, Session
from .grid import FigureCard, LegendCard, SceneGrid
from .notifications import ChangeBroker
from .api_errors import safe_error_text
from .read_client import ReadApiError, ReadClient
from .settings import DashboardSettings
from .state import (
    PAGE_DASHBOARDS,
    PAGE_DATASETS,
    PAGE_DATASOURCES,
    PAGE_USERS,
    PAGES,
    StateError,
    StateStore,
)
from .workspace_charts import (
    BokehChartView,
    bokeh_chart_pane,
    bokeh_chart_view,
    linked_legend_figure,
)
from .workspace_common import (
    AGGREGATION_OPTIONS,
    ASPECT_OPTIONS,
    DRAWER_CSS,
    DRAWER_TITLE_CSS,
    FOCUS_CSS,
    HEADER_CENTER_STYLE,
    HEADER_GRID_STYLE,
    HEADER_HEIGHT,
    HEADER_RIGHT_STYLE,
    LEGEND_CHANNEL_LABELS,
    MODAL_CSS,
    MUTED_STYLE,
    NOTICE_CSS,
    PAGE_LABELS,
    PAGE_OPTIONS,
    PAGE_OPTIONS_OWNER,
    RAIL_CSS,
    RAIL_TAB_WIDTH,
    RESPONSIVE_CSS,
    RENDERER_OPTIONS,
    SCALE_OPTIONS,
    SHELL_CSS,
    SPEEDDIAL_CSS,
    SPEEDDIAL_GUARD_JS,
    TOOL_OPTIONS,
    PublishConflict,
    WorkspaceCommonMixin,
    _json_dumps,
    _json_loads_maybe,
    _tags_from_text,
    _tags_to_text,
    drawer_title,
    row_open_button,
    scrollable_table,
)
from .workspace_datasets import (
    DATASET_COLUMN_FILTER_FIELDS,
    DATASET_DATE_FIELDS,
    DATASET_END_MODE_LABELS,
    DATASET_END_MODE_OPTIONS,
    DATASET_EXPORT_ROW_LIMIT,
    DATASET_PROBE_ROWS,
    DATASET_READING_FIELDS,
    DATASET_VALUE_FIELDS,
    WorkspaceDatasetsMixin,
    _dataset_date_picker_value,
    _dataset_end_date_value,
    _dataset_end_mode_label,
    _dataset_end_mode_value,
)
from .workspace_datasources import WorkspaceDatasourcesMixin
from .workspace_scenes import WorkspaceScenesMixin
from .workspace_settings import WorkspaceSettingsMixin
from .workspace_state import ShellViewState, ViewStateMixin, coerce_page
from .workspace_users import WorkspaceUsersMixin

# Backward-compatible exports for callers importing helpers from this module.
__all__ = [
    "AGGREGATION_OPTIONS",
    "ASPECT_OPTIONS",
    "BokehChartView",
    "DRAWER_CSS",
    "DRAWER_TITLE_CSS",
    "FOCUS_CSS",
    "DATASET_COLUMN_FILTER_FIELDS",
    "DATASET_DATE_FIELDS",
    "DATASET_END_MODE_LABELS",
    "DATASET_END_MODE_OPTIONS",
    "DATASET_EXPORT_ROW_LIMIT",
    "DATASET_PROBE_ROWS",
    "DATASET_READING_FIELDS",
    "DATASET_VALUE_FIELDS",
    "DashboardShell",
    "HEADER_CENTER_STYLE",
    "HEADER_GRID_STYLE",
    "HEADER_HEIGHT",
    "HEADER_RIGHT_STYLE",
    "LEGEND_CHANNEL_LABELS",
    "MODAL_CSS",
    "MUTED_STYLE",
    "NOTICE_CSS",
    "PAGES",
    "PAGE_LABELS",
    "PAGE_OPTIONS",
    "PAGE_OPTIONS_OWNER",
    "PublishConflict",
    "RAIL_CSS",
    "RAIL_TAB_WIDTH",
    "RESPONSIVE_CSS",
    "RENDERER_OPTIONS",
    "SCALE_OPTIONS",
    "SHELL_CSS",
    "SPEEDDIAL_CSS",
    "SPEEDDIAL_GUARD_JS",
    "ShellViewState",
    "TOOL_OPTIONS",
    "ViewStateMixin",
    "WorkspaceCommonMixin",
    "WorkspaceDatasourcesMixin",
    "WorkspaceDatasetsMixin",
    "WorkspaceScenesMixin",
    "WorkspaceSettingsMixin",
    "WorkspaceUsersMixin",
    "_dataset_date_picker_value",
    "_dataset_end_date_value",
    "_dataset_end_mode_label",
    "_dataset_end_mode_value",
    "_json_dumps",
    "_json_loads_maybe",
    "_tags_from_text",
    "_tags_to_text",
    "bokeh_chart_pane",
    "bokeh_chart_view",
    "drawer_title",
    "linked_legend_figure",
    "row_open_button",
    "scrollable_table",
]


class DashboardShell(
    ViewStateMixin,
    WorkspaceCommonMixin,
    WorkspaceScenesMixin,
    WorkspaceSettingsMixin,
    WorkspaceDatasourcesMixin,
    WorkspaceUsersMixin,
    WorkspaceDatasetsMixin,
):
    """Build and update the Panel workspace for one signed-in browser session."""

    def __init__(
        self,
        store: StateStore,
        client: ReadClient,
        session: Session,
        settings: DashboardSettings,
        broker: ChangeBroker | None = None,
        auth_store: Any | None = None,
        admin_client: Any | None = None,
    ) -> None:
        self._view_state = ShellViewState()
        self.store = store
        self.client = client
        self.session = session
        self.settings = settings
        self._broker = broker
        self.auth_store = auth_store
        self.admin_client = admin_client
        self._document = pn.state.curdoc
        self._session_invalidated = False
        # Monotonically increasing generation for cancellable background dataset
        # probes. Bumped on every re-render/session teardown; workers stop paging
        # as soon as their epoch is stale and results are applied only on a match.
        self._dataset_render_epoch = 0
        # Non-reentrancy state for _render: widget callbacks fired while Panel
        # builds Bokeh models must never start an interleaved render.
        self._render_depth = 0
        self._render_queued = False
        self._dataset_probe_lock = threading.Lock()
        self._dataset_probe_pending: dict[str, tuple[int, str]] = {}
        self._dataset_probe_threads: set[threading.Thread] = set()
        self._dataset_probe_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._dataset_session_destroyed = False
        self._live_validator = LiveSessionValidator(
            auth_store,
            interval_seconds=getattr(
                settings,
                "live_session_revalidate_seconds",
                DEFAULT_LIVE_SESSION_REVALIDATE_SECONDS,
            ),
        )

        self._state: dict[str, Any] = {}
        self._selected_scene_id: str | None = None
        self._selected_figure_id: str | None = None
        self._selected_legend_id: str | None = None
        self._selected_dataset_id: str | None = None
        self._selected_page: str = PAGE_DASHBOARDS
        self._tray_collapsed = False
        self._settings_collapsed = True
        self._delete_confirm = False
        self._tool = "figure"
        self._locked = False
        self._legend_delete_confirm_id: str | None = None
        self._dataset_delete_confirm_id: str | None = None

        # Pending/duplicate-submit guards (ticket 042)
        self._dataset_create_pending = False
        self._dataset_delete_pending = False
        self._dataset_sync_pending: set[str] = set()
        self._dataset_export_pending: set[str] = set()
        self._dataset_export_widgets: dict[str, dict[str, Any]] = {}
        self._user_action_pending = False
        self._credential_action_pending = False
        self._figure_publish_pending = False
        self._figure_delete_pending = False
        self.dataset_create_button: pn.widgets.Button | None = None
        # Dataset creation form widgets, refreshed with the datasets list page.
        self.dataset_create_name: pn.widgets.TextInput | None = None
        self.dataset_create_window_days: pn.widgets.IntInput | None = None
        self.dataset_create_end_mode: pn.widgets.Select | None = None
        self.dataset_create_end_date: pn.widgets.DatePicker | None = None
        self.dataset_create_refresh_hours: pn.widgets.IntInput | None = None
        self.dataset_create_aggregation: pn.widgets.Select | None = None
        self.dataset_create_frame_size: pn.widgets.IntInput | None = None
        self.dataset_create_frame_unit: pn.widgets.Select | None = None
        self.dataset_create_error: pn.pane.HTML | None = None
        # Dataset detail Sync Settings widgets, refreshed with the detail page.
        self.dataset_sync_window_days: pn.widgets.IntInput | None = None
        self.dataset_sync_end_mode: pn.widgets.Select | None = None
        self.dataset_sync_end_date: pn.widgets.DatePicker | None = None
        self.dataset_sync_refresh_hours: pn.widgets.IntInput | None = None
        self.dataset_sync_aggregation: pn.widgets.Select | None = None
        self.dataset_sync_frame_size: pn.widgets.IntInput | None = None
        self.dataset_sync_frame_unit: pn.widgets.Select | None = None
        self.dataset_sync_message: pn.pane.HTML | None = None
        # Channels the read API says the linked figure actually produces. Keyed
        # by figure and settings so a mapping change asks the API again.
        self._legend_channel_support: dict[tuple[str, tuple[Any, ...]], tuple[str, ...]] = {}
        # Parsed Bokeh charts keyed by figure ID. Linked legend panes reuse the
        # chart's renderers so their click policy mutates the chart glyphs. A
        # ``None`` value records a Bokeh chart that rendered without a document
        # (no data or a render error), which has no legend to host.
        self._bokeh_views: dict[str, BokehChartView | None] = {}

        # Session-local drafts keyed by figure ID. A draft holds only the
        # settings fields the user has changed, so publishing writes just those
        # fields. Baselines capture the stored values when the draft started and
        # are used to detect a conflicting change from another session.
        self._drafts: dict[str, dict[str, Any]] = {}
        self._draft_baselines: dict[str, tuple[Any, ...]] = {}
        self._suspend_settings = False
        self._pending_publish: tuple[str, str] | None = None

        # Datasources page (owner-only) state.
        self._ds_notice = ""
        self._ds_selected_id: str | None = None
        self._ds_loaded_raw: dict[str, Any] | None = None
        # Templates are reusable definitions; instances are the runnable units.
        self._ds_view: str = "instances"
        self._ds_template_selected_id: str | None = None
        self._ds_template_loaded_raw: dict[str, Any] | None = None
        self._ds_instance_from_template: str | None = None
        # Instances-section add/edit form lives in a Panel Modal. Widgets are
        # kept here so callbacks can collect values without holding DOM refs.
        self._ds_add_modal: pn.Modal | None = None
        self._ds_add_template_id: str | None = None
        self._ds_add_instance_id: str | None = None
        self._ds_add_widgets: dict[str, Any] = {}
        self._ds_template_modal_widgets: dict[str, Any] = {}

        # The catalog is fetched from the read API. A minimal built-in catalog
        # keeps the v4 settings usable when geofig metadata is unavailable, and
        # the reason is surfaced in the settings drawer instead of failing silently.
        self._catalog: dict[str, Any] = chart_templates.fallback_catalog()
        self._catalog_error: str | None = None

        self._scene_buttons: dict[str, pn.widgets.Button] = {}
        self.confirm_delete_button: pn.widgets.Button | None = None
        self.cancel_delete_button: pn.widgets.Button | None = None
        self.notice: pn.pane.HTML
        self.tool_dial: pn.Column
        self.dial: pn.ui.SpeedDial
        self.header: pn.Column | None = None
        self.header_bar: pn.Row | None = None
        self.header_left: pn.Row | None = None
        self.header_center: pn.pane.HTML | None = None
        self.header_right: pn.pane.HTML | None = None
        self.page_selector: pn.widgets.Select | None = None
        self._grid: SceneGrid | None = None
        self._figure_cards: dict[str, FigureCard] = {}
        self._legend_cards: dict[str, LegendCard] = {}
        self._grid_item_ids: dict[str, str] = {}
        self.tray_card: pn.Card | None = None
        self.tray_body: pn.Column | None = None
        self.settings_card: pn.Card | None = None
        self.settings_body: pn.Column | None = None
        self.rail: pn.Row | None = None
        self.canvas_body: Any = None
        self.settings_title: pn.widgets.TextInput | None = None
        self.settings_x_label: pn.widgets.TextInput | None = None
        self.settings_y_label: pn.widgets.TextInput | None = None
        self.settings_chart_title: pn.widgets.TextInput | None = None
        self.settings_chart_grid: pn.widgets.Checkbox | None = None
        self.settings_chart_aspect: pn.widgets.Select | None = None
        self.settings_chart_xscale: pn.widgets.Select | None = None
        self.settings_chart_yscale: pn.widgets.Select | None = None
        self.settings_chart_renderer: pn.widgets.Select | None = None
        self.settings_template_settings: dict[str, Any] = {}
        self.settings_start_date: pn.widgets.DatePicker | None = None
        self.settings_end_date: pn.widgets.DatePicker | None = None
        self.settings_template: pn.widgets.Select | None = None
        self.settings_aggregation: pn.widgets.Select | None = None
        self.settings_mapping: dict[str, pn.widgets.Select] = {}
        self.settings_message: pn.pane.HTML | None = None
        self.settings_publish: pn.widgets.Button | None = None
        self.settings_delete: pn.widgets.Button | None = None
        self.settings_confirm_delete: pn.widgets.Button | None = None
        self.settings_cancel_delete: pn.widgets.Button | None = None
        self.settings_legend_title: pn.widgets.TextInput | None = None
        self.settings_legend_figure: pn.widgets.Select | None = None
        self.settings_legend_channels: dict[str, pn.widgets.Checkbox] = {}
        self.settings_legend_delete: pn.widgets.Button | None = None
        self.settings_legend_confirm_delete: pn.widgets.Button | None = None
        self.settings_legend_cancel_delete: pn.widgets.Button | None = None
        self.conflict_message: pn.pane.HTML | None = None
        self.conflict_modal: pn.Modal | None = None
        self.conflict_overwrite: pn.widgets.Button | None = None
        self.conflict_revert: pn.widgets.Button | None = None
        self._figure_delete_confirm_id: str | None = None
        self._view = pn.Column(
            sizing_mode="stretch_both",
            css_classes=["td-shell"],
            stylesheets=[SHELL_CSS],
            # The fixed-width grid must not widen the shell: that would stretch
            # the viewport-fixed banner and let the whole page scroll.
            min_width=0,
            styles={
                "height": "100vh",
                "min-height": "0",
                "max-height": "100vh",
                "width": "100vw",
                "min-width": "0",
                "overflow": "hidden",
            },
            margin=0,
        )

        self.conflict_modal = self._build_conflict_modal()
        self._notice_seq = 0
        self.notice = pn.pane.HTML(
            "",
            visible=False,
            stylesheets=[NOTICE_CSS],
            margin=0,
        )
        self.tool_dial = self._build_tool_dial()

        self._load()
        self._load_catalog()
        self.refresh()
        if self._broker is not None:
            self._broker.register(self, self._document)
        if self._document is not None and hasattr(self._document, "on_session_destroyed"):
            try:
                self._document.on_session_destroyed(self._on_session_destroyed)
            except Exception:
                # A closing document can refuse registration; epoch checks still
                # guard background probes.
                pass
        if self._document is not None and hasattr(self._document, "add_periodic_callback"):
            revalidate_seconds = max(
                1,
                int(
                    getattr(
                        settings,
                        "live_session_revalidate_seconds",
                        DEFAULT_LIVE_SESSION_REVALIDATE_SECONDS,
                    )
                ),
            )
            try:
                self._document.add_periodic_callback(
                    self._periodic_live_revalidation, revalidate_seconds * 1000
                )
            except Exception:
                # A closing document can refuse the callback; live delivery and
                # action guards still enforce revalidation.
                pass


    @property
    def view(self) -> pn.Column:
        return self._view


    @property
    def selected_scene_id(self) -> str | None:
        return self._selected_scene_id


    @property
    def selected_figure_id(self) -> str | None:
        return self._selected_figure_id


    @property
    def selected_legend_id(self) -> str | None:
        return self._selected_legend_id


    @property
    def selected_page(self) -> str:
        return self._selected_page


    @property
    def selected_dataset_id(self) -> str | None:
        return self._selected_dataset_id


    @property
    def tool(self) -> str:
        return self._tool


    @property
    def locked(self) -> bool:
        return self._locked


    @property
    def tray_collapsed(self) -> bool:
        return self._tray_collapsed


    @property
    def scene_buttons(self) -> dict[str, pn.widgets.Button]:
        return dict(self._scene_buttons)


    @property
    def grid(self) -> SceneGrid | None:
        return self._grid


    @property
    def figure_cards(self) -> dict[str, FigureCard]:
        return dict(self._figure_cards)


    @property
    def legend_cards(self) -> dict[str, LegendCard]:
        return dict(self._legend_cards)


    def _load(self) -> None:
        self._state = self.store.load()
        ui = scenes.get_ui(self._state, self.session.label)

        self._tray_collapsed = bool(ui["scenes_tray_collapsed"])
        stored_scene = ui["selected_scene_id"]
        stored_figure = ui["selected_figure_id"]
        stored_legend = ui["selected_legend_id"]
        stored_dataset = ui.get("selected_dataset_id")
        stored_page = ui.get("page", PAGE_DASHBOARDS)
        self._selected_scene_id = self._resolve_scene(stored_scene)
        self._selected_figure_id = self._resolve_figure(stored_figure)
        self._selected_legend_id = self._resolve_legend(stored_legend)
        self._selected_dataset_id = self._resolve_dataset(stored_dataset)
        self._selected_page = coerce_page(stored_page)

        if (
            stored_scene != self._selected_scene_id
            or stored_figure != self._selected_figure_id
            or stored_legend != self._selected_legend_id
            or stored_dataset != self._selected_dataset_id
            or stored_page != self._selected_page
        ):
            self._save_ui()


    def _load_catalog(self) -> None:
        """Use the API catalog when available; otherwise keep v4 compatibility."""

        fetch = getattr(self.client, "chart_templates", None)
        if fetch is None:
            self._catalog = chart_templates.fallback_catalog()
            self._catalog_error = "the read API client has no template endpoint"
            return
        try:
            payload = fetch(self.settings.read_api_token)
            self._catalog = chart_templates.parse_catalog(payload)
            self._catalog_error = None
        except ReadApiError as exc:
            self._catalog = chart_templates.fallback_catalog()
            if exc.safe_detail:
                from .api_errors import sanitize_detail

                safe = sanitize_detail(exc.detail)
                self._catalog_error = (
                    f"read API error {exc.status_code}: {safe}" if safe else exc.user_message
                )
            else:
                self._catalog_error = exc.user_message
        except (chart_templates.CatalogError, TypeError, ValueError) as exc:
            self._catalog = chart_templates.fallback_catalog()
            self._catalog_error = safe_error_text(exc, service="read API")


    def _resolve_scene(self, stored: str | None) -> str | None:
        if stored is not None and scenes.find_scene(self._state, stored) is not None:
            return stored
        scene_list = self._state.get("scenes", [])
        if scene_list:
            return scene_list[0]["id"]
        return None


    def _resolve_figure(self, stored: str | None) -> str | None:
        if stored is None or self._selected_scene_id is None:
            return None
        scene = scenes.find_scene(self._state, self._selected_scene_id)
        if scene is None or scenes.find_figure(scene, stored) is None:
            return None
        return stored


    def _resolve_legend(self, stored: str | None) -> str | None:
        if stored is None or self._selected_scene_id is None:
            return None
        scene = scenes.find_scene(self._state, self._selected_scene_id)
        if scene is None or scenes.find_legend(scene, stored) is None:
            return None
        return stored


    def _resolve_dataset(self, stored: str | None) -> str | None:
        if stored is None:
            return None
        if datasets.find_dataset(self._state, stored) is None:
            return None
        return stored


    def _save_ui(self) -> None:
        if not self._require_active_session(action="update dashboard view state"):
            return
        label = self.session.label
        scene_id = self._selected_scene_id
        figure_id = self._selected_figure_id
        legend_id = self._selected_legend_id
        dataset_id = self._selected_dataset_id
        collapsed = self._tray_collapsed
        page = self._selected_page
        try:
            self._state, _ = self.store.mutate(
                lambda data: scenes.set_ui(
                    data,
                    label,
                    selected_scene_id=scene_id,
                    selected_figure_id=figure_id,
                    selected_legend_id=legend_id,
                    selected_dataset_id=dataset_id,
                    scenes_tray_collapsed=collapsed,
                    page=page,
                )
            )
        except (scenes.SceneError, StateError) as exc:
            previous_scene = self._selected_scene_id
            previous_dataset = self._selected_dataset_id
            self._state = self.store.load()
            self._selected_scene_id = self._resolve_scene(previous_scene)
            self._selected_figure_id = None
            self._selected_legend_id = None
            self._selected_dataset_id = self._resolve_dataset(previous_dataset)
            self._notify(str(exc), error=True)


    def _bump_dataset_render_epoch(self) -> None:
        """Invalidate in-flight dataset probes before replacing their widgets."""

        self._dataset_render_epoch += 1
        with self._dataset_probe_lock:
            self._dataset_probe_pending.clear()
            self._dataset_export_widgets.clear()


    def _invalidate_dataset_probes(self) -> None:
        """Cancel all background probes on session teardown/revocation."""

        self._dataset_session_destroyed = True
        self._bump_dataset_render_epoch()
        with self._dataset_probe_lock:
            self._dataset_probe_cache.clear()


    def _on_session_destroyed(self, _document: Any = None) -> None:
        """Bokeh session teardown callback: stop all outstanding probe work."""

        self._invalidate_dataset_probes()


    def _capture_render_caches(self) -> dict[str, Any]:
        return {
            "scene_buttons": self._scene_buttons,
            "grid": self._grid,
            "figure_cards": self._figure_cards,
            "bokeh_views": self._bokeh_views,
            "legend_cards": self._legend_cards,
            "grid_item_ids": self._grid_item_ids,
            "tray_card": self.tray_card,
            "tray_body": self.tray_body,
            "settings_card": self.settings_card,
            "settings_body": self.settings_body,
            "rail": self.rail,
            "page_selector": self.page_selector,
            "view_objects": list(self._view.objects),
            "export_widgets": dict(self._dataset_export_widgets),
        }


    def _restore_render_caches(self, saved: dict[str, Any]) -> None:
        self._scene_buttons = saved["scene_buttons"]
        self._grid = saved["grid"]
        self._figure_cards = saved["figure_cards"]
        self._bokeh_views = saved["bokeh_views"]
        self._legend_cards = saved["legend_cards"]
        self._grid_item_ids = saved["grid_item_ids"]
        self.tray_card = saved["tray_card"]
        self.tray_body = saved["tray_body"]
        self.settings_card = saved["settings_card"]
        self.settings_body = saved["settings_body"]
        self.rail = saved["rail"]
        self.page_selector = saved["page_selector"]
        self._dataset_export_widgets = saved["export_widgets"]
        self._view.objects = saved["view_objects"]


    def refresh(self) -> None:
        self._render()


    def _render(self) -> None:
        if self._render_depth > 0:
            # Defer and coalesce nested refresh() requests (e.g. from widget
            # watchers during model construction) until the outer render has
            # finished swapping _view.objects and releasing its hold.
            self._render_queued = True
            return

        self._render_depth = 1
        try:
            self._render_once()
        except Exception:
            self._render_queued = False
            raise
        finally:
            self._render_depth = 0

        if self._render_queued:
            self._render_queued = False
            self._render()


    def _render_once(self) -> None:
        # Every render replaces the widget set, so older probe completions must
        # no longer be allowed to mutate it.
        saved = self._capture_render_caches()
        self._bump_dataset_render_epoch()
        try:
            self._prune_drafts()
            self._scene_buttons = {}
            self._grid = None
            self._figure_cards = {}
            self._bokeh_views = {}
            self._legend_cards = {}
            self._grid_item_ids = {}
            self.tray_card = None
            self.tray_body = None
            self.settings_card = None
            self.settings_body = None
            self.rail = None
            self._refresh_tool()
            objects: list[Any] = [
                self._render_header(),
                self._render_page(),
                self.conflict_modal,
            ]
            if self._ds_add_modal is not None:
                objects.append(self._ds_add_modal)
            objects.append(self.notice)
            if self._selected_page == PAGE_DASHBOARDS:
                objects.append(self.tool_dial)
            # Swap caches and visible content together, only after successful render.
            self._view.objects = objects
        except Exception:
            self._restore_render_caches(saved)
            raise
        schedule_checks = getattr(self, "_schedule_dataset_preview_checks", None)
        if callable(schedule_checks):
            schedule_checks()


    def _is_owner(self) -> bool:
        return bool(getattr(self.session, "role", None) == "owner")


    def _render_page(self) -> pn.viewable.Viewable:
        if self._selected_page == PAGE_DATASETS:
            return self._render_datasets_page()
        if self._selected_page == PAGE_DATASOURCES and self._is_owner():
            return self._render_datasources_page()
        if self._selected_page == PAGE_USERS and self._is_owner():
            return self._render_users_page()
        if self._selected_page == PAGE_DASHBOARDS or not self._is_owner():
            # fall through to dashboards for editor/unknown selections
            pass
        if self._selected_page not in (PAGE_DASHBOARDS, PAGE_DATASETS, PAGE_DATASOURCES, PAGE_USERS):
            self._selected_page = PAGE_DASHBOARDS
        if self._selected_page in (PAGE_DATASOURCES, PAGE_USERS) and not self._is_owner():
            self._selected_page = PAGE_DASHBOARDS
        return pn.Row(
            self._render_rail(),
            self._render_canvas(),
            sizing_mode="stretch_both",
            styles={"min-height": "0"},
        )
