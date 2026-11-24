from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from bokeh.models import GlyphRenderer, HoverTool

from transducer_dashboard import charts

SITE_TZ = "America/New_York"


def test_window_covers_each_configured_range() -> None:
    now = datetime(2026, 11, 17, 12, 30, 0)

    start, end = charts.window("24h", now=now, site_timezone=SITE_TZ)
    assert end == "2026-11-17T12:30:00"
    assert start == "2026-11-16T12:30:00"

    start, end = charts.window("7d", now=now, site_timezone=SITE_TZ)
    assert start == "2026-11-10T12:30:00"

    start, end = charts.window("30d", now=now, site_timezone=SITE_TZ)
    assert start == "2026-10-18T12:30:00"


def test_window_falls_back_to_the_default_range() -> None:
    now = datetime(2026, 11, 17, 12, 0)

    assert charts.window("nope", now=now, site_timezone=SITE_TZ) == charts.window(
        "7d", now=now, site_timezone=SITE_TZ
    )


def test_window_converts_an_aware_now_to_the_site_timezone() -> None:
    now = datetime(2026, 11, 17, 17, 0, tzinfo=ZoneInfo("UTC"))

    start, end = charts.window("24h", now=now, site_timezone=SITE_TZ)

    assert end == "2026-11-17T12:00:00"
    assert start == "2026-11-16T12:00:00"


def test_chart_series_anchors_local_timestamps_to_the_site_timezone() -> None:
    rows = [
        {"ts": "2026-11-10T00:00:00", "value": 1.5},
        {"ts": "2026-11-10T01:00:00", "value": 2},
    ]

    times, values, labels = charts.chart_series(rows, site_timezone=SITE_TZ)

    assert values == [1.5, 2.0]
    assert labels == ["2026-11-10 00:00", "2026-11-10 01:00"]
    assert times[0].utcoffset() == timedelta(hours=-5)
    assert times[0].astimezone(ZoneInfo("UTC")).hour == 5


def test_chart_series_skips_invalid_rows() -> None:
    rows = [
        {"ts": "not-a-date", "value": 1.0},
        {"ts": "2026-11-10T00:00:00", "value": "1.0"},
        {"ts": "2026-11-10T00:00:00", "value": True},
        {"ts": None, "value": 1.0},
        {"ts": "2026-11-10T02:00:00", "value": 3.0},
    ]

    times, values, _ = charts.chart_series(rows, site_timezone=SITE_TZ)

    assert values == [3.0]
    assert len(times) == 1


def test_build_chart_returns_none_without_points() -> None:
    assert charts.build_chart([], site_timezone=SITE_TZ) is None


def test_build_chart_draws_one_line_with_a_time_and_value_tooltip() -> None:
    rows = [
        {"ts": "2026-11-10T00:00:00", "value": 1.5},
        {"ts": "2026-11-10T01:00:00", "value": 2.5},
    ]

    plot = charts.build_chart(
        rows,
        site_timezone=SITE_TZ,
        x_label="Local time",
        y_label="Water level (ft)",
    )

    renderers = [r for r in plot.renderers if isinstance(r, GlyphRenderer)]
    assert len(renderers) == 1
    assert renderers[0].glyph.line_width == 1.5
    hover = plot.select(HoverTool)[0]
    assert hover.tooltips == [
        ("Local time", "@when"),
        ("Water level (ft)", "@value{0.0000}"),
    ]
    assert plot.xaxis.axis_label == "Local time"
    assert plot.yaxis.axis_label == "Water level (ft)"


def test_build_chart_uses_the_default_axis_labels() -> None:
    plot = charts.build_chart(
        [{"ts": "2026-11-10T00:00:00", "value": 1.5}], site_timezone=SITE_TZ
    )

    hover = plot.select(HoverTool)[0]
    assert ("Value", "@value{0.0000}") in hover.tooltips
    assert plot.xaxis.axis_label == "Time"
    assert plot.yaxis.axis_label == "Value"


def test_build_chart_draws_one_line_per_color_group() -> None:
    rows = [
        {"ts": "2026-11-10T00:00:00", "value": 1.0, "group": "a"},
        {"ts": "2026-11-10T01:00:00", "value": 2.0, "group": "b"},
        {"ts": "2026-11-10T02:00:00", "value": 3.0, "group": "a"},
        {"ts": "2026-11-10T03:00:00", "value": 4.0, "group": "c"},
    ]

    plot = charts.build_chart(
        rows,
        site_timezone=SITE_TZ,
        color_column="identification",
        x_label="Time",
        y_label="Value",
    )

    renderers = [r for r in plot.renderers if isinstance(r, GlyphRenderer)]
    assert len(renderers) == 3
    assert {item.label["value"] for item in plot.legend.items} == {"a", "b", "c"}
    hover = plot.select(HoverTool)[0]
    assert ("Series", "@series") in hover.tooltips


def test_chart_groups_uses_selected_columns_and_sorts_groups() -> None:
    rows = [
        {"ts_utc": "2026-11-10T05:00:00+00:00", "value": 2.0, "group": "b"},
        {"ts_utc": "2026-11-10T06:00:00+00:00", "value": 1.0, "group": "a"},
    ]

    groups = charts.chart_groups(
        rows,
        site_timezone=SITE_TZ,
        x_column="ts_utc",
        y_column="value",
        color_column="unit",
    )

    assert [group[0] for group in groups] == ["a", "b"]
    assert groups[0][2] == [1.0]
    assert groups[0][1][0].astimezone(ZoneInfo("UTC")).hour == 6


@pytest.mark.parametrize(
    "color_column",
    [
        "source_type",
        "parameter",
        "fraction_type",
        "detection_flag",
        "quality_flag",
        "method",
    ],
)
def test_chart_groups_accepts_the_result_color_columns(color_column: str) -> None:
    rows = [
        {"ts": "2026-11-10T00:00:00", "value": 1.0, "group": "logger"},
        {"ts": "2026-11-10T01:00:00", "value": 2.0, "group": "lab"},
    ]

    groups = charts.chart_groups(
        rows, site_timezone=SITE_TZ, color_column=color_column
    )

    assert [group[0] for group in groups] == ["lab", "logger"]


def test_chart_groups_rejects_unknown_columns() -> None:
    rows = [{"ts": "2026-11-10T00:00:00", "value": 1.0, "group": "a"}]

    assert charts.chart_groups(rows, site_timezone=SITE_TZ, x_column="bad") == []
    assert charts.chart_groups(
        rows, site_timezone=SITE_TZ, y_column="min_value"
    ) == []
    assert charts.chart_groups(
        rows,
        site_timezone=SITE_TZ,
        x_column="ts",
        y_column="value",
        color_column="bad",
    ) == []
