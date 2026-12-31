"""Typed session view state for the Panel dashboard shell.

The persisted scene/dataset state lives in ``StateStore`` and is shared across
sessions. Everything in this module is session-local UI state: selections,
drafts, pending-action guards, modal widget references, and inline notices.

``ShellViewState`` is the backing store for ``DashboardShell``. ``ViewStateMixin``
exposes the historical private attribute names as properties so existing
callbacks, tests, and browser-session flows keep their exact object identity and
assignment semantics while the state itself is typed and grouped by concern.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import panel as pn

from .state import PAGE_DASHBOARDS, PAGES

if TYPE_CHECKING:
    from .workspace_charts import BokehChartView


def coerce_page(value: Any) -> str:
    """Return a known page id, falling back to the dashboards page."""

    return value if value in PAGES else PAGE_DASHBOARDS


@dataclass
class SelectionState:
    """Selected items, active page, and drawer/tool toggles for one session."""

    scene_id: str | None = None
    figure_id: str | None = None
    legend_id: str | None = None
    dataset_id: str | None = None
    page: str = PAGE_DASHBOARDS
    tray_collapsed: bool = False
    settings_collapsed: bool = True
    delete_confirm: bool = False
    legend_delete_confirm_id: str | None = None
    dataset_delete_confirm_id: str | None = None
    figure_delete_confirm_id: str | None = None
    tool: str = "figure"
    locked: bool = False

    def signature(self) -> tuple[Any, ...]:
        """Return the persisted selection tuple used to detect stale UI state."""

        return (
            self.scene_id,
            self.figure_id,
            self.legend_id,
            self.dataset_id,
            self.page,
        )

    def reset_selections(self, *, scene_id: str | None = None) -> None:
        """Clear figure/legend selection when switching scenes."""

        self.scene_id = scene_id
        self.figure_id = None
        self.legend_id = None
        self.delete_confirm = False


@dataclass
class PendingActionsState:
    """Pending/duplicate-submit guards for async and modal actions."""

    dataset_create: bool = False
    dataset_delete: bool = False
    dataset_sync: set[str] = field(default_factory=set)
    dataset_export: set[str] = field(default_factory=set)
    user_action: bool = False
    credential_action: bool = False
    figure_publish: bool = False
    figure_delete: bool = False

    def begin_item(self, bucket: str, item_id: str) -> bool:
        """Mark ``item_id`` pending in ``bucket``; return False if already pending."""

        items: set[str] = getattr(self, bucket)
        if item_id in items:
            return False
        items.add(item_id)
        return True

    def finish_item(self, bucket: str, item_id: str) -> None:
        """Clear a per-item guard once the action settles."""

        getattr(self, bucket).discard(item_id)


@dataclass
class DraftState:
    """Session-local figure drafts and parsed Bokeh chart caches."""

    drafts: dict[str, dict[str, Any]] = field(default_factory=dict)
    draft_baselines: dict[str, tuple[Any, ...]] = field(default_factory=dict)
    suspend_settings: bool = False
    pending_publish: tuple[str, str] | None = None
    legend_channel_support: dict[tuple[str, tuple[Any, ...]], tuple[str, ...]] = field(
        default_factory=dict
    )
    bokeh_views: dict[str, BokehChartView | None] = field(default_factory=dict)


@dataclass
class DatasetFormState:
    """Widget references for dataset creation, sync, and export forms."""

    create_button: pn.widgets.Button | None = None
    create_name: pn.widgets.TextInput | None = None
    create_window_days: pn.widgets.IntInput | None = None
    create_end_mode: pn.widgets.Select | None = None
    create_end_date: pn.widgets.DatePicker | None = None
    create_refresh_hours: pn.widgets.IntInput | None = None
    create_aggregation: pn.widgets.Select | None = None
    create_frame_size: pn.widgets.IntInput | None = None
    create_frame_unit: pn.widgets.Select | None = None
    create_error: pn.pane.HTML | None = None

    sync_window_days: pn.widgets.IntInput | None = None
    sync_end_mode: pn.widgets.Select | None = None
    sync_end_date: pn.widgets.DatePicker | None = None
    sync_refresh_hours: pn.widgets.IntInput | None = None
    sync_aggregation: pn.widgets.Select | None = None
    sync_frame_size: pn.widgets.IntInput | None = None
    sync_frame_unit: pn.widgets.Select | None = None
    sync_message: pn.pane.HTML | None = None

    export_widgets: dict[str, dict[str, Any]] = field(default_factory=dict)


@dataclass
class DatasourceViewState:
    """Owner-only API Endpoints page selection, drafts, and modal state."""

    notice: str = ""
    selected_id: str | None = None
    loaded_raw: dict[str, Any] | None = None
    view: str = "instances"
    template_selected_id: str | None = None
    template_loaded_raw: dict[str, Any] | None = None
    instance_from_template: str | None = None
    add_modal: pn.Modal | None = None
    add_template_id: str | None = None
    add_instance_id: str | None = None
    add_widgets: dict[str, Any] = field(default_factory=dict)
    template_modal_widgets: dict[str, Any] = field(default_factory=dict)

    def close_modal(self) -> None:
        """Clear all instance-modal references."""

        self.add_modal = None
        self.add_template_id = None
        self.add_instance_id = None
        self.add_widgets = {}

    def close_template_modal(self) -> None:
        """Clear template-modal references."""

        self.add_modal = None
        self.template_selected_id = None
        self.template_loaded_raw = None
        self.template_modal_widgets = {}


@dataclass
class UserViewState:
    """Owner-only Users page inline notice."""

    notice: str = ""


@dataclass
class NoticeState:
    """Transient notice sequencing (restarts the CSS fade for repeated text)."""

    seq: int = 0

    def next(self) -> int:
        """Advance and return the next notice sequence number."""

        self.seq += 1
        return self.seq


@dataclass
class ShellViewState:
    """Aggregate typed view state owned by one ``DashboardShell`` instance."""

    selection: SelectionState = field(default_factory=SelectionState)
    pending: PendingActionsState = field(default_factory=PendingActionsState)
    drafts: DraftState = field(default_factory=DraftState)
    dataset_forms: DatasetFormState = field(default_factory=DatasetFormState)
    datasource: DatasourceViewState = field(default_factory=DatasourceViewState)
    users: UserViewState = field(default_factory=UserViewState)
    notice: NoticeState = field(default_factory=NoticeState)


def _state_property(group: str, name: str) -> property:
    """Bind a shell attribute to ``self._view_state.<group>.<name>``."""

    def getter(self: Any) -> Any:
        return getattr(getattr(self._view_state, group), name)

    def setter(self: Any, value: Any) -> None:
        setattr(getattr(self._view_state, group), name, value)

    return property(getter, setter)


class ViewStateMixin:
    """Compatibility properties backed by ``ShellViewState``."""

    _view_state: ShellViewState

    # Selection state
    _selected_scene_id = _state_property("selection", "scene_id")
    _selected_figure_id = _state_property("selection", "figure_id")
    _selected_legend_id = _state_property("selection", "legend_id")
    _selected_dataset_id = _state_property("selection", "dataset_id")
    _selected_page = _state_property("selection", "page")
    _tray_collapsed = _state_property("selection", "tray_collapsed")
    _settings_collapsed = _state_property("selection", "settings_collapsed")
    _delete_confirm = _state_property("selection", "delete_confirm")
    _legend_delete_confirm_id = _state_property("selection", "legend_delete_confirm_id")
    _dataset_delete_confirm_id = _state_property("selection", "dataset_delete_confirm_id")
    _figure_delete_confirm_id = _state_property("selection", "figure_delete_confirm_id")
    _tool = _state_property("selection", "tool")
    _locked = _state_property("selection", "locked")

    # Pending action guards
    _dataset_create_pending = _state_property("pending", "dataset_create")
    _dataset_delete_pending = _state_property("pending", "dataset_delete")
    _dataset_sync_pending = _state_property("pending", "dataset_sync")
    _dataset_export_pending = _state_property("pending", "dataset_export")
    _user_action_pending = _state_property("pending", "user_action")
    _credential_action_pending = _state_property("pending", "credential_action")
    _figure_publish_pending = _state_property("pending", "figure_publish")
    _figure_delete_pending = _state_property("pending", "figure_delete")

    # Draft and chart caches
    _drafts = _state_property("drafts", "drafts")
    _draft_baselines = _state_property("drafts", "draft_baselines")
    _suspend_settings = _state_property("drafts", "suspend_settings")
    _pending_publish = _state_property("drafts", "pending_publish")
    _legend_channel_support = _state_property("drafts", "legend_channel_support")
    _bokeh_views = _state_property("drafts", "bokeh_views")

    # Dataset form widgets
    dataset_create_button = _state_property("dataset_forms", "create_button")
    dataset_create_name = _state_property("dataset_forms", "create_name")
    dataset_create_window_days = _state_property("dataset_forms", "create_window_days")
    dataset_create_end_mode = _state_property("dataset_forms", "create_end_mode")
    dataset_create_end_date = _state_property("dataset_forms", "create_end_date")
    dataset_create_refresh_hours = _state_property("dataset_forms", "create_refresh_hours")
    dataset_create_aggregation = _state_property("dataset_forms", "create_aggregation")
    dataset_create_frame_size = _state_property("dataset_forms", "create_frame_size")
    dataset_create_frame_unit = _state_property("dataset_forms", "create_frame_unit")
    dataset_create_error = _state_property("dataset_forms", "create_error")
    dataset_sync_window_days = _state_property("dataset_forms", "sync_window_days")
    dataset_sync_end_mode = _state_property("dataset_forms", "sync_end_mode")
    dataset_sync_end_date = _state_property("dataset_forms", "sync_end_date")
    dataset_sync_refresh_hours = _state_property("dataset_forms", "sync_refresh_hours")
    dataset_sync_aggregation = _state_property("dataset_forms", "sync_aggregation")
    dataset_sync_frame_size = _state_property("dataset_forms", "sync_frame_size")
    dataset_sync_frame_unit = _state_property("dataset_forms", "sync_frame_unit")
    dataset_sync_message = _state_property("dataset_forms", "sync_message")
    _dataset_export_widgets = _state_property("dataset_forms", "export_widgets")

    # Datasources page state
    _ds_notice = _state_property("datasource", "notice")
    _ds_selected_id = _state_property("datasource", "selected_id")
    _ds_loaded_raw = _state_property("datasource", "loaded_raw")
    _ds_view = _state_property("datasource", "view")
    _ds_template_selected_id = _state_property("datasource", "template_selected_id")
    _ds_template_loaded_raw = _state_property("datasource", "template_loaded_raw")
    _ds_instance_from_template = _state_property("datasource", "instance_from_template")
    _ds_add_modal = _state_property("datasource", "add_modal")
    _ds_add_template_id = _state_property("datasource", "add_template_id")
    _ds_add_instance_id = _state_property("datasource", "add_instance_id")
    _ds_add_widgets = _state_property("datasource", "add_widgets")
    _ds_template_modal_widgets = _state_property("datasource", "template_modal_widgets")

    # Users page and transient notices
    _user_notice = _state_property("users", "notice")
    _notice_seq = _state_property("notice", "seq")

    def reset_view_state(self) -> None:
        """Replace the backing store with fresh typed defaults."""

        self._view_state = ShellViewState()
