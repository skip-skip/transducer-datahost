"""Grid canvas components for the Panel scene workspace.

``SceneGrid`` extends Panel's ``GridStack`` with four additions:

- the figure ribbon is the only drag handle;
- a tool selector (``figure``, ``legend``, ``lock``) that decides what painting
  empty cells creates and whether the layout is frozen;
- painting empty cells reports the painted span and its kind back to Python
  through a string parameter, so the shell can create the right pane there.

``FigureCard`` and ``LegendCard`` are the Panel views placed in each grid cell.
Their ribbon button is both the selection control and the drag handle.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping
from html import escape
from typing import Any

import panel as pn
import param

from .state import (
    GRID_COLUMNS,
    GRID_ROW_HEIGHT,
    GRID_ROWS,
    MIN_FIGURE_HEIGHT,
    MIN_FIGURE_WIDTH,
)

GRID_BACKGROUND = "#f7f8fa"
GRID_LINE = "#e2e6ec"

# GridStack skips its resize callback on mouse moves that stay inside one cell
# (`_dragOrResize` returns early when the rounded w/h are unchanged). On those
# moves DDResizable's raw-pixel inline width/height still reach the card, and a
# stretch_both chart reflows to the pointer instead of the cell grid. An author
# stylesheet `!important` rule beats a non-important inline declaration, and
# keying the rules on the gs-w/gs-h attributes GridStack writes at each cell
# crossing makes the box snap on its own. Keep one rule per legal span.
_SNAP_WIDTH_CSS = "\n".join(
    f'.grid-stack > .grid-stack-item[gs-w="{w}"] '
    f"{{ width: {(w * 100) / GRID_COLUMNS}% !important; }}"
    for w in range(1, GRID_COLUMNS + 1)
)
_SNAP_HEIGHT_CSS = "\n".join(
    f'.grid-stack > .grid-stack-item[gs-h="{h}"] '
    f"{{ height: {h * GRID_ROW_HEIGHT}px !important; }}"
    for h in range(1, GRID_ROWS + 1)
)

GRID_CSS = """
.figure-card {
  background: #fff;
  border: 1px solid #d8dde6;
  border-radius: 0.35rem;
  overflow: hidden;
}
.figure-card.figure-selected {
  border-color: #1f6feb;
  box-shadow: 0 0 0 2px rgba(31, 111, 235, 0.18);
}
.figure-card.figure-unpublished {
  border-color: #d4a017;
}
.figure-card.figure-unpublished.figure-selected {
  border-color: #e8710a;
  box-shadow: 0 0 0 2px rgba(232, 113, 10, 0.22);
}
.figure-ribbon.bk-btn {
  width: 100%;
  margin: 0;
  text-align: left;
  border: 0;
  border-radius: 0;
  background: #eef2f7;
  font-weight: 600;
  cursor: move;
}
.legend-card {
  background: #fff;
  border: 1px solid #d8dde6;
  border-radius: 0.35rem;
  overflow: hidden;
}
.legend-card.legend-selected {
  border-color: #1f6feb;
  box-shadow: 0 0 0 2px rgba(31, 111, 235, 0.18);
}
.legend-chart-placeholder {
  display: flex;
  align-items: center;
  justify-content: center;
  height: 100%;
  color: #5b6472;
}
.legend-chart-error { color: #b42318; }
.figure-chart-placeholder {
  display: flex;
  align-items: center;
  justify-content: center;
  height: 100%;
  color: #5b6472;
}
.figure-chart-placeholder svg { width: 100%; height: 100%; }
.figure-chart-error { color: #b42318; }
""" + f"""
:host(.scene-grid) {{ background: {GRID_BACKGROUND}; }}
.grid-stack {{
  background-color: {GRID_BACKGROUND};
  background-image:
    linear-gradient(to right, {GRID_LINE} 1px, transparent 1px),
    linear-gradient(to bottom, {GRID_LINE} 1px, transparent 1px);
  /* The canvas has a fixed point size. The render script publishes the cell
     size GridStack actually snapped to, so the lines stay on cell edges; the
     values below are only fallbacks for the first paint. */
  background-size:
    var(--td-cell-width, calc(100% / {GRID_COLUMNS}))
    var(--td-cell-height, {GRID_ROW_HEIGHT}px);
  box-shadow: inset -1px -1px 0 {GRID_LINE};
}}
/* GridStack normally sizes the content wrapper from the stylesheet it
   generates at init. Pin it to the item here so the card keeps filling its
   cell even if that stylesheet is discarded by a re-render. */
.grid-stack > .grid-stack-item > .grid-stack-item-content {{
  top: 0;
  right: 0;
  bottom: 0;
  left: 0;
}}
/* Pin each card to its cell span. GridStack writes gs-w/gs-h on every cell
   crossing but skips its resize callback between crossings, so on those moves
   only DDResizable's raw inline pixels change. An author !important rule beats
   that inline declaration, keeping the chart's ResizeObserver on cell sizes. */
{_SNAP_WIDTH_CSS}
{_SNAP_HEIGHT_CSS}
.grid-stack.td-mode-edit {{ cursor: crosshair; user-select: none; }}
.grid-stack.td-mode-edit .grid-stack-item {{ cursor: default; }}
.grid-stack.td-mode-lock .grid-stack-item {{ cursor: default; }}
.grid-stack.td-mode-lock .figure-ribbon {{ cursor: default; }}
.grid-stack > .td-paint {{
  position: absolute;
  z-index: 0;
  display: none;
  box-sizing: border-box;
  border: 2px dashed #1f6feb;
  border-radius: 0.25rem;
  background: rgba(31, 111, 235, 0.14);
  pointer-events: none;
}}
.grid-stack > .td-pending-figure {{
  position: absolute;
  z-index: 1;
  display: none;
  flex-direction: column;
  box-sizing: border-box;
  overflow: hidden;
  border: 1px solid #1f6feb;
  border-radius: 0.35rem;
  background: #fff;
  box-shadow: 0 0 0 2px rgba(31, 111, 235, 0.18);
  pointer-events: none;
  animation: td-pending-pulse 1.4s ease-in-out infinite;
}}
.grid-stack > .td-pending-figure .td-pending-ribbon {{
  flex: 0 0 2rem;
  border-bottom: 1px solid #d8dde6;
  background: #eef2f7;
}}
.grid-stack > .td-pending-figure .td-pending-body {{
  display: flex;
  flex: 1 1 auto;
  align-items: center;
  justify-content: center;
  color: #5b6472;
  font-size: 0.85rem;
}}
@keyframes td-pending-pulse {{
  0%, 100% {{ box-shadow: 0 0 0 2px rgba(31, 111, 235, 0.18); }}
  50% {{ box-shadow: 0 0 0 4px rgba(31, 111, 235, 0.08); }}
}}
"""


def chart_placeholder(
    message: str, *, error: bool = False, kind: str = "figure"
) -> pn.pane.HTML:
    """Return the inline message shown while a chart is empty or unavailable."""

    css = f"{kind}-chart-placeholder"
    if error:
        css += f" {kind}-chart-error"
    return pn.pane.HTML(
        f'<div class="{css}">{escape(message)}</div>',
        sizing_mode="stretch_both",
    )


def empty_chart_placeholder(
    figure: dict[str, Any], start: str, end: str
) -> pn.pane.HTML:
    """Return a chart-shaped figure frame for a range with no rows.

    This keeps the empty state visually consistent with a rendered chart while
    preserving the API's ``204`` no-data contract.
    """

    title = escape(str(figure.get("title") or "Untitled figure"))
    x_label = escape(str(figure.get("x_label") or "Time"))
    y_label = escape(str(figure.get("y_label") or "Value"))
    window = escape(f"{start} → {end}")
    grid = "".join(
        f'<line x1="70" y1="{y}" x2="870" y2="{y}" />'
        for y in (70, 110, 150, 190, 230)
    )
    svg = f"""
<svg viewBox="0 0 900 300" preserveAspectRatio="none" role="img"
     aria-label="No data in range">
  <rect x="0" y="0" width="900" height="300" fill="#ffffff" />
  <g stroke="#e6eaf0" stroke-width="1">{grid}</g>
  <line x1="70" y1="30" x2="70" y2="250" stroke="#9aa3b2" stroke-width="1" />
  <line x1="70" y1="250" x2="870" y2="250" stroke="#9aa3b2" stroke-width="1" />
  <text x="450" y="24" text-anchor="middle" font-size="15"
        font-family="sans-serif" font-weight="600" fill="#1d2433">{title}</text>
  <text x="470" y="135" text-anchor="middle" font-size="18"
        font-family="sans-serif" fill="#5b6472">No data in range</text>
  <text x="470" y="160" text-anchor="middle" font-size="12"
        font-family="sans-serif" fill="#7a8494">{window}</text>
  <text x="470" y="282" text-anchor="middle" font-size="12"
        font-family="sans-serif" fill="#5b6472">{x_label}</text>
  <text transform="translate(20 140) rotate(-90)" text-anchor="middle"
        font-size="12" font-family="sans-serif" fill="#5b6472">{y_label}</text>
</svg>
"""
    return pn.pane.HTML(
        f'<div class="figure-chart-placeholder">{svg}</div>',
        sizing_mode="stretch_both",
    )


class FigureCard(pn.Column):
    """A figure ribbon plus chart area, rendered inside one grid cell."""

    def __init__(
        self,
        figure: dict[str, Any],
        on_select: Callable[[str], None],
        chart: Any | None = None,
    ) -> None:
        ribbon = pn.widgets.Button(
            label=figure["title"],
            color="light",
            css_classes=["figure-ribbon"],
            sizing_mode="stretch_width",
            margin=(0, 0, 0, 0),
        )
        body = chart if chart is not None else chart_placeholder("Loading chart…")
        super().__init__(
            ribbon,
            body,
            css_classes=["figure-card"],
            sizing_mode="stretch_both",
            margin=(0, 0, 0, 0),
        )

        self.figure_id: str = figure["id"]
        self.ribbon = ribbon
        self.chart = body
        self._selected = False
        self._unpublished = False

        def handler(event: Any) -> None:
            on_select(self.figure_id)

        ribbon.on_click(handler)
        self._apply_classes()

    def set_locked(self, locked: bool) -> None:
        self.ribbon.disabled = locked

    def set_selected(self, selected: bool) -> None:
        self._selected = selected
        self._apply_classes()

    def set_unpublished(self, unpublished: bool) -> None:
        self._unpublished = unpublished
        self._apply_classes()

    def _apply_classes(self) -> None:
        classes = ["figure-card"]
        if self._unpublished:
            classes.append("figure-unpublished")
        if self._selected:
            classes.append("figure-selected")
        self.css_classes = classes

    def set_title(self, title: str) -> None:
        self.ribbon.label = title

    def set_chart(self, chart: Any) -> None:
        self.objects = [self.ribbon, chart]
        self.chart = chart


class LegendCard(pn.Column):
    """A legend ribbon plus legend image, rendered inside one grid cell."""

    def __init__(
        self,
        legend: dict[str, Any],
        on_select: Callable[[str], None],
        chart: Any | None = None,
    ) -> None:
        ribbon = pn.widgets.Button(
            label=legend["title"],
            color="light",
            css_classes=["figure-ribbon", "legend-ribbon"],
            sizing_mode="stretch_width",
            margin=(0, 0, 0, 0),
        )
        body = (
            chart
            if chart is not None
            else chart_placeholder("Loading legend…", kind="legend")
        )
        super().__init__(
            ribbon,
            body,
            css_classes=["legend-card"],
            sizing_mode="stretch_both",
            margin=(0, 0, 0, 0),
        )

        self.legend_id: str = legend["id"]
        self.ribbon = ribbon
        self.chart = body
        self._selected = False

        def handler(event: Any) -> None:
            on_select(self.legend_id)

        ribbon.on_click(handler)
        self._apply_classes()

    def set_locked(self, locked: bool) -> None:
        self.ribbon.disabled = locked

    def set_selected(self, selected: bool) -> None:
        self._selected = selected
        self._apply_classes()

    def _apply_classes(self) -> None:
        classes = ["legend-card"]
        if self._selected:
            classes.append("legend-selected")
        self.css_classes = classes

    def set_title(self, title: str) -> None:
        self.ribbon.label = title

    def set_chart(self, chart: Any) -> None:
        self.objects = [self.ribbon, chart]
        self.chart = chart


class SceneGrid(pn.layout.GridStack):
    """GridStack with ribbon-only dragging and figure/legend painting tools."""

    tool: param.Selector = param.Selector(
        default="figure",
        objects=["figure", "legend", "lock"],
        doc="What painting empty cells creates, or whether the layout is locked.",
    )

    locked = param.Boolean(
        default=False,
        doc="Freeze moving, resizing, painting, and figure selection.",
    )

    figure_span = param.String(
        default="",
        doc=(
            "JSON span and kind painted on empty cells, consumed once by the "
            "shell."
        ),
    )

    remote_layout = param.String(
        default="",
        doc=(
            "JSON patch of card positions applied by another session. The "
            "sequence lets repeated identical layouts still move the browser."
        ),
    )

    @param.depends("tool", watch=True)
    def _sync_tool(self) -> None:
        self.locked = self.tool == "lock"

    min_figure_width = param.Integer(
        default=MIN_FIGURE_WIDTH, bounds=(1, None), doc="Minimum figure width."
    )
    min_figure_height = param.Integer(
        default=MIN_FIGURE_HEIGHT, bounds=(1, None), doc="Minimum figure height."
    )

    cell_height = param.Integer(
        default=GRID_ROW_HEIGHT,
        bounds=(1, None),
        doc=(
            "Fixed pixel height of one grid row. The client uses this value "
            "instead of measuring the element, which is zero-sized while a "
            "re-render is still being laid out."
        ),
    )

    _template = """
    {% set cols = ncols or 12 %}
    {% set rows = nrows or 6 %}
    <div id="grid" class="grid-stack"
         data-cell-height="{{ cell_height }}"
         style="width: 100%; height: 100%">
    {% for key, obj in objects.items() %}
      {% set x0 = key[1] or 0 %}
      {% set y0 = key[0] or 0 %}
      {% set w = (key[3] or cols) - x0 %}
      {% set h = (key[2] or rows) - y0 %}
      <div data-id="{{ id(obj) }}" class="grid-stack-item"
           gs-h="{{ h }}" gs-w="{{ w }}" gs-y="{{ y0 }}" gs-x="{{ x0 }}"
           gs-min-w="{{ min_figure_width }}" gs-min-h="{{ min_figure_height }}"
           style="position: absolute;
                  left: {{ (x0 * 100) / cols }}%;
                  width: {{ (w * 100) / cols }}%;
                  top: {{ y0 * cell_height }}px;
                  height: {{ h * cell_height }}px;">
        <div id="content" class="grid-stack-item-content">${obj}</div>
      </div>
    {% endfor %}
    </div>
    """

    _scripts = {
        **pn.layout.GridStack._scripts,
        "render": """
        // The row height is a server constant, also written onto the element
        // so it does not depend on the data model arriving before the script.
        // Never measure the element here: on a re-render the new element has
        // not been laid out yet, and a zero measurement makes GridStack drop
        // its geometry rules.
        const row_height = Number(
          grid.getAttribute('data-cell-height') || data.cell_height
        )
        state.cell_height = row_height
        const options = {
          column: data.ncols,
          disableResize: !data.allow_resize,
          disableDrag: !data.allow_drag,
          float: true,
          margin: 0
        }
        if (data.nrows) {
          options.row = data.nrows
        }
        if (Number.isFinite(row_height) && row_height > 0) {
          options.cellHeight = row_height
        }
        if (state.cell_resize_observer) {
          state.cell_resize_observer.disconnect();
        }
        if (state.pending_timeout) {
          clearTimeout(state.pending_timeout);
          state.pending_timeout = null;
        }
        if (state.gridstack && state.gridstack.el && state.gridstack.el !== grid) {
          try {
            state.gridstack.destroy(false);
          } catch (error) {
            // The previous instance may already be gone.
          }
        }
        const gridstack = GridStack.init(options, grid);

        function enforce_cell_height() {
          if (!gridstack.opts) {
            return;
          }
          const target = Number(state.cell_height);
          if (!Number.isFinite(target) || target <= 0) {
            return;
          }
          // Compare the configured value, not getCellHeight(): when
          // opts.cellHeight is 0 that method measures the first item instead
          // of reporting the zero, so the missing stylesheet would go
          // unnoticed.
          if (
            gridstack.opts.cellHeight !== target ||
            gridstack.opts.cellHeightUnit !== 'px'
          ) {
            gridstack.cellHeight(target);
          }
        }
        enforce_cell_height();
        // GridStack positions items through a per-instance stylesheet that is
        // recreated by every GridStack.init(). Panel discards the element that
        // holds it on a re-render, which leaves the items without top/height
        // (and left/width) until GridStack runs again. Inline geometry is part
        // of the rendered HTML, so it survives that re-render; mirror the
        // current node layout back onto the items after any layout change.
        function sync_item_geometry(keep) {
          if (!gridstack.el) {
            return;
          }
          const cols = data.ncols || 1;
          const height = Number(state.cell_height);
          if (!Number.isFinite(height) || height <= 0) {
            return;
          }
          const active = (keep && keep.closest)
            ? keep.closest('.grid-stack-item')
            : keep;
          for (const el of gridstack.getGridItems()) {
            // During a drag the card under the pointer belongs to GridStack's
            // drag helper, so writing its geometry here would fight it.
            // Resizes pass no `keep`: the resized card is snapped like the rest
            // so its chart image reflows to cell geometry, not raw mouse pixels.
            if (el === active) {
              continue;
            }
            const node = el.gridstackNode;
            if (!node) {
              continue;
            }
            el.style.position = 'absolute';
            el.style.left = `${(node.x * 100) / cols}%`;
            el.style.width = `${(node.w * 100) / cols}%`;
            el.style.top = `${node.y * height}px`;
            el.style.height = `${node.h * height}px`;
          }
        }
        // Paint the cell grid from the geometry GridStack is using. Row heights
        // are pixels and column widths are percentages, so measuring both keeps
        // the background on the same snapping intervals as the figures.
        function sync_cell_size() {
          if (!gridstack.el || !gridstack.opts) {
            return;
          }
          enforce_cell_height();
          sync_item_geometry();
          const cell_width = gridstack.cellWidth();
          const cell_height = gridstack.getCellHeight();
          if (Number.isFinite(cell_width) && cell_width > 0) {
            grid.style.setProperty('--td-cell-width', `${cell_width}px`);
          }
          if (Number.isFinite(cell_height) && cell_height > 0) {
            grid.style.setProperty('--td-cell-height', `${cell_height}px`);
          }
        }

        // Panel renders each card's contents into the card's shadow root, and
        // a shadow root is invisible to ``querySelector``. GridStack resolves
        // its ``handle`` option with ``querySelector`` and silently falls back
        // to the whole item when the handle is missing, so ``handle:
        // '.figure-ribbon'`` never matched and every card dragged from
        // anywhere. Find the ribbon across shadow roots and point the item's
        // drag helper at it instead, so only the header bar starts a drag.
        function find_ribbon(root) {
          const direct = root.querySelector('.figure-ribbon');
          if (direct) {
            return direct;
          }
          for (const element of root.querySelectorAll('*')) {
            if (element.shadowRoot) {
              const nested = find_ribbon(element.shadowRoot);
              if (nested) {
                return nested;
              }
            }
          }
          return null;
        }
        function is_ribbon(element) {
          return !!(
            element &&
            element.classList &&
            element.classList.contains('figure-ribbon')
          );
        }
        // GridStack ignores a mousedown whose target is a form control so
        // widget clicks keep working. The ribbon is itself a Button, so its
        // mousedown target is always a ``button`` and the drag helper would
        // never start. Re-target a copy of the event at the grid item and
        // hand it to the same handler GridStack installed on the handle.
        function allow_ribbon_drag(item, ribbon) {
          if (!ribbon || ribbon.tdRibbonDrag) {
            return;
          }
          ribbon.addEventListener('mousedown', (event) => {
            if (event.button !== 0) {
              return;
            }
            const helper = item.ddElement && item.ddElement.ddDraggable;
            const target = event.target;
            if (
              !helper ||
              helper.disabled !== false ||
              helper.dragEl !== ribbon ||
              typeof helper._mouseDown !== 'function' ||
              !target ||
              !target.closest ||
              !target.closest(
                'button, input, textarea, select, option,' +
                ' [contenteditable="true"]'
              )
            ) {
              return;
            }
            const retargeted = new Proxy(event, {
              get(object, property) {
                if (property === 'target') {
                  return item;
                }
                const value = Reflect.get(object, property, object);
                return typeof value === 'function'
                  ? value.bind(object)
                  : value;
              }
            });
            helper._mouseDown(retargeted);
          }, true);
          ribbon.tdRibbonDrag = true;
        }
        function bind_drag_handle(item) {
          const node = item.gridstackNode;
          if (!node || node._moving || state.dragging || state.resizing) {
            return;
          }
          const helper = item.ddElement && item.ddElement.ddDraggable;
          if (!helper) {
            return;
          }
          const ribbon = find_ribbon(item);
          if (!ribbon) {
            return;
          }
          if (is_ribbon(helper.dragEl) && helper.dragEl.isConnected) {
            allow_ribbon_drag(item, helper.dragEl);
            return;
          }
          // A disabled helper has no listeners to move, and enabling it here
          // would thaw a locked grid. ``disable`` has to run before the swap:
          // it detaches the mousedown listener from the current drag element.
          const frozen = helper.disabled !== false;
          if (!frozen) {
            helper.disable();
          }
          helper.dragEl = ribbon;
          allow_ribbon_drag(item, ribbon);
          if (!frozen) {
            helper.enable();
          }
        }
        function observe_card(host) {
          if (!host || host.tdDragObserver || !host.shadowRoot) {
            return;
          }
          // The ribbon is rendered into the card's own shadow root, so card
          // mutations are invisible to the observer on ``grid``.
          const observer = new MutationObserver(() => bind_drag_handles());
          observer.observe(host.shadowRoot, {childList: true, subtree: true});
          host.tdDragObserver = observer;
        }
        function bind_drag_handles() {
          if (!gridstack.el) {
            return;
          }
          for (const item of gridstack.getGridItems()) {
            bind_drag_handle(item);
            for (const host of item.querySelectorAll('.figure-card, .legend-card')) {
              observe_card(host);
            }
          }
        }
        state.bind_drag_handles = bind_drag_handles;

        const paint = document.createElement('div');
        paint.className = 'td-paint';
        grid.prepend(paint);

        const pendingCard = document.createElement('div');
        pendingCard.className = 'td-pending-figure';
        pendingCard.innerHTML =
          '<div class="td-pending-ribbon"></div>' +
          '<div class="td-pending-body">Creating figure&hellip;</div>';
        const pendingBody = pendingCard.querySelector('.td-pending-body');
        grid.prepend(pendingCard);

        let paintAnchor = null;
        let paintRect = null;
        let painting = false;
        let pending = false;
        let pendingRect = null;

        function cell_from_event(event) {
          const cell = gridstack.getCellFromPixel(
            {left: event.pageX, top: event.pageY}, true
          );
          if (!cell || !Number.isFinite(cell.x) || !Number.isFinite(cell.y)) {
            return null;
          }
          if (cell.x < 0 || cell.x >= data.ncols) {
            return null;
          }
          if (cell.y < 0 || cell.y >= data.nrows) {
            return null;
          }
          return {x: cell.x, y: cell.y};
        }

        function area_is_free(x, y, w, h) {
          if (x < 0 || y < 0 || x + w > data.ncols || y + h > data.nrows) {
            return false;
          }
          return gridstack.isAreaEmpty(x, y, w, h);
        }

        function minimum_rect(cell) {
          const w = data.min_figure_width;
          const h = data.min_figure_height;
          if (cell.x + w > data.ncols || cell.y + h > data.nrows) {
            return null;
          }
          return area_is_free(cell.x, cell.y, w, h)
            ? {x: cell.x, y: cell.y, w: w, h: h}
            : null;
        }

        function grow_rect(anchor, cursor) {
          let rect = minimum_rect(anchor);
          if (!rect) {
            return null;
          }
          const desired_w = Math.max(
            data.min_figure_width, Math.abs(cursor.x - anchor.x) + 1
          );
          const desired_h = Math.max(
            data.min_figure_height, Math.abs(cursor.y - anchor.y) + 1
          );
          const grow_left = cursor.x < anchor.x;
          const grow_up = cursor.y < anchor.y;
          while (rect.w < desired_w) {
            const candidate = grow_left
              ? {x: rect.x - 1, y: rect.y, w: rect.w + 1, h: rect.h}
              : {x: rect.x, y: rect.y, w: rect.w + 1, h: rect.h};
            if (!area_is_free(candidate.x, candidate.y, candidate.w, candidate.h)) {
              break;
            }
            rect = candidate;
          }
          while (rect.h < desired_h) {
            const candidate = grow_up
              ? {x: rect.x, y: rect.y - 1, w: rect.w, h: rect.h + 1}
              : {x: rect.x, y: rect.y, w: rect.w, h: rect.h + 1};
            if (!area_is_free(candidate.x, candidate.y, candidate.w, candidate.h)) {
              break;
            }
            rect = candidate;
          }
          return rect;
        }

        function show_paint(rect) {
          if (!rect) {
            paint.style.display = 'none';
            paintRect = null;
            return;
          }
          paintRect = rect;
          const cell_width = gridstack.cellWidth();
          const cell_height = gridstack.getCellHeight();
          paint.style.left = `${rect.x * cell_width}px`;
          paint.style.top = `${rect.y * cell_height}px`;
          paint.style.width = `${rect.w * cell_width}px`;
          paint.style.height = `${rect.h * cell_height}px`;
          paint.style.display = 'block';
        }

        function clear_paint() {
          paint.style.display = 'none';
          paintRect = null;
          paintAnchor = null;
          painting = false;
        }

        function show_pending(rect) {
          if (!rect) {
            pendingCard.style.display = 'none';
            pendingRect = null;
            return;
          }
          pendingRect = rect;
          const cell_width = gridstack.cellWidth();
          const cell_height = gridstack.getCellHeight();
          pendingCard.style.left = `${rect.x * cell_width}px`;
          pendingCard.style.top = `${rect.y * cell_height}px`;
          pendingCard.style.width = `${rect.w * cell_width}px`;
          pendingCard.style.height = `${rect.h * cell_height}px`;
          pendingCard.style.display = 'flex';
        }

        function clear_pending() {
          pending = false;
          pendingRect = null;
          pendingCard.style.display = 'none';
          if (state.pending_timeout) {
            clearTimeout(state.pending_timeout);
            state.pending_timeout = null;
          }
        }

        function arm_pending_timeout() {
          if (state.pending_timeout) {
            clearTimeout(state.pending_timeout);
          }
          state.pending_timeout = setTimeout(() => {
            if (pending) {
              clear_pending();
            }
          }, 15000);
        }

        state.sync_cell_size = sync_cell_size;
        state.sync_item_geometry = sync_item_geometry;
        state.enforce_cell_height = enforce_cell_height;
        sync_cell_size();
        sync_item_geometry();
        if (typeof ResizeObserver !== 'undefined') {
          if (state.cell_resize_observer) {
            state.cell_resize_observer.disconnect();
          }
          state.cell_resize_observer = new ResizeObserver(() => {
            sync_cell_size();
            if (paintRect) {
              show_paint(paintRect);
            }
            if (pendingRect) {
              show_pending(pendingRect);
            }
          });
          state.cell_resize_observer.observe(grid);
        }

        function apply_lock(locked) {
          gridstack.enableMove(!locked);
          gridstack.enableResize(!locked);
          grid.classList.toggle('td-mode-edit', !locked);
          grid.classList.toggle('td-mode-lock', locked);
          if (locked) {
            clear_paint();
            clear_pending();
          }
        }
        state.apply_lock = apply_lock;
        apply_lock(data.locked);
        bind_drag_handles();

        grid.addEventListener('pointerdown', (event) => {
          if (data.locked || pending || event.button !== 0) {
            return;
          }
          if (event.target.closest('.grid-stack-item')) {
            return;
          }
          const cell = cell_from_event(event);
          if (!cell) {
            return;
          }
          const rect = minimum_rect(cell);
          if (!rect) {
            return;
          }
          paintAnchor = cell;
          painting = true;
          show_paint(rect);
          event.preventDefault();
          if (grid.setPointerCapture) {
            grid.setPointerCapture(event.pointerId);
          }
        });

        grid.addEventListener('pointermove', (event) => {
          if (data.locked || pending) {
            return;
          }
          if (painting && paintAnchor) {
            const cell = cell_from_event(event);
            if (cell) {
              show_paint(grow_rect(paintAnchor, cell));
            }
            return;
          }
          if (event.target.closest('.grid-stack-item')) {
            show_paint(null);
            return;
          }
          const cell = cell_from_event(event);
          show_paint(cell ? minimum_rect(cell) : null);
        });

        grid.addEventListener('pointerup', (event) => {
          if (!painting) {
            return;
          }
          const rect = paintRect;
          painting = false;
          paintAnchor = null;
          clear_paint();
          if (rect) {
            const kind = data.tool === 'legend' ? 'legend' : 'figure';
            pending = true;
            pendingBody.textContent = kind === 'legend'
              ? 'Creating legend\\u2026'
              : 'Creating figure\\u2026';
            show_pending(rect);
            arm_pending_timeout();
            data.figure_span = JSON.stringify({
              kind: kind,
              x: rect.x, y: rect.y, w: rect.w, h: rect.h, n: Date.now()
            });
          }
          if (grid.releasePointerCapture) {
            try {
              grid.releasePointerCapture(event.pointerId);
            } catch (error) {
              // The pointer may already be released.
            }
          }
        });

        grid.addEventListener('pointercancel', () => {
          if (!pending) {
            clear_paint();
          }
        });

        grid.addEventListener('pointerleave', () => {
          if (!painting && !pending) {
            clear_paint();
          }
        });

        if (typeof MutationObserver !== 'undefined') {
          const figureObserver = new MutationObserver((mutations) => {
            let addedItem = false;
            for (const mutation of mutations) {
              for (const node of mutation.addedNodes) {
                if (
                  node.nodeType === 1 &&
                  node.classList.contains('grid-stack-item') &&
                  node.hasAttribute('data-id')
                ) {
                  addedItem = true;
                  break;
                }
              }
              if (addedItem) {
                break;
              }
            }
            // Cards and their ribbons arrive after GridStack has bound the
            // item's drag helper, so re-bind the header as the drag surface as
            // soon as they show up.
            bind_drag_handles();
            if (pending && addedItem) {
              clear_pending();
            }
          });
          figureObserver.observe(grid, {childList: true, subtree: true});
        }
        function sync_state(load=false) {
          const items = []
          for (const node of gridstack.engine.nodes) {
            items.push({
              id: node.el.getAttribute('data-id'),
              x0: node.x, y0: node.y,
              x1: node.x+node.w, y1: node.y+node.h
            })
          }
          // A re-render can run this before the new grid has picked up its
          // items. Publishing an empty snapshot would make the server clear
          // the stored layout, so only send a complete one.
          if (items.length !== gridstack.getGridItems().length) {
            return
          }
          data.state = items
        }
        function settle_resize() {
          // GridStack fires 'resizestop' from inside its resize helper's stop
          // callback, then DDResizable._cleanHelper() restores the inline
          // width/height/left/top captured when the resize began. Re-apply the
          // snapped node geometry after that cleanup so the box returns to the
          // cell boundaries the chart has been tracking throughout the drag.
          const settle = () => {
            if (
              state.gridstack !== gridstack ||
              !gridstack.el ||
              !gridstack.el.isConnected
            ) {
              return;
            }
            sync_item_geometry();
            view.invalidate_layout();
          };
          if (typeof queueMicrotask === 'function') {
            queueMicrotask(settle);
          } else {
            setTimeout(settle, 0);
          }
        }
        // Follow the engine live while a card is being dragged or resized so
        // the cards reflow around it. The inline geometry is never removed: it
        // is the only geometry that survives a re-render, so handing it back to
        // GridStack's generated stylesheet would blank the cards whenever that
        // stylesheet is missing. Drags skip the active card so the drag helper
        // can place it freely. Resizes snap the active card too; the stylesheet
        // rules keyed on gs-w/gs-h hold the box between cell crossings.
        state.dragging = false
        state.resizing = false
        // The gesture flags live on the move callbacks rather than
        // dragstart/resizestart: those start handlers are deliberately unused
        // here because clearing item geometry on them blanked the canvas.
        gridstack.on('drag', (event, el) => {
          state.dragging = true
          sync_item_geometry(el || event.target)
        })
        gridstack.on('resize', () => {
          state.resizing = true
          sync_item_geometry()
          // GridStack only emits this when the snapped span changes, which is
          // exactly when the stretched chart image needs to be re-measured.
          view.invalidate_layout()
        })
        gridstack.on('change', (event, nodes) => {
          sync_item_geometry()
        })
        gridstack.on('dragstop', (event, el) => {
          state.dragging = false
          sync_item_geometry()
          sync_state()
        })
        gridstack.on('resizestop', (event, el) => {
          state.resizing = false
          sync_item_geometry()
          sync_state()
          settle_resize()
        })
        sync_state()
        state.gridstack = gridstack
        state.init = false
        """,
        "after_layout": """
        if (!state.gridstack) {
          return
        }
        state.gridstack.opts.row = data.nrows
        if (state.enforce_cell_height) {
          state.enforce_cell_height()
        }
        if (!state.init) {
          state.init = true
          view.invalidate_layout()
        }
        state.gridstack.engine._notify()
        if (state.sync_cell_size) {
          state.sync_cell_size()
        }
        if (state.sync_item_geometry) {
          state.sync_item_geometry()
        }
        if (state.bind_drag_handles) {
          state.bind_drag_handles()
        }
        """,
        "nrows": """
        if (!state.gridstack) {
          return
        }
        state.gridstack.opts.row = data.nrows
        const el = state.gridstack.el
        const raw = el && el.getAttribute('data-cell-height')
        const target = Number(raw || data.cell_height || state.cell_height)
        if (Number.isFinite(target) && target > 0) {
          state.cell_height = target
          state.gridstack.cellHeight(target)
        }
        if (state.sync_item_geometry) {
          state.sync_item_geometry()
        }
        """,
        "locked": """
        if (state.apply_lock) {
          state.apply_lock(data.locked)
        }
        // Locking rebuilds the drag helpers, so re-apply the ribbon handle.
        if (state.bind_drag_handles) {
          state.bind_drag_handles()
        }
        """,
        "remote_layout": """
        if (!state.gridstack || !data.remote_layout) {
          return
        }
        // A local gesture owns the geometry until it finishes. Its dragstop
        // publishes the local layout, which is the documented last write.
        if (state.dragging || state.resizing) {
          return
        }
        let payload
        try {
          payload = JSON.parse(data.remote_layout)
        } catch (error) {
          return
        }
        const gs = state.gridstack
        for (const item of payload.items || []) {
          const el = gs.el && gs.el.querySelector(
            '.grid-stack-item[data-id="' + item.id + '"]'
          )
          if (!el) {
            continue
          }
          gs.update(el, {x: item.x, y: item.y, w: item.w, h: item.h})
        }
        if (state.sync_item_geometry) {
          state.sync_item_geometry()
        }
        view.invalidate_layout()
        """,
    }

    def __init__(self, **params: Any) -> None:
        super().__init__(**params)
        self._figure_span_handler: (
            Callable[[str, int, int, int, int], Any] | None
        ) = None
        self._remote_seq = 0

    def remove_card(self, card: Any) -> None:
        """Remove one card from the live grid, if it is still present."""

        key = next(
            (key for key, obj in self.objects.items() if obj is card), None
        )
        if key is None:
            return
        objects = dict(self.objects)
        del objects[key]
        self.objects = objects

    def apply_spans(
        self, spans: Iterable[tuple[Any, Mapping[str, int]]]
    ) -> None:
        """Move cards to server-authoritative spans without recreating them."""

        objects = dict(self.objects)
        current = {id(obj): key for key, obj in objects.items()}
        moves: list[tuple[Any, tuple[int, int, int, int]]] = []
        for card, layout in spans:
            old = current.get(id(card))
            if old is None:
                continue
            new = (
                int(layout["y"]),
                int(layout["x"]),
                int(layout["y"]) + int(layout["h"]),
                int(layout["x"]) + int(layout["w"]),
            )
            if old != new:
                moves.append((card, new))
        if not moves:
            return

        # Remove every moved card first so a simultaneous swap cannot collide,
        # then verify the target spans are free before changing anything.
        final = dict(objects)
        for card, _ in moves:
            final.pop(current[id(card)], None)
        for card, key in moves:
            if key in final:
                return
            final[key] = card
        self.objects = final

        self._remote_seq += 1
        self.remote_layout = json.dumps(
            {
                "seq": self._remote_seq,
                "items": [
                    {
                        "id": str(id(card)),
                        "x": key[1],
                        "y": key[0],
                        "w": key[3] - key[1],
                        "h": key[2] - key[0],
                    }
                    for card, key in moves
                ],
            }
        )

    def set_span_handler(
        self, handler: Callable[[str, int, int, int, int], Any]
    ) -> None:
        """Register the callback for a painted span: ``(kind, x, y, w, h)``."""

        self._figure_span_handler = handler

    def set_figure_span_handler(
        self, handler: Callable[[str, int, int, int, int], Any]
    ) -> None:
        """Backward-compatible alias for :meth:`set_span_handler`."""

        self._figure_span_handler = handler

    @param.depends("figure_span", watch=True)
    def _process_figure_span(self) -> None:
        raw = self.figure_span
        if not raw:
            return
        self.figure_span = ""
        try:
            payload = json.loads(raw)
            kind = str(payload.get("kind") or "figure")
            if kind not in ("figure", "legend"):
                return
            x = int(payload["x"])
            y = int(payload["y"])
            width = int(payload["w"])
            height = int(payload["h"])
        except (AttributeError, KeyError, TypeError, ValueError, json.JSONDecodeError):
            return
        handler = getattr(self, "_figure_span_handler", None)
        if handler is not None:
            handler(kind, x, y, width, height)


def grid_height(rows: int = GRID_ROWS) -> int:
    return rows * GRID_ROW_HEIGHT


__all__ = [
    "FigureCard",
    "LegendCard",
    "GRID_BACKGROUND",
    "GRID_COLUMNS",
    "GRID_CSS",
    "GRID_LINE",
    "GRID_ROWS",
    "MIN_FIGURE_HEIGHT",
    "MIN_FIGURE_WIDTH",
    "SceneGrid",
    "chart_placeholder",
    "grid_height",
]
