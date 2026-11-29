from datetime import timedelta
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
