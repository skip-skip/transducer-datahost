import pytest

from transducer_dashboard import chart_templates
from transducer_dashboard.chart_sources import (
    NONDETECT_LABEL,
    SOURCE_LEGACY,
    SOURCE_OBSERVATION_RESULTS,
    SOURCE_LABELS,
    ChartSourceError,
    build_chart_query,
    legacy_chart_params,
    normalize_source_filters,
    result_points_params,
    validate_source,
)
from transducer_dashboard.settings import DashboardSettings
from transducer_dashboard.state import StateStore
from transducer_dashboard.workspace import DashboardShell


def _figure(**overrides):
    figure = {
        "id": "f1",
        "title": "Figure",
        "mappings": {"x": "ts", "y": "value", "color": "identification"},
        "aggregation": "mean",
    }
    figure.update(overrides)
    return figure


def test_default_query_is_legacy_even_when_flag_enabled() -> None:
    query = build_chart_query(
        _figure(), start="2026-01-01T00:00:00", end="2026-01-02T00:00:00", points=100,
        observation_enabled=True,
    )
    assert query.source == SOURCE_LEGACY
    assert query.group_by == "identification"
    assert query.include_nondetects is False
    assert query.unsupported == ()

    params = legacy_chart_params(query, x_label="Time", y_label="Value")
    assert params == {
        "start": "2026-01-01T00:00:00",
        "end": "2026-01-02T00:00:00",
        "points": 100,
        "tz": "local",
        "aggregation": "mean",
        "x": "ts",
        "y": "value",
        "x_label": "Time",
        "y_label": "Value",
        "group_by": "identification",
    }


def test_observation_results_mapping_and_nondetect_semantics() -> None:
    figure = _figure(
        chart_source=SOURCE_OBSERVATION_RESULTS,
        mappings={"x": "ts", "y": "value", "color": "parameter"},
        source_filters={
            "source_type": "direct_observation",
            "parameter": "water_level",
            "fraction_type": "total",
            "detection_flag": "nondetect",
            "location": "Well A",
            "serial": "1234",
            "channel": 1,
            "include_nondetects": True,
        },
    )
    query = build_chart_query(
        figure, start="2026-01-01T00:00:00", end="2026-01-02T00:00:00", points=250,
        observation_enabled=True,
    )
    assert query.source == SOURCE_OBSERVATION_RESULTS
    assert query.group_by == "parameter"
    assert query.include_nondetects is True
    assert query.unsupported == ()
    assert result_points_params(query) == {
        "start": "2026-01-01T00:00:00",
        "end": "2026-01-02T00:00:00",
        "points": 250,
        "tz": "local",
        "aggregation": "mean",
        "y": "value",
        "include_nondetects": True,
        "group_by": "parameter",
        "source_type": "direct_observation",
        "parameter": "water_level",
        "fraction_type": "total",
        "detection_flag": "nondetect",
        "location": "Well A",
        "serial": "1234",
        "channel": 1,
    }


def test_feature_flag_off_falls_back_to_legacy_without_losing_context() -> None:
    figure = _figure(
        chart_source=SOURCE_OBSERVATION_RESULTS,
        source_filters={"source_type": "direct_observation", "include_nondetects": True},
    )
    query = build_chart_query(
        figure, start="s", end="e", points=10, observation_enabled=False
    )
    assert query.source == SOURCE_LEGACY
    assert query.include_nondetects is False
    assert "source_type" not in query.filters
    assert any("disabled" in note for note in query.unsupported)
    assert any("Nondetect" in note for note in query.unsupported)


def test_unsupported_fields_are_dropped_with_explanations() -> None:
    figure = _figure(
        chart_source=SOURCE_OBSERVATION_RESULTS,
        source_filters={"identification": "nitrate", "include_nondetects": False},
    )
    query = build_chart_query(
        figure, start="s", end="e", points=10, observation_enabled=True
    )
    assert query.group_by is None
    assert query.filters == {}
    assert len(query.unsupported) == 2
    assert any("identification" in note for note in query.unsupported)
    assert any("Color mapping" in note for note in query.unsupported)


def test_invalid_source_and_filters_are_rejected() -> None:
    with pytest.raises(ChartSourceError, match="chart_source"):
        validate_source("bogus")
    with pytest.raises(ChartSourceError, match="unsupported field"):
        normalize_source_filters({"drop_table": "x"})
    with pytest.raises(ChartSourceError, match="channel"):
        normalize_source_filters({"channel": "not-a-number"})
    with pytest.raises(ChartSourceError, match="include_nondetects"):
        normalize_source_filters({"include_nondetects": "yes"})


PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc``\x00\x00"
    b"\x00\x02\x00\x01\xe2!\xbc\x33\x00\x00\x00\x00IEND\xaeB`\x82"
)


class FakeChartClient:
    def __init__(self) -> None:
        self.chart_calls: list[dict] = []
        self.result_calls: list[dict] = []

    def whoami(self, token: str) -> str:
        return "alice"

    def locations(self, token: str) -> list[dict]:
        return []

    def series(self, token: str, *, serial=None, limit: int = 1000) -> list[dict]:
        return []

    def chart_templates(self, token: str) -> dict:
        return chart_templates.fallback_catalog()

    def chart_png(self, token: str, *, params: dict) -> bytes:
        self.chart_calls.append(dict(params))
        return PNG

    def result_points(self, token: str, **params) -> list[dict]:
        self.result_calls.append(dict(params))
        return [
            {"ts": "2026-01-01T00:00:00", "value": 1.5, "grp": "nitrate"},
            {"ts": "2026-01-02T00:00:00", "value": 0.4, "grp": "nitrate"},
            {"ts": "2026-01-01T00:00:00", "value": 2.0, "grp": "phosphate"},
        ]


def _make_shell(tmp_path, client, *, chart_data_source: str = SOURCE_LEGACY):
    store = StateStore(tmp_path)
    store.ensure()
    settings = DashboardSettings(
        read_api_url="http://read-api:8080",
        read_api_token="read-token",
        secret_key="x" * 32,
        state_dir=tmp_path,
        cookie_secure=False,
        chart_data_source=chart_data_source,
    )
    session = type(
        "S",
        (),
        {
            "label": "alice",
            "user_id": 1,
            "email": "alice@example.com",
            "role": "owner",
            "session_version": 1,
            "is_owner": True,
        },
    )()
    shell = DashboardShell(store, client, session, settings)
    shell.create_scene()
    figure = shell.create_figure(0, 0)
    assert figure is not None
    # Figures now render from a linked dataset's sync window/aggregation.
    from transducer_dashboard import datasets, scenes
    def op(data):
        ds = datasets.create_dataset(data, name="DS1")
        ds["sync"]["window_days"] = 30
        ds["sync"]["window_end_mode"] = "today"
        ds["sync"]["aggregation_method"] = "mean"
        scenes.update_figure(data, shell._selected_scene_id, figure["id"], dataset_id=ds["id"])
        return ds["id"]
    shell._state, ds_id = shell.store.mutate(op)
    figure = shell._find_figure(figure["id"])
    assert figure is not None and figure["dataset_id"] == ds_id
    # Refresh selection so settings/chart use the updated figure.
    shell.select_figure(figure["id"])
    return shell, figure


def test_legacy_default_chart_path_is_unchanged(tmp_path) -> None:
    client = FakeChartClient()
    shell, figure = _make_shell(tmp_path, client)
    shell.select_figure(figure["id"])

    assert shell.settings_chart_source is None
    client.chart_calls.clear()
    assert shell._render_chart(shell._effective_figure(figure)) is not None
    assert len(client.chart_calls) == 1
    assert client.result_calls == []
    assert "include_nondetects" not in client.chart_calls[0]
    assert client.chart_calls[0]["group_by"] == figure["mappings"]["color"]


def test_feature_flag_off_falls_back_to_legacy_in_workspace(tmp_path) -> None:
    client = FakeChartClient()
    shell, figure = _make_shell(tmp_path, client, chart_data_source=SOURCE_LEGACY)
    shell.select_figure(figure["id"])

    shell.settings_chart_source = None
    from transducer_dashboard import scenes

    scenes.update_figure(
        shell._state,
        shell._selected_scene_id,
        figure["id"],
        chart_source=SOURCE_OBSERVATION_RESULTS,
        source_filters={"source_type": "direct_observation", "include_nondetects": True},
    )
    stored = shell._find_figure(figure["id"])
    assert stored is not None
    client.chart_calls.clear()
    shell._set_figure_chart(shell._figure_cards[figure["id"]], stored)

    assert len(client.chart_calls) == 1
    assert client.result_calls == []
    assert "include_nondetects" not in client.chart_calls[0]


def test_observation_results_mode_renders_chart_and_legend(tmp_path) -> None:
    client = FakeChartClient()
    shell, figure = _make_shell(
        tmp_path, client, chart_data_source=SOURCE_OBSERVATION_RESULTS
    )
    shell.select_figure(figure["id"])

    assert shell.settings_chart_source is not None
    assert shell.settings_chart_source.options == SOURCE_LABELS
    assert shell.settings_source_filters == {}

    client.chart_calls.clear()
    shell.settings_chart_source.value = SOURCE_OBSERVATION_RESULTS
    assert any("Observation" in label for label in shell.settings_mapping["color"].options)
    assert "parameter" in shell.settings_mapping["color"].options.values()
    assert "identification" not in shell.settings_mapping["color"].options.values()
    assert "parameter" in shell.settings_source_filters
    assert "Observation parameter" in [
        widget.label for widget in shell.settings_source_filters.values() if hasattr(widget, "label")
    ]
    assert NONDETECT_LABEL in [
        widget.label
        for widget in shell.settings_source_filters.values()
        if hasattr(widget, "label")
    ]

    client.result_calls.clear()
    shell.settings_source_filters["include_nondetects"].value = True
    shell.settings_source_filters["parameter"].value = "nitrate"
    shell.settings_source_filters["detection_flag"].value = "nondetect"
    client.result_calls.clear()
    shell.settings_publish.clicks += 1
    stored = shell._find_figure(figure["id"])
    assert stored is not None
    assert stored["chart_source"] == SOURCE_OBSERVATION_RESULTS
    assert stored["source_filters"]["include_nondetects"] is True
    assert stored["source_filters"]["parameter"] == "nitrate"

    assert len(client.result_calls) == 1
    assert client.chart_calls == []
    params = client.result_calls[0]
    assert params["include_nondetects"] is True
    assert params["parameter"] == "nitrate"
    assert params["detection_flag"] == "nondetect"
    view = shell._bokeh_views.get(figure["id"])
    assert view is not None
    assert "reporting limit" in view.pane.object.title.text

    from transducer_dashboard import scenes

    legend = scenes.add_legend(
        shell._state, shell._selected_scene_id, 0, 0, figure_id=figure["id"]
    )
    shell.select_legend(legend["id"])
    pane = shell._render_legend(legend)
    assert pane is not None
