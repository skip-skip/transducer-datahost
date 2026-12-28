"""Tests for the shared dataset preview/count/export contract (ticket 047)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import pytest

from transducer_dashboard import dataset_contract, datasets
from transducer_dashboard.read_client import ReadApiError

from test_dashboard_workspace import make_shell


def _dataset(operations: list[dict[str, Any]], name: str = "Contract") -> dict[str, Any]:
    return {
        "id": "ds-contract",
        "name": name,
        "operations": operations,
        "sources": [],
        "created_at": "2026-01-01T00:00:00",
        "updated_at": "2026-01-01T00:00:00",
    }


def test_compile_operations_pushes_down_window_and_single_include_filters() -> None:
    ds = _dataset(
        [
            datasets.make_date_range("ts", start="2026-01-01T00:00:00", end="2026-01-31T00:00:00"),
            datasets.make_column_filter("serial_number", include=["SN1"], exclude=[]),
            datasets.make_column_filter("channel_no", include=["2"], exclude=[]),
            datasets.make_column_filter("data_kind", include=["level"], exclude=[]),
        ]
    )
    compiled = dataset_contract.compile_operations(ds)
    assert compiled.has_bounded_window is True
    assert compiled.params["start"] == "2026-01-01T00:00:00"
    assert compiled.params["end"] == "2026-01-31T00:00:00"
    assert compiled.params["serial"] == "SN1"
    assert compiled.params["channel"] == 2
    assert compiled.params["data_kind"] == "level"
    assert compiled.pushdown == ("ts window", "serial_number=SN1", "channel_no=2", "data_kind=level")
    assert compiled.client_only == ()
    # Pushed-down filters are still evaluated client-side for correctness.
    assert len(compiled.client_operations) == 4
    assert dataset_contract.row_matches(
        {"ts": "2026-01-05T00:00:00", "serial_number": "SN1", "channel_no": 2, "data_kind": "level"},
        compiled.client_operations,
    )
    assert not dataset_contract.row_matches(
        {"ts": "2026-01-05T00:00:00", "serial_number": "SN2", "channel_no": 2, "data_kind": "level"},
        compiled.client_operations,
    )


def test_compile_operations_flags_client_only_and_invalid_operations() -> None:
    ds = _dataset(
        [
            datasets.make_date_range("ts", start="2026-01-01T00:00:00", end="2026-01-31T00:00:00"),
            datasets.make_column_filter("identification", include=["LEVEL"], exclude=[]),
            datasets.make_value_range("value", minimum=1.0, maximum=5.0),
            datasets.make_column_filter("serial_number", include=["SN1", "SN2"], exclude=[]),
            {"type": "date_range", "field": "ts", "start": "2026-02-01T00:00:00", "end": "2026-01-01T00:00:00"},
        ]
    )
    compiled = dataset_contract.compile_operations(ds)
    assert compiled.has_bounded_window is True
    assert "serial" not in compiled.params
    assert compiled.client_only == (
        "column_filter on identification",
        "value_range on value",
        "column_filter on serial_number",
        "date_range on ts",
    )
    explanation = compiled.preview_explanation()
    assert "Applied client-side only" in explanation
    assert "identification" in explanation
    assert "value_range on value" in explanation
    assert "Invalid operations treated as non-matching" in explanation
    assert "date_range start must not be after end" in explanation


def test_compile_operations_defensive_window_is_not_a_bounded_export_window() -> None:
    now = datetime(2026, 3, 1, 12, 0, 0)
    compiled = dataset_contract.compile_operations(_dataset([]), now=now)
    assert compiled.has_bounded_window is False
    assert compiled.params["start"] == "2026-01-30T12:00:00"
    assert compiled.params["end"] == "2026-03-01T12:00:00"
    assert compiled.filter_summary() == "No filters applied."


def test_row_matches_fails_closed_on_unknown_operations() -> None:
    row = {"ts": "2026-01-02T00:00:00", "value": 2.0}
    assert dataset_contract.row_matches(row, [{"type": "mystery"}]) is False
    assert dataset_contract.row_matches(row, ["bad"]) is False
    assert dataset_contract.row_matches(row, [{"type": "column_filter", "field": "value", "include": "bad", "exclude": []}]) is False


def test_preview_and_export_share_the_same_compiled_request(tmp_path) -> None:
    shell, store = make_shell(tmp_path)
    shell.page_selector.value = "datasets"
    ds = shell.create_dataset("Shared Contract")
    assert ds is not None
    did = ds["id"]

    def set_ops(data):
        datasets.get_dataset(data, did)["operations"] = [
            datasets.make_date_range("ts", start="2026-01-01T00:00:00", end="2026-01-31T00:00:00"),
            datasets.make_column_filter("serial_number", include=["SN1"], exclude=[]),
            datasets.make_column_filter("identification", include=["LEVEL"], exclude=[]),
        ]

    store.mutate(set_ops)
    shell._state = store.load()
    calls: list[dict[str, Any]] = []
    rows = [
        {"ts": "2026-01-02T00:00:00", "serial_number": "SN1", "identification": "LEVEL", "value": 1.0},
        {"ts": "2026-01-03T00:00:00", "serial_number": "SN1", "identification": "TEMP", "value": 2.0},
        {"ts": "2026-01-04T00:00:00", "serial_number": "SN2", "identification": "LEVEL", "value": 3.0},
    ]

    def fake_readings(token, **params):
        calls.append(dict(params))
        return {"data": rows, "pagination": {"count": len(rows)}}

    shell.client.readings = fake_readings  # type: ignore[attr-defined]
    stored = datasets.get_dataset(shell._state, did)
    preview = shell._dataset_preview(stored)
    assert preview["eligible"] is True
    assert preview["count"] == 1
    assert preview["capped"] is False
    assert "identification" in preview["explanation"]
    assert "client-side only" in preview["explanation"]
    assert "ts 2026-01-01T00:00:00 to 2026-01-31T00:00:00" in preview["summary"]

    buf = shell._dataset_csv(did)
    assert "1.0" in buf.getvalue()
    assert "TEMP" not in buf.getvalue()
    assert "SN2" not in buf.getvalue()
    assert len(calls) >= 2
    assert calls[0] == calls[1]
    assert calls[0]["serial"] == "SN1"
    assert "identification" not in calls[0]


def test_preview_button_reports_count_cap_and_client_side_filters(tmp_path) -> None:
    shell, store = make_shell(tmp_path)
    shell.page_selector.value = "datasets"
    ds = shell.create_dataset("Preview UX")
    assert ds is not None
    did = ds["id"]

    def set_ops(data):
        datasets.get_dataset(data, did)["operations"] = [
            datasets.make_date_range("ts", start="2026-01-01T00:00:00", end="2026-01-31T00:00:00"),
            datasets.make_value_range("value", minimum=1.0, maximum=5.0),
        ]

    store.mutate(set_ops)
    shell._state = store.load()
    shell.client.readings = lambda token, **params: {  # type: ignore[attr-defined]
        "data": [
            {"ts": "2026-01-02T00:00:00", "value": 2.0},
            {"ts": "2026-01-03T00:00:00", "value": 7.0},
        ],
        "pagination": {"count": 2},
    }
    shell._render_dataset_row(datasets.get_dataset(shell._state, did))
    # Rendering alone never probes readings; trigger explicit preview first.
    shell._preview_dataset(did)
    widgets = shell._dataset_export_widgets[did]
    preview_button = widgets["preview"]
    assert preview_button.label == "Preview count"
    assert widgets["button"].disabled is False

    preview_button.clicks += 1
    text = widgets["status"].object
    assert "Preview:" in text
    assert "1 matching rows" in text
    assert "Exact count" in text
    assert "Export cap: 10,000 rows" in text
    assert "value_range on value" in text
    assert "client-side only" in text
    assert preview_button.disabled is False

    # Capped preview disables export and reports the cap explicitly.
    many = [
        {"ts": "2026-01-02T00:00:00", "value": 2.0}
        for _ in range(10002)
    ]
    shell.client.readings = lambda token, **params: {  # type: ignore[attr-defined]
        "data": many[params.get("offset", 0) : params.get("offset", 0) + params.get("limit", 1000)],
        "pagination": {"count": len(many)},
    }
    preview_button.clicks += 1
    text = widgets["status"].object
    assert "capped probe" in text
    assert "10,000" in text
    assert widgets["button"].disabled is True


def test_export_messages_cover_missing_ts_range_and_api_errors(tmp_path) -> None:
    shell, _store = make_shell(tmp_path)
    shell.page_selector.value = "datasets"
    ds = shell.create_dataset("Limits")
    assert ds is not None
    did = ds["id"]
    shell._render_dataset_row(datasets.get_dataset(shell._state, did))
    widgets = shell._dataset_export_widgets[did]
    assert widgets["button"].disabled is True
    assert "Date range (ts)" in widgets["status"].object
    assert "bounded" in widgets["status"].object
    assert "10,000" in widgets["status"].object

    def set_ops(data):
        datasets.get_dataset(data, did)["operations"] = [
            datasets.make_date_range("ts", start="2026-01-01T00:00:00", end="2026-01-31T00:00:00"),
        ]

    shell.store.mutate(set_ops)
    shell._state = shell.store.load()
    shell.client.readings = lambda token, **params: (_ for _ in ()).throw(  # type: ignore[attr-defined]
        ReadApiError(503, "upstream unavailable")
    )
    preview = shell._dataset_preview(datasets.get_dataset(shell._state, did))
    assert preview["eligible"] is False
    assert "Export unavailable" in preview["reason"]
    assert "read API" in preview["reason"]
    assert "token" not in preview["text"].lower()

    # A preview exception restores the Download button's prior eligibility.
    shell._render_dataset_row(datasets.get_dataset(shell._state, did))
    widgets = shell._dataset_export_widgets[did]
    assert widgets["button"].disabled is True
    original_preview = shell._dataset_preview

    def broken_preview(_dataset):
        raise RuntimeError("preview exploded")

    shell._dataset_preview = broken_preview  # type: ignore[method-assign]
    widgets["preview"].clicks += 1
    assert "Preview failed" in widgets["status"].object
    assert widgets["button"].disabled is True
    shell._dataset_preview = original_preview  # type: ignore[method-assign]
