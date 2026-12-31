from __future__ import annotations

import json

import httpx
import pytest

from transducer_ingest.datasources.config import load_source_config, parse_source_config
from transducer_ingest.datasources.connectors.http_pull import HttpPullConnector
from transducer_ingest.datasources.errors import ConfigError, DatasourceError
from transducer_ingest.datasources.models import (
    AuthConfig,
    ConnectorConfig,
    CursorConfig,
    EndpointConfig,
    ProvenanceConfig,
    RequestConfig,
    ResponseConfig,
    SchemaMapping,
    SourceConfig,
    TransformConfig,
)
from transducer_ingest.datasources.runtime import RawBatch
from transducer_ingest.datasources.transforms.json_records import JsonRecordsTransform
from transducer_ingest.datasources.runner import dry_run_source


def _graphql_source(*, with_secret_token: bool = True) -> SourceConfig:
    return SourceConfig(
        id="bermad-test",
        name="Bermad Test",
        enabled=True,
        endpoint=EndpointConfig(
            connector=ConnectorConfig(
                type="http_pull",
                engine="python_httpx",
                base_url="https://api2.example.test",
                path="/graphql",
                method="POST",
            ),
            auth=AuthConfig(type="header_api_key", token=None, params={"header_name": "x-api-key"}),
            request=RequestConfig(
                headers={"Content-Type": "application/json"},
                body={
                    "operationName": "getLogsWaterMeterTs",
                    "query": "query getLogsWaterMeterTs($from:String,$to:String,$pid:String!,$uid:String,$timeSlice:String){logsWaterMeterTs(from:$from,to:$to,pid:$pid,uid:$uid,timeSlice:$timeSlice){dateTime entityId sumAmount __typename}}",
                    "variables": {
                        "pid": "{window.project_id}",
                        "uid": "{window.user_id}",
                        "from": "{window.start}",
                        "to": "{window.end}",
                        "timeSlice": "1 days",
                    },
                },
            ),
            response=ResponseConfig(format="json"),
            cursor=CursorConfig(type="timestamp"),
            provenance=ProvenanceConfig(
                source_type="vendor_cloud", location_code="bermad-project", default_timezone="UTC"
            ),
            api_name="bermad",
            protocol="https",
        ),
        transform=TransformConfig(
            type="json_records",
            input={"record_path": "data.logsWaterMeterTs"},
            identity={
                "source_event_key": "bermad:{source.id}:{window.start}:{window.end}",
                "source_record_key": "bermad:{row.entityId}:{row.dateTime}:{row.__typename}",
                "observation_key": "bermad:{row.entityId}:sumAmount:{row.dateTime}",
            },
            target={"kind": "observation_result", "defaults": {"method_code": "api_pull"}},
            mappings=(
                SchemaMapping(target="observed_at", source={"field": "dateTime"}, type="timestamptz", required=True),
                SchemaMapping(target="location_code", source={"field": "entityId"}, required=True),
                SchemaMapping(target="parameter", const="water_meter_volume", required=True),
                SchemaMapping(target="unit", const="m3", required=True),
                SchemaMapping(target="value", source={"field": "sumAmount"}, type="numeric", required=True),
            ),
        ),
        version=2,
        api_name="bermad",
    )


def test_http_pull_posts_rendered_json_body_and_redacts_auth(monkeypatch):
    monkeypatch.setenv("BERMAD_API_KEY", "super-secret-key")
    source = _graphql_source()
    # inject token ref via config-style object by rebuilding auth with SecretRef through parse path would be heavy;
    # easier to set token on a copied model using parse of dict.
    raw = {
        "version": 2,
        "source": {"id": "bermad-test", "name": "Bermad Test", "enabled": True, "api_name": "bermad"},
        "endpoint": {
            "api_name": "bermad",
            "protocol": "https",
            "connector": {"type": "http_pull", "engine": "python_httpx", "base_url": "https://api2.example.test", "path": "/graphql", "method": "POST"},
            "auth": {"type": "header_api_key", "token": "env:BERMAD_API_KEY", "params": {"header_name": "x-api-key"}},
            "request": {
                "headers": {"Content-Type": "application/json"},
                "body": {
                    "operationName": "getLogsWaterMeterTs",
                    "query": "query getLogsWaterMeterTs($from:String,$to:String){ logsWaterMeterTs(from:$from,to:$to){ dateTime entityId sumAmount __typename } }",
                    "variables": {"from": "{window.start}", "to": "{window.end}", "pid": "{window.project_id}"},
                },
            },
            "response": {"format": "json", "expect": {"success_status": 200}},
            "cursor": {"type": "timestamp", "key": "bermad-test"},
            "provenance": {"source_type": "vendor_cloud", "location_code": "proj", "default_timezone": "UTC"},
            "capabilities": [],
        },
        "transform": {
            "type": "json_records",
            "input_schema": "graphql_json_v1",
            "input": {"format": "json", "record_path": "data.logsWaterMeterTs"},
            "identity": {
                "source_event_key": "bermad:{source.id}:{window.start}:{window.end}",
                "source_record_key": "bermad:{row.entityId}:{row.dateTime}",
                "observation_key": "bermad:{row.entityId}:sumAmount:{row.dateTime}",
            },
            "target": {"kind": "observation_result"},
            "mappings": [
                {"target": "observed_at", "source": {"field": "dateTime"}, "type": "timestamptz", "required": True},
                {"target": "location_code", "source": {"field": "entityId"}, "required": True},
                {"target": "parameter", "const": "water_meter_volume", "required": True},
                {"target": "unit", "const": "m3", "required": True},
                {"target": "value", "source": {"field": "sumAmount"}, "type": "numeric", "required": True},
            ],
        },
    }
    source = parse_source_config(raw, path="bermad.json")

    seen = {}

    def handler(request: httpx.Request):
        seen["method"] = request.method
        seen["url"] = str(request.url)
        seen["headers"] = dict(request.headers)
        seen["json"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(200, json={"data": {"logsWaterMeterTs": []}})

    connector = HttpPullConnector(transport=httpx.MockTransport(handler))
    batch = connector.fetch(source, runtime={"window": {"start": "2026-12-25", "end": "2026-12-31", "project_id": "P1"}})

    assert seen["method"] == "POST"
    assert seen["url"] == "https://api2.example.test/graphql"
    assert seen["headers"].get("x-api-key") == "super-secret-key"
    assert seen["json"]["variables"]["from"] == "2026-12-25"
    assert seen["json"]["variables"]["to"] == "2026-12-31"
    assert seen["json"]["variables"]["pid"] == "P1"
    assert batch.request["body"] == {"present": True, "type": "object", "keys": ["operationName", "query", "variables"]}
    # redacted metadata should not contain secret or variable values
    dumped = json.dumps(batch.request)
    assert "super-secret-key" not in dumped
    assert "P1" not in dumped
    assert "x-api-key" not in {k.lower() for k in batch.request["headers"].keys()}


def test_http_pull_get_without_body_unchanged(monkeypatch, tmp_path):
    monkeypatch.setenv("MACE_USERNAME", "user1")
    monkeypatch.setenv("MACE_SITE_DOWNLOAD_KEY", "secret-key")
    p = tmp_path / "mace.yaml"
    p.write_text(
        """
version: 1
source: {id: mace-test, name: MACE Test, enabled: true}
endpoint:
  connector: {type: http_pull, engine: python_httpx, base_url: https://data.macemeters.com, path: /download, method: GET}
  auth: {type: basic, username: env:MACE_USERNAME, password: env:MACE_SITE_DOWNLOAD_KEY}
  request: {params: {start-date: "{window.start}"}}
  response: {format: csv}
  provenance: {source_type: instrument_continuous, location_code: SC-2560, default_timezone: America/New_York}
transform: {type: mace_webcomm_csv, target: {kind: observation_result}, identity: {source_record_key: "{row.ts}"}}
""",
        encoding="utf-8",
    )
    source = load_source_config(p)
    seen = {}

    def handler(request: httpx.Request):
        seen["method"] = request.method
        seen["content"] = request.content
        return httpx.Response(200, text="ok")

    connector = HttpPullConnector(transport=httpx.MockTransport(handler))
    batch = connector.fetch(source, runtime={"window": {"start": "2026-04-10"}})
    assert seen["method"] == "GET"
    assert seen["content"] == b""
    assert batch.request["body"] is None


def test_json_transform_extracts_nested_records_and_maps_fields():
    source = _graphql_source()
    payload = {
        "data": {
            "logsWaterMeterTs": [
                {
                    "dateTime": "2026-12-25T00:00:00Z",
                    "projectId": "P1",
                    "entityId": "M1",
                    "sumAmount": 125.5,
                    "__typename": "WaterMeterLog",
                },
                {
                    "dateTime": "2026-12-26T00:00:00Z",
                    "projectId": "P1",
                    "entityId": "M1",
                    "sumAmount": "130.0",
                    "__typename": "WaterMeterLog",
                },
            ]
        }
    }
    batch = RawBatch(
        source_id=source.id,
        connector_type="http_pull",
        request={"url": "https://api2.example.test/graphql"},
        payload_bytes=json.dumps(payload).encode("utf-8"),
        content_type="application/json",
        status_code=200,
        metadata={"sha256": "abc123"},
    )
    out = JsonRecordsTransform().apply(source, batch, runtime={"window": {"start": "2026-12-25", "end": "2026-12-31"}})

    assert len(out.records) == 2
    assert out.warnings == []
    r0 = out.records[0]
    assert r0.observed_at == "2025-12-25T00:00:00+00:00" or r0.observed_at == "2026-12-25T00:00:00+00:00"
    # exact expected
    assert out.records[0].observed_at == "2026-12-25T00:00:00+00:00"
    assert out.records[0].location_code == "M1"
    assert out.records[0].parameter == "water_meter_volume"
    assert out.records[0].unit == "m3"
    assert out.records[0].value == 125.5
    assert out.records[0].source_record_key == "bermad:M1:2026-12-25T00:00:00Z:WaterMeterLog"
    assert out.records[0].observation_key == "bermad:M1:sumAmount:2026-12-25T00:00:00Z"
    assert out.records[0].source_event_key == "bermad:bermad-test:2026-12-25:2026-12-31"
    assert out.records[1].value == 130.0


def test_json_transform_graphql_errors_without_data_raise():
    source = _graphql_source()
    batch = RawBatch(
        source_id=source.id,
        connector_type="http_pull",
        request={},
        payload_bytes=json.dumps({"errors": [{"message": "bad auth"}], "data": {"logsWaterMeterTs": None}}).encode("utf-8"),
        status_code=200,
    )
    with pytest.raises(DatasourceError) as exc:
        JsonRecordsTransform().apply(source, batch)
    assert "bad auth" in str(exc.value)
    assert "super-secret" not in str(exc.value)


def test_json_transform_empty_data_is_empty_not_error():
    source = _graphql_source()
    batch = RawBatch(
        source_id=source.id,
        connector_type="http_pull",
        request={},
        payload_bytes=json.dumps({"data": {"logsWaterMeterTs": []}}).encode("utf-8"),
        status_code=200,
    )
    out = JsonRecordsTransform().apply(source, batch)
    assert out.records == []
    assert out.warnings == []
    assert out.metadata["empty"] is True


def test_dry_run_source_supports_json_records_transform(monkeypatch):
    raw = {
        "version": 2,
        "source": {"id": "bermad-test", "name": "Bermad Test", "enabled": True, "api_name": "bermad"},
        "endpoint": {
            "api_name": "bermad",
            "protocol": "https",
            "connector": {"type": "http_pull", "engine": "python_httpx", "base_url": "https://api2.example.test", "path": "/graphql", "method": "POST"},
            "auth": {"type": "none"},
            "request": {"body": {"query": "{ ping }", "variables": {}}},
            "response": {"format": "json"},
            "provenance": {"source_type": "vendor_cloud", "location_code": "proj", "default_timezone": "UTC"},
        },
        "transform": {
            "type": "json_records",
            "input_schema": "graphql_json_v1",
            "input": {"format": "json", "record_path": "data.logsWaterMeterTs"},
            "identity": {"source_event_key": "e:{source.id}", "source_record_key": "r:{row.entityId}:{row.dateTime}", "observation_key": "o:{row.entityId}:{row.dateTime}"},
            "target": {"kind": "observation_result"},
            "mappings": [
                {"target": "observed_at", "source": {"field": "dateTime"}, "type": "timestamptz", "required": True},
                {"target": "location_code", "source": {"field": "entityId"}, "required": True},
                {"target": "parameter", "const": "water_meter_volume", "required": True},
                {"target": "unit", "const": "m3", "required": True},
                {"target": "value", "source": {"field": "sumAmount"}, "type": "numeric", "required": True},
            ],
        },
    }
    payload = {"data": {"logsWaterMeterTs": [{"dateTime": "2026-12-25T00:00:00Z", "entityId": "M1", "sumAmount": 1}]}}
    transport = httpx.MockTransport(lambda req: httpx.Response(200, json=payload))

    # monkeypatch connector construction to inject transport
    import transducer_ingest.datasources.runner as runner_mod

    real_connector_for = runner_mod._connector_for

    def fake_connector_for(source, *, resolver=None):
        c = real_connector_for(source, resolver=resolver)
        c.transport = transport
        return c

    monkeypatch.setattr(runner_mod, "_connector_for", fake_connector_for)

    result = dry_run_source(raw, runtime={}, save_artifact=False)
    assert result["ok"] is True
    assert result["transform"]["type"] == "json_records"
    assert result["transform"]["record_count"] == 1
    assert result["records_preview"][0]["location_code"] == "M1"
