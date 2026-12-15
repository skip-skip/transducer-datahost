from __future__ import annotations

from transducer_ingest.datasources.models import (
    AuthConfig,
    ConnectorConfig,
    CursorConfig,
    EndpointConfig,
    ProvenanceConfig,
    RequestConfig,
    ResponseConfig,
    SourceConfig,
    TransformConfig,
)
from transducer_ingest.datasources.runtime import RawBatch
from transducer_ingest.datasources.transforms.mace_webcomm import MaceWebcommTransform


def _source() -> SourceConfig:
    return SourceConfig(
        id="mace-test",
        name="MACE Test",
        enabled=True,
        endpoint=EndpointConfig(
            connector=ConnectorConfig(
                type="http_pull", engine="python_httpx", base_url="https://example.test"
            ),
            auth=AuthConfig(type="basic"),
            request=RequestConfig(),
            response=ResponseConfig(format="csv", expect={"empty_status": 204}),
            cursor=CursorConfig(type="timestamp", key="mace-test"),
            provenance=ProvenanceConfig(
                source_type="instrument_continuous",
                location_code="SC-2560",
                default_timezone="America/New_York",
            ),
        ),
        transform=TransformConfig(
            type="mace_webcomm_csv",
            input={
                "format": "csv",
                "timestamp": {
                    "columns": ["DateTime"],
                    "format": "%Y/%m/%d %H:%M:%S",
                    "timezone": "America/New_York",
                },
            },
            identity={
                "source_event_key": "mace:{source.id}:{window.start}:{window.end}",
                "source_record_key": "{source.id}:{row.timestamp_utc}:{row.channel}",
                "observation_key": "mace:{location_code}:{parameter}:{row.timestamp_utc}",
            },
            target={"kind": "observation_result", "defaults": {"method_code": "logger_download"}},
            fields=[
                {"target": "location_code", "const": "SC-2560"},
            ],
        ),
    )


def test_mace_transform_maps_csv_rows_to_canonical_records():
    csv_text = """!Site,SC-2560
!Logger Serial,12345
DateTime,Level(m),Temperature(degC)
2026/04/10 12:00:00,1.234,20.5
2026/04/10 12:15:00,1.235,20.6
"""
    batch = RawBatch(
        source_id="mace-test",
        connector_type="http_pull",
        request={"url": "https://example.test/download"},
        payload_bytes=csv_text.encode("utf-8"),
        content_type="text/csv",
        status_code=200,
        metadata={"sha256": "abc123"},
    )

    out = MaceWebcommTransform().apply(
        _source(), batch, runtime={"window": {"start": "s", "end": "e"}}
    )

    assert out.metadata["record_count"] == 4
    assert len(out.records) == 4
    by_param = {(r.parameter, r.observed_at): r for r in out.records}
    # 12:00:00 America/New_York in April is UTC-04:00 => 16:00:00Z
    level = by_param[("LEVEL", "2026-04-10T16:00:00+00:00")]
    assert level.location_code == "SC-2560"
    assert level.unit == "m"
    assert level.value == 1.234
    assert level.source_record_key == "mace-test:2026-04-10T16:00:00+00:00:LEVEL:Level(m)"
    assert level.observation_key == "mace:SC-2560:LEVEL:2026-04-10T16:00:00+00:00"
    assert level.source_event_key == "mace:mace-test:s:e"
    temp = by_param[("TEMPERATURE", "2026-04-10T16:15:00+00:00")]
    assert temp.unit == "degC"
    assert temp.value == 20.6


def test_mace_transform_handles_note_rows_and_malformed_rows():
    csv_text = """!Site,SC-2560
DateTime,Level(m)
2026/04/10 12:00:00,1.234
*Note Sensor cleaned
2026/04/10 12:15:00,not-a-number
2026/04/10 99:99:99,1.5
2026/04/10 12:30:00,1.236
"""
    batch = RawBatch(
        source_id="mace-test",
        connector_type="http_pull",
        request={"url": "https://example.test/download"},
        payload_bytes=csv_text.encode("utf-8"),
        status_code=200,
    )

    out = MaceWebcommTransform().apply(_source(), batch)

    assert len(out.records) == 2
    assert out.records[0].value == 1.234
    assert out.records[1].value == 1.236
    assert out.metadata["note_rows"] >= 1
    assert any("invalid numeric value" in w for w in out.warnings)
    assert any("invalid timestamp" in w for w in out.warnings)


def test_mace_transform_empty_payload_is_empty_success():
    batch = RawBatch(
        source_id="mace-test",
        connector_type="http_pull",
        request={},
        payload_bytes=b"",
        status_code=204,
    )
    out = MaceWebcommTransform().apply(_source(), batch)
    assert out.records == []
    assert out.warnings == []
    assert out.metadata["empty"] is True
