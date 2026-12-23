"""Datasets page, detail views, operations, and capped CSV export."""

from __future__ import annotations

import csv
import html
import io
from datetime import date, datetime, timedelta
from typing import Any

import panel as pn

from . import datasets, scenes
from . import ui_tokens as ui
from .api_errors import safe_error_text
from .read_client import ReadApiError
from .workspace_common import retry_button
from .state import (
    AGGREGATION_WINDOWS,
    DATASET_AGGREGATIONS,
    PAGE_DATASETS,
    StateError,
    default_dataset_sync,
)

DATASET_EXPORT_ROW_LIMIT = 10000


DATASET_PROBE_ROWS = 2000


DATASET_READING_FIELDS = [
    "location",
    "location_id",
    "serial_number",
    "channel_no",
    "identification",
    "unit",
    "data_kind",
    "series_id",
    "file_id",
    "ts",
    "ts_utc",
    "value",
    "filename",
    "download_time",
    "is_aquifer_test",
    "timezone",
]


DATASET_COLUMN_FILTER_FIELDS = DATASET_READING_FIELDS


DATASET_DATE_FIELDS = ["ts", "ts_utc", "download_time"]


DATASET_VALUE_FIELDS = ["value"]


DATASET_END_MODE_OPTIONS = {
    "Today (sliding)": "today",
    "Fixed date": "fixed_date",
}


DATASET_END_MODE_LABELS = {
    value: label for label, value in DATASET_END_MODE_OPTIONS.items()
}


def _dataset_end_mode_value(label: Any) -> str:
    """Return the state value for a visible label or an already-normalized value."""

    text = str(label)
    if text in DATASET_END_MODE_LABELS:
        return text
    return DATASET_END_MODE_OPTIONS.get(text, "today")


def _dataset_end_mode_label(value: Any) -> str:
    """Translate a state window-end value into its visible label."""

    return DATASET_END_MODE_LABELS.get(str(value), "Today (sliding)")


def _dataset_end_date_value(raw: Any) -> str | None:
    """Return a canonical YYYY-MM-DD value for state, or None for no date."""

    if raw is None or raw == "":
        return None
    if isinstance(raw, datetime):
        raw = raw.date()
    if isinstance(raw, date):
        return raw.isoformat()
    if isinstance(raw, str):
        parsed = date.fromisoformat(raw)
        if parsed.isoformat() != raw:
            raise ValueError("End date must be YYYY-MM-DD")
        return parsed.isoformat()
    raise ValueError("End date must be a valid date")


def _dataset_date_picker_value(raw: Any) -> date | None:
    """Return a DatePicker value for a canonical state date string."""

    try:
        value = _dataset_end_date_value(raw)
    except ValueError:
        return None
    return date.fromisoformat(value) if value is not None else None


class WorkspaceDatasetsMixin:
    """Workspace mixin: datasets helpers and callbacks."""

    def _set_dataset_form_error(self, message: str) -> None:
        error = self.dataset_create_error
        if error is not None:
            error.object = ui.banner(message, kind="error")
            error.visible = True
        self._show_notice(message)


    def _set_dataset_form_info(self, message: str) -> None:
        error = self.dataset_create_error
        if error is not None:
            error.object = ui.banner(message, kind="info")
            error.visible = True
        self._clear_notice()


    def _dataset_create_form_sync(self) -> dict[str, Any] | None:
        """Read the creation form, returning state-ready sync settings."""

        name = self.dataset_create_name
        window_days = self.dataset_create_window_days
        end_mode = self.dataset_create_end_mode
        end_date = self.dataset_create_end_date
        refresh = self.dataset_create_refresh_hours
        aggregation = self.dataset_create_aggregation
        frame_size = self.dataset_create_frame_size
        frame_unit = self.dataset_create_frame_unit
        if any(
            widget is None
            for widget in (
                name,
                window_days,
                end_mode,
                end_date,
                refresh,
                aggregation,
                frame_size,
                frame_unit,
            )
        ):
            # Form not rendered yet (e.g. a direct create_dataset() call).
            return default_dataset_sync()

        assert window_days is not None and refresh is not None
        assert end_mode is not None and end_date is not None
        assert aggregation is not None and frame_size is not None and frame_unit is not None

        try:
            days = int(window_days.value or 1)
            hours = int(refresh.value or 1)
            size = int(frame_size.value or 1)
            mode = _dataset_end_mode_value(end_mode.value)
            selected_date = _dataset_end_date_value(end_date.value)
        except (TypeError, ValueError):
            self._set_dataset_form_error(
                "Enter valid window length, refresh, frame size, and end date."
            )
            return None

        if days < 1 or hours < 1 or size < 1:
            self._set_dataset_form_error(
                "Window length, refresh, and frame size must be at least 1."
            )
            return None
        if mode == "fixed_date" and selected_date is None:
            self._set_dataset_form_error("End date is required for fixed-date mode.")
            return None
        if mode == "today":
            selected_date = None

        return {
            "enabled": True,
            "refresh_interval_hours": hours,
            "aggregation_method": str(aggregation.value or "mean"),
            "window_days": days,
            "window_end_mode": mode,
            "window_end_date": selected_date,
            "frame": {"size": size, "unit": str(frame_unit.value or "hour")},
        }


    def _on_add_dataset(self, event: Any = None) -> None:
        button = getattr(self, "dataset_create_button", None)
        with self._pending_button(button, busy_label="Creating...") as already:
            if already:
                return
            sync = self._dataset_create_form_sync()
            if sync is None:
                return
            name = (
                str(self.dataset_create_name.value or "").strip()
                if self.dataset_create_name
                else ""
            )
            self.create_dataset(name or None, sync)


    def create_dataset(
        self, name: str | None = None, sync: dict[str, Any] | None = None
    ) -> dict[str, Any] | None:
        if getattr(self, "_dataset_create_pending", False):
            return None
        if not self._require_active_session(action="create dataset"):
            return None
        self._dataset_create_pending = True
        try:
            label = self.session.label

            def operation(data: dict[str, Any]) -> dict[str, Any]:
                dataset = datasets.create_dataset(data, name, sync)
                scenes.set_ui(
                    data,
                    label,
                    selected_dataset_id=dataset["id"],
                    page=PAGE_DATASETS,
                )
                return dataset

            try:
                self._state, dataset = self.store.mutate(operation)
            except (datasets.DatasetError, scenes.SceneError, StateError) as exc:
                self._set_dataset_form_error(str(exc))
                return None

            self._selected_dataset_id = dataset["id"]
            self._selected_page = PAGE_DATASETS
            self._dataset_delete_confirm_id = None
            if self.dataset_create_error is not None:
                self.dataset_create_error.object = ""
                self.dataset_create_error.visible = False
            ok = self._sync_dataset_demands(dataset["id"])
            self.refresh()
            if ok:
                self._show_notice(
                    f"Dataset created: {dataset.get('name', dataset['id'])} ({dataset['id'][:8]}).",
                    "info",
                )
            return dataset
        finally:
            self._dataset_create_pending = False


    def _open_dataset(self, dataset_id: str) -> None:
        self.select_dataset(dataset_id)


    def select_dataset(self, dataset_id: str) -> None:
        label = self.session.label

        def operation(data: dict[str, Any]) -> None:
            if datasets.find_dataset(data, dataset_id) is None:
                raise datasets.DatasetNotFound("dataset not found")
            scenes.set_ui(data, label, selected_dataset_id=dataset_id, page=PAGE_DATASETS)

        try:
            self._state, _ = self.store.mutate(operation)
        except (datasets.DatasetError, scenes.SceneError, StateError) as exc:
            self._recover(str(exc), exc=exc)
            return

        self._selected_dataset_id = dataset_id
        self._selected_page = PAGE_DATASETS
        self._dataset_delete_confirm_id = None
        self._clear_notice()
        self.refresh()


    def _request_delete_dataset(self, dataset_id: str) -> None:
        if not self._require_active_session(action="request delete dataset"):
            return
        self._dataset_delete_confirm_id = dataset_id
        self._clear_notice()
        self.refresh()


    def _cancel_delete_dataset(self) -> None:
        self._dataset_delete_confirm_id = None
        self.refresh()


    def _confirm_delete_dataset(self, dataset_id: str) -> None:
        if self._dataset_delete_pending:
            return
        if not self._require_active_session(action="delete dataset"):
            return
        label = self.session.label
        was_selected = self._selected_dataset_id == dataset_id
        deleted = datasets.find_dataset(self._state, dataset_id)
        deleted_name = str(deleted.get("name", dataset_id)) if isinstance(deleted, dict) else dataset_id

        def operation(data: dict[str, Any]) -> None:
            datasets.delete_dataset(data, dataset_id)
            selected = None if was_selected else self._selected_dataset_id
            if selected is not None and datasets.find_dataset(data, selected) is None:
                selected = None
            scenes.set_ui(data, label, selected_dataset_id=selected, page=PAGE_DATASETS)

        self._dataset_delete_pending = True
        try:
            try:
                self._state, _ = self.store.mutate(operation)
            except (datasets.DatasetError, scenes.SceneError, StateError) as exc:
                self._recover(str(exc), exc=exc)
                return

            # Best-effort: remove inferred demand rows for deleted dataset.
            if self.admin_client is not None:
                try:
                    self.admin_client.delete_dataset_demand(dataset_id)
                except Exception:
                    pass

            if was_selected:
                self._selected_dataset_id = None
            self._dataset_delete_confirm_id = None
            self.refresh()
            self._show_notice(
                f"Dataset deleted: {deleted_name} ({dataset_id[:8]}).", "info"
            )
        finally:
            self._dataset_delete_pending = False


    def _back_to_datasets(self, event: Any = None) -> None:
        label = self.session.label
        try:
            self._state, _ = self.store.mutate(
                lambda data: scenes.set_ui(
                    data, label, selected_dataset_id=None, page=PAGE_DATASETS
                )
            )
        except (scenes.SceneError, StateError) as exc:
            self._recover(str(exc), exc=exc)
            return
        self._selected_dataset_id = None
        self._dataset_delete_confirm_id = None
        self._clear_notice()
        self.refresh()


    def _render_dataset_create_section(self) -> pn.Column:
        defaults = default_dataset_sync()

        name = pn.widgets.TextInput(
            name="",
            value="",
            placeholder="Leave blank for a generated name",
            width=260,
            margin=0,
        )
        self.dataset_create_name = name
        window_days = pn.widgets.IntInput(
            name="",
            value=int(defaults["window_days"]),
            start=1,
            step=1,
            width=150,
            margin=0,
        )
        self.dataset_create_window_days = window_days
        end_mode = pn.widgets.Select(
            name="",
            options=DATASET_END_MODE_OPTIONS,
            value=_dataset_end_mode_label(defaults["window_end_mode"]),
            width=170,
            margin=0,
        )
        self.dataset_create_end_mode = end_mode
        end_date = pn.widgets.DatePicker(
            name="",
            value=None,
            disabled=True,
            width=160,
            margin=0,
        )
        self.dataset_create_end_date = end_date
        refresh_hours = pn.widgets.IntInput(
            name="",
            value=int(defaults["refresh_interval_hours"]),
            start=1,
            step=1,
            width=140,
            margin=0,
        )
        self.dataset_create_refresh_hours = refresh_hours
        aggregation = pn.widgets.Select(
            name="",
            options=list(DATASET_AGGREGATIONS),
            value=str(defaults["aggregation_method"]),
            width=160,
            margin=0,
        )
        self.dataset_create_aggregation = aggregation
        frame_size = pn.widgets.IntInput(
            name="",
            value=int(defaults["frame"]["size"]),
            start=1,
            step=1,
            width=120,
            margin=0,
        )
        self.dataset_create_frame_size = frame_size
        frame_unit = pn.widgets.Select(
            name="",
            options=list(AGGREGATION_WINDOWS),
            value=str(defaults["frame"]["unit"]),
            width=120,
            margin=0,
        )
        self.dataset_create_frame_unit = frame_unit
        error = pn.pane.HTML("", visible=False, sizing_mode="stretch_width", margin=0)
        self.dataset_create_error = error

        def on_end_mode(event: Any) -> None:
            if event.type != "changed" or event.name != "value":
                return
            fixed = _dataset_end_mode_value(event.new) == "fixed_date"
            end_date.disabled = not fixed
            if not fixed:
                end_date.value = None
            error.object = ""
            error.visible = False

        end_mode.param.watch(on_end_mode, "value", onlychanged=True)

        create_button = pn.widgets.Button(
            name="Create dataset",
            button_type=ui.BUTTON_PRIMARY,
            width=140,
            margin=0,
        )
        self.dataset_create_button = create_button
        create_button.on_click(self._on_add_dataset)

        return pn.Column(
            pn.pane.HTML(
                ui.section_title(
                    "Create dataset",
                    "Sync settings are saved with the dataset and applied to all its sources. End date is required only for a fixed date window.",
                ),
                sizing_mode="stretch_width",
            ),
            pn.Row(
                pn.Column(pn.pane.HTML(ui.field_label("Dataset name", required=False, help_text="Optional. Leave blank for a generated name."), margin=0), name, margin=0),
                pn.Column(pn.pane.HTML(ui.field_label("Window length (days)", required=True, help_text="Data coverage window (>= 1 day)."), margin=0), window_days, margin=0),
                pn.Column(pn.pane.HTML(ui.field_label("Window end", required=True, help_text="Choose a sliding or fixed end date."), margin=0), end_mode, margin=0),
                pn.Column(pn.pane.HTML(ui.field_label("End date", required=False, help_text="Required only when Window end is Fixed date."), margin=0), end_date, margin=0),
                sizing_mode="stretch_width",
                styles={"align-items": "end"},
                margin=0,
            ),
            pn.Row(
                pn.Column(pn.pane.HTML(ui.field_label("Refresh (hours)", required=True, help_text="1-hour increments."), margin=0), refresh_hours, margin=0),
                pn.Column(pn.pane.HTML(ui.field_label("Aggregation method", required=True), margin=0), aggregation, margin=0),
                pn.Column(pn.pane.HTML(ui.field_label("Frame size", required=True), margin=0), frame_size, margin=0),
                pn.Column(pn.pane.HTML(ui.field_label("Frame unit", required=True), margin=0), frame_unit, margin=0),
                sizing_mode="stretch_width",
                styles={"align-items": "end"},
                margin=(4, 0, 0, 0),
            ),
            error,
            create_button,
            sizing_mode="stretch_width",
            margin=(0, 0, 16, 0),
        )


    def _render_datasets_page(self) -> pn.Column:
        if self._selected_dataset_id is not None:
            dataset = datasets.find_dataset(self._state, self._selected_dataset_id)
            if dataset is not None:
                return self._render_dataset_detail_page(dataset)
            # stale selection; clear on next save/render cycle
            self._selected_dataset_id = None

        header = pn.Row(
            pn.Column(
                pn.pane.HTML(
                    ui.page_header("Datasets", "Named subsets of the main data block."),
                    margin=0,
                    sizing_mode="stretch_width",
                ),
                sizing_mode="stretch_width",
                margin=0,
            ),
            pn.widgets.Button(
                label="Add dataset",
                button_type=ui.BUTTON_PRIMARY,
                width=120,
                margin=0,
                on_click=self._on_add_dataset,
            ),
            sizing_mode="stretch_width",
            styles={"align-items": "flex-start", "justify-content": "space-between", "gap": ui.SPACE_MD},
            margin=(0, 0, 16, 0),
        )

        rows: list[Any] = [
            self._render_dataset_create_section(),
            self._render_dataset_list_header(),
        ]
        dataset_items = datasets.list_datasets(self._state)
        if not dataset_items:
            rows.append(
                pn.pane.HTML(
                    ui.empty_state("No datasets yet. Add a dataset to get started."),
                    sizing_mode="stretch_width",
                    margin=0,
                )
            )
        else:
            for dataset in dataset_items:
                rows.append(self._render_dataset_row(dataset))

        sections = [header, pn.Column(*rows, sizing_mode="stretch_width", margin=0)]
        return pn.Column(
            *sections,
            css_classes=["td-canvas"],
            sizing_mode="stretch_both",
            styles={
                "padding": "1rem 1.25rem",
                "background": "#fff",
                "min-height": "0",
                "overflow-y": "auto",
            },
        )


    def _dataset_source_options(self) -> tuple[dict[str, str], str | None]:
        if self.admin_client is None:
            return {}, "API source options unavailable; dataset config is still saved locally."
        try:
            rows = self.admin_client.list_datasources(kind="instance")
        except Exception:
            return {}, "API source options unavailable; dataset config is still saved locally."
        options: dict[str, str] = {}
        for row in rows:
            if not isinstance(row, dict):
                continue
            config_id = str(row.get("config_id") or "").strip()
            if not config_id:
                continue
            name = str(row.get("name") or config_id).strip() or config_id
            label = f"{name} ({config_id})"
            options[label] = config_id
        # stable by label
        return dict(sorted(options.items(), key=lambda item: item[0].lower())), None


    def _sync_dataset_demands(self, dataset_id: str) -> bool:
        # Best-effort control-plane sync: dataset config is source of truth.
        if self.admin_client is None:
            return True
        dataset = datasets.find_dataset(self._state, dataset_id)
        if dataset is None:
            return True
        body = {
            "dataset_id": str(dataset.get("id") or dataset_id),
            "name": str(dataset.get("name") or dataset_id),
            "sources": [str(v) for v in (dataset.get("sources") or []) if isinstance(v, str)],
            "sync": dataset.get("sync") or {},
        }
        try:
            self.admin_client.sync_dataset_demands(body)
        except Exception as exc:
            self._show_notice(
                f"Dataset saved, but demand sync failed: {safe_error_text(exc, service='admin API')}",
                "error",
            )
            return False
        return True


    def _set_dataset_section_message(self, message: str, *, kind: str = "info") -> None:
        pane = getattr(self, "dataset_sync_message", None)
        if pane is not None:
            pane.object = ui.banner(message, kind=kind) if message else ""
            pane.visible = bool(message)


    def _save_dataset_sources(self, dataset_id: str, sources: list[str]) -> None:
        if dataset_id in self._dataset_sync_pending:
            return
        if not self._require_active_session(action="save dataset sources"):
            return
        self._dataset_sync_pending.add(dataset_id)
        try:
            def operation(data: dict[str, Any]) -> None:
                datasets.update_sources(data, dataset_id, sources)

            try:
                self._state, _ = self.store.mutate(operation)
            except (datasets.DatasetError, scenes.SceneError, StateError) as exc:
                self._show_notice(str(exc), "error")
                self._set_dataset_section_message(str(exc), kind="error")
                return
            ok = self._sync_dataset_demands(dataset_id)
            self.refresh()
            if ok:
                text = f"Dataset sources saved ({len(sources)} selected)."
                self._show_notice(text, "info")
                self._set_dataset_section_message(text)
        finally:
            self._dataset_sync_pending.discard(dataset_id)


    def _save_dataset_sync(self, dataset_id: str, **changes: Any) -> None:
        if dataset_id in self._dataset_sync_pending:
            return
        if not self._require_active_session(action="save dataset sync settings"):
            return
        self._dataset_sync_pending.add(dataset_id)
        try:
            def operation(data: dict[str, Any]) -> None:
                datasets.update_sync(data, dataset_id, changes)

            try:
                self._state, _ = self.store.mutate(operation)
            except (datasets.DatasetError, scenes.SceneError, StateError) as exc:
                self._show_notice(str(exc), "error")
                self._set_dataset_section_message(str(exc), kind="error")
                return
            ok = self._sync_dataset_demands(dataset_id)
            self.refresh()
            if ok:
                text = "Dataset sync settings saved."
                self._show_notice(text, "info")
                self._set_dataset_section_message(text)
        finally:
            self._dataset_sync_pending.discard(dataset_id)


    def _render_dataset_sources_section(self, dataset: dict[str, Any]) -> pn.Column:
        dataset_id = str(dataset.get("id"))
        selected = [str(v) for v in (dataset.get("sources") or []) if isinstance(v, str) and v.strip()]
        options, options_error = self._dataset_source_options()
        # Preserve unknown/legacy IDs so they remain visible/editable.
        for source_id in selected:
            if source_id not in options.values():
                options[f"{source_id} (unavailable)"] = source_id
        source_input = pn.widgets.MultiChoice(
            name="API endpoint instances",
            options=options,
            value=[v for v in selected if v in set(options.values())],
            placeholder="Select API endpoint instances...",
            sizing_mode="stretch_width",
            margin=(0, 0, 8, 0),
        )

        def on_sources(event: Any, did: str = dataset_id) -> None:
            if event.type != "changed" or event.name != "value":
                return
            values = [str(v) for v in (event.new or []) if isinstance(v, str)]
            self._save_dataset_sources(did, values)

        source_input.param.watch(on_sources, "value", onlychanged=True)
        help_text = (
            "Select one or more API endpoint instances. Empty selection means no scheduled pulls for this dataset. "
            "Sources and Sync determine what is pulled/materialized; Filters narrow canonical data after materialization."
        )
        if options_error:
            help_text = f"{help_text} {options_error}"
        elif not options:
            help_text = f"{help_text} No API endpoint instances are available."

        return pn.Column(
            pn.pane.HTML("<h3 style='margin:0 0 0.25rem 0;'>Sources</h3>", sizing_mode="stretch_width"),
            pn.pane.HTML(
                f"<p class='td-muted' style='margin:0 0 0.5rem 0;color:#5b6472;'>{html.escape(help_text)}</p>",
                sizing_mode="stretch_width",
            ),
            source_input,
            sizing_mode="stretch_width",
            margin=(0, 0, 14, 0),
        )


    def _render_dataset_sync_section(self, dataset: dict[str, Any]) -> pn.Column:
        dataset_id = str(dataset.get("id"))
        sync = dataset.get("sync") if isinstance(dataset.get("sync"), dict) else {}
        frame = sync.get("frame") if isinstance(sync.get("frame"), dict) else {}
        # Compat read for pre-v7 in-memory docs.
        if not frame and isinstance(sync.get("aggregation_window"), dict):
            frame = sync["aggregation_window"]

        window_days = pn.widgets.IntInput(
            name="",
            value=int(sync.get("window_days") or 1),
            start=1,
            step=1,
            width=160,
            margin=0,
        )
        self.dataset_sync_window_days = window_days
        end_mode = pn.widgets.Select(
            name="",
            options=DATASET_END_MODE_OPTIONS,
            value=_dataset_end_mode_label(sync.get("window_end_mode")),
            width=170,
            margin=0,
        )
        self.dataset_sync_end_mode = end_mode
        end_date = pn.widgets.DatePicker(
            name="",
            value=_dataset_date_picker_value(sync.get("window_end_date")),
            disabled=_dataset_end_mode_value(end_mode.value) != "fixed_date",
            width=160,
            margin=0,
        )
        self.dataset_sync_end_date = end_date
        refresh_hours = pn.widgets.IntInput(
            name="",
            value=int(sync.get("refresh_interval_hours") or 1),
            start=1,
            step=1,
            width=140,
            margin=0,
        )
        self.dataset_sync_refresh_hours = refresh_hours
        agg_method = pn.widgets.Select(
            name="",
            options=list(DATASET_AGGREGATIONS),
            value=str(sync.get("aggregation_method") or "mean"),
            width=170,
            margin=0,
        )
        self.dataset_sync_aggregation = agg_method
        frame_size = pn.widgets.IntInput(
            name="",
            value=int(frame.get("size") or 1),
            start=1,
            step=1,
            width=120,
            margin=0,
        )
        self.dataset_sync_frame_size = frame_size
        frame_unit = pn.widgets.Select(
            name="",
            options=list(AGGREGATION_WINDOWS),
            value=str(frame.get("unit") or "hour"),
            width=120,
            margin=0,
        )
        self.dataset_sync_frame_unit = frame_unit
        message = pn.pane.HTML("", visible=False, sizing_mode="stretch_width", margin=0)
        self.dataset_sync_message = message

        def show_error(text: str) -> None:
            message.object = ui.banner(text, kind="error")
            message.visible = True

        def clear_error() -> None:
            message.object = ""
            message.visible = False

        def show_info(text: str) -> None:
            message.object = ui.banner(text, kind="info")
            message.visible = True

        def on_window_days(event: Any, did: str = dataset_id) -> None:
            if event.type == "changed" and event.name == "value":
                self._save_dataset_sync(did, window_days=int(event.new or 1))

        def on_end_mode(event: Any, did: str = dataset_id) -> None:
            if event.type != "changed" or event.name != "value":
                return
            mode = _dataset_end_mode_value(event.new)
            if mode == "fixed_date":
                # Keep the mode change local until a date is selected: state
                # validation requires a date in fixed-date mode.
                end_date.disabled = False
                show_error("End date is required for fixed-date mode.")
                return
            end_date.disabled = True
            end_date.value = None
            clear_error()
            self._save_dataset_sync(
                did, window_end_mode="today", window_end_date=None
            )

        def on_end_date(event: Any, did: str = dataset_id) -> None:
            if event.type != "changed" or event.name != "value":
                return
            if _dataset_end_mode_value(end_mode.value) != "fixed_date":
                return
            if event.new is None:
                show_error("End date is required for fixed-date mode.")
                return
            try:
                selected = _dataset_end_date_value(event.new)
            except ValueError:
                show_error("End date must be a valid date.")
                return
            if selected is None:
                show_error("End date is required for fixed-date mode.")
                return
            clear_error()
            self._save_dataset_sync(
                did, window_end_mode="fixed_date", window_end_date=selected
            )

        def on_refresh(event: Any, did: str = dataset_id) -> None:
            if event.type == "changed" and event.name == "value":
                self._save_dataset_sync(did, refresh_interval_hours=int(event.new or 1))

        def on_agg(event: Any, did: str = dataset_id) -> None:
            if event.type == "changed" and event.name == "value":
                self._save_dataset_sync(did, aggregation_method=str(event.new))

        def on_frame_size(
            event: Any, did: str = dataset_id, unit: pn.widgets.Select = frame_unit
        ) -> None:
            if event.type == "changed" and event.name == "value":
                self._save_dataset_sync(
                    did,
                    frame={"size": int(event.new or 1), "unit": str(unit.value or "hour")},
                )

        def on_frame_unit(
            event: Any, did: str = dataset_id, size: pn.widgets.IntInput = frame_size
        ) -> None:
            if event.type == "changed" and event.name == "value":
                self._save_dataset_sync(
                    did,
                    frame={"size": int(size.value or 1), "unit": str(event.new or "hour")},
                )

        window_days.param.watch(on_window_days, "value", onlychanged=True)
        end_mode.param.watch(on_end_mode, "value", onlychanged=True)
        end_date.param.watch(on_end_date, "value", onlychanged=True)
        refresh_hours.param.watch(on_refresh, "value", onlychanged=True)
        agg_method.param.watch(on_agg, "value", onlychanged=True)
        frame_size.param.watch(on_frame_size, "value", onlychanged=True)
        frame_unit.param.watch(on_frame_unit, "value", onlychanged=True)

        return pn.Column(
            pn.pane.HTML(
                "<h3 style='margin:0 0 0.25rem 0;'>Sync Settings</h3>",
                sizing_mode="stretch_width",
            ),
            pn.pane.HTML(
                "<p class='td-muted' style='margin:0 0 0.5rem 0;color:#5b6472;'>"
                "Applied universally to all selected sources in this dataset. Refresh is in "
                "1-hour increments; end date is used only for a fixed date window.</p>",
                sizing_mode="stretch_width",
            ),
            pn.Row(
                pn.Column(
                    pn.pane.HTML(ui.field_label("Window length (days)", required=True, help_text="Data coverage window."), margin=0),
                    window_days,
                    margin=0,
                ),
                pn.Column(
                    pn.pane.HTML(ui.field_label("Window end", required=True, help_text="Sliding or fixed."), margin=0),
                    end_mode,
                    margin=0,
                ),
                pn.Column(
                    pn.pane.HTML(ui.field_label("End date", required=False, help_text="Required for Fixed date."), margin=0),
                    end_date,
                    margin=0,
                ),
                pn.Column(
                    pn.pane.HTML(ui.field_label("Refresh (hours)", required=True, help_text="1-hour increments."), margin=0),
                    refresh_hours,
                    margin=0,
                ),
                pn.Column(
                    pn.pane.HTML(ui.field_label("Aggregation method", required=True), margin=0),
                    agg_method,
                    margin=0,
                ),
                sizing_mode="stretch_width",
                styles={"align-items": "end"},
                margin=0,
            ),
            pn.Row(
                pn.Column(
                    pn.pane.HTML(ui.field_label("Frame size", required=True), margin=0),
                    frame_size,
                    margin=0,
                ),
                pn.Column(
                    pn.pane.HTML(ui.field_label("Frame unit", required=True), margin=0),
                    frame_unit,
                    margin=0,
                ),
                sizing_mode="stretch_width",
                styles={"align-items": "end"},
                margin=(4, 0, 0, 0),
            ),
            message,
            sizing_mode="stretch_width",
            margin=(0, 0, 14, 0),
        )


    def _render_dataset_detail_page(self, dataset: dict[str, Any]) -> pn.Column:
        dataset_id = str(dataset.get("id"))
        name = str(dataset.get("name", "Untitled dataset"))
        operations = (
            dataset.get("operations", []) if isinstance(dataset.get("operations"), list) else []
        )

        name_input = pn.widgets.TextInput(
            name="Dataset name",
            value=name,
            sizing_mode="stretch_width",
            margin=(0, 0, 8, 0),
        )

        def on_name(event: Any, did: str = dataset_id) -> None:
            if event.type == "changed" and event.name == "value":
                self._rename_dataset(did, str(event.new or ""))

        name_input.param.watch(on_name, "value", onlychanged=True)

        add_type = pn.widgets.Select(
            name="Add operation",
            options={
                "Column filter": "column_filter",
                "Date range": "date_range",
                "Value range": "value_range",
            },
            value="column_filter",
            width=220,
            margin=0,
        )
        add_button = pn.widgets.Button(name="Add", button_type="primary", width=90, margin=0)
        add_button.on_click(
            lambda event, did=dataset_id, sel=add_type: self._add_dataset_operation(
                did, str(sel.value)
            )
        )

        op_rows: list[Any] = []
        for index, op in enumerate(operations):
            if isinstance(op, dict):
                op_rows.append(
                    self._render_operation_row(dataset_id, op, index=index, total=len(operations))
                )
        if not op_rows:
            op_rows.append(
                pn.pane.HTML(
                    "<div style='padding:0.75rem;border:1px dashed #b8c0cc;border-radius:0.4rem;color:#5b6472;'>"
                    "No filters yet. Add a column filter or range to narrow canonical data for this dataset.</div>",
                    sizing_mode="stretch_width",
                    margin=0,
                )
            )

        filters_section = pn.Column(
            pn.pane.HTML("<h3 style='margin:0 0 0.25rem 0;'>Filters</h3>", sizing_mode="stretch_width"),
            pn.pane.HTML(
                f"<p class='td-muted' style='margin:0 0 0.75rem 0;color:#5b6472;'>"
                f"{len(operations)} filter operation{'s' if len(operations) != 1 else ''}. "
                "Applied downstream to canonical DB/cache data after materialization. "
                "Operations are ANDed in order and save immediately.</p>",
                sizing_mode="stretch_width",
            ),
            pn.Row(
                add_type,
                add_button,
                sizing_mode="stretch_width",
                styles={"align-items": "end"},
                margin=(0, 0, 12, 0),
            ),
            pn.Column(*op_rows, sizing_mode="stretch_width", margin=0),
            sizing_mode="stretch_width",
            margin=0,
        )

        return pn.Column(
            pn.Row(
                pn.widgets.Button(
                    name="Back to datasets",
                    button_type="default",
                    width=150,
                    margin=0,
                    on_click=self._back_to_datasets,
                ),
                margin=(0, 0, 12, 0),
            ),
            pn.pane.HTML(
                "<h2 style='margin:0 0 0.5rem 0;'>Dataset</h2>", sizing_mode="stretch_width"
            ),
            name_input,
            self._render_dataset_sources_section(dataset),
            self._render_dataset_sync_section(dataset),
            filters_section,
            css_classes=["td-canvas"],
            sizing_mode="stretch_both",
            styles={
                "padding": "1rem 1.25rem",
                "background": "#fff",
                "min-height": "0",
                "overflow-y": "auto",
            },
        )


    def _render_dataset_list_header(self) -> pn.Row:
        return pn.Row(
            pn.pane.HTML("<strong>Name</strong>", width=320, margin=0),
            pn.pane.HTML("<strong>Operations</strong>", width=120, margin=0),
            pn.pane.HTML("<strong>References</strong>", width=120, margin=0),
            pn.pane.HTML("<strong>Delete</strong>", width=100, margin=0),
            pn.pane.HTML("<strong>Download</strong>", width=120, margin=0),
            sizing_mode="stretch_width",
            styles={
                "padding": "0.5rem 0.25rem",
                "border-bottom": "1px solid #d8dde6",
                "align-items": "center",
                "gap": "0.75rem",
            },
            margin=0,
        )


    def _render_dataset_row(self, dataset: dict[str, Any]) -> pn.Row:
        dataset_id = str(dataset.get("id"))
        name = str(dataset.get("name", "Untitled dataset"))
        ops = datasets.count_operations(dataset)
        refs = datasets.count_references(self._state, dataset_id)

        name_button = pn.widgets.Button(
            label=name,
            button_type=ui.BUTTON_QUIET,
            align="start",
            width=300,
            margin=0,
        )
        name_button.on_click(lambda event, did=dataset_id: self._open_dataset(did))

        delete_control: Any
        if self._dataset_delete_confirm_id == dataset_id:
            confirm = pn.widgets.Button(label="Confirm", button_type="danger", width=72, margin=0)
            cancel = pn.widgets.Button(label="Cancel", button_type="default", width=72, margin=0)
            confirm.on_click(lambda event, did=dataset_id: self._confirm_delete_dataset(did))
            cancel.on_click(lambda event: self._cancel_delete_dataset())
            delete_control = pn.Row(confirm, cancel, margin=0, sizing_mode="fixed")
        else:
            delete_button = pn.widgets.Button(
                label="Delete", button_type=ui.BUTTON_DANGER, width=72, margin=0
            )
            delete_button.on_click(lambda event, did=dataset_id: self._request_delete_dataset(did))
            delete_control = delete_button

        eligible, row_count, reason = self._dataset_export_status(dataset)
        ops_summary = self._dataset_export_filter_summary(dataset)
        export_status = pn.pane.HTML(
            ui.muted_text(
                (reason if not eligible else f"Export ready: {row_count:,} matching rows. {ops_summary}")
                + (" Export cap: 10,000 rows." if eligible or '10,000' in reason else "")
            ),
            width=360,
            margin=0,
        )
        def _export(did: str = dataset_id):
            if did in self._dataset_export_pending:
                raise ValueError("Export already in progress.")
            self._dataset_export_pending.add(did)
            widgets = self._dataset_export_widgets.get(did, {})
            btn = widgets.get("button")
            status = widgets.get("status")
            try:
                if btn is not None:
                    btn.disabled = True
                    btn.label = "Preparing..."
                if status is not None:
                    status.object = ui.muted_text("Preparing export... checking row count and filters.")
                buf = self._dataset_csv(did)
                if status is not None:
                    ds = datasets.find_dataset(self._state, did)
                    _, row_count, reason = self._dataset_export_status(ds)
                    summary = self._dataset_export_filter_summary(ds) if isinstance(ds, dict) else ""
                    status.object = ui.muted_text(f"Export ready: {row_count:,} matching rows. {summary} Export cap: 10,000 rows.") if row_count is not None else ui.muted_text(reason)
                return buf
            except Exception as exc:
                if status is not None:
                    status.object = ui.banner(
                        f"Export failed: {safe_error_text(exc, service='read API')}",
                        kind="error",
                    )
                raise
            finally:
                self._dataset_export_pending.discard(did)
                if btn is not None:
                    # Recompute eligibility after export attempt.
                    ds = datasets.find_dataset(self._state, did)
                    eligible2, row_count2, reason2 = self._dataset_export_status(ds)
                    btn.disabled = not eligible2
                    btn.label = "Download"
                    btn.description = reason2 if not eligible2 else (f"Export {row_count2:,} matching rows as CSV. {self._dataset_export_filter_summary(ds) if isinstance(ds, dict) else ''}")

        download = pn.widgets.FileDownload(
            label="Download",
            button_type=ui.BUTTON_SECONDARY,
            width=100,
            margin=0,
            filename=self._dataset_csv_filename(dataset),
            callback=_export,
            disabled=not eligible,
        )
        if not eligible:
            download.description = reason
        elif row_count is not None:
            download.description = f"Export {row_count:,} matching rows as CSV. {ops_summary}"
        self._dataset_export_widgets[dataset_id] = {"button": download, "status": export_status}
        export_controls: list[Any] = [download]
        if not eligible and reason.startswith("Export unavailable:"):
            export_controls.append(
                retry_button("Retry check", lambda did=dataset_id: self._retry_export_check(did))
            )
        export_controls.append(export_status)

        return pn.Row(
            name_button,
            pn.pane.HTML(f"<div>{ops}</div>", width=120, margin=0),
            pn.pane.HTML(f"<div>{refs}</div>", width=120, margin=0),
            pn.Row(delete_control, width=100, margin=0),
            pn.Column(*export_controls, width=380, margin=0),
            sizing_mode="stretch_width",
            styles=ui.table_row_styles(),
            margin=0,
        )


    def _retry_export_check(self, dataset_id: str) -> None:
        """Re-probe one dataset's export eligibility without re-rendering the page."""

        if dataset_id in self._dataset_export_pending:
            return
        if not self._require_active_session(action="check dataset export"):
            return
        widgets = self._dataset_export_widgets.get(dataset_id, {})
        btn = widgets.get("button")
        status = widgets.get("status")
        if btn is not None:
            btn.disabled = True
            btn.label = "Checking..."
        if status is not None:
            status.object = ui.muted_text("Checking export eligibility...")
        try:
            ds = datasets.find_dataset(self._state, dataset_id)
            eligible, row_count, reason = self._dataset_export_status(ds)
            summary = self._dataset_export_filter_summary(ds) if isinstance(ds, dict) else ""
            if status is not None:
                status.object = ui.muted_text(
                    (reason if not eligible else f"Export ready: {row_count:,} matching rows. {summary}")
                    + (" Export cap: 10,000 rows." if eligible or "10,000" in reason else "")
                )
            if btn is not None:
                btn.disabled = not eligible
                btn.label = "Download"
                btn.description = (
                    reason if not eligible else f"Export {row_count:,} matching rows as CSV. {summary}"
                )
        except Exception as exc:
            if status is not None:
                status.object = ui.banner(
                    f"Export check failed: {safe_error_text(exc, service='read API')}",
                    kind="error",
                )
            if btn is not None:
                btn.disabled = True
                btn.label = "Download"


    def _render_operation_row(
        self, dataset_id: str, operation: dict[str, Any], *, index: int, total: int
    ) -> pn.Column:
        op_id = str(operation.get("id"))
        op_type = str(operation.get("type"))
        title = {
            "column_filter": "Column filter",
            "date_range": "Date range",
            "value_range": "Value range",
        }.get(op_type, op_type or "Operation")

        up = pn.widgets.Button(
            name="Up", button_type="default", width=55, margin=0, disabled=index == 0
        )
        down = pn.widgets.Button(
            name="Down", button_type="default", width=65, margin=0, disabled=index >= total - 1
        )
        delete = pn.widgets.Button(name="Delete", button_type="danger", width=75, margin=0)
        up.on_click(
            lambda event, did=dataset_id, oid=op_id, i=index: self._move_dataset_operation(
                did, oid, i - 1
            )
        )
        down.on_click(
            lambda event, did=dataset_id, oid=op_id, i=index: self._move_dataset_operation(
                did, oid, i + 1
            )
        )
        delete.on_click(
            lambda event, did=dataset_id, oid=op_id: self._delete_dataset_operation(did, oid)
        )

        if op_type == "column_filter":
            body = self._render_column_filter_editor(dataset_id, operation)
        elif op_type == "date_range":
            body = self._render_date_range_editor(dataset_id, operation)
        elif op_type == "value_range":
            body = self._render_value_range_editor(dataset_id, operation)
        else:
            body = pn.pane.HTML(
                f"<div>Unknown operation type: {html.escape(str(op_type))}</div>", margin=0
            )

        return pn.Column(
            pn.Row(
                pn.pane.HTML(
                    f"<strong>{index + 1}. {html.escape(title)}</strong>",
                    sizing_mode="stretch_width",
                    margin=0,
                ),
                up,
                down,
                delete,
                sizing_mode="stretch_width",
                styles={"align-items": "center", "gap": "0.5rem"},
                margin=(0, 0, 8, 0),
            ),
            body,
            sizing_mode="stretch_width",
            styles={
                "padding": "0.75rem",
                "border": "1px solid #d8dde6",
                "border-radius": "0.4rem",
                "margin-bottom": "0.75rem",
                "background": "#fbfcfe",
            },
        )


    def _render_column_filter_editor(self, dataset_id: str, operation: dict[str, Any]) -> pn.Column:
        op_id = str(operation.get("id"))
        field = str(operation.get("field", DATASET_COLUMN_FILTER_FIELDS[0]))
        if field not in DATASET_COLUMN_FILTER_FIELDS:
            field = DATASET_COLUMN_FILTER_FIELDS[0]
        options = self._dataset_field_values(field)
        include = [
            v for v in operation.get("include", []) if isinstance(v, (str, int, float, bool))
        ]
        exclude = [
            v for v in operation.get("exclude", []) if isinstance(v, (str, int, float, bool))
        ]
        for value in include + exclude:
            if value not in options:
                options.append(value)
        # CrossSelector options must be non-empty for usability; keep stable order.
        option_values = options if options else include + [v for v in exclude if v not in include]
        selected = [v for v in include if v in option_values]

        field_select = pn.widgets.Select(
            name="Field",
            options=DATASET_COLUMN_FILTER_FIELDS,
            value=field,
            width=260,
            margin=(0, 0, 8, 0),
        )
        selector = pn.widgets.CrossSelector(
            name="Values (selected = include)",
            value=selected,
            options=option_values,
            definition_order=False,
            height=260,
            sizing_mode="stretch_width",
            margin=0,
        )

        def on_field(event: Any) -> None:
            if event.type != "changed" or event.name != "value":
                return
            new_field = str(event.new)
            values = self._dataset_field_values(new_field)
            # New field starts with all values included.
            self._update_dataset_operation(
                dataset_id, op_id, field=new_field, include=list(values), exclude=[]
            )

        def on_values(event: Any) -> None:
            if event.type != "changed" or event.name != "value":
                return
            selected_values = list(event.new or [])
            selected_set = set(selected_values)
            all_values = list(selector.options)
            excluded = [v for v in all_values if v not in selected_set]
            self._update_dataset_operation(
                dataset_id, op_id, include=selected_values, exclude=excluded
            )

        field_select.param.watch(on_field, "value", onlychanged=True)
        selector.param.watch(on_values, "value", onlychanged=True)
        return pn.Column(field_select, selector, sizing_mode="stretch_width")


    def _render_date_range_editor(self, dataset_id: str, operation: dict[str, Any]) -> pn.Column:
        op_id = str(operation.get("id"))
        start = self._coerce_datetime(operation.get("start")) or datetime.now() - timedelta(days=7)
        end = self._coerce_datetime(operation.get("end")) or datetime.now()
        if end < start:
            start, end = end, start

        # Slider needs bounds; widen around current selection.
        span = end - start
        pad = span / 4 if span.total_seconds() > 0 else timedelta(days=1)
        bound_start = start - pad
        bound_end = end + pad

        field_display = pn.widgets.StaticText(name="Field", value="ts", margin=(0, 0, 8, 0))
        slider = pn.widgets.DateRangeSlider(
            name="Date range (ts)",
            start=bound_start,
            end=bound_end,
            value=(start, end),
            sizing_mode="stretch_width",
            margin=0,
        )

        def on_range(event: Any) -> None:
            if event.type != "changed" or event.name != "value":
                return
            value = event.new
            if not isinstance(value, (tuple, list)) or len(value) != 2:
                return
            new_start, new_end = value
            if new_start is None or new_end is None:
                return
            self._update_dataset_operation(
                dataset_id,
                op_id,
                field="ts",
                start=self._datetime_to_iso(new_start),
                end=self._datetime_to_iso(new_end),
            )

        # value_throttled avoids saving on every drag tick; fallback to value.
        watched = "value_throttled" if "value_throttled" in slider.param else "value"
        slider.param.watch(on_range, watched, onlychanged=True)
        return pn.Column(field_display, slider, sizing_mode="stretch_width")


    def _render_value_range_editor(self, dataset_id: str, operation: dict[str, Any]) -> pn.Column:
        op_id = str(operation.get("id"))
        field = str(operation.get("field", "value"))
        if field not in DATASET_VALUE_FIELDS:
            field = "value"
        try:
            min_value = float(operation.get("min", 0.0))
        except (TypeError, ValueError):
            min_value = 0.0
        try:
            max_value = float(operation.get("max", 0.0))
        except (TypeError, ValueError):
            max_value = 0.0
        if max_value < min_value:
            min_value, max_value = max_value, min_value

        field_select = pn.widgets.Select(
            name="Field", options=DATASET_VALUE_FIELDS, value=field, width=260, margin=(0, 0, 8, 0)
        )
        # RangeSlider is used as the value-range control; bounds are widened around current values.
        span = abs(max_value - min_value)
        pad = span * 0.25 if span > 0 else max(abs(max_value), 1.0)
        start_bound = min_value - pad
        end_bound = max_value + pad
        step = pad / 100 if pad > 0 else 0.01
        slider = pn.widgets.RangeSlider(
            name="Value range",
            start=start_bound,
            end=end_bound,
            value=(min_value, max_value),
            step=step,
            sizing_mode="stretch_width",
            margin=0,
        )
        min_input = pn.widgets.FloatInput(name="Min", value=min_value, width=160, margin=0)
        max_input = pn.widgets.FloatInput(name="Max", value=max_value, width=160, margin=0)

        def on_field(event: Any) -> None:
            if event.type == "changed" and event.name == "value":
                self._update_dataset_operation(dataset_id, op_id, field=str(event.new))

        def on_slider(event: Any) -> None:
            if event.type != "changed" or event.name != "value":
                return
            value = event.new
            if not isinstance(value, (tuple, list)) or len(value) != 2:
                return
            lo, hi = float(value[0]), float(value[1])
            self._update_dataset_operation(dataset_id, op_id, min=lo, max=hi)

        def on_min(event: Any) -> None:
            if event.type == "changed" and event.name == "value" and event.new is not None:
                self._update_dataset_operation(dataset_id, op_id, min=float(event.new))

        def on_max(event: Any) -> None:
            if event.type == "changed" and event.name == "value" and event.new is not None:
                self._update_dataset_operation(dataset_id, op_id, max=float(event.new))

        field_select.param.watch(on_field, "value", onlychanged=True)
        slider.param.watch(on_slider, "value", onlychanged=True)
        min_input.param.watch(on_min, "value", onlychanged=True)
        max_input.param.watch(on_max, "value", onlychanged=True)
        return pn.Column(
            field_select,
            slider,
            pn.Row(min_input, max_input, sizing_mode="stretch_width"),
            sizing_mode="stretch_width",
        )


    def _dataset_field_values(self, field: str) -> list[Any]:
        """Return unique values for a reading field (bounded probe)."""
        values: list[Any] = []
        seen: set[str] = set()

        def add(value: Any) -> None:
            if value is None:
                return
            key = repr(value)
            if key in seen:
                return
            seen.add(key)
            values.append(value)

        # Probe a bounded sample of readings from the read API.
        readings = getattr(self.client, "readings", None)
        if callable(readings):
            end = datetime.now()
            start = end - timedelta(days=30)
            try:
                offset = 0
                limit = 1000
                while offset < DATASET_PROBE_ROWS:
                    payload = readings(
                        self.settings.read_api_token,
                        start=start.isoformat(),
                        end=end.isoformat(),
                        limit=min(limit, DATASET_PROBE_ROWS - offset),
                        offset=offset,
                        tz="local",
                    )
                    rows = payload.get("data", []) if isinstance(payload, dict) else []
                    if not isinstance(rows, list) or not rows:
                        break
                    for row in rows:
                        if isinstance(row, dict) and field in row:
                            add(row.get(field))
                    offset += len(rows)
                    if len(rows) < limit:
                        break
            except (ReadApiError, TypeError, ValueError):
                pass

        # Fallback: keep any values already referenced by existing operations.
        if not values:
            for ds in self._state.get("datasets", []):
                if not isinstance(ds, dict):
                    continue
                for op in ds.get("operations", []):
                    if not isinstance(op, dict) or op.get("field") != field:
                        continue
                    for v in list(op.get("include", [])) + list(op.get("exclude", [])):
                        add(v)

        # Keep values JSON-friendly/stable for selectors.
        normalized: list[Any] = []
        for value in values:
            if isinstance(value, (str, int, float, bool)):
                normalized.append(value)
            else:
                normalized.append(str(value))
        return normalized


    @staticmethod
    def _coerce_datetime(value: Any) -> datetime | None:
        if isinstance(value, datetime):
            return value
        if isinstance(value, str) and value.strip():
            try:
                return datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError:
                return None
        return None


    @staticmethod
    def _datetime_to_iso(value: Any) -> str:
        if isinstance(value, datetime):
            return value.isoformat()
        return str(value)


    def _rename_dataset(self, dataset_id: str, name: str) -> None:
        if not self._require_active_session(action="rename dataset"):
            return
        label = self.session.label

        def operation(data: dict[str, Any]) -> None:
            datasets.rename_dataset(data, dataset_id, name)
            scenes.set_ui(data, label, selected_dataset_id=dataset_id, page=PAGE_DATASETS)

        try:
            self._state, _ = self.store.mutate(operation)
        except (datasets.DatasetError, scenes.SceneError, StateError) as exc:
            self._recover(str(exc), exc=exc)
            return
        self._sync_dataset_demands(dataset_id)
        self.refresh()
        self._show_notice(f"Dataset renamed to {name}.", "info")


    def _add_dataset_operation(self, dataset_id: str, op_type: str) -> None:
        if not self._require_active_session(action="add dataset operation"):
            return
        label = self.session.label

        # Compute defaults outside the state lock (may probe read API).
        if op_type == "column_filter":
            field = DATASET_COLUMN_FILTER_FIELDS[0]
            values = self._dataset_field_values(field)
            new_op = datasets.make_column_filter(field, include=list(values), exclude=[])
        elif op_type == "date_range":
            now = datetime.now()
            start = now.replace(hour=0, minute=0, second=0, microsecond=0)
            new_op = datasets.make_date_range("ts", start=start.isoformat(), end=now.isoformat())
        elif op_type == "value_range":
            new_op = datasets.make_value_range("value", minimum=0.0, maximum=1.0)
        else:
            self._notify(f"Unsupported operation type: {op_type}", error=True)
            self.refresh()
            return

        def operation(data: dict[str, Any]) -> dict[str, Any]:
            created = datasets.add_operation(data, dataset_id, dict(new_op))
            scenes.set_ui(data, label, selected_dataset_id=dataset_id, page=PAGE_DATASETS)
            return created

        try:
            self._state, _ = self.store.mutate(operation)
        except (datasets.DatasetError, scenes.SceneError, StateError) as exc:
            self._recover(str(exc), exc=exc)
            return
        self._clear_notice()
        self.refresh()


    def _update_dataset_operation(self, dataset_id: str, operation_id: str, **changes: Any) -> None:
        if not self._require_active_session(action="update dataset operation"):
            return
        label = self.session.label

        def operation(data: dict[str, Any]) -> None:
            datasets.update_operation(data, dataset_id, operation_id, **changes)
            scenes.set_ui(data, label, selected_dataset_id=dataset_id, page=PAGE_DATASETS)

        try:
            self._state, _ = self.store.mutate(operation)
        except (datasets.DatasetError, scenes.SceneError, StateError) as exc:
            self._recover(str(exc), exc=exc)
            return
        self._clear_notice()
        # No full refresh needed for every keystroke, but keeps UI consistent/easy.
        self.refresh()


    def _delete_dataset_operation(self, dataset_id: str, operation_id: str) -> None:
        if not self._require_active_session(action="delete dataset operation"):
            return
        label = self.session.label

        def operation(data: dict[str, Any]) -> None:
            datasets.delete_operation(data, dataset_id, operation_id)
            scenes.set_ui(data, label, selected_dataset_id=dataset_id, page=PAGE_DATASETS)

        try:
            self._state, _ = self.store.mutate(operation)
        except (datasets.DatasetError, scenes.SceneError, StateError) as exc:
            self._recover(str(exc), exc=exc)
            return
        self._clear_notice()
        self.refresh()


    def _move_dataset_operation(self, dataset_id: str, operation_id: str, new_index: int) -> None:
        if not self._require_active_session(action="move dataset operation"):
            return
        label = self.session.label

        def operation(data: dict[str, Any]) -> None:
            ds = datasets.get_dataset(data, dataset_id)
            ops = ds.get("operations", [])
            if not isinstance(ops, list) or new_index < 0 or new_index >= len(ops):
                return
            datasets.reorder_operation(data, dataset_id, operation_id, new_index)
            scenes.set_ui(data, label, selected_dataset_id=dataset_id, page=PAGE_DATASETS)

        try:
            self._state, _ = self.store.mutate(operation)
        except (datasets.DatasetError, scenes.SceneError, StateError) as exc:
            self._recover(str(exc), exc=exc)
            return
        self._clear_notice()
        self.refresh()


    def _dataset_csv_filename(self, dataset: dict[str, Any] | None) -> str:
        name = str(dataset.get("name", "dataset")) if isinstance(dataset, dict) else "dataset"
        safe = (
            "".join(ch if ch.isalnum() or ch in ("-", "_") else "-" for ch in name).strip("-")
            or "dataset"
        )
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        return f"dataset-{safe}-{stamp}.csv"


    def _dataset_has_bounded_window(self, dataset: dict[str, Any]) -> bool:
        ops = dataset.get("operations", []) if isinstance(dataset.get("operations"), list) else []
        return any(
            isinstance(op, dict) and op.get("type") == "date_range" and op.get("field") == "ts"
            for op in ops
        )


    def _dataset_export_filter_summary(self, dataset: dict[str, Any]) -> str:
        ops = dataset.get("operations", []) if isinstance(dataset.get("operations"), list) else []
        parts: list[str] = []
        for op in ops:
            if not isinstance(op, dict):
                continue
            kind = str(op.get("type") or "")
            if kind == "date_range":
                field = str(op.get("field") or "?")
                parts.append(f"{field} {op.get('start')} to {op.get('end')}")
            elif kind == "column_filter":
                field = str(op.get("field") or "?")
                inc = op.get("include") if isinstance(op.get("include"), list) else []
                exc = op.get("exclude") if isinstance(op.get("exclude"), list) else []
                if inc:
                    parts.append(f"{field} in {len(inc)}")
                if exc:
                    parts.append(f"{field} not in {len(exc)}")
            elif kind == "value_range":
                parts.append(f"{op.get('field', '?')} {op.get('min')}..{op.get('max')}")
        if not parts:
            return "No filters applied."
        # Keep summary compact and non-secret.
        return "Filters: " + "; ".join(parts[:4]) + ("; ..." if len(parts) > 4 else "")


    def _dataset_export_status(
        self, dataset: dict[str, Any] | None
    ) -> tuple[bool, int | None, str]:
        """Return (eligible, count_or_none, reason).

        Uses a capped probe (max 10,001 matching rows). Export requires a bounded
        ts date_range operation because /readings requires start/end.
        """
        if not isinstance(dataset, dict):
            return False, None, "Dataset not found."
        if not self._dataset_has_bounded_window(dataset):
            return False, None, "Add a Date range (ts) operation before export. Export limit: 10,000 rows."
        readings = getattr(self.client, "readings", None)
        if not callable(readings):
            return False, None, "Export unavailable: read API client does not support readings export."
        try:
            _rows, total = self._collect_dataset_rows(
                dataset, max_rows=DATASET_EXPORT_ROW_LIMIT + 1
            )
        except Exception as exc:
            return False, None, f"Export unavailable: {safe_error_text(exc, service='read API')}"
        if total > DATASET_EXPORT_ROW_LIMIT:
            return (
                False,
                total,
                f"Dataset too large to export (>{DATASET_EXPORT_ROW_LIMIT:,} rows). Narrow the Date range (ts) or filters.",
            )
        return True, total, ""


    def _collect_dataset_rows(
        self, dataset: dict[str, Any], *, max_rows: int | None = None
    ) -> tuple[list[dict[str, Any]], int]:
        """Fetch matching reading rows for dataset operations.

        Compiles supported operations to /readings filters where possible:
        - single column_filter on serial_number/channel_no/data_kind -> API params
        - single date_range on ts -> start/end params
        Remaining operations are applied client-side. Probe mode stops after max_rows.
        """
        operations = (
            dataset.get("operations", []) if isinstance(dataset.get("operations"), list) else []
        )
        params: dict[str, Any] = {"tz": "local"}
        client_ops: list[dict[str, Any]] = []

        serial_values: list[str] | None = None
        channel_values: list[int] | None = None
        data_kind_values: list[str] | None = None
        start_value: str | None = None
        end_value: str | None = None

        for op in operations:
            if not isinstance(op, dict):
                continue
            op_type = op.get("type")
            if op_type == "column_filter":
                field = str(op.get("field", ""))
                include = [
                    v for v in op.get("include", []) if isinstance(v, (str, int, float, bool))
                ]
                exclude = [
                    v for v in op.get("exclude", []) if isinstance(v, (str, int, float, bool))
                ]
                # Compile simple single-value include filters to API params for narrowing.
                if (
                    field == "serial_number"
                    and len(include) == 1
                    and not exclude
                    and isinstance(include[0], str)
                ):
                    serial_values = [include[0]]
                elif field == "channel_no" and len(include) == 1 and not exclude:
                    try:
                        channel_values = [int(include[0])]
                    except (TypeError, ValueError):
                        pass
                elif (
                    field == "data_kind"
                    and len(include) == 1
                    and not exclude
                    and isinstance(include[0], str)
                ):
                    data_kind_values = [include[0]]
                # Always apply client-side too for correctness.
                client_ops.append(op)
            elif op_type == "date_range":
                if str(op.get("field")) == "ts" and start_value is None and end_value is None:
                    start_value = str(op.get("start"))
                    end_value = str(op.get("end"))
                client_ops.append(op)
            elif op_type == "value_range":
                client_ops.append(op)
            else:
                client_ops.append(op)

        # /readings requires a bounded start/end window; fall back defensively.
        if start_value is None or end_value is None:
            end_dt = datetime.now()
            start_dt = end_dt - timedelta(days=30)
            start_value = start_value or start_dt.isoformat()
            end_value = end_value or end_dt.isoformat()

        params["start"] = start_value
        params["end"] = end_value
        if serial_values and len(serial_values) == 1:
            params["serial"] = serial_values[0]
        if channel_values and len(channel_values) == 1:
            params["channel"] = channel_values[0]
        if data_kind_values and len(data_kind_values) == 1:
            params["data_kind"] = data_kind_values[0]

        matched: list[dict[str, Any]] = []
        total = 0
        offset = 0
        limit = 1000
        readings = getattr(self.client, "readings", None)
        if not callable(readings):
            raise ReadApiError(501, "read client does not support readings export")

        while True:
            payload = readings(self.settings.read_api_token, offset=offset, limit=limit, **params)
            rows = payload.get("data", []) if isinstance(payload, dict) else []
            if not isinstance(rows, list) or not rows:
                break
            for row in rows:
                if not isinstance(row, dict):
                    continue
                if self._dataset_row_matches(row, client_ops):
                    total += 1
                    if max_rows is None or len(matched) < max_rows:
                        matched.append(row)
                    if max_rows is not None and total > max_rows:
                        return matched, total
            offset += len(rows)
            if len(rows) < limit:
                break
            # Safety bound for export path.
            if offset > 50000:
                break
        return matched, total


    @staticmethod
    def _dataset_row_matches(row: dict[str, Any], operations: list[dict[str, Any]]) -> bool:
        for op in operations:
            op_type = op.get("type")
            if op_type == "column_filter":
                field = str(op.get("field", ""))
                value = row.get(field)
                include = op.get("include", [])
                exclude = op.get("exclude", [])
                if isinstance(include, list) and include:
                    if value not in include:
                        return False
                if isinstance(exclude, list) and value in exclude:
                    return False
            elif op_type == "date_range":
                field = str(op.get("field", "ts"))
                raw = row.get(field)
                if raw is None:
                    return False
                try:
                    dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
                    start = datetime.fromisoformat(str(op.get("start")).replace("Z", "+00:00"))
                    end = datetime.fromisoformat(str(op.get("end")).replace("Z", "+00:00"))
                except Exception:
                    return False
                if dt.tzinfo is None and start.tzinfo is not None:
                    start = start.replace(tzinfo=None)
                    end = end.replace(tzinfo=None)
                if dt.tzinfo is not None and start.tzinfo is None:
                    dt = dt.replace(tzinfo=None)
                if dt < start or dt > end:
                    return False
            elif op_type == "value_range":
                field = str(op.get("field", "value"))
                value = row.get(field)
                min_raw = op.get("min")
                max_raw = op.get("max")
                if value is None or min_raw is None or max_raw is None:
                    return False
                try:
                    num = float(value)
                    min_v = float(min_raw)
                    max_v = float(max_raw)
                except (TypeError, ValueError):
                    return False
                if num < min_v or num > max_v:
                    return False
        return True


    def _dataset_csv(self, dataset_id: str) -> io.StringIO:
        dataset = datasets.find_dataset(self._state, dataset_id)
        if not isinstance(dataset, dict):
            raise ValueError("dataset not found")
        if not self._dataset_has_bounded_window(dataset):
            raise ValueError(
                "Add a Date range (ts) operation before export "
                "(read API requires a bounded time window)."
            )

        rows, total = self._collect_dataset_rows(dataset, max_rows=DATASET_EXPORT_ROW_LIMIT + 1)
        if total > DATASET_EXPORT_ROW_LIMIT:
            raise ValueError(
                f"Dataset too large to export ({total} rows; limit is {DATASET_EXPORT_ROW_LIMIT})."
            )

        columns: list[str] = [c for c in DATASET_READING_FIELDS if any(c in row for row in rows)]
        extra = sorted({k for row in rows for k in row.keys() if k not in columns})
        columns.extend(extra)
        if not columns:
            columns = list(DATASET_READING_FIELDS)

        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
        buf.seek(0)
        buf.name = self._dataset_csv_filename(dataset)
        return buf
