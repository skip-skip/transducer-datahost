"""Server-side chart rendering backed by ``geofig-engine``.

The read API already buckets legacy ``/points`` rows. This module turns those
rows into a single PNG using a template's declared mapping contract, so the
dashboard receives a finished image instead of building a chart in the browser.
Imports are lazy: installations without the optional ``geofig`` extra keep every
other API endpoint working, and only the chart endpoints fail.
"""

from __future__ import annotations

import io
import math
import threading
from datetime import datetime
from typing import Any, cast
from zoneinfo import ZoneInfo

DEFAULT_TEMPLATE = "timeseries"
DEFAULT_RENDERER = "matplotlib"
# Renderer targets advertised to the dashboard. Keep this in sync with
# geofig's ``renderers.available_renderers()``; the pinned extra always ships
# both backends.
RENDERERS = ("matplotlib", "bokeh")
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
MIN_WIDTH = 320
MAX_WIDTH = 2400
MIN_HEIGHT = 160
MAX_HEIGHT = 1600

# The dashboard shows one figure per image. Legends used to be appended as a
# second image below that figure; they now live in their own linked legend pane.
INCLUDE_CHART_LEGEND = False

# Categorical legend channels a legend pane can hide. The linked figure always
# keeps every series and every channel.
LEGEND_CHANNELS = ("color", "marker", "style")
MIN_LEGEND_FONT_SIZE = 5.0
MAX_LEGEND_FONT_SIZE = 20.0

# Generic chart settings shared by every template.
ASPECT_RATIOS = {
    "auto": None,
    "4:3": 4 / 3,
    "3:2": 3 / 2,
    "16:9": 16 / 9,
    "1:1": 1 / 1,
    "2:1": 2 / 1,
}
AXIS_SCALES = ("linear", "log")

# Columns the grouped legacy points query can supply. Template descriptions
# declare the accepted types; this catalog is the whitelist that keeps user
# mapping values away from SQL and out of template internals.
DATA_COLUMNS: tuple[dict[str, Any], ...] = (
    {"key": "ts", "label": "Time (site local)", "types": ["datetime"]},
    {"key": "ts_utc", "label": "Time (UTC)", "types": ["datetime"]},
    {"key": "value", "label": "Value", "types": ["number"]},
    {"key": "min_value", "label": "Minimum", "types": ["number"]},
    {"key": "max_value", "label": "Maximum", "types": ["number"]},
    {"key": "n", "label": "Count", "types": ["number"]},
    {"key": "location", "label": "Location", "types": ["category"]},
    {"key": "series", "label": "Series", "types": ["category"]},
    {"key": "serial", "label": "Serial number", "types": ["category"]},
    {"key": "identification", "label": "Analyte", "types": ["category"]},
    {"key": "unit", "label": "Unit", "types": ["category"]},
    {"key": "data_kind", "label": "Data kind", "types": ["category"]},
    {"key": "channel", "label": "Channel", "types": ["category"]},
)
DATA_COLUMNS_BY_KEY = {column["key"]: column for column in DATA_COLUMNS}
CATEGORY_COLUMNS = tuple(
    column["key"]
    for column in DATA_COLUMNS
    if "category" in column["types"]
)
X_COLUMNS = ("ts", "ts_utc")
Y_COLUMNS = ("value",)

# Matplotlib figures share global state, so rendering is serialized.
_RENDER_LOCK = threading.Lock()
_ENGINE: dict[str, Any] | None = None


class GeofigUnavailable(RuntimeError):
    """Raised when a geofig-only endpoint is called without the extra installed."""


def _engine() -> dict[str, Any]:
    """Load the plotting stack once, using a headless matplotlib backend."""

    global _ENGINE
    if _ENGINE is None:
        try:
            import matplotlib

            matplotlib.use("Agg", force=True)

            import matplotlib.pyplot as plt
            import numpy as np
            import pandas as pd
            from geofig_engine import MatplotlibRenderer, build_template_specs
            from geofig_engine.renderers import get_renderer  # type: ignore[attr-defined]
            from geofig_engine.renderers.matplotlib.legend import LegendAccumulator
            from matplotlib.backends.backend_agg import FigureCanvasAgg
            from PIL import Image
        except ImportError as exc:  # pragma: no cover - depends on installation
            raise GeofigUnavailable("geofig is not installed") from exc

        _ENGINE = {
            "FigureCanvasAgg": FigureCanvasAgg,
            "Image": Image,
            "LegendAccumulator": LegendAccumulator,
            "MatplotlibRenderer": MatplotlibRenderer,
            "build_template_specs": build_template_specs,
            "get_renderer": get_renderer,
            "np": np,
            "pd": pd,
            "plt": plt,
        }
    return _ENGINE


def describe_templates() -> dict[str, Any]:
    """Return geofig's data-free template catalog plus our column catalog."""

    try:
        from geofig_engine import describe_templates as engine_describe_templates
    except (ImportError, AttributeError) as exc:  # old optional versions included
        raise GeofigUnavailable("template descriptions are unavailable") from exc
    payload = engine_describe_templates()
    payload["columns"] = [dict(column) for column in DATA_COLUMNS]
    return payload


def describe_template(template: str) -> dict[str, Any]:
    """Return one data-free geofig template's description.

    Geofig wraps the template in an envelope with catalog metadata. Callers
    only need the mapping contract, so return the inner template object, which
    matches the entries in :func:`describe_templates`.
    """

    try:
        from geofig_engine import describe_template as engine_describe_template
    except (ImportError, AttributeError) as exc:  # old optional versions included
        raise GeofigUnavailable("template descriptions are unavailable") from exc
    description = engine_describe_template(template)
    template_payload = description.get("template")
    if isinstance(template_payload, dict):
        return template_payload
    return description


def validate_mapping(
    description: dict[str, Any], mapping: dict[str, Any]
) -> dict[str, str]:
    """Validate a mapping against a template description.

    Values are column keys only. ``None`` on an optional field means "use the
    template default", so the field is omitted from the returned mapping.
    """

    if not isinstance(mapping, dict):
        raise ValueError("mapping must be an object")
    fields = {
        field["key"]: field
        for field in description.get("mapping", {}).get("fields", [])
        if isinstance(field, dict) and isinstance(field.get("key"), str)
    }
    allow_additional = bool(description.get("mapping", {}).get("allow_additional", True))
    if len(mapping) > 32:
        raise ValueError("mapping has too many fields")

    cleaned: dict[str, str] = {}
    for key, value in mapping.items():
        if not isinstance(key, str) or not key or len(key) > 120:
            raise ValueError("mapping keys must be non-empty strings of at most 120 chars")
        field = fields.get(key)
        if value is None:
            if field is not None and field.get("required"):
                raise ValueError(f"mapping.{key} is required")
            continue
        if not isinstance(value, str) or not value:
            raise ValueError(f"mapping.{key} must be a column name or null")
        column = DATA_COLUMNS_BY_KEY.get(value)
        if column is None:
            raise ValueError(f"mapping.{key} uses an unsupported column: {value}")
        if field is None:
            if not allow_additional:
                raise ValueError(f"mapping.{key} is not accepted by this template")
        else:
            if field.get("cardinality", "one") != "one":
                raise ValueError(f"mapping.{key} must have cardinality one")
            if field.get("binding", "column") not in {"column", "column_or_value"}:
                raise ValueError(f"mapping.{key} has an unsupported binding")
            accepted = set(field.get("accepted_types") or ())
            if not accepted.intersection(column["types"]):
                raise ValueError(
                    f"mapping.{key} requires {', '.join(sorted(accepted))} data"
                )
        cleaned[key] = value

    for key, field in fields.items():
        if not field.get("required") or key in cleaned:
            continue
        default = field.get("default")
        if isinstance(default, str) and default in DATA_COLUMNS_BY_KEY:
            cleaned[key] = default
        else:
            raise ValueError(f"mapping.{key} is required")
    return cleaned


def group_column_for_mapping(mapping: dict[str, str]) -> str | None:
    """Return the category column the grouped query must split on."""

    for value in mapping.values():
        column = DATA_COLUMNS_BY_KEY.get(value)
        if column is not None and "category" in column["types"]:
            return value
    return None


def group_columns_for_mapping(mapping: dict[str, str]) -> list[str]:
    """Return every category column aliased to the grouped query's group."""

    columns: list[str] = []
    for value in mapping.values():
        column = DATA_COLUMNS_BY_KEY.get(value)
        if column is not None and "category" in column["types"] and value not in columns:
            columns.append(value)
    return columns


def _timestamp(value: Any, site_timezone: str) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return None
    else:
        return None

    zone = ZoneInfo(site_timezone)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=zone)
    return parsed.astimezone(zone)


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def frame_from_rows(
    rows: list[dict[str, Any]],
    *,
    site_timezone: str,
    x_column: str = "ts",
    y_column: str = "value",
    color_column: str | None = None,
) -> Any:
    """Return the legacy time-series frame used by ``timeseries.png``."""

    if x_column not in X_COLUMNS or y_column not in Y_COLUMNS:
        return None
    if color_column is not None and not isinstance(color_column, str):
        return None

    records: list[dict[str, Any]] = []
    for row in rows:
        timestamp = _timestamp(row.get(x_column), site_timezone)
        value = _number(row.get(y_column))
        if timestamp is None or value is None:
            continue
        label = str(row.get("group") or "") if color_column else ""
        records.append(
            {
                "time": timestamp,
                "value": value,
                "series": label or "Series",
            }
        )

    if not records:
        return None

    engine = _engine()
    frame = engine["pd"].DataFrame.from_records(
        records, columns=("time", "value", "series")
    )
    return frame.sort_values(["series", "time"], kind="stable").reset_index(drop=True)


def frame_from_mapping(
    rows: list[dict[str, Any]],
    *,
    site_timezone: str,
    mapping: dict[str, str],
) -> Any:
    """Return a geofig frame with every whitelisted chart column.

    Category mappings are aliases of the grouped query's ``group`` value,
    because the legacy data path can split on only one category at a time.
    """

    if not mapping:
        return None
    for column_key in mapping.values():
        if column_key not in DATA_COLUMNS_BY_KEY:
            return None

    category_columns = group_columns_for_mapping(mapping)
    records: list[dict[str, Any]] = []
    for row in rows:
        record: dict[str, Any] = {}
        for column in DATA_COLUMNS:
            key = column["key"]
            raw = row.get(key)
            if "datetime" in column["types"]:
                record[key] = _timestamp(raw, site_timezone)
            elif "number" in column["types"]:
                record[key] = _number(raw)
            else:
                record[key] = str(row.get("group") or "") or "Series"
        if any(record[key] is None for key in mapping.values()):
            continue
        records.append(record)

    if not records:
        return None

    engine = _engine()
    frame = engine["pd"].DataFrame.from_records(
        records, columns=[column["key"] for column in DATA_COLUMNS]
    )
    sort_columns = [*category_columns]
    for key in mapping.values():
        if key not in sort_columns:
            sort_columns.append(key)
    return frame.sort_values(sort_columns, kind="stable").reset_index(drop=True)


def _figure_image(figure: Any, engine: dict[str, Any]) -> Any:
    canvas = engine["FigureCanvasAgg"](figure)
    canvas.draw()
    pixels = engine["np"].asarray(canvas.buffer_rgba()).copy()
    return engine["Image"].fromarray(pixels, "RGBA")


def _stack_images(images: list[Any], engine: dict[str, Any]) -> Any:
    image_module = engine["Image"]
    gap = 6
    width = max(image.width for image in images)
    height = sum(image.height for image in images) + gap * (len(images) - 1)
    canvas = image_module.new("RGBA", (width, height), "white")
    top = 0
    for image in images:
        canvas.paste(image, ((width - image.width) // 2, top), image)
        top += image.height + gap
    return canvas


def _png_from_specs(
    specs: list[Any], *, engine: dict[str, Any], legend: bool
) -> bytes | None:
    renderer = engine["MatplotlibRenderer"]()
    figures = list(renderer.render_all(specs))
    legend_figure = None
    if legend:
        accumulator = engine["LegendAccumulator"]()
        for spec in specs:
            accumulator.add_from_spec(spec)
        if accumulator.groups:
            legend_figure = renderer.render_legend(accumulator)

    try:
        images = [_figure_image(figure, engine) for figure in figures]
        if legend_figure is not None:
            images.append(_figure_image(legend_figure, engine))
        if not images:
            return None
        composed = _stack_images(images, engine)
        buffer = io.BytesIO()
        composed.save(buffer, format="PNG")
        png = buffer.getvalue()
    finally:
        for figure in figures:
            engine["plt"].close(figure)
        if legend_figure is not None:
            engine["plt"].close(legend_figure)

    return png if png.startswith(PNG_SIGNATURE) else None


def normalize_renderer(name: Any) -> str:
    """Validate a renderer target against the advertised backends."""

    if not isinstance(name, str) or name not in RENDERERS:
        allowed = ", ".join(RENDERERS)
        raise ValueError(f"renderer must be one of {allowed}")
    return name


def normalize_settings(settings: dict[str, Any] | None) -> dict[str, Any]:
    """Validate the small shared settings surface exposed to the dashboard."""

    if settings is None:
        settings = {}
    if not isinstance(settings, dict):
        raise ValueError("settings must be an object")
    allowed = {
        "title",
        "x_label",
        "y_label",
        "width",
        "height",
        "grid",
        "aspect",
        "xscale",
        "yscale",
    }
    unknown = sorted(str(key) for key in settings if key not in allowed)
    if unknown:
        raise ValueError(f"unsupported settings: {', '.join(unknown)}")
    for key in ("title", "x_label", "y_label"):
        value = settings.get(key)
        if value is not None and (not isinstance(value, str) or len(value) > 120):
            raise ValueError(f"{key} must be a string of at most 120 chars")
    width = settings.get("width", 900)
    height = settings.get("height", 300)
    if isinstance(width, bool) or not isinstance(width, int):
        raise ValueError("width must be an integer")
    if isinstance(height, bool) or not isinstance(height, int):
        raise ValueError("height must be an integer")
    if not MIN_WIDTH <= width <= MAX_WIDTH:
        raise ValueError(f"width must be between {MIN_WIDTH} and {MAX_WIDTH}")
    if not MIN_HEIGHT <= height <= MAX_HEIGHT:
        raise ValueError(f"height must be between {MIN_HEIGHT} and {MAX_HEIGHT}")
    grid = settings.get("grid", True)
    if not isinstance(grid, bool):
        raise ValueError("grid must be a boolean")
    aspect = settings.get("aspect", "auto")
    if aspect not in ASPECT_RATIOS:
        allowed_aspects = ", ".join(ASPECT_RATIOS)
        raise ValueError(f"aspect must be one of {allowed_aspects}")
    ratio = ASPECT_RATIOS[aspect]
    if ratio is not None:
        # The preset wins over the requested height so the rendered image keeps
        # the chosen shape; the card still scales the image to its own box.
        height = max(MIN_HEIGHT, min(MAX_HEIGHT, round(width / ratio)))
    scales: dict[str, str] = {}
    for key in ("xscale", "yscale"):
        value = settings.get(key, "linear")
        if value not in AXIS_SCALES:
            allowed_scales = ", ".join(AXIS_SCALES)
            raise ValueError(f"{key} must be one of {allowed_scales}")
        scales[key] = value
    return {
        "title": settings.get("title") or "",
        "x_label": settings.get("x_label") or "",
        "y_label": settings.get("y_label") or "",
        "width": width,
        "height": height,
        "grid": grid,
        "aspect": aspect,
        "xscale": scales["xscale"],
        "yscale": scales["yscale"],
    }


def _setting_value(value: Any, where: str) -> Any:
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        if not math.isfinite(float(value)):
            raise ValueError(f"{where} must be finite")
        return value
    if isinstance(value, str) and len(value) <= 500:
        return value
    raise ValueError(f"{where} must be a string, number, boolean or null")


def validate_template_settings(
    description: dict[str, Any], settings: dict[str, Any] | None
) -> dict[str, Any]:
    """Validate values for a template's declared ``settings.fields``.

    Geofig 0.9.0 ships an empty field list for every template, so this is a
    forward-compatible seam: unknown keys are rejected rather than passed into
    the renderer, and a required field falls back to its declared default.
    """

    if settings is None:
        settings = {}
    if not isinstance(settings, dict):
        raise ValueError("template_settings must be an object")
    if len(settings) > 64:
        raise ValueError("template_settings has too many fields")
    fields = {
        field["key"]: field
        for field in description.get("settings", {}).get("fields") or ()
        if isinstance(field, dict) and isinstance(field.get("key"), str)
    }
    cleaned: dict[str, Any] = {}
    for key, value in settings.items():
        if not isinstance(key, str) or not key or len(key) > 120:
            raise ValueError(
                "template_settings keys must be non-empty strings of at most 120 chars"
            )
        field = fields.get(key)
        if field is None:
            raise ValueError(f"template_settings.{key} is not accepted by this template")
        if value is None:
            continue
        value = _setting_value(value, f"template_settings.{key}")
        options = field.get("options") or ()
        if options and value not in options:
            raise ValueError(f"template_settings.{key} is not an allowed option")
        cleaned[key] = value

    for key, field in fields.items():
        if not field.get("required") or key in cleaned:
            continue
        default = field.get("default")
        if default is not None:
            cleaned[key] = default
        else:
            raise ValueError(f"template_settings.{key} is required")
    return cleaned


def _renderer_settings(
    mapping: dict[str, str],
    settings: dict[str, Any] | None,
    template_settings: dict[str, Any] | None,
    renderer: str = DEFAULT_RENDERER,
) -> dict[str, Any]:
    options = normalize_settings(settings)
    x_types = DATA_COLUMNS_BY_KEY.get(mapping.get("x", ""), {}).get("types", ())
    renderer_settings: dict[str, Any] = {
        "figsize": (options["width"] / 100.0, options["height"] / 100.0),
        "title": options["title"],
        "xlabel": options["x_label"],
        "ylabel": options["y_label"],
        # A template's default time formatter applies to any x axis, including
        # numbers, so explicitly clear it unless the mapped column is a time.
        "time_format": "%Y-%m-%d" if "datetime" in x_types else None,
        "grid": options["grid"],
    }
    # Linear is matplotlib's own default. Sending it explicitly breaks polar
    # templates (pie/radar), whose axes reject any xscale/yscale assignment.
    for key in ("xscale", "yscale"):
        if options[key] != "linear":
            renderer_settings[key] = options[key]
    if renderer == "bokeh":
        # Panel embeds the figure in a grid cell, so it must follow the cell's
        # size instead of the fixed pixel canvas Bokeh would otherwise keep.
        renderer_settings["bokeh"] = {"sizing_mode": "stretch_both"}
    # Template-specific values are validated against the template description
    # before they reach the renderer, and intentionally override shared values.
    renderer_settings.update(template_settings or {})
    return renderer_settings


def _build_specs(
    frame: Any,
    *,
    engine: dict[str, Any],
    template: str,
    mapping: dict[str, str],
    settings: dict[str, Any] | None,
    template_settings: dict[str, Any] | None,
    renderer: str = DEFAULT_RENDERER,
) -> list[Any]:
    return engine["build_template_specs"](
        frame,
        template,
        mapping=mapping,
        settings=_renderer_settings(
            mapping, settings, template_settings, renderer
        ),
    )


def _image_png(image: Any, engine: dict[str, Any]) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def normalize_hidden_channels(values: Any) -> tuple[str, ...]:
    """Return a de-duplicated tuple of hidden legend channels."""

    if values is None:
        return ()
    if not isinstance(values, (list, tuple)):
        raise ValueError("hidden_channels must be a list")
    hidden: list[str] = []
    for value in values:
        if value not in LEGEND_CHANNELS:
            allowed = ", ".join(LEGEND_CHANNELS)
            raise ValueError(f"hidden_channels must be among {allowed}")
        if value not in hidden:
            hidden.append(value)
    return tuple(hidden)


def _legend_accumulator(
    specs: list[Any],
    *,
    engine: dict[str, Any],
    channels: tuple[str, ...] | list[str],
) -> Any:
    accumulator = engine["LegendAccumulator"](channels=channels)
    for spec in specs:
        accumulator.add_from_spec(spec)
    return accumulator


def render_png(
    rows: list[dict[str, Any]],
    *,
    site_timezone: str,
    template: str,
    mapping: dict[str, str],
    settings: dict[str, Any] | None = None,
    template_settings: dict[str, Any] | None = None,
) -> bytes | None:
    """Render bucketed rows with any supported geofig template."""

    frame = frame_from_mapping(rows, site_timezone=site_timezone, mapping=mapping)
    if frame is None:
        return None
    engine = _engine()
    with _RENDER_LOCK:
        specs = _build_specs(
            frame,
            engine=engine,
            template=template,
            mapping=mapping,
            settings=settings,
            template_settings=template_settings,
        )
        return _png_from_specs(
            specs,
            engine=engine,
            legend=INCLUDE_CHART_LEGEND
            and bool(group_columns_for_mapping(mapping)),
        )


def render_bokeh(
    rows: list[dict[str, Any]],
    *,
    site_timezone: str,
    template: str,
    mapping: dict[str, str],
    settings: dict[str, Any] | None = None,
    template_settings: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Render bucketed rows to a standalone Bokeh document JSON payload.

    The payload is :func:`bokeh.embed.json_item` output: the dashboard passes
    its ``doc`` block to ``Document.from_json`` and embeds the resulting model
    in a Panel ``Bokeh`` pane. Bokeh is an optional geofig dependency, so a
    missing backend is reported as :class:`GeofigUnavailable` rather than an
    opaque import error.
    """

    frame = frame_from_mapping(rows, site_timezone=site_timezone, mapping=mapping)
    if frame is None:
        return None
    engine = _engine()
    try:
        renderer = engine["get_renderer"]("bokeh")
    except ImportError as exc:  # pragma: no cover - depends on installation
        raise GeofigUnavailable("the Bokeh renderer is not installed") from exc

    with _RENDER_LOCK:
        specs = _build_specs(
            frame,
            engine=engine,
            template=template,
            mapping=mapping,
            settings=settings,
            template_settings=template_settings,
            renderer="bokeh",
        )
        figures = [
            figure for figure in renderer.render_all(specs) if figure is not None
        ]

    if not figures:
        return None
    if len(figures) == 1:
        model = figures[0]
    else:
        from bokeh.layouts import column

        model = column(*figures, sizing_mode="stretch_both")

    from bokeh.embed import json_item

    return cast(dict[str, Any], json_item(model))


def render_legend_png(
    rows: list[dict[str, Any]],
    *,
    site_timezone: str,
    template: str,
    mapping: dict[str, str],
    settings: dict[str, Any] | None = None,
    template_settings: dict[str, Any] | None = None,
    hidden_channels: Any = None,
    fontsize: float = 9.0,
) -> bytes | None:
    """Render only the legend groups produced by the linked figure's specs."""

    frame = frame_from_mapping(rows, site_timezone=site_timezone, mapping=mapping)
    if frame is None:
        return None
    hidden = normalize_hidden_channels(hidden_channels)
    visible = tuple(channel for channel in LEGEND_CHANNELS if channel not in hidden)
    if not visible:
        return None
    if not MIN_LEGEND_FONT_SIZE <= fontsize <= MAX_LEGEND_FONT_SIZE:
        raise ValueError(
            f"fontsize must be between {MIN_LEGEND_FONT_SIZE} and "
            f"{MAX_LEGEND_FONT_SIZE}"
        )
    engine = _engine()
    with _RENDER_LOCK:
        specs = _build_specs(
            frame,
            engine=engine,
            template=template,
            mapping=mapping,
            settings=settings,
            template_settings=template_settings,
        )
        accumulator = _legend_accumulator(specs, engine=engine, channels=visible)
        if not accumulator.groups:
            return None
        figure = engine["MatplotlibRenderer"]().render_legend(
            accumulator, fontsize=fontsize
        )
        try:
            image = _figure_image(figure, engine)
            png = _image_png(image, engine)
        finally:
            engine["plt"].close(figure)
    return png if png.startswith(PNG_SIGNATURE) else None


def legend_model(
    rows: list[dict[str, Any]],
    *,
    site_timezone: str,
    template: str,
    mapping: dict[str, str],
    settings: dict[str, Any] | None = None,
    template_settings: dict[str, Any] | None = None,
    hidden_channels: Any = None,
) -> dict[str, Any]:
    """Return the legend groups and the channels the linked figure supports."""

    frame = frame_from_mapping(rows, site_timezone=site_timezone, mapping=mapping)
    if frame is None:
        return {"channels": [], "groups": []}
    hidden = normalize_hidden_channels(hidden_channels)
    visible = tuple(channel for channel in LEGEND_CHANNELS if channel not in hidden)
    engine = _engine()
    with _RENDER_LOCK:
        specs = _build_specs(
            frame,
            engine=engine,
            template=template,
            mapping=mapping,
            settings=settings,
            template_settings=template_settings,
        )
        available: list[str] = []
        for channel in LEGEND_CHANNELS:
            probe = _legend_accumulator(
                specs, engine=engine, channels=(channel,)
            )
            if probe.groups:
                available.append(channel)
        accumulator = _legend_accumulator(specs, engine=engine, channels=visible)
        groups = [
            {
                "column": group.column,
                "entries": [
                    {
                        "label": entry.label,
                        "marker": entry.marker,
                        "color": entry.color,
                        "linestyle": entry.linestyle,
                        "alpha": entry.alpha,
                        "width": entry.width,
                        "subgroup": entry.subgroup,
                    }
                    for entry in group.entries
                ],
            }
            for group in accumulator.groups
        ]
    return {"channels": available, "groups": groups}


def render_timeseries_png(
    rows: list[dict[str, Any]],
    *,
    site_timezone: str,
    x_column: str = "ts",
    y_column: str = "value",
    color_column: str | None = None,
    title: str | None = None,
    x_label: str = "Time",
    y_label: str = "Value",
    width: int = 900,
    height: int = 300,
) -> bytes | None:
    """Render bucketed rows to PNG bytes, or ``None`` for no plottable data."""

    frame = frame_from_rows(
        rows,
        site_timezone=site_timezone,
        x_column=x_column,
        y_column=y_column,
        color_column=color_column,
    )
    if frame is None:
        return None

    engine = _engine()
    width = max(MIN_WIDTH, min(MAX_WIDTH, int(width)))
    height = max(MIN_HEIGHT, min(MAX_HEIGHT, int(height)))
    grouped = color_column is not None and frame["series"].nunique() > 1
    mapping: dict[str, str] = {"x": "time", "y": "value"}
    if grouped:
        mapping["color"] = "series"
    settings: dict[str, Any] = {
        "figsize": (width / 100.0, height / 100.0),
        "title": title or "",
        "xlabel": x_label,
        "ylabel": y_label,
        "time_format": "%Y-%m-%d",
        "grid": True,
    }

    with _RENDER_LOCK:
        specs = engine["build_template_specs"](
            frame,
            "timeseries",
            mapping=mapping,
            settings=settings,
        )
        return _png_from_specs(
            specs, engine=engine, legend=INCLUDE_CHART_LEGEND and grouped
        )


__all__ = [
    "ASPECT_RATIOS",
    "AXIS_SCALES",
    "CATEGORY_COLUMNS",
    "DATA_COLUMNS",
    "DATA_COLUMNS_BY_KEY",
    "DEFAULT_RENDERER",
    "DEFAULT_TEMPLATE",
    "GeofigUnavailable",
    "LEGEND_CHANNELS",
    "MAX_LEGEND_FONT_SIZE",
    "MAX_HEIGHT",
    "MAX_WIDTH",
    "MIN_HEIGHT",
    "MIN_LEGEND_FONT_SIZE",
    "MIN_WIDTH",
    "PNG_SIGNATURE",
    "RENDERERS",
    "X_COLUMNS",
    "Y_COLUMNS",
    "describe_template",
    "describe_templates",
    "frame_from_mapping",
    "frame_from_rows",
    "group_column_for_mapping",
    "group_columns_for_mapping",
    "legend_model",
    "normalize_hidden_channels",
    "normalize_renderer",
    "normalize_settings",
    "render_bokeh",
    "render_legend_png",
    "render_png",
    "render_timeseries_png",
    "validate_mapping",
    "validate_template_settings",
]
