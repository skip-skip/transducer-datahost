from __future__ import annotations

import copy

import pytest

from transducer_ingest.datasources.config import parse_source_config, resolve_source_config
from transducer_ingest.datasources.errors import ConfigError


def _template() -> dict:
    return {
        "version": 2,
        "source": {
            "id": "mace-template",
            "name": "MACE WebComm Template",
            "kind": "template",
            "enabled": True,
            "api_name": "MACE WebComm",
            "tags": {"vendor": "mace"},
        },
        "endpoint": {
            "api_name": "MACE WebComm",
            "protocol": "http",
            "connector": {
                "type": "http_pull",
                "engine": "python_httpx",
                "base_url": "https://data.macemeters.com",
                "path": "/download",
                "method": "GET",
            },
            "auth": {"type": "basic"},
            "credential_schema": {
                "type": "basic",
                "required_fields": ["username", "password"],
                "fields": {
                    "username": {"label": "Username", "secret": False},
                    "password": {"label": "Download key", "secret": True},
                },
            },
            "request": {"params": {"start-date": "{cursor.last}"}},
            "response": {"format": "csv", "expect": {"success_status": 200}},
            "cursor": {"type": "timestamp", "field": "timestamp_iso"},
            "provenance": {"source_type": "vendor_cloud", "default_timezone": "Australia/Brisbane"},
            "capabilities": [
                {"id": "download_csv", "kind": "pull_window", "enabled": True, "request_defaults": {}, "maps_to": "readings"}
            ],
        },
        "transform": {
            "type": "mace_webcomm_csv",
            "input_schema": "mace_csv_v1",
            "input": {"format": "csv"},
            "target": {"kind": "observation_result"},
            "identity": {
                "observation_key_template": "{source_id}:{location_code}:{parameter}:{observed_at}",
                "source_record_key_template": "{source_id}:{location_code}:{observed_at}:{parameter}",
            },
            "timezone": "Australia/Brisbane",
            "mappings": [
                {"source": {"field": "Date/Time"}, "target": "observed_at", "transform": "timestamp", "required": True},
                {"source": {"field": "Value"}, "target": "value", "transform": "float", "required": True},
                {"const": "water_level", "target": "parameter"},
                {"const": "m", "target": "unit"},
                {"const": "site-a", "target": "location_code"},
            ],
        },
    }


def _instance() -> dict:
    return {
        "version": 2,
        "source": {
            "id": "mace-site-a",
            "name": "MACE Site A",
            "kind": "instance",
            "template_id": "mace-template",
            "enabled": True,
            "tags": {"site": "A"},
        },
        "instance_bindings": {
            "username": "env:MACE_SITE_A_USERNAME",
            "password": "env:MACE_SITE_A_KEY",
        },
        "instance_overrides": {
            "endpoint": {
                "request": {"params": {"start-date": "{cursor.last}", "site": "A"}},
                "provenance": {"location_id": "site-a"},
            }
        },
    }


def test_template_parses_without_secret_values():
    cfg = parse_source_config(_template(), path="tpl")
    assert cfg.kind == "template"
    assert cfg.template_id is None
    assert cfg.endpoint.auth.type == "basic"
    # no runtime secret refs required for template
    assert cfg.endpoint.auth.username is None
    assert cfg.endpoint.auth.password is None
    assert cfg.endpoint.credential_schema is not None
    assert "password" in cfg.endpoint.credential_schema.required_fields


def test_template_requires_credential_schema_for_auth():
    raw = _template()
    raw["endpoint"].pop("credential_schema")
    with pytest.raises(ConfigError) as exc:
        parse_source_config(raw, path="tpl")
    assert "credential_schema" in str(exc.value)


def test_instance_resolves_template_bindings_and_overrides(monkeypatch):
    resolved = resolve_source_config(_instance(), path="inst", template=_template())
    cfg = parse_source_config(_instance(), path="inst", template=_template())
    assert cfg.kind == "instance"
    assert cfg.template_id == "mace-template"
    assert cfg.id == "mace-site-a"
    assert cfg.api_name == "MACE WebComm"
    # merged tags (template + instance)
    assert cfg.tags["vendor"] == "mace"
    assert cfg.tags["site"] == "A"
    # bindings applied
    assert cfg.endpoint.auth.username is not None
    assert cfg.endpoint.auth.username.provider == "env"
    assert cfg.endpoint.auth.username.name == "MACE_SITE_A_USERNAME"
    # override applied
    assert resolved["endpoint"]["request"]["params"]["site"] == "A"
    assert resolved["endpoint"]["provenance"]["location_id"] == "site-a"
    # template transform preserved
    assert cfg.transform.type == "mace_webcomm_csv"


def test_instance_missing_template_reference_fails():
    with pytest.raises(ConfigError) as exc:
        parse_source_config(_instance(), path="inst")
    assert "template_id" in str(exc.value)


def test_instance_rejects_disabled_template():
    raw = _template()
    raw["source"]["enabled"] = False
    with pytest.raises(ConfigError) as exc:
        parse_source_config(_instance(), path="inst", template=raw)
    assert "disabled" in str(exc.value).lower()


def test_instance_missing_required_binding_fails():
    raw = _instance()
    raw["instance_bindings"] = {"username": "env:MACE_SITE_A_USERNAME"}  # missing password
    with pytest.raises(ConfigError) as exc:
        parse_source_config(raw, path="inst", template=_template())
    assert "password" in str(exc.value)


def test_template_cannot_have_template_id():
    raw = _template()
    raw["source"]["template_id"] = "other"
    with pytest.raises(ConfigError) as exc:
        parse_source_config(raw, path="tpl")
    assert "template_id" in str(exc.value)


def test_require_runnable_rejects_template():
    with pytest.raises(ConfigError) as exc:
        parse_source_config(_template(), path="tpl", require_runnable=True)
    assert "not runnable" in str(exc.value)


def test_legacy_instance_config_still_parses():
    # existing v2-style instance (no kind/template fields) remains valid
    raw = {
        "version": 2,
        "source": {"id": "mace-legacy", "name": "MACE Legacy", "enabled": True, "api_name": "MACE"},
        "endpoint": {
            "api_name": "MACE",
            "protocol": "http",
            "connector": {"type": "http_pull", "engine": "python_httpx", "base_url": "https://example.test", "path": "/d", "method": "GET"},
            "auth": {"type": "basic", "username": "env:U", "password": "env:P"},
            "request": {},
            "response": {"format": "csv"},
            "cursor": {"type": "none"},
            "provenance": {"source_type": "vendor_cloud", "default_timezone": "America/New_York"},
            "capabilities": [{"id": "download_csv", "kind": "pull_window", "enabled": True, "maps_to": "readings"}],
        },
        "transform": {
            "type": "mace_webcomm_csv",
            "input_schema": "mace_csv_v1",
            "input": {"format": "csv"},
            "target": {"kind": "observation_result"},
            "identity": {
                "observation_key_template": "{source_id}:{location_code}:{parameter}:{observed_at}",
                "source_record_key_template": "{source_id}:{location_code}:{observed_at}:{parameter}",
            },
            "mappings": [
                {"source": {"field": "Date/Time"}, "target": "observed_at", "transform": "timestamp", "required": True},
                {"source": {"field": "Value"}, "target": "value", "transform": "float", "required": True},
                {"const": "water_level", "target": "parameter"},
                {"const": "m", "target": "unit"},
                {"const": "legacy", "target": "location_code"},
            ],
        },
    }
    cfg = parse_source_config(raw, path="legacy")
    assert cfg.kind == "instance"
    assert cfg.template_id is None
    assert cfg.endpoint.auth.username.name == "U"
