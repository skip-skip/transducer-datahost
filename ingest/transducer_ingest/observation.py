"""Helpers for writing parser output into the canonical observation schema.

The legacy parser keeps producing naive logger-local timestamps. This module is
where those values gain an explicit zone, logger channels become parameters and
units, and a file becomes a typed source event with numeric results.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from .parse_xle import FileMetadata

IDENTIFICATION_PARAMETERS = {
    "LEVEL": "LEVEL",
    "TEMPERATURE": "TEMPERATURE",
    "CONDUCTIVITY": "CONDUCTIVITY",
    "PRESSURE": "PRESSURE",
}

SOURCE_TYPES = frozenset(
    {
        "instrument_continuous",
        "instrument_discrete",
        "direct_observation",
        "automated_sampler",
        "lab_order",
    }
)


class ObservationLoadError(ValueError):
    """Raised when parser metadata cannot be mapped to the observation model."""


def localize_to_utc(value: datetime, site_timezone: str) -> datetime:
    """Convert a naive local timestamp to UTC without guessing DST folds.

    Ambiguous and nonexistent local times are rejected instead of silently
    choosing one instant. Aware inputs are normalized directly to UTC.
    """

    if value.tzinfo is not None:
        return value.astimezone(UTC)

    zone = ZoneInfo(site_timezone)
    candidates: list[datetime] = []
    for fold in (0, 1):
        aware = value.replace(tzinfo=zone, fold=fold)
        round_trip = aware.astimezone(UTC).astimezone(zone)
        if round_trip.replace(tzinfo=None) != value:
            continue
        if all(
            round_trip.utcoffset() != existing.utcoffset()
            or round_trip.fold != existing.fold
            for existing in candidates
        ):
            candidates.append(round_trip)

    if len(candidates) == 2:
        raise ObservationLoadError(f"ambiguous local timestamp {value.isoformat()}")
    if not candidates:
        raise ObservationLoadError(f"nonexistent local timestamp {value.isoformat()}")
    return candidates[0].astimezone(UTC)


def parameter_code_for(identification: str) -> str:
    """Map a logger channel identification to a canonical parameter code."""

    code = identification.strip().upper()
    mapped = IDENTIFICATION_PARAMETERS.get(code)
    if mapped is None:
        raise ObservationLoadError(
            f"no observation parameter is mapped from identification {identification!r}"
        )
    return mapped


def _fetch_id(cur: Any, what: str) -> int:
    row = cur.fetchone()
    if row is None:
        raise ObservationLoadError(f"could not resolve {what}")
    return int(row[0])


def lookup_source_type_id(cur: Any, code: str) -> int:
    cur.execute(
        "SELECT source_type_id FROM observation.source_type WHERE code = %s",
        (code,),
    )
    return _fetch_id(cur, f"source type {code!r}")


def lookup_unit_id(cur: Any, code: str) -> int:
    cur.execute("SELECT unit_id FROM observation.unit WHERE code = %s", (code,))
    return _fetch_id(cur, f"unit {code!r}")


def lookup_parameter_id(cur: Any, code: str) -> int:
    cur.execute(
        "SELECT parameter_id FROM observation.parameter WHERE code = %s", (code,)
    )
    return _fetch_id(cur, f"parameter {code!r}")


def lookup_method_id(cur: Any, code: str) -> int:
    cur.execute("SELECT method_id FROM observation.method WHERE code = %s", (code,))
    return _fetch_id(cur, f"method {code!r}")


def lookup_fraction_type_id(cur: Any, code: str) -> int:
    cur.execute(
        "SELECT fraction_type_id FROM observation.fraction_type WHERE code = %s",
        (code,),
    )
    return _fetch_id(cur, f"fraction type {code!r}")


def lookup_detection_flag_id(cur: Any, code: str) -> int:
    cur.execute(
        "SELECT detection_flag_id FROM observation.detection_flag WHERE code = %s",
        (code,),
    )
    return _fetch_id(cur, f"detection flag {code!r}")


def upsert_location(cur: Any, name: str, site_timezone: str) -> int:
    """Insert or update an observation location from a logger header."""

    # Imported lazily to avoid a module cycle with load.py.
    from .load import derive_location

    base_location, is_aquifer_test = derive_location(name)
    if not base_location:
        raise ObservationLoadError(f"invalid location name {name!r}")

    cur.execute(
        """
        INSERT INTO observation.location
            (code, name, base_location, is_aquifer_test, latitude, longitude, timezone)
        VALUES (%s, %s, %s, %s, NULL, NULL, %s)
        ON CONFLICT (code) DO UPDATE SET
            name = EXCLUDED.name,
            base_location = EXCLUDED.base_location,
            is_aquifer_test = EXCLUDED.is_aquifer_test,
            timezone = EXCLUDED.timezone
        RETURNING location_id
        """,
        (name, name, base_location, is_aquifer_test, site_timezone),
    )
    return _fetch_id(cur, f"location id for {name!r}")


def upsert_location_with_coordinates(
    cur: Any,
    name: str,
    site_timezone: str,
    latitude: float | None,
    longitude: float | None,
) -> int:
    """Insert or update a location, preserving supplied coordinates."""

    location_id = upsert_location(cur, name, site_timezone)
    if latitude is not None or longitude is not None:
        cur.execute(
            """
            UPDATE observation.location
               SET latitude = COALESCE(%s, latitude),
                   longitude = COALESCE(%s, longitude)
             WHERE location_id = %s
            """,
            (
                Decimal(str(latitude)) if latitude is not None else None,
                Decimal(str(longitude)) if longitude is not None else None,
                location_id,
            ),
        )
    return location_id


def upsert_instrument_serial(
    cur: Any,
    serial_number: str,
    *,
    instrument_type: str | None = None,
) -> None:
    """Upsert an instrument from a serial number supplied by any source type."""

    serial = str(serial_number).strip()
    if not serial:
        raise ObservationLoadError("cannot create an instrument without a serial number")
    cur.execute(
        """
        INSERT INTO observation.instrument
            (serial_number, instrument_type, last_seen)
        VALUES (%s, %s, now())
        ON CONFLICT (serial_number) DO UPDATE SET
            instrument_type = COALESCE(
                EXCLUDED.instrument_type, observation.instrument.instrument_type
            ),
            last_seen = now()
        """,
        (serial, instrument_type),
    )


def upsert_instrument(cur: Any, metadata: FileMetadata) -> None:
    """Upsert the physical logger for a parsed file."""

    if not metadata.serial_number:
        raise ObservationLoadError("cannot create an instrument without a serial number")

    cur.execute(
        """
        INSERT INTO observation.instrument
            (serial_number, instrument_type, model_number, firmware, project_id, last_seen)
        VALUES (%s, %s, %s, %s, %s, now())
        ON CONFLICT (serial_number) DO UPDATE SET
            instrument_type = COALESCE(
                EXCLUDED.instrument_type, observation.instrument.instrument_type
            ),
            model_number = COALESCE(
                EXCLUDED.model_number, observation.instrument.model_number
            ),
            firmware = COALESCE(EXCLUDED.firmware, observation.instrument.firmware),
            project_id = COALESCE(
                EXCLUDED.project_id, observation.instrument.project_id
            ),
            last_seen = now()
        """,
        (
            metadata.serial_number,
            metadata.instrument_type,
            metadata.model_number,
            metadata.firmware,
            metadata.project_id,
        ),
    )


def upsert_channel(
    cur: Any,
    *,
    serial_number: str,
    channel_no: int,
    identification: str,
    unit_code: str,
) -> int:
    """Upsert an instrument channel and return its channel_id."""

    parameter_id = lookup_parameter_id(cur, parameter_code_for(identification))
    unit_id = lookup_unit_id(cur, unit_code)
    cur.execute(
        """
        INSERT INTO observation.instrument_channel
            (serial_number, channel_no, identification, unit_id, parameter_id, data_kind)
        VALUES (%s, %s, %s, %s, %s, 'uncompensated')
        ON CONFLICT
            (serial_number, channel_no, identification, unit_id, data_kind)
        DO UPDATE SET identification = EXCLUDED.identification
        RETURNING channel_id
        """,
        (serial_number, channel_no, identification, unit_id, parameter_id),
    )
    return _fetch_id(cur, f"channel id for {serial_number}/{channel_no}")


def insert_source_file(
    cur: Any,
    *,
    source_type: str,
    filename: str,
    sha256: str,
    byte_size: int | None,
    received_at: datetime,
    status: str,
    error: str | None,
    extra: Mapping[str, Any] | None = None,
) -> int:
    """Insert a generic source-file audit row and return its id."""

    source_type_id = lookup_source_type_id(cur, source_type)
    cur.execute(
        """
        INSERT INTO observation.source_file
            (source_type_id, filename, sha256, byte_size, received_at,
             status, error, extra)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING source_file_id
        """,
        (
            source_type_id,
            filename,
            sha256,
            byte_size,
            received_at,
            status,
            error,
            jsonb(extra),
        ),
    )
    return _fetch_id(cur, "source file id")


def insert_logger_source_event(
    cur: Any,
    *,
    source_file_id: int,
    location_id: int,
    serial_number: str | None,
    channels: tuple[int, ...],
    sha256: str,
) -> int:
    """Create the instrument_continuous source event and its subtype row."""

    source_type_id = lookup_source_type_id(cur, "instrument_continuous")
    source_key = f"logger:{sha256}"
    cur.execute(
        """
        INSERT INTO observation.source_event
            (source_type_id, source_key, source_file_id, location_id,
             recorded_at, notes)
        VALUES (%s, %s, %s, %s, now(), %s)
        ON CONFLICT (source_key) DO NOTHING
        RETURNING source_event_id
        """,
        (
            source_type_id,
            source_key,
            source_file_id,
            location_id,
            f"serial={serial_number or ''}; channels={','.join(map(str, channels))}",
        ),
    )
    try:
        source_event_id = _fetch_id(cur, "logger source event id")
    except ObservationLoadError:
        cur.execute(
            "SELECT source_event_id FROM observation.source_event WHERE source_key = %s",
            (source_key,),
        )
        source_event_id = _fetch_id(cur, "logger source event id")

    cur.execute(
        """
        INSERT INTO observation.source_instrument
            (source_event_id, instrument_serial, acquisition_mode)
        VALUES (%s, %s, 'continuous')
        ON CONFLICT (source_event_id) DO NOTHING
        """,
        (source_event_id, serial_number),
    )
    return source_event_id


def insert_numeric_result(
    cur: Any,
    *,
    observed_at: datetime,
    location_id: int,
    parameter_id: int,
    unit_id: int,
    value: float,
    source_event_id: int,
    source_file_id: int | None,
    observation_key: str,
    source_record_key: str,
    method_id: int,
    extra: Mapping[str, Any] | None = None,
) -> tuple[bool, int | None]:
    """Insert a numeric result, retiring any prior current revision.

    Returns ``(created, supersedes_result_id)``. ``created`` is false when the
    same source record is already the current result.
    """

    cur.execute(
        "SELECT received_at FROM observation.source_file WHERE source_file_id = %s",
        (source_file_id,),
    )
    incoming_row = cur.fetchone()
    incoming_received_at = incoming_row[0] if incoming_row is not None else None

    cur.execute(
        """
        SELECT r.result_id, r.revision_no, r.observed_at, sf.received_at
          FROM observation.result r
          LEFT JOIN observation.source_file sf
            ON sf.source_file_id = r.source_file_id
         WHERE r.observation_key = %s
           AND r.replicate_no = 1
           AND r.is_current
        """,
        (observation_key,),
    )
    current = cur.fetchone()

    if current is not None:
        cur.execute(
            """
            SELECT result_id
              FROM observation.result
             WHERE observation_key = %s
               AND replicate_no = 1
               AND is_current
               AND source_event_id = %s
               AND source_record_key = %s
            """,
            (observation_key, source_event_id, source_record_key),
        )
        if cur.fetchone() is not None:
            return False, None

        current_received_at = current[3]
        if (
            isinstance(incoming_received_at, datetime)
            and isinstance(current_received_at, datetime)
            and incoming_received_at < current_received_at
        ):
            # An older download re-imported later must not replace newer data.
            return False, None

        old_result_id = int(current[0])
        revision_no = int(current[1]) + 1
        cur.execute(
            """
            UPDATE observation.result
               SET is_current = false
             WHERE result_id = %s AND observed_at = %s
            """,
            (old_result_id, current[2]),
        )
    else:
        old_result_id = None
        revision_no = 1

    cur.execute(
        """
        INSERT INTO observation.result (
            observed_at, location_id, parameter_id, unit_id, observation_key,
            source_event_id, source_file_id, value_kind, value_num, method_id,
            fraction_type_id, replicate_no, revision_no, is_current,
            supersedes_result_id, source_record_key, extra
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, 'numeric', %s, %s, %s, 1, %s, true, %s, %s, %s)
        """,
        (
            observed_at,
            location_id,
            parameter_id,
            unit_id,
            observation_key,
            source_event_id,
            source_file_id,
            Decimal(str(value)),
            method_id,
            None,
            revision_no,
            old_result_id,
            source_record_key,
            jsonb(extra),
        ),
    )
    return True, old_result_id


def update_source_file_status(
    cur: Any,
    source_file_id: int,
    *,
    status: str,
    error: str | None,
    parsed_log: int | None = None,
) -> None:
    """Update the audit row after parsing/loading."""

    cur.execute(
        """
        UPDATE observation.source_file
           SET status = %s,
               error = %s,
               extra = CASE
                   WHEN %s IS NULL THEN extra
                   ELSE jsonb_set(extra, '{parsed_log}', to_jsonb(%s::bigint), true)
               END
         WHERE source_file_id = %s
        """,
        (status, error, parsed_log, parsed_log, source_file_id),
    )


def source_file_id_by_sha(cur: Any, sha256: str) -> int | None:
    cur.execute(
        "SELECT source_file_id FROM observation.source_file WHERE sha256 = %s",
        (sha256,),
    )
    row = cur.fetchone()
    return int(row[0]) if row is not None else None


def byte_size(path: Path) -> int | None:
    try:
        return path.stat().st_size
    except OSError:
        return None


def parse_timestamp(value: Any, site_timezone: str, field: str) -> datetime:
    """Parse an ISO-8601 JSON timestamp and return a UTC instant."""

    if not isinstance(value, str) or not value.strip():
        raise ObservationLoadError(f"{field} must be an ISO-8601 string")
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError as exc:
        raise ObservationLoadError(f"invalid {field}: {value!r}") from exc
    return localize_to_utc(parsed, site_timezone)


def jsonb(extra: Mapping[str, Any] | None) -> str:
    if extra is not None and not isinstance(extra, Mapping):
        raise ObservationLoadError("extra must be a JSON object")
    return json.dumps(dict(extra or {}), separators=(",", ":"), sort_keys=True)


def optional_text(value: Any, field: str) -> str | None:
    """Validate a nullable JSON string before it reaches a text parameter."""

    if value is None:
        return None
    if not isinstance(value, str):
        raise ObservationLoadError(f"{field} must be a string")
    return value


def replicate_no(raw: Mapping[str, Any]) -> int:
    """Validate a result replicate number from JSON source data."""

    value = raw.get("replicate_no", 1)
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ObservationLoadError(f"invalid replicate_no {value!r}") from exc
    if number < 1:
        raise ObservationLoadError(f"replicate_no must be positive, got {number}")
    return number


def read_json_document(path: Path) -> tuple[dict[str, Any], str, int]:
    """Read a JSON observation file and return ``(document, sha256, size)``."""

    data = path.read_bytes()
    if not data:
        raise ObservationLoadError(f"{path.name} is empty")
    try:
        document = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ObservationLoadError(f"{path.name} is not valid UTF-8 JSON: {exc}") from exc
    if not isinstance(document, dict):
        raise ObservationLoadError(f"{path.name} must contain a JSON object")
    return document, hashlib.sha256(data).hexdigest(), len(data)


def get_or_create_source_event(
    cur: Any,
    *,
    source_key: str,
    source_type: str,
    location_id: int,
    event_at: datetime,
    source_file_id: int | None,
    notes: str | None = None,
) -> int:
    """Return the source event for a stable key, creating it when needed."""

    if source_type not in SOURCE_TYPES:
        raise ObservationLoadError(f"unsupported source type {source_type!r}")
    notes = optional_text(notes, "notes")

    cur.execute(
        """
        SELECT source_event_id, source_type_id, location_id, event_at
          FROM observation.source_event
         WHERE source_key = %s
        """,
        (source_key,),
    )
    existing = cur.fetchone()
    if existing is not None:
        expected_type_id = lookup_source_type_id(cur, source_type)
        if int(existing[1]) != expected_type_id:
            raise ObservationLoadError(
                f"source key {source_key!r} already has a different source type"
            )
        if existing[2] is not None and int(existing[2]) != location_id:
            raise ObservationLoadError(
                f"source key {source_key!r} already has a different location"
            )
        if existing[3] is not None and existing[3] != event_at:
            raise ObservationLoadError(
                f"source key {source_key!r} already has a different event time"
            )
        return int(existing[0])

    source_type_id = lookup_source_type_id(cur, source_type)
    cur.execute(
        """
        INSERT INTO observation.source_event
            (source_type_id, source_key, source_file_id, location_id, event_at, notes)
        VALUES (%s, %s, %s, %s, %s, %s)
        RETURNING source_event_id
        """,
        (source_type_id, source_key, source_file_id, location_id, event_at, notes),
    )
    return _fetch_id(cur, f"source event id for {source_key!r}")


def upsert_person(cur: Any, code: str, full_name: str | None = None) -> int:
    if not isinstance(code, str) or not code.strip():
        raise ObservationLoadError("observer code is required")
    full_name = optional_text(full_name, "observer name")
    cur.execute(
        """
        INSERT INTO observation.person (code, full_name)
        VALUES (%s, %s)
        ON CONFLICT (code) DO UPDATE SET
            full_name = COALESCE(EXCLUDED.full_name, observation.person.full_name)
        RETURNING person_id
        """,
        (code, full_name or code),
    )
    return _fetch_id(cur, f"person id for {code!r}")


def upsert_laboratory(cur: Any, code: str, name: str | None = None) -> int:
    if not isinstance(code, str) or not code.strip():
        raise ObservationLoadError("laboratory code is required")
    name = optional_text(name, "laboratory name")
    cur.execute(
        """
        INSERT INTO observation.laboratory (code, name)
        VALUES (%s, %s)
        ON CONFLICT (code) DO UPDATE SET
            name = COALESCE(EXCLUDED.name, observation.laboratory.name)
        RETURNING laboratory_id
        """,
        (code, name or code),
    )
    return _fetch_id(cur, f"laboratory id for {code!r}")


def insert_source_field(
    cur: Any,
    *,
    source_event_id: int,
    observer_code: str,
    instrument_serial: str | None,
    method_code: str | None,
) -> None:
    instrument_serial = optional_text(instrument_serial, "serial_number")
    method_code = optional_text(method_code, "method_code")
    cur.execute(
        """
        INSERT INTO observation.source_field
            (source_event_id, observer_id, instrument_serial, method_id)
        VALUES (%s, %s, %s, %s)
        ON CONFLICT (source_event_id) DO NOTHING
        """,
        (
            source_event_id,
            upsert_person(cur, observer_code),
            instrument_serial,
            lookup_method_id(cur, method_code) if method_code else None,
        ),
    )


def insert_source_instrument_subtype(
    cur: Any,
    *,
    source_event_id: int,
    instrument_serial: str | None,
    method_code: str | None,
    acquisition_mode: str,
) -> None:
    if acquisition_mode not in ("continuous", "discrete"):
        raise ObservationLoadError(f"invalid acquisition mode {acquisition_mode!r}")
    instrument_serial = optional_text(instrument_serial, "serial_number")
    method_code = optional_text(method_code, "method_code")
    cur.execute(
        """
        INSERT INTO observation.source_instrument
            (source_event_id, instrument_serial, acquisition_mode)
        VALUES (%s, %s, %s)
        ON CONFLICT (source_event_id) DO NOTHING
        """,
        (source_event_id, instrument_serial, acquisition_mode),
    )
    if method_code:
        # Keep the method on the subtype's source event notes when no channel is
        # available; result rows still carry their own method_id.
        cur.execute(
            """
            UPDATE observation.source_event
               SET notes = COALESCE(notes, '') || %s
             WHERE source_event_id = %s
            """,
            (f" method={method_code}", source_event_id),
        )


def insert_source_sampler(
    cur: Any,
    *,
    source_event_id: int,
    instrument_serial: str,
    program_code: str | None,
    bottle_no: str | None,
) -> None:
    instrument_serial = optional_text(instrument_serial, "serial_number") or ""
    program_code = optional_text(program_code, "program_code")
    bottle_no = optional_text(bottle_no, "bottle_no")
    cur.execute(
        """
        INSERT INTO observation.source_sampler
            (source_event_id, instrument_serial, program_code, bottle_no)
        VALUES (%s, %s, %s, %s)
        ON CONFLICT (source_event_id) DO NOTHING
        """,
        (source_event_id, instrument_serial, program_code, bottle_no),
    )


def upsert_lab_order(
    cur: Any,
    *,
    order_number: str,
    laboratory_code: str | None,
    ordered_at: datetime | None,
    received_at: datetime | None,
) -> int:
    laboratory_code = optional_text(laboratory_code, "lab_order.laboratory")
    laboratory_id = (
        upsert_laboratory(cur, laboratory_code) if laboratory_code else None
    )
    cur.execute(
        """
        INSERT INTO observation.lab_order
            (order_number, laboratory_id, ordered_at, received_at)
        VALUES (%s, %s, %s, %s)
        ON CONFLICT (order_number) DO UPDATE SET
            laboratory_id = COALESCE(EXCLUDED.laboratory_id, observation.lab_order.laboratory_id),
            ordered_at = COALESCE(EXCLUDED.ordered_at, observation.lab_order.ordered_at),
            received_at = COALESCE(EXCLUDED.received_at, observation.lab_order.received_at)
        RETURNING lab_order_id
        """,
        (order_number, laboratory_id, ordered_at, received_at),
    )
    return _fetch_id(cur, f"lab order id for {order_number!r}")


def insert_lab_sample(
    cur: Any,
    *,
    lab_order_id: int,
    sample_reference: str,
    location_id: int,
    collected_at: datetime,
    collection_source_id: int,
    matrix: str | None,
    depth_m: float | None,
) -> int:
    matrix = optional_text(matrix, "matrix")
    cur.execute(
        """
        INSERT INTO observation.lab_sample
            (lab_order_id, sample_reference, location_id, collected_at,
             collection_source_id, matrix, depth_m)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (lab_order_id, sample_reference) DO NOTHING
        RETURNING sample_id
        """,
        (
            lab_order_id,
            sample_reference,
            location_id,
            collected_at,
            collection_source_id,
            matrix,
            Decimal(str(depth_m)) if depth_m is not None else None,
        ),
    )
    try:
        return _fetch_id(cur, f"sample id for {sample_reference!r}")
    except ObservationLoadError:
        cur.execute(
            """
            SELECT sample_id
              FROM observation.lab_sample
             WHERE lab_order_id = %s AND sample_reference = %s
            """,
            (lab_order_id, sample_reference),
        )
        return _fetch_id(cur, f"sample id for {sample_reference!r}")


def insert_source_lab(
    cur: Any,
    *,
    source_event_id: int,
    lab_order_id: int,
    sample_id: int,
    laboratory_code: str | None,
    analyzed_at: datetime | None,
    reported_at: datetime | None,
) -> None:
    laboratory_code = optional_text(laboratory_code, "lab_order.laboratory")
    cur.execute(
        """
        INSERT INTO observation.source_lab
            (source_event_id, lab_order_id, sample_id, laboratory_id,
             analyzed_at, reported_at)
        VALUES (%s, %s, %s, %s, %s, %s)
        ON CONFLICT (source_event_id) DO NOTHING
        """,
        (
            source_event_id,
            lab_order_id,
            sample_id,
            upsert_laboratory(cur, laboratory_code) if laboratory_code else None,
            analyzed_at,
            reported_at,
        ),
    )


def insert_typed_result(
    cur: Any,
    *,
    observed_at: datetime,
    location_id: int,
    parameter_code: str,
    unit_code: str,
    value_kind: str,
    source_event_id: int,
    source_file_id: int | None,
    observation_key: str,
    source_record_key: str,
    method_code: str | None,
    fraction_type_code: str | None = None,
    quality_flag_code: str | None = None,
    numeric_value: float | None = None,
    text_value: str | None = None,
    detection_flag_code: str | None = None,
    reporting_limit: float | None = None,
    replicate_no: int = 1,
    extra: Mapping[str, Any] | None = None,
) -> tuple[bool, int | None]:
    """Insert one typed result, retiring the current row for its logical key."""

    if value_kind not in ("numeric", "text", "categorical", "nondetect"):
        raise ObservationLoadError(f"invalid value kind {value_kind!r}")
    text_value = optional_text(text_value, "value_text")
    method_code = optional_text(method_code, "method_code")
    fraction_type_code = optional_text(fraction_type_code, "fraction_type_code")
    quality_flag_code = optional_text(quality_flag_code, "quality_flag_code")
    detection_flag_code = optional_text(detection_flag_code, "detection_flag_code")

    if source_file_id is None:
        incoming_received_at = None
    else:
        cur.execute(
            "SELECT received_at FROM observation.source_file WHERE source_file_id = %s",
            (source_file_id,),
        )
        incoming_row = cur.fetchone()
        incoming_received_at = incoming_row[0] if incoming_row is not None else None

    cur.execute(
        """
        SELECT r.result_id, r.revision_no, r.observed_at, sf.received_at
          FROM observation.result r
          LEFT JOIN observation.source_file sf
            ON sf.source_file_id = r.source_file_id
         WHERE r.observation_key = %s
           AND r.replicate_no = %s
           AND r.is_current
        """,
        (observation_key, replicate_no),
    )
    current = cur.fetchone()
    if current is not None:
        cur.execute(
            """
            SELECT result_id
              FROM observation.result
             WHERE observation_key = %s
               AND replicate_no = %s
               AND is_current
               AND source_event_id = %s
               AND source_record_key = %s
            """,
            (observation_key, replicate_no, source_event_id, source_record_key),
        )
        if cur.fetchone() is not None:
            return False, None

        current_received_at = current[3]
        if (
            isinstance(incoming_received_at, datetime)
            and isinstance(current_received_at, datetime)
            and incoming_received_at < current_received_at
        ):
            # An older download re-imported later must not replace newer data.
            return False, None

        old_result_id = int(current[0])
        revision_no = int(current[1]) + 1
        cur.execute(
            """
            UPDATE observation.result
               SET is_current = false
             WHERE result_id = %s AND observed_at = %s
            """,
            (old_result_id, current[2]),
        )
    else:
        old_result_id = None
        revision_no = 1

    cur.execute(
        """
        INSERT INTO observation.result (
            observed_at, location_id, parameter_id, unit_id, observation_key,
            source_event_id, source_file_id, value_kind, value_num, value_text,
            detection_flag_id, reporting_limit, method_id, fraction_type_id,
            quality_flag_id, replicate_no, revision_no, is_current,
            supersedes_result_id, source_record_key, extra
        )
        VALUES (
            %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
            %s, %s, %s, %s, %s, %s, %s, true, %s, %s, %s
        )
        """,
        (
            observed_at,
            location_id,
            lookup_parameter_id(cur, parameter_code),
            lookup_unit_id(cur, unit_code),
            observation_key,
            source_event_id,
            source_file_id,
            value_kind,
            Decimal(str(numeric_value)) if numeric_value is not None else None,
            text_value,
            (
                lookup_detection_flag(cur, detection_flag_code)
                if detection_flag_code
                else None
            ),
            Decimal(str(reporting_limit)) if reporting_limit is not None else None,
            lookup_method_id(cur, method_code) if method_code else None,
            (
                lookup_fraction_type_id(cur, fraction_type_code)
                if fraction_type_code
                else None
            ),
            (
                lookup_quality_flag_id(cur, quality_flag_code)
                if quality_flag_code
                else None
            ),
            replicate_no,
            revision_no,
            old_result_id,
            source_record_key,
            jsonb(extra),
        ),
    )
    return True, old_result_id


def lookup_quality_flag_id(cur: Any, code: str) -> int:
    cur.execute(
        "SELECT quality_flag_id FROM observation.quality_flag WHERE code = %s",
        (code,),
    )
    return _fetch_id(cur, f"quality flag {code!r}")


def lookup_detection_flag(cur: Any, code: str) -> int:
    return lookup_detection_flag_id(cur, code)
