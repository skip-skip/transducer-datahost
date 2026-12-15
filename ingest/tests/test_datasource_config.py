from __future__ import annotations

import json
from pathlib import Path

import pytest

from transducer_ingest.datasources.config import load_source_config, load_source_configs
from transducer_ingest.datasources.errors import ConfigError, SecretResolutionError
from transducer_ingest.datasources.secrets import SecretResolver, parse_secret_ref


def _write(path: Path, data: dict) -> Path:
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def _base_config() -> dict:
    return {
        "version": 1,
        "source": {"id": "mace-1", "name": "MACE 1", "enabled": True},
        "endpoint": {
            "connector": {
                "type": "http_pull",
                "engine": "python_httpx",
                "base_url": "https://data.macemeters.com",
                "path": "/download",
                "method": "GET",
            },
            "auth": {
                "type": "basic",
                "username": "env:MACE_USERNAME",
                "password": "env:MACE_SITE_DOWNLOAD_KEY",
            },
            "request": {"params": {"start-date": "{cursor.last}"}},
            "response": {"format": "csv", "expect": {"success_status": 200}},
            "cursor": {"type": "timestamp", "key": "mace-1"},
            "provenance": {
                "source_type": "instrument_continuous",
                "location_code": "SC-2560",
                "default_timezone": "America/New_York",
            },
        },
        "transform": {
            "type": "mace_webcomm_csv",
            "input": {"format": "csv"},
            "identity": {
                "source_event_key": "mace:{source.id}:{window.start}",
                "source_record_key": "mace:{row.ts}",
                "observation_key": "mace:{row.ts}",
            },
            "target": {"kind": "observation_result"},
            "fields": [
                {"target": "observed_at", "from": {"column": "DateTime"}, "parse": "datetime"},
                {"target": "value", "from": {"column": "Level"}, "parse": "float"},
            ],
        },
    }


def _base_v2_config() -> dict:
    return {
        "version": 2,
        "source": {
            "id": "mace-2",
            "name": "MACE 2",
            "api_name": "mace_webcomm",
            "enabled": True,
            "owner": "ops",
            "tags": {"vendor": "mace"},
        },
        "endpoint": {
            "api_name": "mace_webcomm",
            "protocol": "https",
            "connector": {
                "type": "http_pull",
                "engine": "python_httpx",
                "base_url": "https://data.macemeters.com",
                "path": "/download",
                "method": "GET",
            },
            "auth": {
                "type": "basic",
                "username": "env:MACE_USERNAME",
                "password": "env:MACE_SITE_DOWNLOAD_KEY",
            },
            "credential_schema": {"type": "basic", "required_fields": ["username", "password"]},
            "capabilities": [
                {
                    "id": "download_window",
                    "kind": "pull_window",
                    "operation": "GET /download",
                    "method": "GET",
                    "path": "/download",
                    "params_schema": {"start-date": {"type": "datetime", "required": True}},
                    "side_effects": False,
                    "replayable": True,
                }
            ],
            "request": {"params": {"start-date": "{cursor.last}"}},
            "response": {"format": "csv", "expect": {"success_status": 200}},
            "cursor": {"type": "timestamp", "key": "mace-2"},
            "provenance": {
                "source_type": "instrument_continuous",
                "location_code": "SC-2560",
                "default_timezone": "America/New_York",
            },
        },
        "transform": {
            "type": "mace_webcomm_csv",
            "input_schema": "mace_webcomm_csv_v1",
            "input": {"format": "csv"},
            "identity": {
                "source_event_key": "mace:{source.id}:{window.start}",
                "source_record_key": "mace:{row.ts}",
                "observation_key": "mace:{row.ts}",
            },
            "target": {"kind": "observation_result"},
            "mappings": [
                {"target": "observed_at", "source": {"column": "DateTime"}, "transform": "datetime", "type": "timestamptz", "required": True},
                {"target": "location_code", "const": "SC-2560", "required": True},
                {"target": "parameter", "const": "LEVEL", "required": True},
                {"target": "unit", "const": "m", "required": True},
                {"target": "value", "source": {"column": "Level"}, "transform": "float", "type": "numeric", "required": True},
            ],
            "fields": [
                {"target": "observed_at", "from": {"column": "DateTime"}, "parse": "datetime"},
                {"target": "value", "from": {"column": "Level"}, "parse": "float"},
            ],
        },
    }


def test_load_source_config_valid_json(tmp_path: Path) -> None:
    cfg = load_source_config(_write(tmp_path / "mace.json", _base_config()))
    assert cfg.id == "mace-1"
    assert cfg.endpoint.connector.type == "http_pull"
    assert cfg.endpoint.auth.username is not None
    assert cfg.endpoint.auth.username.provider == "env"
    assert cfg.endpoint.auth.username.name == "MACE_USERNAME"
    assert str(cfg.endpoint.auth.username) == "env:***"


def test_load_source_config_v2_valid(tmp_path: Path) -> None:
    cfg = load_source_config(_write(tmp_path / "mace-v2.json", _base_v2_config()))
    assert cfg.version == 2
    assert cfg.api_name == "mace_webcomm"
    assert cfg.endpoint.protocol == "https"
    assert cfg.endpoint.capabilities[0].id == "download_window"
    assert cfg.endpoint.credential_schema is not None
    assert cfg.transform.input_schema == "mace_webcomm_csv_v1"
    assert {m.target for m in cfg.transform.mappings} >= {"observed_at", "value"}


def test_load_source_configs_discovers_json_and_yaml(tmp_path: Path) -> None:
    _write(tmp_path / "a.json", _base_config())
    b = tmp_path / "b.yaml"
    b.write_text(
        """
version: 1
source: {id: solsat-1, name: SolSat 1, enabled: false}
endpoint:
  connector: {type: soap_wsdl, engine: python_zeep, base_url: https://www.romcomm.net/romrdi/ROMws.asmx}
  auth:
    type: soap_args
    args:
      UserID: env:SOLINST_USER_ID
      Password: env:SOLINST_PASSWORD
  request: {operation: GetUnitData, args: {UnitIdent: X}}
  response: {format: soap_datatable}
  cursor: {type: timestamp, key: solsat-1}
  provenance:
    source_type: instrument_continuous
    location_code: SOLSAT-EXAMPLE
    default_timezone: UTC
transform:
  type: soap_datatable
  input: {format: xml_datatable}
  identity: {source_event_key: a, source_record_key: b, observation_key: c}
  target: {kind: observation_result}
  fields: [{target: observed_at, from: {field: UTC_Date}}]
""".strip(),
        encoding="utf-8",
    )
    try:
        configs = load_source_configs(tmp_path)
    except ConfigError as exc:
        if "PyYAML" in str(exc):
            pytest.skip("PyYAML not installed in test environment")
        raise
    assert [c.id for c in configs] == ["mace-1", "solsat-1"]


def test_invalid_connector_type_rejected(tmp_path: Path) -> None:
    data = _base_config()
    data["endpoint"]["connector"]["type"] = "ftp_pull"
    with pytest.raises(ConfigError) as exc:
        load_source_config(_write(tmp_path / "bad.json", data))
    assert "endpoint.connector.type" in str(exc.value)


def test_missing_basic_auth_secret_ref_rejected(tmp_path: Path) -> None:
    data = _base_config()
    del data["endpoint"]["auth"]["password"]
    with pytest.raises(ConfigError) as exc:
        load_source_config(_write(tmp_path / "bad.json", data))
    assert "endpoint.auth" in str(exc.value)


def test_invalid_secret_provider_rejected(tmp_path: Path) -> None:
    data = _base_config()
    data["endpoint"]["auth"]["password"] = "plaintext:secret"
    with pytest.raises(ConfigError) as exc:
        load_source_config(_write(tmp_path / "bad.json", data))
    assert "unknown secret provider" in str(exc.value)


def test_secret_resolution_and_redaction(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MACE_USERNAME", "user@example.com")
    monkeypatch.setenv("MACE_SITE_DOWNLOAD_KEY", "super-secret")
    resolver = SecretResolver(base_dir=tmp_path)
    ref = parse_secret_ref("env:MACE_SITE_DOWNLOAD_KEY", field="endpoint.auth.password")
    assert resolver.resolve(ref) == "super-secret"
    desc = resolver.describe(ref)
    assert desc["ref"] == "env:MACE_SITE_DOWNLOAD_KEY"
    assert "super-secret" not in json.dumps(desc)

    secret_file = tmp_path / "token.txt"
    secret_file.write_text("file-secret\n", encoding="utf-8")
    file_ref = parse_secret_ref(f"file:{secret_file.name}", field="endpoint.auth.token")
    assert resolver.resolve(file_ref) == "file-secret"


def test_missing_env_secret_raises_redacted_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MACE_MISSING", raising=False)
    resolver = SecretResolver()
    ref = parse_secret_ref("env:MACE_MISSING", field="endpoint.auth.password")
    with pytest.raises(SecretResolutionError) as exc:
        resolver.resolve(ref)
    msg = str(exc.value)
    assert "env:MACE_MISSING" in msg
    assert "not set" in msg


def test_credential_ref_is_accepted(tmp_path: Path) -> None:
    data = _base_config()
    data["endpoint"]["auth"] = {
        "type": "basic",
        "credential_ref": {"kind": "basic", "ref": "cred:mace-cred-1"},
    }
    cfg = load_source_config(_write(tmp_path / "cred.json", data))
    assert cfg.endpoint.auth.credential is not None
    assert cfg.endpoint.auth.credential.ref is not None
    assert cfg.endpoint.auth.credential.ref.provider == "cred"


def test_v2_rejects_bad_capability_kind(tmp_path: Path) -> None:
    data = _base_v2_config()
    data["endpoint"]["capabilities"][0]["kind"] = "magic_pull"
    with pytest.raises(ConfigError) as exc:
        load_source_config(_write(tmp_path / "bad-cap.json", data))
    assert "endpoint.capabilities[0].kind" in str(exc.value)


def test_v2_rejects_bad_mapping_target(tmp_path: Path) -> None:
    data = _base_v2_config()
    data["transform"]["mappings"][0]["target"] = "not_a_field"
    with pytest.raises(ConfigError) as exc:
        load_source_config(_write(tmp_path / "bad-map.json", data))
    assert "transform.mappings[0].target" in str(exc.value)


def test_v2_rejects_missing_credential_schema_field(tmp_path: Path) -> None:
    data = _base_v2_config()
    del data["endpoint"]["auth"]["password"]
    data["endpoint"]["auth"]["username"] = "env:MACE_USERNAME"
    # no password and no credential ref
    with pytest.raises(ConfigError) as exc:
        load_source_config(_write(tmp_path / "bad-auth.json", data))
    assert "endpoint.auth" in str(exc.value) or "password" in str(exc.value)


def test_v2_requires_api_name_and_protocol(tmp_path: Path) -> None:
    data = _base_v2_config()
    del data["endpoint"]["api_name"]
    del data["source"]["api_name"]
    with pytest.raises(ConfigError) as exc:
        load_source_config(_write(tmp_path / "bad-name.json", data))
    assert "api_name" in str(exc.value)
