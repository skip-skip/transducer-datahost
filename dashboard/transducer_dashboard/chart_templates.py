"""Dashboard view of geofig's data-free template descriptions.

The read API owns the template catalog. This module turns that JSON into the
small amount of information the Panel settings drawer needs: supported
templates, their declared mapping fields, and the grouped-points columns that
satisfy each field's accepted types. No geofig import is required here.
"""

from __future__ import annotations

from typing import Any

from . import chart_sources

DEFAULT_TEMPLATE = "timeseries"

# Columns served by /results/points (observation.v_result). These are distinct
# from the legacy curated-view catalog columns so source-aware mapping widgets
# only offer fields the observation adapter can actually request.
RESULT_COLUMNS: tuple[dict[str, Any], ...] = (
    {"key": "ts", "label": "Observed time (site local)", "types": ["datetime"]},
    {"key": "value", "label": "Result value", "types": ["number"]},
    {"key": "location", "label": "Location", "types": ["category"]},
    {"key": "parameter", "label": "Parameter", "types": ["category"]},
    {"key": "unit", "label": "Unit", "types": ["category"]},
    {"key": "source_type", "label": "Source type", "types": ["category"]},
    {"key": "method", "label": "Method", "types": ["category"]},
    {"key": "fraction_type", "label": "Fraction type", "types": ["category"]},
    {"key": "detection_flag", "label": "Detection flag", "types": ["category"]},
    {"key": "quality_flag", "label": "Quality flag", "types": ["category"]},
    {"key": "serial", "label": "Serial number", "types": ["category"]},
    {"key": "channel", "label": "Channel", "types": ["category"]},
)
_RESULT_PREFERRED_COLUMNS = {
    "x": ("ts",),
    "y": ("value",),
    "color": ("parameter", "location", "detection_flag", "source_type", "method", "unit"),
    "marker": ("parameter", "location", "detection_flag"),
    "style": ("parameter", "location", "detection_flag"),
    "size": ("value",),
    "width": ("value",),
    "alpha": ("value",),
    "label": ("parameter", "location"),
}

# Columns available when the read API renders from legacy grouped points.
FALLBACK_COLUMNS: tuple[dict[str, Any], ...] = (
    {"key": "ts", "label": "Time (site local)", "types": ["datetime"]},
    {"key": "ts_utc", "label": "Time (UTC)", "types": ["datetime"]},
    {"key": "value", "label": "Value", "types": ["number"]},
    {"key": "location", "label": "Location", "types": ["category"]},
    {"key": "series", "label": "Series", "types": ["category"]},
    {"key": "serial", "label": "Serial number", "types": ["category"]},
    {"key": "identification", "label": "Analyte", "types": ["category"]},
    {"key": "unit", "label": "Unit", "types": ["category"]},
    {"key": "data_kind", "label": "Data kind", "types": ["category"]},
    {"key": "channel", "label": "Channel", "types": ["category"]},
)

# Only used when the API's catalog endpoint is unavailable (for example, an
# installation without the optional geofig extra). It keeps the v4 UI usable.
FALLBACK_TEMPLATE: dict[str, Any] = {
    "key": DEFAULT_TEMPLATE,
    "name": DEFAULT_TEMPLATE,
    "summary": "Time-series line and point plot sharing one mapping.",
    "recipe": "template",
    "complete": True,
    "notes": [],
    "mapping": {
        "allow_additional": True,
        "fields": [
            {
                "key": "x",
                "label": "X",
                "required": True,
                "default": "x",
                "binding": "column",
                "cardinality": "one",
                "accepted_types": ["datetime"],
                "candidates": [],
                "description": "Time/date column.",
            },
            {
                "key": "y",
                "label": "Y",
                "required": True,
                "default": "y",
                "binding": "column",
                "cardinality": "one",
                "accepted_types": ["number"],
                "candidates": [],
                "description": "Value column.",
            },
            {
                "key": "color",
                "label": "Color",
                "required": False,
                "default": None,
                "binding": "column_or_value",
                "cardinality": "one",
                "accepted_types": ["category"],
                "candidates": [],
                "description": "Series color grouping.",
            },
        ],
    },
    "data": {"kind": "frame", "requirements": [], "row_count": None},
    "settings": {"fields": []},
    "capabilities": {"iterators": True, "facet": True},
    "source": "fallback",
}

_PREFERRED_COLUMNS = {
    "x": ("ts", "ts_utc", "value", "min_value", "max_value", "n"),
    "y": ("value", "min_value", "max_value", "n", "ts", "ts_utc"),
    "color": (
        "identification",
        "location",
        "series",
        "serial",
        "unit",
        "data_kind",
        "channel",
    ),
    "marker": ("identification", "series", "location", "unit", "data_kind"),
    "style": ("identification", "series", "location", "unit", "data_kind"),
    "size": ("n", "value", "min_value", "max_value"),
    "width": ("n", "value", "min_value", "max_value"),
    "alpha": ("n", "value", "min_value", "max_value"),
    "label": ("identification", "location", "series", "serial"),
}


class CatalogError(ValueError):
    """Raised when an API template payload cannot be used by the dashboard."""


def _columns(payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    raw = payload.get("columns") or FALLBACK_COLUMNS
    # Accept both the API's list and this module's normalized lookup so a
    # previously parsed catalog can be passed back in without a refetch.
    if isinstance(raw, dict):
        raw = list(raw.values())
    if not isinstance(raw, list):
        raise CatalogError("chart columns must be a list")
    columns: dict[str, dict[str, Any]] = {}
    for column in raw:
        if not isinstance(column, dict):
            continue
        key = column.get("key")
        types = column.get("types")
        if not isinstance(key, str) or not isinstance(types, list):
            continue
        columns[key] = {
            "key": key,
            "label": str(column.get("label") or key),
            "types": [str(item) for item in types],
        }
    if not columns:
        raise CatalogError("no usable chart columns were supplied")
    return columns


def _matches(field: dict[str, Any], column: dict[str, Any]) -> bool:
    accepted = set(field.get("accepted_types") or ())
    return bool(accepted.intersection(column["types"]))


def _field_options(
    field: dict[str, Any], columns: dict[str, dict[str, Any]]
) -> dict[str, str]:
    """Return ``{label: column key}`` for one declared mapping field."""

    options: dict[str, str] = {}
    if not field.get("required"):
        options["Template default"] = ""

    def add(column_key: str) -> None:
        column = columns.get(column_key)
        if column is None or column_key in options.values():
            return
        if not _matches(field, column):
            return
        label = str(column["label"])
        suffix = 2
        while label in options:
            label = f"{column['label']} ({suffix})"
            suffix += 1
        options[label] = column_key

    for candidate in field.get("candidates") or ():
        if isinstance(candidate, str):
            add(candidate)
    default = field.get("default")
    if isinstance(default, str):
        add(default)
    for column in columns.values():
        add(column["key"])
    return options


def _requirement_is_satisfied(
    requirement: dict[str, Any], columns: dict[str, dict[str, Any]]
) -> bool:
    names = [
        *(str(item) for item in requirement.get("columns") or ()),
        *(str(item) for item in requirement.get("candidates") or ()),
    ]
    if not names:
        return True
    return any(name in columns for name in names)


def _is_supported(
    template: dict[str, Any], columns: dict[str, dict[str, Any]]
) -> bool:
    if template.get("data", {}).get("kind") != "frame":
        return False
    if template.get("recipe") not in {"template", "recipe"}:
        return False
    for requirement in template.get("data", {}).get("requirements") or ():
        if not isinstance(requirement, dict):
            continue
        if requirement.get("required") and not _requirement_is_satisfied(
            requirement, columns
        ):
            return False
    fields = template.get("mapping", {}).get("fields") or ()
    for field in fields:
        if not isinstance(field, dict):
            return False
        if field.get("cardinality", "one") != "one":
            return False
        if field.get("binding", "column") not in {"column", "column_or_value"}:
            return False
        if field.get("required") and not _field_options(field, columns):
            return False
    return True


def parse_catalog(payload: dict[str, Any]) -> dict[str, Any]:
    """Validate and filter an API template payload for the settings drawer."""

    if not isinstance(payload, dict):
        raise CatalogError("template catalog must be an object")
    templates_raw = payload.get("templates")
    if isinstance(templates_raw, dict):
        templates_raw = list(templates_raw.values())
    if not isinstance(templates_raw, list):
        raise CatalogError("template catalog is missing templates")
    columns = _columns(payload)
    templates: dict[str, dict[str, Any]] = {}
    for template in templates_raw:
        if not isinstance(template, dict) or not isinstance(template.get("key"), str):
            continue
        if _is_supported(template, columns):
            templates[template["key"]] = template
    if not templates:
        raise CatalogError("no supported chart templates were supplied")
    return {
        "schema": payload.get("schema"),
        "schema_version": payload.get("schema_version"),
        "engine_version": payload.get("engine_version"),
        "source": payload.get("source", "api"),
        "columns": columns,
        "templates": templates,
    }


def fallback_catalog() -> dict[str, Any]:
    """Return the minimal built-in catalog used when the API has no geofig."""

    return parse_catalog(
        {
            "schema": "geofig-engine/template-description",
            "schema_version": 1,
            "source": "fallback",
            "columns": [dict(column) for column in FALLBACK_COLUMNS],
            "templates": [FALLBACK_TEMPLATE],
        }
    )


def template_options(catalog: dict[str, Any]) -> dict[str, str]:
    """Return ``{label: template key}`` options for a Select widget."""

    options: dict[str, str] = {}
    for key, template in catalog["templates"].items():
        label = str(template.get("name") or key).replace("_", " ").title()
        suffix = 2
        while label in options:
            label = f"{label} ({suffix})"
            suffix += 1
        options[label] = key
    return options


def template_label(catalog: dict[str, Any], key: str) -> str:
    for label, option in template_options(catalog).items():
        if option == key:
            return label
    return key.replace("_", " ").title()


def mapping_fields(
    catalog: dict[str, Any], key: str, *, source: str = chart_sources.SOURCE_LEGACY
) -> list[dict[str, Any]]:
    template = catalog["templates"].get(key)
    if template is None:
        return []
    observation = source == chart_sources.SOURCE_OBSERVATION_RESULTS
    columns = _columns({"columns": list(RESULT_COLUMNS)}) if observation else catalog["columns"]
    fields: list[dict[str, Any]] = []
    for field in template.get("mapping", {}).get("fields") or ():
        if not isinstance(field, dict):
            continue
        options = _field_options(field, columns)
        if not options:
            continue
        if observation:
            # Distinguish observation-result fields from legacy logger columns.
            options = {
                (f"Observation \u00b7 {label}" if label != "Template default" else label): value
                for label, value in options.items()
            }
        fields.append(
            {
                "key": str(field["key"]),
                "label": str(field.get("label") or field["key"]),
                "required": bool(field.get("required")),
                "description": str(field.get("description") or ""),
                "options": options,
            }
        )
    return fields


def default_mapping(
    catalog: dict[str, Any],
    key: str,
    *,
    current: dict[str, Any] | None = None,
    source: str = chart_sources.SOURCE_LEGACY,
) -> dict[str, str]:
    """Build a usable mapping for a template, preserving compatible choices."""

    mapping: dict[str, str] = {}
    used: set[str] = set()
    for field in mapping_fields(catalog, key, source=source):
        field_key = field["key"]
        options = field["options"]
        candidate = (current or {}).get(field_key)
        if isinstance(candidate, str) and candidate in options.values():
            mapping[field_key] = candidate
            used.add(candidate)
            continue
        if not field["required"]:
            continue
        preferred = (
            _RESULT_PREFERRED_COLUMNS
            if source == chart_sources.SOURCE_OBSERVATION_RESULTS
            else _PREFERRED_COLUMNS
        ).get(field_key, ())
        choices = [column for column in preferred if column in options.values()]
        choices.extend(value for value in options.values() if value and value not in choices)
        value = next((column for column in choices if column not in used), "")
        if not value:
            value = next((column for column in choices if column), "")
        if value:
            mapping[field_key] = value
            used.add(value)
    return mapping


def setting_fields(catalog: dict[str, Any], key: str) -> list[dict[str, Any]]:
    """Return the template-specific setting fields declared by geofig.

    Today every shipped geofig template declares an empty ``settings.fields``
    list, so callers should show an empty state rather than inventing controls.
    """

    template = catalog["templates"].get(key)
    if template is None:
        return []
    fields: list[dict[str, Any]] = []
    for field in template.get("settings", {}).get("fields") or ():
        if not isinstance(field, dict) or not isinstance(field.get("key"), str):
            continue
        options = field.get("options") or ()
        if not isinstance(options, (list, tuple)):
            options = ()
        fields.append(
            {
                "key": field["key"],
                "label": str(field.get("label") or field["key"]),
                "default": field.get("default"),
                "options": list(options),
                "required": bool(field.get("required")),
                "description": str(field.get("description") or ""),
                "binding": str(field.get("binding") or "value"),
            }
        )
    return fields


__all__ = [
    "DEFAULT_TEMPLATE",
    "CatalogError",
    "default_mapping",
    "fallback_catalog",
    "mapping_fields",
    "parse_catalog",
    "setting_fields",
    "template_label",
    "template_options",
]
