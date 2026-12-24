"""Ticket 051: pure view-model and helper contract tests (tickets 041-045)."""

from __future__ import annotations

from typing import Any

import panel as pn
import pytest

from transducer_dashboard import ui_tokens as ui
from transducer_dashboard.api_errors import (
    category_for_status,
    format_api_error,
    safe_error_text,
    sanitize_detail,
)
from transducer_dashboard.dataset_contract import compile_operations
from transducer_dashboard.notifications import CardChanged
from transducer_dashboard.read_client import ReadApiError
from transducer_dashboard.state import (
    PAGE_DASHBOARDS,
    PAGE_DATASETS,
    PAGE_DATASOURCES,
    PAGE_USERS,
)
from transducer_dashboard.workspace_common import (
    pending_button_guard,
    retry_button,
    row_open_button,
    scrollable_table,
)
from transducer_dashboard.workspace_datasets import WorkspaceDatasetsMixin
from transducer_dashboard.workspace_datasources import WorkspaceDatasourcesMixin
from transducer_dashboard.workspace_state import SelectionState, coerce_page

SECRET = "very-secret-value-9876543210"


@pytest.mark.parametrize(
    ("status", "category"),
    [
        (401, "unauthorized"),
        (403, "unauthorized"),
        (404, "not_found"),
        (400, "validation"),
        (405, "validation"),
        (409, "validation"),
        (422, "validation"),
        (408, "unreachable"),
        (429, "unreachable"),
        (500, "unreachable"),
        (502, "unreachable"),
        (503, "unreachable"),
        (504, "unreachable"),
        (418, "upstream_error"),
        ("bad", "upstream_error"),
    ],
)
def test_status_category_mapping(status: Any, category: str) -> None:
    assert category_for_status(status) == category


@pytest.mark.parametrize(
    "detail",
    [
        "",
        None,
        "line one\nline two",
        "line one\rline two",
        "x" * 201,
        f'password="{SECRET}"',
        f"Bearer {SECRET}",
        f"https://user:{SECRET}@internal.example",
        "token: abc",
    ],
)
def test_sanitize_detail_rejects_unsafe_text(detail: Any) -> None:
    assert sanitize_detail(detail) == ""


def test_sanitize_detail_keeps_short_safe_detail_and_non_strict_opaque_values() -> None:
    assert sanitize_detail("Invalid window") == "Invalid window"
    opaque = "abcdefghijklmnopqrstuvwx"
    assert sanitize_detail(opaque) == ""
    assert sanitize_detail(opaque, strict=False) == opaque


def test_format_api_error_uses_category_hint_and_redacts_unsafe_detail() -> None:
    message = format_api_error(
        "admin API", 422, f"invalid secret {SECRET}", category="validation", safe_detail=True
    )
    assert "request rejected as invalid" in message
    assert "check the request and retry" in message
    assert SECRET not in message
    assert "HTTP 422" in message

    safe = format_api_error("read API", 400, "Field 'start' is required", safe_detail=True)
    assert "Details: Field 'start' is required" in safe


def test_safe_error_text_redacts_generic_and_api_exceptions() -> None:
    api_error = ReadApiError(403, "secret", category="unauthorized", safe_detail=False)
    assert "authentication failed" in safe_error_text(api_error, service="read API")
    assert "secret" not in safe_error_text(api_error, service="read API")

    raw = RuntimeError(f"Traceback: connection to {SECRET} failed at C:\\Users\\secret")
    text = safe_error_text(raw, service="admin API")
    assert "admin API request failed" in text
    assert SECRET not in text
    assert "Traceback" not in text


def test_ui_status_mapping_and_rendering_escape_untrusted_text() -> None:
    assert ui.connection_status_kind(True) == "healthy"
    assert ui.connection_status_kind(False) == "failed"
    assert ui.connection_status_kind(None) == "not_checked"
    assert ui.connection_status_label(True) == "healthy"
    assert ui.connection_status_label(False) == "failed"
    assert ui.connection_status_label(None) == "not checked"

    pill = ui.status_pill("failed", text="<bad>")
    assert "&lt;bad&gt;" in pill
    assert "<bad>" not in pill
    assert ui.STATUS_STYLES["failed"]["color"] in pill


def test_pending_button_guard_prevents_duplicate_submission_and_restores_state() -> None:
    button = pn.widgets.Button(name="Save", label="Save", disabled=False)
    with pending_button_guard(button, busy_label="Saving…") as owner:
        assert owner is False
        assert button.disabled is True
        assert button.label == "Saving…"
        with pending_button_guard(button, busy_label="Saving…") as nested:
            assert nested is True

    assert button.disabled is False
    assert button.label == "Save"
    assert button.name == "Save"
    assert getattr(button, "_td_pending", False) is False

    button.disabled = True
    with pytest.raises(ValueError, match="boom"):
        with pending_button_guard(button):
            raise ValueError("boom")
    assert button.disabled is True


def test_shared_action_controls_expose_focus_and_accessibility_metadata() -> None:
    calls: list[str] = []
    retry = retry_button("Retry", lambda: calls.append("retry"))
    retry.clicks = 1  # type: ignore[assignment]
    assert retry.label == "Retry"
    assert "td-retry-button" in retry.css_classes

    open_row = row_open_button("MACE-A", lambda _event: calls.append("open"))
    assert open_row.name == "MACE-A"
    assert open_row.description == "Open MACE-A"
    assert "td-row-open" in open_row.css_classes

    table = scrollable_table(retry, open_row)
    assert "td-table-scroll" in table.css_classes
    assert table.styles["overflow-x"] == "auto"


def test_coerce_page_and_selection_state_signature() -> None:
    assert coerce_page(PAGE_DATASETS) == PAGE_DATASETS
    assert coerce_page(PAGE_DATASOURCES) == PAGE_DATASOURCES
    assert coerce_page(PAGE_USERS) == PAGE_USERS
    assert coerce_page("missing") == PAGE_DASHBOARDS
    assert coerce_page(None) == PAGE_DASHBOARDS

    selection = SelectionState(scene_id="s1", figure_id="f1", page=PAGE_DASHBOARDS)
    assert selection.signature() == ("s1", "f1", None, None, PAGE_DASHBOARDS)
    selection.reset_selections(scene_id="s2")
    assert selection.figure_id is None
    assert selection.signature() == ("s2", None, None, None, PAGE_DASHBOARDS)


@pytest.mark.parametrize(
    ("preview", "expected"),
    [
        (
            {
                "eligible": False,
                "reason": "Export unavailable:",
                "summary": "No bounded ts range.",
                "explanation": "",
            },
            "Export unavailable: No bounded ts range.",
        ),
        (
            {
                "eligible": True,
                "count": 42,
                "capped": False,
                "summary": "Filters: channel in 1",
                "explanation": "Applied client-side only.",
            },
            "Export ready: 42 matching rows.",
        ),
        (
            {
                "eligible": True,
                "count": 10_000,
                "capped": True,
                "summary": "No filters applied.",
                "explanation": "",
            },
            "Count capped at 10,000 rows",
        ),
    ],
)
def test_dataset_export_status_text_covers_disabled_exact_and_capped(
    preview: dict[str, Any], expected: str
) -> None:
    text = WorkspaceDatasetsMixin._dataset_export_status_text(preview)
    assert expected in text
    assert "<" not in text


def test_dataset_filter_summary_and_preview_explanation_are_non_secret() -> None:
    compiled = compile_operations(
        {
            "operations": [
                {"type": "date_range", "field": "ts", "start": "2026-01-01", "end": "2026-01-02"},
                {"type": "column_filter", "field": "serial_number", "include": [SECRET]},
                {"type": "value_range", "field": "value", "min": 0, "max": 10},
            ]
        }
    )
    summary = compiled.filter_summary()
    assert "ts 2026-01-01 to 2026-01-02" in summary
    assert "serial_number in 1" in summary
    assert "value 0..10" in summary
    assert SECRET not in summary
    assert compiled.has_bounded_window
    assert "client-side" in compiled.preview_explanation().lower()


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        (
            {"checks": [{"name": "auth", "ok": False, "detail": {"status_code": 401}}]},
            "auth failed (HTTP 401)",
        ),
        (
            {"checks": [{"name": "auth", "ok": False, "detail": {"error": "timeout"}}]},
            "auth timed out",
        ),
        (
            {
                "checks": [
                    {
                        "name": "dns",
                        "ok": False,
                        "detail": {"error": "Name or service not known"},
                    }
                ]
            },
            "dns DNS lookup failed",
        ),
        ({"error": f"invalid password {SECRET}"}, "missing or invalid credentials/configuration"),
        ({"error": "connect timeout"}, "connection timed out"),
        ("bad-shape", "connection test failed"),
    ],
)
def test_redacted_connection_test_error_never_echoes_secret(
    result: Any, expected: str
) -> None:
    text = WorkspaceDatasourcesMixin._ds_redacted_test_error(result)
    assert text == expected
    assert SECRET not in text


def test_datasource_field_and_identifier_pure_helpers() -> None:
    mixin = WorkspaceDatasourcesMixin
    assert mixin._ds_is_secret_field("API key", "password") is True
    assert mixin._ds_is_secret_field("Label", "name") is False
    assert mixin._ds_credential_id_for_field("inst-1", "API Key").startswith("cred-inst-1-")
    assert (
        mixin._ds_existing_credential_id("cred:cred-inst-1-api-key:api_key")
        == "cred-inst-1-api-key"
    )
    assert mixin._ds_existing_credential_id("legacy-ref") == ""


def test_change_event_fields_are_immutable_and_hashable() -> None:
    event = CardChanged("scene-1", "figure", "figure-1", frozenset({"content"}))
    assert event.scene_id == "scene-1"
    assert event.item_id == "figure-1"
    assert event.fields == frozenset({"content"})
    assert {event, event} == {event}
