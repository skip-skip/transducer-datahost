import inspect
import json
import sys
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from transducer_api import geofig_charts
from transducer_api.app import create_app
from transducer_api.settings import ReadSettings

SITE_TZ = "America/New_York"
PNG = geofig_charts.PNG_SIGNATURE + b"not-a-real-image"


class FakeCursor:
    def __init__(self, rows: list[dict[str, Any]] | None = None) -> None:
        self.rows = rows or []
        self.statements: list[str] = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, statement: str, params: Any = None) -> None:
        self.statements.append(statement)

    def fetchall(self) -> list[dict[str, Any]]:
        if self.statements and "SELECT DISTINCT" in self.statements[-1]:
            return [
                {"grp": str(row.get("group", ""))}
                for row in sorted(
                    self.rows, key=lambda item: str(item.get("group", ""))
                )
            ]
        return list(self.rows)

    def fetchone(self) -> dict[str, Any] | None:
        return None


class FakeConnection:
    def __init__(self, rows: list[dict[str, Any]] | None = None) -> None:
        self.cursor_instance = FakeCursor(rows)

    def cursor(self, row_factory=None) -> FakeCursor:
        return self.cursor_instance

    def close(self) -> None:
        return None


class FakeDatabase:
    def __init__(self, rows: list[dict[str, Any]] | None = None) -> None:
        self.connection = FakeConnection(rows)

    def connect(self) -> FakeConnection:
        return self.connection


def make_settings(rows: list[dict[str, Any]] | None = None) -> ReadSettings:
    return ReadSettings(database=FakeDatabase(rows), tokens={"test": "token"})


def chart_params(**overrides: Any) -> dict[str, Any]:
    params: dict[str, Any] = {
        "start": "2026-11-10T00:00:00",
        "end": "2026-11-11T00:00:00",
        "points": 100,
    }
    params.update(overrides)
    return params


def auth_headers() -> dict[str, str]:
    return {"Authorization": "Bearer token"}


def test_frame_from_rows_anchors_local_times_and_sorts_groups() -> None:
    rows = [
        {"ts": "2026-11-10T01:00:00", "value": 2.0, "group": "b"},
        {"ts": "2026-11-10T00:00:00", "value": 1.0, "group": "a"},
        {"ts": "2026-11-10T02:00:00", "value": 3.0, "group": "a"},
    ]

    frame = geofig_charts.frame_from_rows(
        rows, site_timezone=SITE_TZ, color_column="identification"
    )

    assert frame is not None
    assert frame["series"].tolist() == ["a", "a", "b"]
    assert frame["value"].tolist() == [1.0, 3.0, 2.0]
    assert frame["time"].iloc[0].utcoffset() == timedelta(hours=-5)
    assert frame["time"].iloc[0].astimezone(ZoneInfo("UTC")).hour == 5


def test_frame_from_rows_skips_invalid_rows() -> None:
    rows = [
        {"ts": "not-a-date", "value": 1.0},
        {"ts": "2026-11-10T00:00:00", "value": "1.0"},
        {"ts": "2026-11-10T00:00:00", "value": True},
        {"ts": None, "value": 1.0},
        {"ts": "2026-11-10T02:00:00", "value": 3.0},
    ]

    frame = geofig_charts.frame_from_rows(rows, site_timezone=SITE_TZ)

    assert frame is not None
    assert frame["value"].tolist() == [3.0]
    assert frame["series"].tolist() == ["Series"]


def test_frame_from_rows_rejects_unknown_columns() -> None:
    rows = [{"ts": "2026-11-10T00:00:00", "value": 1.0}]

    assert geofig_charts.frame_from_rows(
        rows, site_timezone=SITE_TZ, x_column="bad"
    ) is None
    assert geofig_charts.frame_from_rows(
        rows, site_timezone=SITE_TZ, y_column="min_value"
    ) is None


def test_render_timeseries_png_returns_none_without_points() -> None:
    assert (
        geofig_charts.render_timeseries_png([], site_timezone=SITE_TZ) is None
    )


def test_render_timeseries_png_produces_a_png_with_geofig() -> None:
    pytest.importorskip("geofig_engine")
    rows = [
        {"ts": "2026-11-10T00:00:00", "value": 1.0, "group": "a"},
        {"ts": "2026-11-10T01:00:00", "value": 2.0, "group": "a"},
        {"ts": "2026-11-10T02:00:00", "value": 3.0, "group": "b"},
        {"ts": "2026-11-10T03:00:00", "value": 4.0, "group": "b"},
    ]

    image = geofig_charts.render_timeseries_png(
        rows,
        site_timezone=SITE_TZ,
        color_column="identification",
        x_label="Local time",
        y_label="Water level (ft)",
    )

    assert image is not None
    assert image.startswith(geofig_charts.PNG_SIGNATURE)


@pytest.mark.parametrize(
    ("channel", "column"),
    [
        ("alpha", "value"),
        ("width", "n"),
        ("style", "identification"),
    ],
)
def test_render_png_supports_varying_channels_on_datetime_x(
    channel: str, column: str
) -> None:
    pytest.importorskip("geofig_engine")
    rows = [
        {
            "ts": "2026-11-10T00:00:00",
            "value": 0.2,
            "group": "a",
            "n": 3,
            "identification": "a",
        },
        {
            "ts": "2026-11-10T01:00:00",
            "value": 0.4,
            "group": "b",
            "n": 5,
            "identification": "b",
        },
    ]

    image = geofig_charts.render_png(
        rows,
        site_timezone=SITE_TZ,
        template="timeseries",
        mapping={"x": "ts", "y": "value", channel: column},
    )

    assert image is not None
    assert image.startswith(geofig_charts.PNG_SIGNATURE)


def test_render_png_normalizes_alpha_out_of_range_with_geofig() -> None:
    pytest.importorskip("geofig_engine")
    rows = [
        {"ts": "2026-11-10T00:00:00", "value": 1.0, "group": "a", "n": 3},
        {"ts": "2026-11-10T01:00:00", "value": 2.0, "group": "b", "n": 5},
    ]

    image = geofig_charts.render_png(
        rows,
        site_timezone=SITE_TZ,
        template="timeseries",
        mapping={"x": "ts", "y": "value", "alpha": "n"},
    )

    assert image is not None
    assert image.startswith(geofig_charts.PNG_SIGNATURE)


class _GroupedSeries:
    def nunique(self) -> int:
        return 2


class _GroupedFrame(dict):
    def __init__(self) -> None:
        super().__init__(series=_GroupedSeries())


def test_render_png_omits_the_separate_legend(monkeypatch) -> None:
    captured: dict[str, Any] = {}

    def fake_png(specs, *, engine, legend):
        captured["legend"] = legend
        return PNG

    monkeypatch.setattr(
        geofig_charts, "frame_from_mapping", lambda *args, **kwargs: object()
    )
    monkeypatch.setattr(
        geofig_charts,
        "_engine",
        lambda: {"build_template_specs": lambda *args, **kwargs: []},
    )
    monkeypatch.setattr(geofig_charts, "_png_from_specs", fake_png)

    image = geofig_charts.render_png(
        [],
        site_timezone=SITE_TZ,
        template="timeseries",
        mapping={"x": "ts", "y": "value", "color": "identification"},
    )

    assert image == PNG
    assert captured["legend"] is False


def test_render_timeseries_png_omits_the_separate_legend(monkeypatch) -> None:
    captured: dict[str, Any] = {}

    def fake_png(specs, *, engine, legend):
        captured["legend"] = legend
        return PNG

    monkeypatch.setattr(
        geofig_charts, "frame_from_rows", lambda *args, **kwargs: _GroupedFrame()
    )
    monkeypatch.setattr(
        geofig_charts,
        "_engine",
        lambda: {"build_template_specs": lambda *args, **kwargs: []},
    )
    monkeypatch.setattr(geofig_charts, "_png_from_specs", fake_png)

    image = geofig_charts.render_timeseries_png(
        [{"ts": "2026-11-10T00:00:00", "value": 1.0, "group": "a"}],
        site_timezone=SITE_TZ,
        color_column="identification",
    )

    assert image == PNG
    assert captured["legend"] is False


@pytest.mark.parametrize(
    ("x_column", "expected_time_format"),
    [("value", None), ("ts", "%Y-%m-%d"), ("ts_utc", "%Y-%m-%d")],
)
def test_render_png_formats_time_only_for_a_datetime_x(
    monkeypatch, x_column: str, expected_time_format: str | None
) -> None:
    captured: dict[str, Any] = {}

    def fake_build(frame, template, *, mapping, settings):
        captured.update(settings)
        return []

    monkeypatch.setattr(
        geofig_charts, "frame_from_mapping", lambda *args, **kwargs: object()
    )
    monkeypatch.setattr(
        geofig_charts, "_engine", lambda: {"build_template_specs": fake_build}
    )
    monkeypatch.setattr(geofig_charts, "_png_from_specs", lambda *args, **kwargs: PNG)

    image = geofig_charts.render_png(
        [],
        site_timezone=SITE_TZ,
        template="bivariate",
        mapping={"x": x_column, "y": "value"},
    )

    assert image == PNG
    assert captured["time_format"] == expected_time_format


def test_render_png_merges_template_settings_into_renderer_settings(monkeypatch) -> None:
    captured: dict[str, Any] = {}

    def fake_build(frame, template, *, mapping, settings):
        captured.update(settings)
        return []

    monkeypatch.setattr(
        geofig_charts, "frame_from_mapping", lambda *args, **kwargs: object()
    )
    monkeypatch.setattr(
        geofig_charts, "_engine", lambda: {"build_template_specs": fake_build}
    )
    monkeypatch.setattr(geofig_charts, "_png_from_specs", lambda *args, **kwargs: PNG)

    image = geofig_charts.render_png(
        [],
        site_timezone=SITE_TZ,
        template="bivariate",
        mapping={"x": "ts", "y": "value"},
        settings={
            "grid": False,
            "aspect": "16:9",
            "width": 800,
            "height": 300,
        },
        template_settings={"line_width": 3.5},
    )

    assert image == PNG
    assert captured["grid"] is False
    # Linear is matplotlib's default and would break polar templates.
    assert "xscale" not in captured
    assert "yscale" not in captured
    assert captured["line_width"] == 3.5
    # The 16:9 preset wins over the requested height (800 / (16 / 9) = 450).
    assert captured["figsize"] == (8.0, 4.5)


def test_render_png_forwards_non_linear_scales(monkeypatch) -> None:
    captured: dict[str, Any] = {}

    def fake_build(frame, template, *, mapping, settings):
        captured.update(settings)
        return []

    monkeypatch.setattr(
        geofig_charts, "frame_from_mapping", lambda *args, **kwargs: object()
    )
    monkeypatch.setattr(
        geofig_charts, "_engine", lambda: {"build_template_specs": fake_build}
    )
    monkeypatch.setattr(geofig_charts, "_png_from_specs", lambda *args, **kwargs: PNG)

    image = geofig_charts.render_png(
        [],
        site_timezone=SITE_TZ,
        template="bivariate",
        mapping={"x": "ts", "y": "value"},
        settings={"xscale": "log", "yscale": "log"},
    )

    assert image == PNG
    assert captured["xscale"] == "log"
    assert captured["yscale"] == "log"


def test_normalize_settings_fills_defaults_and_applies_aspect() -> None:
    settings = geofig_charts.normalize_settings({"width": 800, "aspect": "1:1"})

    assert settings == {
        "title": "",
        "x_label": "",
        "y_label": "",
        "width": 800,
        "height": 800,
        "grid": True,
        "aspect": "1:1",
        "xscale": "linear",
        "yscale": "linear",
    }


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("grid", "yes"),
        ("aspect", "5:4"),
        ("xscale", "sqrt"),
        ("yscale", "symlog"),
    ],
)
def test_normalize_settings_rejects_unsupported_values(key: str, value: Any) -> None:
    with pytest.raises(ValueError):
        geofig_charts.normalize_settings({key: value})


SETTINGS_DESCRIPTION = {
    "mapping": {
        "fields": [
            {"key": "x", "required": True, "accepted_types": ["datetime", "number"]},
            {"key": "y", "required": True, "accepted_types": ["number"]},
        ]
    },
    "settings": {
        "fields": [
            {
                "key": "line_width",
                "default": 2.0,
                "required": False,
                "options": [],
            },
            {
                "key": "color_scale",
                "default": "linear",
                "required": False,
                "options": ["linear", "log"],
            },
            {
                "key": "units",
                "default": "ft",
                "required": True,
                "options": [],
            },
        ]
    },
}


def test_validate_template_settings_accepts_declared_fields() -> None:
    assert geofig_charts.validate_template_settings(
        SETTINGS_DESCRIPTION,
        {"line_width": 3.5, "color_scale": "log", "units": "m"},
    ) == {"line_width": 3.5, "color_scale": "log", "units": "m"}


def test_validate_template_settings_fills_a_required_default() -> None:
    assert geofig_charts.validate_template_settings(SETTINGS_DESCRIPTION, {}) == {
        "units": "ft"
    }


def test_validate_template_settings_rejects_unknown_fields() -> None:
    with pytest.raises(ValueError, match="not accepted by this template"):
        geofig_charts.validate_template_settings(
            SETTINGS_DESCRIPTION, {"bogus": 1}
        )


def test_validate_template_settings_rejects_an_unsupported_option() -> None:
    with pytest.raises(ValueError, match="not an allowed option"):
        geofig_charts.validate_template_settings(
            SETTINGS_DESCRIPTION, {"color_scale": "sqrt"}
        )


def test_chart_endpoint_requires_a_token() -> None:
    client = TestClient(create_app(make_settings()))

    response = client.get("/charts/timeseries.png", params=chart_params())

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


def test_chart_endpoint_rejects_an_unknown_x_column() -> None:
    client = TestClient(create_app(make_settings()))

    response = client.get(
        "/charts/timeseries.png",
        params=chart_params(x="bad"),
        headers=auth_headers(),
    )

    assert response.status_code == 400
    assert "x" in response.json()["detail"]


def test_chart_endpoint_rejects_an_out_of_range_size() -> None:
    client = TestClient(create_app(make_settings()))

    response = client.get(
        "/charts/timeseries.png",
        params=chart_params(width=10),
        headers=auth_headers(),
    )

    assert response.status_code == 400
    assert "width" in response.json()["detail"]


def test_chart_endpoint_rejects_an_oversized_label() -> None:
    client = TestClient(create_app(make_settings()))

    response = client.get(
        "/charts/timeseries.png",
        params=chart_params(title="x" * 121),
        headers=auth_headers(),
    )

    assert response.status_code == 400
    assert "title" in response.json()["detail"]


def test_chart_endpoint_returns_204_when_there_are_no_points() -> None:
    client = TestClient(create_app(make_settings()))

    response = client.get(
        "/charts/timeseries.png", params=chart_params(), headers=auth_headers()
    )

    assert response.status_code == 204
    assert response.headers["cache-control"] == "private, max-age=60"


def test_chart_endpoint_streams_a_rendered_png(monkeypatch) -> None:
    rows = [{"ts": "2026-11-10T00:00:00", "value": 1.5}]
    captured: dict[str, Any] = {}

    def fake_render(*args, **kwargs):
        captured.update(kwargs)
        return PNG

    monkeypatch.setattr(geofig_charts, "render_timeseries_png", fake_render)
    client = TestClient(create_app(make_settings(rows)))

    response = client.get(
        "/charts/timeseries.png",
        params=chart_params(
            x="ts_utc",
            y="value",
            aggregation="max",
            width=640,
            height=240,
            title="Water level",
            x_label="When",
            y_label="Feet",
        ),
        headers=auth_headers(),
    )

    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.content == PNG
    assert captured == {
        "site_timezone": "America/New_York",
        "x_column": "ts_utc",
        "y_column": "value",
        "color_column": None,
        "title": "Water level",
        "x_label": "When",
        "y_label": "Feet",
        "width": 640,
        "height": 240,
    }


def test_chart_endpoint_returns_a_real_geofig_png() -> None:
    pytest.importorskip("geofig_engine")
    rows = [
        {"ts": "2026-11-10T00:00:00", "value": 1.0, "group": "a"},
        {"ts": "2026-11-10T01:00:00", "value": 2.0, "group": "a"},
        {"ts": "2026-11-10T02:00:00", "value": 3.0, "group": "b"},
        {"ts": "2026-11-10T03:00:00", "value": 4.0, "group": "b"},
    ]
    client = TestClient(create_app(make_settings(rows)))

    response = client.get(
        "/charts/timeseries.png",
        params=chart_params(group_by="identification", title="Real render"),
        headers=auth_headers(),
    )

    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.content.startswith(geofig_charts.PNG_SIGNATURE)


def test_chart_endpoint_caches_identical_requests(monkeypatch) -> None:
    rows = [{"ts": "2026-11-10T00:00:00", "value": 1.5}]
    calls: list[dict[str, Any]] = []

    def fake_render(*args, **kwargs):
        calls.append(kwargs)
        return PNG

    monkeypatch.setattr(geofig_charts, "render_timeseries_png", fake_render)
    client = TestClient(create_app(make_settings(rows)))

    for _ in range(2):
        response = client.get(
            "/charts/timeseries.png", params=chart_params(), headers=auth_headers()
        )
        assert response.status_code == 200
        assert response.content == PNG

    assert len(calls) == 1


def test_chart_endpoint_hides_renderer_errors(monkeypatch) -> None:
    rows = [{"ts": "2026-11-10T00:00:00", "value": 1.5}]

    def fail(*args, **kwargs):
        raise RuntimeError("renderer exploded")

    monkeypatch.setattr(geofig_charts, "render_timeseries_png", fail)
    client = TestClient(create_app(make_settings(rows)))

    response = client.get(
        "/charts/timeseries.png", params=chart_params(), headers=auth_headers()
    )

    assert response.status_code == 500
    assert response.json() == {"detail": "chart rendering failed"}


TIMESERIES_DESCRIPTION = {
    "mapping": {
        "allow_additional": True,
        "fields": [
            {
                "key": "x",
                "required": True,
                "accepted_types": ["datetime", "number"],
                "default": "x",
            },
            {
                "key": "y",
                "required": True,
                "accepted_types": ["number"],
                "default": "y",
            },
            {
                "key": "color",
                "required": False,
                "accepted_types": ["category", "number"],
                "default": None,
            },
        ],
    }
}


def render_body(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "template": "timeseries",
        "mapping": {"x": "ts", "y": "value", "color": "identification"},
        "settings": {"title": "Level", "x_label": "Time", "y_label": "Feet"},
    }
    body.update(overrides)
    return body


def stub_template_description(monkeypatch) -> None:
    monkeypatch.setattr(
        geofig_charts, "describe_template", lambda template: TIMESERIES_DESCRIPTION
    )


def test_validate_mapping_accepts_columns_and_template_defaults() -> None:
    mapping = geofig_charts.validate_mapping(
        TIMESERIES_DESCRIPTION,
        {"x": "ts_utc", "y": "value", "color": None},
    )

    assert mapping == {"x": "ts_utc", "y": "value"}


def test_validate_mapping_rejects_unknown_columns_and_bad_types() -> None:
    with pytest.raises(ValueError, match="unsupported column"):
        geofig_charts.validate_mapping(
            TIMESERIES_DESCRIPTION, {"x": "bad", "y": "value"}
        )
    with pytest.raises(ValueError, match="number data"):
        geofig_charts.validate_mapping(
            TIMESERIES_DESCRIPTION, {"x": "ts", "y": "location"}
        )


def test_describe_template_unwraps_the_engine_envelope(monkeypatch) -> None:
    def engine_describe_template(template: str) -> dict[str, Any]:
        return {
            "schema": "geofig-engine/template-description",
            "schema_version": 3,
            "template": {"key": template, "mapping": {"fields": []}},
        }

    monkeypatch.setitem(
        sys.modules,
        "geofig_engine",
        SimpleNamespace(describe_template=engine_describe_template),
    )

    assert geofig_charts.describe_template("timeseries") == {
        "key": "timeseries",
        "mapping": {"fields": []},
    }


def test_render_endpoint_rejects_a_bad_mapping_against_a_real_template() -> None:
    engine = pytest.importorskip("geofig_engine")
    if not hasattr(engine, "describe_template"):
        pytest.skip("geofig template descriptions are unavailable")
    rows = [{"ts": "2026-11-10T00:00:00", "value": 1.0, "group": "a"}]
    client = TestClient(create_app(make_settings(rows)))

    response = client.post(
        "/charts/render.png",
        params=chart_params(),
        json=render_body(mapping={"x": "location", "y": "value"}),
        headers=auth_headers(),
    )

    assert response.status_code == 400
    assert "mapping.x" in response.json()["detail"]


def test_templates_endpoint_requires_a_token() -> None:
    client = TestClient(create_app(make_settings()))

    response = client.get("/charts/templates")

    assert response.status_code == 401


def test_templates_endpoint_returns_the_catalog_and_columns(monkeypatch) -> None:
    monkeypatch.setattr(
        geofig_charts,
        "describe_templates",
        lambda: {
            "schema": "geofig-engine/template-description",
            "schema_version": 1,
            "templates": [],
        },
    )
    client = TestClient(create_app(make_settings()))

    response = client.get("/charts/templates", headers=auth_headers())

    assert response.status_code == 200
    payload = response.json()
    assert payload["schema"] == "geofig-engine/template-description"
    assert {column["key"] for column in payload["columns"]} >= {"ts", "value"}


def test_templates_endpoint_returns_503_without_geofig(monkeypatch) -> None:
    def unavailable():
        raise geofig_charts.GeofigUnavailable("no metadata")

    monkeypatch.setattr(geofig_charts, "describe_templates", unavailable)
    client = TestClient(create_app(make_settings()))

    response = client.get("/charts/templates", headers=auth_headers())

    assert response.status_code == 503
    assert response.json() == {"detail": "template catalog is unavailable"}


def test_render_endpoint_requires_a_token() -> None:
    client = TestClient(create_app(make_settings()))

    response = client.post("/charts/render.png", params=chart_params(), json=render_body())

    assert response.status_code == 401


def test_render_endpoint_rejects_an_unknown_template(monkeypatch) -> None:
    def describe(template: str):
        raise KeyError(template)

    monkeypatch.setattr(geofig_charts, "describe_template", describe)
    client = TestClient(create_app(make_settings()))

    response = client.post(
        "/charts/render.png",
        params=chart_params(),
        json=render_body(template="missing"),
        headers=auth_headers(),
    )

    assert response.status_code == 400
    assert response.json() == {"detail": "unknown chart template"}


def test_render_endpoint_rejects_an_invalid_mapping(monkeypatch) -> None:
    stub_template_description(monkeypatch)
    client = TestClient(create_app(make_settings()))

    response = client.post(
        "/charts/render.png",
        params=chart_params(),
        json=render_body(mapping={"x": "bad", "y": "value"}),
        headers=auth_headers(),
    )

    assert response.status_code == 400
    assert "unsupported column" in response.json()["detail"]


def test_render_endpoint_rejects_an_invalid_setting(monkeypatch) -> None:
    stub_template_description(monkeypatch)
    client = TestClient(create_app(make_settings()))

    response = client.post(
        "/charts/render.png",
        params=chart_params(),
        json=render_body(settings={"title": "Level", "width": 10}),
        headers=auth_headers(),
    )

    assert response.status_code == 400
    assert "width must be between" in response.json()["detail"]


def test_render_endpoint_rejects_an_invalid_template_setting(monkeypatch) -> None:
    monkeypatch.setattr(
        geofig_charts,
        "describe_template",
        lambda template: SETTINGS_DESCRIPTION,
    )
    client = TestClient(create_app(make_settings()))

    response = client.post(
        "/charts/render.png",
        params=chart_params(),
        json=render_body(template_settings={"bogus": 1}),
        headers=auth_headers(),
    )

    assert response.status_code == 400
    assert "not accepted by this template" in response.json()["detail"]


def test_render_endpoint_passes_validated_template_settings(monkeypatch) -> None:
    rows = [{"ts": "2026-11-10T00:00:00", "value": 1.0, "group": "a"}]
    captured: dict[str, Any] = {}

    def fake_render(*args, **kwargs):
        captured.update(kwargs)
        return PNG

    monkeypatch.setattr(
        geofig_charts,
        "describe_template",
        lambda template: SETTINGS_DESCRIPTION,
    )
    monkeypatch.setattr(geofig_charts, "render_png", fake_render)
    client = TestClient(create_app(make_settings(rows)))

    response = client.post(
        "/charts/render.png",
        params=chart_params(),
        json=render_body(template_settings={"line_width": 3.5}),
        headers=auth_headers(),
    )

    assert response.status_code == 200
    assert captured["template_settings"] == {
        "line_width": 3.5,
        "units": "ft",
    }


def test_render_endpoint_cache_key_includes_template_settings(monkeypatch) -> None:
    rows = [{"ts": "2026-11-10T00:00:00", "value": 1.0, "group": "a"}]
    calls: list[dict[str, Any]] = []

    def fake_render(*args, **kwargs):
        calls.append(kwargs)
        return PNG

    monkeypatch.setattr(
        geofig_charts,
        "describe_template",
        lambda template: SETTINGS_DESCRIPTION,
    )
    monkeypatch.setattr(geofig_charts, "render_png", fake_render)
    client = TestClient(create_app(make_settings(rows)))

    for units in ("ft", "m"):
        response = client.post(
            "/charts/render.png",
            params=chart_params(),
            json=render_body(template_settings={"units": units}),
            headers=auth_headers(),
        )
        assert response.status_code == 200

    assert len(calls) == 2
    assert [call["template_settings"]["units"] for call in calls] == ["ft", "m"]


def test_render_endpoint_returns_204_when_there_are_no_points(monkeypatch) -> None:
    stub_template_description(monkeypatch)
    client = TestClient(create_app(make_settings()))

    response = client.post(
        "/charts/render.png",
        params=chart_params(),
        json=render_body(),
        headers=auth_headers(),
    )

    assert response.status_code == 204
    assert response.headers["cache-control"] == "private, max-age=60"


def test_render_endpoint_streams_a_template_png(monkeypatch) -> None:
    rows = [
        {"ts": "2026-11-10T00:00:00", "value": 1.0, "group": "a"},
        {"ts": "2026-11-10T01:00:00", "value": 2.0, "group": "a"},
    ]
    captured: dict[str, Any] = {}

    def fake_render(*args, **kwargs):
        captured.update(kwargs)
        return PNG

    settings = make_settings(rows)
    stub_template_description(monkeypatch)
    monkeypatch.setattr(geofig_charts, "render_png", fake_render)
    client = TestClient(create_app(settings))

    response = client.post(
        "/charts/render.png",
        params=chart_params(aggregation="max"),
        json=render_body(),
        headers=auth_headers(),
    )

    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.content == PNG
    assert captured["template"] == "timeseries"
    assert captured["mapping"] == {
        "x": "ts",
        "y": "value",
        "color": "identification",
    }
    assert captured["settings"] == {
        "title": "Level",
        "x_label": "Time",
        "y_label": "Feet",
        "width": 900,
        "height": 300,
        "grid": True,
        "aspect": "auto",
        "xscale": "linear",
        "yscale": "linear",
    }
    assert captured["template_settings"] == {}
    statements = settings.database.connection.cursor_instance.statements
    assert any("GROUP BY bucket, grp" in statement for statement in statements)


def test_render_endpoint_hides_renderer_errors(monkeypatch) -> None:
    rows = [{"ts": "2026-11-10T00:00:00", "value": 1.5}]

    def fail(*args, **kwargs):
        raise RuntimeError("renderer exploded")

    stub_template_description(monkeypatch)
    monkeypatch.setattr(geofig_charts, "render_png", fail)
    client = TestClient(create_app(make_settings(rows)))

    response = client.post(
        "/charts/render.png",
        params=chart_params(),
        json=render_body(),
        headers=auth_headers(),
    )

    assert response.status_code == 500
    assert response.json() == {"detail": "chart rendering failed"}


def test_render_endpoint_rejects_unsupported_chart_settings(monkeypatch) -> None:
    rows = [{"ts": "2026-11-10T00:00:00", "value": 1.5}]

    def fail(*args, **kwargs):
        raise NotImplementedError("The xscale cannot be set on a polar plot")

    stub_template_description(monkeypatch)
    monkeypatch.setattr(geofig_charts, "render_png", fail)
    client = TestClient(create_app(make_settings(rows)))

    response = client.post(
        "/charts/render.png",
        params=chart_params(),
        json=render_body(settings={"title": "Level", "xscale": "log"}),
        headers=auth_headers(),
    )

    assert response.status_code == 400
    assert response.json() == {
        "detail": "chart settings are not supported by this template"
    }


def test_render_endpoint_returns_a_real_geofig_png() -> None:
    engine = pytest.importorskip("geofig_engine")
    if not hasattr(engine, "describe_templates"):
        pytest.skip("geofig template descriptions are unavailable")
    rows = [
        {"ts": "2026-11-10T00:00:00", "value": 1.0, "group": "a"},
        {"ts": "2026-11-10T01:00:00", "value": 2.0, "group": "a"},
    ]
    client = TestClient(create_app(make_settings(rows)))

    response = client.post(
        "/charts/render.png",
        params=chart_params(),
        json=render_body(mapping={"x": "ts", "y": "value"}),
        headers=auth_headers(),
    )

    assert response.status_code == 200
    assert response.content.startswith(geofig_charts.PNG_SIGNATURE)


def test_normalize_renderer_accepts_only_advertised_targets() -> None:
    assert geofig_charts.normalize_renderer("matplotlib") == "matplotlib"
    assert geofig_charts.normalize_renderer("bokeh") == "bokeh"

    with pytest.raises(ValueError, match="renderer must be one of"):
        geofig_charts.normalize_renderer("plotly")
    with pytest.raises(ValueError, match="renderer must be one of"):
        geofig_charts.normalize_renderer(None)


def test_render_endpoint_rejects_an_unknown_renderer(monkeypatch) -> None:
    stub_template_description(monkeypatch)
    client = TestClient(create_app(make_settings()))

    response = client.post(
        "/charts/render.png",
        params=chart_params(),
        json=render_body(renderer="plotly"),
        headers=auth_headers(),
    )

    assert response.status_code == 400
    assert "renderer must be one of" in response.json()["detail"]


def test_bokeh_render_endpoint_requires_the_bokeh_target(monkeypatch) -> None:
    stub_template_description(monkeypatch)
    client = TestClient(create_app(make_settings()))

    response = client.post(
        "/charts/render.bokeh",
        params=chart_params(),
        json=render_body(renderer="matplotlib"),
        headers=auth_headers(),
    )

    assert response.status_code == 400
    assert response.json() == {
        "detail": "renderer must be bokeh for /charts/render.bokeh"
    }


def test_bokeh_render_endpoint_returns_a_document(monkeypatch) -> None:
    rows = [{"ts": "2026-11-10T00:00:00", "value": 1.0, "group": "a"}]
    captured: dict[str, Any] = {}
    item = {"target_id": None, "root_id": "p1", "doc": {"roots": {}}}

    def fake_render(*args, **kwargs):
        captured.update(kwargs)
        return item

    stub_template_description(monkeypatch)
    monkeypatch.setattr(geofig_charts, "render_bokeh", fake_render)
    client = TestClient(create_app(make_settings(rows)))

    response = client.post(
        "/charts/render.bokeh",
        params=chart_params(),
        json=render_body(renderer="bokeh"),
        headers=auth_headers(),
    )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    assert response.headers["cache-control"] == "private, max-age=60"
    assert response.json() == item
    assert captured["template"] == "timeseries"
    assert captured["mapping"]["x"] == "ts"


def test_bokeh_render_endpoint_returns_204_for_an_empty_window(monkeypatch) -> None:
    stub_template_description(monkeypatch)
    client = TestClient(create_app(make_settings(rows=[])))

    response = client.post(
        "/charts/render.bokeh",
        params=chart_params(),
        json=render_body(renderer="bokeh"),
        headers=auth_headers(),
    )

    assert response.status_code == 204


def test_bokeh_render_endpoint_maps_renderer_errors(monkeypatch) -> None:
    rows = [{"ts": "2026-11-10T00:00:00", "value": 1.5}]
    stub_template_description(monkeypatch)
    client = TestClient(create_app(make_settings(rows)))

    def unavailable(*args, **kwargs):
        raise geofig_charts.GeofigUnavailable("no bokeh")

    monkeypatch.setattr(geofig_charts, "render_bokeh", unavailable)
    response = client.post(
        "/charts/render.bokeh",
        params=chart_params(),
        json=render_body(renderer="bokeh"),
        headers=auth_headers(),
    )
    assert response.status_code == 503
    assert response.json() == {"detail": "the Bokeh renderer is unavailable"}

    def unsupported(*args, **kwargs):
        raise NotImplementedError("no polar bokeh")

    monkeypatch.setattr(geofig_charts, "render_bokeh", unsupported)
    response = client.post(
        "/charts/render.bokeh",
        params=chart_params(),
        json=render_body(renderer="bokeh"),
        headers=auth_headers(),
    )
    assert response.status_code == 400
    assert response.json() == {
        "detail": "this template is not supported by the Bokeh renderer"
    }

    def fail(*args, **kwargs):
        raise RuntimeError("renderer exploded")

    monkeypatch.setattr(geofig_charts, "render_bokeh", fail)
    response = client.post(
        "/charts/render.bokeh",
        params=chart_params(),
        json=render_body(renderer="bokeh"),
        headers=auth_headers(),
    )
    assert response.status_code == 500
    assert response.json() == {"detail": "chart rendering failed"}


def test_bokeh_render_endpoint_cache_key_includes_renderer(monkeypatch) -> None:
    rows = [{"ts": "2026-11-10T00:00:00", "value": 1.0, "group": "a"}]
    calls: list[dict[str, Any]] = []
    item = {"target_id": None, "root_id": "p1", "doc": {"roots": {}}}

    def fake_render(*args, **kwargs):
        calls.append(kwargs)
        return item

    stub_template_description(monkeypatch)
    monkeypatch.setattr(geofig_charts, "render_bokeh", fake_render)
    client = TestClient(create_app(make_settings(rows)))

    for _ in range(2):
        response = client.post(
            "/charts/render.bokeh",
            params=chart_params(),
            json=render_body(renderer="bokeh"),
            headers=auth_headers(),
        )
        assert response.status_code == 200

    assert len(calls) == 1


def test_bokeh_render_endpoint_returns_a_real_geofig_document() -> None:
    engine = pytest.importorskip("geofig_engine")
    if not hasattr(engine, "describe_templates"):
        pytest.skip("geofig template descriptions are unavailable")
    pytest.importorskip("bokeh")
    rows = [
        {"ts": "2026-11-10T00:00:00", "value": 1.0, "group": "a"},
        {"ts": "2026-11-10T01:00:00", "value": 2.0, "group": "a"},
    ]
    client = TestClient(create_app(make_settings(rows)))

    response = client.post(
        "/charts/render.bokeh",
        params=chart_params(),
        json=render_body(
            mapping={"x": "ts", "y": "value"}, renderer="bokeh"
        ),
        headers=auth_headers(),
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["root_id"]
    assert payload["doc"]["roots"]
    assert payload["root_id"] in json.dumps(payload["doc"])


def test_normalize_hidden_channels_deduplicates_and_validates() -> None:
    assert geofig_charts.normalize_hidden_channels(None) == ()
    assert geofig_charts.normalize_hidden_channels(
        ["color", "color", "marker"]
    ) == ("color", "marker")

    with pytest.raises(ValueError, match="must be a list"):
        geofig_charts.normalize_hidden_channels("color")
    with pytest.raises(ValueError, match="must be among"):
        geofig_charts.normalize_hidden_channels(["size"])


def test_render_legend_png_returns_none_without_points() -> None:
    assert (
        geofig_charts.render_legend_png(
            [],
            site_timezone=SITE_TZ,
            template="timeseries",
            mapping={"x": "ts", "y": "value"},
        )
        is None
    )


def test_render_legend_png_returns_none_when_every_channel_is_hidden(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        geofig_charts, "frame_from_mapping", lambda *args, **kwargs: object()
    )

    assert (
        geofig_charts.render_legend_png(
            [{"ts": "2026-11-10T00:00:00", "value": 1.0}],
            site_timezone=SITE_TZ,
            template="timeseries",
            mapping={"x": "ts", "y": "value", "color": "identification"},
            hidden_channels=list(geofig_charts.LEGEND_CHANNELS),
        )
        is None
    )


def test_render_legend_png_rejects_an_out_of_range_fontsize(monkeypatch) -> None:
    monkeypatch.setattr(
        geofig_charts, "frame_from_mapping", lambda *args, **kwargs: object()
    )

    with pytest.raises(ValueError, match="fontsize must be between"):
        geofig_charts.render_legend_png(
            [{"ts": "2026-11-10T00:00:00", "value": 1.0}],
            site_timezone=SITE_TZ,
            template="timeseries",
            mapping={"x": "ts", "y": "value"},
            fontsize=99,
        )


def test_legend_endpoints_require_a_token() -> None:
    client = TestClient(create_app(make_settings()))

    for path in ("/charts/legend.png", "/charts/legend"):
        response = client.post(path, params=chart_params(), json=render_body())
        assert response.status_code == 401


def test_legend_endpoint_rejects_unknown_hidden_channels() -> None:
    rows = [{"ts": "2026-11-10T00:00:00", "value": 1.0, "group": "a"}]
    client = TestClient(create_app(make_settings(rows)))

    response = client.post(
        "/charts/legend.png",
        params=chart_params(),
        json=render_body(hidden_channels=["size"]),
        headers=auth_headers(),
    )

    assert response.status_code == 400
    assert "hidden_channels" in response.json()["detail"]


def test_legend_endpoints_reject_an_unknown_renderer() -> None:
    client = TestClient(create_app(make_settings()))

    for path in ("/charts/legend.png", "/charts/legend"):
        response = client.post(
            path,
            params=chart_params(),
            json=render_body(renderer="plotly"),
            headers=auth_headers(),
        )

        assert response.status_code == 400
        assert "renderer must be one of" in response.json()["detail"]


def test_legend_endpoint_rejects_an_out_of_range_fontsize() -> None:
    rows = [{"ts": "2026-11-10T00:00:00", "value": 1.0, "group": "a"}]
    client = TestClient(create_app(make_settings(rows)))

    response = client.post(
        "/charts/legend.png",
        params=chart_params(),
        json=render_body(fontsize=99),
        headers=auth_headers(),
    )

    assert response.status_code == 400
    assert "fontsize" in response.json()["detail"]


def test_legend_endpoint_returns_204_when_there_are_no_points(
    monkeypatch,
) -> None:
    stub_template_description(monkeypatch)
    client = TestClient(create_app(make_settings()))

    response = client.post(
        "/charts/legend.png",
        params=chart_params(),
        json=render_body(),
        headers=auth_headers(),
    )

    assert response.status_code == 204
    assert response.headers["cache-control"] == "private, max-age=60"


def test_legend_endpoint_streams_a_rendered_png(monkeypatch) -> None:
    rows = [{"ts": "2026-11-10T00:00:00", "value": 1.0, "group": "a"}]
    captured: dict[str, Any] = {}

    def fake_render(*args, **kwargs):
        captured.update(kwargs)
        return PNG

    stub_template_description(monkeypatch)
    monkeypatch.setattr(geofig_charts, "render_legend_png", fake_render)
    client = TestClient(create_app(make_settings(rows)))

    response = client.post(
        "/charts/legend.png",
        params=chart_params(),
        json=render_body(hidden_channels=["marker", "marker"], fontsize=12),
        headers=auth_headers(),
    )

    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.content == PNG
    assert captured["hidden_channels"] == ("marker",)
    assert captured["fontsize"] == 12
    assert captured["mapping"] == {
        "x": "ts",
        "y": "value",
        "color": "identification",
    }


def test_legend_endpoint_cache_key_includes_hidden_channels(monkeypatch) -> None:
    rows = [{"ts": "2026-11-10T00:00:00", "value": 1.0, "group": "a"}]
    calls: list[dict[str, Any]] = []

    def fake_render(*args, **kwargs):
        calls.append(kwargs)
        return PNG

    stub_template_description(monkeypatch)
    monkeypatch.setattr(geofig_charts, "render_legend_png", fake_render)
    client = TestClient(create_app(make_settings(rows)))

    for hidden in (["color"], ["marker"]):
        response = client.post(
            "/charts/legend.png",
            params=chart_params(),
            json=render_body(hidden_channels=hidden),
            headers=auth_headers(),
        )
        assert response.status_code == 200

    assert len(calls) == 2
    assert [call["hidden_channels"] for call in calls] == [("color",), ("marker",)]


def test_legend_endpoint_hides_renderer_errors(monkeypatch) -> None:
    rows = [{"ts": "2026-11-10T00:00:00", "value": 1.0, "group": "a"}]

    def fail(*args, **kwargs):
        raise RuntimeError("renderer exploded")

    stub_template_description(monkeypatch)
    monkeypatch.setattr(geofig_charts, "render_legend_png", fail)
    client = TestClient(create_app(make_settings(rows)))

    response = client.post(
        "/charts/legend.png",
        params=chart_params(),
        json=render_body(),
        headers=auth_headers(),
    )

    assert response.status_code == 500
    assert response.json() == {"detail": "legend rendering failed"}


def test_legend_endpoint_rejects_unsupported_chart_settings(monkeypatch) -> None:
    rows = [{"ts": "2026-11-10T00:00:00", "value": 1.0, "group": "a"}]

    def fail(*args, **kwargs):
        raise NotImplementedError("The xscale cannot be set on a polar plot")

    stub_template_description(monkeypatch)
    monkeypatch.setattr(geofig_charts, "render_legend_png", fail)
    client = TestClient(create_app(make_settings(rows)))

    response = client.post(
        "/charts/legend.png",
        params=chart_params(),
        json=render_body(settings={"title": "Level", "xscale": "log"}),
        headers=auth_headers(),
    )

    assert response.status_code == 400
    assert response.json() == {
        "detail": "chart settings are not supported by this template"
    }


def test_legend_model_endpoint_returns_groups_and_channels(monkeypatch) -> None:
    rows = [{"ts": "2026-11-10T00:00:00", "value": 1.0, "group": "a"}]
    expected = {
        "channels": ["color", "marker"],
        "groups": [{"column": "color", "entries": []}],
    }
    captured: dict[str, Any] = {}

    def fake_model(*args, **kwargs):
        captured.update(kwargs)
        return expected

    stub_template_description(monkeypatch)
    monkeypatch.setattr(geofig_charts, "legend_model", fake_model)
    client = TestClient(create_app(make_settings(rows)))

    response = client.post(
        "/charts/legend",
        params=chart_params(),
        json=render_body(hidden_channels=["style"]),
        headers=auth_headers(),
    )

    assert response.status_code == 200
    assert response.json() == expected
    assert captured["hidden_channels"] == ("style",)


def test_legend_model_endpoint_rejects_unsupported_chart_settings(
    monkeypatch,
) -> None:
    rows = [{"ts": "2026-11-10T00:00:00", "value": 1.0, "group": "a"}]

    def fail(*args, **kwargs):
        raise NotImplementedError("The xscale cannot be set on a polar plot")

    stub_template_description(monkeypatch)
    monkeypatch.setattr(geofig_charts, "legend_model", fail)
    client = TestClient(create_app(make_settings(rows)))

    response = client.post(
        "/charts/legend",
        params=chart_params(),
        json=render_body(settings={"title": "Level", "xscale": "log"}),
        headers=auth_headers(),
    )

    assert response.status_code == 400
    assert response.json() == {
        "detail": "chart settings are not supported by this template"
    }


def test_legend_model_endpoint_is_empty_without_points(monkeypatch) -> None:
    stub_template_description(monkeypatch)
    client = TestClient(create_app(make_settings()))

    response = client.post(
        "/charts/legend",
        params=chart_params(),
        json=render_body(),
        headers=auth_headers(),
    )

    assert response.status_code == 200
    assert response.json() == {"channels": [], "groups": []}


def legend_engine_available() -> bool:
    """Return whether the installed geofig supports legend channel filters."""

    try:
        from geofig_engine.renderers.matplotlib.legend import LegendAccumulator
    except ImportError:
        return False
    return "channels" in inspect.signature(LegendAccumulator.__init__).parameters


def test_render_legend_png_produces_a_real_geofig_png() -> None:
    pytest.importorskip("geofig_engine")
    if not legend_engine_available():
        pytest.skip("geofig legend channel filters are unavailable")
    rows = [
        {"ts": "2026-11-10T00:00:00", "value": 1.0, "group": "a"},
        {"ts": "2026-11-10T01:00:00", "value": 2.0, "group": "a"},
        {"ts": "2026-11-10T02:00:00", "value": 3.0, "group": "b"},
        {"ts": "2026-11-10T03:00:00", "value": 4.0, "group": "b"},
    ]

    image = geofig_charts.render_legend_png(
        rows,
        site_timezone=SITE_TZ,
        template="timeseries",
        mapping={"x": "ts", "y": "value", "color": "identification"},
        hidden_channels=["marker"],
    )

    assert image is not None
    assert image.startswith(geofig_charts.PNG_SIGNATURE)


def test_legend_model_reports_the_channels_a_figure_supports() -> None:
    pytest.importorskip("geofig_engine")
    if not legend_engine_available():
        pytest.skip("geofig legend channel filters are unavailable")
    rows = [
        {"ts": "2026-11-10T00:00:00", "value": 1.0, "group": "a"},
        {"ts": "2026-11-10T02:00:00", "value": 3.0, "group": "b"},
    ]

    model = geofig_charts.legend_model(
        rows,
        site_timezone=SITE_TZ,
        template="timeseries",
        mapping={"x": "ts", "y": "value", "color": "identification"},
    )

    assert "color" in model["channels"]
    assert model["channels"] == [
        channel
        for channel in geofig_charts.LEGEND_CHANNELS
        if channel in model["channels"]
    ]
    assert model["groups"]
