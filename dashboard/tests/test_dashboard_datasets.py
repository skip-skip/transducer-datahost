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
