"""Load laboratory result JSON files into ``observation.result``.

A lab file carries three linked facts: the lab order/result source event, the
sample with its field or automated-sampler collection source, and the typed lab
results. Location and time consistency is enforced both here and by deferred
constraint triggers in PostgreSQL.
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

COLLECTION_SOURCE_TYPES = frozenset({"direct_observation", "automated_sampler"})


def load_lab_one(
    conn: Connection,
    path: Path,
    *,
    site_timezone: str = DEFAULT_SITE_TIMEZONE,
    source_type: str = "lab_order",
    filename: str | None = None,
) -> FileLoadResult:
    """Parse and load one lab result file in its own transaction."""

    if source_type != "lab_order":
        raise ValueError(f"unsupported lab source type {source_type!r}")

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
                count = _result_count(document)
                return FileLoadResult(
                    filename=audit_filename,
                    status=Status.SKIPPED_DUPLICATE,
                    log_count=count,
                    reading_count=count,
                    new_rows=0,
                    overlapping_rows=0,
                    duplicate_file=True,
                    file_id=existing_file_id,
                )

            order = document.get("lab_order")
            if not isinstance(order, dict):
                raise ObservationLoadError("lab_order must be an object")
            collection = document.get("collection_source")
            if not isinstance(collection, dict):
                raise ObservationLoadError("collection_source must be an object")
            if collection.get("source_type") not in COLLECTION_SOURCE_TYPES:
                raise ObservationLoadError(
                    "collection_source.source_type must be direct_observation or automated_sampler"
                )
            raw_results = document.get("results")
            if not isinstance(raw_results, list) or not raw_results:
                raise ObservationLoadError("results must be a non-empty list")

            # Naive timestamps in the document are interpreted in its declared
            # site zone, which may differ from the gateway default.
            document_timezone = document.get("timezone") or site_timezone
            received_at = observation.parse_timestamp(
                document.get("received_at", datetime.now().astimezone().isoformat()),
                document_timezone,
                "received_at",
            )
            source_file_id = observation.insert_source_file(
                cur,
                source_type="lab_order",
                filename=audit_filename,
                sha256=sha256,
                byte_size=size,
                received_at=received_at,
                status="imported",
                error=None,
                extra={
                    "location": document.get("location"),
                    "order_number": order.get("order_number"),
                },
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
                    collected_at = observation.parse_timestamp(
                        document.get("collected_at"),
                        document_timezone,
                        "collected_at",
                    )

                    collection_source_id = _insert_collection_source(
                        cur,
                        collection=collection,
                        document=document,
                        location_id=location_id,
                        collected_at=collected_at,
                        document_timezone=document_timezone,
                        source_file_id=source_file_id,
                    )

                    order_number = _required_text(order, "order_number")
                    lab_order_id = observation.upsert_lab_order(
                        cur,
                        order_number=order_number,
                        laboratory_code=order.get("laboratory"),
                        ordered_at=_optional_timestamp(
                            order.get("ordered_at"), document_timezone, "lab_order.ordered_at"
                        ),
                        received_at=_optional_timestamp(
                            order.get("received_at"), document_timezone, "lab_order.received_at"
                        ),
                    )
                    sample_reference = _required_text(document, "sample_reference")
                    sample_id = observation.insert_lab_sample(
                        cur,
                        lab_order_id=lab_order_id,
                        sample_reference=sample_reference,
                        location_id=location_id,
                        collected_at=collected_at,
                        collection_source_id=collection_source_id,
                        matrix=document.get("matrix"),
                        depth_m=_optional_float(document.get("depth_m")),
                    )

                    result_source_key = _required_text(
                        document,
                        "source_key",
                        default=f"lab:{order_number}:{sample_reference}",
                    )
                    result_source_event_id = observation.get_or_create_source_event(
                        cur,
                        source_key=result_source_key,
                        source_type="lab_order",
                        location_id=location_id,
                        event_at=collected_at,
                        source_file_id=source_file_id,
                        notes=document.get("notes"),
                    )
                    observation.insert_source_lab(
                        cur,
                        source_event_id=result_source_event_id,
                        lab_order_id=lab_order_id,
                        sample_id=sample_id,
                        laboratory_code=order.get("laboratory"),
                        analyzed_at=_optional_timestamp(
                            document.get("analyzed_at"), document_timezone, "analyzed_at"
                        ),
                        reported_at=_optional_timestamp(
                            document.get("reported_at"), document_timezone, "reported_at"
                        ),
                    )

                    new_rows = 0
                    overlapping_rows = 0
                    for index, raw in enumerate(raw_results):
                        if not isinstance(raw, dict):
                            raise ObservationLoadError(f"results[{index}] must be an object")
                        if raw.get("observed_at"):
                            observed_at = observation.parse_timestamp(
                                raw["observed_at"],
                                document_timezone,
                                f"results[{index}].observed_at",
                            )
                            if observed_at != collected_at:
                                raise ObservationLoadError(
                                    "lab result observed_at must equal collected_at"
                                )
                        value_kind = raw.get("value_kind")
                        if value_kind is None:
                            value_kind = (
                                "nondetect" if raw.get("reporting_limit") is not None else "numeric"
                            )
                        parameter_code = _required_text(raw, "parameter")
                        unit_code = _required_text(raw, "unit")
                        created, _ = observation.insert_typed_result(  # type: ignore[union-attr]
                            cur,
                            observed_at=collected_at,
                            location_id=location_id,
                            parameter_code=parameter_code,
                            unit_code=unit_code,
                            value_kind=value_kind,
                            source_event_id=result_source_event_id,
                            source_file_id=source_file_id,
                            observation_key=_required_text(
                                raw,
                                "observation_key",
                                default=(
                                    f"lab:{order_number}:{sample_reference}:"
                                    f"{parameter_code}:{unit_code}:{index}"
                                ),
                            ),
                            source_record_key=_required_text(
                                raw, "source_record_key", default=f"{sha256}:lab:{index}"
                            ),
                            method_code=raw.get("method_code")
                            or document.get("method_code")
                            or "lab_default",
                            fraction_type_code=raw.get("fraction_type")
                            or document.get("fraction_type"),
                            quality_flag_code=raw.get("quality_flag")
                            or document.get("quality_flag"),
                            numeric_value=_optional_float(raw.get("value")),
                            text_value=raw.get("value_text"),
                            detection_flag_code=raw.get("detection_flag")
                            or ("not_detected" if value_kind == "nondetect" else None),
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


def _insert_collection_source(
    cur: Any,
    *,
    collection: dict[str, Any],
    document: dict[str, Any],
    location_id: int,
    collected_at: datetime,
    document_timezone: str,
    source_file_id: int,
) -> int:
    source_type = collection.get("source_type")
    if source_type not in COLLECTION_SOURCE_TYPES:
        raise ObservationLoadError(
            "collection_source.source_type must be direct_observation or automated_sampler"
        )

    collection_location_id = location_id
    if collection.get("location"):
        declared_location = str(collection["location"]).strip()
        if declared_location.casefold() != str(document.get("location", "")).casefold():
            raise ObservationLoadError(
                "collection_source.location must match the sample location"
            )
    if collection.get("event_at"):
        event_at = observation.parse_timestamp(
            collection["event_at"], document_timezone, "collection_source.event_at"
        )
        if event_at != collected_at:
            raise ObservationLoadError(
                "collection_source.event_at must equal collected_at"
            )

    source_key = _required_text(
        collection,
        "source_key",
        default=(
            f"{source_type}:collection:"
            f"{document.get('lab_order', {}).get('order_number', 'unknown')}:"
            f"{document.get('sample_reference', 'unknown')}"
        ),
    )
    source_event_id = observation.get_or_create_source_event(
        cur,
        source_key=source_key,
        source_type=source_type,
        location_id=collection_location_id,
        event_at=collected_at,
        source_file_id=source_file_id,
        notes=collection.get("notes"),
    )

    serial = collection.get("serial_number")
    if source_type == "direct_observation":
        if serial:
            observation.upsert_instrument_serial(cur, str(serial))
        observation.insert_source_field(
            cur,
            source_event_id=source_event_id,
            observer_code=_required_text(collection, "observer"),
            instrument_serial=serial,
            method_code=collection.get("method_code") or "grab_sample",
        )
    else:
        serial = _required_text(collection, "serial_number")
        observation.upsert_instrument_serial(cur, serial)
        observation.insert_source_sampler(
            cur,
            source_event_id=source_event_id,
            instrument_serial=serial,
            program_code=collection.get("program_code"),
            bottle_no=collection.get("bottle_no"),
        )
    return source_event_id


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


def _optional_timestamp(
    value: Any, site_timezone: str, field: str
) -> datetime | None:
    if value is None:
        return None
    return observation.parse_timestamp(value, site_timezone, field)
