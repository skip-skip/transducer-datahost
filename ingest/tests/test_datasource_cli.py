from __future__ import annotations

import json
from pathlib import Path

from transducer_ingest.datasources.cli import list_sources, validate_sources


def _mace_config() -> dict:
    return {
        "version": 1,
        "source": {"id": "mace-1", "name": "MACE 1", "enabled": True},
        "endpoint": {
            "connector": {
                "type": "http_pull",
                "engine": "python_httpx",
                "base_url": "https://data.macemeters.com",
            },
            "auth": {
                "type": "basic",
                "username": "env:MACE_USERNAME",
                "password": "env:MACE_SITE_DOWNLOAD_KEY",
            },
            "request": {"params": {}},
            "response": {"format": "csv"},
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
            "identity": {"source_event_key": "a", "source_record_key": "b", "observation_key": "c"},
            "target": {"kind": "observation_result"},
            "fields": [{"target": "value", "from": {"column": "Level"}}],
        },
    }


def test_cli_list_and_validate(tmp_path: Path, monkeypatch) -> None:
    cfg = tmp_path / "mace.json"
    cfg.write_text(json.dumps(_mace_config()), encoding="utf-8")

    rows = list_sources(tmp_path)
    assert rows[0]["id"] == "mace-1"
    assert rows[0]["connector"] == "http_pull"

    monkeypatch.setenv("MACE_USERNAME", "user")
    monkeypatch.delenv("MACE_SITE_DOWNLOAD_KEY", raising=False)
    result = validate_sources(tmp_path, resolve_secrets=True)
    assert result["ok"] is False
    text = json.dumps(result)
    assert "MACE_SITE_DOWNLOAD_KEY" in text
    assert "super-secret" not in text


def test_validate_without_secret_resolution(tmp_path: Path) -> None:
    cfg = tmp_path / "mace.json"
    cfg.write_text(json.dumps(_mace_config()), encoding="utf-8")
    result = validate_sources(tmp_path, resolve_secrets=False)
    assert result["ok"] is True
