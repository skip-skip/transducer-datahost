from __future__ import annotations

import pytest

from transducer_ingest.datasources.config import parse_source_config
from transducer_ingest.datasources.errors import ConfigError


def _graphql_raw():
    return {
        "version": 2,
        "source": {"id": "bermad", "name": "Bermad", "enabled": True, "api_name": "bermad"},
        "endpoint": {
            "api_name": "bermad",
            "protocol": "https",
            "connector": {"type": "http_pull", "engine": "python_httpx", "base_url": "https://api2.bermad.io", "path": "/graphql", "method": "POST"},
            "auth": {"type": "header_api_key", "token": "env:BERMAD_API_KEY", "params": {"header_name": "x-api-key"}},
            "request": {"body": {"query": "query X{ y { id } }", "variables": {"from": "{window.start}"}}},
            "response": {"format": "json"},
            "provenance": {"source_type": "vendor_cloud", "location_code": "p1", "default_timezone": "UTC"},
            "capabilities": [],
        },
        "transform": {
            "type": "json_records",
            "input": {"format": "json", "record_path": "data.y"},
            "identity": {"source_event_key": "e", "source_record_key": "r", "observation_key": "o"},
            "target": {"kind": "observation_result"},
            "mappings": [
                {"target": "observed_at", "source": {"field": "ts"}, "type": "timestamptz", "required": True},
                {"target": "location_code", "source": {"field": "id"}, "required": True},
                {"target": "parameter", "const": "p", "required": True},
                {"target": "unit", "const": "u", "required": True},
                {"target": "value", "source": {"field": "v"}, "type": "numeric", "required": True},
            ],
        },
    }


def test_json_http_pull_requires_json_transform():
    raw = _graphql_raw()
    raw["transform"]["type"] = "mace_webcomm_csv"
    raw["transform"]["input_schema"] = "mace_webcomm_csv_v1"
    with pytest.raises(ConfigError) as exc:
        parse_source_config(raw, path="bad.json")
    assert "json http_pull" in str(exc.value)


def test_json_http_pull_requires_mappings_or_fields():
    raw = _graphql_raw()
    raw["transform"]["mappings"] = []
    raw["transform"].pop("fields", None)
    with pytest.raises(ConfigError) as exc:
        parse_source_config(raw, path="bad.json")
    assert "transform.mappings" in str(exc.value)


def test_http_pull_body_requires_body_method():
    raw = _graphql_raw()
    raw["endpoint"]["connector"]["method"] = "GET"
    with pytest.raises(ConfigError) as exc:
        parse_source_config(raw, path="bad.json")
    assert "request body" in str(exc.value).lower()


def test_http_pull_body_must_be_json_compatible():
    raw = _graphql_raw()
    raw["endpoint"]["request"]["body"] = object()
    with pytest.raises(ConfigError) as exc:
        parse_source_config(raw, path="bad.json")
    assert "endpoint.request.body" in str(exc.value)


def test_tabular_mapping_is_runnable_transform_type():
    raw = _graphql_raw()
    raw["transform"]["type"] = "tabular_mapping"
    raw["transform"]["input_schema"] = "tabular_mapping_v1"
    cfg = parse_source_config(raw, path="ok.json")
    assert cfg.transform.type == "tabular_mapping"
