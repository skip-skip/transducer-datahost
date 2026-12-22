"""Pure tests for shared dashboard UI tokens/helpers (ticket 041)."""

from __future__ import annotations

from transducer_dashboard import ui_tokens as ui


def test_status_pill_renders_text_label_and_semantic_style() -> None:
    healthy = ui.status_pill("healthy")
    assert "Healthy" in healthy
    assert "td-pill" in healthy
    assert ui.STATUS_STYLES["healthy"]["color"] in healthy
    assert ui.STATUS_STYLES["healthy"]["bg"] in healthy

    failed = ui.status_pill("failed")
    assert "Failed" in failed
    assert ui.STATUS_STYLES["failed"]["color"] in failed

    not_checked = ui.status_pill("not_checked")
    assert "Not checked" in not_checked

    # context-specific label keeps semantic styling
    custom = ui.status_pill("healthy", text="Connected")
    assert "Connected" in custom
    assert ui.STATUS_STYLES["healthy"]["color"] in custom


def test_connection_status_mapping() -> None:
    assert ui.connection_status_kind(True) == "healthy"
    assert ui.connection_status_kind(False) == "failed"
    assert ui.connection_status_kind(None) == "not_checked"
    assert ui.connection_status_label(True) == "healthy"
    assert ui.connection_status_label(False) == "failed"
    assert ui.connection_status_label(None) == "not checked"


def test_banner_and_empty_state_escape_text() -> None:
    err = ui.banner("<bad>", kind="error")
    assert "Error:" in err
    assert "&lt;bad&gt;" in err
    assert "<bad>" not in err

    info = ui.banner("ok", kind="info")
    assert "Info:" in info

    empty = ui.empty_state("<none>")
    assert "td-empty" in empty
    assert "&lt;none&gt;" in empty


def test_page_and_section_headers() -> None:
    page = ui.page_header("Datasets", "Named subsets")
    assert "<h2" in page
    assert "Datasets" in page
    assert "Named subsets" in page

    section = ui.section_title("Create dataset", "Help")
    assert "<h3" in section
    assert "Create dataset" in section
    assert "Help" in section


def test_field_label_required_marker_and_help() -> None:
    label = ui.field_label("Username", required=True, help_text="Use service account")
    assert "Username" in label
    assert "required" in label
    assert "Use service account" in label
    assert "*" in label


def test_table_styles_are_consistent() -> None:
    header = ui.table_header_styles()
    row = ui.table_row_styles()
    assert header["border-bottom"] == ui.BORDER
    assert row["border-bottom"] == ui.BORDER_SUBTLE
    assert header["align-items"] == "center"
    assert row["gap"] == ui.SPACE_MD
