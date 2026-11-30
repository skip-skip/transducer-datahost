from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from dev_fixtures import FakeReadClient, build_app, build_shell
from transducer_dashboard.read_client import ReadApiError


def test_fake_client_rejects_an_unknown_token() -> None:
    client = FakeReadClient()

    with pytest.raises(ReadApiError) as excinfo:
        client.whoami("nope")

    assert excinfo.value.status_code == 401


def test_fake_points_stay_inside_the_requested_window() -> None:
    client = FakeReadClient()
    end = datetime(2026, 11, 18, 12, 0)
    start = end - timedelta(days=7)

    rows = client.points(
        "dev",
        10,
        start=start.isoformat(),
        end=end.isoformat(),
        points=48,
    )

    assert 2 <= len(rows) <= 48
    stamps = [datetime.fromisoformat(row["ts"]) for row in rows]
    assert stamps == sorted(stamps)
    assert stamps[0] >= start
    assert stamps[-1] <= end
    assert all(isinstance(row["value"], float) for row in rows)


def test_fake_grouped_points_include_expected_columns() -> None:
    client = FakeReadClient()
    end = datetime(2026, 11, 18, 12, 0)
    start = end - timedelta(days=7)

    rows = client.grouped_points(
        "dev",
        start=start.isoformat(),
        end=end.isoformat(),
        points=12,
        group_by="identification",
    )

    assert {row["group"] for row in rows} == {"LEVEL", "TEMPERATURE"}
    assert all(
        {"ts", "ts_utc", "value", "min_value", "max_value", "n", "group"} <= row.keys()
        for row in rows
    )
    assert all(row["ts_utc"].endswith("+00:00") for row in rows)


@pytest.mark.parametrize(
    ("group_by", "expected"),
    [
        ("source_type", {"logger", "lab"}),
        ("parameter", {"water_level", "temperature"}),
        ("fraction_type", {"total", "dissolved"}),
        ("detection_flag", {"detected", "nondetect"}),
        ("quality_flag", {"good", "review"}),
        ("method", {"pressure_transducer", "thermistor", "grab_sample"}),
    ],
)
def test_fake_grouped_points_supports_the_result_color_columns(
    group_by: str, expected: set[str]
) -> None:
    client = FakeReadClient()
    end = datetime(2026, 11, 18, 12, 0)
    start = end - timedelta(days=7)

    rows = client.grouped_points(
        "dev",
        start=start.isoformat(),
        end=end.isoformat(),
        points=12,
        group_by=group_by,
    )

    assert {row["group"] for row in rows} == expected


def test_fake_grouped_points_applies_the_selected_aggregation() -> None:
    client = FakeReadClient()
    end = datetime(2026, 11, 18, 12, 0)
    start = end - timedelta(days=7)

    def level_values(aggregation: str) -> list[float]:
        rows = client.grouped_points(
            "dev",
            start=start.isoformat(),
            end=end.isoformat(),
            points=12,
            group_by="identification",
            aggregation=aggregation,
        )
        return [row["value"] for row in rows if row["group"] == "LEVEL"]

    means = level_values("mean")
    minimums = level_values("min")
    maximums = level_values("max")
    sums = level_values("sum")
    counts = level_values("count")

    assert len(means) >= 2
    assert counts == [2.0] * len(means)
    assert all(
        low <= mean <= high
        for low, mean, high in zip(minimums, means, maximums, strict=True)
    )
    assert any(
        low < high for low, high in zip(minimums, maximums, strict=True)
    )
    assert sums == pytest.approx([mean * 2 for mean in means], abs=1e-3)


def test_fake_grouped_points_rejects_invalid_y_and_aggregation() -> None:
    client = FakeReadClient()
    start = "2026-11-11T12:00:00"
    end = "2026-11-18T12:00:00"

    with pytest.raises(ReadApiError) as excinfo:
        client.grouped_points(
            "dev", start=start, end=end, points=12, aggregation="median"
        )
    assert excinfo.value.status_code == 400
    assert "aggregation" in str(excinfo.value)

    with pytest.raises(ReadApiError) as excinfo:
        client.grouped_points("dev", start=start, end=end, points=12, y="min_value")
    assert excinfo.value.status_code == 400
    assert "y" in str(excinfo.value)


def test_fake_chart_png_returns_a_png() -> None:
    client = FakeReadClient()

    image = client.chart_png(
        "dev",
        params={
            "start": "2026-11-11T12:00:00",
            "end": "2026-11-18T12:00:00",
            "points": 12,
            "tz": "local",
            "x": "ts",
            "y": "value",
            "aggregation": "mean",
        },
    )

    assert image.startswith(b"\x89PNG\r\n\x1a\n")


def test_build_shell_seeds_a_demo_scene(tmp_path) -> None:
    shell = build_shell(tmp_path, seed=True)

    assert len(shell.scene_buttons) == 1
    assert len(shell.figure_cards) == 2
    assert shell.selected_figure_id is not None
    assert shell.settings_card is not None
    assert shell.settings_card.collapsed is False

    figure = shell.store.load()["scenes"][0]["figures"][0]
    assert figure["y_label"] == "Water level (ft)"
    assert figure["template"] == "timeseries"
    assert figure["aggregation"] == "mean"
    assert figure["mappings"] == {
        "x": "ts",
        "y": "value",
        "color": "identification",
    }


def test_build_app_accepts_the_dev_token(tmp_path) -> None:
    app = build_app(tmp_path, seed=True)

    with TestClient(app) as client:
        assert client.get("/health").json() == {"status": "ok"}
        response = client.post(
            "/login",
            data={"token": "dev"},
            follow_redirects=False,
        )

    assert response.status_code == 303
    assert "transducer_dashboard" in response.cookies
