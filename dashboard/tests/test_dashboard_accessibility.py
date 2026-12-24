"""Lightweight accessibility/responsive contract tests (ticket 049)."""

from __future__ import annotations

import panel as pn

from transducer_dashboard import ui_tokens as ui
from transducer_dashboard.workspace import DashboardShell
from transducer_dashboard.workspace_common import FOCUS_CSS, MODAL_CSS, RESPONSIVE_CSS, row_open_button, scrollable_table

from importlib import util
from pathlib import Path as _Path

# Import shared workspace test helpers in a cwd-independent way.
_HELPER = _Path(__file__).with_name("test_dashboard_workspace.py")
_spec = util.spec_from_file_location("test_dashboard_workspace", _HELPER)
assert _spec and _spec.loader
_mod = util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)
FakeAdminClient = _mod.FakeAdminClient
FakeReadClient = _mod.FakeReadClient
make_shell = _mod.make_shell


def _all_widgets(obj):
    found = []
    for child in getattr(obj, "objects", []) or []:
        found.append(child)
        found.extend(_all_widgets(child))
    return found


def test_focus_css_has_visible_focus_rule() -> None:
    assert ":focus-visible" in ui.FOCUS_CSS
    assert ui.COLOR_FOCUS in ui.FOCUS_CSS
    assert ":focus-visible" in MODAL_CSS
    assert "max-height" in MODAL_CSS


def test_row_open_button_is_keyboard_operable_button() -> None:
    calls: list[str] = []
    button = row_open_button("Alpha", lambda _e: calls.append("hit"), width=120, description="Open Alpha")
    assert isinstance(button, pn.widgets.Button)
    assert button.label == "Alpha"
    assert button.description == "Open Alpha"
    button.clicks += 1
    assert calls == ["hit"]


def test_scrollable_table_wraps_rows_for_horizontal_scroll() -> None:
    wrapped = scrollable_table(pn.pane.HTML("x"))
    assert "td-table-scroll" in wrapped.css_classes
    assert wrapped.styles["overflow-x"] == "auto"
    assert any(":focus-visible" in sheet for sheet in wrapped.stylesheets)


def test_dataset_rows_and_forms_expose_accessible_controls(tmp_path) -> None:
    shell, store = make_shell(tmp_path)
    shell.page_selector.value = "datasets"
    shell._render()

    # Header selector has an accessible name and responsive container class.
    assert shell.page_selector.name == "Page"
    assert "td-header-bar" in shell.header_bar.css_classes

    # Dataset row open action is a real button with a description.
    ds = shell.create_dataset("Alpha")
    assert ds is not None
    # create_dataset opens detail page; return to list to inspect row controls.
    shell._selected_dataset_id = None
    shell._render()
    name_buttons = [
        w
        for w in _all_widgets(shell.view)
        if isinstance(w, pn.widgets.Button) and "Open dataset Alpha" == str(getattr(w, "description", ""))
    ]
    assert name_buttons
    assert any(getattr(w, "label", "") == "Alpha" or getattr(w, "name", "") == "Alpha" for w in name_buttons)

    # Dataset table is wrapped for horizontal scroll and has sticky header styling.
    scrolls = [w for w in _all_widgets(shell.view) if "td-table-scroll" in getattr(w, "css_classes", [])]
    assert scrolls

    # Delete control exposes a description.
    delete_buttons = [
        w
        for w in _all_widgets(shell.view)
        if isinstance(w, pn.widgets.Button) and getattr(w, "label", "") == "Delete" and "Delete dataset" in str(getattr(w, "description", ""))
    ]
    assert delete_buttons


def test_instance_rows_and_modal_are_keyboard_and_small_viewport_friendly(tmp_path) -> None:
    admin = FakeAdminClient()
    shell, _ = make_shell(tmp_path, client=FakeReadClient())
    shell.admin_client = admin
    shell.page_selector.value = "datasources"
    shell._render()

    # Instance row open action is keyboard-operable button with description.
    row_buttons = [
        w
        for w in _all_widgets(shell.view)
        if isinstance(w, pn.widgets.Button) and getattr(w, "label", "") == "MACE A"
    ]
    assert row_buttons
    assert any("Open instance MACE A" == b.description for b in row_buttons)

    # Open modal: scrollable and has responsive/focus stylesheet.
    row_buttons[0].clicks += 1
    modal = shell._ds_add_modal
    assert modal is not None
    assert modal.scroll is True
    assert any("max-height" in sheet for sheet in modal.stylesheets)
    assert any(":focus-visible" in sheet for sheet in modal.stylesheets)

    # Icon-like canvas/speed-dial controls have descriptions.
    assert shell.tool_button.description
    assert all(getattr(b, "description", None) for b in shell.tool_buttons.values())
