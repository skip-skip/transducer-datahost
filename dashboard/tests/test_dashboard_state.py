import json
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest

from transducer_dashboard.state import (
    AGGREGATIONS,
    GRID_COLUMNS,
    GRID_ROWS,
    MIN_FIGURE_HEIGHT,
    MIN_FIGURE_WIDTH,
    StateError,
    StateStore,
    default_state,
)


def make_figure(figure_id: str = "f1", **overrides: Any) -> dict[str, Any]:
    figure = {
        "id": figure_id,
        "title": "Figure",
        "x_label": "Time",
        "y_label": "Value",
        "template": "timeseries",
        "aggregation": "mean",
        "mappings": {
            "x": "ts",
            "y": "value",
            "color": "identification",
        },
        "layout": {"x": 0, "y": 0, "w": MIN_FIGURE_WIDTH, "h": MIN_FIGURE_HEIGHT},
        "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-01T00:00:00Z",
    }
    figure.update(overrides)
    return figure


def make_scene(
    scene_id: str = "s1",
    figures: list[dict[str, Any]] | None = None,
    **overrides: Any,
) -> dict[str, Any]:
    scene = {
        "id": scene_id,
        "name": "Scene 1",
        "figures": figures if figures is not None else [],
        "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-01T00:00:00Z",
    }
    scene.update(overrides)
    return scene


def make_document(
    *scenes: dict[str, Any],
    ui: dict[str, Any] | None = None,
    datasets: list[dict[str, Any]] | None = None,
    version: int = 8,
) -> dict[str, Any]:
    return {
        "version": version,
        "scenes": list(scenes),
        "ui": ui or {},
        "datasets": [] if datasets is None else list(datasets),
    }


def write_document(tmp_path, document: dict[str, Any]) -> None:
    (tmp_path / "state.json").write_text(json.dumps(document), encoding="utf-8")


def test_ensure_creates_default_state(tmp_path) -> None:
    store = StateStore(tmp_path)

    store.ensure()

    assert (tmp_path / "state.json").exists()
    assert store.load() == default_state()
    assert default_state()["version"] == 8


def test_roundtrip_and_backup(tmp_path) -> None:
    store = StateStore(tmp_path)
    store.ensure()

    state, _ = store.mutate(lambda data: data["scenes"].append(make_scene()))
    assert state["scenes"][0]["name"] == "Scene 1"

    store.mutate(lambda data: data["scenes"][0].update(name="Renamed"))

    assert store.load()["scenes"][0]["name"] == "Renamed"
    assert (tmp_path / "state.json.bak").exists()
    assert not (tmp_path / "state.json.tmp").exists()


def test_rejects_invalid_json(tmp_path) -> None:
    store = StateStore(tmp_path)
    store.ensure()
    (tmp_path / "state.json").write_text("{not json", encoding="utf-8")

    with pytest.raises(StateError, match="not valid JSON"):
        store.load()


def test_rejects_unknown_version(tmp_path) -> None:
    store = StateStore(tmp_path)
    store.ensure()
    write_document(tmp_path, {"version": 99, "scenes": [], "ui": {}})

    with pytest.raises(StateError, match="unsupported state version"):
        store.load()


def test_rejects_malformed_scene_and_figure(tmp_path) -> None:
    store = StateStore(tmp_path)
    store.ensure()
    write_document(
        tmp_path,
        make_document(make_scene(figures=[make_figure(figure_id="")])),
    )

    with pytest.raises(StateError, match="non-empty string"):
        store.load()


def test_rejects_duplicate_scene_and_figure_ids(tmp_path) -> None:
    store = StateStore(tmp_path)
    store.ensure()
    write_document(
        tmp_path,
        make_document(
            make_scene("s1", figures=[make_figure("f1")]),
            make_scene("s2", figures=[make_figure("f1")]),
        ),
    )

    with pytest.raises(StateError, match="duplicate"):
        store.load()

    write_document(tmp_path, make_document(make_scene("s1"), make_scene("s1")))
    with pytest.raises(StateError, match="duplicate"):
        store.load()


def test_accepts_all_supported_mappings(tmp_path) -> None:
    store = StateStore(tmp_path)
    store.ensure()
    figures = [make_figure("f1")]
    figures.extend(
        make_figure(
            f"f{index}",
            x_label="UTC",
            y_label="Count",
            aggregation=aggregation,
            mappings={"x": "ts_utc", "y": "value", "color": None},
        )
        for index, aggregation in enumerate(AGGREGATIONS, start=2)
    )
    write_document(tmp_path, make_document(make_scene(figures=figures)))

    state = store.load()

    assert state["scenes"][0]["figures"][0]["mappings"] == {
        "x": "ts",
        "y": "value",
        "color": "identification",
    }
    assert [figure["aggregation"] for figure in state["scenes"][0]["figures"][1:]] == list(
        AGGREGATIONS
    )


def test_legacy_figure_fields_are_normalized_and_v4_is_migrated(tmp_path) -> None:
    store = StateStore(tmp_path)
    store.ensure()
    legacy = make_figure("f1")
    del legacy["template"]
    del legacy["aggregation"]
    legacy["mappings"] = {
        "x": "ts",
        "y": "value",
        "aggregation": "sum",
        "color": "identification",
    }
    write_document(tmp_path, make_document(make_scene(figures=[legacy]), version=4))

    loaded = store.load()["scenes"][0]["figures"][0]

    assert loaded["template"] == "timeseries"
    assert loaded["aggregation"] == "sum"
    assert loaded["mappings"] == {
        "x": "ts",
        "y": "value",
        "color": "identification",
    }
    persisted = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    assert persisted["version"] == 8
    assert persisted["datasets"] == []
    assert persisted["scenes"][0]["figures"][0]["template"] == "timeseries"
    assert persisted["scenes"][0]["figures"][0]["aggregation"] == "sum"
    assert persisted["scenes"][0]["figures"][0]["mappings"] == {
        "x": "ts",
        "y": "value",
        "color": "identification",
    }


def test_template_fields_accept_new_values_without_a_state_version_bump(
    tmp_path,
) -> None:
    store = StateStore(tmp_path)
    store.ensure()
    figure = make_figure("f1", template="bivariate", mappings={"x": "value", "y": "n"})
    write_document(tmp_path, make_document(make_scene(figures=[figure])))

    loaded = store.load()["scenes"][0]["figures"][0]

    assert loaded["template"] == "bivariate"
    assert loaded["mappings"] == {"x": "value", "y": "n"}


@pytest.mark.parametrize(
    "color",
    [
        "source_type",
        "parameter",
        "fraction_type",
        "detection_flag",
        "quality_flag",
        "method",
    ],
)
def test_result_color_columns_are_valid_mappings(color: str) -> None:
    from transducer_dashboard.state import validate_mappings

    mappings = {"x": "ts", "y": "value", "color": color}

    assert validate_mappings(mappings)["color"] == color


def test_a_single_cell_is_a_valid_figure_size(tmp_path) -> None:
    store = StateStore(tmp_path)
    store.ensure()
    write_document(
        tmp_path,
        make_document(make_scene(figures=[make_figure()])),
    )

    stored = store.load()

    assert stored["scenes"][0]["figures"][0]["layout"] == {
        "x": 0,
        "y": 0,
        "w": 1,
        "h": 1,
    }


def test_v4_document_migrates_to_v8_without_rewriting_unknown_chart_settings(
    tmp_path,
) -> None:
    store = StateStore(tmp_path)
    store.ensure()
    figure = make_figure(
        "f1",
        chart_settings={"grid": False},
        template_settings={"bivariate": {"line_width": 3.5}},
    )
    write_document(tmp_path, make_document(make_scene(figures=[figure]), version=4))

    loaded = store.load()["scenes"][0]["figures"][0]

    assert loaded["chart_settings"] == {
        "title": "",
        "grid": False,
        "aspect": "auto",
        "xscale": "linear",
        "yscale": "linear",
        "renderer": "matplotlib",
    }
    assert loaded["template_settings"] == {"bivariate": {"line_width": 3.5}}
    persisted = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    assert persisted["version"] == 8
    assert persisted["datasets"] == []


def test_default_figures_fill_in_chart_settings() -> None:
    from transducer_dashboard.state import normalize_figure

    normalized = normalize_figure(make_figure("f1"))

    assert normalized["chart_settings"] == {
        "title": "",
        "grid": True,
        "aspect": "auto",
        "xscale": "linear",
        "yscale": "linear",
        "renderer": "matplotlib",
    }
    assert normalized["template_settings"] == {}


@pytest.mark.parametrize(
    ("overrides", "match"),
    [
        ({"x_label": ""}, "non-empty string"),
        (
            {"mappings": {"x" * 121: "ts"}},
            "at most 120 chars",
        ),
        (
            {"mappings": {"x": True}},
            "column name or null",
        ),
        (
            {"aggregation": "bad"},
            r"aggregation must be one of",
        ),
        (
            {"mappings": []},
            "must be an object",
        ),
        (
            {"mappings": {"color": 1}},
            "column name or null",
        ),
        (
            {"mappings": {"extra": {"not": "a column"}}},
            "column name or null",
        ),
        ({"layout": {"x": 0, "y": 0, "w": 0, "h": 2}}, "at least 1"),
        ({"layout": {"x": 0, "y": 0, "w": 3, "h": 0}}, "at least 1"),
        ({"layout": {"x": 10, "y": 0, "w": 3, "h": 2}}, "fit within"),
        ({"layout": {"x": -1, "y": 0, "w": 3, "h": 2}}, "non-negative"),
        ({"layout": {"x": 0, "y": 0, "w": 3}}, "missing keys"),
        ({"layout": {"x": 0, "y": 0, "w": 3, "h": 2, "z": 1}}, "unknown keys"),
        ({"start_date": "2026-08-01"}, "requires both"),
        (
            {"start_date": "2026-08-13", "end_date": "2026-08-01"},
            "on or after",
        ),
        (
            {"start_date": "08/01/2026", "end_date": "2026-08-13"},
            "YYYY-MM-DD",
        ),
        ({"chart_settings": []}, "must be an object"),
        ({"chart_settings": {"title": 5}}, "title must be a string"),
        ({"chart_settings": {"title": "x" * 121}}, "at most 120"),
        ({"chart_settings": {"grid": "yes"}}, "grid must be a boolean"),
        ({"chart_settings": {"aspect": "5:4"}}, "aspect must be one of"),
        ({"chart_settings": {"xscale": "sqrt"}}, "xscale must be one of"),
        ({"chart_settings": {"yscale": "symlog"}}, "yscale must be one of"),
        ({"chart_settings": {"renderer": "plotly"}}, "renderer must be one of"),
        ({"chart_settings": {"extra": 1}}, "unknown keys"),
        ({"template_settings": []}, "must be an object"),
        (
            {"template_settings": {"bivariate": []}},
            "bivariate must be an object",
        ),
        (
            {"template_settings": {"bivariate": {"bad": {}}}},
            "string, number, boolean or null",
        ),
        ({"template_settings": {"": {}}}, "keys must be non-empty strings"),
    ],
)
def test_rejects_invalid_figure_fields(
    tmp_path, overrides: dict[str, Any], match: str
) -> None:
    store = StateStore(tmp_path)
    store.ensure()
    write_document(
        tmp_path,
        make_document(make_scene(figures=[make_figure(**overrides)])),
    )

    with pytest.raises(StateError, match=match):
        store.load()


def test_out_of_bounds_layouts_are_rejected(tmp_path) -> None:
    store = StateStore(tmp_path)
    store.ensure()
    write_document(
        tmp_path,
        make_document(
            make_scene(
                figures=[make_figure("f1", layout={"x": 0, "y": GRID_ROWS, "w": 3, "h": 2})]
            )
        ),
    )

    with pytest.raises(StateError, match="fit within"):
        store.load()


@pytest.mark.parametrize(
    ("ui", "match"),
    [
        ({"alice": {"view": "personal"}}, "unknown keys"),
        ({"alice": {"selected_scene_id": 7}}, "non-empty string or null"),
        ({"alice": {"scenes_tray_collapsed": "yes"}}, "boolean"),
        ({"": {}}, "non-empty strings"),
    ],
)
def test_rejects_invalid_ui(tmp_path, ui: dict[str, Any], match: str) -> None:
    store = StateStore(tmp_path)
    store.ensure()
    write_document(tmp_path, make_document(ui=ui))

    with pytest.raises(StateError, match=match):
        store.load()


def test_version_1_document_is_archived_not_published(tmp_path) -> None:
    legacy = {
        "version": 1,
        "shared": {"figures": [{"id": "old", "name": "Old", "position": 0}]},
        "personal": {"alice": {"figures": [], "ui": {}}},
    }
    write_document(tmp_path, legacy)
    store = StateStore(tmp_path)

    state = store.load()

    assert state == default_state()
    archive = tmp_path / "state.v1.json"
    assert archive.exists()
    assert json.loads(archive.read_text(encoding="utf-8")) == legacy
    assert json.loads((tmp_path / "state.json").read_text(encoding="utf-8")) == state
    assert json.loads((tmp_path / "state.json.bak").read_text(encoding="utf-8")) == legacy


def test_ensure_archives_a_version_1_document(tmp_path) -> None:
    legacy = {"version": 1, "shared": {"figures": []}, "personal": {}}
    write_document(tmp_path, legacy)
    store = StateStore(tmp_path)

    store.ensure()

    assert (tmp_path / "state.v1.json").exists()
    assert store.load() == default_state()


def test_version_2_document_is_archived_not_published(tmp_path) -> None:
    legacy = {
        "version": 2,
        "scenes": [
            {
                "id": "s1",
                "name": "Old scene",
                "figures": [
                    {
                        "id": "f1",
                        "title": "Old figure",
                        "location_id": 1,
                        "series_id": 10,
                        "range": "7d",
                        "layout": {"x": 0, "y": 0, "w": 4, "h": 3},
                        "created_at": "2026-01-01T00:00:00Z",
                        "updated_at": "2026-01-01T00:00:00Z",
                    }
                ],
                "created_at": "2026-01-01T00:00:00Z",
                "updated_at": "2026-01-01T00:00:00Z",
            }
        ],
        "ui": {},
    }
    write_document(tmp_path, legacy)
    store = StateStore(tmp_path)

    state = store.load()

    assert state == default_state()
    archive = tmp_path / "state.v2.json"
    assert archive.exists()
    assert json.loads(archive.read_text(encoding="utf-8")) == legacy
    assert json.loads((tmp_path / "state.json").read_text(encoding="utf-8")) == state
    assert json.loads((tmp_path / "state.json.bak").read_text(encoding="utf-8")) == legacy


def test_ensure_archives_a_version_2_document(tmp_path) -> None:
    legacy = {"version": 2, "scenes": [], "ui": {}}
    write_document(tmp_path, legacy)
    store = StateStore(tmp_path)

    store.ensure()

    assert (tmp_path / "state.v2.json").exists()
    assert store.load() == default_state()


def test_version_3_document_is_archived_not_published(tmp_path) -> None:
    legacy = make_document(
        make_scene(
            figures=[
                make_figure(
                    "f1",
                    mappings={"x": "ts", "y": "value", "color": "identification"},
                )
            ]
        )
    )
    legacy["version"] = 3
    write_document(tmp_path, legacy)
    store = StateStore(tmp_path)

    state = store.load()

    assert state == default_state()
    archive = tmp_path / "state.v3.json"
    assert archive.exists()
    assert json.loads(archive.read_text(encoding="utf-8")) == legacy
    assert json.loads((tmp_path / "state.json").read_text(encoding="utf-8")) == state
    assert json.loads((tmp_path / "state.json.bak").read_text(encoding="utf-8")) == legacy


def test_ensure_archives_a_version_3_document(tmp_path) -> None:
    legacy = {"version": 3, "scenes": [], "ui": {}}
    write_document(tmp_path, legacy)
    store = StateStore(tmp_path)

    store.ensure()

    assert (tmp_path / "state.v3.json").exists()
    assert store.load() == default_state()


def test_ensure_rejects_an_invalid_v4_document(tmp_path) -> None:
    write_document(tmp_path, make_document(make_scene(name="")))
    store = StateStore(tmp_path)

    with pytest.raises(StateError, match="non-empty string"):
        store.ensure()


def test_concurrent_mutations_do_not_lose_updates(tmp_path) -> None:
    store = StateStore(tmp_path)
    store.ensure()

    def add_scene(index: int) -> None:
        store.mutate(
            lambda data: data["scenes"].append(make_scene(f"s{index}", name=f"Scene {index}"))
        )

    with ThreadPoolExecutor(max_workers=8) as executor:
        list(executor.map(add_scene, range(16)))

    scenes = store.load()["scenes"]
    assert len(scenes) == 16
    assert {scene["id"] for scene in scenes} == {f"s{index}" for index in range(16)}


def test_mutate_does_not_persist_invalid_state(tmp_path) -> None:
    store = StateStore(tmp_path)
    store.ensure()

    def break_it(data: dict[str, Any]) -> None:
        data["scenes"].append({"id": "x"})

    with pytest.raises(StateError):
        store.mutate(break_it)

    assert store.load() == default_state()


def test_default_document_is_valid() -> None:
    from transducer_dashboard.state import validate_state

    assert validate_state(default_state()) == default_state()
    assert GRID_COLUMNS == 12


def test_figure_date_range_is_valid() -> None:
    from transducer_dashboard.state import validate_state

    document = make_document(
        make_scene(
            figures=[
                make_figure(
                    start_date="2026-08-01",
                    end_date="2026-08-13",
                )
            ]
        )
    )
    validated = validate_state(document)
    # Legacy date fields are accepted for migration compatibility.
    assert validated["scenes"][0]["figures"][0]["start_date"] == "2026-08-01"
    assert validated["scenes"][0]["figures"][0]["end_date"] == "2026-08-13"


def make_legend(
    legend_id: str = "l1",
    *,
    figure_id: str = "f1",
    **overrides: Any,
) -> dict[str, Any]:
    legend = {
        "id": legend_id,
        "title": "Legend",
        "figure_id": figure_id,
        "hidden_channels": [],
        "layout": {"x": 0, "y": 3, "w": MIN_FIGURE_WIDTH, "h": MIN_FIGURE_HEIGHT},
        "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-01T00:00:00Z",
    }
    legend.update(overrides)
    return legend


def test_legends_are_optional_and_normalize_to_an_empty_list(tmp_path) -> None:
    store = StateStore(tmp_path)
    store.ensure()
    write_document(
        tmp_path,
        make_document(make_scene(figures=[make_figure("f1")])),
    )

    scene = store.load()["scenes"][0]

    assert scene["legends"] == []


def test_a_legend_without_hidden_channels_is_normalized_in_memory(tmp_path) -> None:
    store = StateStore(tmp_path)
    store.ensure()
    legend = make_legend("l1")
    del legend["hidden_channels"]
    document = make_document(
        make_scene(figures=[make_figure("f1")], legends=[legend]), version=4
    )
    write_document(tmp_path, document)

    loaded = store.load()["scenes"][0]["legends"][0]

    assert loaded["hidden_channels"] == []
    persisted = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    assert persisted["version"] == 8
    assert persisted["datasets"] == []


def test_normalize_legend_drops_unknown_and_duplicate_channels() -> None:
    from transducer_dashboard.state import normalize_legend

    normalized = normalize_legend(
        make_legend(hidden_channels=["color", "color", "unknown", "marker"])
    )

    assert normalized["hidden_channels"] == ["color", "marker"]


def test_rejects_a_legend_linked_to_an_unknown_figure(tmp_path) -> None:
    store = StateStore(tmp_path)
    store.ensure()
    write_document(
        tmp_path,
        make_document(
            make_scene(
                figures=[make_figure("f1")],
                legends=[make_legend("l1", figure_id="missing")],
            )
        ),
    )

    with pytest.raises(StateError, match="must reference a figure"):
        store.load()


def test_rejects_duplicate_legend_ids(tmp_path) -> None:
    store = StateStore(tmp_path)
    store.ensure()
    write_document(
        tmp_path,
        make_document(
            make_scene(
                "s1",
                figures=[make_figure("f1")],
                legends=[make_legend("l1")],
            ),
            make_scene(
                "s2",
                figures=[make_figure("f2")],
                legends=[make_legend("l1", figure_id="f2")],
            ),
        ),
    )

    with pytest.raises(StateError, match="duplicate"):
        store.load()


@pytest.mark.parametrize(
    ("overrides", "match"),
    [
        ({"title": ""}, "non-empty string"),
        ({"hidden_channels": "color"}, "must be a list"),
        ({"hidden_channels": ["size"]}, "must be one of"),
        ({"hidden_channels": ["color", "color"]}, "duplicate"),
        ({"layout": {"x": 0, "y": 0, "w": 0, "h": 2}}, "at least 1"),
        ({"layout": {"x": 0, "y": 0, "w": 3}}, "missing keys"),
        ({"extra": True}, "unknown keys"),
    ],
)
def test_rejects_invalid_legend_fields(
    tmp_path, overrides: dict[str, Any], match: str
) -> None:
    store = StateStore(tmp_path)
    store.ensure()
    write_document(
        tmp_path,
        make_document(
            make_scene(
                figures=[make_figure("f1")],
                legends=[make_legend(**overrides)],
            )
        ),
    )

    with pytest.raises(StateError, match=match):
        store.load()


def test_a_figure_and_a_legend_cannot_both_be_selected(tmp_path) -> None:
    store = StateStore(tmp_path)
    store.ensure()
    write_document(
        tmp_path,
        make_document(
            make_scene(
                figures=[make_figure("f1")],
                legends=[make_legend("l1")],
            ),
            ui={
                "alice": {
                    "selected_scene_id": "s1",
                    "selected_figure_id": "f1",
                    "selected_legend_id": "l1",
                }
            },
        ),
    )

    with pytest.raises(StateError, match="cannot select"):
        store.load()


def make_dataset(dataset_id: str = "ds1", **overrides: Any) -> dict[str, Any]:
    dataset = {
        "id": dataset_id,
        "name": "Dataset 1",
        "operations": [],
        "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-01T00:00:00Z",
    }
    dataset.update(overrides)
    return dataset


def test_v4_state_migrates_to_v8_with_dataset_defaults(tmp_path) -> None:
    store = StateStore(tmp_path)
    store.ensure()
    write_document(
        tmp_path,
        {"version": 4, "scenes": [make_scene()], "ui": {"alice": {"selected_scene_id": "s1"}}},
    )

    loaded = store.load()

    assert loaded["version"] == 8
    assert loaded["datasets"] == []
    assert loaded["scenes"][0]["id"] == "s1"
    assert loaded["ui"]["alice"]["selected_scene_id"] == "s1"
    assert loaded["ui"]["alice"]["page"] == "dashboards"
    assert loaded["ui"]["alice"]["selected_dataset_id"] is None


def test_dataset_state_validation_accepts_operations() -> None:
    from transducer_dashboard.state import validate_state

    document = make_document(
        make_scene(),
        datasets=[
            make_dataset(
                operations=[
                    {"id": "op1", "type": "column_filter", "field": "location", "include": ["A"], "exclude": []},
                    {"id": "op2", "type": "date_range", "field": "ts", "start": "2026-01-01", "end": "2026-02-01"},
                    {"id": "op3", "type": "value_range", "field": "value", "min": 0, "max": 1.5},
                ]
            )
        ],
        ui={"alice": {"page": "datasets", "selected_dataset_id": "ds1"}},
    )

    validated = validate_state(document)
    assert validated["datasets"][0]["operations"][0]["type"] == "column_filter"


def test_v5_state_migrates_to_v8_with_dataset_window_frame_defaults(tmp_path) -> None:
    store = StateStore(tmp_path)
    store.ensure()
    write_document(
        tmp_path,
        {
            "version": 5,
            "scenes": [make_scene()],
            "datasets": [make_dataset()],
            "ui": {"alice": {"selected_scene_id": "s1", "page": "datasets", "selected_dataset_id": "ds1"}},
        },
    )

    loaded = store.load()

    assert loaded["version"] == 8
    assert loaded["datasets"][0]["sources"] == []
    assert loaded["datasets"][0]["sync"] == {
        "enabled": True,
        "refresh_interval_hours": 1,
        "aggregation_method": "mean",
        "window_days": 1,
        "window_end_mode": "today",
        "window_end_date": None,
        "frame": {"size": 1, "unit": "hour"},
    }
    assert loaded["ui"]["alice"]["selected_dataset_id"] == "ds1"


def test_dataset_state_validation_accepts_sources_and_sync_window_frame() -> None:
    from transducer_dashboard.state import validate_state

    document = make_document(
        datasets=[
            make_dataset(
                sources=["inst-a", "inst-b"],
                sync={
                    "enabled": False,
                    "refresh_interval_hours": 6,
                    "aggregation_method": "max",
                    "window_days": 14,
                    "window_end_mode": "fixed_date",
                    "window_end_date": "2026-08-01",
                    "frame": {"size": 15, "unit": "minute"},
                },
            )
        ],
        ui={"alice": {"page": "datasets", "selected_dataset_id": "ds1"}},
        version=8,
    )

    validated = validate_state(document)
    assert validated["datasets"][0]["sources"] == ["inst-a", "inst-b"]
    assert validated["datasets"][0]["sync"]["frame"] == {"size": 15, "unit": "minute"}
    assert validated["datasets"][0]["sync"]["window_days"] == 14
    assert validated["datasets"][0]["sync"]["window_end_mode"] == "fixed_date"
    assert validated["datasets"][0]["sync"]["window_end_date"] == "2026-08-01"


def test_v6_state_migrates_legacy_aggregation_window_to_frame(tmp_path) -> None:
    store = StateStore(tmp_path)
    store.ensure()
    write_document(
        tmp_path,
        {
            "version": 6,
            "scenes": [make_scene()],
            "datasets": [
                {
                    **make_dataset(),
                    "sources": ["inst-a"],
                    "sync": {
                        "enabled": True,
                        "refresh_interval_hours": 2,
                        "aggregation_method": "sum",
                        "aggregation_window": {"size": 30, "unit": "minute"},
                    },
                }
            ],
            "ui": {},
        },
    )

    loaded = store.load()
    sync = loaded["datasets"][0]["sync"]

    assert loaded["version"] == 8
    assert sync["window_days"] == 1
    assert sync["window_end_mode"] == "today"
    assert sync["window_end_date"] is None
    assert sync["frame"] == {"size": 30, "unit": "minute"}
    assert "aggregation_window" not in sync
    persisted = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    assert "aggregation_window" not in persisted["datasets"][0]["sync"]


@pytest.mark.parametrize(
    "dataset, match",
    [
        ({"id": "", "name": "D", "operations": [], "created_at": "t", "updated_at": "t"}, "non-empty"),
        ({"id": "ds1", "name": "", "operations": [], "created_at": "t", "updated_at": "t"}, "non-empty"),
        ({"id": "ds1", "name": "D", "operations": {}, "created_at": "t", "updated_at": "t"}, "must be a list"),
        (
            {"id": "ds1", "name": "D", "operations": [{"id": "op1", "type": "bad", "field": "x"}], "created_at": "t", "updated_at": "t"},
            "type must be one of",
        ),
        ({"id": "ds1", "name": "D", "operations": [], "sources": "nope", "created_at": "t", "updated_at": "t"}, "sources must be a list"),
        ({"id": "ds1", "name": "D", "operations": [], "sources": ["a", "a"], "created_at": "t", "updated_at": "t"}, "duplicate"),
        (
            {"id": "ds1", "name": "D", "operations": [], "sync": {"refresh_interval_hours": 0}, "created_at": "t", "updated_at": "t"},
            "refresh_interval_hours must be at least 1",
        ),
        (
            {"id": "ds1", "name": "D", "operations": [], "sync": {"aggregation_method": "median"}, "created_at": "t", "updated_at": "t"},
            "aggregation_method must be one of",
        ),
        (
            {"id": "ds1", "name": "D", "operations": [], "sync": {"window_days": 0}, "created_at": "t", "updated_at": "t"},
            "window_days must be at least 1",
        ),
        (
            {"id": "ds1", "name": "D", "operations": [], "sync": {"window_end_mode": "yesterday"}, "created_at": "t", "updated_at": "t"},
            "window_end_mode must be one of",
        ),
        (
            {
                "id": "ds1",
                "name": "D",
                "operations": [],
                "sync": {"window_end_mode": "fixed_date", "window_end_date": None},
                "created_at": "t",
                "updated_at": "t",
            },
            "window_end_date is required",
        ),
        (
            {"id": "ds1", "name": "D", "operations": [], "sync": {"window_end_date": "2026-99-99"}, "created_at": "t", "updated_at": "t"},
            "window_end_date must be YYYY-MM-DD",
        ),
        (
            {"id": "ds1", "name": "D", "operations": [], "sync": {"frame": {"size": 0, "unit": "hour"}}, "created_at": "t", "updated_at": "t"},
            "frame.size must be at least 1",
        ),
        (
            {"id": "ds1", "name": "D", "operations": [], "sync": {"frame": {"size": 1, "unit": "week"}}, "created_at": "t", "updated_at": "t"},
            "frame.unit must be one of",
        ),
        (
            {"id": "ds1", "name": "D", "operations": [], "sync": {"aggregation_window": {"size": 1, "unit": "week"}}, "created_at": "t", "updated_at": "t"},
            "aggregation_window.unit must be one of",
        ),
        (
            {
                "id": "ds1",
                "name": "D",
                "operations": [{"id": "op1", "type": "column_filter", "field": "location", "include": "A", "exclude": []}],
                "created_at": "t",
                "updated_at": "t",
            },
            "must be a list",
        ),
        (
            {"id": "ds1", "name": "D", "operations": [{"id": "op1", "type": "value_range", "field": "value", "min": "nope", "max": 1}], "created_at": "t", "updated_at": "t"},
            "must be a number",
        ),
    ],
)
def test_rejects_invalid_datasets(dataset: dict[str, Any], match: str) -> None:
    from transducer_dashboard.state import validate_state

    with pytest.raises(StateError, match=match):
        validate_state(make_document(datasets=[dataset]))


def test_rejects_unknown_selected_dataset_reference() -> None:
    from transducer_dashboard.state import validate_state

    document = make_document(ui={"alice": {"page": "datasets", "selected_dataset_id": "missing"}})
    with pytest.raises(StateError, match="must reference a dataset"):
        validate_state(document)
