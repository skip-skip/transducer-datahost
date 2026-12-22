import pytest

from transducer_dashboard import datasets
from transducer_dashboard.state import default_state


def make_state():
    return default_state()


def test_create_rename_delete_dataset() -> None:
    state = make_state()

    ds = datasets.create_dataset(state, "Subset A")
    assert ds["name"] == "Subset A"
    assert ds["operations"] == []
    assert ds["sources"] == []
    assert ds["sync"] == {
        "enabled": True,
        "refresh_interval_hours": 1,
        "aggregation_method": "mean",
        "window_days": 1,
        "window_end_mode": "today",
        "window_end_date": None,
        "frame": {"size": 1, "unit": "hour"},
    }
    assert "aggregation_window" not in ds["sync"]
    assert state["datasets"][0]["id"] == ds["id"]

    datasets.rename_dataset(state, ds["id"], "Subset B")
    assert state["datasets"][0]["name"] == "Subset B"

    datasets.delete_dataset(state, ds["id"])
    assert state["datasets"] == []


def test_delete_dataset_clears_selected_dataset_id() -> None:
    state = make_state()
    ds = datasets.create_dataset(state)
    state["ui"]["alice"] = {
        "selected_scene_id": None,
        "selected_figure_id": None,
        "selected_legend_id": None,
        "scenes_tray_collapsed": False,
        "page": "datasets",
        "selected_dataset_id": ds["id"],
    }

    datasets.delete_dataset(state, ds["id"])

    assert state["ui"]["alice"]["selected_dataset_id"] is None


def test_operation_crud_and_reorder() -> None:
    state = make_state()
    ds = datasets.create_dataset(state)

    op1 = datasets.add_operation(
        state,
        ds["id"],
        datasets.make_column_filter("location", include=["A", "B"], exclude=["C"]),
    )
    op2 = datasets.add_operation(
        state,
        ds["id"],
        datasets.make_date_range("ts", start="2026-01-01", end="2026-02-01"),
    )
    op3 = datasets.add_operation(
        state,
        ds["id"],
        datasets.make_value_range("value", minimum=0, maximum=10.5),
    )

    assert [op["id"] for op in ds["operations"]] == [op1["id"], op2["id"], op3["id"]]
    assert datasets.count_operations(ds) == 3

    datasets.update_operation(state, ds["id"], op1["id"], include=["A"])
    assert ds["operations"][0]["include"] == ["A"]

    datasets.reorder_operation(state, ds["id"], op3["id"], 0)
    assert [op["id"] for op in ds["operations"]] == [op3["id"], op1["id"], op2["id"]]

    datasets.delete_operation(state, ds["id"], op2["id"])
    assert [op["id"] for op in ds["operations"]] == [op3["id"], op1["id"]]


def test_rejects_invalid_operation_shapes() -> None:
    state = make_state()
    ds = datasets.create_dataset(state)

    with pytest.raises(datasets.DatasetError, match="operation type"):
        datasets.add_operation(state, ds["id"], {"type": "nope", "field": "x"})

    with pytest.raises(datasets.DatasetError, match="field must"):
        datasets.add_operation(
            state,
            ds["id"],
            {"type": "column_filter", "field": "", "include": [], "exclude": []},
        )

    with pytest.raises(datasets.DatasetError, match="must be a list"):
        datasets.add_operation(
            state,
            ds["id"],
            {
                "type": "column_filter",
                "field": "location",
                "include": "A",
                "exclude": [],
            },
        )

    with pytest.raises(datasets.DatasetError, match="must be a number"):
        datasets.add_operation(
            state,
            ds["id"],
            {"type": "value_range", "field": "value", "min": {}, "max": 1},
        )


def test_reference_count_is_zero_for_now() -> None:
    state = make_state()
    ds = datasets.create_dataset(state)
    assert datasets.count_references(state, ds["id"]) == 0


def test_update_sources_and_sync_preserve_operations_and_validate() -> None:
    state = make_state()
    ds = datasets.create_dataset(state, "Subset A")
    op = datasets.add_operation(
        state,
        ds["id"],
        datasets.make_column_filter("location", include=["A"], exclude=[]),
    )
    before_updated = ds["updated_at"]

    datasets.update_sources(state, ds["id"], ["inst-a", "inst-b"])
    assert ds["sources"] == ["inst-a", "inst-b"]
    assert [o["id"] for o in ds["operations"]] == [op["id"]]
    assert ds["updated_at"] >= before_updated

    datasets.update_sync(
        state,
        ds["id"],
        {
            "enabled": False,
            "refresh_interval_hours": 6,
            "aggregation_method": "max",
            "window_days": 30,
            "window_end_mode": "fixed_date",
            "window_end_date": "2026-08-01",
            "frame": {"size": 15, "unit": "minute"},
        },
    )
    assert ds["sync"]["enabled"] is False
    assert ds["sync"]["refresh_interval_hours"] == 6
    assert ds["sync"]["aggregation_method"] == "max"
    assert ds["sync"]["window_days"] == 30
    assert ds["sync"]["window_end_mode"] == "fixed_date"
    assert ds["sync"]["window_end_date"] == "2026-08-01"
    assert ds["sync"]["frame"] == {"size": 15, "unit": "minute"}
    assert "aggregation_window" not in ds["sync"]
    assert [o["id"] for o in ds["operations"]] == [op["id"]]

    # legacy compat input maps to frame
    datasets.update_sync(state, ds["id"], {"aggregation_window": {"size": 5, "unit": "day"}})
    assert ds["sync"]["frame"] == {"size": 5, "unit": "day"}
    assert "aggregation_window" not in ds["sync"]

    with pytest.raises(datasets.DatasetError, match="sources"):
        datasets.update_sources(state, ds["id"], ["inst-a", "inst-a"])
    assert ds["sources"] == ["inst-a", "inst-b"]

    with pytest.raises(datasets.DatasetError, match="refresh_interval_hours"):
        datasets.update_sync(state, ds["id"], {"refresh_interval_hours": 0})
    assert ds["sync"]["refresh_interval_hours"] == 6

    with pytest.raises(datasets.DatasetError, match="window_days"):
        datasets.update_sync(state, ds["id"], {"window_days": 0})
    assert ds["sync"]["window_days"] == 30

    with pytest.raises(datasets.DatasetError, match="window_end_date is required"):
        datasets.update_sync(state, ds["id"], {"window_end_mode": "fixed_date", "window_end_date": None})
    assert ds["sync"]["window_end_mode"] == "fixed_date"


def test_create_dataset_accepts_window_and_frame_sync_settings() -> None:
    state = make_state()
    ds = datasets.create_dataset(
        state,
        "Windowed",
        {
            "refresh_interval_hours": 6,
            "aggregation_method": "sum",
            "window_days": 14,
            "window_end_mode": "fixed_date",
            "window_end_date": "2026-08-01",
            "frame": {"size": 15, "unit": "minute"},
        },
    )

    assert ds["sync"] == {
        "enabled": True,
        "refresh_interval_hours": 6,
        "aggregation_method": "sum",
        "window_days": 14,
        "window_end_mode": "fixed_date",
        "window_end_date": "2026-08-01",
        "frame": {"size": 15, "unit": "minute"},
    }
    assert state["datasets"] == [ds]


def test_create_dataset_rejects_invalid_window_sync_without_mutating_state() -> None:
    state = make_state()

    with pytest.raises(datasets.DatasetError, match="window_end_date is required"):
        datasets.create_dataset(
            state,
            "Bad fixed window",
            {"window_end_mode": "fixed_date", "window_end_date": None},
        )
    with pytest.raises(datasets.DatasetError, match="window_days must be at least 1"):
        datasets.create_dataset(state, "Bad window length", {"window_days": 0})

    assert state["datasets"] == []


def test_count_instance_references_zero_one_multiple_and_unknown_sources() -> None:
    state = make_state()
    a = datasets.create_dataset(state, "A")
    b = datasets.create_dataset(state, "B")
    c = datasets.create_dataset(state, "C")

    assert datasets.count_instance_references(state, ["inst-a", "inst-b", "standalone"]) == {
        "inst-a": 0,
        "inst-b": 0,
        "standalone": 0,
    }

    datasets.update_sources(state, a["id"], ["inst-a", "stale-unknown"])
    assert datasets.count_instance_references(state, ["inst-a", "inst-b", "standalone"]) == {
        "inst-a": 1,
        "inst-b": 0,
        "standalone": 0,
    }

    datasets.update_sources(state, b["id"], ["inst-a"])
    datasets.update_sources(state, c["id"], ["inst-b", "standalone"])
    assert datasets.count_instance_references(state, ["inst-a", "inst-b", "standalone"]) == {
        "inst-a": 2,
        "inst-b": 1,
        "standalone": 1,
    }

    # Filters are downstream-only and do not change source reference counts.
    datasets.add_operation(state, a["id"], datasets.make_column_filter("site", include=["alpha"]))
    assert datasets.count_instance_references(state, ["inst-a"]) == {"inst-a": 2}


def test_count_instance_references_removal_and_duplicate_sources() -> None:
    state = make_state()
    ds = datasets.create_dataset(state, "A")
    datasets.update_sources(state, ds["id"], ["inst-a", "inst-b"])

    assert datasets.count_instance_references(state, ["inst-a", "inst-b"]) == {
        "inst-a": 1,
        "inst-b": 1,
    }

    datasets.update_sources(state, ds["id"], ["inst-b"])
    assert datasets.count_instance_references(state, ["inst-a", "inst-b"]) == {
        "inst-a": 0,
        "inst-b": 1,
    }

    # A single dataset cannot contribute multiple references to the same id.
    state["datasets"][0]["sources"] = ["inst-b", "inst-b"]
    assert datasets.count_instance_references(state, ["inst-b"]) == {"inst-b": 1}

    datasets.delete_dataset(state, ds["id"])
    assert datasets.count_instance_references(state, ["inst-b"]) == {"inst-b": 0}


def test_count_instance_references_ignores_malformed_and_historical_entries() -> None:
    state = make_state()
    ds = datasets.create_dataset(state, "A")
    datasets.update_sources(state, ds["id"], ["inst-a"])
    state["deleted_datasets"] = [{"id": "old", "sources": ["inst-a"]}]
    state["datasets"][0]["sources"] = ["inst-a", None, 123, ""]

    assert datasets.count_instance_references(state, ["inst-a"]) == {"inst-a": 1}
    assert datasets.count_instance_references(state) == {"inst-a": 1}
