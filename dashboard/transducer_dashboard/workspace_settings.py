"""Settings drawer, figure/legend editing, publishing, and conflict handling."""

from __future__ import annotations

import html
from datetime import date, datetime
from typing import Any

import panel as pn

from . import chart_sources, chart_templates, scenes
from .notifications import CardChanged
from .state import (
    AGGREGATIONS,
    LEGEND_CHANNELS,
    StateError,
    normalize_chart_settings,
    validate_chart_settings,
    validate_figure_date_range,
    validate_mappings,
    validate_template_settings,
)
from .workspace_common import (
    FOCUS_CSS,
    MODAL_CSS,
    RESPONSIVE_CSS,
    AGGREGATION_OPTIONS,
    ASPECT_OPTIONS,
    DRAWER_CSS,
    LEGEND_CHANNEL_LABELS,
    RENDERER_OPTIONS,
    SCALE_OPTIONS,
    PublishConflict,
    bind_modal_escape,
    drawer_title,
    retry_button,
)


class WorkspaceSettingsMixin:
    """Workspace mixin: settings helpers and callbacks."""

    def _render_settings(self) -> pn.Card:
        self.settings_body = pn.Column(
            sizing_mode="stretch_width",
            css_classes=["td-card-body"],
        )
        self._fill_settings()
        card = pn.Card(
            self.settings_body,
            header=drawer_title(
                "Legend settings" if self._selected_legend_id is not None else "Figure settings"
            ),
            collapsed=self._settings_collapsed,
            header_background="#fff",
            header_color="#1d2433",
            css_classes=["td-rail-card"],
            stylesheets=[DRAWER_CSS],
            margin=(0, 0, 0, 0),
        )
        card.param.watch(self._on_settings_toggle, "collapsed")
        self.settings_card = card
        return card


    def _fill_settings(self) -> None:
        if self.settings_body is None:
            return
        self.settings_body.objects = self._settings_objects()


    def _retry_catalog(self) -> None:
        """Reload catalog templates without disturbing selections or drafts."""

        if not self._require_active_session(action="retry catalog load"):
            return
        self._load_catalog()
        self._fill_settings()
        if self._catalog_error is None:
            self._notify("Chart template catalog loaded.")


    def _catalog_warning(self) -> Any:
        if self._catalog_error is None:
            return None
        message = (
            "Chart template catalog unavailable"
            f" ({self._catalog_error}). Only the built-in time-series template "
            "is available; check the read-api logs and rebuild it with "
            "docker-compose.geofig.yml."
        )
        return pn.Column(
            pn.pane.HTML(
                f'<p class="td-status td-status-error">{html.escape(message)}</p>',
                sizing_mode="stretch_width",
            ),
            retry_button("Retry catalog", self._retry_catalog),
            margin=0,
            sizing_mode="stretch_width",
        )


    def _settings_objects(self) -> list[Any]:
        legend = self._selected_legend()
        if legend is not None:
            return self._legend_settings_objects(legend)
        stored = self._selected_figure()
        if stored is None:
            self.settings_title = None
            self.settings_x_label = None
            self.settings_y_label = None
            self.settings_chart_title = None
            self.settings_chart_grid = None
            self.settings_chart_aspect = None
            self.settings_chart_xscale = None
            self.settings_chart_yscale = None
            self.settings_chart_renderer = None
            self.settings_template_settings = {}
            self.settings_start_date = None
            self.settings_end_date = None
            self.settings_template = None
            self.settings_aggregation = None
            self.settings_mapping = {}
            self.settings_message = None
            self.settings_publish = None
            self.settings_delete = None
            self.settings_confirm_delete = None
            self.settings_cancel_delete = None
            self.settings_legend_title = None
            self.settings_legend_figure = None
            self.settings_legend_channels = {}
            self.settings_legend_delete = None
            self.settings_legend_confirm_delete = None
            self.settings_legend_cancel_delete = None
            self.settings_chart_source = None
            self.settings_source_filters = {}
            objects: list[Any] = []
            warning = self._catalog_warning()
            if warning is not None:
                objects.append(warning)
            objects.append(
                pn.pane.HTML('<p class="td-muted">Select a figure or legend to edit it.</p>')
            )
            return objects

        # A figure selection never shares the drawer with a legend selection.
        self.settings_legend_title = None
        self.settings_legend_figure = None
        self.settings_legend_channels = {}
        self.settings_legend_delete = None
        self.settings_legend_confirm_delete = None
        self.settings_legend_cancel_delete = None

        figure = self._effective_figure(stored)
        figure_id = stored["id"]
        mappings = figure["mappings"]
        chart_settings = normalize_chart_settings(figure.get("chart_settings"))
        template_settings = figure.get("template_settings") or {}
        observation_enabled = (
            getattr(self.settings, "chart_data_source", chart_sources.SOURCE_LEGACY)
            == chart_sources.SOURCE_OBSERVATION_RESULTS
        )
        query_source = (
            chart_sources.validate_source(figure.get("chart_source"))
            if observation_enabled
            else chart_sources.SOURCE_LEGACY
        )
        is_observation = query_source == chart_sources.SOURCE_OBSERVATION_RESULTS

        message = pn.pane.HTML("", visible=False, sizing_mode="stretch_width")
        self.settings_message = message

        source = None
        if observation_enabled:
            source = pn.widgets.Select(
                label="Chart data source",
                options=chart_sources.SOURCE_LABELS,
                value=query_source,
                sizing_mode="stretch_width",
            )
        self.settings_chart_source = source

        title = pn.widgets.TextInput(
            label="Title",
            value=figure["title"],
            sizing_mode="stretch_width",
        )
        self.settings_title = title

        x_label = pn.widgets.TextInput(
            label="X-label",
            value=figure["x_label"],
            sizing_mode="stretch_width",
        )
        self.settings_x_label = x_label

        y_label = pn.widgets.TextInput(
            label="Y-label",
            value=figure["y_label"],
            sizing_mode="stretch_width",
        )
        self.settings_y_label = y_label

        chart_title = pn.widgets.TextInput(
            label="Chart title",
            value=chart_settings["title"],
            placeholder=figure["title"],
            sizing_mode="stretch_width",
        )
        self.settings_chart_title = chart_title

        grid = pn.widgets.Checkbox(
            label="Show grid",
            value=bool(chart_settings["grid"]),
            sizing_mode="stretch_width",
        )
        self.settings_chart_grid = grid

        aspect = pn.widgets.Select(
            label="Aspect ratio",
            options=ASPECT_OPTIONS,
            value=self._option_value(ASPECT_OPTIONS, chart_settings["aspect"]),
            sizing_mode="stretch_width",
        )
        self.settings_chart_aspect = aspect

        xscale = pn.widgets.Select(
            label="X scale",
            options=SCALE_OPTIONS,
            value=self._option_value(SCALE_OPTIONS, chart_settings["xscale"]),
            sizing_mode="stretch_width",
        )
        self.settings_chart_xscale = xscale

        yscale = pn.widgets.Select(
            label="Y scale",
            options=SCALE_OPTIONS,
            value=self._option_value(SCALE_OPTIONS, chart_settings["yscale"]),
            sizing_mode="stretch_width",
        )
        self.settings_chart_yscale = yscale

        renderer = pn.widgets.Select(
            label="Renderer",
            options=RENDERER_OPTIONS,
            value=self._option_value(RENDERER_OPTIONS, chart_settings["renderer"]),
            sizing_mode="stretch_width",
        )
        self.settings_chart_renderer = renderer

        start_value = date.fromisoformat(figure["start_date"]) if figure.get("start_date") else None
        end_value = date.fromisoformat(figure["end_date"]) if figure.get("end_date") else None
        start_date = pn.widgets.DatePicker(
            label="Start date",
            value=start_value,
            sizing_mode="stretch_width",
        )
        self.settings_start_date = start_date
        end_date = pn.widgets.DatePicker(
            label="End date",
            value=end_value,
            sizing_mode="stretch_width",
        )
        self.settings_end_date = end_date

        template_options = chart_templates.template_options(self._catalog)
        template = pn.widgets.Select(
            label="Template",
            options=template_options,
            value=self._option_value(
                template_options, figure.get("template", chart_templates.DEFAULT_TEMPLATE)
            ),
            sizing_mode="stretch_width",
        )
        self.settings_template = template

        aggregation = pn.widgets.Select(
            label="Aggregation method",
            options=AGGREGATION_OPTIONS,
            value=self._option_value(AGGREGATION_OPTIONS, figure.get("aggregation", "mean")),
            sizing_mode="stretch_width",
        )
        self.settings_aggregation = aggregation

        # Template-specific controls come from the catalog's settings.fields.
        # Geofig 0.9.0 declares none, so show an honest empty state.
        self.settings_template_settings = {}
        template_setting_widgets: list[Any] = []
        for field in chart_templates.setting_fields(self._catalog, template.value):
            values = template_settings.get(template.value) or {}
            widget = self._template_setting_widget(field, values.get(field["key"]))
            self.settings_template_settings[field["key"]] = widget
            template_setting_widgets.append(widget)
        if template_setting_widgets:
            template_settings_objects: list[Any] = list(template_setting_widgets)
        else:
            template_settings_objects = [
                pn.pane.HTML(
                    '<p class="td-muted">This template declares no additional settings.</p>'
                )
            ]

        # One widget per mapping field declared by the selected template. Empty
        # means "use the template default"; no literal constants are offered.
        self.settings_mapping = {}
        mapping_widgets: list[pn.widgets.Select] = []
        for field in chart_templates.mapping_fields(
            self._catalog, template.value, source=query_source
        ):
            widget = pn.widgets.Select(
                label=field["label"],
                options=field["options"],
                value=self._option_value(field["options"], mappings.get(field["key"]) or ""),
                description=field["description"],
                sizing_mode="stretch_width",
            )
            self.settings_mapping[field["key"]] = widget
            mapping_widgets.append(widget)

        self.settings_source_filters = {}
        filter_widgets: list[Any] = []
        if is_observation:
            filters = chart_sources.normalize_source_filters(figure.get("source_filters"))
            filter_specs: tuple[tuple[str, str, Any], ...] = (
                ("source_type", "Observation source type", ""),
                ("parameter", "Observation parameter", ""),
                ("fraction_type", "Observation fraction type", ""),
                ("detection_flag", "Observation detection flag", ""),
                ("method", "Observation method", ""),
                ("quality_flag", "Observation quality flag", ""),
                ("location", "Observation location", ""),
                ("serial", "Observation serial number", ""),
                ("channel", "Observation channel", None),
                ("location_id", "Observation location ID", None),
            )
            for field, label, default in filter_specs:
                value = filters.get(field, default)
                if field in {"channel", "location_id"}:
                    widget = pn.widgets.IntInput(
                        label=label,
                        value=int(value) if isinstance(value, int) else None,
                        start=0,
                        sizing_mode="stretch_width",
                    )
                else:
                    widget = pn.widgets.TextInput(
                        label=label,
                        value=str(value or ""),
                        sizing_mode="stretch_width",
                    )
                self.settings_source_filters[field] = widget
                filter_widgets.append(widget)
            nondetect = pn.widgets.Checkbox(
                label=chart_sources.NONDETECT_LABEL,
                value=bool(filters.get("include_nondetects")),
                sizing_mode="stretch_width",
            )
            self.settings_source_filters["include_nondetects"] = nondetect
            filter_widgets.append(
                pn.pane.HTML(
                    f'<p class="td-muted">{html.escape(chart_sources.NONDETECT_HELP)}</p>',
                    sizing_mode="stretch_width",
                )
            )
            filter_widgets.append(nondetect)

        publish = pn.widgets.Button(
            label="Published",
            description="No unpublished figure changes",
            color="default",
            disabled=True,
            sizing_mode="stretch_width",
        )
        publish.on_click(self._on_publish_figure)
        self.settings_publish = publish
        self.settings_delete = None
        self.settings_confirm_delete = None
        self.settings_cancel_delete = None

        delete_controls: list[Any]
        if self._figure_delete_confirm_id == figure_id:
            confirm = pn.widgets.Button(
                label="Confirm delete",
                description="Confirm figure deletion",
                color="danger",
                sizing_mode="stretch_width",
            )
            cancel = pn.widgets.Button(
                label="Cancel",
                description="Cancel figure deletion",
                color="light",
                sizing_mode="stretch_width",
            )
            confirm.on_click(self._on_confirm_delete_figure)
            cancel.on_click(self._on_cancel_delete_figure)
            self.settings_confirm_delete = confirm
            self.settings_cancel_delete = cancel
            delete_controls = [
                pn.pane.HTML('<p class="td-muted">Delete this figure?</p>'),
                confirm,
                cancel,
            ]
        else:
            delete = pn.widgets.Button(
                label="Delete figure",
                description="Delete selected figure",
                color="danger",
                sizing_mode="stretch_width",
            )
            delete.on_click(self._on_request_delete_figure)
            self.settings_delete = delete
            delete_controls = [delete]

        def on_title(event: Any, target: str = figure_id) -> None:
            self._on_settings_title_change(event, target)

        def on_x_label(event: Any, target: str = figure_id) -> None:
            self._on_settings_label_change(event, "x_label", target)

        def on_y_label(event: Any, target: str = figure_id) -> None:
            self._on_settings_label_change(event, "y_label", target)

        def on_start_date(event: Any, target: str = figure_id) -> None:
            self._on_settings_date_change(event, "start_date", target)

        def on_end_date(event: Any, target: str = figure_id) -> None:
            self._on_settings_date_change(event, "end_date", target)

        def on_template(event: Any, target: str = figure_id) -> None:
            self._on_settings_template_change(event, target)

        def on_aggregation(event: Any, target: str = figure_id) -> None:
            self._on_settings_aggregation_change(event, target)

        def on_mapping(event: Any, field: str, target: str = figure_id) -> None:
            self._on_settings_mapping_change(event, field, target)

        def on_chart_source(event: Any, target: str = figure_id) -> None:
            self._on_settings_chart_source_change(event, target)

        def on_source_filter(event: Any, field: str, target: str = figure_id) -> None:
            self._on_settings_source_filter_change(event, field, target)

        def on_chart_setting(event: Any, field: str, target: str = figure_id) -> None:
            self._on_settings_chart_setting_change(event, field, target)

        def on_template_setting(
            event: Any,
            field: str,
            template_key: str,
            target: str = figure_id,
        ) -> None:
            self._on_settings_template_setting_change(event, field, template_key, target)

        # Watchers are attached after the widgets are populated so building the
        # form does not create drafts.
        title.param.watch(on_title, "value")
        x_label.param.watch(on_x_label, "value")
        y_label.param.watch(on_y_label, "value")
        chart_title.param.watch(
            lambda event, target=figure_id: on_chart_setting(event, "title", target),
            "value",
        )
        grid.param.watch(
            lambda event, target=figure_id: on_chart_setting(event, "grid", target),
            "value",
        )
        aspect.param.watch(
            lambda event, target=figure_id: on_chart_setting(event, "aspect", target),
            "value",
        )
        xscale.param.watch(
            lambda event, target=figure_id: on_chart_setting(event, "xscale", target),
            "value",
        )
        yscale.param.watch(
            lambda event, target=figure_id: on_chart_setting(event, "yscale", target),
            "value",
        )
        renderer.param.watch(
            lambda event, target=figure_id: on_chart_setting(event, "renderer", target),
            "value",
        )
        start_date.param.watch(on_start_date, "value")
        end_date.param.watch(on_end_date, "value")
        template.param.watch(on_template, "value")
        aggregation.param.watch(on_aggregation, "value")
        if source is not None:
            source.param.watch(on_chart_source, "value")
        for field_key, widget in self.settings_mapping.items():
            widget.param.watch(
                lambda event, key=field_key, target=figure_id: on_mapping(event, key, target),
                "value",
            )
        for field_key, widget in self.settings_source_filters.items():
            widget.param.watch(
                lambda event, key=field_key, target=figure_id: on_source_filter(event, key, target),
                "value",
            )
        for field_key, widget in self.settings_template_settings.items():
            widget.param.watch(
                lambda event, key=field_key, template_key=template.value, target=figure_id: (
                    on_template_setting(event, key, template_key, target)
                ),
                "value",
            )

        self._update_publish_button()

        objects = [
            self._settings_heading("Figure settings"),
            title,
            *( [source] if source is not None else [] ),
            template,
            aggregation,
            start_date,
            end_date,
            self._settings_heading("Chart settings"),
            chart_title,
            x_label,
            y_label,
            grid,
            aspect,
            xscale,
            yscale,
            renderer,
            self._settings_heading("Template settings"),
            *template_settings_objects,
            self._settings_heading("Mappings"),
            *mapping_widgets,
            *(
                [self._settings_heading("Observation-result filters"), *filter_widgets]
                if is_observation
                else []
            ),
            publish,
            *delete_controls,
            message,
        ]
        warning = self._catalog_warning()
        if warning is not None:
            objects.insert(0, warning)
        return objects


    def _legend_settings_objects(self, legend: dict[str, Any]) -> list[Any]:
        """Build the immediately-saved settings for one legend pane."""

        self.settings_title = None
        self.settings_x_label = None
        self.settings_y_label = None
        self.settings_chart_title = None
        self.settings_chart_grid = None
        self.settings_chart_aspect = None
        self.settings_chart_xscale = None
        self.settings_chart_yscale = None
        self.settings_chart_renderer = None
        self.settings_template_settings = {}
        self.settings_start_date = None
        self.settings_end_date = None
        self.settings_template = None
        self.settings_aggregation = None
        self.settings_mapping = {}
        self.settings_chart_source = None
        self.settings_source_filters = {}
        self.settings_publish = None
        self.settings_delete = None
        self.settings_confirm_delete = None
        self.settings_cancel_delete = None

        legend_id = legend["id"]
        message = pn.pane.HTML("", visible=False, sizing_mode="stretch_width")
        self.settings_message = message

        title = pn.widgets.TextInput(
            label="Title",
            value=self._legend_title(legend),
            sizing_mode="stretch_width",
        )
        self.settings_legend_title = title

        scene = (
            scenes.find_scene(self._state, self._selected_scene_id)
            if self._selected_scene_id is not None
            else None
        )
        figures = scene["figures"] if scene is not None else []
        figure_options = self._option_map(
            [(self._figure_title(figure), figure["id"]) for figure in figures]
        )
        current_figure = legend.get("figure_id")
        if current_figure not in figure_options.values():
            current_figure = next(iter(figure_options.values()), legend.get("figure_id", ""))
        linked = pn.widgets.Select(
            label="Linked figure",
            options=figure_options,
            value=current_figure,
            sizing_mode="stretch_width",
        )
        self.settings_legend_figure = linked

        hidden = set(legend.get("hidden_channels") or [])
        channel_widgets: dict[str, pn.widgets.Checkbox] = {}
        channel_objects: list[Any] = []
        linked_figure = self._find_figure(str(legend.get("figure_id") or ""))
        channels: tuple[str, ...] = LEGEND_CHANNELS
        if linked_figure is not None:
            channels = self._legend_channels_for(self._effective_figure(linked_figure))
        for channel in channels:
            checkbox = pn.widgets.Checkbox(
                label=LEGEND_CHANNEL_LABELS.get(channel, channel.title()),
                value=channel not in hidden,
                sizing_mode="stretch_width",
            )
            channel_widgets[channel] = checkbox
            channel_objects.append(checkbox)
        self.settings_legend_channels = channel_widgets

        self.settings_legend_delete = None
        self.settings_legend_confirm_delete = None
        self.settings_legend_cancel_delete = None
        if self._legend_delete_confirm_id == legend_id:
            confirm = pn.widgets.Button(
                label="Confirm delete",
                description="Confirm legend deletion",
                color="danger",
                sizing_mode="stretch_width",
            )
            cancel = pn.widgets.Button(
                label="Cancel",
                description="Cancel legend deletion",
                color="light",
                sizing_mode="stretch_width",
            )
            confirm.on_click(self._on_confirm_delete_legend)
            cancel.on_click(self._on_cancel_delete_legend)
            self.settings_legend_confirm_delete = confirm
            self.settings_legend_cancel_delete = cancel
            delete_controls: list[Any] = [
                pn.pane.HTML('<p class="td-muted">Delete this legend pane?</p>'),
                confirm,
                cancel,
            ]
        else:
            delete = pn.widgets.Button(
                label="Delete legend",
                description="Delete selected legend",
                color="danger",
                sizing_mode="stretch_width",
            )
            delete.on_click(self._on_request_delete_legend)
            self.settings_legend_delete = delete
            delete_controls = [delete]

        def on_title(event: Any, target: str = legend_id) -> None:
            if self._suspend_settings:
                return
            value = (event.new or "").strip()
            if not value:
                self._set_settings_message("Legend title must not be blank.", error=True)
                return
            self._save_legend(target, title=value)

        def on_figure(event: Any, target: str = legend_id) -> None:
            if self._suspend_settings or not event.new:
                return
            self._save_legend(target, figure_id=event.new)

        def on_channel(event: Any, channel: str, target: str = legend_id) -> None:
            if self._suspend_settings:
                return
            hidden_channels = [
                name for name, widget in self.settings_legend_channels.items() if not widget.value
            ]
            self._save_legend(target, hidden_channels=hidden_channels)

        title.param.watch(on_title, "value")
        linked.param.watch(on_figure, "value")
        for channel, widget in channel_widgets.items():
            widget.param.watch(
                lambda event, name=channel, target=legend_id: on_channel(event, name, target),
                "value",
            )

        objects: list[Any] = [
            self._settings_heading("Legend settings"),
            title,
            linked,
            self._settings_heading("Legend entries"),
            pn.pane.HTML(
                '<p class="td-muted">Uncheck a channel to hide its legend '
                "group. The linked figure always keeps every series.</p>"
            ),
            *channel_objects,
            *delete_controls,
            message,
        ]
        warning = self._catalog_warning()
        if warning is not None:
            objects.insert(0, warning)
        return objects


    def _save_legend(self, legend_id: str, **changes: Any) -> None:
        """Persist a legend-settings edit immediately, then refresh its card."""

        scene_id = self._selected_scene_id
        if scene_id is None:
            return
        try:
            self._state, legend = self.store.mutate(
                lambda data: scenes.update_legend(data, scene_id, legend_id, **changes)
            )
        except (scenes.SceneError, StateError) as exc:
            self._recover(str(exc), exc=exc)
            return

        self._clear_notice()
        card = self._legend_cards.get(legend_id)
        if card is not None:
            card.set_title(self._legend_title(legend))
        if "figure_id" in changes:
            # The linked figure decides which legend channels are available.
            self._fill_settings()
        if "figure_id" in changes or "hidden_channels" in changes:
            self._refresh_legend_chart(legend_id)
        self._set_settings_message("")
        self._publish_change(
            CardChanged(
                scene_id,
                "legend",
                legend_id,
                frozenset(changes),
            )
        )


    def _set_settings_message(self, message: str, *, error: bool = False) -> None:
        pane = self.settings_message
        if pane is None:
            return
        if not message:
            pane.object = ""
            pane.visible = False
            return
        css = "td-status td-status-error" if error else "td-muted"
        pane.object = f'<p class="{css}">{html.escape(message)}</p>'
        pane.visible = True


    def _on_settings_title_change(self, event: Any, figure_id: str) -> None:
        if self._suspend_settings:
            return
        self._set_draft_field(figure_id, title=(event.new or "").strip())


    def _on_settings_label_change(self, event: Any, field: str, figure_id: str) -> None:
        if self._suspend_settings:
            return
        self._set_draft_field(figure_id, refresh_chart=True, **{field: (event.new or "").strip()})


    def _on_settings_chart_setting_change(self, event: Any, field: str, figure_id: str) -> None:
        if self._suspend_settings:
            return
        stored = self._find_figure(figure_id)
        if stored is None:
            return
        current = dict(
            normalize_chart_settings(self._effective_figure(stored).get("chart_settings"))
        )
        value = event.new
        if field == "title":
            value = (value or "").strip()
        current[field] = value
        self._set_draft_field(
            figure_id,
            refresh_chart=True,
            chart_settings=normalize_chart_settings(current),
        )


    def _on_settings_template_setting_change(
        self, event: Any, field: str, template: str, figure_id: str
    ) -> None:
        if self._suspend_settings:
            return
        stored = self._find_figure(figure_id)
        if stored is None:
            return
        current = dict(self._effective_figure(stored).get("template_settings") or {})
        values = dict(current.get(template) or {})
        declared = {
            item["key"]: item for item in chart_templates.setting_fields(self._catalog, template)
        }
        value = event.new
        if value is None or value == "":
            values.pop(field, None)
        elif field in declared and value == declared[field].get("default"):
            values.pop(field, None)
        else:
            values[field] = value
        if values:
            current[template] = values
        else:
            current.pop(template, None)
        self._set_draft_field(
            figure_id,
            refresh_chart=True,
            template_settings=current,
        )


    def _on_settings_date_change(self, event: Any, field: str, figure_id: str) -> None:
        if self._suspend_settings:
            return
        if isinstance(event.new, datetime):
            value = event.new.date().isoformat()
        elif isinstance(event.new, date):
            value = event.new.isoformat()
        else:
            value = None
        self._set_draft_field(figure_id, refresh_chart=True, **{field: value})


    def _on_settings_template_change(self, event: Any, figure_id: str) -> None:
        if self._suspend_settings:
            return
        stored = self._find_figure(figure_id)
        if stored is None:
            return
        current = self._effective_figure(stored)
        mapping = chart_templates.default_mapping(
            self._catalog, event.new, current=current.get("mappings", {})
        )
        self._set_draft_field(figure_id, template=event.new, mappings=mapping)
        self._fill_settings()
        self._refresh_figure_chart(figure_id)
        self._refresh_linked_legends(figure_id)


    def _on_settings_aggregation_change(self, event: Any, figure_id: str) -> None:
        if self._suspend_settings:
            return
        self._set_draft_field(figure_id, aggregation=event.new, refresh_chart=True)


    def _on_settings_mapping_change(self, event: Any, field: str, figure_id: str) -> None:
        if self._suspend_settings:
            return
        stored = self._find_figure(figure_id)
        if stored is None:
            return
        mappings = dict(self._effective_figure(stored).get("mappings", {}))
        value = event.new
        if value:
            mappings[field] = value
        else:
            mappings.pop(field, None)
        self._set_draft_field(figure_id, refresh_chart=True, mappings=mappings)


    def _on_settings_chart_source_change(self, event: Any, figure_id: str) -> None:
        if self._suspend_settings:
            return
        source = chart_sources.validate_source(event.new)
        self._set_draft_field(figure_id, chart_source=source, source_filters={})
        self._fill_settings()
        self._refresh_figure_chart(figure_id)
        self._refresh_linked_legends(figure_id)


    def _on_settings_source_filter_change(self, event: Any, field: str, figure_id: str) -> None:
        if self._suspend_settings:
            return
        stored = self._find_figure(figure_id)
        if stored is None:
            return
        filters = dict(chart_sources.normalize_source_filters(
            self._effective_figure(stored).get("source_filters")
        ))
        value = event.new
        if value is None or value == "" or value is False:
            filters.pop(field, None)
        else:
            filters[field] = value
        try:
            chart_sources.normalize_source_filters(filters)
        except chart_sources.ChartSourceError as exc:
            self._set_settings_message(str(exc), error=True)
            return
        self._set_settings_message("")
        self._set_draft_field(figure_id, refresh_chart=True, source_filters=filters)


    def _validate_publish(self, effective: dict[str, Any]) -> str | None:
        labels = {
            "title": "Title",
            "x_label": "X-label",
            "y_label": "Y-label",
        }
        for field, label in labels.items():
            if not str(effective[field]).strip():
                return f"{label} must not be blank."
        if not str(effective.get("template") or "").strip():
            return "Template must not be blank."
        if effective.get("aggregation") not in AGGREGATIONS:
            allowed = ", ".join(AGGREGATIONS)
            return f"Aggregation must be one of {allowed}."
        try:
            validate_mappings(effective["mappings"])
        except StateError as exc:
            return str(exc)
        if "chart_source" in effective:
            try:
                chart_sources.validate_source(effective["chart_source"])
            except chart_sources.ChartSourceError as exc:
                return str(exc)
        if "source_filters" in effective:
            try:
                chart_sources.normalize_source_filters(effective["source_filters"])
            except chart_sources.ChartSourceError as exc:
                return str(exc)
        try:
            validate_chart_settings(effective.get("chart_settings") or {})
            validate_template_settings(effective.get("template_settings") or {})
        except StateError as exc:
            return str(exc)
        try:
            start, end = validate_figure_date_range(
                effective.get("start_date"), effective.get("end_date")
            )
        except StateError as exc:
            return str(exc)
        if start is not None and end is not None:
            span_days = (date.fromisoformat(end) - date.fromisoformat(start)).days
            if span_days + 1 > self.settings.max_range_days:
                return f"Date range must be at most {self.settings.max_range_days} days."
        return None


    def _on_publish_figure(self, event: Any = None) -> None:
        self._publish_figure()


    def _publish_figure(
        self,
        *,
        force: bool = False,
        scene_id: str | None = None,
        figure_id: str | None = None,
    ) -> None:
        if self._figure_publish_pending and not force:
            return
        target_scene = scene_id if scene_id is not None else self._selected_scene_id
        target_figure = figure_id if figure_id is not None else self._selected_figure_id
        if target_scene is None or target_figure is None:
            return
        draft = self._drafts.get(target_figure)
        if not draft:
            return
        if not self._require_active_session(action="publish figure changes"):
            return
        self._figure_publish_pending = True
        publish_button = getattr(self, "settings_publish", None)
        prev_label = getattr(publish_button, "label", None)
        if publish_button is not None:
            setattr(publish_button, "_td_pending", True)
            publish_button.label = "Publishing..."
            publish_button.disabled = True
        try:
            self._publish_figure_inner(force=force, target_scene=target_scene, target_figure=target_figure, draft=draft)
        finally:
            self._figure_publish_pending = False
            if publish_button is not None and getattr(publish_button, "_td_pending", False):
                # _update_publish_button sets the final state on refresh; only
                # restore the pre-pending state when no refresh replaced it.
                if getattr(publish_button, "label", None) == "Publishing...":
                    publish_button.label = prev_label or "Publish"
                    publish_button.disabled = False
                setattr(publish_button, "_td_pending", False)


    def _publish_figure_inner(
        self,
        *,
        force: bool = False,
        target_scene: str,
        target_figure: str,
        draft: dict[str, Any],
    ) -> None:

        if force:
            # Re-read the shared state so the retry validates against the
            # values another session just published.
            self._state = self.store.load()

        scene = scenes.find_scene(self._state, target_scene)
        stored = scenes.find_figure(scene, target_figure) if scene is not None else None
        if stored is None:
            self._drop_draft(target_figure)
            self._notify("This figure was deleted.", error=True)
            self.refresh()
            return

        fields = dict(draft)
        for field in ("title", "x_label", "y_label"):
            if field in fields:
                fields[field] = str(fields[field]).strip()
        if "mappings" in fields:
            try:
                fields["mappings"] = dict(validate_mappings(fields["mappings"]))
            except StateError as exc:
                self._set_settings_message(str(exc), error=True)
                return
        effective = self._effective_figure(stored)

        error = self._validate_publish(effective)
        if error is not None:
            self._set_settings_message(error, error=True)
            return

        baseline = self._draft_baselines.get(target_figure, self._settings_signature(stored))

        def operation(data: dict[str, Any]) -> dict[str, Any]:
            scene_data = scenes.find_scene(data, target_scene)
            figure = (
                scenes.find_figure(scene_data, target_figure) if scene_data is not None else None
            )
            if figure is None:
                raise scenes.FigureNotFound("figure not found")

            if not force:
                current = self._settings_signature(figure)
                watched = (
                    ("title", 0, "Title"),
                    ("x_label", 1, "X-label"),
                    ("y_label", 2, "Y-label"),
                    ("template", 3, "Template"),
                    ("aggregation", 4, "Aggregation"),
                    ("mappings", 5, "Mappings"),
                    ("start_date", 6, "Start date"),
                    ("end_date", 7, "End date"),
                    ("chart_settings", 8, "Chart settings"),
                    ("template_settings", 9, "Template settings"),
                    ("chart_source", 10, "Chart data source"),
                    ("source_filters", 11, "Observation-result filters"),
                )
                changed = [
                    label
                    for field, index, label in watched
                    if field in fields and current[index] != baseline[index]
                ]
                if changed:
                    raise PublishConflict(
                        "This figure changed on the server (" + ", ".join(changed) + ")."
                    )

            updates: dict[str, Any] = {}
            for field in (
                "title",
                "x_label",
                "y_label",
                "template",
                "aggregation",
                "mappings",
                "chart_settings",
                "template_settings",
                "start_date",
                "end_date",
                "chart_source",
                "source_filters",
            ):
                if field in fields:
                    updates[field] = fields[field]
            return scenes.update_figure(data, target_scene, target_figure, **updates)

        try:
            self._state, figure = self.store.mutate(operation)
        except PublishConflict as exc:
            self._open_conflict_modal(target_scene, target_figure, str(exc))
            return
        except scenes.FigureNotFound:
            self._drop_draft(target_figure)
            self._state = self.store.load()
            self._selected_scene_id = self._resolve_scene(target_scene)
            self._selected_figure_id = None
            self._notify("This figure was deleted.", error=True)
            self.refresh()
            return
        except (scenes.SceneError, StateError) as exc:
            self._recover(str(exc), exc=exc)
            return

        self._drop_draft(target_figure)
        card = self._figure_cards.get(target_figure)
        if card is not None:
            self._set_figure_chart(card, figure)
        self._refresh_linked_legends(target_figure)
        self._update_figure_indicators()
        self._set_settings_message("")
        self._notify("Published")
        self._publish_change(
            CardChanged(
                target_scene,
                "figure",
                target_figure,
                frozenset({"content"}),
            )
        )


    def _build_conflict_modal(self) -> pn.Modal:
        self.conflict_message = pn.pane.HTML("", sizing_mode="stretch_width")
        overwrite = pn.widgets.Button(
            label="Overwrite",
            description="Overwrite server state with this draft",
            color="primary",
            sizing_mode="stretch_width",
        )
        overwrite.on_click(self._on_conflict_overwrite)
        revert = pn.widgets.Button(
            label="Revert to server state",
            description="Discard draft and reload server state",
            color="default",
            sizing_mode="stretch_width",
        )
        revert.on_click(self._on_conflict_revert)
        self.conflict_overwrite = overwrite
        self.conflict_revert = revert
        modal = pn.Modal(
            pn.pane.HTML("<h3>Figure changed on the server</h3>"),
            self.conflict_message,
            pn.Row(
                overwrite,
                revert,
                sizing_mode="stretch_width",
                css_classes=["td-form-row", "td-modal-actions"],
            ),
            width=520,
            css_classes=["td-modal"],
            stylesheets=[MODAL_CSS],
            scroll=True,
            show_close_button=True,
            background_close=True,
        )
        modal.param.watch(self._on_conflict_close, "open")
        return bind_modal_escape(modal)


    def _open_conflict_modal(self, scene_id: str, figure_id: str, message: str) -> None:
        self._pending_publish = (scene_id, figure_id)
        if self.conflict_message is not None:
            self.conflict_message.object = (
                f"<p>{html.escape(message)}</p>"
                "<p>Overwrite your changes, or revert to the published figure?</p>"
            )
        if self.conflict_modal is not None:
            self.conflict_modal.open = True


    def _on_conflict_close(self, event: Any) -> None:
        if not event.new:
            self._pending_publish = None


    def _on_conflict_overwrite(self, event: Any = None) -> None:
        target = self._pending_publish
        self._pending_publish = None
        if self.conflict_modal is not None:
            self.conflict_modal.open = False
        if target is None:
            return
        scene_id, figure_id = target
        self._publish_figure(force=True, scene_id=scene_id, figure_id=figure_id)


    def _on_conflict_revert(self, event: Any = None) -> None:
        target = self._pending_publish
        self._pending_publish = None
        if self.conflict_modal is not None:
            self.conflict_modal.open = False
        if target is None:
            return
        scene_id, figure_id = target
        self._drop_draft(figure_id)
        self._state = self.store.load()
        self._selected_scene_id = self._resolve_scene(scene_id)
        if self._selected_scene_id == scene_id:
            scene = scenes.find_scene(self._state, scene_id)
            found = scenes.find_figure(scene, figure_id) if scene is not None else None
            self._selected_figure_id = figure_id if found is not None else None
        else:
            self._selected_figure_id = None
        self._notify("Reverted to the published figure.")
        self.refresh()


    def _on_request_delete_figure(self, event: Any = None) -> None:
        if self._selected_figure_id is None:
            return
        self._figure_delete_confirm_id = self._selected_figure_id
        self._fill_settings()


    def _on_cancel_delete_figure(self, event: Any = None) -> None:
        self._figure_delete_confirm_id = None
        self._fill_settings()


    def _on_confirm_delete_figure(self, event: Any = None) -> None:
        self.delete_selected_figure()


    def delete_selected_figure(self) -> None:
        if self._figure_delete_pending:
            return
        scene_id = self._selected_scene_id
        figure_id = self._selected_figure_id
        if scene_id is None or figure_id is None:
            return
        if not self._require_active_session(action="delete figure"):
            return
        self._figure_delete_pending = True
        try:
            try:
                self._state, _ = self.store.mutate(
                    lambda data: scenes.delete_figure(data, scene_id, figure_id)
                )
            except (scenes.SceneError, StateError) as exc:
                self._recover(str(exc), exc=exc)
                return

            self._selected_figure_id = None
            self._selected_legend_id = None
            self._figure_delete_confirm_id = None
            self._drop_draft(figure_id)
            self._clear_notice()
            self._notify(f"Figure deleted ({figure_id[:8]}).", error=False)
            self._publish_change(CardChanged(scene_id, "figure", figure_id, frozenset({"deleted"})))
            self.refresh()
        finally:
            self._figure_delete_pending = False


    def _on_request_delete_legend(self, event: Any = None) -> None:
        if self._selected_legend_id is None:
            return
        self._legend_delete_confirm_id = self._selected_legend_id
        self._fill_settings()


    def _on_cancel_delete_legend(self, event: Any = None) -> None:
        self._legend_delete_confirm_id = None
        self._fill_settings()


    def _on_confirm_delete_legend(self, event: Any = None) -> None:
        self.delete_selected_legend()


    def delete_selected_legend(self) -> None:
        scene_id = self._selected_scene_id
        legend_id = self._selected_legend_id
        if scene_id is None or legend_id is None:
            return
        if not self._require_active_session(action="delete legend"):
            return

        try:
            self._state, _ = self.store.mutate(
                lambda data: scenes.delete_legend(data, scene_id, legend_id)
            )
        except (scenes.SceneError, StateError) as exc:
            self._recover(str(exc), exc=exc)
            return

        self._selected_legend_id = None
        self._legend_delete_confirm_id = None
        self._clear_notice()
        self._publish_change(CardChanged(scene_id, "legend", legend_id, frozenset({"deleted"})))
        self.refresh()
