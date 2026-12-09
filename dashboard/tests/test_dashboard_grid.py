import json

import jinja2
import panel as pn

from transducer_dashboard.grid import (
    GRID_BACKGROUND,
    GRID_CSS,
    GRID_LINE,
    FigureCard,
    SceneGrid,
    chart_placeholder,
    grid_height,
)
from transducer_dashboard.state import (
    GRID_CELL_WIDTH,
    GRID_COLUMNS,
    GRID_ROW_HEIGHT,
    GRID_ROWS,
    GRID_WIDTH,
    MIN_FIGURE_HEIGHT,
    MIN_FIGURE_WIDTH,
)


def make_figure(figure_id: str = "fig", title: str = "Untitled figure"):
    return {
        "id": figure_id,
        "title": title,
        "x_label": "Time",
        "y_label": "Value",
        "mappings": {
            "x": "ts",
            "y": "value",
            "aggregation": "mean",
            "color": "identification",
        },
        "layout": {"x": 0, "y": 0, "w": 3, "h": 2},
    }


def test_the_grid_is_a_fixed_number_of_rows() -> None:
    assert GRID_ROWS == 6


def test_grid_height_uses_the_configured_row_height() -> None:
    assert grid_height(GRID_ROWS) == GRID_ROWS * GRID_ROW_HEIGHT
    assert grid_height() == GRID_ROWS * GRID_ROW_HEIGHT


def test_the_grid_has_a_fixed_point_scale() -> None:
    # Square 110 px cells: 12 x 6 cells in a fixed 1320 x 660 px canvas.
    assert GRID_CELL_WIDTH == GRID_ROW_HEIGHT
    assert GRID_WIDTH == GRID_COLUMNS * GRID_CELL_WIDTH
    assert GRID_WIDTH == 1320


def test_the_grid_background_tracks_the_cell_size() -> None:
    assert "--td-cell-width" in GRID_CSS
    assert "--td-cell-height" in GRID_CSS
    assert f"calc(100% / {GRID_COLUMNS})" in GRID_CSS
    assert f"{GRID_ROW_HEIGHT}px" in GRID_CSS
    assert GRID_BACKGROUND in GRID_CSS
    assert GRID_LINE in GRID_CSS
    assert GRID_CSS.count("linear-gradient") == 2
    assert ":host(.scene-grid)" in GRID_CSS


def test_the_card_wrapper_fills_its_cell_without_gridstack_styles() -> None:
    # GridStack sizes .grid-stack-item-content from the stylesheet it
    # generates at init, which a Panel re-render discards.
    assert ".grid-stack > .grid-stack-item > .grid-stack-item-content" in GRID_CSS
    assert "top: 0;" in GRID_CSS
    assert "bottom: 0;" in GRID_CSS


def test_every_cell_span_is_pinned_against_inline_pixel_geometry() -> None:
    # GridStack writes gs-w/gs-h on cell crossings but skips its resize callback
    # between them, leaving DDResizable's raw pixels to drive the chart. An
    # author !important rule is the only declaration that beats inline styles.
    for width in range(1, GRID_COLUMNS + 1):
        rule = (
            f'.grid-stack > .grid-stack-item[gs-w="{width}"] '
            f"{{ width: {(width * 100) / GRID_COLUMNS}% !important; }}"
        )
        assert rule in GRID_CSS
    for height in range(1, GRID_ROWS + 1):
        rule = (
            f'.grid-stack > .grid-stack-item[gs-h="{height}"] '
            f"{{ height: {height * GRID_ROW_HEIGHT}px !important; }}"
        )
        assert rule in GRID_CSS


def test_the_render_script_publishes_the_measured_cell_size() -> None:
    render = SceneGrid._scripts["render"]

    assert "gridstack.cellWidth()" in render
    assert "gridstack.getCellHeight()" in render
    assert "'--td-cell-width'" in render
    assert "'--td-cell-height'" in render
    assert "ResizeObserver" in render
    assert "state.sync_cell_size()" in SceneGrid._scripts["after_layout"]


def test_the_grid_uses_a_fixed_server_side_cell_height() -> None:
    grid = SceneGrid(ncols=GRID_COLUMNS, nrows=GRID_ROWS)

    assert grid.cell_height == GRID_ROW_HEIGHT
    render = SceneGrid._scripts["render"]
    assert "options.cellHeight = row_height" in render
    assert "grid.getAttribute('data-cell-height')" in render
    # A re-render happens before the new element is laid out, so measuring it
    # would produce a zero row height and GridStack would drop its geometry.
    assert "offsetHeight" not in render
    assert "model.height" not in render


def test_the_after_layout_script_keeps_the_fixed_cell_height() -> None:
    after_layout = SceneGrid._scripts["after_layout"]
    nrows = SceneGrid._scripts["nrows"]

    assert "state.enforce_cell_height()" in after_layout
    assert "self.nrows()" not in after_layout
    assert "offsetHeight" not in after_layout
    assert "data.cell_height" in nrows
    assert "offsetHeight" not in nrows


def test_the_cell_height_scripts_ignore_a_missing_value() -> None:
    # Never pass undefined to GridStack.cellHeight(): it would fall back to a
    # square cell measured from an element that may not be laid out yet.
    render = SceneGrid._scripts["render"]
    nrows = SceneGrid._scripts["nrows"]

    assert "Number.isFinite(target)" in render
    assert "Number.isFinite(target)" in nrows


def test_the_render_script_replaces_the_previous_gridstack_instance() -> None:
    render = SceneGrid._scripts["render"]

    assert "state.gridstack.destroy(false)" in render
    assert "state.cell_resize_observer.disconnect()" in render
    assert "state.gridstack = gridstack" in render


def test_scene_grid_enforces_minimum_figure_size() -> None:
    grid = SceneGrid(ncols=GRID_COLUMNS, nrows=6, height=grid_height(6))

    assert grid.min_figure_width == MIN_FIGURE_WIDTH
    assert grid.min_figure_height == MIN_FIGURE_HEIGHT
    assert 'gs-min-w="{{ min_figure_width }}"' in SceneGrid._template
    assert 'gs-min-h="{{ min_figure_height }}"' in SceneGrid._template


def test_scene_grid_does_not_rely_on_gridstack_drag_handles() -> None:
    render = SceneGrid._scripts["render"]

    # A `handle` selector cannot reach into a card's shadow root, and
    # GridStack silently falls back to the whole item when it does not match.
    assert "handle: '.figure-ribbon'" not in render
    assert "float: true" in render


def test_the_drag_helper_is_pointed_at_the_ribbon() -> None:
    render = SceneGrid._scripts["render"]

    assert "function find_ribbon(root)" in render
    assert "root.querySelector('.figure-ribbon')" in render
    assert "if (element.shadowRoot) {" in render
    assert "const helper = item.ddElement && item.ddElement.ddDraggable;" in render
    # A re-created ribbon must rebind even though its class still matches.
    assert "is_ribbon(helper.dragEl) && helper.dragEl.isConnected" in render
    assert "helper.dragEl = ribbon;" in render
    # The old listeners must be detached before the drag element is swapped.
    assert "helper.disable();\n          }\n          helper.dragEl = ribbon;" in render
    assert "helper.enable();\n          }" in render
    assert "state.bind_drag_handles = bind_drag_handles" in render
    assert "apply_lock(data.locked);\n        bind_drag_handles();" in render


def test_the_drag_helper_keeps_a_locked_grid_frozen() -> None:
    render = SceneGrid._scripts["render"]

    # Only a live helper needs its listeners moved; enabling a frozen one here
    # would thaw the grid.
    assert "const frozen = helper.disabled !== false;" in render
    assert "if (!frozen) {" in render


def test_the_ribbon_bypasses_gridstacks_form_control_guard() -> None:
    render = SceneGrid._scripts["render"]

    # GridStack refuses to start a drag from a mousedown targeting a form
    # control, and the ribbon is a Button. Re-target the event at the item and
    # hand it to the handler GridStack installed.
    assert "function allow_ribbon_drag(item, ribbon)" in render
    assert "button, input, textarea, select, option," in render
    assert "helper._mouseDown(retargeted);" in render
    assert "allow_ribbon_drag(item, ribbon);" in render
    # Never start a drag through a helper that is frozen, destroyed, or no
    # longer bound to this ribbon.
    assert "helper.disabled !== false" in render
    assert "helper.dragEl !== ribbon" in render
    assert "typeof helper._mouseDown !== 'function'" in render


def test_the_ribbon_is_rebound_after_a_render_and_a_card_insert() -> None:
    render = SceneGrid._scripts["render"]
    after_layout = SceneGrid._scripts["after_layout"]

    # A late ribbon insertion (new or re-rendered card) rebinds the handle...
    assert "bind_drag_handles();" in render
    assert "figureObserver.observe(grid, {childList: true, subtree: true})" in render
    assert "observer.observe(host.shadowRoot, {childList: true, subtree: true})" in render
    # ...and every layout pass retries in case the observer missed it.
    assert "if (state.bind_drag_handles) {" in after_layout
    assert "state.bind_drag_handles()" in after_layout


def test_the_drag_handle_is_not_rebound_mid_gesture() -> None:
    render = SceneGrid._scripts["render"]

    assert "if (!node || node._moving || state.dragging || state.resizing) {" in render


def test_the_drag_handle_is_rebound_after_the_lock_state_changes() -> None:
    lock_script = SceneGrid._scripts["locked"]

    # Locking destroys the drag helpers, so the handle has to be re-applied.
    assert "if (state.bind_drag_handles) {" in lock_script
    assert "state.bind_drag_handles()" in lock_script


def test_scene_grid_starts_unlocked() -> None:
    grid = SceneGrid(ncols=GRID_COLUMNS, nrows=6)

    assert grid.locked is False


def test_the_lock_script_freezes_movement_and_resize() -> None:
    lock_script = SceneGrid._scripts["locked"]
    render = SceneGrid._scripts["render"]

    assert "state.apply_lock(data.locked)" in lock_script
    assert "gridstack.enableMove(!locked)" in render
    assert "gridstack.enableResize(!locked)" in render
    assert "td-mode-edit" in render
    assert "td-mode-lock" in render


def test_the_render_script_paints_a_free_span_while_unlocked() -> None:
    render = SceneGrid._scripts["render"]

    assert "pointerdown" in render
    assert "pointermove" in render
    assert "pointerup" in render
    assert "isAreaEmpty" in render
    assert "data.figure_span = JSON.stringify" in render
    assert "classList.toggle('td-mode-edit'" in render
    assert "if (data.locked || pending || event.button !== 0)" in render
    # Painting starts from the configured minimum, which is one cell.
    assert "data.min_figure_width" in render
    assert "data.min_figure_height" in render


def test_the_paint_overlay_is_hidden_and_ignores_the_pointer() -> None:
    assert ".grid-stack > .td-paint" in GRID_CSS
    assert "pointer-events: none" in GRID_CSS
    assert "display: none" in GRID_CSS


def test_the_pending_placeholder_is_card_shaped() -> None:
    assert ".grid-stack > .td-pending-figure" in GRID_CSS
    assert ".td-pending-ribbon" in GRID_CSS
    assert ".td-pending-body" in GRID_CSS
    assert "animation: td-pending-pulse" in GRID_CSS
    assert "pointer-events: none" in GRID_CSS


def test_the_render_script_shows_a_pending_card_until_the_figure_arrives() -> None:
    render = SceneGrid._scripts["render"]

    assert "td-pending-figure" in render
    assert "Creating figure&hellip;" in render
    assert "pending = true" in render
    assert "show_pending(rect)" in render
    assert "MutationObserver" in render
    assert "node.classList.contains('grid-stack-item')" in render
    assert "node.hasAttribute('data-id')" in render
    assert "clear_pending()" in render
    assert "15000" in render


def test_the_render_script_ignores_gestures_while_a_figure_is_pending() -> None:
    render = SceneGrid._scripts["render"]

    assert "if (data.locked || pending || event.button !== 0)" in render
    assert "if (data.locked || pending)" in render
    assert "if (!painting && !pending)" in render
    assert "if (!pending)" in render


def test_figure_span_reports_the_painted_span_and_resets() -> None:
    grid = SceneGrid(ncols=GRID_COLUMNS, nrows=6)
    calls: list[tuple[str, int, int, int, int]] = []
    grid.set_span_handler(
        lambda kind, x, y, w, h: calls.append((kind, x, y, w, h))
    )

    grid.figure_span = json.dumps(
        {"kind": "figure", "x": 2, "y": 1, "w": 5, "h": 4, "n": 1}
    )

    assert calls == [("figure", 2, 1, 5, 4)]
    assert grid.figure_span == ""


def test_legend_span_reports_the_legend_kind() -> None:
    grid = SceneGrid(ncols=GRID_COLUMNS, nrows=6, tool="legend")
    calls: list[tuple[str, int, int, int, int]] = []
    grid.set_span_handler(
        lambda kind, x, y, w, h: calls.append((kind, x, y, w, h))
    )

    grid.figure_span = json.dumps(
        {"kind": "legend", "x": 0, "y": 2, "w": 3, "h": 4, "n": 1}
    )

    assert calls == [("legend", 0, 2, 3, 4)]


def test_figure_span_ignores_invalid_payloads() -> None:
    grid = SceneGrid(ncols=GRID_COLUMNS, nrows=6)
    calls: list[tuple[str, int, int, int, int]] = []
    grid.set_span_handler(
        lambda kind, x, y, w, h: calls.append((kind, x, y, w, h))
    )

    grid.figure_span = "not-json"

    assert calls == []
    assert grid.figure_span == ""


def test_scene_grid_places_a_card_in_the_requested_cells() -> None:
    grid = SceneGrid(ncols=GRID_COLUMNS, nrows=6, height=grid_height(6))
    card = FigureCard(make_figure(), on_select=lambda figure_id: None)

    grid[1:3, 3:6] = card

    assert len(grid.objects) == 1
    (key, value) = next(iter(grid.objects.items()))
    assert key == (1, 3, 3, 6)
    assert value is card


def test_figure_card_ribbon_selects_the_figure() -> None:
    calls: list[str] = []
    card = FigureCard(make_figure("fig-1"), on_select=calls.append)

    card.ribbon.clicks += 1

    assert calls == ["fig-1"]


def test_figure_card_selection_toggles_the_highlight() -> None:
    card = FigureCard(make_figure(), on_select=lambda figure_id: None)

    assert card.css_classes == ["figure-card"]

    card.set_selected(True)
    assert card.css_classes == ["figure-card", "figure-selected"]

    card.set_selected(False)
    assert card.css_classes == ["figure-card"]


def test_figure_card_title_is_editable() -> None:
    card = FigureCard(make_figure(), on_select=lambda figure_id: None)

    card.set_title("Temperature")

    assert card.ribbon.label == "Temperature"


def test_figure_card_starts_with_a_loading_placeholder() -> None:
    card = FigureCard(make_figure(), on_select=lambda figure_id: None)

    assert isinstance(card.chart, pn.pane.HTML)
    assert "Loading chart" in card.chart.object


def test_figure_card_replaces_the_chart_in_place() -> None:
    card = FigureCard(make_figure(), on_select=lambda figure_id: None)
    chart = pn.pane.HTML("chart")

    card.set_chart(chart)

    assert card.chart is chart
    assert card.objects[1] is chart
    assert card.ribbon is card.objects[0]


def test_chart_placeholder_escapes_its_message() -> None:
    pane = chart_placeholder("<b>bad</b>", error=True)

    assert "&lt;b&gt;bad&lt;/b&gt;" in pane.object
    assert "figure-chart-error" in pane.object


def render_grid_template(grid: SceneGrid) -> str:
    """Render the ReactiveHTML template without a running server."""

    context = {
        "id": id,
        "objects": grid.objects,
        "ncols": grid.ncols,
        "nrows": grid.nrows,
        "cell_height": grid.cell_height,
        "min_figure_width": grid.min_figure_width,
        "min_figure_height": grid.min_figure_height,
    }
    return jinja2.Template(SceneGrid._template).render(context)


def test_the_template_sets_item_geometry_inline() -> None:
    # GridStack's own geometry lives in a stylesheet it generates at init.
    # Panel discards the element that holds it when it re-renders the grid, so
    # the geometry must also be part of the rendered HTML.
    grid = SceneGrid(
        ncols=GRID_COLUMNS, nrows=GRID_ROWS, cell_height=GRID_ROW_HEIGHT
    )
    card = FigureCard(make_figure(), on_select=lambda figure_id: None)

    grid[1:3, 3:6] = card

    html = render_grid_template(grid)

    assert "position: absolute;" in html
    assert "left: 25.0%;" in html
    assert "width: 25.0%;" in html
    assert f"top: {GRID_ROW_HEIGHT}px;" in html
    assert f"height: {2 * GRID_ROW_HEIGHT}px;" in html


def test_the_grid_carries_its_row_height_as_an_attribute() -> None:
    # The render script reads the height from the element instead of relying
    # on the data model being applied first.
    grid = SceneGrid(
        ncols=GRID_COLUMNS, nrows=GRID_ROWS, cell_height=GRID_ROW_HEIGHT
    )

    html = render_grid_template(grid)

    assert f'data-cell-height="{GRID_ROW_HEIGHT}"' in html


def test_enforce_cell_height_checks_the_configured_value() -> None:
    # getCellHeight() measures the first item when opts.cellHeight is 0, which
    # hides the fact that GridStack never generated its geometry stylesheet.
    render = SceneGrid._scripts["render"]

    assert "gridstack.opts.cellHeight !== target" in render
    assert "gridstack.opts.cellHeightUnit !== 'px'" in render
    assert "gridstack.getCellHeight() !== target" not in render


def test_the_render_script_resyncs_item_geometry_after_layout_changes() -> None:
    render = SceneGrid._scripts["render"]
    after_layout = SceneGrid._scripts["after_layout"]
    nrows = SceneGrid._scripts["nrows"]

    assert "function sync_item_geometry(keep)" in render
    assert "state.sync_item_geometry = sync_item_geometry" in render
    assert "sync_item_geometry()" in render
    assert "gridstack.on('change'" in render
    assert "state.sync_item_geometry()" in after_layout
    assert "state.sync_item_geometry()" in nrows


def test_the_render_script_follows_a_gesture_live() -> None:
    render = SceneGrid._scripts["render"]

    # Removing inline geometry on dragstart/resizestart used to hand the
    # layout back to a stylesheet that a re-render may have discarded, which
    # blanked every card until the pointer was released.
    assert "clear_item_geometry" not in render
    assert "gridstack.on('dragstart'" not in render
    assert "gridstack.on('resizestart'" not in render
    assert "gridstack.on('drag'" in render
    assert "gridstack.on('resize'" in render
    assert "sync_item_geometry(el || event.target)" in render

    # Drags leave the active card to the drag helper, but a resize must snap
    # that card on every move; otherwise its stretched_both chart reflows to
    # the raw mouse pixels and stays there after the cell geometry is restored.
    drag = render.split("gridstack.on('drag'")[1].split("})")[0]
    assert "sync_item_geometry(el || event.target)" in drag
    resize = render.split("gridstack.on('resize'")[1].split("})")[0]
    assert "sync_item_geometry()" in resize
    assert "sync_item_geometry(el || event.target)" not in resize
    # A cell crossing changes the snapped size, so the chart image must be
    # re-measured immediately rather than waiting for resizestop.
    assert "view.invalidate_layout()" in resize


def test_the_render_script_settles_geometry_after_resize_cleanup() -> None:
    render = SceneGrid._scripts["render"]

    # DDResizable._cleanHelper() restores the pre-resize inline geometry after
    # GridStack fires 'resizestop', so the final sync has to run later.
    assert "function settle_resize()" in render
    assert "queueMicrotask(settle)" in render
    assert "setTimeout(settle, 0)" in render
    assert "state.gridstack !== gridstack" in render

    settle = render.split("function settle_resize()")[1].split(
        "// Follow the engine live"
    )[0]
    assert "sync_item_geometry();" in settle
    assert "view.invalidate_layout();" in settle

    resizestop = render.split("gridstack.on('resizestop'")[1].split("})")[0]
    assert "settle_resize()" in resizestop
    assert "view.invalidate_layout()" not in resizestop


def test_sync_state_never_publishes_a_partial_layout() -> None:
    render = SceneGrid._scripts["render"]

    # The server reacts to an empty state by clearing the stored layout, so a
    # snapshot must only be sent once the grid has picked up every item.
    assert "items.length !== gridstack.getGridItems().length" in render


def test_apply_spans_moves_a_card_and_publishes_a_patch() -> None:
    grid = SceneGrid(ncols=GRID_COLUMNS, nrows=6, height=grid_height(6))
    first = FigureCard(make_figure("fig-1"), on_select=lambda figure_id: None)
    second = FigureCard(make_figure("fig-2"), on_select=lambda figure_id: None)
    grid[0:2, 0:3] = first
    grid[0:2, 3:6] = second

    grid.apply_spans([(first, {"x": 6, "y": 4, "w": 3, "h": 2})])

    assert grid.objects[(4, 6, 6, 9)] is first
    assert grid.objects[(0, 3, 2, 6)] is second
    payload = json.loads(grid.remote_layout)
    assert payload["items"] == [
        {"id": str(id(first)), "x": 6, "y": 4, "w": 3, "h": 2}
    ]


def test_apply_spans_swaps_two_cards_without_a_collision() -> None:
    grid = SceneGrid(ncols=GRID_COLUMNS, nrows=6, height=grid_height(6))
    first = FigureCard(make_figure("fig-1"), on_select=lambda figure_id: None)
    second = FigureCard(make_figure("fig-2"), on_select=lambda figure_id: None)
    grid[0:2, 0:3] = first
    grid[0:2, 3:6] = second

    grid.apply_spans(
        [
            (first, {"x": 3, "y": 0, "w": 3, "h": 2}),
            (second, {"x": 0, "y": 0, "w": 3, "h": 2}),
        ]
    )

    assert grid.objects[(0, 3, 2, 6)] is first
    assert grid.objects[(0, 0, 2, 3)] is second
    assert len(grid.objects) == 2


def test_apply_spans_leaves_everything_alone_on_a_collision() -> None:
    grid = SceneGrid(ncols=GRID_COLUMNS, nrows=6, height=grid_height(6))
    first = FigureCard(make_figure("fig-1"), on_select=lambda figure_id: None)
    second = FigureCard(make_figure("fig-2"), on_select=lambda figure_id: None)
    grid[0:2, 0:3] = first
    grid[0:2, 3:6] = second

    grid.apply_spans([(first, {"x": 3, "y": 0, "w": 3, "h": 2})])

    assert grid.objects[(0, 0, 2, 3)] is first
    assert grid.objects[(0, 3, 2, 6)] is second
    assert grid.remote_layout == ""


def test_apply_spans_ignores_a_card_that_is_no_longer_on_the_grid() -> None:
    grid = SceneGrid(ncols=GRID_COLUMNS, nrows=6, height=grid_height(6))
    card = FigureCard(make_figure(), on_select=lambda figure_id: None)

    grid.apply_spans([(card, {"x": 3, "y": 0, "w": 3, "h": 2})])

    assert grid.objects == {}
    assert grid.remote_layout == ""


def test_remove_card_drops_only_that_card() -> None:
    grid = SceneGrid(ncols=GRID_COLUMNS, nrows=6, height=grid_height(6))
    first = FigureCard(make_figure("fig-1"), on_select=lambda figure_id: None)
    second = FigureCard(make_figure("fig-2"), on_select=lambda figure_id: None)
    grid[0:2, 0:3] = first
    grid[0:2, 3:6] = second

    grid.remove_card(first)

    assert first not in grid.objects.values()
    assert grid.objects[(0, 3, 2, 6)] is second


def test_remove_card_ignores_an_unknown_card() -> None:
    grid = SceneGrid(ncols=GRID_COLUMNS, nrows=6, height=grid_height(6))
    card = FigureCard(make_figure(), on_select=lambda figure_id: None)

    grid.remove_card(card)

    assert grid.objects == {}


def test_the_remote_layout_script_skips_local_gestures() -> None:
    script = SceneGrid._scripts["remote_layout"]

    assert "state.dragging || state.resizing" in script
    assert "gs.update(el, {x: item.x, y: item.y, w: item.w, h: item.h})" in script
    assert "state.sync_item_geometry()" in script
    assert "view.invalidate_layout()" in script
