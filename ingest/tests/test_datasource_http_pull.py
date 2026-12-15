from __future__ import annotations

import httpx

from transducer_ingest.datasources.config import load_source_config
from transducer_ingest.datasources.connectors.http_pull import HttpPullConnector, save_raw_artifact


def _write_mace_config(tmp_path):
    p = tmp_path / "mace.yaml"
    p.write_text(
        """
version: 1
source:
  id: mace-test
  name: MACE Test
  enabled: true
endpoint:
  connector:
    type: http_pull
    engine: python_httpx
    base_url: https://data.macemeters.com
    path: /download
    method: GET
    timeout_s: 5
    retry:
      max_attempts: 2
      backoff_s: 0
      retry_on: [429, 500]
  auth:
    type: basic
    username: env:MACE_USERNAME
    password: env:MACE_SITE_DOWNLOAD_KEY
  request:
    params:
      start-date: "{cursor.last_observed_at}"
      end-date: "{window.end}"
  response:
    format: csv
    expect:
      success_status: 200
      empty_status: 204
  cursor:
    type: timestamp
    key: mace-test
  provenance:
    source_type: instrument_continuous
    location_code: SC-2560
    default_timezone: America/New_York
transform:
  type: mace_webcomm_csv
  target:
    kind: observation_result
  identity:
    source_record_key: "{source.id}:{row.timestamp_utc}:{row.channel}"
""",
        encoding="utf-8",
    )
    return p


def test_http_pull_builds_basic_auth_and_window_params(monkeypatch, tmp_path):
    monkeypatch.setenv("MACE_USERNAME", "user1")
    monkeypatch.setenv("MACE_SITE_DOWNLOAD_KEY", "secret-key")
    source = load_source_config(_write_mace_config(tmp_path))

    seen = {}

    def handler(request: httpx.Request):
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(200, text="!Site,SC-2560\nDateTime,Level\n2026/04/10 12:00:00,1.23\n")

    connector = HttpPullConnector(transport=httpx.MockTransport(handler))
    batch = connector.fetch(
        source,
        runtime={
            "window": {"start": "2026-04-10T00:00:00-04:00", "end": "2026-04-10T23:59:59-04:00"}
        },
    )

    assert batch.status_code == 200
    assert seen["auth"].startswith("Basic ")
    # ensure secret not present in request metadata
    assert "authorization" not in {k.lower() for k in batch.request["headers"].keys()}
    assert "start-date=2026-04-10T00%3A00%3A00-04%3A00" in seen["url"]
    assert "end-date=2026-04-10T23%3A59%3A59-04%3A00" in seen["url"]


def test_http_pull_handles_204_as_empty_success(monkeypatch, tmp_path):
    monkeypatch.setenv("MACE_USERNAME", "user1")
    monkeypatch.setenv("MACE_SITE_DOWNLOAD_KEY", "secret-key")
    source = load_source_config(_write_mace_config(tmp_path))

    connector = HttpPullConnector(transport=httpx.MockTransport(lambda r: httpx.Response(204)))
    batch = connector.fetch(
        source, runtime={"window": {"start": "2026-04-10T00:00:00Z", "end": "2026-04-10T01:00:00Z"}}
    )

    assert batch.status_code == 204
    assert batch.payload_bytes == b""
    assert batch.metadata["byte_size"] == 0


def test_http_pull_retries_transient_500_then_succeeds(monkeypatch, tmp_path):
    monkeypatch.setenv("MACE_USERNAME", "user1")
    monkeypatch.setenv("MACE_SITE_DOWNLOAD_KEY", "secret-key")
    source = load_source_config(_write_mace_config(tmp_path))

    calls = {"n": 0}

    def handler(request: httpx.Request):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(500, text="server error")
        return httpx.Response(200, text="DateTime,Level\n2026/04/10 12:00:00,1.23\n")

    connector = HttpPullConnector(transport=httpx.MockTransport(handler))
    batch = connector.fetch(source, runtime={})

    assert calls["n"] == 2
    assert batch.status_code == 200


def test_http_pull_401_is_actionable_and_redacted(monkeypatch, tmp_path):
    monkeypatch.setenv("MACE_USERNAME", "user1")
    monkeypatch.setenv("MACE_SITE_DOWNLOAD_KEY", "super-secret")
    source = load_source_config(_write_mace_config(tmp_path))
    connector = HttpPullConnector(
        transport=httpx.MockTransport(lambda r: httpx.Response(401, text="bad creds"))
    )

    try:
        connector.fetch(source, runtime={})
    except Exception as exc:
        msg = str(exc)
        assert "401" in msg
        assert "credential" in msg.lower()
        assert "super-secret" not in msg
    else:
        raise AssertionError("expected error")


def test_save_raw_artifact_writes_bytes(monkeypatch, tmp_path):
    monkeypatch.setenv("MACE_USERNAME", "user1")
    monkeypatch.setenv("MACE_SITE_DOWNLOAD_KEY", "secret-key")
    source = load_source_config(_write_mace_config(tmp_path))
    connector = HttpPullConnector(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(
                200,
                text="DateTime,Level\n2026/04/10 12:00:00,1.23\n",
                headers={"content-type": "text/csv"},
            )
        )
    )
    batch = connector.fetch(source, runtime={})
    path = save_raw_artifact(batch, tmp_path / "artifacts")
    assert path.exists()
    assert path.read_bytes() == batch.payload_bytes
