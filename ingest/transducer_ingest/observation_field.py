"""Load field observation JSON files into ``observation.result``.

Supported source types are ``direct_observation``, ``instrument_discrete``, and
``automated_sampler``. The file contract is documented in docs/ingestion.md.
All results in one file must share one observation time because a single source
event represents that collection moment; use separate files for separate visits.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import observation
from .load import DEFAULT_SITE_TIMEZONE, FileLoadResult
from .observation import ObservationLoadError
from .validate import Status

if TYPE_CHECKING:  # pragma: no cover - imported only for type checking
    from psycopg import Connection

FIELD_SOURCE_TYPES = frozenset(
    {"direct_observation", "instrument_discrete", "automated_sampler"}
)


def load_field_one(
    conn: Connection,
    path: Path,
    *,
    site_timezone: str = DEFAULT_SITE_TIMEZONE,
    source_type: str = "direct_observation",
    filename: str | None = None,
) -> FileLoadResult:
    """Parse and load one field observation file in its own transaction."""

    if source_type not in FIELD_SOURCE_TYPES:
        raise ValueError(f"unsupported field source type {source_type!r}")

    document, sha256, size = observation.read_json_document(path)
    audit_filename = str(filename or path.name)
    declared = document.get("source_type")
    if declared is not None and declared != source_type:
        raise ObservationLoadError(
            f"file declares source_type {declared!r}, expected {source_type!r}"
        )

    with conn.transaction():
        with conn.cursor() as cur:
            existing_file_id = observation.source_file_id_by_sha(cur, sha256)
            if existing_file_id is not None:
                return FileLoadResult(
                    filename=audit_filename,
                    status=Status.SKIPPED_DUPLICATE,
                    log_count=_result_count(document),
                    reading_count=_result_count(document),
                    new_rows=0,
                    overlapping_rows=0,
                    duplicate_file=True,
                    file_id=existing_file_id,
                )

            document_timezone = document.get("timezone") or site_timezone
            received_at = observation.parse_timestamp(
                document.get("received_at", datetime.now().astimezone().isoformat()),
                document_timezone,
                "received_at",
            )
            source_file_id = observation.insert_source_file(
                cur,
                source_type=source_type,
                filename=audit_filename,
                sha256=sha256,
                byte_size=size,
                received_at=received_at,
                status="imported",
                error=None,
                extra={"location": document.get("location")},
            )

            load_error: str | None = None
            new_rows = 0
            overlapping_rows = 0
            try:
                with conn.transaction():
                    location = _required_text(document, "location")
                    location_id = observation.upsert_location_with_coordinates(
                        cur,
                        location,
                        document_timezone,
                        _optional_float(document.get("latitude")),
                        _optional_float(document.get("longitude")),
                    )
                    raw_results = document.get("results")
                    if not isinstance(raw_results, list) or not raw_results:
                        raise ObservationLoadError("results must be a non-empty list")

                    source_key = _required_text(
                        document, "source_key", default=f"{source_type}:{sha256}"
                    )
                    events: list[datetime] = []
                    for index, raw in enumerate(raw_results):
                        if not isinstance(raw, dict):
                            raise ObservationLoadError(f"results[{index}] must be an object")
                        observed_at = (
                            observation.parse_timestamp(
                                raw["observed_at"],
                                document_timezone,
                                f"results[{index}].observed_at",
                            )
                            if raw.get("observed_at")
                            else None
                        )
                        if observed_at is not None:
                            events.append(observed_at)
                    if document.get("event_at"):
                        events.insert(
                            0,
                            observation.parse_timestamp(
                                document["event_at"], document_timezone, "event_at"
                            ),
                        )
                    if not events:
                        raise ObservationLoadError("event_at or results[].observed_at is required")
                    event_at = events[0]
                    if any(value != event_at for value in events[1:]):
                        raise ObservationLoadError(
                            "all results in a field file must share the same observation time"
                        )

                    source_event_id = observation.get_or_create_source_event(
                        cur,
                        source_key=source_key,
                        source_type=source_type,
                        location_id=location_id,
                        event_at=event_at,
                        source_file_id=source_file_id,
                        notes=document.get("notes"),
                    )
                    _insert_subtype(cur, source_type, source_event_id, document)

                    new_rows = 0
                    overlapping_rows = 0
                    for index, raw in enumerate(raw_results):
                        created, _ = observation.insert_typed_result(  # type: ignore[union-attr]
                            cur,
                            observed_at=event_at,
                            location_id=location_id,
                            parameter_code=_required_text(raw, "parameter"),
                            unit_code=_required_text(raw, "unit"),
                            value_kind=raw.get("value_kind", "numeric"),
                            source_event_id=source_event_id,
                            source_file_id=source_file_id,
                            observation_key=_required_text(
                                raw,
                                "observation_key",
                                default=(
                                    f"{source_type}:{source_key}:{raw['parameter']}:{raw['unit']}:{index}"
                                ),
                            ),
                            source_record_key=_required_text(
                                raw, "source_record_key", default=f"{sha256}:field:{index}"
                            ),
                            method_code=raw.get("method_code") or document.get("method_code"),
                            fraction_type_code=raw.get("fraction_type")
                            or document.get("fraction_type"),
                            quality_flag_code=raw.get("quality_flag")
                            or document.get("quality_flag"),
                            numeric_value=_optional_float(raw.get("value")),
                            text_value=raw.get("value_text"),
                            detection_flag_code=raw.get("detection_flag"),
                            reporting_limit=_optional_float(raw.get("reporting_limit")),
                            replicate_no=observation.replicate_no(raw),
                            extra=raw.get("extra"),
                        )
                        if created:
                            new_rows += 1
                        else:
                            overlapping_rows += 1

            except ObservationLoadError as exc:
                load_error = str(exc)

            if load_error is None:
                observation.update_source_file_status(
                    cur,
                    source_file_id,
                    status="imported",
                    error=None,
                    parsed_log=len(raw_results),
                )
            else:
                observation.update_source_file_status(
                    cur,
                    source_file_id,
                    status="error",
                    error=load_error,
                    parsed_log=_result_count(document),
                )

    return FileLoadResult(
        filename=audit_filename,
        status=Status.ERROR if load_error else Status.IMPORTED,
        log_count=_result_count(document),
        reading_count=_result_count(document),
        new_rows=new_rows,
        overlapping_rows=overlapping_rows,
        duplicate_file=False,
        error=load_error,
        file_id=source_file_id,
    )


def _insert_subtype(
    cur: Any,
    source_type: str,
    source_event_id: int,
    document: dict[str, Any],
) -> None:
    method_code = document.get("method_code")
    serial = document.get("serial_number")
    if serial:
        observation.upsert_instrument_serial(cur, str(serial))
    if source_type == "direct_observation":
        observer = _required_text(document, "observer")
        observation.insert_source_field(
            cur,
            source_event_id=source_event_id,
            observer_code=observer,
            instrument_serial=serial,
            method_code=method_code,
        )
    elif source_type == "instrument_discrete":
        if not serial:
            raise ObservationLoadError("instrument_discrete requires serial_number")
        observation.insert_source_instrument_subtype(
            cur,
            source_event_id=source_event_id,
            instrument_serial=serial,
            method_code=method_code,
            acquisition_mode="discrete",
        )
    else:
        if not serial:
            raise ObservationLoadError("automated_sampler requires serial_number")
        observation.insert_source_sampler(
            cur,
            source_event_id=source_event_id,
            instrument_serial=serial,
            program_code=document.get("program_code"),
            bottle_no=document.get("bottle_no"),
        )


def _result_count(document: dict[str, Any]) -> int:
    results = document.get("results")
    return len(results) if isinstance(results, list) else 0


def _required_text(document: dict[str, Any], key: str, *, default: str | None = None) -> str:
    value = document.get(key, default)
    if not isinstance(value, str) or not value.strip():
        raise ObservationLoadError(f"{key} is required")
    return value.strip()


def _optional_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        raise ObservationLoadError(f"invalid numeric value {value!r}") from exc
