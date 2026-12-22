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

import csv
import html
import logging
import io
import json
import re
import secrets
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from typing import Any, cast

import panel as pn

from . import chart_templates, datasets, scenes, time_windows
from copy import deepcopy

from . import ui_tokens as ui

def _json_dumps(value: Any) -> str:
    return json.dumps(value, indent=2, sort_keys=False)

def _json_loads_maybe(raw: str, default: Any) -> Any:
    raw = (raw or '').strip()
    if not raw:
        return deepcopy(default)
    return json.loads(raw)

def _tags_to_text(tags: Any) -> str:
    if not isinstance(tags, dict):
        return ''
    lines = []
    for k, v in tags.items():
        lines.append(f"{k}={v}")
    return '\n'.join(lines)

def _tags_from_text(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in (text or '').splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        if '=' in line:
            k, v = line.split('=', 1)
        elif ':' in line:
            k, v = line.split(':', 1)
        else:
            k, v = line, ''
        k = k.strip(); v = v.strip()
        if k:
            out[k] = v
    return out

from .auth import Session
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
    ChangeBroker,
    ChangeEvent,
    LayoutChanged,
    SceneDeleted,
)
from .read_client import ReadApiError, ReadClient
from .settings import DashboardSettings
from .state import (
    AGGREGATIONS,
    AGGREGATION_WINDOWS,
    DATASET_AGGREGATIONS,
    GRID_COLUMNS,
    GRID_ROW_HEIGHT,
    GRID_ROWS,
    GRID_WIDTH,
    LEGEND_CHANNELS,
    PAGE_DASHBOARDS,
    PAGE_DATASETS,
    PAGE_DATASOURCES,
    PAGE_USERS,
    PAGES,
    StateError,
    StateStore,
    default_dataset_sync,
    normalize_chart_settings,
    validate_chart_settings,
    validate_figure_date_range,
    validate_mappings,
    validate_template_settings,
)

RAIL_TAB_WIDTH = 44
DRAWER_WIDTH = 340
HEADER_HEIGHT = 56

DATASET_EXPORT_ROW_LIMIT = 10000
DATASET_PROBE_ROWS = 2000
DATASET_READING_FIELDS = [
    "location",
    "location_id",
    "serial_number",
    "channel_no",
    "identification",
    "unit",
    "data_kind",
    "series_id",
    "file_id",
    "ts",
    "ts_utc",
    "value",
    "filename",
    "download_time",
    "is_aquifer_test",
    "timezone",
]
DATASET_COLUMN_FILTER_FIELDS = DATASET_READING_FIELDS
DATASET_DATE_FIELDS = ["ts", "ts_utc", "download_time"]
DATASET_VALUE_FIELDS = ["value"]
DATASET_END_MODE_OPTIONS = {
    "Today (sliding)": "today",
    "Fixed date": "fixed_date",
}
DATASET_END_MODE_LABELS = {
    value: label for label, value in DATASET_END_MODE_OPTIONS.items()
}


def _dataset_end_mode_value(label: Any) -> str:
    """Return the state value for a visible label or an already-normalized value."""

    text = str(label)
    if text in DATASET_END_MODE_LABELS:
        return text
    return DATASET_END_MODE_OPTIONS.get(text, "today")


def _dataset_end_mode_label(value: Any) -> str:
    """Translate a state window-end value into its visible label."""

    return DATASET_END_MODE_LABELS.get(str(value), "Today (sliding)")


def _dataset_end_date_value(raw: Any) -> str | None:
    """Return a canonical YYYY-MM-DD value for state, or None for no date."""

    if raw is None or raw == "":
        return None
    if isinstance(raw, datetime):
        raw = raw.date()
    if isinstance(raw, date):
        return raw.isoformat()
    if isinstance(raw, str):
        parsed = date.fromisoformat(raw)
        if parsed.isoformat() != raw:
            raise ValueError("End date must be YYYY-MM-DD")
        return parsed.isoformat()
    raise ValueError("End date must be a valid date")


def _dataset_date_picker_value(raw: Any) -> date | None:
    """Return a DatePicker value for a canonical state date string."""

    try:
        value = _dataset_end_date_value(raw)
    except ValueError:
        return None
    return date.fromisoformat(value) if value is not None else None

SHELL_CSS = """
.td-shell { background: #f5f6f8; }
.td-rail { background: #fff; }
.td-rail-card { border: 0; }
.td-canvas { background: #fff; padding: 1rem 1.25rem; }
.td-muted { color: #5b6472; }
.td-empty {
  border: 1px dashed #b8c0cc;
  border-radius: 0.4rem;
  padding: 2rem 1rem;
  text-align: center;
  color: #5b6472;
}
.td-status { margin: 0.25rem 0; }
.td-status-error { color: #a11616; }
.td-scene-button { text-align: left; }
.td-pill { display:inline-block; }
.td-banner { margin: 0.25rem 0; }
"""

# The header is an HTML pane, whose content lives in its own shadow root, so
# shell stylesheets do not reach it. Inline styles pin the banner to the
# viewport: it spans the full width and stays put while the canvas scrolls.
HEADER_GRID_STYLE = (
    "position:fixed;top:0;left:0;right:0;width:100vw;"
    f"height:{HEADER_HEIGHT}px;box-sizing:border-box;z-index:5000;"
    "display:grid;grid-template-columns:1fr auto 1fr;align-items:center;"
    "gap:1rem;background:#fff;border-bottom:1px solid #d8dde6;"
    "padding:0.65rem 1rem;"
)
HEADER_CENTER_STYLE = (
    "justify-self:center;min-width:0;max-width:60vw;text-align:center;"
    "white-space:nowrap;overflow:hidden;text-overflow:ellipsis;"
)
HEADER_RIGHT_STYLE = "justify-self:end;display:flex;align-items:center;gap:0.75rem;"
MUTED_STYLE = "color:#5b6472;"

AGGREGATION_OPTIONS = {
    "Mean": "mean",
    "Minimum": "min",
    "Maximum": "max",
    "Count": "count",
    "Sum": "sum",
}
ASPECT_OPTIONS = {
    "Auto": "auto",
    "4:3": "4:3",
    "3:2": "3:2",
    "16:9": "16:9",
    "1:1": "1:1",
    "2:1": "2:1",
}
SCALE_OPTIONS = {"Linear": "linear", "Log": "log"}
RENDERER_OPTIONS = {"Matplotlib (PNG)": "matplotlib", "Bokeh (interactive)": "bokeh"}
PAGE_OPTIONS = {
    "Dashboards": PAGE_DASHBOARDS,
    "Datasets": PAGE_DATASETS,
}
PAGE_OPTIONS_OWNER = {
    "Dashboards": PAGE_DASHBOARDS,
    "Datasets": PAGE_DATASETS,
    "API Endpoints": PAGE_DATASOURCES,
    "Users": PAGE_USERS,
}
PAGE_LABELS = {value: label for label, value in PAGE_OPTIONS_OWNER.items()}


# The legend host figure uses a fixed range that chart coordinates rarely land
# in, so the swatch dummy glyphs normally never paint in the plot area.
LEGEND_HOST_RANGE = (10.0, 11.0)


@dataclass(frozen=True)
class BokehChartView:
    """A parsed Bokeh chart payload with its native legends detached.

    Bokeh legends act on the renderers they list, so a legend hosted in another
    figure can mute or hide the chart's glyphs as long as both figures belong to
    one Bokeh document. The dashboard renders every chart and legend card in the
    same Panel session document, then hosts the chart's legends in a separate
    legend-only figure.
    """

    root: Any
    plots: tuple[Any, ...]
    legends: tuple[Any, ...]
    mapping: dict[str, str]
    pane: pn.pane.Bokeh


def bokeh_chart_view(item: Any, *, mapping: Mapping[str, str] | None = None) -> BokehChartView:
    """Parse an API ``json_item`` payload and detach its native legends.

    The API serializes the model together with a temporary document. Panel
    assigns the model to the session document, so the temporary root is removed
    first; Bokeh rejects a model owned by two documents.
    """

    from bokeh.document import Document
    from bokeh.models import Plot

    payload = item if isinstance(item, dict) else {}
    document_json = payload.get("doc")
    root_id = payload.get("root_id")
    if not isinstance(document_json, dict) or not isinstance(root_id, str):
        raise ValueError("the chart response is not a Bokeh document")
    document = Document.from_json(cast(Any, document_json))
    root = document.get_model_by_id(cast(Any, root_id))
    if root is None:
        raise ValueError("the chart response has no Bokeh root model")
    document.remove_root(root)

    plots: tuple[Any, ...] = tuple(root.select({"type": Plot}))
    legends: list[Any] = []
    for plot in plots:
        for legend in list(plot.legend):
            # ``Plot.legend`` lists the legends placed in the figure's layout
            # slots. Remove each from its slot so the chart card never draws it.
            for slot in ("center", "above", "below", "left", "right"):
                layout = getattr(plot, slot)
                if legend in layout:
                    layout.remove(legend)
            legends.append(legend)

    return BokehChartView(
        root=root,
        plots=plots,
        legends=tuple(legends),
        mapping={
            str(channel): str(column) for channel, column in (mapping or {}).items() if column
        },
        pane=pn.pane.Bokeh(root, sizing_mode="stretch_both"),
    )


def bokeh_chart_pane(item: Any) -> Any:
    """Embed an API-rendered Bokeh ``json_item`` chart without its legend."""

    return bokeh_chart_view(item).pane


def linked_legend_figure(
    view: BokehChartView, *, hidden_channels: Sequence[str] = ()
) -> Any | None:
    """Build a legend-only figure linked to ``view``'s chart renderers.

    Each legend entry lists a dummy renderer that paints the swatch (a plot can
    only paint renderers it owns) and the chart's real renderers, which the
    legend's click policy mutes or hides. ``hidden_channels`` drops whole
    channel groups by matching their legend titles against the chart mapping.
    Returns ``None`` when no entries remain.
    """

    from bokeh.models.annotations import Legend, LegendItem
    from bokeh.models.ranges import Range1d
    from bokeh.plotting import figure

    hidden_columns = {
        view.mapping[channel] for channel in hidden_channels if view.mapping.get(channel)
    }
    selected = [
        legend for legend in view.legends if not (legend.title and legend.title in hidden_columns)
    ]
    if not selected:
        return None

    host = figure(
        toolbar_location=None,
        title=None,
        x_range=Range1d(start=LEGEND_HOST_RANGE[0], end=LEGEND_HOST_RANGE[1]),
        y_range=Range1d(start=LEGEND_HOST_RANGE[0], end=LEGEND_HOST_RANGE[1]),
        min_border=0,
        sizing_mode="stretch_both",
        outline_line_alpha=0.0,
        border_fill_alpha=0.0,
        background_fill_alpha=0.0,
    )
    host.axis.visible = False
    host.grid.visible = False

    for legend in selected:
        items = []
        for entry in legend.items:
            dummies = []
            for renderer in entry.renderers:
                dummy = _legend_swatch_renderer(renderer)
                if dummy is not None:
                    host.renderers.append(dummy)
                    dummies.append(dummy)
            items.append(
                LegendItem(
                    label=entry.label,
                    renderers=[*dummies, *list(entry.renderers)],
                )
            )
        if not items:
            continue
        # The bokeh type stubs expose ``Legend.items`` as a property, so set it
        # after construction rather than passing it to the dataclass init.
        hosted = Legend(
            title=legend.title,
            click_policy=legend.click_policy,
        )
        hosted.items = items
        host.add_layout(hosted, "center")
    if not host.legend:
        return None
    return host


def _legend_swatch_renderer(renderer: Any) -> Any:
    """Clone a chart renderer into a one-row dummy that paints its legend swatch.

    Legend swatches are painted through the hosting plot's view manager, so a
    renderer owned only by the chart figure has no view in the legend figure and
    its swatch stays blank. The clone copies the glyph styling and one row of
    the source data (for field-driven styling); its chart coordinates normally
    fall outside the host's fixed range, so it does not paint in the plot area.
    """

    from bokeh.models.renderers import GlyphRenderer
    from bokeh.models.sources import ColumnDataSource

    source = getattr(renderer, "data_source", None)
    data = getattr(source, "data", None)
    if not isinstance(source, ColumnDataSource) or not data:
        return None
    columns: dict[str, list[Any]] = {}
    for key, values in data.items():
        try:
            row = list(values)[:1]
        except TypeError:
            row = [values]
        if not row:
            return None
        columns[key] = row
    try:
        glyph = renderer.glyph.clone()
    except (AttributeError, TypeError):  # pragma: no cover - exotic renderer
        return None
    return GlyphRenderer(
        glyph=glyph,
        data_source=ColumnDataSource(data=columns),
        name=f"legend-swatch-{renderer.id}",
    )


# The notice is an HTML pane too, so it carries its own stylesheet. Fixing it to
# the viewport keeps transient messages out of the shell's layout.
NOTICE_CSS = """
:host {
  position: fixed;
  right: 7.5rem;
  bottom: 1rem;
  z-index: 9999;
  width: auto;
  max-width: min(28rem, calc(100vw - 9rem));
  pointer-events: none;
}
.td-notice {
  margin: 0;
  padding: 0.5rem 0.9rem;
  border: 1px solid #d8dde6;
  border-radius: 0.4rem;
  background: #fff;
  box-shadow: 0 4px 16px rgba(0, 0, 0, 0.16);
  color: #1d2433;
  animation: td-notice-dismiss 3s forwards;
}
.td-notice-error { color: #a11616; border-color: #e3b4b4; }
@keyframes td-notice-dismiss {
  0%, 85% { opacity: 1; }
  100% { opacity: 0; visibility: hidden; }
}
"""

# The tool dial is fixed to the viewport, like the notice, so it overlays the
# grid instead of taking layout space. The notice sits to its left.
SPEEDDIAL_CSS = """
:host {
  position: fixed;
  right: 1rem;
  bottom: 1rem;
  z-index: 9000;
  width: max-content !important;
  height: auto !important;
}
.td-speeddial {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  gap: 0.4rem;
}
.td-speeddial-options {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  gap: 0.35rem;
}
.td-speeddial .bk-btn {
  border-radius: 999px;
  padding: 0.45rem 0.9rem;
  font-weight: 600;
  box-shadow: 0 4px 16px rgba(0, 0, 0, 0.16);
}
.td-speeddial-main.bk-btn {
  background: #1f6feb;
  color: #fff;
  border-color: #1f6feb;
}
"""

TOOL_OPTIONS = {
    "lock": {"label": "Lock", "icon": "lock"},
    "figure": {"label": "Figure", "icon": "chart-line"},
    "legend": {"label": "Legend", "icon": "list"},
}

LEGEND_CHANNEL_LABELS = {
    "color": "Color",
    "marker": "Marker",
    "style": "Line style",
}

RAIL_CSS = """
:host {
  min-width: 0 !important;
  max-width: none !important;
  width: max-content !important;
}
"""

DRAWER_CSS = f"""
:host {{
  display: flex !important;
  flex-direction: row !important;
  align-items: stretch !important;
  align-self: stretch !important;
  flex: 0 0 auto !important;
  gap: 0 !important;
  overflow: visible !important;
  height: auto !important;
  width: auto !important;
  min-width: 0 !important;
  max-width: none !important;
  background: #fff;
  box-shadow: none !important;
  outline: none !important;
}}
.card-header {{
  flex: 0 0 {RAIL_TAB_WIDTH}px !important;
  width: {RAIL_TAB_WIDTH}px !important;
  min-height: 0 !important;
  height: auto !important;
  align-self: stretch !important;
  margin-right: 0 !important;
  padding: 0.5rem 0 !important;
  position: static !important;
  display: flex !important;
  flex-direction: column !important;
  align-items: center !important;
  justify-content: flex-start !important;
  border: 0 !important;
  border-right: 1px solid #d8dde6;
  border-bottom: 1px solid #d8dde6;
  border-radius: 0 !important;
  background: #fff !important;
}}
.card-button {{
  margin: 0 0 0.5rem 0 !important;
  flex: none;
}}
.card-header-row {{
  align-self: stretch !important;
  justify-content: center !important;
  align-items: center !important;
  margin: 0 !important;
  padding: 0 !important;
  width: auto !important;
  height: auto !important;
  max-height: none !important;
}}
.td-card-body {{
  flex: 0 0 {DRAWER_WIDTH}px !important;
  width: {DRAWER_WIDTH}px !important;
  max-width: calc(100vw - {RAIL_TAB_WIDTH}px) !important;
  min-width: 0 !important;
  height: auto !important;
  align-self: stretch !important;
  overflow-y: auto !important;
  background: #fff;
  border: 1px solid #d8dde6;
  border-left: 0;
  padding: 0.75rem;
  box-shadow: 6px 0 16px rgba(0, 0, 0, 0.12);
}}
"""

DRAWER_TITLE_CSS = """
:host {
  writing-mode: vertical-rl;
  transform: rotate(180deg);
  align-self: center !important;
  font-size: 1rem;
  font-weight: 600;
  white-space: nowrap;
  margin: 0 !important;
  padding: 0 !important;
}
"""


class PublishConflict(Exception):
    """Raised inside a state mutation when publishing would overwrite a change."""


def drawer_title(text: str) -> pn.pane.HTML:
    """A vertical tab label that reads bottom-to-top."""

    return pn.pane.HTML(
        f"<span>{html.escape(text)}</span>",
        css_classes=["td-drawer-title"],
        stylesheets=[DRAWER_TITLE_CSS],
        margin=0,
    )


class DashboardShell:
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
        self.store = store
        self.client = client
        self.session = session
        self.settings = settings
        self._broker = broker
        self.auth_store = auth_store
        self.admin_client = admin_client
        self._document = pn.state.curdoc

        self._state: dict[str, Any] = {}
        self._selected_scene_id: str | None = None
        self._selected_figure_id: str | None = None
        self._selected_legend_id: str | None = None
        self._selected_dataset_id: str | None = None
        self._selected_page: str = PAGE_DASHBOARDS
        self._tray_collapsed = False
        self._settings_collapsed = False
        self._delete_confirm = False
        self._tool = "figure"
        self._locked = False
        self._dial_open = False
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

        # The catalog is fetched from the read API. A minimal built-in catalog
        # keeps the v4 settings usable when geofig metadata is unavailable, and
        # the reason is surfaced in the settings drawer instead of failing silently.
        self._catalog: dict[str, Any] = chart_templates.fallback_catalog()
        self._catalog_error: str | None = None

        self._scene_buttons: dict[str, pn.widgets.Button] = {}
        self.confirm_delete_button: pn.widgets.Button | None = None
        self.cancel_delete_button: pn.widgets.Button | None = None
        self.notice: pn.pane.HTML
        self.lock_control: pn.Column
        self.tool_dial: pn.Column
        self.tool_button: pn.widgets.Button
        self.tool_options: pn.Column
        self.tool_buttons: dict[str, pn.widgets.Button] = {}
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
        # Kept as an alias for callers that referenced the old fixed control.
        self.lock_control = self.tool_dial

        self._load()
        self._load_catalog()
        self.refresh()
        if self._broker is not None:
            self._broker.register(self, self._document)

    # -- public read-only state -------------------------------------------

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

    # -- state loading -----------------------------------------------------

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
        self._selected_page = stored_page if stored_page in PAGES else PAGE_DASHBOARDS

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
            self._catalog_error = f"read API error {exc.status_code}: {exc.detail}"
        except (chart_templates.CatalogError, TypeError, ValueError) as exc:
            self._catalog = chart_templates.fallback_catalog()
            self._catalog_error = str(exc) or exc.__class__.__name__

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

    # -- public actions ----------------------------------------------------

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
            self._recover(str(exc))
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
            self._recover(str(exc))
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
            self._recover(str(exc))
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

    # -- figure actions ----------------------------------------------------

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
            self._recover(str(exc))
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
            self._recover(str(exc))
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

    def _default_figure_dates(self) -> tuple[str, str]:
        return time_windows.default_figure_dates(site_timezone=self.settings.site_timezone)

    def create_figure(self, x: int, y: int) -> dict[str, Any] | None:
        scene_id = self._selected_scene_id
        if scene_id is None or self._locked:
            return None
        label = self.session.label
        start_date, end_date = self._default_figure_dates()

        def operation(data: dict[str, Any]) -> dict[str, Any]:
            figure = scenes.add_figure(
                data,
                scene_id,
                x,
                y,
                start_date=start_date,
                end_date=end_date,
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
            self._recover(str(exc))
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
        start_date, end_date = self._default_figure_dates()

        def operation(data: dict[str, Any]) -> dict[str, Any]:
            figure = scenes.add_figure_at(
                data,
                scene_id,
                x,
                y,
                width,
                height,
                start_date=start_date,
                end_date=end_date,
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
            self._recover(str(exc))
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
            self._recover(str(exc))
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
            self._recover(str(exc))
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

    # -- unpublished drafts ------------------------------------------------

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
            figure["title"],
            figure["x_label"],
            figure["y_label"],
            figure.get("template"),
            figure.get("aggregation"),
            mappings,
            figure.get("start_date"),
            figure.get("end_date"),
            chart_settings,
            template_settings,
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

    def _refresh_figure_chart(self, figure_id: str) -> None:
        card = self._figure_cards.get(figure_id)
        stored = self._find_figure(figure_id)
        if card is None or stored is None:
            return
        card.set_chart(self._render_chart(self._effective_figure(stored)))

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
        card.set_chart(self._render_legend(legend))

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

    # -- canvas tool dial --------------------------------------------------

    def _build_tool_dial(self) -> pn.Column:
        active = TOOL_OPTIONS[self._tool]
        self.tool_button = pn.widgets.Button(
            label=active["label"],
            icon=active["icon"],
            css_classes=["td-speeddial-main"],
            margin=0,
        )
        self.tool_button.on_click(self._on_tool_button_click)

        self.tool_buttons = {}
        option_buttons: list[Any] = []
        for tool, option in TOOL_OPTIONS.items():
            button = pn.widgets.Button(
                label=option["label"],
                icon=option["icon"],
                margin=0,
                sizing_mode="stretch_width",
            )

            def on_tool_click(event: Any, selected: str = tool) -> None:
                self._on_tool_select(selected)

            button.on_click(on_tool_click)
            self.tool_buttons[tool] = button
            option_buttons.append(button)

        self.tool_options = pn.Column(
            *option_buttons,
            css_classes=["td-speeddial-options"],
            visible=self._dial_open,
            margin=0,
            sizing_mode="stretch_width",
        )
        dial = pn.Column(
            self.tool_options,
            self.tool_button,
            css_classes=["td-speeddial"],
            stylesheets=[SPEEDDIAL_CSS],
            margin=0,
        )
        self._refresh_tool()
        return dial

    def _on_tool_button_click(self, event: Any) -> None:
        if self._selected_scene_id is None:
            return
        self._dial_open = not self._dial_open
        self._refresh_tool()

    def _on_tool_select(self, tool: str) -> None:
        self.set_tool(tool)

    def set_tool(self, tool: str) -> None:
        if tool not in TOOL_OPTIONS:
            raise ValueError(f"unknown tool: {tool}")
        self._tool = tool
        self._locked = tool == "lock"
        self._dial_open = False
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
        disabled = self._selected_scene_id is None
        active = TOOL_OPTIONS[self._tool]
        self.tool_button.disabled = disabled
        self.tool_button.label = active["label"]
        self.tool_button.icon = active["icon"]
        self.tool_button.button_type = "warning" if self._locked else "primary"
        for tool, button in self.tool_buttons.items():
            button.disabled = disabled
            button.button_type = "primary" if tool == self._tool else "light"
        self.tool_options.visible = self._dial_open and not disabled

    # -- notices -----------------------------------------------------------

    def _notify(self, message: str, *, error: bool = False) -> None:
        # The sequence number restarts the CSS fade when the same message is
        # shown again before the pane's value would otherwise be unchanged.
        self._notice_seq += 1
        banner = ui.banner(message, kind="error" if error else "info")
        self.notice.object = banner.replace("<div ", f'<div data-seq="{self._notice_seq}" ', 1)
        self.notice.visible = True

    def _show_notice(self, message: str, level: str = "error") -> None:
        """Show an inline notice near the affected workflow."""
        self._notify(message, error=str(level).lower() == "error")

    def _clear_notice(self) -> None:
        self.notice.object = ""
        self.notice.visible = False

    def _recover(self, message: str) -> None:
        """Reload the latest state after a failed operation and show the error."""

        previous = self._selected_scene_id
        self._state = self.store.load()
        self._selected_scene_id = self._resolve_scene(previous)
        self._selected_figure_id = None
        self._selected_legend_id = None
        self._delete_confirm = False
        self._notify(message, error=True)
        self.refresh()

    # -- live updates ------------------------------------------------------

    def _publish_change(self, event: ChangeEvent) -> None:
        if self._broker is not None:
            self._broker.publish(event, origin=self)

    def _schedule_document(self, callback: Any) -> None:
        if self._document is None:
            callback()
            return
        try:
            self._document.add_next_tick_callback(callback)
        except Exception:
            # The session may have gone away between delivery and the follow-up
            # chart load. A reconnect rebuilds from state.
            return

    def on_remote_changes(self, events: Sequence[ChangeEvent]) -> None:
        """Apply a batch of changes made by another live session."""

        if not events:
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
        card.set_chart(self._render_chart(effective))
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

    # -- rendering ---------------------------------------------------------

    def refresh(self) -> None:
        self._render()

    def _render(self) -> None:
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
        self._view.objects = objects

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

    # -- datasources (owner-only) ------------------------------------------

    def _render_datasources_page(self) -> pn.Column:
        if not self._is_owner() or self.admin_client is None:
            msg = "Datasource admin API is not configured." if self._is_owner() else "Not authorized."
            return pn.Column(pn.pane.HTML(ui.banner(msg, kind="error" if self._is_owner() else "info")))
        notice = getattr(self, "_ds_notice", "")
        try:
            items = self.admin_client.list_datasources()
        except Exception as exc:
            return pn.Column(
                pn.pane.HTML(ui.banner(f"Failed to load datasources: {exc}", kind="error"))
            )
        templates = [ds for ds in items if str(ds.get("kind") or "instance") == "template"]
        instances = [ds for ds in items if str(ds.get("kind") or "instance") == "instance"]

        notice_html = ""
        if notice:
            kind = "error" if any(token in str(notice).lower() for token in ("fail", "error", "could not")) else "info"
            notice_html = ui.banner(str(notice), kind=kind)
        header = pn.pane.HTML(
            ui.page_header(
                "API Endpoints",
                "Owner-only. Manage endpoint templates and instances with safe status. No secret values are shown.",
            )
            + notice_html
        )
        tpl_btn = pn.widgets.Button(
            name="Templates",
            button_type=ui.BUTTON_PRIMARY if self._ds_view == "templates" else ui.BUTTON_SECONDARY,
            width=120,
        )
        inst_btn = pn.widgets.Button(
            name="Instances",
            button_type=ui.BUTTON_PRIMARY if self._ds_view != "templates" else ui.BUTTON_SECONDARY,
            width=120,
        )

        def _show_templates(_event):
            self._ds_view = "templates"
            self._ds_close_instance_modal()
            self._render()

        def _show_instances(_event):
            self._ds_view = "instances"
            self._ds_close_instance_modal()
            self._render()

        tpl_btn.on_click(_show_templates)
        inst_btn.on_click(_show_instances)
        if self._ds_view == "templates":
            body = self._render_template_views(templates, notice)
        else:
            body = self._render_instance_views(instances, templates)
        return pn.Column(
            header,
            pn.Row(inst_btn, tpl_btn, sizing_mode="stretch_width"),
            body,
            sizing_mode="stretch_width",
            styles={"padding": "1rem", "max-width": "1200px"},
        )

    def _render_instance_views(
        self, items: list[dict[str, Any]], templates: list[dict[str, Any]]
    ) -> pn.Column:
        """Minimal Instances view: a template picker, Add, and one row per instance."""
        # Searchable dropdown: every available template is offered, including
        # disabled ones (a disabled template only blocks instance resolution).
        tpl_options: dict[str, str] = {}
        for tpl in templates:
            tid = str(tpl.get("config_id") or "")
            if tid:
                tpl_options[f"{tpl.get('name') or tid} ({tid})"] = tid
        template_select = pn.widgets.AutocompleteInput(
            name="Template search",
            options=tpl_options or {"(no templates available)": ""},
            value=next(iter(tpl_options.values()), ""),
            placeholder="Search templates...",
            min_characters=0,
            search_strategy="includes",
            case_sensitive=False,
            restrict=True,
            width=340,
        )
        add_btn = pn.widgets.Button(name="Add instance", button_type=ui.BUTTON_PRIMARY, width=130)

        def _add_instance(_event: Any) -> None:
            raw = str(template_select.value or "").strip()
            # Accept either the underlying id or the displayed label.
            tid = tpl_options.get(raw, raw)
            if not tid:
                self._ds_notice = "Select a template first."
                self._render()
                return
            self._ds_open_instance_modal(tid)

        add_btn.on_click(_add_instance)

        ref_counts = datasets.count_instance_references(
            self._state, [str(ds.get("config_id") or "") for ds in items]
        )
        rows: list[Any] = []
        for ds in items:
            cid = str(ds.get("config_id") or "")
            rows.append(self._render_instance_row(ds, templates, ref_counts.get(cid, 0)))
        if not items:
            rows.append(
                pn.pane.HTML(
                    ui.empty_state("No configured instances."),
                    sizing_mode="stretch_width",
                    margin=0,
                )
            )

        return pn.Card(
            pn.pane.HTML(
                ui.muted_text(
                    "Templates define reusable endpoint contracts; instances supply credential/site bindings and are the "
                    "runnable units. Update frequency is controlled by Dataset Demand (Datasets), not here."
                )
            ),
            pn.Row(
                template_select,
                add_btn,
                sizing_mode="stretch_width",
                styles={"align-items": "end", "gap": ui.SPACE_MD},
            ),
            self._render_instance_list_header(),
            *rows,
            title="Configured instances",
            collapsible=False,
            collapsed=False,
            sizing_mode="stretch_width",
        )

    def _render_instance_list_header(self) -> pn.Row:
        """Header for the tabular Configured instances list (mirrors Datasets rows)."""
        return pn.Row(
            pn.pane.HTML("<strong>Name</strong>", width=220, margin=0),
            pn.pane.HTML("<strong>Template</strong>", width=190, margin=0),
            pn.pane.HTML("<strong>Connection</strong>", width=110, margin=0),
            pn.pane.HTML("<strong>Last attempted</strong>", width=220, margin=0),
            pn.pane.HTML("<strong>Missing bindings</strong>", width=280, margin=0),
            pn.pane.HTML("<strong>Refs</strong>", width=70, margin=0),
            sizing_mode="stretch_width",
            styles=ui.table_header_styles(),
            margin=0,
        )

    def _render_instance_row(
        self, ds: dict[str, Any], templates: list[dict[str, Any]], refs: int = 0
    ) -> pn.Row:
        """One column-aligned instance row; only the name opens the instance modal."""
        cid = str(ds.get("config_id") or "")
        name = str(ds.get("name") or cid)
        status = ds.get("status") if isinstance(ds.get("status"), dict) else {}
        last_attempt = str(status.get("last_test_at") or "never")
        last_ok = status.get("last_test_ok")
        check = ui.connection_status_label(last_ok)
        pill = ui.status_pill(ui.connection_status_kind(last_ok), text=check.title())
        tpl_rec = next(
            (t for t in templates if str(t.get("config_id")) == str(ds.get("template_id"))),
            None,
        )
        tpl_label = str((tpl_rec or {}).get("name") or ds.get("template_id") or "standalone")
        bound = ds.get("instance_bindings") if isinstance(ds.get("instance_bindings"), dict) else {}
        missing = [
            f for f in self._ds_required_credential_fields(tpl_rec)
            if not str(bound.get(f) or "").strip()
        ]

        missing_text = (
            "Missing required credential bindings: " + ", ".join(missing)
            if missing
            else "All required credential bindings present"
        )

        name_button = pn.widgets.Button(
            label=name, button_type=ui.BUTTON_QUIET, align="start", width=220, margin=0
        )
        name_button.on_click(lambda _event, record=ds: self._ds_open_instance_row(record))

        return pn.Row(
            name_button,
            pn.pane.HTML(ui.muted_text(f"template: {tpl_label}"), width=190, margin=0),
            pn.pane.HTML(
                f"<div>{pill}<div class='td-muted' style='margin-top:0.2rem;color:{ui.COLOR_MUTED};font-size:{ui.FONT_SIZE_SM};'>connection: {html.escape(check)}</div></div>",
                width=110,
                margin=0,
            ),
            pn.pane.HTML(ui.muted_text(f"last attempted: {last_attempt}"), width=220, margin=0),
            pn.pane.HTML(ui.muted_text(missing_text), width=280, margin=0),
            pn.pane.HTML(ui.muted_text(str(int(refs))), width=70, margin=0),
            sizing_mode="stretch_width",
            styles=ui.table_row_styles(),
            margin=0,
        )

    def _render_template_views(self, templates: list[dict[str, Any]], notice: str) -> pn.Column:
        """Templates are reusable definitions: no runtime status, no secret inputs."""
        search = pn.widgets.TextInput(name="Search templates", placeholder="name / id / api", width=220)
        tag_filter = pn.widgets.TextInput(name="Tag filter (key=value)", width=200)

        def _matches(tpl: dict[str, Any]) -> bool:
            endpoint = tpl.get("endpoint_config") if isinstance(tpl.get("endpoint_config"), dict) else {}
            meta = tpl.get("metadata") if isinstance(tpl.get("metadata"), dict) else {}
            source = meta.get("source") if isinstance(meta.get("source"), dict) else {}
            text = " ".join(
                str(tpl.get(k) or "") for k in ("config_id", "name")
            ) + " " + str(source.get("api_name") or endpoint.get("api_name") or "")
            term = (search.value or "").strip().lower()
            if term and term not in text.lower():
                return False
            wanted = _tags_from_text(tag_filter.value or "")
            tags = source.get("tags") if isinstance(source.get("tags"), dict) else {}
            return all(str(tags.get(k, "")) == str(v) for k, v in wanted.items())

        rows = []
        for tpl in templates:
            if not _matches(tpl):
                continue
            tid = str(tpl.get("config_id") or "")
            endpoint = tpl.get("endpoint_config") if isinstance(tpl.get("endpoint_config"), dict) else {}
            meta = tpl.get("metadata") if isinstance(tpl.get("metadata"), dict) else {}
            source = meta.get("source") if isinstance(meta.get("source"), dict) else {}
            tags = source.get("tags") if isinstance(source.get("tags"), dict) else {}
            caps = endpoint.get("capabilities") if isinstance(endpoint.get("capabilities"), list) else []
            required = self._ds_required_credential_fields(tpl)
            info = pn.pane.HTML(
                f"<div style='font-weight:600'>{html.escape(str(tpl.get('name') or tid))}</div>"
                f"<div class='td-muted'>id={html.escape(tid)} · enabled={bool(tpl.get('enabled'))} · v={tpl.get('version')} · "
                f"api={html.escape(str(source.get('api_name') or endpoint.get('api_name') or '(unset)'))} · "
                f"protocol={html.escape(str(endpoint.get('protocol') or '(unset)'))} · capabilities={len(caps)}</div>"
                f"<div class='td-muted'>tags: {html.escape(', '.join(f'{k}={v}' for k, v in tags.items()) or '(none)')}</div>"
                f"<div class='td-muted'>credential fields (names only): {html.escape(', '.join(required) or '(none)')}</div>"
            )
            btn_row = pn.Row(sizing_mode="stretch_width")
            for label, action in (
                ("Load/Edit", lambda e, c=tid: self._ds_template_load(c)),
                ("Clone", lambda e, t=tpl: self._ds_template_clone(t)),
                ("Validate", lambda e, c=tid: self._ds_validate(c)),
                ("Enable/Disable", lambda e, c=tid: self._ds_toggle_enabled(c)),
                ("Delete", lambda e, c=tid: self._ds_delete(c)),
            ):
                b = pn.widgets.Button(name=label, width=115)
                b.on_click(action)
                btn_row.append(b)
            rows.append(pn.Column(info, btn_row, pn.layout.Divider(), sizing_mode="stretch_width"))

        selected = None
        for tpl in templates:
            if str(tpl.get("config_id")) == str(self._ds_template_selected_id):
                selected = tpl
                break
        if selected is None and self._ds_template_loaded_raw is not None:
            selected = self._ds_template_loaded_raw
        form = self._ds_form_from_record(selected or self._ds_default_body())

        config_id = pn.widgets.TextInput(name="Template ID", value=str(form["config_id"]), width=220)
        name = pn.widgets.TextInput(name="Name", value=str(form["name"]), width=260)
        enabled = pn.widgets.Checkbox(name="Enabled (available to instances)", value=bool(form["enabled"]))
        version = pn.widgets.IntInput(name="Version (for update)", value=int(form["version"]), start=1, width=140)
        api_name = pn.widgets.TextInput(name="API name", value=str(form["api_name"]), width=220)
        owner = pn.widgets.TextInput(name="Owner", value=str(form["owner"]), width=180)
        protocol = pn.widgets.TextInput(name="Protocol (http/soap/etc)", value=str(form["protocol"]), width=160)
        description = pn.widgets.TextAreaInput(name="Description", value=str(form["description"]), height=60, sizing_mode="stretch_width")
        tags_text = pn.widgets.TextAreaInput(name="Tags (one per line, key=value)", value=str(form["tags_text"]), height=90, sizing_mode="stretch_width")
        connector_json = pn.widgets.TextAreaInput(name="Connector JSON", value=str(form["connector_json"]), height=140, sizing_mode="stretch_width")
        auth_json = pn.widgets.TextAreaInput(
            name="Auth definition JSON (type only; no secret refs or values)",
            value=_json_dumps(self._ds_template_auth_definition(self._ds_parse_json("Auth JSON", form["auth_json"], {}))),
            height=100,
            sizing_mode="stretch_width",
        )
        request_json = pn.widgets.TextAreaInput(name="Request JSON", value=str(form["request_json"]), height=100, sizing_mode="stretch_width")
        response_json = pn.widgets.TextAreaInput(name="Response JSON", value=str(form["response_json"]), height=90, sizing_mode="stretch_width")
        provenance_json = pn.widgets.TextAreaInput(name="Provenance JSON", value=str(form["provenance_json"]), height=100, sizing_mode="stretch_width")
        capabilities_json = pn.widgets.TextAreaInput(name="Capabilities JSON", value=str(form["capabilities_json"]), height=170, sizing_mode="stretch_width")
        credential_schema_json = pn.widgets.TextAreaInput(
            name="Credential schema JSON (required field names/metadata; no secret values)",
            value=str(form["credential_schema_json"]),
            height=110,
            sizing_mode="stretch_width",
        )
        transform_json = pn.widgets.TextAreaInput(name="Transform JSON (type/mappings/input/identity/target/options)", value=str(form["transform_json"]), height=180, sizing_mode="stretch_width")
        metadata_json = pn.widgets.TextAreaInput(name="Metadata JSON (advanced; unknown keys preserved)", value=str(form["metadata_json"]), height=120, sizing_mode="stretch_width")

        def _collect_body():
            base = self._ds_template_loaded_raw or self._ds_default_body()
            body = self._ds_merge_structured(
                base,
                config_id=config_id.value, name=name.value, enabled=enabled.value, api_name=api_name.value,
                owner=owner.value, description=description.value, tags_text=tags_text.value, protocol=protocol.value,
                connector_json=connector_json.value, auth_json=auth_json.value, request_json=request_json.value,
                response_json=response_json.value, provenance_json=provenance_json.value,
                capabilities_json=capabilities_json.value, credential_schema_json=credential_schema_json.value,
                transform_json=transform_json.value, metadata_json=metadata_json.value, version=version.value,
            )
            body["kind"] = "template"
            body["template_id"] = None
            body["instance_bindings"] = {}
            body["instance_overrides"] = {}
            body["endpoint_config"]["auth"] = self._ds_template_auth_definition(body["endpoint_config"].get("auth"))
            body.pop("runnable", None)
            body.pop("status", None)
            return body

        save_new = pn.widgets.Button(name="Create template", button_type="primary", width=140)
        save_upd = pn.widgets.Button(name="Update template", width=140)
        load_btn = pn.widgets.Button(name="Load by ID", width=110)
        validate_btn = pn.widgets.Button(name="Validate definition", width=150)
        load_btn.on_click(lambda e: self._ds_template_load(config_id.value.strip()) if config_id.value.strip() else None)
        save_new.on_click(lambda e: self._ds_template_save(False, _collect_body))
        save_upd.on_click(lambda e: self._ds_template_save(True, _collect_body))
        validate_btn.on_click(lambda e: self._ds_template_validate_definition(_collect_body))

        return pn.Column(
            pn.Card(
                pn.Row(search, tag_filter, sizing_mode="stretch_width"),
                *(rows or [pn.pane.HTML("<p class='td-muted'>No endpoint templates.</p>")]),
                title="Templates (reusable definitions, no runtime status)",
                sizing_mode="stretch_width",
            ),
            pn.Card(
                pn.Row(config_id, name, enabled, version, sizing_mode="stretch_width"),
                pn.Row(api_name, owner, protocol, sizing_mode="stretch_width"),
                description,
                tags_text,
                pn.pane.HTML("<p class='td-muted' style='margin:0.25rem 0;'>Templates declare connector/transform contracts and credential field names only. Runtime secret refs belong on instances. Unknown keys are preserved on edit.</p>"),
                connector_json,
                auth_json,
                pn.Row(request_json, response_json, sizing_mode="stretch_width"),
                provenance_json,
                capabilities_json,
                credential_schema_json,
                transform_json,
                metadata_json,
                pn.Row(load_btn, save_new, save_upd, validate_btn, sizing_mode="stretch_width"),
                title="Create / edit template (definition only; no secrets)",
                sizing_mode="stretch_width",
            ),
            sizing_mode="stretch_width",
        )

    def _ds_parse_json(self, label: str, raw: str, default: Any) -> Any:
        raw = (raw or "").strip()
        if not raw:
            return deepcopy(default)
        try:
            return json.loads(raw)
        except Exception as exc:
            raise ValueError(f"{label} must be valid JSON: {exc}") from exc

    def _ds_required_credential_fields(self, tpl: dict[str, Any] | None) -> list[str]:
        endpoint = (tpl or {}).get("endpoint_config")
        schema = endpoint.get("credential_schema") if isinstance(endpoint, dict) else {}
        if not isinstance(schema, dict):
            return []
        fields = schema.get("required_fields")
        if isinstance(fields, list):
            return [str(f) for f in fields if str(f).strip()]
        declared = schema.get("fields")
        if isinstance(declared, dict):
            return [str(k) for k, v in declared.items() if isinstance(v, dict) and v.get("required", True)]
        return []

    def _ds_instance_form_fields(self, tpl: dict[str, Any] | None) -> list[dict[str, Any]]:
        """Return the template-declared instance form fields (ticket 025 schema).

        Legacy templates without ``metadata.instance_form`` get a safe derived
        form (identity fields + credential bindings) so they remain usable in
        the Instances section.
        """
        meta = (tpl or {}).get("metadata")
        form = meta.get("instance_form") if isinstance(meta, dict) else None
        fields = form.get("fields") if isinstance(form, dict) else None
        if isinstance(fields, list):
            return [f for f in fields if isinstance(f, dict)]
        derived: list[dict[str, Any]] = [
            {"key": "config_id", "label": "Instance ID", "type": "text", "required": True,
             "target": {"kind": "source", "path": "config_id"}},
            {"key": "name", "label": "Instance name", "type": "text", "required": True,
             "target": {"kind": "source", "path": "name"}},
            {"key": "enabled", "label": "Enabled", "type": "boolean", "required": False,
             "target": {"kind": "source", "path": "enabled"}},
            {"key": "tags", "label": "Tags", "type": "tags", "required": False,
             "target": {"kind": "source", "path": "tags"}},
        ]
        for field_name in self._ds_required_credential_fields(tpl):
            derived.append(
                {"key": field_name, "label": field_name, "type": "secret_ref", "required": True,
                 "target": {"kind": "binding", "path": field_name}}
            )
        return derived

    @staticmethod
    def _ds_get_path(obj: Any, dotted: str, default: Any = None) -> Any:
        cur = obj
        for part in str(dotted or "").split("."):
            if not isinstance(cur, dict) or part not in cur:
                return default
            cur = cur[part]
        return cur

    @staticmethod
    def _ds_set_path(obj: dict[str, Any], dotted: str, value: Any) -> None:
        parts = [p for p in str(dotted or "").split(".") if p]
        if not parts:
            return
        cur = obj
        for part in parts[:-1]:
            nxt = cur.get(part)
            if not isinstance(nxt, dict):
                nxt = {}
                cur[part] = nxt
            cur = nxt
        cur[parts[-1]] = value

    def _ds_close_instance_modal(self) -> None:
        if self._ds_add_modal is not None:
            try:
                self._ds_add_modal.open = False
            except Exception:
                pass
        self._ds_add_modal = None
        self._ds_add_widgets = {}
        self._ds_add_template_id = None
        self._ds_add_instance_id = None

    def _ds_open_instance_row(self, record: dict[str, Any]) -> None:
        """Open the modal for a configured instance, standalone rows included."""
        self._ds_open_instance_modal(str(record.get("template_id") or ""), existing=record)

    def _ds_open_instance_modal(
        self, template_id: str, existing: dict[str, Any] | None = None
    ) -> None:
        if not self._is_owner() or self.admin_client is None:
            self._ds_notice = "Not authorized."
            self._render()
            return
        if not template_id and not existing:
            self._ds_notice = "Select a template first."
            self._render()
            return

        tpl: dict[str, Any] | None = None
        if template_id:
            try:
                candidate = self.admin_client.get_datasource(template_id)
            except Exception:
                candidate = None
            if isinstance(candidate, dict) and str(candidate.get("kind") or "instance") == "template":
                tpl = candidate
            elif existing is None:
                self._ds_notice = f"{template_id} is not a template."
                self._render()
                return

        if tpl is None:
            # Legacy/standalone instances stay editable now that the advanced
            # editor is gone: derive a form from the instance's own config.
            record = existing or {}
            endpoint = (
                record.get("endpoint_config")
                if isinstance(record.get("endpoint_config"), dict) else {}
            )
            tpl = {
                "config_id": "",
                "name": str(record.get("name") or "standalone"),
                "endpoint_config": endpoint,
                "metadata": {},
            }

        self._ds_add_template_id = template_id or None
        self._ds_add_instance_id = str((existing or {}).get("config_id") or "") or None
        self._ds_add_modal = self._ds_build_instance_modal(tpl, existing or {})
        self._ds_add_modal.open = True
        self._render()

    def _ds_collect_instance_modal_body(
        self, tpl: dict[str, Any], existing: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, str]]:
        """Build an instance body plus pending secret values from modal widgets.

        Secret values are returned separately so they are only ever sent as
        write-only credential payloads; they never enter the stored config.
        """
        if isinstance(existing, dict) and existing.get("config_id"):
            body = deepcopy(existing)
        else:
            body = self._ds_instance_starter(tpl)
        bindings = deepcopy(body.get("instance_bindings")) if isinstance(body.get("instance_bindings"), dict) else {}
        overrides = deepcopy(body.get("instance_overrides")) if isinstance(body.get("instance_overrides"), dict) else {}
        meta = deepcopy(body.get("metadata")) if isinstance(body.get("metadata"), dict) else {}
        source = deepcopy(meta.get("source")) if isinstance(meta.get("source"), dict) else {}
        pending: dict[str, str] = {}

        for key, info in self._ds_add_widgets.items():
            widget = info["widget"]
            field = info["field"]
            target = field.get("target") if isinstance(field.get("target"), dict) else {}
            tkind = str(target.get("kind") or "source")
            tpath = str(target.get("path") or key)
            value = widget.value

            if tkind == "binding":
                secret = str(value or "").strip()
                if secret:
                    pending[tpath] = secret
                # Blank means keep the existing binding ref; never store values.
                continue
            if tpath in ("config_id", "enabled") and tkind == "source":
                # Generated on save / always enabled; not user-controlled.
                continue
            if tkind == "override":
                self._ds_set_path(overrides, tpath, value)
                continue
            if tpath == "name":
                body[tpath] = str(value or "").strip()
            elif tpath == "tags":
                source["tags"] = _tags_from_text(str(value or ""))
            elif tpath in ("api_name", "owner", "description"):
                text = str(value or "").strip()
                if text:
                    source[tpath] = text
                else:
                    source.pop(tpath, None)
            else:
                self._ds_set_path(body, tpath, value)

        meta["source"] = source
        body["metadata"] = meta
        body["instance_bindings"] = bindings
        body["instance_overrides"] = overrides
        body["kind"] = "instance"
        body["enabled"] = True
        # A standalone/migrated instance has no template; keep a null ref rather
        # than writing an empty string into the saved config.
        body["template_id"] = str(tpl["config_id"]) if tpl.get("config_id") else None
        body.pop("runnable", None)
        body.pop("status", None)
        return body, pending

    def _ds_instance_modal_missing(
        self, body: dict[str, Any], pending: dict[str, str], is_edit: bool
    ) -> list[str]:
        """Client-side required check. Returns redacted labels only (no values)."""
        missing: list[str] = []
        bindings = body.get("instance_bindings") if isinstance(body.get("instance_bindings"), dict) else {}
        for key, info in self._ds_add_widgets.items():
            field = info["field"]
            if not field.get("required", True):
                continue
            target = field.get("target") if isinstance(field.get("target"), dict) else {}
            tkind = str(target.get("kind") or "source")
            tpath = str(target.get("path") or key)
            label = str(field.get("label") or key)
            if tpath in ("config_id", "enabled") and tkind == "source":
                continue
            if tkind == "binding":
                value = pending.get(tpath, "")
                if not value and is_edit:
                    value = bindings.get(tpath, "")
                if not str(value or "").strip():
                    missing.append(label)
                continue
            if tkind == "override":
                value = self._ds_get_path(body.get("instance_overrides") or {}, tpath, "")
            elif tpath == "name":
                value = body.get("name", "")
            elif tpath == "tags":
                value = self._ds_get_path(body.get("metadata") or {}, "source.tags", {})
            else:
                value = self._ds_get_path(body, tpath, "")
            if isinstance(value, bool):
                continue
            if isinstance(value, dict):
                if not value:
                    missing.append(label)
            elif value is None or not str(value).strip():
                missing.append(label)
        return missing

    @staticmethod
    def _ds_is_secret_field(label: str, key: str) -> bool:
        text = f"{label} {key}".lower()
        markers = ("password", "passwd", "token", "secret", "key", "credential", "authorization")
        return any(marker in text for marker in markers)

    @staticmethod
    def _ds_generated_instance_id(name: str) -> str:
        slug = re.sub(r"[^a-z0-9]+", "-", str(name or "").strip().lower()).strip("-")
        return f"{slug or 'instance'}-{secrets.token_hex(3)}"

    @staticmethod
    def _ds_credential_id_for_field(config_id: str, field: str) -> str:
        clean = re.sub(r"[^a-z0-9]+", "-", str(field or "").strip().lower()).strip("-")
        return f"cred-{config_id}-{clean or 'credential'}"

    @staticmethod
    def _ds_existing_credential_id(ref: str) -> str:
        parts = str(ref or "").split(":", 2)
        if len(parts) == 3 and parts[0] == "cred" and parts[1]:
            return parts[1]
        return ""

    def _ds_instance_records(self) -> list[dict[str, Any]]:
        if self.admin_client is None:
            return []
        rows = self.admin_client.list_datasources(kind="instance")
        return [r for r in rows if isinstance(r, dict)]

    def _ds_apply_instance_credentials(
        self,
        tpl: dict[str, Any],
        body: dict[str, Any],
        pending: dict[str, str],
        existing_bindings: dict[str, Any],
    ) -> list[str]:
        """Create/rotate write-only credentials; return created ids for cleanup."""
        created: list[str] = []
        if not pending:
            return created
        endpoint = tpl.get("endpoint_config") if isinstance(tpl.get("endpoint_config"), dict) else {}
        schema = endpoint.get("credential_schema") if isinstance(endpoint.get("credential_schema"), dict) else {}
        kind = str(schema.get("type") or "generic") or "generic"
        config_id = str(body.get("config_id") or "")
        name = str(body.get("name") or config_id)
        bindings = body.get("instance_bindings") if isinstance(body.get("instance_bindings"), dict) else {}
        body["instance_bindings"] = bindings

        for field, value in pending.items():
            old_ref = str(existing_bindings.get(field) or "")
            legacy_id = self._ds_existing_credential_id(old_ref)
            cred_id = legacy_id or self._ds_credential_id_for_field(config_id, field)
            cred_body = {
                "credential_id": cred_id,
                "name": f"{name} ({field})",
                "kind": kind,
                "provider": "manual",
                "scope": None,
                "payload": {field: value},
            }
            try:
                if legacy_id:
                    self.admin_client.rotate_credential(cred_id, cred_body)
                else:
                    self.admin_client.create_credential(cred_body)
                    created.append(cred_id)
            except Exception:
                # Admin errors may mention payloads; surface a redacted message.
                raise ValueError(f"Could not save credential field {field}; value not shown.") from None
            bindings[field] = f"cred:{cred_id}:{field}"
        return created

    def _ds_cleanup_created_credentials(self, credential_ids: list[str]) -> None:
        if self.admin_client is None:
            return
        for cred_id in credential_ids:
            try:
                self.admin_client.delete_credential(cred_id)
            except Exception:
                pass

    @staticmethod
    def _ds_redacted_test_error(result: Any) -> str:
        """Return a short, secret-safe test failure summary."""
        if not isinstance(result, dict):
            return "connection test failed"
        checks = result.get("checks")
        if isinstance(checks, list):
            for check in checks:
                if not isinstance(check, dict) or check.get("ok", True):
                    continue
                name = str(check.get("name") or "check")
                detail = check.get("detail")
                if isinstance(detail, dict):
                    status = detail.get("status_code")
                    if status is not None:
                        return f"{name} failed (HTTP {status})"
                    err = detail.get("error")
                    if isinstance(err, str) and err:
                        # Keep only a coarse category; never echo raw payloads/URLs.
                        lower = err.lower()
                        if "timeout" in lower:
                            return f"{name} timed out"
                        if "unauthorized" in lower or "forbidden" in lower or "401" in lower or "403" in lower:
                            return f"{name} authentication failed"
                        if "name or service not known" in lower or "nodename nor servname" in lower or "dns" in lower:
                            return f"{name} DNS lookup failed"
                        if "connection" in lower:
                            return f"{name} could not connect"
                return f"{name} failed"
        err = result.get("error")
        if isinstance(err, str) and err:
            lower = err.lower()
            if "missing required" in lower or "credential" in lower or "secret" in lower:
                return "missing or invalid credentials/configuration"
            if "timeout" in lower:
                return "connection timed out"
            if "connect" in lower:
                return "could not connect"
        return "connection test failed"

    @staticmethod
    def _ds_instance_modal_unchanged_for_test(body: dict[str, Any], stored: dict[str, Any]) -> bool:
        """True when edit-modal test can safely use stored config/credentials.

        Compares only fields the modal can change. Missing legacy defaults
        (kind/template_id/bindings/overrides) are normalized so unchanged
        edits of older records still use the stored test endpoint.
        """
        if not isinstance(stored, dict) or not stored:
            return False
        b = deepcopy(body)
        s = deepcopy(stored)

        def _emptyish(v: Any) -> bool:
            if v is None or v == "" or v == {} or v == []:
                return True
            if isinstance(v, dict):
                return all(_emptyish(x) for x in v.values())
            if isinstance(v, list):
                return all(_emptyish(x) for x in v)
            return False

        # Normalize legacy/missing fields the modal always sets.
        if not s.get("kind"):
            s["kind"] = b.get("kind") or "instance"
        if not s.get("template_id"):
            s["template_id"] = b.get("template_id")
        if not isinstance(s.get("instance_bindings"), dict):
            s["instance_bindings"] = {}
        if not isinstance(s.get("instance_overrides"), dict):
            s["instance_overrides"] = {}
        if not isinstance(b.get("instance_bindings"), dict):
            b["instance_bindings"] = {}
        if not isinstance(b.get("instance_overrides"), dict):
            b["instance_overrides"] = {}

        # Modal may materialize empty default override trees for fields not
        # present in legacy records; treat those as unchanged.
        if _emptyish(s.get("instance_overrides")) and _emptyish(b.get("instance_overrides")):
            s["instance_overrides"] = {}
            b["instance_overrides"] = {}

        # The modal forces enabled=True; don't treat that normalization as a
        # user change when deciding whether a stored-credential test is safe.
        s["enabled"] = True
        b["enabled"] = True

        keys = (
            "config_id",
            "name",
            "kind",
            "template_id",
            "endpoint_config",
            "transform_config",
            "metadata",
            "instance_bindings",
            "instance_overrides",
        )
        return all(b.get(k) == s.get(k) for k in keys)

    def _ds_build_instance_modal(
        self, tpl: dict[str, Any], existing: dict[str, Any]
    ) -> pn.Modal:
        """Build the Instances-section form from template-declared fields."""
        tid = str(tpl.get("config_id") or "")
        is_edit = bool(self._ds_add_instance_id)
        widgets: dict[str, Any] = {}
        rows: list[Any] = []
        status = pn.pane.HTML("", sizing_mode="stretch_width")

        for field in self._ds_instance_form_fields(tpl):
            key = str(field.get("key") or "")
            label = str(field.get("label") or key)
            required = bool(field.get("required", True))
            ftype = str(field.get("type") or "text")
            target = field.get("target") if isinstance(field.get("target"), dict) else {}
            tkind = str(target.get("kind") or "source")
            tpath = str(target.get("path") or key)
            shown = f"{label}{' *' if required else ''}"

            if tkind == "source" and tpath in ("config_id", "enabled"):
                continue

            help_text = str(field.get("help") or "").strip()
            if tkind == "binding":
                # Direct secret value input; stored refs/values are never shown.
                binding_help = "Leave blank to keep the current stored value." if is_edit else "Required. Value is stored once; only a reference is saved."
                if help_text:
                    binding_help = f"{help_text} {binding_help}"
                if self._ds_is_secret_field(label, key):
                    widget = pn.widgets.PasswordInput(name=shown, placeholder="Leave blank to keep current value" if is_edit else "", width=300)
                else:
                    widget = pn.widgets.TextInput(name=shown, placeholder="Leave blank to keep current value" if is_edit else "", width=300)
                widgets[key] = {"widget": widget, "field": field}
                rows.append(
                    pn.Column(
                        pn.pane.HTML(ui.field_label(label, required=required, help_text=binding_help), margin=0),
                        widget,
                        sizing_mode="stretch_width",
                        margin=(0, 0, 8, 0),
                    )
                )
                continue

            if tkind == "override":
                value = self._ds_get_path(existing.get("instance_overrides") or {}, tpath, "")
                if isinstance(value, bool):
                    widget = pn.widgets.Checkbox(name=shown, value=value)
                else:
                    widget = pn.widgets.TextInput(
                        name=shown, value="" if value is None else str(value), width=320
                    )
                widgets[key] = {"widget": widget, "field": field}
                rows.append(
                    pn.Column(
                        pn.pane.HTML(ui.field_label(label, required=required, help_text=help_text or "Optional override for this instance."), margin=0),
                        widget,
                        sizing_mode="stretch_width",
                        margin=(0, 0, 8, 0),
                    )
                )
                continue

            meta = existing.get("metadata") if isinstance(existing.get("metadata"), dict) else {}
            source = meta.get("source") if isinstance(meta.get("source"), dict) else {}
            if tpath == "name":
                value = existing.get("name", "")
                widget = pn.widgets.TextInput(
                    name=shown, value="" if value is None else str(value), width=320
                )
                help_text = help_text or "A unique name for this instance."
            elif tpath in ("api_name", "owner", "description"):
                value = source.get(tpath, "")
                widget = pn.widgets.TextInput(
                    name=shown, value="" if value is None else str(value), width=320
                )
                help_text = help_text or ("Optional." if not required else "")
            elif tpath == "tags":
                tags = source.get("tags") if isinstance(source.get("tags"), dict) else {}
                widget = pn.widgets.TextAreaInput(
                    name=shown, value=_tags_to_text(tags), height=80, sizing_mode="stretch_width"
                )
                help_text = help_text or "Optional. One key=value per line."
            elif ftype == "boolean":
                widget = pn.widgets.Checkbox(name=shown, value=bool(self._ds_get_path(existing, tpath, False)))
            else:
                widget = pn.widgets.TextInput(
                    name=shown, value=str(self._ds_get_path(existing, tpath, "") or ""), width=320
                )
            widgets[key] = {"widget": widget, "field": field}
            rows.append(
                pn.Column(
                    pn.pane.HTML(ui.field_label(label, required=required, help_text=help_text), margin=0),
                    widget,
                    sizing_mode="stretch_width",
                    margin=(0, 0, 8, 0),
                )
            )

        self._ds_add_widgets = widgets

        save_btn = pn.widgets.Button(
            name="Save instance" if is_edit else "Create instance",
            button_type="primary",
            width=130,
        )
        test_btn = pn.widgets.Button(
            name="Test connection",
            button_type="default",
            width=140,
        )
        cancel_btn = pn.widgets.Button(name="Cancel", width=90)

        def _on_cancel(_event: Any) -> None:
            self._ds_close_instance_modal()
            self._render()

        def _on_test(_event: Any) -> None:
            with self._pending_button(test_btn, busy_label="Testing...") as already:
                if already:
                    return
                try:
                    body, pending = self._ds_collect_instance_modal_body(tpl, existing)
                    name = str(body.get("name") or "").strip()
                    if not name:
                        raise ValueError("Missing required fields: Instance name")
                    records = self._ds_instance_records()
                    current_id = str(self._ds_add_instance_id or "")
                    used_names = {
                        str(r.get("name") or "").strip().casefold()
                        for r in records
                        if str(r.get("config_id") or "") != current_id
                    }
                    if name.casefold() in used_names:
                        raise ValueError("Instance name must be unique.")

                    if is_edit:
                        body["config_id"] = current_id
                    else:
                        # Unsaved test requires a config id for validation; use a
                        # deterministic placeholder that is never persisted.
                        body["config_id"] = current_id or self._ds_generated_instance_id(name)

                    old_bindings = (
                        existing.get("instance_bindings")
                        if isinstance(existing.get("instance_bindings"), dict)
                        else {}
                    )

                    # Never persist secrets for a connection test.
                    # - Existing instance, no entered secrets, and no modal changes:
                    #   test stored config so status may be recorded by admin API.
                    # - New instances / entered secret values / non-secret edits:
                    #   test unsaved config. Secret values are passed only as one-time
                    #   overrides and never written to the credential store.
                    stored = (
                        self.admin_client.get_datasource(current_id)
                        if is_edit and current_id and self.admin_client is not None
                        else {}
                    )
                    if is_edit and not pending and self._ds_instance_modal_unchanged_for_test(body, stored):
                        res = self.admin_client.test_connection(current_id)
                    else:
                        overrides: dict[str, str] = {}
                        bindings = (
                            body.get("instance_bindings")
                            if isinstance(body.get("instance_bindings"), dict)
                            else {}
                        )
                        body["instance_bindings"] = bindings
                        if is_edit and not pending:
                            # Edit with non-secret changes: keep stored credential refs.
                            for k, v in old_bindings.items():
                                if not str(bindings.get(k) or "").strip():
                                    bindings[k] = v

                        missing = self._ds_instance_modal_missing(body, pending, is_edit)
                        if missing:
                            raise ValueError("Missing required fields: " + ", ".join(missing))

                        for field, value in pending.items():
                            ref = f"cred:__test__:{field}"
                            bindings[field] = ref
                            overrides[ref] = value
                        res = self.admin_client.test_connection_unsaved(config=body, secrets=overrides)

                    ok = bool(res.get("ok")) if isinstance(res, dict) else False
                    target = str(body.get("name") or body.get("config_id") or "instance")
                    if ok:
                        status.object = ui.banner(f"Connection test succeeded for {target}.", kind="info")
                    else:
                        summary = self._ds_redacted_test_error(res)
                        status.object = ui.banner(f"Connection test failed for {target}: {summary}", kind="error")
                except ValueError as exc:
                    status.object = ui.banner(str(exc), kind="error")
                except Exception:
                    status.object = ui.banner("Connection test failed; details were redacted.", kind="error")

        def _on_save(_event: Any) -> None:
            with self._pending_button(save_btn, busy_label="Saving...") as already:
                if already:
                    return
                created: list[str] = []
                try:
                    body, pending = self._ds_collect_instance_modal_body(tpl, existing)
                    name = str(body.get("name") or "").strip()
                    if not name:
                        raise ValueError("Missing required fields: Instance name")
                    records = self._ds_instance_records()
                    used_ids = {str(r.get("config_id")) for r in records if r.get("config_id")}
                    current_id = str(self._ds_add_instance_id or "")
                    used_names = {
                        str(r.get("name") or "").strip().casefold()
                        for r in records
                        if str(r.get("config_id") or "") != current_id
                    }
                    if name.casefold() in used_names:
                        raise ValueError("Instance name must be unique.")
                    if is_edit:
                        body["config_id"] = current_id
                    else:
                        generated = ""
                        for _ in range(20):
                            candidate = self._ds_generated_instance_id(name)
                            if candidate not in used_ids:
                                generated = candidate
                                break
                        if not generated:
                            raise ValueError("Could not generate a unique instance id.")
                        body["config_id"] = generated

                    missing = self._ds_instance_modal_missing(body, pending, is_edit)
                    if missing:
                        raise ValueError("Missing required fields: " + ", ".join(missing))

                    old_bindings = existing.get("instance_bindings") if isinstance(existing.get("instance_bindings"), dict) else {}
                    created = self._ds_apply_instance_credentials(tpl, body, pending, old_bindings)
                    if is_edit:
                        self.admin_client.update_datasource(body["config_id"], body)
                        self._audit("dashboard.datasource.update", config_id=body["config_id"])
                        verb = "Updated"
                    else:
                        self.admin_client.create_datasource(body)
                        self._audit("dashboard.datasource.create", config_id=body["config_id"])
                        verb = "Created"
                    self._ds_notice = f"{verb} instance '{body.get('name') or body['config_id']}' ({body['config_id']})."
                    self._ds_selected_id = body["config_id"]
                    self._ds_loaded_raw = body
                    self._ds_close_instance_modal()
                    self._render()
                except ValueError as exc:
                    # Our own validation messages contain labels only, never values.
                    self._ds_cleanup_created_credentials(created)
                    status.object = ui.banner(str(exc), kind="error")
                except Exception:
                    # Admin errors may echo payloads; surface a redacted message.
                    self._ds_cleanup_created_credentials(created)
                    status.object = ui.banner("Could not save instance; no values were stored.", kind="error")

        save_btn.on_click(_on_save)
        test_btn.on_click(_on_test)
        cancel_btn.on_click(_on_cancel)

        title = (
            f"Edit instance {self._ds_add_instance_id}"
            if is_edit
            else f"Add instance from {tpl.get('name') or tid or 'standalone'}"
        )
        return pn.Modal(
            pn.pane.HTML(f"<h3>{html.escape(title)}</h3>"),
            pn.pane.HTML(
                "<p class='td-muted'>Required fields are marked with *; optional fields are unmarked. "
                "Credential values are write-only: values are written once through the admin API and only "
                "reference strings are stored in the instance. "
                "Leave a credential field blank while editing to keep its existing stored binding. "
                "Use Test connection to check the current values before saving. "
                "Refresh cadence is controlled by Dataset Demand, not here.</p>"
            ),
            status,
            *rows,
            pn.Row(cancel_btn, test_btn, save_btn, sizing_mode="stretch_width"),
            width=620,
            show_close_button=True,
            background_close=True,
        )

    def _ds_template_auth_definition(self, auth: Any) -> dict[str, Any]:
        """Strip runtime secret refs from a template's auth definition."""
        clean = deepcopy(auth) if isinstance(auth, dict) else {}
        for key in ("username", "password", "token", "credential"):
            clean.pop(key, None)
        if isinstance(clean.get("args"), dict):
            clean["args"] = {}
        return clean

    def _ds_inherited_summary(self, tpl: dict[str, Any]) -> Any:
        endpoint = tpl.get("endpoint_config") if isinstance(tpl.get("endpoint_config"), dict) else {}
        transform = tpl.get("transform_config") if isinstance(tpl.get("transform_config"), dict) else {}
        caps = endpoint.get("capabilities") if isinstance(endpoint.get("capabilities"), list) else []
        required = self._ds_required_credential_fields(tpl)
        return pn.pane.HTML(
            "<p class='td-muted'>Inherited from template "
            + html.escape(str(tpl.get("config_id") or ""))
            + ": api="
            + html.escape(str(endpoint.get("api_name") or "(unset)"))
            + " protocol="
            + html.escape(str(endpoint.get("protocol") or "(unset)"))
            + " capabilities="
            + str(len(caps))
            + " transform="
            + html.escape(str(transform.get("type") or "(unset)"))
            + " required credentials="
            + html.escape(", ".join(required) or "(none)")
            + ". Template JSON is read-only here; use the Templates view to edit it.</p>"
        )

    def _ds_instance_starter(self, tpl: dict[str, Any]) -> dict[str, Any]:
        """Build a blank instance that references a template without copying its definition."""
        return {
            "config_id": "",
            "name": "",
            "enabled": True,
            "version": 1,
            "kind": "instance",
            "template_id": str(tpl.get("config_id") or ""),
            "endpoint_config": {},
            "transform_config": {},
            "metadata": {"source": {"tags": {}}},
            "instance_bindings": {},
            "instance_overrides": {},
        }

    def _ds_default_body(self) -> dict[str, Any]:
        return {
            "config_id": "",
            "name": "",
            "enabled": True,
            "endpoint_config": {"connector": {}, "auth": {}, "request": {}, "response": {}, "provenance": {}, "capabilities": [], "credential_schema": {}},
            "transform_config": {"type": "", "mappings": []},
            "metadata": {"source": {"api_name": "", "owner": "", "description": "", "tags": {}, "metadata": {}}},
            "version": 1,
        }

    def _ds_merge_structured(self, base: dict[str, Any], *, config_id: str, name: str, enabled: bool, api_name: str, owner: str, description: str, tags_text: str, protocol: str, connector_json: str, auth_json: str, request_json: str, response_json: str, provenance_json: str, capabilities_json: str, credential_schema_json: str, transform_json: str, metadata_json: str, version: int) -> dict[str, Any]:
        body = deepcopy(base) if isinstance(base, dict) else self._ds_default_body()
        body["config_id"] = config_id.strip()
        body["name"] = name.strip()
        body["enabled"] = bool(enabled)
        body["version"] = int(version) if version else 1

        endpoint = body.get("endpoint_config") if isinstance(body.get("endpoint_config"), dict) else {}
        endpoint = deepcopy(endpoint)
        endpoint["connector"] = self._ds_parse_json("Connector JSON", connector_json, endpoint.get("connector", {}))
        endpoint["auth"] = self._ds_parse_json("Auth JSON", auth_json, endpoint.get("auth", {}))
        endpoint["request"] = self._ds_parse_json("Request JSON", request_json, endpoint.get("request", {}))
        endpoint["response"] = self._ds_parse_json("Response JSON", response_json, endpoint.get("response", {}))
        endpoint["provenance"] = self._ds_parse_json("Provenance JSON", provenance_json, endpoint.get("provenance", {}))
        endpoint["capabilities"] = self._ds_parse_json("Capabilities JSON", capabilities_json, endpoint.get("capabilities", []))
        endpoint["credential_schema"] = self._ds_parse_json("Credential schema JSON", credential_schema_json, endpoint.get("credential_schema", {}))
        if protocol.strip():
            endpoint["protocol"] = protocol.strip()
        elif "protocol" in endpoint and not endpoint.get("protocol"):
            endpoint.pop("protocol", None)
        if api_name.strip():
            endpoint["api_name"] = api_name.strip()
        body["endpoint_config"] = endpoint

        body["transform_config"] = self._ds_parse_json("Transform JSON", transform_json, body.get("transform_config", {}))

        metadata = self._ds_parse_json("Metadata JSON", metadata_json, body.get("metadata", {}))
        if not isinstance(metadata, dict):
            raise ValueError("Metadata JSON must be an object")
        source_meta = metadata.get("source") if isinstance(metadata.get("source"), dict) else {}
        source_meta = deepcopy(source_meta)
        source_meta["tags"] = _tags_from_text(tags_text)
        if api_name.strip():
            source_meta["api_name"] = api_name.strip()
        if owner.strip():
            source_meta["owner"] = owner.strip()
        elif "owner" in source_meta and not owner.strip():
            source_meta.pop("owner", None)
        if description.strip():
            source_meta["description"] = description.strip()
        elif "description" in source_meta and not description.strip():
            source_meta.pop("description", None)
        metadata["source"] = source_meta
        body["metadata"] = metadata
        return body

    def _ds_form_from_record(self, rec: dict[str, Any]) -> dict[str, Any]:
        rec = deepcopy(rec or {})
        endpoint = rec.get("endpoint_config") if isinstance(rec.get("endpoint_config"), dict) else {}
        transform = rec.get("transform_config") if isinstance(rec.get("transform_config"), dict) else {}
        metadata = rec.get("metadata") if isinstance(rec.get("metadata"), dict) else {}
        source_meta = metadata.get("source") if isinstance(metadata.get("source"), dict) else {}
        tags = source_meta.get("tags") if isinstance(source_meta.get("tags"), dict) else {}
        return {
            "config_id": rec.get("config_id", ""),
            "name": rec.get("name", ""),
            "enabled": bool(rec.get("enabled", True)),
            "api_name": source_meta.get("api_name") or endpoint.get("api_name") or "",
            "owner": source_meta.get("owner") or "",
            "description": source_meta.get("description") or "",
            "tags_text": _tags_to_text(tags),
            "protocol": endpoint.get("protocol") or "",
            "connector_json": _json_dumps(endpoint.get("connector", {})),
            "auth_json": _json_dumps(endpoint.get("auth", {})),
            "request_json": _json_dumps(endpoint.get("request", {})),
            "response_json": _json_dumps(endpoint.get("response", {})),
            "provenance_json": _json_dumps(endpoint.get("provenance", {})),
            "capabilities_json": _json_dumps(endpoint.get("capabilities", [])),
            "credential_schema_json": _json_dumps(endpoint.get("credential_schema", {})),
            "transform_json": _json_dumps(transform),
            "metadata_json": _json_dumps(metadata),
            "version": int(rec.get("version") or 1),
        }

    def _ds_body(self, config_id, name, enabled, endpoint, transform, metadata, version) -> dict[str, Any]:
        # Back-compat shim for older call sites/tests.
        base = self._ds_loaded_raw or self._ds_default_body()
        return self._ds_merge_structured(
            base,
            config_id=config_id, name=name, enabled=enabled, api_name="", owner="", description="", tags_text="",
            protocol="", connector_json=endpoint if isinstance(endpoint, str) else _json_dumps(endpoint),
            auth_json="{}", request_json="{}", response_json="{}", provenance_json="{}", capabilities_json="[]",
            credential_schema_json="{}", transform_json=transform if isinstance(transform, str) else _json_dumps(transform),
            metadata_json=metadata if isinstance(metadata, str) else _json_dumps(metadata), version=version,
        )

    def _ds_save(self, update: bool, config_id_or_body, name=None, enabled=None, endpoint=None, transform=None, metadata=None, version=None) -> None:
        if not self._is_owner() or self.admin_client is None:
            self._ds_notice = "Not authorized."; self._render(); return
        try:
            if isinstance(config_id_or_body, dict):
                body = config_id_or_body
            else:
                body = self._ds_body(config_id_or_body, name, enabled, endpoint, transform, metadata, version)
            if not body.get("config_id") or not body.get("name"):
                raise ValueError("config_id and name are required")
            if update:
                self.admin_client.update_datasource(body["config_id"], body)
                self._audit("dashboard.datasource.update", config_id=body["config_id"])
                self._ds_notice = f"Updated {body['config_id']}"
            else:
                self.admin_client.create_datasource(body)
                self._audit("dashboard.datasource.create", config_id=body["config_id"])
                self._ds_notice = f"Created {body['config_id']}"
            self._ds_selected_id = body["config_id"]
            self._ds_loaded_raw = body
        except Exception as exc:
            self._ds_notice = f"Save failed: {exc}"
        self._render()

    def _ds_load(self, config_id: str) -> None:
        if not self._is_owner() or self.admin_client is None: return
        try:
            rec = self.admin_client.get_datasource(config_id)
            self._ds_loaded_raw = rec
            self._ds_selected_id = config_id
            self._ds_notice = f"Loaded {config_id}"
        except Exception as exc:
            self._ds_notice = f"Load failed: {exc}"
        self._render()

    def _ds_template_load(self, config_id: str) -> None:
        if not self._is_owner() or self.admin_client is None:
            return
        try:
            rec = self.admin_client.get_datasource(config_id)
            if str(rec.get("kind") or "instance") != "template":
                raise ValueError(f"{config_id} is not a template")
            self._ds_template_loaded_raw = rec
            self._ds_template_selected_id = config_id
            self._ds_notice = f"Loaded template {config_id}"
        except Exception as exc:
            self._ds_notice = f"Template load failed: {exc}"
        self._render()

    def _ds_template_clone(self, tpl: dict[str, Any]) -> None:
        if not self._is_owner():
            return
        clone = deepcopy(tpl)
        clone["config_id"] = ""
        clone["name"] = f"{tpl.get('name') or tpl.get('config_id')} copy"
        clone["kind"] = "template"
        clone["template_id"] = None
        clone.pop("status", None)
        clone.pop("runnable", None)
        self._ds_template_loaded_raw = clone
        self._ds_template_selected_id = None
        self._ds_notice = "Cloned template definition into the editor (save with a new ID)."
        self._render()

    def _ds_template_save(self, update: bool, body_or_builder) -> None:
        if not self._is_owner() or self.admin_client is None:
            self._ds_notice = "Not authorized."
            self._render()
            return
        try:
            body = body_or_builder() if callable(body_or_builder) else body_or_builder
            if not body.get("config_id") or not body.get("name"):
                raise ValueError("template ID and name are required")
            body["kind"] = "template"
            body["template_id"] = None
            body["instance_bindings"] = {}
            body["instance_overrides"] = {}
            body["endpoint_config"]["auth"] = self._ds_template_auth_definition(body["endpoint_config"].get("auth"))
            if update:
                self.admin_client.update_datasource(body["config_id"], body)
                self._audit("dashboard.datasource.template.update", config_id=body["config_id"])
                self._ds_notice = f"Updated template {body['config_id']}"
            else:
                self.admin_client.create_datasource(body)
                self._audit("dashboard.datasource.template.create", config_id=body["config_id"])
                self._ds_notice = f"Created template {body['config_id']}"
            self._ds_template_selected_id = body["config_id"]
            self._ds_template_loaded_raw = body
        except Exception as exc:
            self._ds_notice = f"Template save failed: {exc}"
        self._render()

    def _ds_template_validate_definition(self, body_or_builder) -> None:
        if not self._is_owner() or self.admin_client is None:
            return
        try:
            body = body_or_builder() if callable(body_or_builder) else body_or_builder
            schema = (body.get("endpoint_config") or {}).get("credential_schema")
            if not isinstance(schema, dict) or not self._ds_required_credential_fields({"endpoint_config": body.get("endpoint_config")}):
                raise ValueError("credential_schema with required_fields metadata is required")
            auth = (body.get("endpoint_config") or {}).get("auth") or {}
            if any(k in auth for k in ("username", "password", "token", "credential")):
                raise ValueError("templates must not contain runtime secret refs; declare credential_schema fields instead")
            self._ds_notice = f"Template definition looks valid for {body.get('config_id')} (server validation occurs on save)."
            self._audit("dashboard.datasource.template.validate", config_id=str(body.get("config_id") or ""))
        except Exception as exc:
            self._ds_notice = f"Template validation failed: {exc}"
        self._render()

    def _ds_toggle_enabled(self, config_id: str) -> None:
        if not self._is_owner() or self.admin_client is None: return
        try:
            rec = self.admin_client.get_datasource(config_id)
            rec["enabled"] = not bool(rec.get("enabled", True))
            self.admin_client.update_datasource(config_id, rec)
            self._audit("dashboard.datasource.toggle", config_id=config_id, enabled=rec["enabled"])
            self._ds_notice = f"{'Enabled' if rec['enabled'] else 'Disabled'} {config_id}"
        except Exception as exc:
            self._ds_notice = f"Enable/disable failed: {exc}"
        self._render()

    def _ds_validate(self, config_id: str) -> None:
        if not self._is_owner() or self.admin_client is None: return
        try:
            res = self.admin_client.validate_datasource(config_id)
            self._ds_notice = f"Validate {config_id}: ok={res.get('ok', True)} {res}"
        except Exception as exc:
            self._ds_notice = f"Validate failed: {exc}"
        self._audit("dashboard.datasource.validate", config_id=config_id)
        self._render()

    def _ds_validate_unsaved(self, body_or_builder) -> None:
        if not self._is_owner() or self.admin_client is None: return
        try:
            body = body_or_builder() if callable(body_or_builder) else body_or_builder
            if not str(body.get("config_id", "")).strip():
                raise ValueError("config_id is required")
            if not str(body.get("name", "")).strip():
                raise ValueError("name is required")
            if not isinstance(body.get("endpoint_config"), dict):
                raise ValueError("endpoint_config must be an object")
            if not isinstance(body.get("transform_config"), dict):
                raise ValueError("transform_config must be an object")
            if not isinstance(body.get("metadata"), dict):
                raise ValueError("metadata must be an object")
            self._ds_notice = f"Unsaved config looks structurally valid for {body.get('config_id')} (server-side validation occurs on save/test)."
        except Exception as exc:
            self._ds_notice = f"Validate failed: {exc}"
        self._render()

    def _ds_test(self, config_id: str) -> None:
        if not self._is_owner() or self.admin_client is None: return
        try:
            res = self.admin_client.test_connection(config_id)
            self._ds_notice = f"Test {config_id}: ok={res.get('ok')} {res}"
        except Exception as exc:
            self._ds_notice = f"Test failed: {exc}"
        self._audit("dashboard.datasource.test", config_id=config_id)
        self._render()

    def _ds_test_unsaved(self, config_id, name, enabled, endpoint, transform, metadata, version, secrets_raw) -> None:
        # Back-compat signature.
        if not self._is_owner() or self.admin_client is None: return
        try:
            body = self._ds_body(config_id, name, enabled, endpoint, transform, metadata, version)
            secrets = self._ds_parse_json("Test secrets", secrets_raw, {})
            res = self.admin_client.test_connection_unsaved(config=body, secrets=secrets)
            self._ds_notice = f"Unsaved test {body['config_id']}: ok={res.get('ok')} {res}"
        except Exception as exc:
            self._ds_notice = f"Unsaved test failed: {exc}"
        self._audit("dashboard.datasource.test_unsaved", config_id=(config_id or "").strip())
        self._render()

    def _ds_test_unsaved_body(self, body_or_builder, secrets_raw: str) -> None:
        if not self._is_owner() or self.admin_client is None: return
        try:
            body = body_or_builder() if callable(body_or_builder) else body_or_builder
            secrets = self._ds_parse_json("Test secrets", secrets_raw, {})
            if not isinstance(secrets, dict):
                raise ValueError("Test secrets JSON must be an object")
            res = self.admin_client.test_connection_unsaved(config=body, secrets=secrets)
            self._ds_notice = f"Unsaved test {body.get('config_id')}: ok={res.get('ok')} {res}"
        except Exception as exc:
            self._ds_notice = f"Unsaved test failed: {exc}"
        self._audit("dashboard.datasource.test_unsaved", config_id=str(body.get('config_id','')).strip())
        self._render()

    def _ds_status(self, config_id: str) -> None:
        if not self._is_owner() or self.admin_client is None: return
        try:
            st = self.admin_client.datasource_status(config_id)
            runs = self.admin_client.datasource_runs(config_id, limit=5)
            run_summary = [
                {
                    "status": r.get("status"),
                    "trigger_source": r.get("trigger_source") or r.get("trigger"),
                    "started_at": r.get("started_at"),
                    "finished_at": r.get("finished_at"),
                    "rows_fetched": r.get("rows_fetched"),
                    "records_loaded": r.get("records_loaded"),
                    "error_summary": str(r.get("error") or "")[:300],
                }
                for r in runs[:3]
            ]
            # New admin API shape is a flat `status` object; older fakes/tests may
            # still return nested `state`/`config` payloads.
            state = st.get("status") if isinstance(st.get("status"), dict) else st.get("state") or {}
            if not isinstance(state, dict):
                state = {}
            cfg = st.get("config") if isinstance(st.get("config"), dict) else {}
            enabled = st.get("enabled", cfg.get("enabled"))
            self._ds_notice = (
                f"Status {config_id}: kind={st.get('kind') or 'instance'} runnable={st.get('runnable', True)} "
                f"enabled={enabled} "
                f"last_test_ok={state.get('last_test_ok')} last_test_at={state.get('last_test_at')} "
                f"last_test_summary={str(state.get('last_test_summary') or '')[:300]} "
                f"last_run={state.get('last_run_at')} "
                f"last_error={str(state.get('last_error') or '')[:300]} "
                f"runs={run_summary}"
            )
        except Exception as exc:
            self._ds_notice = f"Status failed: {exc}"
        self._render()

    def _ds_delete(self, config_id: str) -> None:
        if not self._is_owner() or self.admin_client is None: return
        try:
            self.admin_client.delete_datasource(config_id)
            self._audit("dashboard.datasource.delete", config_id=config_id)
            self._ds_notice = f"Deleted {config_id}"
        except Exception as exc:
            self._ds_notice = f"Delete failed: {exc}"
        self._render()

    def _ds_save_credential(self, cred_id: str, name: str, kind: str, payload_raw: str) -> None:
        if self._credential_action_pending:
            return
        if not self._is_owner() or self.admin_client is None: return
        self._credential_action_pending = True
        try:
            payload = self._ds_parse_json("Credential payload", payload_raw, {})
            body = {"credential_id": cred_id.strip(), "name": name.strip() or cred_id.strip(), "kind": kind.strip() or "generic", "provider": "manual", "scope": None, "payload": payload}
            # create or rotate via PUT by id
            try:
                self.admin_client.create_credential(body)
            except Exception:
                self.admin_client.rotate_credential(body["credential_id"], body)
            self._audit("dashboard.credential.upsert", credential_id=body["credential_id"], kind=body["kind"])
            self._ds_notice = f"Saved credential {body['credential_id']} (value not shown)."
        except ValueError as exc:
            self._ds_notice = f"Credential save failed: {exc}"
        except Exception:
            # Admin errors may echo the credential payload; redact the summary.
            self._ds_notice = "Credential save failed; details were redacted."
        finally:
            self._credential_action_pending = False
        self._render()

    # -- users (owner-only) -------------------------------------------------

    def _render_users_page(self) -> pn.Column:
        if not self._is_owner() or self.auth_store is None:
            return pn.Column(pn.pane.HTML(ui.banner("Not authorized.", kind="error")))
        notice = getattr(self, "_user_notice", "")
        try:
            users = self.auth_store.list_users()
        except Exception as exc:
            return pn.Column(pn.pane.HTML(ui.banner(f"Failed to load users: {exc}", kind="error")))

        rows = []
        for u in users:
            uid = int(u["user_id"])
            is_self = uid == self.session.user_id
            role_sel = pn.widgets.Select(
                name="Role", options=["owner", "editor"], value=u["role"], width=120
            )
            active_toggle = pn.widgets.Toggle(
                name="Active" if u["is_active"] else "Disabled",
                value=bool(u["is_active"]),
                width=90,
            )
            pw = pn.widgets.PasswordInput(
                name="New password", placeholder="min 12 chars", width=180
            )
            save_btn = pn.widgets.Button(name="Save role/active", button_type=ui.BUTTON_PRIMARY, width=130)
            reset_btn = pn.widgets.Button(name="Reset password", button_type=ui.BUTTON_SECONDARY, width=130)

            def _save(_event, user_id=uid, role_sel=role_sel, active_toggle=active_toggle, btn=save_btn):
                with self._pending_button(btn, busy_label="Saving...") as already:
                    if already:
                        return
                    self._admin_update_user(
                        user_id, role=role_sel.value, active=bool(active_toggle.value)
                    )

            def _reset(_event, user_id=uid, pw=pw, btn=reset_btn):
                with self._pending_button(btn, busy_label="Resetting...") as already:
                    if already:
                        return
                    self._admin_reset_password(user_id, pw.value)
                    pw.value = ""

            save_btn.on_click(_save)
            reset_btn.on_click(_reset)
            rows.append(
                pn.Column(
                    pn.pane.HTML(
                        f"<div style='font-weight:600'>{html.escape(str(u['email']))}</div>"
                        f"<div class='td-muted'>id={uid}{' (you)' if is_self else ''} · "
                        f"role={html.escape(str(u['role']))} · active={bool(u['is_active'])} · "
                        f"last login: {html.escape(str(u.get('last_login_at') or 'never'))}</div>"
                    ),
                    pn.Row(role_sel, active_toggle, save_btn, sizing_mode="stretch_width"),
                    pn.Row(pw, reset_btn, sizing_mode="stretch_width"),
                    pn.layout.Divider(),
                    sizing_mode="stretch_width",
                )
            )

        email = pn.widgets.TextInput(name="Email", placeholder="user@example.com", width=280)
        role = pn.widgets.Select(
            name="Role", options=["editor", "owner"], value="editor", width=140
        )
        password = pn.widgets.PasswordInput(
            name="Initial password", placeholder="min 12 chars", width=220
        )
        create = pn.widgets.Button(name="Create user", button_type=ui.BUTTON_PRIMARY, width=140)

        def _create(_event):
            with self._pending_button(create, busy_label="Creating...") as already:
                if already:
                    return
                self._admin_create_user(email.value, password.value, role.value)
                email.value = ""
                password.value = ""
                role.value = "editor"

        create.on_click(_create)
        kind = "error" if any(t in str(notice).lower() for t in ("fail", "error", "not authorized")) else "info"
        notice_html = ui.banner(notice, kind=kind) if notice else ""
        return pn.Column(
            pn.pane.HTML(
                ui.page_header("Users", "Owner-only. Admin-created accounts (no self-serve registration).")
                + notice_html
            ),
            pn.Card(
                pn.Row(email, role, password, create, sizing_mode="stretch_width"),
                title="Create user",
                sizing_mode="stretch_width",
            ),
            pn.Card(
                *(rows if rows else [pn.pane.HTML(ui.empty_state("No users."))]),
                title="Accounts",
                sizing_mode="stretch_width",
            ),
            sizing_mode="stretch_width",
            styles={"padding": "1rem", "max-width": "1100px"},
        )

    def _admin_create_user(self, email: str, password: str, role: str) -> None:
        if self._user_action_pending:
            return
        if not self._is_owner() or self.auth_store is None:
            self._user_notice = "Not authorized."
            self._render()
            return
        email = (email or "").strip()
        if not email:
            self._user_notice = "Email is required."
            self._render()
            return
        if not password or len(password) < 12:
            self._user_notice = "Initial password is required (minimum 12 characters)."
            self._render()
            return
        self._user_action_pending = True
        try:
            user = self.auth_store.create_user(
                email=email, password=password, role=role, created_by=f"user:{self.session.user_id}"
            )
            self._audit(
                "dashboard.user.create",
                target_user_id=user.get("user_id"),
                target_email=user.get("email"),
                role=role,
            )
            self._user_notice = f"Created user {user.get('email')} ({role})."
        except ValueError as exc:
            self._user_notice = f"Create failed: {exc}"
        except Exception:
            self._user_notice = "Create failed; details were redacted."
        finally:
            self._user_action_pending = False
        self._render()

    def _admin_update_user(self, user_id: int, *, role: str, active: bool) -> None:
        if self._user_action_pending:
            return
        if not self._is_owner() or self.auth_store is None:
            self._user_notice = "Not authorized."
            self._render()
            return
        self._user_action_pending = True
        try:
            self.auth_store.set_role(user_id, role)
            self.auth_store.set_active(user_id, active)
            self._audit("dashboard.user.update", target_user_id=user_id, role=role, active=active)
            self._user_notice = f"Updated user {user_id}."
        except ValueError as exc:
            self._user_notice = f"Update failed: {exc}"
        except Exception:
            self._user_notice = "Update failed; details were redacted."
        finally:
            self._user_action_pending = False
        self._render()

    def _admin_reset_password(self, user_id: int, password: str) -> None:
        if self._user_action_pending:
            return
        if not self._is_owner() or self.auth_store is None:
            self._user_notice = "Not authorized."
            self._render()
            return
        if not password or len(password) < 12:
            self._user_notice = "Password reset failed: new password is required (minimum 12 characters)."
            self._render()
            return
        self._user_action_pending = True
        try:
            self.auth_store.reset_password(user_id, password)
            self._audit("dashboard.user.reset_password", target_user_id=user_id)
            self._user_notice = f"Password reset for user {user_id}."
        except ValueError as exc:
            self._user_notice = f"Password reset failed: {exc}"
        except Exception:
            self._user_notice = "Password reset failed; details were redacted."
        finally:
            self._user_action_pending = False
        self._render()

    def _audit(self, action: str, **fields: Any) -> None:
        # No passwords/secrets.
        safe = {k: v for k, v in fields.items() if "password" not in str(k).lower()}
        logging.getLogger(__name__).info(
            "audit action=%s actor_user_id=%s %s", action, self.session.user_id, safe
        )

    def _render_header(self) -> pn.Row:
        label = html.escape(getattr(self.session, "email", self.session.label))
        scene = (
            scenes.find_scene(self._state, self._selected_scene_id)
            if self._selected_scene_id is not None
            else None
        )
        if self._selected_page == PAGE_DATASETS:
            summary = (
                f"<strong>Datasets</strong> "
                f'<span class="td-muted" style="{MUTED_STYLE}">· define data subsets</span>'
            )
        elif scene is None:
            summary = f'<span class="td-muted" style="{MUTED_STYLE}">No scene selected</span>'
        else:
            count = len(scene["figures"])
            legend_count = len(scene.get("legends", []))
            summary = (
                f"<strong>{html.escape(scene['name'])}</strong> "
                f'<span class="td-muted" style="{MUTED_STYLE}">· {count} '
                f"figure{'s' if count != 1 else ''}"
            )
            if legend_count:
                summary += f" · {legend_count} legend{'s' if legend_count != 1 else ''}"
            summary += "</span>"

        page_options = PAGE_OPTIONS_OWNER if self._is_owner() else PAGE_OPTIONS
        page_value = (
            self._selected_page if self._selected_page in page_options.values() else PAGE_DASHBOARDS
        )
        self.page_selector = pn.widgets.Select(
            options=page_options,
            value=page_value,
            width=160,
            margin=0,
            sizing_mode="fixed",
        )
        self.page_selector.param.watch(self._on_page_change, "value")

        left = pn.Row(
            self.page_selector,
            sizing_mode="fixed",
            width=220,
            margin=0,
            styles={"justify-self": "start", "align-items": "center"},
        )
        center = pn.pane.HTML(
            f'<div style="{HEADER_CENTER_STYLE}">{summary}</div>',
            sizing_mode="stretch_width",
            margin=0,
        )
        right = pn.pane.HTML(
            f'<div style="{HEADER_RIGHT_STYLE}">'
            f'<span class="td-muted" style="{MUTED_STYLE}">'
            f"Signed in as {label}</span>"
            '<form method="post" action="logout" style="margin:0">'
            f'<input type="hidden" name="csrf_token" value="{html.escape(pn.state.cookies.get("transducer_dashboard_csrf", ""))}">'
            '<button type="submit">Sign out</button></form>'
            "</div>",
            sizing_mode="stretch_width",
            margin=0,
        )
        header_bar = pn.Row(
            left,
            center,
            right,
            height=HEADER_HEIGHT,
            sizing_mode="stretch_width",
            margin=0,
            styles={
                "position": "fixed",
                "top": "0",
                "left": "0",
                "right": "0",
                "width": "100vw",
                "box-sizing": "border-box",
                "z-index": "5000",
                "display": "grid",
                "grid-template-columns": "1fr auto 1fr",
                "align-items": "center",
                "gap": "1rem",
                "background": "#fff",
                "border-bottom": "1px solid #d8dde6",
                "padding": "0.65rem 1rem",
            },
        )
        # Flow placeholder so content starts below fixed header.
        self.header = pn.Column(
            header_bar,
            pn.Spacer(height=HEADER_HEIGHT, sizing_mode="stretch_width", margin=0),
            sizing_mode="stretch_width",
            height=HEADER_HEIGHT,
            margin=0,
        )
        self.header_bar = header_bar
        self.header_left = left
        self.header_center = center
        self.header_right = right
        return self.header

    def _on_page_change(self, event: Any) -> None:
        page = event.new
        if page not in PAGES or page == self._selected_page:
            return
        self._selected_page = page
        self._cancel_pending_publish()
        self._ds_close_instance_modal()
        self._delete_confirm = False
        self._dataset_delete_confirm_id = None
        self._clear_notice()
        self._save_ui()
        self.refresh()

    # -- dataset actions ---------------------------------------------------

    @contextmanager
    def _pending_button(self, button: Any, *, busy_label: str | None = None):
        if button is None:
            yield False
            return
        if bool(getattr(button, "disabled", False)) and bool(getattr(button, "_td_pending", False)):
            yield True
            return
        prev_disabled = bool(getattr(button, "disabled", False))
        prev_name = getattr(button, "name", None)
        prev_label = getattr(button, "label", None)
        setattr(button, "_td_pending", True)
        try:
            button.disabled = True
            if busy_label:
                if hasattr(button, "name") and prev_name is not None:
                    button.name = busy_label
                if hasattr(button, "label") and prev_label is not None:
                    button.label = busy_label
            yield False
        finally:
            if hasattr(button, "name") and prev_name is not None:
                button.name = prev_name
            if hasattr(button, "label") and prev_label is not None:
                button.label = prev_label
            button.disabled = prev_disabled
            setattr(button, "_td_pending", False)

    def _set_dataset_form_error(self, message: str) -> None:
        error = self.dataset_create_error
        if error is not None:
            error.object = ui.banner(message, kind="error")
            error.visible = True
        self._show_notice(message)

    def _set_dataset_form_info(self, message: str) -> None:
        error = self.dataset_create_error
        if error is not None:
            error.object = ui.banner(message, kind="info")
            error.visible = True
        self._clear_notice()

    def _dataset_create_form_sync(self) -> dict[str, Any] | None:
        """Read the creation form, returning state-ready sync settings."""

        name = self.dataset_create_name
        window_days = self.dataset_create_window_days
        end_mode = self.dataset_create_end_mode
        end_date = self.dataset_create_end_date
        refresh = self.dataset_create_refresh_hours
        aggregation = self.dataset_create_aggregation
        frame_size = self.dataset_create_frame_size
        frame_unit = self.dataset_create_frame_unit
        if any(
            widget is None
            for widget in (
                name,
                window_days,
                end_mode,
                end_date,
                refresh,
                aggregation,
                frame_size,
                frame_unit,
            )
        ):
            # Form not rendered yet (e.g. a direct create_dataset() call).
            return default_dataset_sync()

        assert window_days is not None and refresh is not None
        assert end_mode is not None and end_date is not None
        assert aggregation is not None and frame_size is not None and frame_unit is not None

        try:
            days = int(window_days.value or 1)
            hours = int(refresh.value or 1)
            size = int(frame_size.value or 1)
            mode = _dataset_end_mode_value(end_mode.value)
            selected_date = _dataset_end_date_value(end_date.value)
        except (TypeError, ValueError):
            self._set_dataset_form_error(
                "Enter valid window length, refresh, frame size, and end date."
            )
            return None

        if days < 1 or hours < 1 or size < 1:
            self._set_dataset_form_error(
                "Window length, refresh, and frame size must be at least 1."
            )
            return None
        if mode == "fixed_date" and selected_date is None:
            self._set_dataset_form_error("End date is required for fixed-date mode.")
            return None
        if mode == "today":
            selected_date = None

        return {
            "enabled": True,
            "refresh_interval_hours": hours,
            "aggregation_method": str(aggregation.value or "mean"),
            "window_days": days,
            "window_end_mode": mode,
            "window_end_date": selected_date,
            "frame": {"size": size, "unit": str(frame_unit.value or "hour")},
        }

    def _on_add_dataset(self, event: Any = None) -> None:
        button = getattr(self, "dataset_create_button", None)
        with self._pending_button(button, busy_label="Creating...") as already:
            if already:
                return
            sync = self._dataset_create_form_sync()
            if sync is None:
                return
            name = (
                str(self.dataset_create_name.value or "").strip()
                if self.dataset_create_name
                else ""
            )
            self.create_dataset(name or None, sync)

    def create_dataset(
        self, name: str | None = None, sync: dict[str, Any] | None = None
    ) -> dict[str, Any] | None:
        if getattr(self, "_dataset_create_pending", False):
            return None
        self._dataset_create_pending = True
        try:
            label = self.session.label

            def operation(data: dict[str, Any]) -> dict[str, Any]:
                dataset = datasets.create_dataset(data, name, sync)
                scenes.set_ui(
                    data,
                    label,
                    selected_dataset_id=dataset["id"],
                    page=PAGE_DATASETS,
                )
                return dataset

            try:
                self._state, dataset = self.store.mutate(operation)
            except (datasets.DatasetError, scenes.SceneError, StateError) as exc:
                self._set_dataset_form_error(str(exc))
                return None

            self._selected_dataset_id = dataset["id"]
            self._selected_page = PAGE_DATASETS
            self._dataset_delete_confirm_id = None
            if self.dataset_create_error is not None:
                self.dataset_create_error.object = ""
                self.dataset_create_error.visible = False
            ok = self._sync_dataset_demands(dataset["id"])
            self.refresh()
            if ok:
                self._show_notice(
                    f"Dataset created: {dataset.get('name', dataset['id'])} ({dataset['id'][:8]}).",
                    "info",
                )
            return dataset
        finally:
            self._dataset_create_pending = False

    def _open_dataset(self, dataset_id: str) -> None:
        self.select_dataset(dataset_id)

    def select_dataset(self, dataset_id: str) -> None:
        label = self.session.label

        def operation(data: dict[str, Any]) -> None:
            if datasets.find_dataset(data, dataset_id) is None:
                raise datasets.DatasetNotFound("dataset not found")
            scenes.set_ui(data, label, selected_dataset_id=dataset_id, page=PAGE_DATASETS)

        try:
            self._state, _ = self.store.mutate(operation)
        except (datasets.DatasetError, scenes.SceneError, StateError) as exc:
            self._recover(str(exc))
            return

        self._selected_dataset_id = dataset_id
        self._selected_page = PAGE_DATASETS
        self._dataset_delete_confirm_id = None
        self._clear_notice()
        self.refresh()

    def _request_delete_dataset(self, dataset_id: str) -> None:
        self._dataset_delete_confirm_id = dataset_id
        self._clear_notice()
        self.refresh()

    def _cancel_delete_dataset(self) -> None:
        self._dataset_delete_confirm_id = None
        self.refresh()

    def _confirm_delete_dataset(self, dataset_id: str) -> None:
        if self._dataset_delete_pending:
            return
        label = self.session.label
        was_selected = self._selected_dataset_id == dataset_id
        deleted = datasets.find_dataset(self._state, dataset_id)
        deleted_name = str(deleted.get("name", dataset_id)) if isinstance(deleted, dict) else dataset_id

        def operation(data: dict[str, Any]) -> None:
            datasets.delete_dataset(data, dataset_id)
            selected = None if was_selected else self._selected_dataset_id
            if selected is not None and datasets.find_dataset(data, selected) is None:
                selected = None
            scenes.set_ui(data, label, selected_dataset_id=selected, page=PAGE_DATASETS)

        self._dataset_delete_pending = True
        try:
            try:
                self._state, _ = self.store.mutate(operation)
            except (datasets.DatasetError, scenes.SceneError, StateError) as exc:
                self._recover(str(exc))
                return

            # Best-effort: remove inferred demand rows for deleted dataset.
            if self.admin_client is not None:
                try:
                    self.admin_client.delete_dataset_demand(dataset_id)
                except Exception:
                    pass

            if was_selected:
                self._selected_dataset_id = None
            self._dataset_delete_confirm_id = None
            self.refresh()
            self._show_notice(
                f"Dataset deleted: {deleted_name} ({dataset_id[:8]}).", "info"
            )
        finally:
            self._dataset_delete_pending = False

    def _back_to_datasets(self, event: Any = None) -> None:
        label = self.session.label
        try:
            self._state, _ = self.store.mutate(
                lambda data: scenes.set_ui(
                    data, label, selected_dataset_id=None, page=PAGE_DATASETS
                )
            )
        except (scenes.SceneError, StateError) as exc:
            self._recover(str(exc))
            return
        self._selected_dataset_id = None
        self._dataset_delete_confirm_id = None
        self._clear_notice()
        self.refresh()

    def _render_dataset_create_section(self) -> pn.Column:
        defaults = default_dataset_sync()

        name = pn.widgets.TextInput(
            name="",
            value="",
            placeholder="Leave blank for a generated name",
            width=260,
            margin=0,
        )
        self.dataset_create_name = name
        window_days = pn.widgets.IntInput(
            name="",
            value=int(defaults["window_days"]),
            start=1,
            step=1,
            width=150,
            margin=0,
        )
        self.dataset_create_window_days = window_days
        end_mode = pn.widgets.Select(
            name="",
            options=DATASET_END_MODE_OPTIONS,
            value=_dataset_end_mode_label(defaults["window_end_mode"]),
            width=170,
            margin=0,
        )
        self.dataset_create_end_mode = end_mode
        end_date = pn.widgets.DatePicker(
            name="",
            value=None,
            disabled=True,
            width=160,
            margin=0,
        )
        self.dataset_create_end_date = end_date
        refresh_hours = pn.widgets.IntInput(
            name="",
            value=int(defaults["refresh_interval_hours"]),
            start=1,
            step=1,
            width=140,
            margin=0,
        )
        self.dataset_create_refresh_hours = refresh_hours
        aggregation = pn.widgets.Select(
            name="",
            options=list(DATASET_AGGREGATIONS),
            value=str(defaults["aggregation_method"]),
            width=160,
            margin=0,
        )
        self.dataset_create_aggregation = aggregation
        frame_size = pn.widgets.IntInput(
            name="",
            value=int(defaults["frame"]["size"]),
            start=1,
            step=1,
            width=120,
            margin=0,
        )
        self.dataset_create_frame_size = frame_size
        frame_unit = pn.widgets.Select(
            name="",
            options=list(AGGREGATION_WINDOWS),
            value=str(defaults["frame"]["unit"]),
            width=120,
            margin=0,
        )
        self.dataset_create_frame_unit = frame_unit
        error = pn.pane.HTML("", visible=False, sizing_mode="stretch_width", margin=0)
        self.dataset_create_error = error

        def on_end_mode(event: Any) -> None:
            if event.type != "changed" or event.name != "value":
                return
            fixed = _dataset_end_mode_value(event.new) == "fixed_date"
            end_date.disabled = not fixed
            if not fixed:
                end_date.value = None
            error.object = ""
            error.visible = False

        end_mode.param.watch(on_end_mode, "value", onlychanged=True)

        create_button = pn.widgets.Button(
            name="Create dataset",
            button_type=ui.BUTTON_PRIMARY,
            width=140,
            margin=0,
        )
        self.dataset_create_button = create_button
        create_button.on_click(self._on_add_dataset)

        return pn.Column(
            pn.pane.HTML(
                ui.section_title(
                    "Create dataset",
                    "Sync settings are saved with the dataset and applied to all its sources. End date is required only for a fixed date window.",
                ),
                sizing_mode="stretch_width",
            ),
            pn.Row(
                pn.Column(pn.pane.HTML(ui.field_label("Dataset name", required=False, help_text="Optional. Leave blank for a generated name."), margin=0), name, margin=0),
                pn.Column(pn.pane.HTML(ui.field_label("Window length (days)", required=True, help_text="Data coverage window (>= 1 day)."), margin=0), window_days, margin=0),
                pn.Column(pn.pane.HTML(ui.field_label("Window end", required=True, help_text="Choose a sliding or fixed end date."), margin=0), end_mode, margin=0),
                pn.Column(pn.pane.HTML(ui.field_label("End date", required=False, help_text="Required only when Window end is Fixed date."), margin=0), end_date, margin=0),
                sizing_mode="stretch_width",
                styles={"align-items": "end"},
                margin=0,
            ),
            pn.Row(
                pn.Column(pn.pane.HTML(ui.field_label("Refresh (hours)", required=True, help_text="1-hour increments."), margin=0), refresh_hours, margin=0),
                pn.Column(pn.pane.HTML(ui.field_label("Aggregation method", required=True), margin=0), aggregation, margin=0),
                pn.Column(pn.pane.HTML(ui.field_label("Frame size", required=True), margin=0), frame_size, margin=0),
                pn.Column(pn.pane.HTML(ui.field_label("Frame unit", required=True), margin=0), frame_unit, margin=0),
                sizing_mode="stretch_width",
                styles={"align-items": "end"},
                margin=(4, 0, 0, 0),
            ),
            error,
            create_button,
            sizing_mode="stretch_width",
            margin=(0, 0, 16, 0),
        )

    def _render_datasets_page(self) -> pn.Column:
        if self._selected_dataset_id is not None:
            dataset = datasets.find_dataset(self._state, self._selected_dataset_id)
            if dataset is not None:
                return self._render_dataset_detail_page(dataset)
            # stale selection; clear on next save/render cycle
            self._selected_dataset_id = None

        header = pn.Row(
            pn.Column(
                pn.pane.HTML(
                    ui.page_header("Datasets", "Named subsets of the main data block."),
                    margin=0,
                    sizing_mode="stretch_width",
                ),
                sizing_mode="stretch_width",
                margin=0,
            ),
            pn.widgets.Button(
                label="Add dataset",
                button_type=ui.BUTTON_PRIMARY,
                width=120,
                margin=0,
                on_click=self._on_add_dataset,
            ),
            sizing_mode="stretch_width",
            styles={"align-items": "flex-start", "justify-content": "space-between", "gap": ui.SPACE_MD},
            margin=(0, 0, 16, 0),
        )

        rows: list[Any] = [
            self._render_dataset_create_section(),
            self._render_dataset_list_header(),
        ]
        dataset_items = datasets.list_datasets(self._state)
        if not dataset_items:
            rows.append(
                pn.pane.HTML(
                    ui.empty_state("No datasets yet. Add a dataset to get started."),
                    sizing_mode="stretch_width",
                    margin=0,
                )
            )
        else:
            for dataset in dataset_items:
                rows.append(self._render_dataset_row(dataset))

        sections = [header, pn.Column(*rows, sizing_mode="stretch_width", margin=0)]
        return pn.Column(
            *sections,
            css_classes=["td-canvas"],
            sizing_mode="stretch_both",
            styles={
                "padding": "1rem 1.25rem",
                "background": "#fff",
                "min-height": "0",
                "overflow-y": "auto",
            },
        )

    def _dataset_source_options(self) -> tuple[dict[str, str], str | None]:
        if self.admin_client is None:
            return {}, "API source options unavailable; dataset config is still saved locally."
        try:
            rows = self.admin_client.list_datasources(kind="instance")
        except Exception:
            return {}, "API source options unavailable; dataset config is still saved locally."
        options: dict[str, str] = {}
        for row in rows:
            if not isinstance(row, dict):
                continue
            config_id = str(row.get("config_id") or "").strip()
            if not config_id:
                continue
            name = str(row.get("name") or config_id).strip() or config_id
            label = f"{name} ({config_id})"
            options[label] = config_id
        # stable by label
        return dict(sorted(options.items(), key=lambda item: item[0].lower())), None

    def _sync_dataset_demands(self, dataset_id: str) -> bool:
        # Best-effort control-plane sync: dataset config is source of truth.
        if self.admin_client is None:
            return True
        dataset = datasets.find_dataset(self._state, dataset_id)
        if dataset is None:
            return True
        body = {
            "dataset_id": str(dataset.get("id") or dataset_id),
            "name": str(dataset.get("name") or dataset_id),
            "sources": [str(v) for v in (dataset.get("sources") or []) if isinstance(v, str)],
            "sync": dataset.get("sync") or {},
        }
        try:
            self.admin_client.sync_dataset_demands(body)
        except Exception as exc:
            self._show_notice(f"Dataset saved, but demand sync failed: {exc}", "error")
            return False
        return True

    def _set_dataset_section_message(self, message: str, *, kind: str = "info") -> None:
        pane = getattr(self, "dataset_sync_message", None)
        if pane is not None:
            pane.object = ui.banner(message, kind=kind) if message else ""
            pane.visible = bool(message)

    def _save_dataset_sources(self, dataset_id: str, sources: list[str]) -> None:
        if dataset_id in self._dataset_sync_pending:
            return
        self._dataset_sync_pending.add(dataset_id)
        try:
            def operation(data: dict[str, Any]) -> None:
                datasets.update_sources(data, dataset_id, sources)

            try:
                self._state, _ = self.store.mutate(operation)
            except (datasets.DatasetError, scenes.SceneError, StateError) as exc:
                self._show_notice(str(exc), "error")
                self._set_dataset_section_message(str(exc), kind="error")
                return
            ok = self._sync_dataset_demands(dataset_id)
            self.refresh()
            if ok:
                text = f"Dataset sources saved ({len(sources)} selected)."
                self._show_notice(text, "info")
                self._set_dataset_section_message(text)
        finally:
            self._dataset_sync_pending.discard(dataset_id)

    def _save_dataset_sync(self, dataset_id: str, **changes: Any) -> None:
        if dataset_id in self._dataset_sync_pending:
            return
        self._dataset_sync_pending.add(dataset_id)
        try:
            def operation(data: dict[str, Any]) -> None:
                datasets.update_sync(data, dataset_id, changes)

            try:
                self._state, _ = self.store.mutate(operation)
            except (datasets.DatasetError, scenes.SceneError, StateError) as exc:
                self._show_notice(str(exc), "error")
                self._set_dataset_section_message(str(exc), kind="error")
                return
            ok = self._sync_dataset_demands(dataset_id)
            self.refresh()
            if ok:
                text = "Dataset sync settings saved."
                self._show_notice(text, "info")
                self._set_dataset_section_message(text)
        finally:
            self._dataset_sync_pending.discard(dataset_id)

    def _render_dataset_sources_section(self, dataset: dict[str, Any]) -> pn.Column:
        dataset_id = str(dataset.get("id"))
        selected = [str(v) for v in (dataset.get("sources") or []) if isinstance(v, str) and v.strip()]
        options, options_error = self._dataset_source_options()
        # Preserve unknown/legacy IDs so they remain visible/editable.
        for source_id in selected:
            if source_id not in options.values():
                options[f"{source_id} (unavailable)"] = source_id
        source_input = pn.widgets.MultiChoice(
            name="API endpoint instances",
            options=options,
            value=[v for v in selected if v in set(options.values())],
            placeholder="Select API endpoint instances...",
            sizing_mode="stretch_width",
            margin=(0, 0, 8, 0),
        )

        def on_sources(event: Any, did: str = dataset_id) -> None:
            if event.type != "changed" or event.name != "value":
                return
            values = [str(v) for v in (event.new or []) if isinstance(v, str)]
            self._save_dataset_sources(did, values)

        source_input.param.watch(on_sources, "value", onlychanged=True)
        help_text = (
            "Select one or more API endpoint instances. Empty selection means no scheduled pulls for this dataset. "
            "Sources and Sync determine what is pulled/materialized; Filters narrow canonical data after materialization."
        )
        if options_error:
            help_text = f"{help_text} {options_error}"
        elif not options:
            help_text = f"{help_text} No API endpoint instances are available."

        return pn.Column(
            pn.pane.HTML("<h3 style='margin:0 0 0.25rem 0;'>Sources</h3>", sizing_mode="stretch_width"),
            pn.pane.HTML(
                f"<p class='td-muted' style='margin:0 0 0.5rem 0;color:#5b6472;'>{html.escape(help_text)}</p>",
                sizing_mode="stretch_width",
            ),
            source_input,
            sizing_mode="stretch_width",
            margin=(0, 0, 14, 0),
        )

    def _render_dataset_sync_section(self, dataset: dict[str, Any]) -> pn.Column:
        dataset_id = str(dataset.get("id"))
        sync = dataset.get("sync") if isinstance(dataset.get("sync"), dict) else {}
        frame = sync.get("frame") if isinstance(sync.get("frame"), dict) else {}
        # Compat read for pre-v7 in-memory docs.
        if not frame and isinstance(sync.get("aggregation_window"), dict):
            frame = sync["aggregation_window"]

        window_days = pn.widgets.IntInput(
            name="",
            value=int(sync.get("window_days") or 1),
            start=1,
            step=1,
            width=160,
            margin=0,
        )
        self.dataset_sync_window_days = window_days
        end_mode = pn.widgets.Select(
            name="",
            options=DATASET_END_MODE_OPTIONS,
            value=_dataset_end_mode_label(sync.get("window_end_mode")),
            width=170,
            margin=0,
        )
        self.dataset_sync_end_mode = end_mode
        end_date = pn.widgets.DatePicker(
            name="",
            value=_dataset_date_picker_value(sync.get("window_end_date")),
            disabled=_dataset_end_mode_value(end_mode.value) != "fixed_date",
            width=160,
            margin=0,
        )
        self.dataset_sync_end_date = end_date
        refresh_hours = pn.widgets.IntInput(
            name="",
            value=int(sync.get("refresh_interval_hours") or 1),
            start=1,
            step=1,
            width=140,
            margin=0,
        )
        self.dataset_sync_refresh_hours = refresh_hours
        agg_method = pn.widgets.Select(
            name="",
            options=list(DATASET_AGGREGATIONS),
            value=str(sync.get("aggregation_method") or "mean"),
            width=170,
            margin=0,
        )
        self.dataset_sync_aggregation = agg_method
        frame_size = pn.widgets.IntInput(
            name="",
            value=int(frame.get("size") or 1),
            start=1,
            step=1,
            width=120,
            margin=0,
        )
        self.dataset_sync_frame_size = frame_size
        frame_unit = pn.widgets.Select(
            name="",
            options=list(AGGREGATION_WINDOWS),
            value=str(frame.get("unit") or "hour"),
            width=120,
            margin=0,
        )
        self.dataset_sync_frame_unit = frame_unit
        message = pn.pane.HTML("", visible=False, sizing_mode="stretch_width", margin=0)
        self.dataset_sync_message = message

        def show_error(text: str) -> None:
            message.object = ui.banner(text, kind="error")
            message.visible = True

        def clear_error() -> None:
            message.object = ""
            message.visible = False

        def show_info(text: str) -> None:
            message.object = ui.banner(text, kind="info")
            message.visible = True

        def on_window_days(event: Any, did: str = dataset_id) -> None:
            if event.type == "changed" and event.name == "value":
                self._save_dataset_sync(did, window_days=int(event.new or 1))

        def on_end_mode(event: Any, did: str = dataset_id) -> None:
            if event.type != "changed" or event.name != "value":
                return
            mode = _dataset_end_mode_value(event.new)
            if mode == "fixed_date":
                # Keep the mode change local until a date is selected: state
                # validation requires a date in fixed-date mode.
                end_date.disabled = False
                show_error("End date is required for fixed-date mode.")
                return
            end_date.disabled = True
            end_date.value = None
            clear_error()
            self._save_dataset_sync(
                did, window_end_mode="today", window_end_date=None
            )

        def on_end_date(event: Any, did: str = dataset_id) -> None:
            if event.type != "changed" or event.name != "value":
                return
            if _dataset_end_mode_value(end_mode.value) != "fixed_date":
                return
            if event.new is None:
                show_error("End date is required for fixed-date mode.")
                return
            try:
                selected = _dataset_end_date_value(event.new)
            except ValueError:
                show_error("End date must be a valid date.")
                return
            if selected is None:
                show_error("End date is required for fixed-date mode.")
                return
            clear_error()
            self._save_dataset_sync(
                did, window_end_mode="fixed_date", window_end_date=selected
            )

        def on_refresh(event: Any, did: str = dataset_id) -> None:
            if event.type == "changed" and event.name == "value":
                self._save_dataset_sync(did, refresh_interval_hours=int(event.new or 1))

        def on_agg(event: Any, did: str = dataset_id) -> None:
            if event.type == "changed" and event.name == "value":
                self._save_dataset_sync(did, aggregation_method=str(event.new))

        def on_frame_size(
            event: Any, did: str = dataset_id, unit: pn.widgets.Select = frame_unit
        ) -> None:
            if event.type == "changed" and event.name == "value":
                self._save_dataset_sync(
                    did,
                    frame={"size": int(event.new or 1), "unit": str(unit.value or "hour")},
                )

        def on_frame_unit(
            event: Any, did: str = dataset_id, size: pn.widgets.IntInput = frame_size
        ) -> None:
            if event.type == "changed" and event.name == "value":
                self._save_dataset_sync(
                    did,
                    frame={"size": int(size.value or 1), "unit": str(event.new or "hour")},
                )

        window_days.param.watch(on_window_days, "value", onlychanged=True)
        end_mode.param.watch(on_end_mode, "value", onlychanged=True)
        end_date.param.watch(on_end_date, "value", onlychanged=True)
        refresh_hours.param.watch(on_refresh, "value", onlychanged=True)
        agg_method.param.watch(on_agg, "value", onlychanged=True)
        frame_size.param.watch(on_frame_size, "value", onlychanged=True)
        frame_unit.param.watch(on_frame_unit, "value", onlychanged=True)

        return pn.Column(
            pn.pane.HTML(
                "<h3 style='margin:0 0 0.25rem 0;'>Sync Settings</h3>",
                sizing_mode="stretch_width",
            ),
            pn.pane.HTML(
                "<p class='td-muted' style='margin:0 0 0.5rem 0;color:#5b6472;'>"
                "Applied universally to all selected sources in this dataset. Refresh is in "
                "1-hour increments; end date is used only for a fixed date window.</p>",
                sizing_mode="stretch_width",
            ),
            pn.Row(
                pn.Column(
                    pn.pane.HTML(ui.field_label("Window length (days)", required=True, help_text="Data coverage window."), margin=0),
                    window_days,
                    margin=0,
                ),
                pn.Column(
                    pn.pane.HTML(ui.field_label("Window end", required=True, help_text="Sliding or fixed."), margin=0),
                    end_mode,
                    margin=0,
                ),
                pn.Column(
                    pn.pane.HTML(ui.field_label("End date", required=False, help_text="Required for Fixed date."), margin=0),
                    end_date,
                    margin=0,
                ),
                pn.Column(
                    pn.pane.HTML(ui.field_label("Refresh (hours)", required=True, help_text="1-hour increments."), margin=0),
                    refresh_hours,
                    margin=0,
                ),
                pn.Column(
                    pn.pane.HTML(ui.field_label("Aggregation method", required=True), margin=0),
                    agg_method,
                    margin=0,
                ),
                sizing_mode="stretch_width",
                styles={"align-items": "end"},
                margin=0,
            ),
            pn.Row(
                pn.Column(
                    pn.pane.HTML(ui.field_label("Frame size", required=True), margin=0),
                    frame_size,
                    margin=0,
                ),
                pn.Column(
                    pn.pane.HTML(ui.field_label("Frame unit", required=True), margin=0),
                    frame_unit,
                    margin=0,
                ),
                sizing_mode="stretch_width",
                styles={"align-items": "end"},
                margin=(4, 0, 0, 0),
            ),
            message,
            sizing_mode="stretch_width",
            margin=(0, 0, 14, 0),
        )

    def _render_dataset_detail_page(self, dataset: dict[str, Any]) -> pn.Column:
        dataset_id = str(dataset.get("id"))
        name = str(dataset.get("name", "Untitled dataset"))
        operations = (
            dataset.get("operations", []) if isinstance(dataset.get("operations"), list) else []
        )

        name_input = pn.widgets.TextInput(
            name="Dataset name",
            value=name,
            sizing_mode="stretch_width",
            margin=(0, 0, 8, 0),
        )

        def on_name(event: Any, did: str = dataset_id) -> None:
            if event.type == "changed" and event.name == "value":
                self._rename_dataset(did, str(event.new or ""))

        name_input.param.watch(on_name, "value", onlychanged=True)

        add_type = pn.widgets.Select(
            name="Add operation",
            options={
                "Column filter": "column_filter",
                "Date range": "date_range",
                "Value range": "value_range",
            },
            value="column_filter",
            width=220,
            margin=0,
        )
        add_button = pn.widgets.Button(name="Add", button_type="primary", width=90, margin=0)
        add_button.on_click(
            lambda event, did=dataset_id, sel=add_type: self._add_dataset_operation(
                did, str(sel.value)
            )
        )

        op_rows: list[Any] = []
        for index, op in enumerate(operations):
            if isinstance(op, dict):
                op_rows.append(
                    self._render_operation_row(dataset_id, op, index=index, total=len(operations))
                )
        if not op_rows:
            op_rows.append(
                pn.pane.HTML(
                    "<div style='padding:0.75rem;border:1px dashed #b8c0cc;border-radius:0.4rem;color:#5b6472;'>"
                    "No filters yet. Add a column filter or range to narrow canonical data for this dataset.</div>",
                    sizing_mode="stretch_width",
                    margin=0,
                )
            )

        filters_section = pn.Column(
            pn.pane.HTML("<h3 style='margin:0 0 0.25rem 0;'>Filters</h3>", sizing_mode="stretch_width"),
            pn.pane.HTML(
                f"<p class='td-muted' style='margin:0 0 0.75rem 0;color:#5b6472;'>"
                f"{len(operations)} filter operation{'s' if len(operations) != 1 else ''}. "
                "Applied downstream to canonical DB/cache data after materialization. "
                "Operations are ANDed in order and save immediately.</p>",
                sizing_mode="stretch_width",
            ),
            pn.Row(
                add_type,
                add_button,
                sizing_mode="stretch_width",
                styles={"align-items": "end"},
                margin=(0, 0, 12, 0),
            ),
            pn.Column(*op_rows, sizing_mode="stretch_width", margin=0),
            sizing_mode="stretch_width",
            margin=0,
        )

        return pn.Column(
            pn.Row(
                pn.widgets.Button(
                    name="Back to datasets",
                    button_type="default",
                    width=150,
                    margin=0,
                    on_click=self._back_to_datasets,
                ),
                margin=(0, 0, 12, 0),
            ),
            pn.pane.HTML(
                "<h2 style='margin:0 0 0.5rem 0;'>Dataset</h2>", sizing_mode="stretch_width"
            ),
            name_input,
            self._render_dataset_sources_section(dataset),
            self._render_dataset_sync_section(dataset),
            filters_section,
            css_classes=["td-canvas"],
            sizing_mode="stretch_both",
            styles={
                "padding": "1rem 1.25rem",
                "background": "#fff",
                "min-height": "0",
                "overflow-y": "auto",
            },
        )

    def _render_dataset_list_header(self) -> pn.Row:
        return pn.Row(
            pn.pane.HTML("<strong>Name</strong>", width=320, margin=0),
            pn.pane.HTML("<strong>Operations</strong>", width=120, margin=0),
            pn.pane.HTML("<strong>References</strong>", width=120, margin=0),
            pn.pane.HTML("<strong>Delete</strong>", width=100, margin=0),
            pn.pane.HTML("<strong>Download</strong>", width=120, margin=0),
            sizing_mode="stretch_width",
            styles={
                "padding": "0.5rem 0.25rem",
                "border-bottom": "1px solid #d8dde6",
                "align-items": "center",
                "gap": "0.75rem",
            },
            margin=0,
        )

    def _render_dataset_row(self, dataset: dict[str, Any]) -> pn.Row:
        dataset_id = str(dataset.get("id"))
        name = str(dataset.get("name", "Untitled dataset"))
        ops = datasets.count_operations(dataset)
        refs = datasets.count_references(self._state, dataset_id)

        name_button = pn.widgets.Button(
            label=name,
            button_type=ui.BUTTON_QUIET,
            align="start",
            width=300,
            margin=0,
        )
        name_button.on_click(lambda event, did=dataset_id: self._open_dataset(did))

        delete_control: Any
        if self._dataset_delete_confirm_id == dataset_id:
            confirm = pn.widgets.Button(label="Confirm", button_type="danger", width=72, margin=0)
            cancel = pn.widgets.Button(label="Cancel", button_type="default", width=72, margin=0)
            confirm.on_click(lambda event, did=dataset_id: self._confirm_delete_dataset(did))
            cancel.on_click(lambda event: self._cancel_delete_dataset())
            delete_control = pn.Row(confirm, cancel, margin=0, sizing_mode="fixed")
        else:
            delete_button = pn.widgets.Button(
                label="Delete", button_type=ui.BUTTON_DANGER, width=72, margin=0
            )
            delete_button.on_click(lambda event, did=dataset_id: self._request_delete_dataset(did))
            delete_control = delete_button

        eligible, row_count, reason = self._dataset_export_status(dataset)
        ops_summary = self._dataset_export_filter_summary(dataset)
        export_status = pn.pane.HTML(
            ui.muted_text(
                (reason if not eligible else f"Export ready: {row_count:,} matching rows. {ops_summary}")
                + (" Export cap: 10,000 rows." if eligible or '10,000' in reason else "")
            ),
            width=360,
            margin=0,
        )
        def _export(did: str = dataset_id):
            if did in self._dataset_export_pending:
                raise ValueError("Export already in progress.")
            self._dataset_export_pending.add(did)
            widgets = self._dataset_export_widgets.get(did, {})
            btn = widgets.get("button")
            status = widgets.get("status")
            try:
                if btn is not None:
                    btn.disabled = True
                    btn.label = "Preparing..."
                if status is not None:
                    status.object = ui.muted_text("Preparing export... checking row count and filters.")
                buf = self._dataset_csv(did)
                if status is not None:
                    ds = datasets.find_dataset(self._state, did)
                    _, row_count, reason = self._dataset_export_status(ds)
                    summary = self._dataset_export_filter_summary(ds) if isinstance(ds, dict) else ""
                    status.object = ui.muted_text(f"Export ready: {row_count:,} matching rows. {summary} Export cap: 10,000 rows.") if row_count is not None else ui.muted_text(reason)
                return buf
            except Exception as exc:
                if status is not None:
                    status.object = ui.banner(f"Export failed: {exc}", kind="error")
                raise
            finally:
                self._dataset_export_pending.discard(did)
                if btn is not None:
                    # Recompute eligibility after export attempt.
                    ds = datasets.find_dataset(self._state, did)
                    eligible2, row_count2, reason2 = self._dataset_export_status(ds)
                    btn.disabled = not eligible2
                    btn.label = "Download"
                    btn.description = reason2 if not eligible2 else (f"Export {row_count2:,} matching rows as CSV. {self._dataset_export_filter_summary(ds) if isinstance(ds, dict) else ''}")

        download = pn.widgets.FileDownload(
            label="Download",
            button_type=ui.BUTTON_SECONDARY,
            width=100,
            margin=0,
            filename=self._dataset_csv_filename(dataset),
            callback=_export,
            disabled=not eligible,
        )
        if not eligible:
            download.description = reason
        elif row_count is not None:
            download.description = f"Export {row_count:,} matching rows as CSV. {ops_summary}"
        self._dataset_export_widgets[dataset_id] = {"button": download, "status": export_status}

        return pn.Row(
            name_button,
            pn.pane.HTML(f"<div>{ops}</div>", width=120, margin=0),
            pn.pane.HTML(f"<div>{refs}</div>", width=120, margin=0),
            pn.Row(delete_control, width=100, margin=0),
            pn.Column(download, export_status, width=380, margin=0),
            sizing_mode="stretch_width",
            styles=ui.table_row_styles(),
            margin=0,
        )

    # -- dataset operations sub-page (ticket 004) -------------------------

    def _render_operation_row(
        self, dataset_id: str, operation: dict[str, Any], *, index: int, total: int
    ) -> pn.Column:
        op_id = str(operation.get("id"))
        op_type = str(operation.get("type"))
        title = {
            "column_filter": "Column filter",
            "date_range": "Date range",
            "value_range": "Value range",
        }.get(op_type, op_type or "Operation")

        up = pn.widgets.Button(
            name="Up", button_type="default", width=55, margin=0, disabled=index == 0
        )
        down = pn.widgets.Button(
            name="Down", button_type="default", width=65, margin=0, disabled=index >= total - 1
        )
        delete = pn.widgets.Button(name="Delete", button_type="danger", width=75, margin=0)
        up.on_click(
            lambda event, did=dataset_id, oid=op_id, i=index: self._move_dataset_operation(
                did, oid, i - 1
            )
        )
        down.on_click(
            lambda event, did=dataset_id, oid=op_id, i=index: self._move_dataset_operation(
                did, oid, i + 1
            )
        )
        delete.on_click(
            lambda event, did=dataset_id, oid=op_id: self._delete_dataset_operation(did, oid)
        )

        if op_type == "column_filter":
            body = self._render_column_filter_editor(dataset_id, operation)
        elif op_type == "date_range":
            body = self._render_date_range_editor(dataset_id, operation)
        elif op_type == "value_range":
            body = self._render_value_range_editor(dataset_id, operation)
        else:
            body = pn.pane.HTML(
                f"<div>Unknown operation type: {html.escape(str(op_type))}</div>", margin=0
            )

        return pn.Column(
            pn.Row(
                pn.pane.HTML(
                    f"<strong>{index + 1}. {html.escape(title)}</strong>",
                    sizing_mode="stretch_width",
                    margin=0,
                ),
                up,
                down,
                delete,
                sizing_mode="stretch_width",
                styles={"align-items": "center", "gap": "0.5rem"},
                margin=(0, 0, 8, 0),
            ),
            body,
            sizing_mode="stretch_width",
            styles={
                "padding": "0.75rem",
                "border": "1px solid #d8dde6",
                "border-radius": "0.4rem",
                "margin-bottom": "0.75rem",
                "background": "#fbfcfe",
            },
        )

    def _render_column_filter_editor(self, dataset_id: str, operation: dict[str, Any]) -> pn.Column:
        op_id = str(operation.get("id"))
        field = str(operation.get("field", DATASET_COLUMN_FILTER_FIELDS[0]))
        if field not in DATASET_COLUMN_FILTER_FIELDS:
            field = DATASET_COLUMN_FILTER_FIELDS[0]
        options = self._dataset_field_values(field)
        include = [
            v for v in operation.get("include", []) if isinstance(v, (str, int, float, bool))
        ]
        exclude = [
            v for v in operation.get("exclude", []) if isinstance(v, (str, int, float, bool))
        ]
        for value in include + exclude:
            if value not in options:
                options.append(value)
        # CrossSelector options must be non-empty for usability; keep stable order.
        option_values = options if options else include + [v for v in exclude if v not in include]
        selected = [v for v in include if v in option_values]

        field_select = pn.widgets.Select(
            name="Field",
            options=DATASET_COLUMN_FILTER_FIELDS,
            value=field,
            width=260,
            margin=(0, 0, 8, 0),
        )
        selector = pn.widgets.CrossSelector(
            name="Values (selected = include)",
            value=selected,
            options=option_values,
            definition_order=False,
            height=260,
            sizing_mode="stretch_width",
            margin=0,
        )

        def on_field(event: Any) -> None:
            if event.type != "changed" or event.name != "value":
                return
            new_field = str(event.new)
            values = self._dataset_field_values(new_field)
            # New field starts with all values included.
            self._update_dataset_operation(
                dataset_id, op_id, field=new_field, include=list(values), exclude=[]
            )

        def on_values(event: Any) -> None:
            if event.type != "changed" or event.name != "value":
                return
            selected_values = list(event.new or [])
            selected_set = set(selected_values)
            all_values = list(selector.options)
            excluded = [v for v in all_values if v not in selected_set]
            self._update_dataset_operation(
                dataset_id, op_id, include=selected_values, exclude=excluded
            )

        field_select.param.watch(on_field, "value", onlychanged=True)
        selector.param.watch(on_values, "value", onlychanged=True)
        return pn.Column(field_select, selector, sizing_mode="stretch_width")

    def _render_date_range_editor(self, dataset_id: str, operation: dict[str, Any]) -> pn.Column:
        op_id = str(operation.get("id"))
        start = self._coerce_datetime(operation.get("start")) or datetime.now() - timedelta(days=7)
        end = self._coerce_datetime(operation.get("end")) or datetime.now()
        if end < start:
            start, end = end, start

        # Slider needs bounds; widen around current selection.
        span = end - start
        pad = span / 4 if span.total_seconds() > 0 else timedelta(days=1)
        bound_start = start - pad
        bound_end = end + pad

        field_display = pn.widgets.StaticText(name="Field", value="ts", margin=(0, 0, 8, 0))
        slider = pn.widgets.DateRangeSlider(
            name="Date range (ts)",
            start=bound_start,
            end=bound_end,
            value=(start, end),
            sizing_mode="stretch_width",
            margin=0,
        )

        def on_range(event: Any) -> None:
            if event.type != "changed" or event.name != "value":
                return
            value = event.new
            if not isinstance(value, (tuple, list)) or len(value) != 2:
                return
            new_start, new_end = value
            if new_start is None or new_end is None:
                return
            self._update_dataset_operation(
                dataset_id,
                op_id,
                field="ts",
                start=self._datetime_to_iso(new_start),
                end=self._datetime_to_iso(new_end),
            )

        # value_throttled avoids saving on every drag tick; fallback to value.
        watched = "value_throttled" if "value_throttled" in slider.param else "value"
        slider.param.watch(on_range, watched, onlychanged=True)
        return pn.Column(field_display, slider, sizing_mode="stretch_width")

    def _render_value_range_editor(self, dataset_id: str, operation: dict[str, Any]) -> pn.Column:
        op_id = str(operation.get("id"))
        field = str(operation.get("field", "value"))
        if field not in DATASET_VALUE_FIELDS:
            field = "value"
        try:
            min_value = float(operation.get("min", 0.0))
        except (TypeError, ValueError):
            min_value = 0.0
        try:
            max_value = float(operation.get("max", 0.0))
        except (TypeError, ValueError):
            max_value = 0.0
        if max_value < min_value:
            min_value, max_value = max_value, min_value

        field_select = pn.widgets.Select(
            name="Field", options=DATASET_VALUE_FIELDS, value=field, width=260, margin=(0, 0, 8, 0)
        )
        # RangeSlider is used as the value-range control; bounds are widened around current values.
        span = abs(max_value - min_value)
        pad = span * 0.25 if span > 0 else max(abs(max_value), 1.0)
        start_bound = min_value - pad
        end_bound = max_value + pad
        step = pad / 100 if pad > 0 else 0.01
        slider = pn.widgets.RangeSlider(
            name="Value range",
            start=start_bound,
            end=end_bound,
            value=(min_value, max_value),
            step=step,
            sizing_mode="stretch_width",
            margin=0,
        )
        min_input = pn.widgets.FloatInput(name="Min", value=min_value, width=160, margin=0)
        max_input = pn.widgets.FloatInput(name="Max", value=max_value, width=160, margin=0)

        def on_field(event: Any) -> None:
            if event.type == "changed" and event.name == "value":
                self._update_dataset_operation(dataset_id, op_id, field=str(event.new))

        def on_slider(event: Any) -> None:
            if event.type != "changed" or event.name != "value":
                return
            value = event.new
            if not isinstance(value, (tuple, list)) or len(value) != 2:
                return
            lo, hi = float(value[0]), float(value[1])
            self._update_dataset_operation(dataset_id, op_id, min=lo, max=hi)

        def on_min(event: Any) -> None:
            if event.type == "changed" and event.name == "value" and event.new is not None:
                self._update_dataset_operation(dataset_id, op_id, min=float(event.new))

        def on_max(event: Any) -> None:
            if event.type == "changed" and event.name == "value" and event.new is not None:
                self._update_dataset_operation(dataset_id, op_id, max=float(event.new))

        field_select.param.watch(on_field, "value", onlychanged=True)
        slider.param.watch(on_slider, "value", onlychanged=True)
        min_input.param.watch(on_min, "value", onlychanged=True)
        max_input.param.watch(on_max, "value", onlychanged=True)
        return pn.Column(
            field_select,
            slider,
            pn.Row(min_input, max_input, sizing_mode="stretch_width"),
            sizing_mode="stretch_width",
        )

    def _dataset_field_values(self, field: str) -> list[Any]:
        """Return unique values for a reading field (bounded probe)."""
        values: list[Any] = []
        seen: set[str] = set()

        def add(value: Any) -> None:
            if value is None:
                return
            key = repr(value)
            if key in seen:
                return
            seen.add(key)
            values.append(value)

        # Probe a bounded sample of readings from the read API.
        readings = getattr(self.client, "readings", None)
        if callable(readings):
            end = datetime.now()
            start = end - timedelta(days=30)
            try:
                offset = 0
                limit = 1000
                while offset < DATASET_PROBE_ROWS:
                    payload = readings(
                        self.settings.read_api_token,
                        start=start.isoformat(),
                        end=end.isoformat(),
                        limit=min(limit, DATASET_PROBE_ROWS - offset),
                        offset=offset,
                        tz="local",
                    )
                    rows = payload.get("data", []) if isinstance(payload, dict) else []
                    if not isinstance(rows, list) or not rows:
                        break
                    for row in rows:
                        if isinstance(row, dict) and field in row:
                            add(row.get(field))
                    offset += len(rows)
                    if len(rows) < limit:
                        break
            except (ReadApiError, TypeError, ValueError):
                pass

        # Fallback: keep any values already referenced by existing operations.
        if not values:
            for ds in self._state.get("datasets", []):
                if not isinstance(ds, dict):
                    continue
                for op in ds.get("operations", []):
                    if not isinstance(op, dict) or op.get("field") != field:
                        continue
                    for v in list(op.get("include", [])) + list(op.get("exclude", [])):
                        add(v)

        # Keep values JSON-friendly/stable for selectors.
        normalized: list[Any] = []
        for value in values:
            if isinstance(value, (str, int, float, bool)):
                normalized.append(value)
            else:
                normalized.append(str(value))
        return normalized

    @staticmethod
    def _coerce_datetime(value: Any) -> datetime | None:
        if isinstance(value, datetime):
            return value
        if isinstance(value, str) and value.strip():
            try:
                return datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError:
                return None
        return None

    @staticmethod
    def _datetime_to_iso(value: Any) -> str:
        if isinstance(value, datetime):
            return value.isoformat()
        return str(value)

    def _rename_dataset(self, dataset_id: str, name: str) -> None:
        label = self.session.label

        def operation(data: dict[str, Any]) -> None:
            datasets.rename_dataset(data, dataset_id, name)
            scenes.set_ui(data, label, selected_dataset_id=dataset_id, page=PAGE_DATASETS)

        try:
            self._state, _ = self.store.mutate(operation)
        except (datasets.DatasetError, scenes.SceneError, StateError) as exc:
            self._recover(str(exc))
            return
        self._sync_dataset_demands(dataset_id)
        self.refresh()
        self._show_notice(f"Dataset renamed to {name}.", "info")

    def _add_dataset_operation(self, dataset_id: str, op_type: str) -> None:
        label = self.session.label

        # Compute defaults outside the state lock (may probe read API).
        if op_type == "column_filter":
            field = DATASET_COLUMN_FILTER_FIELDS[0]
            values = self._dataset_field_values(field)
            new_op = datasets.make_column_filter(field, include=list(values), exclude=[])
        elif op_type == "date_range":
            now = datetime.now()
            start = now.replace(hour=0, minute=0, second=0, microsecond=0)
            new_op = datasets.make_date_range("ts", start=start.isoformat(), end=now.isoformat())
        elif op_type == "value_range":
            new_op = datasets.make_value_range("value", minimum=0.0, maximum=1.0)
        else:
            self._notify(f"Unsupported operation type: {op_type}", error=True)
            self.refresh()
            return

        def operation(data: dict[str, Any]) -> dict[str, Any]:
            created = datasets.add_operation(data, dataset_id, dict(new_op))
            scenes.set_ui(data, label, selected_dataset_id=dataset_id, page=PAGE_DATASETS)
            return created

        try:
            self._state, _ = self.store.mutate(operation)
        except (datasets.DatasetError, scenes.SceneError, StateError) as exc:
            self._recover(str(exc))
            return
        self._clear_notice()
        self.refresh()

    def _update_dataset_operation(self, dataset_id: str, operation_id: str, **changes: Any) -> None:
        label = self.session.label

        def operation(data: dict[str, Any]) -> None:
            datasets.update_operation(data, dataset_id, operation_id, **changes)
            scenes.set_ui(data, label, selected_dataset_id=dataset_id, page=PAGE_DATASETS)

        try:
            self._state, _ = self.store.mutate(operation)
        except (datasets.DatasetError, scenes.SceneError, StateError) as exc:
            self._recover(str(exc))
            return
        self._clear_notice()
        # No full refresh needed for every keystroke, but keeps UI consistent/easy.
        self.refresh()

    def _delete_dataset_operation(self, dataset_id: str, operation_id: str) -> None:
        label = self.session.label

        def operation(data: dict[str, Any]) -> None:
            datasets.delete_operation(data, dataset_id, operation_id)
            scenes.set_ui(data, label, selected_dataset_id=dataset_id, page=PAGE_DATASETS)

        try:
            self._state, _ = self.store.mutate(operation)
        except (datasets.DatasetError, scenes.SceneError, StateError) as exc:
            self._recover(str(exc))
            return
        self._clear_notice()
        self.refresh()

    def _move_dataset_operation(self, dataset_id: str, operation_id: str, new_index: int) -> None:
        label = self.session.label

        def operation(data: dict[str, Any]) -> None:
            ds = datasets.get_dataset(data, dataset_id)
            ops = ds.get("operations", [])
            if not isinstance(ops, list) or new_index < 0 or new_index >= len(ops):
                return
            datasets.reorder_operation(data, dataset_id, operation_id, new_index)
            scenes.set_ui(data, label, selected_dataset_id=dataset_id, page=PAGE_DATASETS)

        try:
            self._state, _ = self.store.mutate(operation)
        except (datasets.DatasetError, scenes.SceneError, StateError) as exc:
            self._recover(str(exc))
            return
        self._clear_notice()
        self.refresh()

    def _dataset_csv_filename(self, dataset: dict[str, Any] | None) -> str:
        name = str(dataset.get("name", "dataset")) if isinstance(dataset, dict) else "dataset"
        safe = (
            "".join(ch if ch.isalnum() or ch in ("-", "_") else "-" for ch in name).strip("-")
            or "dataset"
        )
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        return f"dataset-{safe}-{stamp}.csv"

    def _dataset_has_bounded_window(self, dataset: dict[str, Any]) -> bool:
        ops = dataset.get("operations", []) if isinstance(dataset.get("operations"), list) else []
        return any(
            isinstance(op, dict) and op.get("type") == "date_range" and op.get("field") == "ts"
            for op in ops
        )

    def _dataset_export_filter_summary(self, dataset: dict[str, Any]) -> str:
        ops = dataset.get("operations", []) if isinstance(dataset.get("operations"), list) else []
        parts: list[str] = []
        for op in ops:
            if not isinstance(op, dict):
                continue
            kind = str(op.get("type") or "")
            if kind == "date_range":
                field = str(op.get("field") or "?")
                parts.append(f"{field} {op.get('start')} to {op.get('end')}")
            elif kind == "column_filter":
                field = str(op.get("field") or "?")
                inc = op.get("include") if isinstance(op.get("include"), list) else []
                exc = op.get("exclude") if isinstance(op.get("exclude"), list) else []
                if inc:
                    parts.append(f"{field} in {len(inc)}")
                if exc:
                    parts.append(f"{field} not in {len(exc)}")
            elif kind == "value_range":
                parts.append(f"{op.get('field', '?')} {op.get('min')}..{op.get('max')}")
        if not parts:
            return "No filters applied."
        # Keep summary compact and non-secret.
        return "Filters: " + "; ".join(parts[:4]) + ("; ..." if len(parts) > 4 else "")

    def _dataset_export_status(
        self, dataset: dict[str, Any] | None
    ) -> tuple[bool, int | None, str]:
        """Return (eligible, count_or_none, reason).

        Uses a capped probe (max 10,001 matching rows). Export requires a bounded
        ts date_range operation because /readings requires start/end.
        """
        if not isinstance(dataset, dict):
            return False, None, "Dataset not found."
        if not self._dataset_has_bounded_window(dataset):
            return False, None, "Add a Date range (ts) operation before export. Export limit: 10,000 rows."
        readings = getattr(self.client, "readings", None)
        if not callable(readings):
            return False, None, "Export unavailable: read API client does not support readings export."
        try:
            _rows, total = self._collect_dataset_rows(
                dataset, max_rows=DATASET_EXPORT_ROW_LIMIT + 1
            )
        except Exception as exc:
            return False, None, f"Export unavailable: {exc}"
        if total > DATASET_EXPORT_ROW_LIMIT:
            return (
                False,
                total,
                f"Dataset too large to export (>{DATASET_EXPORT_ROW_LIMIT:,} rows). Narrow the Date range (ts) or filters.",
            )
        return True, total, ""

    def _collect_dataset_rows(
        self, dataset: dict[str, Any], *, max_rows: int | None = None
    ) -> tuple[list[dict[str, Any]], int]:
        """Fetch matching reading rows for dataset operations.

        Compiles supported operations to /readings filters where possible:
        - single column_filter on serial_number/channel_no/data_kind -> API params
        - single date_range on ts -> start/end params
        Remaining operations are applied client-side. Probe mode stops after max_rows.
        """
        operations = (
            dataset.get("operations", []) if isinstance(dataset.get("operations"), list) else []
        )
        params: dict[str, Any] = {"tz": "local"}
        client_ops: list[dict[str, Any]] = []

        serial_values: list[str] | None = None
        channel_values: list[int] | None = None
        data_kind_values: list[str] | None = None
        start_value: str | None = None
        end_value: str | None = None

        for op in operations:
            if not isinstance(op, dict):
                continue
            op_type = op.get("type")
            if op_type == "column_filter":
                field = str(op.get("field", ""))
                include = [
                    v for v in op.get("include", []) if isinstance(v, (str, int, float, bool))
                ]
                exclude = [
                    v for v in op.get("exclude", []) if isinstance(v, (str, int, float, bool))
                ]
                # Compile simple single-value include filters to API params for narrowing.
                if (
                    field == "serial_number"
                    and len(include) == 1
                    and not exclude
                    and isinstance(include[0], str)
                ):
                    serial_values = [include[0]]
                elif field == "channel_no" and len(include) == 1 and not exclude:
                    try:
                        channel_values = [int(include[0])]
                    except (TypeError, ValueError):
                        pass
                elif (
                    field == "data_kind"
                    and len(include) == 1
                    and not exclude
                    and isinstance(include[0], str)
                ):
                    data_kind_values = [include[0]]
                # Always apply client-side too for correctness.
                client_ops.append(op)
            elif op_type == "date_range":
                if str(op.get("field")) == "ts" and start_value is None and end_value is None:
                    start_value = str(op.get("start"))
                    end_value = str(op.get("end"))
                client_ops.append(op)
            elif op_type == "value_range":
                client_ops.append(op)
            else:
                client_ops.append(op)

        # /readings requires a bounded start/end window; fall back defensively.
        if start_value is None or end_value is None:
            end_dt = datetime.now()
            start_dt = end_dt - timedelta(days=30)
            start_value = start_value or start_dt.isoformat()
            end_value = end_value or end_dt.isoformat()

        params["start"] = start_value
        params["end"] = end_value
        if serial_values and len(serial_values) == 1:
            params["serial"] = serial_values[0]
        if channel_values and len(channel_values) == 1:
            params["channel"] = channel_values[0]
        if data_kind_values and len(data_kind_values) == 1:
            params["data_kind"] = data_kind_values[0]

        matched: list[dict[str, Any]] = []
        total = 0
        offset = 0
        limit = 1000
        readings = getattr(self.client, "readings", None)
        if not callable(readings):
            raise ReadApiError(501, "read client does not support readings export")

        while True:
            payload = readings(self.settings.read_api_token, offset=offset, limit=limit, **params)
            rows = payload.get("data", []) if isinstance(payload, dict) else []
            if not isinstance(rows, list) or not rows:
                break
            for row in rows:
                if not isinstance(row, dict):
                    continue
                if self._dataset_row_matches(row, client_ops):
                    total += 1
                    if max_rows is None or len(matched) < max_rows:
                        matched.append(row)
                    if max_rows is not None and total > max_rows:
                        return matched, total
            offset += len(rows)
            if len(rows) < limit:
                break
            # Safety bound for export path.
            if offset > 50000:
                break
        return matched, total

    @staticmethod
    def _dataset_row_matches(row: dict[str, Any], operations: list[dict[str, Any]]) -> bool:
        for op in operations:
            op_type = op.get("type")
            if op_type == "column_filter":
                field = str(op.get("field", ""))
                value = row.get(field)
                include = op.get("include", [])
                exclude = op.get("exclude", [])
                if isinstance(include, list) and include:
                    if value not in include:
                        return False
                if isinstance(exclude, list) and value in exclude:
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
                except Exception:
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
        return True

    def _dataset_csv(self, dataset_id: str) -> io.StringIO:
        dataset = datasets.find_dataset(self._state, dataset_id)
        if not isinstance(dataset, dict):
            raise ValueError("dataset not found")
        if not self._dataset_has_bounded_window(dataset):
            raise ValueError(
                "Add a Date range (ts) operation before export "
                "(read API requires a bounded time window)."
            )

        rows, total = self._collect_dataset_rows(dataset, max_rows=DATASET_EXPORT_ROW_LIMIT + 1)
        if total > DATASET_EXPORT_ROW_LIMIT:
            raise ValueError(
                f"Dataset too large to export ({total} rows; limit is {DATASET_EXPORT_ROW_LIMIT})."
            )

        columns: list[str] = [c for c in DATASET_READING_FIELDS if any(c in row for row in rows)]
        extra = sorted({k for row in rows for k in row.keys() if k not in columns})
        columns.extend(extra)
        if not columns:
            columns = list(DATASET_READING_FIELDS)

        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
        buf.seek(0)
        buf.name = self._dataset_csv_filename(dataset)
        return buf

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
            color="primary",
            sizing_mode="stretch_width",
        )
        self.new_scene_button.on_click(self._on_create_scene)

        self.delete_scene_button = pn.widgets.Button(
            label="Delete scene",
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
                color="danger",
                width=90,
            )
            self.confirm_delete_button.on_click(self.confirm_delete_scene)
            self.cancel_delete_button = pn.widgets.Button(
                label="Cancel",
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
            card.set_chart(self._render_chart(self._effective_figure(figure)))
        for legend in scene.get("legends", []):
            legend_card = self._legend_cards.get(legend["id"])
            if legend_card is None:
                continue
            legend_card.set_chart(self._render_legend(legend))

    def _figure_query(self, figure: dict[str, Any]) -> tuple[dict[str, Any], str, str] | str:
        """Return the API params and window, or a message explaining a problem."""

        try:
            start_date, end_date = validate_figure_date_range(
                figure.get("start_date"), figure.get("end_date")
            )
        except StateError as exc:
            return str(exc)
        if start_date is not None and end_date is not None:
            span_days = (date.fromisoformat(end_date) - date.fromisoformat(start_date)).days
            # The end timestamp is inclusive through the selected day, so a
            # 430-calendar-day selection spans just under 430 API days.
            if span_days + 1 > self.settings.max_range_days:
                return f"Date range exceeds the {self.settings.max_range_days}-day limit."
            start = f"{start_date}T00:00:00"
            end = f"{end_date}T23:59:59.999999"
        else:
            start, end = time_windows.window(
                self._default_range(), site_timezone=self.settings.site_timezone
            )
        params: dict[str, Any] = {
            "start": start,
            "end": end,
            "points": self.settings.max_points,
            "tz": "local",
            "aggregation": figure.get("aggregation", "mean"),
        }
        return params, start, end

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
        mappings = figure.get("mappings", {})
        query = self._figure_query(figure)
        if isinstance(query, str):
            return chart_placeholder(query, error=True)
        params, start, end = query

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
                legacy_params = dict(params)
                legacy_params["x"] = mappings.get("x", "ts")
                legacy_params["y"] = mappings.get("y", "value")
                legacy_params["x_label"] = figure["x_label"]
                legacy_params["y_label"] = figure["y_label"]
                color = mappings.get("color") or None
                if color is not None:
                    legacy_params["group_by"] = color
                image = self.client.chart_png(self.settings.read_api_token, params=legacy_params)
        except ReadApiError as exc:
            return chart_placeholder(f"Could not load chart: {exc.detail}", error=True)
        if renderer == "bokeh" and render_bokeh is not None and template_payload:
            if document is None:
                if figure_id:
                    self._bokeh_views[figure_id] = None
                return empty_chart_placeholder(figure, start, end)
            _template, payload = template_payload
            try:
                view = bokeh_chart_view(document, mapping=payload.get("mapping") or {})
            except (TypeError, ValueError) as exc:
                if figure_id:
                    self._bokeh_views[figure_id] = None
                return chart_placeholder(f"Could not load chart: {exc}", error=True)
            if figure_id:
                self._bokeh_views[figure_id] = view
            return view.pane
        if image is None:
            return empty_chart_placeholder(figure, start, end)
        return pn.pane.Image(image, sizing_mode="stretch_both")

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
        query = self._figure_query(figure)
        template_payload = self._template_chart_payload(figure)
        if isinstance(query, str) or template_payload is None:
            return LEGEND_CHANNELS
        params, _start, _end = query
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
        query = self._figure_query(figure)
        if isinstance(query, str):
            return chart_placeholder(query, error=True, kind="legend")
        params, _start, _end = query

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
        except ReadApiError as exc:
            return chart_placeholder(
                f"Could not load legend: {exc.detail}",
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
        except (AttributeError, TypeError, ValueError) as exc:
            return chart_placeholder(
                f"Could not load legend: {exc}",
                error=True,
                kind="legend",
            )
        if host is None:
            return chart_placeholder("No legend entries in this range.", kind="legend")
        return pn.pane.Bokeh(host, sizing_mode="stretch_both")

    def _render_settings(self) -> pn.Card:
        self.settings_body = pn.Column(
            sizing_mode="stretch_width",
            css_classes=["td-card-body"],
        )
        self._fill_settings()
        card = pn.Card(
            self.settings_body,
            header=drawer_title(
                "Legend settings" if self._selected_legend_id is not None else "Figure settings"
            ),
            collapsed=self._settings_collapsed,
            header_background="#fff",
            header_color="#1d2433",
            css_classes=["td-rail-card"],
            stylesheets=[DRAWER_CSS],
            margin=(0, 0, 0, 0),
        )
        card.param.watch(self._on_settings_toggle, "collapsed")
        self.settings_card = card
        return card

    def _fill_settings(self) -> None:
        if self.settings_body is None:
            return
        self.settings_body.objects = self._settings_objects()

    def _catalog_warning(self) -> pn.pane.HTML | None:
        if self._catalog_error is None:
            return None
        message = (
            "Chart template catalog unavailable"
            f" ({self._catalog_error}). Only the built-in time-series template "
            "is available; check the read-api logs and rebuild it with "
            "docker-compose.geofig.yml."
        )
        return pn.pane.HTML(
            f'<p class="td-status td-status-error">{html.escape(message)}</p>',
            sizing_mode="stretch_width",
        )

    def _settings_objects(self) -> list[Any]:
        legend = self._selected_legend()
        if legend is not None:
            return self._legend_settings_objects(legend)
        stored = self._selected_figure()
        if stored is None:
            self.settings_title = None
            self.settings_x_label = None
            self.settings_y_label = None
            self.settings_chart_title = None
            self.settings_chart_grid = None
            self.settings_chart_aspect = None
            self.settings_chart_xscale = None
            self.settings_chart_yscale = None
            self.settings_chart_renderer = None
            self.settings_template_settings = {}
            self.settings_start_date = None
            self.settings_end_date = None
            self.settings_template = None
            self.settings_aggregation = None
            self.settings_mapping = {}
            self.settings_message = None
            self.settings_publish = None
            self.settings_delete = None
            self.settings_confirm_delete = None
            self.settings_cancel_delete = None
            self.settings_legend_title = None
            self.settings_legend_figure = None
            self.settings_legend_channels = {}
            self.settings_legend_delete = None
            self.settings_legend_confirm_delete = None
            self.settings_legend_cancel_delete = None
            objects: list[Any] = []
            warning = self._catalog_warning()
            if warning is not None:
                objects.append(warning)
            objects.append(
                pn.pane.HTML('<p class="td-muted">Select a figure or legend to edit it.</p>')
            )
            return objects

        # A figure selection never shares the drawer with a legend selection.
        self.settings_legend_title = None
        self.settings_legend_figure = None
        self.settings_legend_channels = {}
        self.settings_legend_delete = None
        self.settings_legend_confirm_delete = None
        self.settings_legend_cancel_delete = None

        figure = self._effective_figure(stored)
        figure_id = stored["id"]
        mappings = figure["mappings"]
        chart_settings = normalize_chart_settings(figure.get("chart_settings"))
        template_settings = figure.get("template_settings") or {}

        message = pn.pane.HTML("", visible=False, sizing_mode="stretch_width")
        self.settings_message = message

        title = pn.widgets.TextInput(
            label="Title",
            value=figure["title"],
            sizing_mode="stretch_width",
        )
        self.settings_title = title

        x_label = pn.widgets.TextInput(
            label="X-label",
            value=figure["x_label"],
            sizing_mode="stretch_width",
        )
        self.settings_x_label = x_label

        y_label = pn.widgets.TextInput(
            label="Y-label",
            value=figure["y_label"],
            sizing_mode="stretch_width",
        )
        self.settings_y_label = y_label

        chart_title = pn.widgets.TextInput(
            label="Chart title",
            value=chart_settings["title"],
            placeholder=figure["title"],
            sizing_mode="stretch_width",
        )
        self.settings_chart_title = chart_title

        grid = pn.widgets.Checkbox(
            label="Show grid",
            value=bool(chart_settings["grid"]),
            sizing_mode="stretch_width",
        )
        self.settings_chart_grid = grid

        aspect = pn.widgets.Select(
            label="Aspect ratio",
            options=ASPECT_OPTIONS,
            value=self._option_value(ASPECT_OPTIONS, chart_settings["aspect"]),
            sizing_mode="stretch_width",
        )
        self.settings_chart_aspect = aspect

        xscale = pn.widgets.Select(
            label="X scale",
            options=SCALE_OPTIONS,
            value=self._option_value(SCALE_OPTIONS, chart_settings["xscale"]),
            sizing_mode="stretch_width",
        )
        self.settings_chart_xscale = xscale

        yscale = pn.widgets.Select(
            label="Y scale",
            options=SCALE_OPTIONS,
            value=self._option_value(SCALE_OPTIONS, chart_settings["yscale"]),
            sizing_mode="stretch_width",
        )
        self.settings_chart_yscale = yscale

        renderer = pn.widgets.Select(
            label="Renderer",
            options=RENDERER_OPTIONS,
            value=self._option_value(RENDERER_OPTIONS, chart_settings["renderer"]),
            sizing_mode="stretch_width",
        )
        self.settings_chart_renderer = renderer

        start_value = date.fromisoformat(figure["start_date"]) if figure.get("start_date") else None
        end_value = date.fromisoformat(figure["end_date"]) if figure.get("end_date") else None
        start_date = pn.widgets.DatePicker(
            label="Start date",
            value=start_value,
            sizing_mode="stretch_width",
        )
        self.settings_start_date = start_date
        end_date = pn.widgets.DatePicker(
            label="End date",
            value=end_value,
            sizing_mode="stretch_width",
        )
        self.settings_end_date = end_date

        template_options = chart_templates.template_options(self._catalog)
        template = pn.widgets.Select(
            label="Template",
            options=template_options,
            value=self._option_value(
                template_options, figure.get("template", chart_templates.DEFAULT_TEMPLATE)
            ),
            sizing_mode="stretch_width",
        )
        self.settings_template = template

        aggregation = pn.widgets.Select(
            label="Aggregation method",
            options=AGGREGATION_OPTIONS,
            value=self._option_value(AGGREGATION_OPTIONS, figure.get("aggregation", "mean")),
            sizing_mode="stretch_width",
        )
        self.settings_aggregation = aggregation

        # Template-specific controls come from the catalog's settings.fields.
        # Geofig 0.9.0 declares none, so show an honest empty state.
        self.settings_template_settings = {}
        template_setting_widgets: list[Any] = []
        for field in chart_templates.setting_fields(self._catalog, template.value):
            values = template_settings.get(template.value) or {}
            widget = self._template_setting_widget(field, values.get(field["key"]))
            self.settings_template_settings[field["key"]] = widget
            template_setting_widgets.append(widget)
        if template_setting_widgets:
            template_settings_objects: list[Any] = list(template_setting_widgets)
        else:
            template_settings_objects = [
                pn.pane.HTML(
                    '<p class="td-muted">This template declares no additional settings.</p>'
                )
            ]

        # One widget per mapping field declared by the selected template. Empty
        # means "use the template default"; no literal constants are offered.
        self.settings_mapping = {}
        mapping_widgets: list[pn.widgets.Select] = []
        for field in chart_templates.mapping_fields(self._catalog, template.value):
            widget = pn.widgets.Select(
                label=field["label"],
                options=field["options"],
                value=self._option_value(field["options"], mappings.get(field["key"]) or ""),
                description=field["description"],
                sizing_mode="stretch_width",
            )
            self.settings_mapping[field["key"]] = widget
            mapping_widgets.append(widget)

        publish = pn.widgets.Button(
            label="Published",
            color="default",
            disabled=True,
            sizing_mode="stretch_width",
        )
        publish.on_click(self._on_publish_figure)
        self.settings_publish = publish
        self.settings_delete = None
        self.settings_confirm_delete = None
        self.settings_cancel_delete = None

        delete_controls: list[Any]
        if self._figure_delete_confirm_id == figure_id:
            confirm = pn.widgets.Button(
                label="Confirm delete",
                color="danger",
                sizing_mode="stretch_width",
            )
            cancel = pn.widgets.Button(
                label="Cancel",
                color="light",
                sizing_mode="stretch_width",
            )
            confirm.on_click(self._on_confirm_delete_figure)
            cancel.on_click(self._on_cancel_delete_figure)
            self.settings_confirm_delete = confirm
            self.settings_cancel_delete = cancel
            delete_controls = [
                pn.pane.HTML('<p class="td-muted">Delete this figure?</p>'),
                confirm,
                cancel,
            ]
        else:
            delete = pn.widgets.Button(
                label="Delete figure",
                color="danger",
                sizing_mode="stretch_width",
            )
            delete.on_click(self._on_request_delete_figure)
            self.settings_delete = delete
            delete_controls = [delete]

        def on_title(event: Any, target: str = figure_id) -> None:
            self._on_settings_title_change(event, target)

        def on_x_label(event: Any, target: str = figure_id) -> None:
            self._on_settings_label_change(event, "x_label", target)

        def on_y_label(event: Any, target: str = figure_id) -> None:
            self._on_settings_label_change(event, "y_label", target)

        def on_start_date(event: Any, target: str = figure_id) -> None:
            self._on_settings_date_change(event, "start_date", target)

        def on_end_date(event: Any, target: str = figure_id) -> None:
            self._on_settings_date_change(event, "end_date", target)

        def on_template(event: Any, target: str = figure_id) -> None:
            self._on_settings_template_change(event, target)

        def on_aggregation(event: Any, target: str = figure_id) -> None:
            self._on_settings_aggregation_change(event, target)

        def on_mapping(event: Any, field: str, target: str = figure_id) -> None:
            self._on_settings_mapping_change(event, field, target)

        def on_chart_setting(event: Any, field: str, target: str = figure_id) -> None:
            self._on_settings_chart_setting_change(event, field, target)

        def on_template_setting(
            event: Any,
            field: str,
            template_key: str,
            target: str = figure_id,
        ) -> None:
            self._on_settings_template_setting_change(event, field, template_key, target)

        # Watchers are attached after the widgets are populated so building the
        # form does not create drafts.
        title.param.watch(on_title, "value")
        x_label.param.watch(on_x_label, "value")
        y_label.param.watch(on_y_label, "value")
        chart_title.param.watch(
            lambda event, target=figure_id: on_chart_setting(event, "title", target),
            "value",
        )
        grid.param.watch(
            lambda event, target=figure_id: on_chart_setting(event, "grid", target),
            "value",
        )
        aspect.param.watch(
            lambda event, target=figure_id: on_chart_setting(event, "aspect", target),
            "value",
        )
        xscale.param.watch(
            lambda event, target=figure_id: on_chart_setting(event, "xscale", target),
            "value",
        )
        yscale.param.watch(
            lambda event, target=figure_id: on_chart_setting(event, "yscale", target),
            "value",
        )
        renderer.param.watch(
            lambda event, target=figure_id: on_chart_setting(event, "renderer", target),
            "value",
        )
        start_date.param.watch(on_start_date, "value")
        end_date.param.watch(on_end_date, "value")
        template.param.watch(on_template, "value")
        aggregation.param.watch(on_aggregation, "value")
        for field_key, widget in self.settings_mapping.items():
            widget.param.watch(
                lambda event, key=field_key, target=figure_id: on_mapping(event, key, target),
                "value",
            )
        for field_key, widget in self.settings_template_settings.items():
            widget.param.watch(
                lambda event, key=field_key, template_key=template.value, target=figure_id: (
                    on_template_setting(event, key, template_key, target)
                ),
                "value",
            )

        self._update_publish_button()

        objects = [
            self._settings_heading("Figure settings"),
            title,
            template,
            aggregation,
            start_date,
            end_date,
            self._settings_heading("Chart settings"),
            chart_title,
            x_label,
            y_label,
            grid,
            aspect,
            xscale,
            yscale,
            renderer,
            self._settings_heading("Template settings"),
            *template_settings_objects,
            self._settings_heading("Mappings"),
            *mapping_widgets,
            publish,
            *delete_controls,
            message,
        ]
        warning = self._catalog_warning()
        if warning is not None:
            objects.insert(0, warning)
        return objects

    def _legend_settings_objects(self, legend: dict[str, Any]) -> list[Any]:
        """Build the immediately-saved settings for one legend pane."""

        self.settings_title = None
        self.settings_x_label = None
        self.settings_y_label = None
        self.settings_chart_title = None
        self.settings_chart_grid = None
        self.settings_chart_aspect = None
        self.settings_chart_xscale = None
        self.settings_chart_yscale = None
        self.settings_chart_renderer = None
        self.settings_template_settings = {}
        self.settings_start_date = None
        self.settings_end_date = None
        self.settings_template = None
        self.settings_aggregation = None
        self.settings_mapping = {}
        self.settings_publish = None
        self.settings_delete = None
        self.settings_confirm_delete = None
        self.settings_cancel_delete = None

        legend_id = legend["id"]
        message = pn.pane.HTML("", visible=False, sizing_mode="stretch_width")
        self.settings_message = message

        title = pn.widgets.TextInput(
            label="Title",
            value=self._legend_title(legend),
            sizing_mode="stretch_width",
        )
        self.settings_legend_title = title

        scene = (
            scenes.find_scene(self._state, self._selected_scene_id)
            if self._selected_scene_id is not None
            else None
        )
        figures = scene["figures"] if scene is not None else []
        figure_options = self._option_map(
            [(self._figure_title(figure), figure["id"]) for figure in figures]
        )
        current_figure = legend.get("figure_id")
        if current_figure not in figure_options.values():
            current_figure = next(iter(figure_options.values()), legend.get("figure_id", ""))
        linked = pn.widgets.Select(
            label="Linked figure",
            options=figure_options,
            value=current_figure,
            sizing_mode="stretch_width",
        )
        self.settings_legend_figure = linked

        hidden = set(legend.get("hidden_channels") or [])
        channel_widgets: dict[str, pn.widgets.Checkbox] = {}
        channel_objects: list[Any] = []
        linked_figure = self._find_figure(str(legend.get("figure_id") or ""))
        channels: tuple[str, ...] = LEGEND_CHANNELS
        if linked_figure is not None:
            channels = self._legend_channels_for(self._effective_figure(linked_figure))
        for channel in channels:
            checkbox = pn.widgets.Checkbox(
                label=LEGEND_CHANNEL_LABELS.get(channel, channel.title()),
                value=channel not in hidden,
                sizing_mode="stretch_width",
            )
            channel_widgets[channel] = checkbox
            channel_objects.append(checkbox)
        self.settings_legend_channels = channel_widgets

        self.settings_legend_delete = None
        self.settings_legend_confirm_delete = None
        self.settings_legend_cancel_delete = None
        if self._legend_delete_confirm_id == legend_id:
            confirm = pn.widgets.Button(
                label="Confirm delete",
                color="danger",
                sizing_mode="stretch_width",
            )
            cancel = pn.widgets.Button(
                label="Cancel",
                color="light",
                sizing_mode="stretch_width",
            )
            confirm.on_click(self._on_confirm_delete_legend)
            cancel.on_click(self._on_cancel_delete_legend)
            self.settings_legend_confirm_delete = confirm
            self.settings_legend_cancel_delete = cancel
            delete_controls: list[Any] = [
                pn.pane.HTML('<p class="td-muted">Delete this legend pane?</p>'),
                confirm,
                cancel,
            ]
        else:
            delete = pn.widgets.Button(
                label="Delete legend",
                color="danger",
                sizing_mode="stretch_width",
            )
            delete.on_click(self._on_request_delete_legend)
            self.settings_legend_delete = delete
            delete_controls = [delete]

        def on_title(event: Any, target: str = legend_id) -> None:
            if self._suspend_settings:
                return
            value = (event.new or "").strip()
            if not value:
                self._set_settings_message("Legend title must not be blank.", error=True)
                return
            self._save_legend(target, title=value)

        def on_figure(event: Any, target: str = legend_id) -> None:
            if self._suspend_settings or not event.new:
                return
            self._save_legend(target, figure_id=event.new)

        def on_channel(event: Any, channel: str, target: str = legend_id) -> None:
            if self._suspend_settings:
                return
            hidden_channels = [
                name for name, widget in self.settings_legend_channels.items() if not widget.value
            ]
            self._save_legend(target, hidden_channels=hidden_channels)

        title.param.watch(on_title, "value")
        linked.param.watch(on_figure, "value")
        for channel, widget in channel_widgets.items():
            widget.param.watch(
                lambda event, name=channel, target=legend_id: on_channel(event, name, target),
                "value",
            )

        objects: list[Any] = [
            self._settings_heading("Legend settings"),
            title,
            linked,
            self._settings_heading("Legend entries"),
            pn.pane.HTML(
                '<p class="td-muted">Uncheck a channel to hide its legend '
                "group. The linked figure always keeps every series.</p>"
            ),
            *channel_objects,
            *delete_controls,
            message,
        ]
        warning = self._catalog_warning()
        if warning is not None:
            objects.insert(0, warning)
        return objects

    def _save_legend(self, legend_id: str, **changes: Any) -> None:
        """Persist a legend-settings edit immediately, then refresh its card."""

        scene_id = self._selected_scene_id
        if scene_id is None:
            return
        try:
            self._state, legend = self.store.mutate(
                lambda data: scenes.update_legend(data, scene_id, legend_id, **changes)
            )
        except (scenes.SceneError, StateError) as exc:
            self._recover(str(exc))
            return

        self._clear_notice()
        card = self._legend_cards.get(legend_id)
        if card is not None:
            card.set_title(self._legend_title(legend))
        if "figure_id" in changes:
            # The linked figure decides which legend channels are available.
            self._fill_settings()
        if "figure_id" in changes or "hidden_channels" in changes:
            self._refresh_legend_chart(legend_id)
        self._set_settings_message("")
        self._publish_change(
            CardChanged(
                scene_id,
                "legend",
                legend_id,
                frozenset(changes),
            )
        )

    @staticmethod
    def _template_setting_widget(field: dict[str, Any], value: Any) -> Any:
        """Build one control for a template's declared setting field."""

        default = field.get("default")
        options = field.get("options") or []
        if options:
            option_map = {str(option): option for option in options}
            current = value if value in option_map.values() else default
            if current not in option_map.values():
                current = next(iter(option_map.values()))
            widget: Any = pn.widgets.Select(
                label=field["label"],
                options=option_map,
                value=current,
                sizing_mode="stretch_width",
            )
        elif isinstance(default, bool):
            current = value if isinstance(value, bool) else default
            widget = pn.widgets.Checkbox(
                label=field["label"],
                value=bool(current),
                sizing_mode="stretch_width",
            )
        elif isinstance(default, (int, float)) and not isinstance(default, bool):
            current = value if isinstance(value, (int, float)) else default
            widget = pn.widgets.FloatInput(
                label=field["label"],
                value=float(current),
                sizing_mode="stretch_width",
            )
        else:
            widget = pn.widgets.TextInput(
                label=field["label"],
                value="" if value is None else str(value),
                sizing_mode="stretch_width",
            )
        if field["description"]:
            widget.description = field["description"]
        return widget

    @staticmethod
    def _settings_heading(label: str) -> pn.pane.HTML:
        return pn.pane.HTML(
            f'<p style="margin:0.5rem 0 0.25rem;font-weight:600;'
            f'color:#1d2433;">{html.escape(label)}</p>'
        )

    @staticmethod
    def _option_value(options: dict[str, str], value: str) -> str:
        """Return a stored value that is still offered, or the first option."""

        return value if value in options.values() else next(iter(options.values()))

    @staticmethod
    def _option_map(rows: list[tuple[str, str]]) -> dict[str, str]:
        """Build ``{label: value}`` options, which is what Panel's Select expects.

        A list of ``(label, value)`` tuples is *not* treated as label/value pairs
        by Panel: the values become the tuples themselves and the value is reset
        to ``None`` on first render. Suffix duplicate labels so every option stays
        addressable.
        """

        options: dict[str, str] = {}
        for label, value in rows:
            candidate = label
            suffix = 2
            while candidate in options:
                candidate = f"{label} ({suffix})"
                suffix += 1
            options[candidate] = value
        return options

    def _set_settings_message(self, message: str, *, error: bool = False) -> None:
        pane = self.settings_message
        if pane is None:
            return
        if not message:
            pane.object = ""
            pane.visible = False
            return
        css = "td-status td-status-error" if error else "td-muted"
        pane.object = f'<p class="{css}">{html.escape(message)}</p>'
        pane.visible = True

    def _on_settings_title_change(self, event: Any, figure_id: str) -> None:
        if self._suspend_settings:
            return
        self._set_draft_field(figure_id, title=(event.new or "").strip())

    def _on_settings_label_change(self, event: Any, field: str, figure_id: str) -> None:
        if self._suspend_settings:
            return
        self._set_draft_field(figure_id, refresh_chart=True, **{field: (event.new or "").strip()})

    def _on_settings_chart_setting_change(self, event: Any, field: str, figure_id: str) -> None:
        if self._suspend_settings:
            return
        stored = self._find_figure(figure_id)
        if stored is None:
            return
        current = dict(
            normalize_chart_settings(self._effective_figure(stored).get("chart_settings"))
        )
        value = event.new
        if field == "title":
            value = (value or "").strip()
        current[field] = value
        self._set_draft_field(
            figure_id,
            refresh_chart=True,
            chart_settings=normalize_chart_settings(current),
        )

    def _on_settings_template_setting_change(
        self, event: Any, field: str, template: str, figure_id: str
    ) -> None:
        if self._suspend_settings:
            return
        stored = self._find_figure(figure_id)
        if stored is None:
            return
        current = dict(self._effective_figure(stored).get("template_settings") or {})
        values = dict(current.get(template) or {})
        declared = {
            item["key"]: item for item in chart_templates.setting_fields(self._catalog, template)
        }
        value = event.new
        if value is None or value == "":
            values.pop(field, None)
        elif field in declared and value == declared[field].get("default"):
            values.pop(field, None)
        else:
            values[field] = value
        if values:
            current[template] = values
        else:
            current.pop(template, None)
        self._set_draft_field(
            figure_id,
            refresh_chart=True,
            template_settings=current,
        )

    def _on_settings_date_change(self, event: Any, field: str, figure_id: str) -> None:
        if self._suspend_settings:
            return
        if isinstance(event.new, datetime):
            value = event.new.date().isoformat()
        elif isinstance(event.new, date):
            value = event.new.isoformat()
        else:
            value = None
        self._set_draft_field(figure_id, refresh_chart=True, **{field: value})

    def _on_settings_template_change(self, event: Any, figure_id: str) -> None:
        if self._suspend_settings:
            return
        stored = self._find_figure(figure_id)
        if stored is None:
            return
        current = self._effective_figure(stored)
        mapping = chart_templates.default_mapping(
            self._catalog, event.new, current=current.get("mappings", {})
        )
        self._set_draft_field(figure_id, template=event.new, mappings=mapping)
        self._fill_settings()
        self._refresh_figure_chart(figure_id)
        self._refresh_linked_legends(figure_id)

    def _on_settings_aggregation_change(self, event: Any, figure_id: str) -> None:
        if self._suspend_settings:
            return
        self._set_draft_field(figure_id, aggregation=event.new, refresh_chart=True)

    def _on_settings_mapping_change(self, event: Any, field: str, figure_id: str) -> None:
        if self._suspend_settings:
            return
        stored = self._find_figure(figure_id)
        if stored is None:
            return
        mappings = dict(self._effective_figure(stored).get("mappings", {}))
        value = event.new
        if value:
            mappings[field] = value
        else:
            mappings.pop(field, None)
        self._set_draft_field(figure_id, refresh_chart=True, mappings=mappings)

    def _validate_publish(self, effective: dict[str, Any]) -> str | None:
        labels = {
            "title": "Title",
            "x_label": "X-label",
            "y_label": "Y-label",
        }
        for field, label in labels.items():
            if not str(effective[field]).strip():
                return f"{label} must not be blank."
        if not str(effective.get("template") or "").strip():
            return "Template must not be blank."
        if effective.get("aggregation") not in AGGREGATIONS:
            allowed = ", ".join(AGGREGATIONS)
            return f"Aggregation must be one of {allowed}."
        try:
            validate_mappings(effective["mappings"])
        except StateError as exc:
            return str(exc)
        try:
            validate_chart_settings(effective.get("chart_settings") or {})
            validate_template_settings(effective.get("template_settings") or {})
        except StateError as exc:
            return str(exc)
        try:
            start, end = validate_figure_date_range(
                effective.get("start_date"), effective.get("end_date")
            )
        except StateError as exc:
            return str(exc)
        if start is not None and end is not None:
            span_days = (date.fromisoformat(end) - date.fromisoformat(start)).days
            if span_days + 1 > self.settings.max_range_days:
                return f"Date range must be at most {self.settings.max_range_days} days."
        return None

    def _on_publish_figure(self, event: Any = None) -> None:
        self._publish_figure()

    def _publish_figure(
        self,
        *,
        force: bool = False,
        scene_id: str | None = None,
        figure_id: str | None = None,
    ) -> None:
        if self._figure_publish_pending and not force:
            return
        target_scene = scene_id if scene_id is not None else self._selected_scene_id
        target_figure = figure_id if figure_id is not None else self._selected_figure_id
        if target_scene is None or target_figure is None:
            return
        draft = self._drafts.get(target_figure)
        if not draft:
            return
        self._figure_publish_pending = True
        publish_button = getattr(self, "settings_publish", None)
        prev_label = getattr(publish_button, "label", None)
        if publish_button is not None:
            setattr(publish_button, "_td_pending", True)
            publish_button.label = "Publishing..."
            publish_button.disabled = True
        try:
            self._publish_figure_inner(force=force, target_scene=target_scene, target_figure=target_figure, draft=draft)
        finally:
            self._figure_publish_pending = False
            if publish_button is not None and getattr(publish_button, "_td_pending", False):
                # _update_publish_button sets the final state on refresh; only
                # restore the pre-pending state when no refresh replaced it.
                if getattr(publish_button, "label", None) == "Publishing...":
                    publish_button.label = prev_label or "Publish"
                    publish_button.disabled = False
                setattr(publish_button, "_td_pending", False)

    def _publish_figure_inner(
        self,
        *,
        force: bool = False,
        target_scene: str,
        target_figure: str,
        draft: dict[str, Any],
    ) -> None:

        if force:
            # Re-read the shared state so the retry validates against the
            # values another session just published.
            self._state = self.store.load()

        scene = scenes.find_scene(self._state, target_scene)
        stored = scenes.find_figure(scene, target_figure) if scene is not None else None
        if stored is None:
            self._drop_draft(target_figure)
            self._notify("This figure was deleted.", error=True)
            self.refresh()
            return

        fields = dict(draft)
        for field in ("title", "x_label", "y_label"):
            if field in fields:
                fields[field] = str(fields[field]).strip()
        if "mappings" in fields:
            try:
                fields["mappings"] = dict(validate_mappings(fields["mappings"]))
            except StateError as exc:
                self._set_settings_message(str(exc), error=True)
                return
        effective = self._effective_figure(stored)

        error = self._validate_publish(effective)
        if error is not None:
            self._set_settings_message(error, error=True)
            return

        baseline = self._draft_baselines.get(target_figure, self._settings_signature(stored))

        def operation(data: dict[str, Any]) -> dict[str, Any]:
            scene_data = scenes.find_scene(data, target_scene)
            figure = (
                scenes.find_figure(scene_data, target_figure) if scene_data is not None else None
            )
            if figure is None:
                raise scenes.FigureNotFound("figure not found")

            if not force:
                current = self._settings_signature(figure)
                watched = (
                    ("title", 0, "Title"),
                    ("x_label", 1, "X-label"),
                    ("y_label", 2, "Y-label"),
                    ("template", 3, "Template"),
                    ("aggregation", 4, "Aggregation"),
                    ("mappings", 5, "Mappings"),
                    ("start_date", 6, "Start date"),
                    ("end_date", 7, "End date"),
                    ("chart_settings", 8, "Chart settings"),
                    ("template_settings", 9, "Template settings"),
                )
                changed = [
                    label
                    for field, index, label in watched
                    if field in fields and current[index] != baseline[index]
                ]
                if changed:
                    raise PublishConflict(
                        "This figure changed on the server (" + ", ".join(changed) + ")."
                    )

            updates: dict[str, Any] = {}
            for field in (
                "title",
                "x_label",
                "y_label",
                "template",
                "aggregation",
                "mappings",
                "chart_settings",
                "template_settings",
                "start_date",
                "end_date",
            ):
                if field in fields:
                    updates[field] = fields[field]
            return scenes.update_figure(data, target_scene, target_figure, **updates)

        try:
            self._state, figure = self.store.mutate(operation)
        except PublishConflict as exc:
            self._open_conflict_modal(target_scene, target_figure, str(exc))
            return
        except scenes.FigureNotFound:
            self._drop_draft(target_figure)
            self._state = self.store.load()
            self._selected_scene_id = self._resolve_scene(target_scene)
            self._selected_figure_id = None
            self._notify("This figure was deleted.", error=True)
            self.refresh()
            return
        except (scenes.SceneError, StateError) as exc:
            self._recover(str(exc))
            return

        self._drop_draft(target_figure)
        card = self._figure_cards.get(target_figure)
        if card is not None:
            card.set_chart(self._render_chart(figure))
        self._refresh_linked_legends(target_figure)
        self._update_figure_indicators()
        self._set_settings_message("")
        self._notify("Published")
        self._publish_change(
            CardChanged(
                target_scene,
                "figure",
                target_figure,
                frozenset({"content"}),
            )
        )

    # -- publish conflict modal --------------------------------------------

    def _build_conflict_modal(self) -> pn.Modal:
        self.conflict_message = pn.pane.HTML("", sizing_mode="stretch_width")
        overwrite = pn.widgets.Button(
            label="Overwrite",
            color="primary",
            sizing_mode="stretch_width",
        )
        overwrite.on_click(self._on_conflict_overwrite)
        revert = pn.widgets.Button(
            label="Revert to server state",
            color="default",
            sizing_mode="stretch_width",
        )
        revert.on_click(self._on_conflict_revert)
        self.conflict_overwrite = overwrite
        self.conflict_revert = revert
        modal = pn.Modal(
            pn.pane.HTML("<h3>Figure changed on the server</h3>"),
            self.conflict_message,
            pn.Row(overwrite, revert, sizing_mode="stretch_width"),
            width=520,
            show_close_button=True,
            background_close=True,
        )
        modal.param.watch(self._on_conflict_close, "open")
        return modal

    def _open_conflict_modal(self, scene_id: str, figure_id: str, message: str) -> None:
        self._pending_publish = (scene_id, figure_id)
        if self.conflict_message is not None:
            self.conflict_message.object = (
                f"<p>{html.escape(message)}</p>"
                "<p>Overwrite your changes, or revert to the published figure?</p>"
            )
        if self.conflict_modal is not None:
            self.conflict_modal.open = True

    def _on_conflict_close(self, event: Any) -> None:
        if not event.new:
            self._pending_publish = None

    def _on_conflict_overwrite(self, event: Any = None) -> None:
        target = self._pending_publish
        self._pending_publish = None
        if self.conflict_modal is not None:
            self.conflict_modal.open = False
        if target is None:
            return
        scene_id, figure_id = target
        self._publish_figure(force=True, scene_id=scene_id, figure_id=figure_id)

    def _on_conflict_revert(self, event: Any = None) -> None:
        target = self._pending_publish
        self._pending_publish = None
        if self.conflict_modal is not None:
            self.conflict_modal.open = False
        if target is None:
            return
        scene_id, figure_id = target
        self._drop_draft(figure_id)
        self._state = self.store.load()
        self._selected_scene_id = self._resolve_scene(scene_id)
        if self._selected_scene_id == scene_id:
            scene = scenes.find_scene(self._state, scene_id)
            found = scenes.find_figure(scene, figure_id) if scene is not None else None
            self._selected_figure_id = figure_id if found is not None else None
        else:
            self._selected_figure_id = None
        self._notify("Reverted to the published figure.")
        self.refresh()

    def _on_request_delete_figure(self, event: Any = None) -> None:
        if self._selected_figure_id is None:
            return
        self._figure_delete_confirm_id = self._selected_figure_id
        self._fill_settings()

    def _on_cancel_delete_figure(self, event: Any = None) -> None:
        self._figure_delete_confirm_id = None
        self._fill_settings()

    def _on_confirm_delete_figure(self, event: Any = None) -> None:
        self.delete_selected_figure()

    def delete_selected_figure(self) -> None:
        if self._figure_delete_pending:
            return
        scene_id = self._selected_scene_id
        figure_id = self._selected_figure_id
        if scene_id is None or figure_id is None:
            return
        self._figure_delete_pending = True
        try:
            try:
                self._state, _ = self.store.mutate(
                    lambda data: scenes.delete_figure(data, scene_id, figure_id)
                )
            except (scenes.SceneError, StateError) as exc:
                self._recover(str(exc))
                return

            self._selected_figure_id = None
            self._selected_legend_id = None
            self._figure_delete_confirm_id = None
            self._drop_draft(figure_id)
            self._clear_notice()
            self._notify(f"Figure deleted ({figure_id[:8]}).", error=False)
            self._publish_change(CardChanged(scene_id, "figure", figure_id, frozenset({"deleted"})))
            self.refresh()
        finally:
            self._figure_delete_pending = False

    def _on_request_delete_legend(self, event: Any = None) -> None:
        if self._selected_legend_id is None:
            return
        self._legend_delete_confirm_id = self._selected_legend_id
        self._fill_settings()

    def _on_cancel_delete_legend(self, event: Any = None) -> None:
        self._legend_delete_confirm_id = None
        self._fill_settings()

    def _on_confirm_delete_legend(self, event: Any = None) -> None:
        self.delete_selected_legend()

    def delete_selected_legend(self) -> None:
        scene_id = self._selected_scene_id
        legend_id = self._selected_legend_id
        if scene_id is None or legend_id is None:
            return

        try:
            self._state, _ = self.store.mutate(
                lambda data: scenes.delete_legend(data, scene_id, legend_id)
            )
        except (scenes.SceneError, StateError) as exc:
            self._recover(str(exc))
            return

        self._selected_legend_id = None
        self._legend_delete_confirm_id = None
        self._clear_notice()
        self._publish_change(CardChanged(scene_id, "legend", legend_id, frozenset({"deleted"})))
        self.refresh()
