from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from transducer_ingest import observation
from transducer_ingest.observation_field import load_field_one
from transducer_ingest.observation_lab import load_lab_one
from transducer_ingest.validate import Status


class _Transaction:
    def __enter__(self):
        return self

    def __exit__(self, *_args: object) -> bool:
        return False


class FakeCursor:
    def __init__(self) -> None:
        self.row: tuple[Any, ...] | None = None

    def __enter__(self):
        return self

    def __exit__(self, *_args: object) -> bool:
        return False

    def execute(self, sql: str, params: tuple[Any, ...] | None = None) -> None:
        normalized = " ".join(sql.split())
        if normalized.startswith("SELECT source_file_id FROM observation.source_file"):
            self.row = None
        elif normalized.startswith("SELECT source_event_id, source_type_id"):
            self.row = None
        elif normalized.startswith("SELECT result_id") and "FROM observation.result" in normalized:
            self.row = None
        elif normalized.startswith("SELECT r.result_id, r.revision_no"):
            self.row = None
        elif normalized.startswith("SELECT") and "FROM observation." in normalized:
            self.row = (1,)
        elif "RETURNING" in normalized:
            self.row = (1,)
        else:
            self.row = None

    def fetchone(self) -> tuple[Any, ...] | None:
        return self.row

    def fetchall(self) -> list[tuple[Any, ...]]:
        return []


class FakeConnection:
    def transaction(self) -> _Transaction:
        return _Transaction()

    def cursor(self) -> FakeCursor:
        return FakeCursor()


def test_localize_to_utc_normalizes_aware_values() -> None:
    value = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
    assert observation.localize_to_utc(value, "America/New_York") == value


def test_localize_to_utc_rejects_ambiguous_time() -> None:
    with pytest.raises(observation.ObservationLoadError, match="ambiguous"):
        observation.localize_to_utc(
            datetime(2026, 11, 1, 1, 30), "America/New_York"
        )


def test_localize_to_utc_rejects_nonexistent_time() -> None:
    with pytest.raises(observation.ObservationLoadError, match="nonexistent"):
        observation.localize_to_utc(
            datetime(2026, 3, 8, 2, 30), "America/New_York"
        )


def test_parameter_code_for_known_identifications() -> None:
    assert observation.parameter_code_for(" level ") == "LEVEL"
    assert observation.parameter_code_for("TEMPERATURE") == "TEMPERATURE"
    with pytest.raises(observation.ObservationLoadError):
        observation.parameter_code_for("UNKNOWN")


def test_read_json_document(tmp_path: Path) -> None:
    path = tmp_path / "field.json"
    path.write_text(json.dumps({"source_type": "direct_observation"}), encoding="utf-8")
    document, sha256, size = observation.read_json_document(path)
    assert document["source_type"] == "direct_observation"
    assert len(sha256) == 64
    assert size == path.stat().st_size


def _write_json(tmp_path: Path, name: str, document: dict[str, Any]) -> Path:
    path = tmp_path / name
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def test_field_loader_loads_numeric_result(tmp_path: Path) -> None:
    path = _write_json(
        tmp_path,
        "field.json",
        {
            "source_type": "direct_observation",
            "location": "MCMW-03",
            "event_at": "2026-11-20T12:00:00",
            "observer": "staff-1",
            "method_code": "logger",
            "results": [
                {
                    "parameter": "LEVEL",
                    "unit": "m",
                    "value": 1.25,
                    "source_record_key": "row-1",
                }
            ],
        },
    )

    result = load_field_one(FakeConnection(), path)

    assert result.new_rows == 1
    assert result.duplicate_file is False


def test_field_loader_rejects_declared_source_type_mismatch(tmp_path: Path) -> None:
    path = _write_json(
        tmp_path,
        "field.json",
        {"source_type": "lab_order", "results": []},
    )

    with pytest.raises(observation.ObservationLoadError, match="expected"):
        load_field_one(FakeConnection(), path, source_type="direct_observation")


def test_field_loader_requires_one_shared_observation_time(tmp_path: Path) -> None:
    path = _write_json(
        tmp_path,
        "field.json",
        {
            "location": "MCMW-03",
            "observer": "staff-1",
            "results": [
                {
                    "parameter": "LEVEL",
                    "unit": "m",
                    "value": 1,
                    "observed_at": "2026-11-20T12:00:00",
                },
                {
                    "parameter": "LEVEL",
                    "unit": "m",
                    "value": 2,
                    "observed_at": "2026-11-20T12:01:00",
                },
            ],
        },
    )

    result = load_field_one(FakeConnection(), path)

    assert result.status is Status.ERROR
    assert result.error is not None
    assert "same observation time" in result.error


def test_field_loader_records_an_error_for_an_invalid_replicate_number(
    tmp_path: Path,
) -> None:
    path = _write_json(
        tmp_path,
        "field.json",
        {
            "location": "MCMW-03",
            "event_at": "2026-11-20T12:00:00",
            "observer": "staff-1",
            "results": [
                {
                    "parameter": "LEVEL",
                    "unit": "m",
                    "value": 1.25,
                    "replicate_no": "abc",
                }
            ],
        },
    )

    result = load_field_one(FakeConnection(), path)

    assert result.status is Status.ERROR
    assert result.error is not None
    assert "replicate_no" in result.error


def test_lab_loader_loads_nondetect_with_field_collection(tmp_path: Path) -> None:
    path = _write_json(
        tmp_path,
        "lab.json",
        {
            "source_type": "lab_order",
            "location": "MCMW-03",
            "collected_at": "2026-11-20T09:00:00",
            "lab_order": {"order_number": "ORDER-1", "laboratory": "LAB-1"},
            "sample_reference": "SAMPLE-1",
            "collection_source": {
                "source_type": "direct_observation",
                "observer": "staff-1",
            },
            "results": [
                {
                    "parameter": "ARSENIC",
                    "unit": "µg/L",
                    "value_kind": "nondetect",
                    "reporting_limit": 0.5,
                    "source_record_key": "lab-row-1",
                }
            ],
        },
    )

    result = load_lab_one(FakeConnection(), path)

    assert result.new_rows == 1
    assert result.duplicate_file is False


def test_lab_loader_records_an_error_result_for_mismatched_observation_time(
    tmp_path: Path,
) -> None:
    path = _write_json(
        tmp_path,
        "lab.json",
        {
            "location": "MCMW-03",
            "collected_at": "2026-11-20T09:00:00",
            "lab_order": {"order_number": "ORDER-1"},
            "sample_reference": "SAMPLE-1",
            "collection_source": {
                "source_type": "direct_observation",
                "observer": "staff-1",
            },
            "results": [
                {
                    "parameter": "ARSENIC",
                    "unit": "µg/L",
                    "value": 0.1,
                    "observed_at": "2026-11-20T10:00:00",
                }
            ],
        },
    )

    result = load_lab_one(FakeConnection(), path)

    assert result.status is Status.ERROR
    assert result.error is not None
    assert "observed_at must equal collected_at" in result.error


def test_lab_loader_rejects_collection_source_other_than_field_or_sampler(
    tmp_path: Path,
) -> None:
    path = _write_json(
        tmp_path,
        "lab.json",
        {
            "location": "MCMW-03",
            "collected_at": "2026-11-20T09:00:00",
            "lab_order": {"order_number": "ORDER-1"},
            "sample_reference": "SAMPLE-1",
            "collection_source": {"source_type": "lab_order"},
            "results": [],
        },
    )

    with pytest.raises(observation.ObservationLoadError, match="collection_source"):
        load_lab_one(FakeConnection(), path)
