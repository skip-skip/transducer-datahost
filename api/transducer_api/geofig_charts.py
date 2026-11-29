"""Server-side time-series rendering backed by ``geofig-engine``.

The read API already buckets legacy ``/points`` rows. This module turns those
rows into a single PNG using the engine's ``timeseries`` template so the
dashboard receives a finished image instead of constructing a client-side
chart. Imports are lazy: installations without the optional ``geofig`` extra
keep every other API endpoint working, and only the chart endpoint fails.
"""

from __future__ import annotations

import io
import math
import threading
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

X_COLUMNS = ("ts", "ts_utc")
Y_COLUMNS = ("value",)
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
MIN_WIDTH = 320
MAX_WIDTH = 2400
MIN_HEIGHT = 160
MAX_HEIGHT = 1600

# Matplotlib figures share global state, so rendering is serialized.
_RENDER_LOCK = threading.Lock()
_ENGINE: dict[str, Any] | None = None


def _engine() -> dict[str, Any]:
    """Load the plotting stack once, using a headless matplotlib backend."""

    global _ENGINE
    if _ENGINE is None:
        import matplotlib

        matplotlib.use("Agg", force=True)

        import matplotlib.pyplot as plt
        import numpy as np
        import pandas as pd
        from geofig_engine import MatplotlibRenderer, build_template_specs
        from geofig_engine.renderers.matplotlib.legend import LegendAccumulator
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        from PIL import Image

        _ENGINE = {
            "FigureCanvasAgg": FigureCanvasAgg,
            "Image": Image,
            "LegendAccumulator": LegendAccumulator,
            "MatplotlibRenderer": MatplotlibRenderer,
            "build_template_specs": build_template_specs,
            "np": np,
            "pd": pd,
            "plt": plt,
        }
    return _ENGINE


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


def frame_from_rows(
    rows: list[dict[str, Any]],
    *,
    site_timezone: str,
    x_column: str = "ts",
    y_column: str = "value",
    color_column: str | None = None,
) -> Any:
    """Return a cleaned geofig frame, or ``None`` when nothing is plottable.

    Invalid buckets are skipped rather than failing the whole chart. Groups are
    sorted so legend colors and line order stay stable across reloads.
    """

    if x_column not in X_COLUMNS or y_column not in Y_COLUMNS:
        return None
    if color_column is not None and not isinstance(color_column, str):
        return None

    records: list[dict[str, Any]] = []
    for row in rows:
        timestamp = _timestamp(row.get(x_column), site_timezone)
        value = row.get(y_column)
        if timestamp is None or isinstance(value, bool):
            continue
        if not isinstance(value, (int, float)):
            continue
        number = float(value)
        if not math.isfinite(number):
            continue
        label = str(row.get("group") or "") if color_column else ""
        records.append(
            {
                "time": timestamp,
                "value": number,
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
        renderer = engine["MatplotlibRenderer"]()
        figures = list(renderer.render_all(specs))
        legend_figure = None
        if grouped:
            accumulator = engine["LegendAccumulator"]()
            for spec in specs:
                accumulator.add_from_spec(spec)
            if accumulator.groups:
                legend_figure = renderer.render_legend(accumulator)

        try:
            images = [_figure_image(figure, engine) for figure in figures]
            if legend_figure is not None:
                images.append(_figure_image(legend_figure, engine))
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


__all__ = [
    "X_COLUMNS",
    "Y_COLUMNS",
    "frame_from_rows",
    "render_timeseries_png",
]
