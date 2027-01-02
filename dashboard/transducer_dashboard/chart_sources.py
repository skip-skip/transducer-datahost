"""Normalized chart query model and source adapters for dashboard figures.

The default source is the legacy grouped-points logger path (``/points`` and
the template chart render endpoints). Observation results
(``/results/points``) are opt-in behind a feature flag until the backend
chart/render contract reaches parity. Both adapters share one normalized query
so window, grouping, aggregation, template mapping, and filter handling are
explicit and testable without Panel.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

SOURCE_LEGACY = "legacy"
SOURCE_OBSERVATION_RESULTS = "observation_results"
CHART_SOURCES = (SOURCE_LEGACY, SOURCE_OBSERVATION_RESULTS)

SOURCE_LABELS = {
    SOURCE_LEGACY: "Legacy logger charts",
    SOURCE_OBSERVATION_RESULTS: "Observation results",
}

# Whitelisted mapping names accepted by the read API. These mirror the API's
# GROUP_BY_COLUMNS / RESULT_GROUP_BY_COLUMNS so the dashboard cannot request an
# unsupported grouping column.
LEGACY_GROUP_BY_COLUMNS = frozenset(
    {"location", "series", "serial", "identification", "unit", "data_kind", "channel"}
)
RESULT_GROUP_BY_COLUMNS = frozenset(
    {
        "location",
        "parameter",
        "unit",
        "source_type",
        "method",
        "fraction_type",
        "detection_flag",
        "quality_flag",
        "serial",
        "channel",
    }
)

LEGACY_FILTER_KEYS = frozenset(
    {
        "series_id",
        "serial",
        "channel",
        "identification",
        "unit",
        "location_id",
        "location",
        "data_kind",
    }
)
RESULT_FILTER_KEYS = frozenset(
    {
        "location_id",
        "location",
        "parameter",
        "source_type",
        "serial",
        "channel",
        "fraction_type",
        "detection_flag",
        "method",
        "quality_flag",
    }
)
SOURCE_FILTER_KEYS = LEGACY_FILTER_KEYS | RESULT_FILTER_KEYS | frozenset({"include_nondetects"})
_INT_FILTER_KEYS = frozenset({"series_id", "location_id", "channel"})
_STR_FILTER_KEYS = (LEGACY_FILTER_KEYS | RESULT_FILTER_KEYS) - _INT_FILTER_KEYS

NONDETECT_LABEL = "Include nondetects (plot at reporting limit)"
NONDETECT_HELP = (
    "When enabled, observation-result nondetects are plotted at the API's "
    "plot_value (reporting limit); otherwise only numeric measurements are included."
)


class ChartSourceError(ValueError):
    """Raised when a chart source or its filters are invalid."""


@dataclass(frozen=True)
class ChartQuery:
    """Normalized query shared by legacy and observation-result adapters."""

    source: str
    start: str
    end: str
    points: int
    aggregation: str
    y: str
    group_by: str | None
    mappings: dict[str, str]
    filters: dict[str, Any]
    include_nondetects: bool
    unsupported: tuple[str, ...] = ()

    @property
    def label(self) -> str:
        return SOURCE_LABELS.get(self.source, self.source)


def validate_source(source: Any) -> str:
    if source is None or source == "":
        return SOURCE_LEGACY
    if source not in CHART_SOURCES:
        allowed = ", ".join(CHART_SOURCES)
        raise ChartSourceError(f"chart_source must be one of {allowed}")
    return str(source)


def normalize_source_filters(filters: Any, where: str = "source_filters") -> dict[str, Any]:
    """Validate and clean optional source-aware chart filters for state storage."""

    if filters is None:
        return {}
    if not isinstance(filters, dict):
        raise ChartSourceError(f"{where} must be an object")
    if len(filters) > 32:
        raise ChartSourceError(f"{where} has too many fields")
    cleaned: dict[str, Any] = {}
    for key, value in filters.items():
        if not isinstance(key, str) or key not in SOURCE_FILTER_KEYS:
            raise ChartSourceError(f"{where} has an unsupported field: {key}")
        if value is None or value == "" or value is False:
            continue
        if key == "include_nondetects":
            if not isinstance(value, bool):
                raise ChartSourceError(f"{where}.include_nondetects must be a boolean")
            cleaned[key] = value
        elif key in _INT_FILTER_KEYS:
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ChartSourceError(f"{where}.{key} must be a non-negative integer")
            cleaned[key] = value
        elif key in _STR_FILTER_KEYS:
            if not isinstance(value, str) or not value.strip() or len(value.strip()) > 120:
                raise ChartSourceError(f"{where}.{key} must be a non-empty string of at most 120 chars")
            cleaned[key] = value.strip()
    return cleaned


def _clean_mappings(mappings: Any) -> dict[str, str]:
    if not isinstance(mappings, dict):
        return {}
    return {
        str(key): str(value)
        for key, value in mappings.items()
        if isinstance(key, str) and isinstance(value, str) and value
    }


def build_chart_query(
    figure: dict[str, Any],
    *,
    start: str,
    end: str,
    points: int,
    observation_enabled: bool = False,
    aggregation: str | None = None,
) -> ChartQuery:
    """Build a normalized query, falling back to legacy when the flag is off.

    Unsupported fields are never passed through to the read API; they are
    recorded as human-readable notes so the UI can explain what was ignored.
    """

    requested = validate_source(figure.get("chart_source"))
    unsupported: list[str] = []
    if observation_enabled and requested == SOURCE_LEGACY:
        source = SOURCE_LEGACY
    elif not observation_enabled:
        source = SOURCE_LEGACY
        if requested == SOURCE_OBSERVATION_RESULTS:
            unsupported.append(
                "Observation results are disabled by DASHBOARD_CHART_DATA_SOURCE; "
                "showing the legacy logger chart instead."
            )
    else:
        source = SOURCE_OBSERVATION_RESULTS

    mappings = _clean_mappings(figure.get("mappings"))
    raw_filters = figure.get("source_filters") or {}
    try:
        all_filters = normalize_source_filters(raw_filters)
    except ChartSourceError as exc:
        unsupported.append(str(exc))
        all_filters = {}

    include_nondetects = False
    if "include_nondetects" in all_filters:
        requested_nondetects = all_filters.pop("include_nondetects")
        if source == SOURCE_OBSERVATION_RESULTS:
            include_nondetects = requested_nondetects
        elif requested_nondetects:
            unsupported.append("Nondetect plotting applies only to observation results.")

    allowed_filters = RESULT_FILTER_KEYS if source == SOURCE_OBSERVATION_RESULTS else LEGACY_FILTER_KEYS
    filters: dict[str, Any] = {}
    for key, value in all_filters.items():
        if key in allowed_filters:
            filters[key] = value
        else:
            unsupported.append(
                f"{key!r} is not a supported {SOURCE_LABELS[source].lower()} filter; ignoring it."
            )

    allowed_groups = (
        RESULT_GROUP_BY_COLUMNS
        if source == SOURCE_OBSERVATION_RESULTS
        else LEGACY_GROUP_BY_COLUMNS
    )
    color = mappings.get("color")
    group_by = color if color in allowed_groups else None
    if color and group_by is None:
        unsupported.append(
            f"Color mapping {color!r} is not supported by {SOURCE_LABELS[source].lower()}; "
            "showing one ungrouped series."
        )

    y = mappings.get("y") or "value"
    if y != "value":
        unsupported.append(f"Y mapping {y!r} is not supported; using 'value'.")
        y = "value"

    aggregation = str(aggregation or figure.get("aggregation") or "mean")
    return ChartQuery(
        source=source,
        start=start,
        end=end,
        points=points,
        aggregation=aggregation,
        y=y,
        group_by=group_by,
        mappings=mappings,
        filters=filters,
        include_nondetects=include_nondetects,
        unsupported=tuple(unsupported),
    )


def base_params(query: ChartQuery) -> dict[str, Any]:
    """Window/points/filter params shared by the read API chart endpoints."""

    params: dict[str, Any] = {
        "start": query.start,
        "end": query.end,
        "points": query.points,
        "tz": "local",
        "aggregation": query.aggregation,
    }
    params.update(query.filters)
    return params


def legacy_chart_params(query: ChartQuery, *, x_label: str, y_label: str) -> dict[str, Any]:
    """Params for ``/charts/timeseries.png`` in legacy mode."""

    params = base_params(query)
    params.update(
        {
            "x": query.mappings.get("x", "ts"),
            "y": query.y,
            "x_label": x_label,
            "y_label": y_label,
        }
    )
    if query.group_by is not None:
        params["group_by"] = query.group_by
    return params


def result_points_params(query: ChartQuery) -> dict[str, Any]:
    """Params for ``ReadClient.result_points()`` in observation-results mode."""

    params: dict[str, Any] = {
        "start": query.start,
        "end": query.end,
        "points": query.points,
        "tz": "local",
        "aggregation": query.aggregation,
        "y": query.y,
        "include_nondetects": query.include_nondetects,
    }
    if query.group_by is not None:
        params["group_by"] = query.group_by
    params.update(query.filters)
    return params


__all__ = [
    "CHART_SOURCES",
    "ChartQuery",
    "ChartSourceError",
    "LEGACY_FILTER_KEYS",
    "LEGACY_GROUP_BY_COLUMNS",
    "NONDETECT_HELP",
    "NONDETECT_LABEL",
    "RESULT_FILTER_KEYS",
    "RESULT_GROUP_BY_COLUMNS",
    "SOURCE_LABELS",
    "SOURCE_FILTER_KEYS",
    "SOURCE_LEGACY",
    "SOURCE_OBSERVATION_RESULTS",
    "base_params",
    "build_chart_query",
    "legacy_chart_params",
    "normalize_source_filters",
    "result_points_params",
    "validate_source",
]
