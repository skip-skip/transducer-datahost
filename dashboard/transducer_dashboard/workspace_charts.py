"""Bokeh chart document parsing and linked legend figure helpers."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast

import panel as pn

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


def observation_chart_view(
    points: Sequence[dict[str, Any]],
    *,
    title: str,
    x_label: str,
    y_label: str,
    group_by: str | None = None,
    include_nondetects: bool = False,
) -> BokehChartView | None:
    """Render ``/results/points`` rows as a Bokeh chart with detached legends.

    The backend chart/render endpoints still read legacy logger views, so
    observation-results mode uses this narrow client-side Bokeh path until
    server-side parity is available. The returned view feeds the existing
    linked-legend cards just like an API-rendered Bokeh document.
    """

    from bokeh.embed import json_item
    from bokeh.models import ColumnDataSource, DatetimeTickFormatter, HoverTool
    from bokeh.palettes import Category10
    from bokeh.plotting import figure

    grouped: dict[str, tuple[list[Any], list[Any]]] = {}
    for row in points:
        if not isinstance(row, dict):
            continue
        raw_ts = row.get("ts")
        raw_value = row.get("value")
        if raw_ts is None or raw_value is None:
            continue
        try:
            ts = datetime.fromisoformat(str(raw_ts).replace("Z", "+00:00"))
            # ``tz=local`` requests site-local naive timestamps; drop any
            # timezone suffix so Bokeh's datetime axis has one consistent type.
            ts = ts.replace(tzinfo=None)
            value = float(raw_value)
        except (ValueError, TypeError):
            continue
        group = str(row.get("grp") or "Results")
        bucket = grouped.setdefault(group, ([], []))
        bucket[0].append(ts)
        bucket[1].append(value)
    if not grouped:
        return None

    display_title = title
    if include_nondetects:
        display_title = (
            f"{title} (nondetects plotted at reporting limit)"
            if title
            else "Nondetects plotted at reporting limit"
        )
    plot = figure(
        title=display_title,
        x_axis_type="datetime",
        x_axis_label=x_label,
        y_axis_label=y_label,
        sizing_mode="stretch_both",
        tools="pan,wheel_zoom,box_zoom,reset,save",
    )
    plot.xaxis.formatter = DatetimeTickFormatter(
        hours="%H:%M", days="%Y-%m-%d", months="%Y-%m", years="%Y"
    )
    palette = Category10[10]
    for index, (group, (timestamps, values)) in enumerate(sorted(grouped.items())):
        source = ColumnDataSource(data={"ts": timestamps, "value": values})
        color = palette[index % len(palette)]
        line = plot.line(
            "ts", "value", source=source, color=color, line_width=2, legend_label=group
        )
        plot.scatter(
            "ts", "value", source=source, color=color, size=5, marker="circle", legend_label=group
        )
        if index == 0:
            plot.add_tools(
                HoverTool(
                    renderers=[line],
                    tooltips=[("Time", "@ts{%F %T}"), ("Value", "@value{0.###}")],
                    formatters={"@ts": "datetime"},
                )
            )
    plot.legend.title = group_by or "Results"
    plot.legend.click_policy = "mute"
    mapping = {"color": group_by or ""}
    return bokeh_chart_view(json_item(plot), mapping=mapping)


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

