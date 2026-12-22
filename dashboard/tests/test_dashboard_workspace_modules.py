"""Focused unit tests for the modular workspace shell components."""

from __future__ import annotations

from datetime import date, datetime

import panel as pn
import pytest

import transducer_dashboard.workspace as workspace
from transducer_dashboard.state import PAGE_DASHBOARDS, PAGE_DATASETS, PAGE_USERS
from transducer_dashboard.workspace_common import (
    WorkspaceCommonMixin,
    _json_dumps,
    _json_loads_maybe,
    _tags_from_text,
    _tags_to_text,
    pending_button_guard,
)
from transducer_dashboard.workspace_datasets import (
    WorkspaceDatasetsMixin,
    _dataset_date_picker_value,
    _dataset_end_date_value,
    _dataset_end_mode_label,
    _dataset_end_mode_value,
)
from transducer_dashboard.workspace_datasources import WorkspaceDatasourcesMixin
from transducer_dashboard.workspace_scenes import WorkspaceScenesMixin
from transducer_dashboard.workspace_state import (
    DatasourceViewState,
    NoticeState,
    PendingActionsState,
    SelectionState,
    ShellViewState,
    ViewStateMixin,
    coerce_page,
)

# -- composition and compatibility -------------------------------------------


def test_shell_composes_feature_mixins_and_compat_exports() -> None:
    from transducer_dashboard import (
        workspace_charts,
        workspace_common,
        workspace_datasets,
        workspace_datasources,
        workspace_scenes,
        workspace_settings,
        workspace_state,
        workspace_users,
    )

    assert issubclass(workspace.DashboardShell, ViewStateMixin)
    assert issubclass(workspace.DashboardShell, workspace_common.WorkspaceCommonMixin)
    assert issubclass(workspace.DashboardShell, workspace_scenes.WorkspaceScenesMixin)
    assert issubclass(workspace.DashboardShell, workspace_settings.WorkspaceSettingsMixin)
    assert issubclass(workspace.DashboardShell, workspace_datasources.WorkspaceDatasourcesMixin)
    assert issubclass(workspace.DashboardShell, workspace_datasets.WorkspaceDatasetsMixin)
    assert issubclass(workspace.DashboardShell, workspace_users.WorkspaceUsersMixin)
    assert workspace.bokeh_chart_view is workspace_charts.bokeh_chart_view
    assert workspace.bokeh_chart_pane is workspace_charts.bokeh_chart_pane
    assert workspace.linked_legend_figure is workspace_charts.linked_legend_figure
    assert workspace.DRAWER_CSS == workspace_common.DRAWER_CSS
    assert workspace.DATASET_EXPORT_ROW_LIMIT == workspace_datasets.DATASET_EXPORT_ROW_LIMIT
    assert workspace.ShellViewState is workspace_state.ShellViewState


def test_workspace_module_is_a_thin_orchestration_shell() -> None:
    import pathlib

    lines = len(pathlib.Path(workspace.__file__).read_text(encoding="utf-8").splitlines())
    assert lines < 1000


# -- typed view state ---------------------------------------------------------


def test_coerce_page_falls_back_to_dashboards() -> None:
    assert coerce_page(PAGE_DATASETS) == PAGE_DATASETS
    assert coerce_page(PAGE_USERS) == PAGE_USERS
    assert coerce_page("unknown-page") == PAGE_DASHBOARDS
    assert coerce_page(None) == PAGE_DASHBOARDS


def test_selection_state_signature_and_reset() -> None:
    state = SelectionState(scene_id="s1", figure_id="f1", legend_id="l1", page=PAGE_DATASETS)
    assert state.signature() == ("s1", "f1", "l1", None, PAGE_DATASETS)
    state.reset_selections(scene_id="s2")
    assert state.scene_id == "s2"
    assert state.figure_id is None
    assert state.legend_id is None
    assert state.delete_confirm is False
    assert state.page == PAGE_DATASETS


def test_pending_actions_state_guards_per_item() -> None:
    state = PendingActionsState()
    assert state.begin_item("dataset_sync", "d1") is True
    assert state.begin_item("dataset_sync", "d1") is False
    assert state.begin_item("dataset_export", "d1") is True
    assert "d1" in state.dataset_sync
    assert "d1" in state.dataset_export
    state.finish_item("dataset_sync", "d1")
    assert state.dataset_sync == set()
    assert "d1" in state.dataset_export


def test_notice_state_advances_sequence() -> None:
    state = NoticeState()
    assert [state.next() for _ in range(3)] == [1, 2, 3]


def test_datasource_view_state_close_modal_clears_refs() -> None:
    state = DatasourceViewState(
        notice="Failure",
        add_modal=pn.Modal(pn.pane.HTML("form")),
        add_template_id="tpl-1",
        add_instance_id="inst-1",
        add_widgets={"name": pn.widgets.TextInput()},
    )
    state.close_modal()
    assert state.add_modal is None
    assert state.add_template_id is None
    assert state.add_instance_id is None
    assert state.add_widgets == {}
    assert state.notice == "Failure"


def test_view_state_mixin_properties_share_backing_state() -> None:
    class Holder(ViewStateMixin):
        def __init__(self) -> None:
            self._view_state = ShellViewState()

    holder = Holder()
    holder._selected_page = PAGE_DATASETS
    holder._selected_scene_id = "scene-a"
    holder._dataset_sync_pending.add("ds-1")
    holder._ds_view = "templates"
    holder._user_notice = "Created user"

    assert holder._selected_page == holder._view_state.selection.page == PAGE_DATASETS
    assert holder._selected_scene_id == holder._view_state.selection.scene_id
    assert "ds-1" in holder._view_state.pending.dataset_sync
    assert holder._ds_view == holder._view_state.datasource.view
    assert holder._user_notice == holder._view_state.users.notice

    holder._notice_seq += 1
    assert holder._view_state.notice.seq == 1
    holder.reset_view_state()
    assert holder._selected_page == PAGE_DASHBOARDS
    assert holder._dataset_sync_pending == set()


# -- extracted pure helpers ---------------------------------------------------


def test_pending_button_guard_prevents_duplicate_and_restores_widget() -> None:
    button = pn.widgets.Button(name="Create", disabled=False)
    with pending_button_guard(button, busy_label="Creating...") as already:
        assert already is False
        assert button.disabled is True
        assert button.name == "Creating..."
        with pending_button_guard(button, busy_label="Creating...") as nested:
            assert nested is True
            assert button.name == "Creating..."
    assert button.disabled is False
    assert button.name == "Create"
    assert getattr(button, "_td_pending", False) is False

    with pending_button_guard(None) as already:
        assert already is False


def test_base_button_disabled_state_is_restored() -> None:
    button = pn.widgets.Button(name="Delete", disabled=True)
    with pending_button_guard(button, busy_label="Deleting...") as already:
        assert already is False
        assert button.disabled is True
        assert button.name == "Deleting..."
    assert button.disabled is True
    assert button.name == "Delete"


@pytest.mark.parametrize(
    ("label", "expected"),
    [
        ("Today (sliding)", "today"),
        ("Fixed date", "fixed_date"),
        ("today", "today"),
        ("fixed_date", "fixed_date"),
        ("unknown", "today"),
    ],
)
def test_dataset_end_mode_value(label: str, expected: str) -> None:
    assert _dataset_end_mode_value(label) == expected


def test_dataset_end_mode_label_round_trip() -> None:
    assert _dataset_end_mode_label("fixed_date") == "Fixed date"
    assert _dataset_end_mode_label("today") == "Today (sliding)"
    assert _dataset_end_mode_label("unknown") == "Today (sliding)"


def test_dataset_end_date_and_picker_values() -> None:
    assert _dataset_end_date_value(None) is None
    assert _dataset_end_date_value("") is None
    assert _dataset_end_date_value(date(2026, 3, 4)) == "2026-03-04"
    assert _dataset_end_date_value(datetime(2026, 3, 4, 12, 0)) == "2026-03-04"
    assert _dataset_end_date_value("2026-03-04") == "2026-03-04"
    assert _dataset_date_picker_value("2026-03-04") == date(2026, 3, 4)
    assert _dataset_date_picker_value("2026-3-4") is None
    with pytest.raises(ValueError):
        _dataset_end_date_value("2026-3-4")
    with pytest.raises(ValueError):
        _dataset_end_date_value(123)


def test_common_option_tag_and_json_helpers() -> None:
    options = {"Mean": "mean", "Sum": "sum"}
    assert WorkspaceCommonMixin._option_value(options, "sum") == "sum"
    assert WorkspaceCommonMixin._option_value(options, "missing") == "mean"
    assert WorkspaceCommonMixin._option_map([("A", "a"), ("A", "b")]) == {
        "A": "a",
        "A (2)": "b",
    }
    assert _tags_to_text({"a": "1", "b": "2"}) == "a=1\nb=2"
    assert _tags_from_text("# note\na=1\nb: 2\nlonely") == {"a": "1", "b": "2", "lonely": ""}
    assert _json_loads_maybe("  ", {"default": True}) == {"default": True}
    assert _json_loads_maybe('{"x": 1}', {}) == {"x": 1}
    assert _json_dumps({"b": 1, "a": 2}) == '{\n  "b": 1,\n  "a": 2\n}'


def test_common_option_and_heading_widgets() -> None:
    assert WorkspaceCommonMixin._option_value({"A": "a", "B": "b"}, "b") == "b"
    assert WorkspaceCommonMixin._option_value({"A": "a", "B": "b"}, "z") == "a"
    assert WorkspaceCommonMixin._option_map([("A", "a"), ("A", "a2")]) == {
        "A": "a",
        "A (2)": "a2",
    }
    heading = WorkspaceCommonMixin._settings_heading("Figure settings")
    assert isinstance(heading, pn.pane.HTML)
    assert "Figure settings" in heading.object


def test_datasource_path_and_secret_helpers() -> None:
    payload: dict[str, object] = {}
    WorkspaceDatasourcesMixin._ds_set_path(payload, "auth.download_key.ref", "cred-1")
    assert payload == {"auth": {"download_key": {"ref": "cred-1"}}}
    assert WorkspaceDatasourcesMixin._ds_get_path(payload, "auth.download_key.ref") == "cred-1"
    assert WorkspaceDatasourcesMixin._ds_get_path(payload, "auth.missing.ref", "fallback") == "fallback"
    assert WorkspaceDatasourcesMixin._ds_is_secret_field("Download key / password", "key") is True
    assert WorkspaceDatasourcesMixin._ds_is_secret_field("Location code", "location") is False


def test_datasource_redacted_test_error_never_echoes_secret() -> None:
    result = {
        "checks": [
            {"name": "Authentication", "ok": False, "detail": {"error": "401 supersecretpassword"}},
        ]
    }
    summary = WorkspaceDatasourcesMixin._ds_redacted_test_error(result)
    assert "authentication failed" in summary
    assert "supersecretpassword" not in summary
    assert WorkspaceDatasourcesMixin._ds_redacted_test_error("boom") == "connection test failed"


def test_datasource_generated_instance_id_uses_secrets_token_hex(monkeypatch) -> None:
    tokens = iter(["abcdef", "123456"])
    monkeypatch.setattr("transducer_dashboard.workspace.secrets.token_hex", lambda _n: next(tokens))
    assert WorkspaceDatasourcesMixin._ds_generated_instance_id("MACE Site") == "mace-site-abcdef"


def test_dataset_operation_row_matching_helpers() -> None:
    row = {"location": "A", "ts": "2026-03-04T12:00:00", "value": "5.5"}
    assert WorkspaceDatasetsMixin._dataset_row_matches(row, []) is True
    assert WorkspaceDatasetsMixin._dataset_row_matches(
        row, [{"type": "column_filter", "field": "location", "include": ["A"]}]
    ) is True
    assert WorkspaceDatasetsMixin._dataset_row_matches(
        row, [{"type": "column_filter", "field": "location", "exclude": ["A"]}]
    ) is False
    assert WorkspaceDatasetsMixin._dataset_row_matches(
        row, [{"type": "value_range", "field": "value", "min": 5, "max": 6}]
    ) is True
    assert WorkspaceDatasetsMixin._dataset_row_matches(
        row, [{"type": "value_range", "field": "value", "min": 6, "max": 7}]
    ) is False
    assert WorkspaceDatasetsMixin._dataset_row_matches(
        row,
        [{"type": "date_range", "field": "ts", "start": "2026-03-01", "end": "2026-03-10"}],
    ) is True
    assert WorkspaceDatasetsMixin._dataset_row_matches(
        row,
        [{"type": "date_range", "field": "ts", "start": "2026-04-01", "end": "2026-04-10"}],
    ) is False
    from datetime import timezone

    assert WorkspaceDatasetsMixin._coerce_datetime("2026-03-04T12:00:00Z") == datetime(
        2026, 3, 4, 12, 0, tzinfo=timezone.utc
    )
    assert WorkspaceDatasetsMixin._coerce_datetime("not-a-date") is None
    assert WorkspaceDatasetsMixin._datetime_to_iso(date(2026, 3, 4)) == "2026-03-04"


def test_scene_settings_signature_and_titles() -> None:
    figure = {
        "title": "Demo",
        "x_label": "Time",
        "y_label": "Value",
        "template": "v4",
        "aggregation": "mean",
        "mappings": {"y": "value", "x": "ts"},
        "start_date": "2026-01-01",
        "end_date": "2026-02-01",
        "chart_settings": {},
        "template_settings": {},
    }
    signature = WorkspaceScenesMixin._settings_signature(figure)
    assert signature[0] == "Demo"
    assert signature[5] == (("x", "ts"), ("y", "value"))
    assert WorkspaceScenesMixin._stored_field_value(figure, "title") == "Demo"
    assert WorkspaceScenesMixin._figure_title(figure) == "Demo"
    assert WorkspaceScenesMixin._legend_title({"title": "My legend"}) == "My legend"
    assert WorkspaceScenesMixin._legend_title({"figure_id": "f1"}) == "Legend"
