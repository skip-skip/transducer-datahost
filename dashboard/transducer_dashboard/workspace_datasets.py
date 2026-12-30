"""Datasets page, detail views, operations, and capped CSV export."""

from __future__ import annotations

import csv
import hashlib
import html
import io
import json
import threading
import time
from copy import deepcopy
from datetime import date, datetime, timedelta
from typing import Any, Callable

import panel as pn

from . import dataset_contract, datasets, scenes
from . import ui_tokens as ui
from .api_errors import safe_error_text
from .read_client import ReadApiError
from .workspace_common import (
    RESPONSIVE_CSS,
    retry_button,
    row_open_button,
    scrollable_table,
)
from .state import (
    AGGREGATION_WINDOWS,
    DATASET_AGGREGATIONS,
    PAGE_DATASETS,
    StateError,
    default_dataset_sync,
    normalize_dataset_sync,
)

DATASET_EXPORT_ROW_LIMIT = dataset_contract.DATASET_EXPORT_ROW_LIMIT


# Short-TTL cache for last-known preview results, keyed by dataset config hash.
DATASET_PREVIEW_CACHE_TTL = 30.0
# Bounded sample used for automatic status checks when entering Datasets.
DATASET_PROBE_ROWS = 2000
# Cap concurrent background probes per process so many sessions cannot flood the API.
DATASET_PROBE_MAX_CONCURRENCY = 4
_DATASET_PROBE_SEMAPHORE = threading.BoundedSemaphore(DATASET_PROBE_MAX_CONCURRENCY)


class _DatasetProbeCancelled(Exception):
    """Internal signal that a background preview's epoch went stale."""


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
            self._invalidate_dataset_preview_cache(dataset_id)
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
        # Label-list options keep Panel's value in self.values so
        # Select._process_param_change never rewrites value during model build.
        end_mode = pn.widgets.Select(
            name="",
            options=list(DATASET_END_MODE_OPTIONS),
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
            description="Create dataset",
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
                css_classes=["td-form-row"],
                stylesheets=[RESPONSIVE_CSS],
                sizing_mode="stretch_width",
                styles={"align-items": "end"},
                margin=0,
            ),
            pn.Row(
                pn.Column(pn.pane.HTML(ui.field_label("Refresh (hours)", required=True, help_text="1-hour increments."), margin=0), refresh_hours, margin=0),
                pn.Column(pn.pane.HTML(ui.field_label("Aggregation method", required=True), margin=0), aggregation, margin=0),
                pn.Column(pn.pane.HTML(ui.field_label("Frame size", required=True), margin=0), frame_size, margin=0),
                pn.Column(pn.pane.HTML(ui.field_label("Frame unit", required=True), margin=0), frame_unit, margin=0),
                css_classes=["td-form-row"],
                stylesheets=[RESPONSIVE_CSS],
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
                description="Create a new dataset",
                button_type=ui.BUTTON_PRIMARY,
                width=120,
                margin=0,
                on_click=self._on_add_dataset,
            ),
            sizing_mode="stretch_width",
            styles={"align-items": "flex-start", "justify-content": "space-between", "gap": ui.SPACE_MD},
            margin=(0, 0, 16, 0),
        )

        table_rows: list[Any] = [self._render_dataset_list_header()]
        dataset_items = datasets.list_datasets(self._state)
        if not dataset_items:
            table_rows.append(
                pn.pane.HTML(
                    ui.empty_state("No datasets yet. Add a dataset to get started."),
                    sizing_mode="stretch_width",
                    margin=0,
                )
            )
        else:
            for dataset in dataset_items:
                table_rows.append(self._render_dataset_row(dataset))

        sections = [
            header,
            pn.Column(
                self._render_dataset_create_section(),
                scrollable_table(*table_rows),
                sizing_mode="stretch_width",
                margin=0,
            ),
        ]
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


    def _dataset_sync_is_unchanged(
        self, dataset_id: str, changes: dict[str, Any]
    ) -> bool:
        """Return True if ``changes`` would leave normalized sync settings unchanged."""

        current = datasets.find_dataset(self._state or {}, dataset_id)
        if current is None:
            return False
        probe = {"datasets": [deepcopy(current)]}
        try:
            datasets.update_sync(probe, dataset_id, changes)
        except (datasets.DatasetError, StateError):
            # Invalid changes fall through to store.mutate for error reporting.
            return False
        before = normalize_dataset_sync(current.get("sync"))
        updated = probe["datasets"][0].get("sync")
        return updated == before


    def _save_dataset_sync(self, dataset_id: str, **changes: Any) -> None:
        if dataset_id in self._dataset_sync_pending:
            return
        if not self._require_active_session(action="save dataset sync settings"):
            return
        if self._dataset_sync_is_unchanged(dataset_id, changes):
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
            options=list(DATASET_END_MODE_OPTIONS),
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
        add_button = pn.widgets.Button(name="Add", description="Add selected filter operation", button_type="primary", width=90, margin=0)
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
                css_classes=["td-form-row"],
                stylesheets=[RESPONSIVE_CSS],
                sizing_mode="stretch_width",
                styles={"align-items": "end"},
                margin=(0, 0, 12, 0),
            ),
            scrollable_table(*op_rows),
            sizing_mode="stretch_width",
            margin=0,
        )

        return pn.Column(
            pn.Row(
                pn.widgets.Button(
                    name="Back to datasets",
                    description="Return to datasets list",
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
            css_classes=["td-table-head"],
            stylesheets=[RESPONSIVE_CSS],
            sizing_mode="stretch_width",
            styles=ui.table_header_styles(),
            margin=0,
        )


    def _render_dataset_row(self, dataset: dict[str, Any]) -> pn.Row:
        dataset_id = str(dataset.get("id"))
        name = str(dataset.get("name", "Untitled dataset"))
        ops = datasets.count_operations(dataset)
        refs = datasets.count_references(self._state, dataset_id)
        with getattr(self, "_dataset_probe_lock", threading.Lock()):
            inflight = str(dataset_id) in getattr(self, "_dataset_probe_pending", {})

        name_button = row_open_button(
            name,
            lambda event, did=dataset_id: self._open_dataset(did),
            width=300,
            description=f"Open dataset {name}",
        )

        delete_control: Any
        if self._dataset_delete_confirm_id == dataset_id:
            confirm = pn.widgets.Button(label="Confirm", description="Confirm dataset deletion", button_type="danger", width=72, margin=0)
            cancel = pn.widgets.Button(label="Cancel", description="Cancel dataset deletion", button_type="default", width=72, margin=0)
            confirm.on_click(lambda event, did=dataset_id: self._confirm_delete_dataset(did))
            cancel.on_click(lambda event: self._cancel_delete_dataset())
            delete_control = pn.Row(confirm, cancel, margin=0, sizing_mode="fixed")
        else:
            delete_button = pn.widgets.Button(
                label="Delete",
                description=f"Delete dataset {name}",
                button_type=ui.BUTTON_DANGER,
                width=72,
                margin=0,
            )
            delete_button.on_click(lambda event, did=dataset_id: self._request_delete_dataset(did))
            delete_control = delete_button

        preview = self._dataset_preview_for_render(dataset, dataset_id=dataset_id)
        if inflight:
            preview = {
                **preview,
                "eligible": False,
                "reason": "Checking export eligibility...",
                "text": "Checking...",
                "checking": True,
            }
        eligible = preview["eligible"]
        row_count = preview["count"]
        reason = preview["reason"]
        ops_summary = preview["summary"]
        export_status = pn.pane.HTML(ui.muted_text(preview["text"]), width=360, margin=0)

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
                # One bounded, capped collection performs the export guardrail
                # check and produces rows; no extra preview/probe scan is run.
                buf = self._dataset_csv(did)
                if status is not None:
                    ds = datasets.find_dataset(self._state, did)
                    last = widgets.get("result") or self._dataset_preview_for_render(ds, dataset_id=did)
                    status.object = ui.muted_text(last["text"])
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
                    ds = datasets.find_dataset(self._state, did)
                    latest = widgets.get("result") or self._dataset_preview_for_render(ds, dataset_id=did)
                    btn.disabled = not latest["eligible"]
                    btn.label = "Download"
                    btn.description = (
                        latest["reason"]
                        if not latest["eligible"]
                        else f"Export {latest['count']:,} matching rows as CSV. {latest['summary']}"
                    )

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
        preview_button = pn.widgets.Button(
            label="Checking..." if inflight else "Preview count",
            disabled=inflight,
            button_type=ui.BUTTON_QUIET,
            width=110,
            margin=0,
            description="Re-check matching rows, window/filters, and client-side-only operations.",
        )
        if inflight:
            preview_button._td_pending = True
        preview_button.on_click(lambda event, did=dataset_id: self._preview_dataset(did))
        retry = retry_button(
            "Retry check", lambda did=dataset_id: self._retry_export_check(did)
        )
        retry.visible = bool(not eligible and reason.startswith("Export unavailable:"))
        self._dataset_export_widgets[dataset_id] = {
            "button": download,
            "status": export_status,
            "preview": preview_button,
            "retry": retry,
            "result": preview if preview.get("cached") else None,
            "prior_disabled": not eligible,
            "prior_description": download.description,
        }
        export_controls: list[Any] = [download, preview_button, retry, export_status]

        return pn.Row(
            name_button,
            pn.pane.HTML(f"<div>{ops}</div>", width=120, margin=0),
            pn.pane.HTML(f"<div>{refs}</div>", width=120, margin=0),
            pn.Row(delete_control, width=100, margin=0),
            pn.Column(*export_controls, width=380, margin=0),
            css_classes=["td-table-row"],
            stylesheets=[RESPONSIVE_CSS],
            sizing_mode="stretch_width",
            styles=ui.table_row_styles(),
            margin=0,
        )


    def _is_dataset_probe_stale(
        self,
        epoch: int,
        key: str | None = None,
        dataset_id: str | None = None,
    ) -> bool:
        """True when a background probe must stop paging and discard its result."""

        if getattr(self, "_session_invalidated", False) or getattr(
            self, "_dataset_session_destroyed", False
        ):
            return True
        if epoch != getattr(self, "_dataset_render_epoch", None):
            return True
        document = getattr(self, "_document", None)
        if document is not None:
            context = getattr(document, "session_context", None)
            if context is not None and getattr(context, "destroyed", False):
                return True
        if dataset_id is not None:
            with self._dataset_probe_lock:
                if self._dataset_probe_pending.get(str(dataset_id)) != (epoch, key):
                    return True
        return False


    @staticmethod
    def _set_dataset_probe_busy(widgets: dict[str, Any], *, mode: str) -> None:
        """Show immediate busy feedback before dispatching any read API work."""

        busy_text = (
            "Checking..."
            if mode == "auto"
            else "Previewing matching rows and applied filters..."
            if mode == "preview"
            else "Checking export eligibility..."
        )
        for name in ("button", "preview"):
            widget = widgets.get(name)
            if widget is None:
                continue
            widget._td_pending = True
            widget.disabled = True
            widget.label = "Checking..."
        status = widgets.get("status")
        if status is not None:
            status.object = ui.muted_text(busy_text)


    def _dataset_preview_error(self, exc: Exception) -> dict[str, Any]:
        """Structured ineligible preview preserving ticket 047 error messaging."""

        reason = f"Export unavailable: {safe_error_text(exc, service='read API')}"
        return {
            "eligible": False,
            "count": None,
            "capped": False,
            "reason": reason,
            "summary": "",
            "explanation": "",
            "compiled": None,
            "text": self._dataset_export_status_text(
                {
                    "eligible": False,
                    "count": None,
                    "capped": False,
                    "reason": reason,
                    "summary": "",
                    "explanation": "",
                }
            ),
        }

    @staticmethod
    def _clear_dataset_probe_busy(widgets: dict[str, Any]) -> None:
        for name, label in (("button", "Download"), ("preview", "Preview count")):
            widget = widgets.get(name)
            if widget is None:
                continue
            widget._td_pending = False
            widget.label = label
            prior_key = "prior_disabled" if name == "button" else "prior_preview_disabled"
            widget.disabled = bool(widgets.get(prior_key, name == "button"))


    def _start_dataset_probe(self, dataset_id: str, *, mode: str = "preview") -> None:
        """Start an on-demand/cached eligibility check off the event loop."""

        dataset_id = str(dataset_id)
        if mode != "auto" and dataset_id in self._dataset_export_pending:
            return
        if not self._require_active_session(
            action="check dataset export" if mode != "preview" else "preview dataset"
        ):
            return
        if self._selected_page != PAGE_DATASETS:
            return
        widgets = self._dataset_export_widgets.get(dataset_id)
        dataset = datasets.find_dataset(self._state, dataset_id)
        if not isinstance(dataset, dict) or not isinstance(widgets, dict):
            return
        if mode == "auto":
            cached = self._dataset_preview_cache_get(dataset_id, dataset)
            if cached is not None or not dataset_contract.compile_operations(dataset).has_bounded_window:
                return
        epoch = self._dataset_render_epoch
        key = self._dataset_config_key(dataset)
        with self._dataset_probe_lock:
            if self._dataset_probe_pending.get(dataset_id) == (epoch, key):
                return
            self._dataset_probe_pending[dataset_id] = (epoch, key)
        widgets["prior_disabled"] = bool(widgets["button"].disabled) if widgets.get("button") else True
        widgets["prior_preview_disabled"] = (
            bool(widgets["preview"].disabled) if widgets.get("preview") else False
        )
        widgets["prior_description"] = str(widgets["button"].description or "") if widgets.get("button") else ""
        # Busy UI is set synchronously, before any worker/thread is scheduled.
        self._set_dataset_probe_busy(widgets, mode=mode)
        snapshot = deepcopy(dataset)
        document = getattr(self, "_document", None)
        if document is not None and getattr(document, "session_context", None) is not None:
            self._launch_dataset_probe_thread(
                dataset_id, epoch, key, widgets, snapshot, mode
            )
        else:
            # Outside a live Panel session there is no event loop to unblock;
            # execute inline (same convention as pn.state.execute).
            self._execute_dataset_probe(
                dataset_id, epoch, key, widgets, snapshot, mode
            )


    def _launch_dataset_probe_thread(
        self,
        dataset_id: str,
        epoch: int,
        key: str,
        widgets: dict[str, Any],
        snapshot: dict[str, Any],
        mode: str,
    ) -> None:
        def worker() -> None:
            try:
                self._execute_dataset_probe(
                    dataset_id, epoch, key, widgets, snapshot, mode
                )
            finally:
                with self._dataset_probe_lock:
                    self._dataset_probe_threads.discard(threading.current_thread())

        thread = threading.Thread(
            target=worker, name="td-dataset-preview", daemon=True
        )
        with self._dataset_probe_lock:
            self._dataset_probe_threads.add(thread)
        thread.start()


    def _execute_dataset_probe(
        self,
        dataset_id: str,
        epoch: int,
        key: str,
        widgets: dict[str, Any],
        snapshot: dict[str, Any],
        mode: str,
    ) -> None:
        """Run one probe on a worker; marshal results back under the document lock."""

        if self._is_dataset_probe_stale(epoch, key, dataset_id):
            return
        try:
            if not _DATASET_PROBE_SEMAPHORE.acquire(timeout=5):
                result = self._dataset_preview_error(
                    RuntimeError("too many dataset checks in progress; retry shortly")
                )
            else:
                try:
                    result = self._dataset_preview(
                        snapshot,
                        max_scan_rows=DATASET_PROBE_ROWS if mode == "auto" else None,
                        is_stale=lambda: self._is_dataset_probe_stale(epoch, key, dataset_id),
                    )
                finally:
                    _DATASET_PROBE_SEMAPHORE.release()
        except _DatasetProbeCancelled:
            return
        except Exception as exc:
            result = self._dataset_preview_error(exc)
        if self._is_dataset_probe_stale(epoch, key, dataset_id):
            return
        self._schedule_document(
            lambda: self._apply_dataset_probe_result(
                dataset_id, epoch, key, widgets, mode, result
            )
        )


    def _apply_dataset_probe_result(
        self,
        dataset_id: str,
        epoch: int,
        key: str,
        widgets: dict[str, Any],
        mode: str,
        payload: dict[str, Any],
    ) -> None:
        """Apply a completed probe only if its epoch and target widgets are current."""

        if self._is_dataset_probe_stale(epoch, key, dataset_id):
            return
        if self._dataset_export_widgets.get(dataset_id) is not widgets:
            return
        if self._selected_page != PAGE_DATASETS:
            return
        with self._dataset_probe_lock:
            if self._dataset_probe_pending.get(dataset_id) == (epoch, key):
                self._dataset_probe_pending.pop(dataset_id, None)
        self._clear_dataset_probe_busy(widgets)
        result = deepcopy(payload)
        current_ds = datasets.find_dataset(self._state, dataset_id)
        if not str(result.get("reason", "")).startswith("Export unavailable:"):
            result = self._dataset_preview_cache_put(dataset_id, current_ds, result)
        widgets["result"] = result
        status = widgets.get("status")
        btn = widgets.get("button")
        retry = widgets.get("retry")
        if status is not None:
            unavailable = str(result.get("reason", "")).startswith("Export unavailable:")
            if unavailable and mode == "preview":
                text = "Preview failed: " + result["text"]
            elif mode == "preview":
                text = "Preview: " + result["text"]
            else:
                text = result["text"]
            status.object = (
                ui.banner(text, kind="error")
                if unavailable and mode != "preview"
                else ui.muted_text(text)
            )
        if btn is not None:
            btn.disabled = not result["eligible"]
            btn.description = (
                result["reason"]
                if not result["eligible"]
                else f"Export {result['count']:,} matching rows as CSV. {result['summary']}"
            )
        if retry is not None:
            retry.visible = bool(
                not result["eligible"]
                and str(result.get("reason", "")).startswith("Export unavailable:")
            )


    def _schedule_dataset_preview_checks(self) -> None:
        """Queue bounded background checks for unchecked datasets on live sessions."""

        if self._selected_page != PAGE_DATASETS:
            return
        document = getattr(self, "_document", None)
        if document is None or getattr(document, "session_context", None) is None:
            # Render paths issue zero readings calls outside a live server session.
            return
        for dataset in datasets.list_datasets(self._state):
            did = str(dataset.get("id"))
            if self._dataset_preview_cache_get(did, dataset) is not None:
                continue
            if not dataset_contract.compile_operations(dataset).has_bounded_window:
                continue
            self._start_dataset_probe(did, mode="auto")


    def _preview_dataset(self, dataset_id: str) -> None:
        """Start an explicit on-demand preview count check."""

        self._start_dataset_probe(dataset_id, mode="preview")


    def _retry_export_check(self, dataset_id: str) -> None:
        """Re-probe one dataset's export eligibility without re-rendering the page."""

        self._start_dataset_probe(dataset_id, mode="retry")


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
            name="Up", description="Move filter up", button_type="default", width=55, margin=0, disabled=index == 0
        )
        down = pn.widgets.Button(
            name="Down", description="Move filter down", button_type="default", width=65, margin=0, disabled=index >= total - 1
        )
        delete = pn.widgets.Button(
            name="Delete", description="Delete filter", button_type="danger", width=75, margin=0
        )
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
        """Return unique values for a reading field from local dataset state only.

        Detail-page renders and operation editors never issue ``/readings`` calls.
        """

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
        return dataset_contract.compile_operations(dataset).has_bounded_window


    def _dataset_export_filter_summary(self, dataset: dict[str, Any]) -> str:
        return dataset_contract.compile_operations(dataset).filter_summary()


    @staticmethod
    def _dataset_config_key(dataset: dict[str, Any] | None) -> str:
        """Stable cache key for one dataset's export-relevant configuration."""

        if not isinstance(dataset, dict):
            return "none"
        payload = {
            "operations": dataset.get("operations", []),
            # Name is included because it changes the exported filename.
            "name": str(dataset.get("name", "")),
        }
        raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()


    def _dataset_preview_cache_get(
        self, dataset_id: str, dataset: dict[str, Any] | None
    ) -> dict[str, Any] | None:
        """Return a fresh cached preview when config still matches."""

        cache = getattr(self, "_dataset_probe_cache", None)
        if not isinstance(cache, dict):
            return None
        entry = cache.get(str(dataset_id))
        if not isinstance(entry, tuple) or len(entry) != 2:
            return None
        expires_at, preview = entry
        if expires_at < time.monotonic():
            cache.pop(str(dataset_id), None)
            return None
        if not isinstance(preview, dict) or preview.get("config_key") != self._dataset_config_key(dataset):
            cache.pop(str(dataset_id), None)
            return None
        return deepcopy(preview)


    def _dataset_preview_cache_put(
        self, dataset_id: str, dataset: dict[str, Any] | None, preview: dict[str, Any]
    ) -> dict[str, Any]:
        cache = getattr(self, "_dataset_probe_cache", None)
        if not isinstance(cache, dict):
            return preview
        stored = deepcopy(preview)
        stored["config_key"] = self._dataset_config_key(dataset)
        stored["checked_at"] = time.monotonic()
        cache[str(dataset_id)] = (time.monotonic() + DATASET_PREVIEW_CACHE_TTL, stored)
        return deepcopy(stored)


    def _invalidate_dataset_preview_cache(self, dataset_id: str | None = None) -> None:
        cache = getattr(self, "_dataset_probe_cache", None)
        if not isinstance(cache, dict):
            return
        if dataset_id is None:
            cache.clear()
            return
        cache.pop(str(dataset_id), None)


    @staticmethod
    def _dataset_export_status_text(preview: dict[str, Any]) -> str:
        """Format the shared preview/count result for status panes and tooltips."""

        if not preview["eligible"]:
            base = preview["reason"]
            extra = " ".join(
                part for part in (preview["summary"], preview["explanation"]) if part
            )
            return f"{base} {extra}".strip() if extra else base
        count = preview["count"]
        cap_text = (
            f"Count capped at {DATASET_EXPORT_ROW_LIMIT:,} rows; narrow the range or filters."
            if preview["capped"]
            else f"Exact count (under the {DATASET_EXPORT_ROW_LIMIT:,}-row cap)."
        )
        parts = [
            f"Export ready: {count:,} matching rows.",
            cap_text,
            preview["summary"],
            " ".join(part for part in (preview["explanation"], "Export cap: 10,000 rows.") if part),
        ]
        return " ".join(part for part in parts if part)


    def _dataset_preview_placeholder(self, dataset: dict[str, Any] | None) -> dict[str, Any]:
        """Local-only preview used for initial render; never touches read API."""

        if not isinstance(dataset, dict):
            return {
                "eligible": False,
                "count": None,
                "capped": False,
                "reason": "Dataset not found.",
                "summary": "",
                "explanation": "",
                "compiled": None,
                "text": "Dataset not found.",
                "checking": False,
                "cached": False,
            }
        compiled = dataset_contract.compile_operations(dataset)
        summary = compiled.filter_summary()
        explanation = compiled.preview_explanation()
        if not compiled.has_bounded_window:
            reason = (
                "Add a Date range (ts) operation before export: the read API requires a bounded "
                "window, and the synchronous CSV export is capped at 10,000 rows."
            )
            return {
                "eligible": False,
                "count": None,
                "capped": False,
                "reason": reason,
                "summary": summary,
                "explanation": explanation,
                "compiled": compiled,
                "text": self._dataset_export_status_text(
                    {
                        "eligible": False,
                        "count": None,
                        "capped": False,
                        "reason": reason,
                        "summary": summary,
                        "explanation": explanation,
                    }
                ),
                "checking": False,
                "cached": False,
            }
        reason = "Not checked yet. Click Preview count to check matching rows and filters."
        return {
            "eligible": False,
            "count": None,
            "capped": False,
            "reason": reason,
            "summary": summary,
            "explanation": explanation,
            "compiled": compiled,
            "text": "Not checked yet. "
            + " ".join(part for part in (summary, explanation) if part),
            "checking": False,
            "cached": False,
        }


    def _dataset_preview_for_render(
        self, dataset: dict[str, Any] | None, *, dataset_id: str | None = None
    ) -> dict[str, Any]:
        """Preview used by render paths: cached result or local placeholder only."""

        if dataset_id and isinstance(dataset, dict):
            cached = self._dataset_preview_cache_get(dataset_id, dataset)
            if cached is not None:
                cached["checking"] = False
                cached["cached"] = True
                return cached
        return self._dataset_preview_placeholder(dataset)


    def _dataset_preview(
        self,
        dataset: dict[str, Any] | None,
        *,
        max_scan_rows: int | None = None,
        is_stale: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        """Shared preview/count probe used by the UI and export guardrails.

        Returns a structured result with compiled contract details, capped/uncapped
        status, filter/window summary, and client-side-only explanations. When
        ``max_scan_rows`` is set, the probe stops after that many scanned rows and
        reports an incomplete preview (never claiming a full 10,000-row check).
        ``is_stale`` is checked between pages so cancelled work stops promptly.
        """

        if not isinstance(dataset, dict):
            return {
                "eligible": False,
                "count": None,
                "capped": False,
                "reason": "Dataset not found.",
                "summary": "",
                "explanation": "",
                "compiled": None,
                "text": "Dataset not found.",
            }
        compiled = dataset_contract.compile_operations(dataset)
        summary = compiled.filter_summary()
        explanation = compiled.preview_explanation()
        base = {
            "compiled": compiled,
            "summary": summary,
            "explanation": explanation,
            "capped": False,
        }
        if not compiled.has_bounded_window:
            reason = (
                "Add a Date range (ts) operation before export: the read API requires a bounded "
                "window, and the synchronous CSV export is capped at 10,000 rows."
            )
            return {
                **base,
                "eligible": False,
                "count": None,
                "reason": reason,
                "text": self._dataset_export_status_text({**base, "eligible": False, "count": None, "reason": reason}),
            }
        readings = getattr(self.client, "readings", None)
        if not callable(readings):
            reason = "Export unavailable: read API client does not support readings export."
            return {
                **base,
                "eligible": False,
                "count": None,
                "reason": reason,
                "text": self._dataset_export_status_text({**base, "eligible": False, "count": None, "reason": reason}),
            }
        try:
            _rows, total, complete = self._collect_dataset_rows_ex(
                dataset,
                max_rows=DATASET_EXPORT_ROW_LIMIT + 1,
                max_scan_rows=max_scan_rows,
                is_stale=is_stale,
            )
        except _DatasetProbeCancelled:
            raise
        except Exception as exc:
            reason = f"Export unavailable: {safe_error_text(exc, service='read API')}"
            return {
                **base,
                "eligible": False,
                "count": None,
                "reason": reason,
                "text": self._dataset_export_status_text({**base, "eligible": False, "count": None, "reason": reason}),
            }
        if total > DATASET_EXPORT_ROW_LIMIT:
            reason = (
                f"Dataset too large to export (>{DATASET_EXPORT_ROW_LIMIT:,} rows; capped probe). "
                "Narrow the Date range (ts) or filters."
            )
            return {
                **base,
                "eligible": False,
                "count": total,
                "capped": True,
                "reason": reason,
                "text": self._dataset_export_status_text(
                    {**base, "eligible": False, "count": total, "capped": True, "reason": reason}
                ),
            }
        if not complete:
            reason = (
                f"Preview reached the {max_scan_rows:,}-row sample limit "
                f"({total:,} matching so far). Click Preview count to verify the "
                f"{DATASET_EXPORT_ROW_LIMIT:,}-row export cap."
            )
            return {
                **base,
                "eligible": False,
                "count": total,
                "reason": reason,
                "text": self._dataset_export_status_text(
                    {**base, "eligible": False, "count": total, "reason": reason}
                ),
            }
        result = {
            **base,
            "eligible": True,
            "count": total,
            "reason": "",
        }
        return {**result, "text": self._dataset_export_status_text(result)}


    def _dataset_export_status(
        self, dataset: dict[str, Any] | None
    ) -> tuple[bool, int | None, str]:
        """Return (eligible, count_or_none, reason) from the shared preview probe."""

        preview = self._dataset_preview(dataset)
        return preview["eligible"], preview["count"], preview["reason"]


    def _collect_dataset_rows(
        self,
        dataset: dict[str, Any],
        *,
        max_rows: int | None = None,
        max_scan_rows: int | None = None,
        is_stale: Callable[[], bool] | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        """Fetch matching reading rows using the shared compiled dataset contract.

        Preview/count probes and export both call this helper, so their pushdown
        params and client-side operation evaluation cannot drift.
        """

        rows, total, _complete = self._collect_dataset_rows_ex(
            dataset,
            max_rows=max_rows,
            max_scan_rows=max_scan_rows,
            is_stale=is_stale,
        )
        return rows, total


    def _collect_dataset_rows_ex(
        self,
        dataset: dict[str, Any],
        *,
        max_rows: int | None = None,
        max_scan_rows: int | None = None,
        is_stale: Callable[[], bool] | None = None,
    ) -> tuple[list[dict[str, Any]], int, bool]:
        """Collect rows with optional scan bound and cancellation checks.

        Returns ``(matched_rows, matching_total, complete)`` where ``complete``
        is False when a bounded scan/safety cap stopped paging early.
        """

        if is_stale is not None and is_stale():
            raise _DatasetProbeCancelled()
        compiled = dataset_contract.compile_operations(dataset)
        params = compiled.params
        client_ops = compiled.client_operations

        matched: list[dict[str, Any]] = []
        total = 0
        offset = 0
        scanned = 0
        limit = 1000
        complete = True
        readings = getattr(self.client, "readings", None)
        if not callable(readings):
            raise ReadApiError(501, "read client does not support readings export")

        while True:
            if is_stale is not None and is_stale():
                raise _DatasetProbeCancelled()
            page_limit = limit
            if max_scan_rows is not None:
                page_limit = min(page_limit, max_scan_rows - scanned)
                if page_limit <= 0:
                    complete = False
                    break
            payload = readings(
                self.settings.read_api_token, offset=offset, limit=page_limit, **params
            )
            if is_stale is not None and is_stale():
                raise _DatasetProbeCancelled()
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
                        return matched, total, True
            offset += len(rows)
            scanned += len(rows)
            if len(rows) < page_limit:
                break
            if max_scan_rows is not None and scanned >= max_scan_rows:
                complete = False
                break
            # Safety bound for export path.
            if offset > 50000:
                complete = False
                break
        return matched, total, complete


    @staticmethod
    def _dataset_row_matches(row: dict[str, Any], operations: list[dict[str, Any]]) -> bool:
        return dataset_contract.row_matches(row, operations)


    def _dataset_csv(self, dataset_id: str) -> io.StringIO:
        dataset = datasets.find_dataset(self._state, dataset_id)
        if not isinstance(dataset, dict):
            raise ValueError("dataset not found")
        # A single capped collection performs both the guardrail check and row
        # gathering; no separate preview scan is issued before export.
        if not dataset_contract.compile_operations(dataset).has_bounded_window:
            raise ValueError(
                "Add a Date range (ts) operation before export: the read API requires a bounded "
                "window, and the synchronous CSV export is capped at 10,000 rows."
            )
        rows, total = self._collect_dataset_rows(
            dataset, max_rows=DATASET_EXPORT_ROW_LIMIT + 1
        )
        if total > DATASET_EXPORT_ROW_LIMIT:
            raise ValueError(
                f"Dataset too large to export (>{DATASET_EXPORT_ROW_LIMIT:,} rows; capped probe). "
                "Narrow the Date range (ts) or filters."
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
