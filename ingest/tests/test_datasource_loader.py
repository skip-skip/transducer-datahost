from __future__ import annotations

import os

import pytest

from transducer_ingest.datasources.config import load_source_config
from transducer_ingest.datasources.loaders.observation import load_canonical_batch
from transducer_ingest.datasources.runtime import CanonicalBatch, CanonicalRecord, RawBatch

TRUNCATE = (
    "TRUNCATE observation.result, observation.source_instrument, observation.source_event, "
    "observation.source_file RESTART IDENTITY CASCADE"
)


def _source(tmp_path):
    p = tmp_path / "mace.yaml"
    p.write_text(
        """
version: 1
source:
  id: mace-test
  name: MACE Test
endpoint:
  connector:
    type: http_pull
    engine: python_httpx
    base_url: https://data.macemeters.com
    path: /download
  auth:
    type: basic
    username: env:MACE_USERNAME
    password: env:MACE_SITE_DOWNLOAD_KEY
  request: {}
  response:
    format: csv
  cursor:
    type: timestamp
    key: mace-test
  provenance:
    source_type: instrument_continuous
    location_code: SC-2560
    default_timezone: America/New_York
transform:
  type: mace_webcomm_csv
  identity:
    source_event_key: "mace:{source.id}:{window.start}:{window.end}"
  target:
    kind: observation_result
""",
        encoding="utf-8",
    )
    return load_source_config(p)


def _batch(source_id: str, sha: str = "a" * 64):
    raw = RawBatch(
        source_id=source_id,
        connector_type="http_pull",
        request={"url": "https://example.test/download", "method": "GET", "params": {"a": "b"}},
        payload_bytes=b"payload",
        content_type="text/csv",
        status_code=200,
        metadata={"sha256": sha, "byte_size": 7},
    )
    canonical = CanonicalBatch(
        source_id=source_id,
        transform_type="mace_webcomm_csv",
        records=[
            CanonicalRecord(
                source_event_key="mace:mace-test:2026-01-01:2026-01-02",
                source_record_key="SC-2560|1016_10|2026-01-01T05:00:00+00:00",
                observation_key="SC-2560|1016_10|2026-01-01T05:00:00+00:00",
                observed_at="2026-01-01T05:00:00+00:00",
                location_code="SC-2560",
                parameter="LEVEL",
                unit="ft",
                value=1.23,
                value_kind="number",
            ),
            CanonicalRecord(
                source_event_key="mace:mace-test:2026-01-01:2026-01-02",
                source_record_key="SC-2560|1018_10|2026-01-01T05:00:00+00:00",
                observation_key="SC-2560|1018_10|2026-01-01T05:00:00+00:00",
                observed_at="2026-01-01T05:00:00+00:00",
                location_code="SC-2560",
                parameter="TEMPERATURE",
                unit="°C",
                value=12.3,
                value_kind="number",
            ),
        ],
        warnings=[],
    )
    return raw, canonical


@pytest.mark.integration
def test_datasource_load_is_idempotent_for_replayed_batch(tmp_path):
    dsn = os.environ.get("TRANSDUCER_TEST_DSN")
    if not dsn:
        pytest.skip("TRANSDUCER_TEST_DSN is not set")
    psycopg = pytest.importorskip("psycopg")

    source = _source(tmp_path)
    raw, canonical = _batch(source.id)

    with psycopg.connect(dsn) as conn:
        with conn.cursor() as cur:
            cur.execute("DROP SCHEMA IF EXISTS transducer CASCADE")
            cur.execute(TRUNCATE)
        conn.commit()

        with conn.transaction():
            r1 = load_canonical_batch(conn, source=source, raw_batch=raw, canonical=canonical)
        with conn.transaction():
            r2 = load_canonical_batch(conn, source=source, raw_batch=raw, canonical=canonical)

        assert r1["created_results"] == 2
        assert r1["skipped_results"] == 0
        assert r1["duplicate_payload"] is False
        assert r2["duplicate_payload"] is True
        assert r2["created_results"] == 0

        with conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM observation.source_file")
            assert cur.fetchone()[0] == 1
            cur.execute("SELECT count(*) FROM observation.source_event")
            assert cur.fetchone()[0] == 1
            cur.execute("SELECT count(*) FROM observation.result WHERE is_current")
            assert cur.fetchone()[0] == 2
            cur.execute(
                "SELECT observation_key, source_record_key, value_num::text "
                "FROM observation.result ORDER BY observation_key"
            )
            rows = cur.fetchall()
            assert len(rows) == 2
            assert rows[0][0] == "SC-2560|1016_10|2026-01-01T05:00:00+00:00"
