from __future__ import annotations

import copy
from pathlib import Path

import pytest

import json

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
            "metadata": {
                "instance_form": {
                    "fields": [
                        {"key": "config_id", "label": "Instance ID", "type": "text", "required": True, "target": {"kind": "source", "path": "config_id"}},
                        {"key": "name", "label": "Instance name", "type": "text", "required": True, "target": {"kind": "source", "path": "name"}},
                        {"key": "enabled", "label": "Enabled", "type": "boolean", "required": False, "target": {"kind": "source", "path": "enabled"}},
                        {"key": "tags", "label": "Tags", "type": "tags", "required": False, "target": {"kind": "source", "path": "tags"}},
                        {"key": "username", "label": "Username", "type": "secret_ref", "required": True, "target": {"kind": "binding", "path": "username"}},
                        {"key": "password", "label": "Password", "type": "secret_ref", "required": True, "target": {"kind": "binding", "path": "password"}},
                        {"key": "location_code", "label": "Location code", "type": "text", "required": True, "target": {"kind": "override", "path": "endpoint.provenance.location_code"}},
                    ]
                }
            },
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
                "provenance": {"location_code": "site-a"},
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
    assert resolved["endpoint"]["provenance"]["location_code"] == "site-a"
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


def test_template_requires_instance_form_when_marked_required():
    raw = _template()
    raw["source"]["metadata"].pop("instance_form")
    raw["source"]["metadata"]["require_instance_form"] = True
    with pytest.raises(ConfigError) as exc:
        parse_source_config(raw, path="tpl")
    assert "instance_form" in str(exc.value)


def test_template_instance_form_must_cover_credential_schema_fields():
    raw = _template()
    # remove password binding field
    raw["source"]["metadata"]["instance_form"]["fields"] = [f for f in raw["source"]["metadata"]["instance_form"]["fields"] if f["key"] != "password"]
    with pytest.raises(ConfigError) as exc:
        parse_source_config(raw, path="tpl")
    assert "password" in str(exc.value)


def test_instance_missing_required_override_field_from_template_fails():
    raw = _instance()
    raw["instance_overrides"]["endpoint"]["provenance"].pop("location_code")
    with pytest.raises(ConfigError) as exc:
        parse_source_config(raw, path="inst", template=_template())
    assert "location_code" in str(exc.value)


def _extract_seed_json_blocks(sql_text: str) -> list[dict]:
    import re
    blocks = re.findall(r"\$json\$\s*(\{.*?\})\s*\$json\$::jsonb", sql_text, flags=re.S)
    return [json.loads(b) for b in blocks]


def _seed_records_from_sql(path: str):
    sql = Path(path).read_text(encoding="utf-8")
    blocks = _extract_seed_json_blocks(sql)
    # values order per record: endpoint_config, transform_config, metadata
    assert len(blocks) == 6
    mace = {"endpoint": blocks[0], "transform": blocks[1], "metadata": blocks[2]}
    sol = {"endpoint": blocks[3], "transform": blocks[4], "metadata": blocks[5]}
    return mace, sol


def test_seeded_builtin_templates_validate_and_require_connection_fields():
    mace_raw, sol_raw = _seed_records_from_sql("db/migrations/0009_seed_datasource_templates.sql")

    mace = {
        "version": 2,
        "source": {
            "id": "tpl-mace-webcomm",
            "name": "MACE WebComm",
            "kind": "template",
            "enabled": True,
            "api_name": "mace_webcomm",
            "metadata": mace_raw["metadata"],
        },
        "endpoint": mace_raw["endpoint"],
        "transform": mace_raw["transform"],
        "metadata": mace_raw["metadata"],
    }
    sol = {
        "version": 2,
        "source": {
            "id": "tpl-solsat-rdiws",
            "name": "SolSat 5 / ROM RDIws",
            "kind": "template",
            "enabled": True,
            "api_name": "solsat_rdiws",
            "metadata": sol_raw["metadata"],
        },
        "endpoint": sol_raw["endpoint"],
        "transform": sol_raw["transform"],
        "metadata": sol_raw["metadata"],
    }

    mace_cfg = parse_source_config(mace, path="seed:mace")
    assert mace_cfg.kind == "template"
    assert mace_cfg.endpoint.credential_schema is not None
    assert mace_cfg.endpoint.credential_schema.required_fields == ("username", "password")
    mace_form = (mace_cfg.metadata or {}).get("instance_form") or {}
    mace_keys = {(f.get("target", {}).get("kind"), f.get("target", {}).get("path")) for f in mace_form.get("fields", [])}
    assert ("binding", "username") in mace_keys
    assert ("binding", "password") in mace_keys
    assert ("override", "endpoint.provenance.location_code") in mace_keys

    sol_cfg = parse_source_config(sol, path="seed:solsat")
    assert sol_cfg.kind == "template"
    assert sol_cfg.endpoint.credential_schema is not None
    assert sol_cfg.endpoint.credential_schema.required_fields == ("UserID", "Password")
    sol_form = (sol_cfg.metadata or {}).get("instance_form") or {}
    sol_keys = {(f.get("target", {}).get("kind"), f.get("target", {}).get("path")) for f in sol_form.get("fields", [])}
    assert ("binding", "UserID") in sol_keys
    assert ("binding", "Password") in sol_keys
    assert ("override", "endpoint.request.args.UnitIdent") in sol_keys
    # side-effectful op must not be default-enabled
    caps = {c.id: c for c in sol_cfg.endpoint.capabilities}
    assert caps["get_queued_data"].enabled is False
    assert caps["get_queued_data"].side_effects is True
    assert caps["get_unit_data_window"].enabled is True


def test_seed_sql_matches_fresh_init():
    mig = Path("db/migrations/0009_seed_datasource_templates.sql").read_text(encoding="utf-8")
    init = Path("db/init/12_seed_datasource_templates.sql").read_text(encoding="utf-8")
    assert mig == init
    assert "ON CONFLICT (config_id) DO NOTHING" in mig
