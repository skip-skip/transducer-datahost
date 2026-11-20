"""Bokeh time-series charts for dashboard figures.

The chart layer is plain Python so it can be tested without a browser. It turns
the read API's bucketed ``/points`` rows into a Bokeh figure whose x, y, and
color mappings are chosen by the figure's settings. The read API returns local
timestamps (``ts``) alongside UTC instants (``ts_utc``); the site time zone is
used to anchor the local timestamps so the plotted instants are correct.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from bokeh.models import ColumnDataSource, DatetimeTickFormatter, HoverTool
from bokeh.palettes import Category10
from bokeh.plotting import figure

from .state import COLOR_COLUMNS, X_COLUMNS, Y_COLUMNS

RANGES = ("24h", "7d", "30d")
DEFAULT_RANGE = "7d"
RANGE_WINDOWS = {
    "24h": timedelta(hours=24),
    "7d": timedelta(days=7),
    "30d": timedelta(days=30),
}
TOOLTIP_TIME_FORMAT = "%Y-%m-%d %H:%M"
PALETTE = Category10[10]


def window(
    range_key: str,
    *,
    now: datetime | None = None,
    site_timezone: str,
) -> tuple[str, str]:
    """Return the naive local ``(start, end)`` strings the read API expects."""

    key = range_key if range_key in RANGES else DEFAULT_RANGE
    zone = ZoneInfo(site_timezone)
    if now is None:
        end = datetime.now(zone)
    elif now.tzinfo is None:
        end = now.replace(tzinfo=zone)
    else:
        end = now.astimezone(zone)
    end = end.replace(tzinfo=None, microsecond=0)
    start = end - RANGE_WINDOWS[key]
    return start.isoformat(), end.isoformat()


def _timestamp(value: Any, site_timezone: str) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=ZoneInfo(site_timezone))
    return parsed.astimezone(ZoneInfo(site_timezone))


def chart_groups(
    rows: list[dict[str, Any]],
    *,
    site_timezone: str,
    x_column: str = "ts",
    y_column: str = "value",
    color_column: str | None = None,
) -> list[tuple[str, list[datetime], list[float], list[str]]]:
    """Return ``(group, times, values, labels)`` for each distinct category.

    Invalid rows are skipped rather than failing the whole figure, so one bad
    bucket cannot break a scene. Groups are sorted so colors and legend order
    stay stable across reloads.
    """

    if x_column not in X_COLUMNS or y_column not in Y_COLUMNS:
        return []
    if color_column not in COLOR_COLUMNS:
        return []

    grouped: dict[str, tuple[list[datetime], list[float], list[str]]] = {}
    for row in rows:
        timestamp = _timestamp(row.get(x_column), site_timezone)
        value = row.get(y_column)
        if timestamp is None or isinstance(value, bool):
            continue
        if not isinstance(value, (int, float)):
            continue
        group = str(row.get("group") or "") if color_column else ""
        times, values, labels = grouped.setdefault(group, ([], [], []))
        times.append(timestamp)
        values.append(float(value))
        labels.append(timestamp.strftime(TOOLTIP_TIME_FORMAT))

    return [
        (group or "Series", *grouped[group])
        for group in sorted(grouped)
    ]


def chart_series(
    rows: list[dict[str, Any]], *, site_timezone: str
) -> tuple[list[datetime], list[float], list[str]]:
    """Backward-compatible single-series view of the bucketed rows."""

    groups = chart_groups(rows, site_timezone=site_timezone)
    if not groups:
        return [], [], []
    return groups[0][1:]


def build_chart(
    rows: list[dict[str, Any]],
    *,
    site_timezone: str,
    x_column: str = "ts",
    y_column: str = "value",
    color_column: str | None = None,
    x_label: str = "Time",
    y_label: str = "Value",
) -> Any | None:
    """Build a mapped Bokeh figure, or ``None`` when there are no points."""

    groups = chart_groups(
        rows,
        site_timezone=site_timezone,
        x_column=x_column,
        y_column=y_column,
        color_column=color_column,
    )
    if not groups or not any(group[1] for group in groups):
        return None

    plot = figure(
        height=220,
        sizing_mode="stretch_both",
        toolbar_location=None,
        x_axis_type="datetime",
        min_border_left=8,
        min_border_right=8,
        min_border_top=8,
        min_border_bottom=8,
        outline_line_color="#d8dde6",
    )
    multi = len(groups) > 1
    for index, (label, times, values, labels) in enumerate(groups):
        source = ColumnDataSource(
            {"time": times, "value": values, "when": labels, "series": [label] * len(times)}
        )
        color = PALETTE[index % len(PALETTE)]
        line_kwargs: dict[str, Any] = {}
        if multi:
            line_kwargs["legend_label"] = label
        plot.line(
            "time",
            "value",
            source=source,
            line_width=1.5,
            color=color,
            **line_kwargs,
        )

    plot.xaxis.formatter = DatetimeTickFormatter(
        hours="%H:%M",
        days="%b %d",
        months="%b %Y",
    )
    plot.xaxis.major_label_orientation = 0
    plot.xaxis.axis_label = x_label
    plot.yaxis.axis_label = y_label
    plot.grid.grid_line_alpha = 0.25
    if multi:
        plot.legend.location = "top_left"
        plot.legend.click_policy = "hide"

    tooltips: list[tuple[str, str]] = [
        (x_label or "Time", "@when"),
        (y_label or "Value", "@value{0.0000}"),
    ]
    if color_column:
        tooltips.append(("Series", "@series"))
    plot.add_tools(HoverTool(tooltips=tooltips, mode="vline"))
    return plot


__all__ = [
    "RANGE_WINDOWS",
    "RANGES",
    "DEFAULT_RANGE",
    "build_chart",
    "chart_groups",
    "chart_series",
    "window",
]
