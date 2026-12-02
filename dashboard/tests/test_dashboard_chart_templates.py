from typing import Any

import pytest

from transducer_dashboard import chart_templates


def catalog_payload() -> dict[str, Any]:
    columns = [dict(column) for column in chart_templates.FALLBACK_COLUMNS]
    columns.extend(
        [
            {"key": "min_value", "label": "Minimum", "types": ["number"]},
            {"key": "n", "label": "Count", "types": ["number"]},
        ]
    )
    timeseries = {
        **chart_templates.FALLBACK_TEMPLATE,
        "source": "declared",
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
                    "accepted_types": ["datetime", "number"],
                    "candidates": [],
                    "description": "Time column.",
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
                    "key": "size",
                    "label": "Size",
                    "required": False,
                    "default": None,
                    "binding": "column_or_value",
                    "cardinality": "one",
                    "accepted_types": ["number"],
                    "candidates": ["n"],
                    "description": "Marker size.",
                },
            ],
        },
        "settings": {
            "fields": [
                {
                    "key": "line_width",
                    "label": "Line width",
                    "default": 2.0,
                    "binding": "value",
                    "options": [],
                    "required": False,
                    "description": "Width of the drawn line.",
                },
                {
                    "key": "color_scale",
                    "label": "Color scale",
                    "default": "linear",
                    "binding": "value",
                    "options": ["linear", "log"],
                    "required": False,
                    "description": "",
                },
            ]
        },
    }
    linkage = {
        "key": "dendrogram",
        "name": "dendrogram",
        "recipe": "template",
        "data": {"kind": "linkage_matrix", "requirements": []},
        "mapping": {"fields": []},
    }
    return {
        "schema": "geofig-engine/template-description",
        "schema_version": 1,
        "engine_version": "0.6.0",
        "templates": [timeseries, linkage],
        "columns": columns,
    }


def test_parse_catalog_keeps_frame_templates_and_adds_columns() -> None:
    catalog = chart_templates.parse_catalog(catalog_payload())

    assert catalog["engine_version"] == "0.6.0"
    assert list(catalog["templates"]) == ["timeseries"]
    assert "min_value" in catalog["columns"]
    assert catalog["source"] == "api"


def test_parse_catalog_rejects_a_payload_without_supported_templates() -> None:
    payload = catalog_payload()
    payload["templates"] = []

    with pytest.raises(chart_templates.CatalogError, match="no supported"):
        chart_templates.parse_catalog(payload)


def test_mapping_fields_come_from_the_template_description() -> None:
    catalog = chart_templates.parse_catalog(catalog_payload())
    fields = {
        field["key"]: field for field in chart_templates.mapping_fields(catalog, "timeseries")
    }

    assert list(fields) == ["x", "y", "size"]
    assert fields["x"]["required"] is True
    assert list(fields["x"]["options"].values()) == [
        "ts",
        "ts_utc",
        "value",
        "min_value",
        "n",
    ]
    assert list(fields["size"]["options"].items())[0] == ("Template default", "")
    assert list(fields["size"]["options"].values())[1:] == ["n", "value", "min_value"]


def test_default_mapping_preserves_compatible_choices_and_omits_optionals() -> None:
    catalog = chart_templates.parse_catalog(catalog_payload())

    mapping = chart_templates.default_mapping(
        catalog, "timeseries", current={"x": "ts_utc", "y": "value", "size": "n"}
    )

    assert mapping == {"x": "ts_utc", "y": "value", "size": "n"}


def test_default_mapping_fills_required_fields_without_reusing_a_column() -> None:
    catalog = chart_templates.parse_catalog(catalog_payload())

    mapping = chart_templates.default_mapping(catalog, "timeseries")

    assert mapping["x"] == "ts"
    assert mapping["y"] == "value"
    assert "size" not in mapping


def test_setting_fields_come_from_the_template_description() -> None:
    catalog = chart_templates.parse_catalog(catalog_payload())

    fields = chart_templates.setting_fields(catalog, "timeseries")

    assert [field["key"] for field in fields] == ["line_width", "color_scale"]
    assert fields[0]["default"] == 2.0
    assert fields[0]["binding"] == "value"
    assert fields[1]["options"] == ["linear", "log"]
    assert chart_templates.setting_fields(catalog, "missing") == []


def test_fallback_catalog_stays_available_without_api_metadata() -> None:
    catalog = chart_templates.fallback_catalog()

    assert catalog["source"] == "fallback"
    assert list(catalog["templates"]) == ["timeseries"]
    assert chart_templates.template_options(catalog) == {"Timeseries": "timeseries"}
    assert chart_templates.setting_fields(catalog, "timeseries") == []
    assert list(chart_templates.mapping_fields(catalog, "timeseries"))[0][
        "options"
    ] == {"Time (site local)": "ts", "Time (UTC)": "ts_utc"}
