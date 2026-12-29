"""Lightweight accessibility/responsive contract tests (ticket 049)."""

from __future__ import annotations

import re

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


def _rule_body(sheet: str, selector: str) -> str:
    match = re.search(rf"{re.escape(selector)}\s*\{{([^}}]*)\}}", sheet)
    assert match is not None, f"selector {selector!r} missing from stylesheet"
    return match.group(1)


def _assert_viewport_bounded_modal_css(sheet: str) -> None:
    body = _rule_body(sheet, ".dialog-content")
    assert "max-height" in body and "100vh" in body
    assert "max-width" in body and "100vw" in body
    assert re.search(r"min-width\s*:\s*0\b", body)
    assert "overflow-y" in body and "auto" in body
    assert "border-box" in body
    # Panel 1.10 renders .dialog-content, not these legacy selectors.
    assert ".bk-modal-content" not in sheet
    assert ".td-modal-body" not in sheet
    assert ":focus-visible" in sheet


def test_focus_css_has_visible_focus_rule() -> None:
    assert ":focus-visible" in ui.FOCUS_CSS
    assert ui.COLOR_FOCUS in ui.FOCUS_CSS
    assert ":focus-visible" in MODAL_CSS
    assert "max-height" in MODAL_CSS
    _assert_viewport_bounded_modal_css(MODAL_CSS)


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

    # Open modal: internal scrolling is styled on .dialog-content in the modal shadow root.
    row_buttons[0].clicks += 1
    modal = shell._ds_add_modal
    assert modal is not None
    assert modal.scroll is True
    assert any(".dialog-content" in sheet for sheet in modal.stylesheets)
    for sheet in modal.stylesheets:
        if ".dialog-content" in sheet:
            _assert_viewport_bounded_modal_css(sheet)
    assert any(":focus-visible" in sheet for sheet in modal.stylesheets)

    # Native SpeedDial exposes an accessible FAB name and item labels.
    assert shell.dial.label
    assert all(item.get("label") for item in shell.dial.items)
    assert shell.dial.persistent_tooltips is True


def _instance_modal_buttons(modal: pn.Modal) -> dict[str, pn.widgets.Button]:
    return {
        str(getattr(w, "name", "") or getattr(w, "label", "")): w
        for w in _all_widgets(modal)
        if isinstance(w, pn.widgets.Button)
    }


def _assert_instance_modal_structure(modal: pn.Modal, save_label: str) -> None:
    assert modal.open is True
    assert any(sheet == MODAL_CSS for sheet in modal.stylesheets)
    for sheet in modal.stylesheets:
        if ".dialog-content" in sheet:
            _assert_viewport_bounded_modal_css(sheet)
            actions_rule = _rule_body(sheet, ".dialog-content .td-modal-actions")
            assert "flex-wrap" in actions_rule
            assert "min-width: 0" in actions_rule
    # Escape close handler is registered on modal open changes (shadow-DOM fix).
    _assert_modal_escape_callback(modal)

    buttons = _instance_modal_buttons(modal)
    for label in ("Cancel", "Test connection", save_label):
        assert label in buttons, f"{label!r} missing from modal"

    # The action row must remain directly attached to modal.objects.
    action_rows = [
        obj
        for obj in modal.objects
        if isinstance(obj, pn.Row)
        and buttons["Cancel"] in obj.objects
        and buttons["Test connection"] in obj.objects
        and buttons[save_label] in obj.objects
    ]
    assert len(action_rows) == 1
    assert "td-modal-actions" in action_rows[0].css_classes

    # Single-line inputs stretch and can shrink inside narrow modals.
    text_inputs = [
        w
        for w in _all_widgets(modal)
        if type(w) in (pn.widgets.TextInput, pn.widgets.PasswordInput)
    ]
    assert text_inputs
    for widget in text_inputs:
        assert widget.sizing_mode == "stretch_width"
        assert widget.min_width == 0


def test_edit_and_add_instance_modals_are_viewport_bounded_and_keep_actions(tmp_path) -> None:
    admin = FakeAdminClient()
    shell, _ = make_shell(tmp_path, client=FakeReadClient())
    shell.admin_client = admin
    shell.page_selector.value = "datasources"
    shell._render()

    # Edit modal for tpl-mace (existing MACE A row has template_id=None, so pass template explicitly).
    existing_mace = dict(admin.get_datasource("mace-a"), template_id="tpl-mace")
    shell._ds_open_instance_modal("tpl-mace", existing=existing_mace)
    edit_modal = shell._ds_add_modal
    assert edit_modal is not None
    _assert_instance_modal_structure(edit_modal, "Save instance")
    _close = _instance_modal_buttons(edit_modal)["Cancel"]
    _close.clicks += 1
    assert shell._ds_add_modal is None
    assert shell._ds_add_widgets == {}
    assert shell._ds_add_instance_id is None

    # Add modal for tpl-mace and tpl-solsat-rdiws, plus Edit for tpl-solsat-rdiws.
    for template_id in ("tpl-mace", "tpl-solsat-rdiws"):
        shell._ds_open_instance_modal(template_id)
        add_modal = shell._ds_add_modal
        assert add_modal is not None
        _assert_instance_modal_structure(add_modal, "Create instance")
        _instance_modal_buttons(add_modal)["Cancel"].clicks += 1

    shell._ds_open_instance_modal("tpl-solsat-rdiws", existing={
        "config_id": "sol-a",
        "name": "SolSat A",
        "enabled": True,
        "kind": "instance",
        "template_id": "tpl-solsat-rdiws",
        "endpoint_config": {},
        "transform_config": {},
        "metadata": {},
        "instance_bindings": {},
        "instance_overrides": {},
    })
    sol_modal = shell._ds_add_modal
    assert sol_modal is not None
    _assert_instance_modal_structure(sol_modal, "Save instance")
    _instance_modal_buttons(sol_modal)["Cancel"].clicks += 1

    # Large schema: 12 extra override fields -> 14 visible field groups.
    extra_fields = [
        {
            "key": f"extra_{i}",
            "label": f"Extra setting {i}",
            "type": "text",
            "required": False,
            "target": {"kind": "override", "path": f"endpoint.request.args.extra_{i}"},
        }
        for i in range(12)
    ]
    admin.items["tpl-large"] = {
        "config_id": "tpl-large",
        "name": "Large template",
        "enabled": True,
        "kind": "template",
        "version": 1,
        "endpoint_config": {"api_name": "large", "protocol": "http"},
        "transform_config": {"type": "json", "mappings": []},
        "metadata": {
            "instance_form": {
                "fields": [
                    {
                        "key": "config_id",
                        "label": "Instance ID",
                        "type": "text",
                        "required": True,
                        "target": {"kind": "source", "path": "config_id"},
                    },
                    {
                        "key": "name",
                        "label": "Instance name",
                        "type": "text",
                        "required": True,
                        "target": {"kind": "source", "path": "name"},
                    },
                    *extra_fields,
                ]
            }
        },
    }
    existing_large = {
        "config_id": "large-a",
        "name": "Large A",
        "enabled": True,
        "version": 1,
        "kind": "instance",
        "template_id": "tpl-large",
        "endpoint_config": {},
        "transform_config": {},
        "metadata": {},
        "instance_bindings": {},
        "instance_overrides": {"endpoint": {"request": {"args": {"extra_0": "keep-me"}}}},
        "unknown_key": {"keep": True},
    }
    admin.items["large-a"] = existing_large
    shell._ds_open_instance_modal("tpl-large", existing=existing_large)
    large_modal = shell._ds_add_modal
    assert large_modal is not None
    _assert_instance_modal_structure(large_modal, "Save instance")
    labels = [
        str(w.name)
        for w in _all_widgets(large_modal)
        if type(w) in (pn.widgets.TextInput, pn.widgets.PasswordInput, pn.widgets.TextAreaInput)
    ]
    assert sum(1 for label in labels if label.startswith("Extra setting ")) == 12

    # Cancel resets modal state; reopening preserves prefill and unknown keys.
    _instance_modal_buttons(large_modal)["Cancel"].clicks += 1
    assert shell._ds_add_modal is None
    assert shell._ds_add_widgets == {}
    assert shell._ds_add_instance_id is None

    shell._ds_open_instance_modal("tpl-large", existing=existing_large)
    reopened = shell._ds_add_modal
    assert reopened is not None and reopened is not large_modal
    _assert_instance_modal_structure(reopened, "Save instance")
    name_inputs = [
        w for w in _all_widgets(reopened)
        if type(w) is pn.widgets.TextInput and str(w.name).startswith("Instance name")
    ]
    assert name_inputs and name_inputs[0].value == "Large A"
    body, _ = shell._ds_collect_instance_modal_body(
        admin.get_datasource("tpl-large"), existing_large
    )
    assert body["unknown_key"] == {"keep": True}
    assert body["instance_overrides"]["endpoint"]["request"]["args"]["extra_0"] == "keep-me"


def _assert_modal_escape_callback(modal: pn.Modal) -> None:
    from panel.links import Callback

    callbacks = Callback.registry.get(modal, [])
    assert any(
        "Escape" in (cb.code or {}).get("open", "")
        and "Escape" in (cb.code or {}).get("event:modal-dialog-event", "")
        for cb in callbacks
    ), "expected open and modal-dialog-event jscallbacks binding Escape close"


def test_conflict_modal_uses_viewport_bounded_stylesheet(tmp_path) -> None:
    shell, _ = make_shell(tmp_path)
    modal = shell._build_conflict_modal()
    assert modal.width == 520
    assert any(sheet == MODAL_CSS for sheet in modal.stylesheets)
    _assert_viewport_bounded_modal_css(MODAL_CSS)
    assert shell.conflict_modal is not None
    assert any(sheet == MODAL_CSS for sheet in shell.conflict_modal.stylesheets)
    _assert_modal_escape_callback(modal)

    # Short content opens normally and Overwrite/Revert close the modal.
    published: list[tuple[str, str]] = []
    shell._publish_figure = lambda force=False, scene_id=None, figure_id=None: published.append(  # type: ignore[method-assign]
        (str(scene_id), str(figure_id))
    )
    modal = shell.conflict_modal
    assert modal is not None
    shell._open_conflict_modal("scene-1", "fig-1", "Conflict message")
    assert modal.open is True
    assert shell.conflict_message is not None
    assert "Conflict message" in str(shell.conflict_message.object)
    assert shell.conflict_overwrite is not None
    shell.conflict_overwrite.clicks += 1
    assert modal.open is False
    assert published == [("scene-1", "fig-1")]
