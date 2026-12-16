from __future__ import annotations

import pytest

from transducer_ingest.datasources.errors import ConfigError
from transducer_ingest.datasources.runner import _resolve_runtime_source


def test_runner_rejects_template_source_dict_without_conn():
    cfg = {
        "version": 2,
        "source": {"id": "tpl1", "name": "Template", "kind": "template", "api_name": "MACE"},
        "endpoint": {
            "api_name": "MACE",
            "protocol": "http",
            "connector": {"type": "http_pull", "engine": "python_httpx", "base_url": "https://example.test", "path": "/d", "method": "GET"},
            "auth": {"type": "basic"},
            "credential_schema": {"type": "basic", "required_fields": ["username", "password"]},
            "request": {},
            "response": {"format": "csv"},
            "cursor": {"type": "none"},
            "provenance": {"source_type": "vendor_cloud", "default_timezone": "UTC"},
            "capabilities": [{"id": "download_csv", "kind": "pull_window", "enabled": True}],
        },
        "transform": {
            "type": "mace_webcomm_csv",
            "input": {"format": "csv"},
            "target": {"kind": "observation_result"},
            "mappings": [
                {"source": {"field": "Date/Time"}, "target": "observed_at", "transform": "timestamp", "required": True},
                {"source": {"field": "Value"}, "target": "value", "transform": "float", "required": True},
                {"const": "water_level", "target": "parameter"},
                {"const": "m", "target": "unit"},
                {"const": "loc1", "target": "location_code"},
            ],
        },
    }
    with pytest.raises(ConfigError) as exc:
        _resolve_runtime_source(cfg, conn=None, require_runnable=True)
    assert "not runnable" in str(exc.value).lower()
