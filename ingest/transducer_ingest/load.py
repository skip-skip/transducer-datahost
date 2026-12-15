"""Load validated .xle files into the canonical observation schema.

The loader reuses the Phase 2 parser and validator, then writes a generic source
file, an instrument source event, and typed numeric results. Each file is its
own transaction so a bad file cannot roll back the rest of the run. Newer
downloads of the same logical observation retire the prior current row and add
a revision instead of overwriting history.

Until the curated cutover, logger loads also mirror the legacy ``transducer``
tables in the same transaction. That keeps ``/points`` and ``/imports`` useful
while the dashboard still depends on them; the mirror is removed at cutover.

A dry run executes the same path inside one transaction and rolls it back at
the end, so the reported new/overlapping counts are exact without leaving any
persistent changes behind.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from . import observation
from .observation import ObservationLoadError
from .parse_xle import ParsedFile, parse_xle
from .validate import Status, validate_file

if TYPE_CHECKING:  # pragma: no cover - imported only for type checking
    from psycopg import Connection

DEFAULT_SITE_TIMEZONE = "America/New_York"
COORDINATE_SCALE = Decimal("0.000001")

SOURCE_FILE_STATUS = {
    Status.IMPORTED: "imported",
    Status.WARNING: "warning",
    Status.EMPTY: "empty",
    Status.ERROR: "error",
    Status.SKIPPED_COMPENSATED: "skipped_compensated",
    Status.SKIPPED_DUPLICATE: "skipped_duplicate",
}


class _DryRunRollback(Exception):
    """Sentinel used to roll back the single dry-run transaction."""


@dataclass(frozen=True)
class PreparedFile:
    path: Path
    parsed: ParsedFile
    status: Status
    warnings: tuple[str, ...]
    error: str | None
    download_time: datetime


@dataclass
class FileLoadResult:
    filename: str
    status: Status
    log_count: int
    reading_count: int
    new_rows: int
    overlapping_rows: int
    duplicate_file: bool
    warnings: list[str] = field(default_factory=list)
    error: str | None = None
    # The observation.source_file row, including an existing row for a duplicate
    # SHA. This is the id referenced by ingest.job.file_id.
    file_id: int | None = None


@dataclass
class LoadSummary:
    dry_run: bool
    files_total: int
    compensated_files: int
    uncompensated_files: int
    imported_files: int
    warning_files: int
    empty_files: int
    error_files: int
    duplicate_files: int
    redundant_files: int
    new_readings: int
    overlapping_readings: int
    unique_samples: int
    results: list[FileLoadResult] = field(default_factory=list)


def parse_since(
    value: str | None, *, site_timezone: str = DEFAULT_SITE_TIMEZONE
) -> datetime | None:
    """Parse a ``--since`` value into a naive local datetime.

    Accepts ``YYYY-MM-DD``, ``YYYY/MM/DD``, the same forms with a time, and
    ISO-8601. ``--since`` filters on the header download time.
    """

    if value is None or not value.strip():
        return None

    text = value.strip()
    for fmt in (
        "%Y-%m-%d",
        "%Y/%m/%d",
        "%Y-%m-%d %H:%M:%S",
        "%Y/%m/%d %H:%M:%S",
    ):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"invalid --since value {value!r}") from exc
    if parsed.tzinfo is not None:
        # XLE download times are naive site-local values. Compare like with like.
        return parsed.astimezone(ZoneInfo(site_timezone)).replace(tzinfo=None)
    return parsed


def derive_location(name: str) -> tuple[str, bool]:
    """Return ``(base_location, is_aquifer_test)`` for a header location."""

    trimmed = name.strip()
    if trimmed.endswith("_AT"):
        return trimmed[:-3], True
    return trimmed, False


def prepare_files(
    paths: Iterable[Path],
    *,
    since: datetime | None = None,
) -> list[PreparedFile]:
    """Parse, validate, filter, and order files for loading.

    Ordering matches the report: ascending download time, then filename. A file
    with no header download time uses its modification time.
    """

    prepared: list[PreparedFile] = []
    for path in paths:
        parsed = parse_xle(path)
        status, warnings, error = validate_file(parsed)
        download_time = _effective_download_time(path, parsed)
        if since is not None and download_time < since:
            continue
        prepared.append(
            PreparedFile(
                path=path,
                parsed=parsed,
                status=status,
                warnings=tuple(warnings),
                error=error,
                download_time=download_time,
            )
        )

    prepared.sort(
        key=lambda item: (item.download_time, item.parsed.metadata.filename)
    )
    return prepared


def load_export(
    conn: Connection,
    prepared: Sequence[PreparedFile],
    *,
    dry_run: bool = False,
    site_timezone: str = DEFAULT_SITE_TIMEZONE,
    record_failures: bool = True,
) -> LoadSummary:
    """Load prepared files and return per-file and aggregate results.

    ``record_failures`` keeps the historical CLI behavior of writing a
    best-effort source-file error row. The service worker calls
    :func:`load_one` instead, because a transient database failure must be
    retryable and must not leave a row that looks like a duplicate next time.
    """

    results: list[FileLoadResult] = []

    if dry_run:
        try:
            with conn.transaction():
                for item in prepared:
                    try:
                        with conn.transaction():
                            results.append(_load_file(conn, item, site_timezone))
                    except Exception as exc:  # noqa: BLE001 - report and continue
                        results.append(_failure_result(item, exc))
                        if record_failures:
                            _record_failure(conn, item, exc, site_timezone)
                    raise _DryRunRollback
        except _DryRunRollback:
            pass
    else:
        for item in prepared:
            try:
                with conn.transaction():
                    results.append(_load_file(conn, item, site_timezone))
            except Exception as exc:  # noqa: BLE001 - report and continue
                results.append(_failure_result(item, exc))
                if record_failures:
                    _record_failure(conn, item, exc, site_timezone)

    return _summarize(results, prepared, dry_run)


def load_one(
    conn: Connection,
    path: Path,
    *,
    site_timezone: str = DEFAULT_SITE_TIMEZONE,
    source_type: str = "instrument_continuous",
) -> FileLoadResult:
    """Parse, validate, and load a single file in its own transaction.

    This is the service worker entry point. Parse/validation errors are
    terminal and are recorded as source-file audit rows exactly as the CLI did
    for ``import_file``. A database or connection error is allowed to propagate
    so the worker can retry without writing a blocking duplicate row.
    """

    if source_type != "instrument_continuous":
        raise ValueError(f"unsupported logger source type {source_type!r}")

    prepared = prepare_files([path])
    if not prepared:
        raise ValueError(f"no loadable file at {path}")
    item = prepared[0]
    with conn.transaction():
        return _load_file(conn, item, site_timezone)


def _load_file(
    conn: Connection,
    item: PreparedFile,
    site_timezone: str,
) -> FileLoadResult:
    metadata = item.parsed.metadata
    parsed = item.parsed

    with conn.cursor() as cur:
        source_file_id = observation.source_file_id_by_sha(cur, metadata.sha256)
        legacy_file_id = _legacy_file_id_by_sha(cur, metadata.sha256)
        if source_file_id is not None and legacy_file_id is not None:
            return FileLoadResult(
                filename=metadata.filename,
                status=Status.SKIPPED_DUPLICATE,
                log_count=parsed.log_count,
                reading_count=len(parsed.readings),
                new_rows=0,
                overlapping_rows=0,
                duplicate_file=True,
                warnings=list(item.warnings),
                file_id=source_file_id,
            )

        received_at = _received_at(item.download_time, site_timezone)
        if source_file_id is None:
            source_file_id = observation.insert_source_file(
                cur,
                source_type="instrument_continuous",
                filename=metadata.filename,
                sha256=metadata.sha256,
                byte_size=observation.byte_size(item.path),
                received_at=received_at,
                status=SOURCE_FILE_STATUS[item.status],
                error=_audit_error(item),
                extra=_source_file_extra(item),
            )
        if legacy_file_id is None:
            _legacy_upsert_logger(cur, metadata)
            legacy_location_id = (
                _legacy_upsert_location(cur, metadata, site_timezone)
                if metadata.location
                else None
            )
            legacy_file_id = _legacy_insert_import_file(cur, item, legacy_location_id)

        if item.status in (
            Status.SKIPPED_COMPENSATED,
            Status.ERROR,
            Status.EMPTY,
        ):
            observation.update_source_file_status(
                cur,
                source_file_id,
                status=SOURCE_FILE_STATUS[item.status],
                error=_audit_error(item),
                parsed_log=parsed.log_count,
            )
            # The legacy schema requires parsed_log = 0 for compensated files;
            # the original loader returned before updating this audit row.
            _legacy_update_import_file(
                cur,
                legacy_file_id,
                status=item.status.value,
                error=_audit_error(item),
                parsed_log=(
                    0 if item.status is Status.SKIPPED_COMPENSATED else parsed.log_count
                ),
            )
            return FileLoadResult(
                filename=metadata.filename,
                status=item.status,
                log_count=parsed.log_count,
                reading_count=len(parsed.readings),
                new_rows=0,
                overlapping_rows=0,
                duplicate_file=False,
                warnings=list(item.warnings),
                error=item.error,
                file_id=source_file_id,
            )

        if not metadata.serial_number or not metadata.location or not metadata.channels:
            error = "logger file is missing serial number, location, or channel metadata"
            observation.update_source_file_status(
                cur,
                source_file_id,
                status=Status.ERROR.value,
                error=error,
                parsed_log=parsed.log_count,
            )
            _legacy_update_import_file(
                cur,
                legacy_file_id,
                status=Status.ERROR.value,
                error=error,
                parsed_log=parsed.log_count,
            )
            return FileLoadResult(
                filename=metadata.filename,
                status=Status.ERROR,
                log_count=parsed.log_count,
                reading_count=len(parsed.readings),
                new_rows=0,
                overlapping_rows=0,
                duplicate_file=False,
                warnings=list(item.warnings),
                error=error,
                file_id=source_file_id,
            )

        observation.upsert_instrument(cur, metadata)
        location_id = observation.upsert_location_with_coordinates(
            cur,
            metadata.location,
            site_timezone,
            metadata.latitude,
            metadata.longitude,
        )
        source_event_id = observation.insert_logger_source_event(
            cur,
            source_file_id=source_file_id,
            location_id=location_id,
            serial_number=metadata.serial_number,
            channels=tuple(channel.channel_no for channel in metadata.channels),
            sha256=metadata.sha256,
        )
        method_id = observation.lookup_method_id(cur, "logger")

        channel_meta: dict[int, tuple[int, int]] = {}
        new_rows = 0
        overlapping_rows = 0
        for reading in parsed.readings:
            if reading.channel_no not in channel_meta:
                channel_id = observation.upsert_channel(
                    cur,
                    serial_number=metadata.serial_number,
                    channel_no=reading.channel_no,
                    identification=reading.identification,
                    unit_code=reading.unit,
                )
                cur.execute(
                    """
                    SELECT parameter_id, unit_id
                      FROM observation.instrument_channel
                     WHERE channel_id = %s
                    """,
                    (channel_id,),
                )
                row = cur.fetchone()
                if row is None:  # pragma: no cover - upsert always returns a row
                    raise ObservationLoadError(
                        f"channel {reading.channel_no} disappeared during load"
                    )
                channel_meta[reading.channel_no] = (int(row[0]), int(row[1]))

            parameter_id, unit_id = channel_meta[reading.channel_no]
            observed_at = observation.localize_to_utc(reading.ts, site_timezone)
            observation_key = (
                f"instrument:{metadata.serial_number}:"
                f"{reading.channel_no}:{observed_at.isoformat()}"
            )
            source_record_key = (
                f"{metadata.sha256}:{reading.channel_no}:{reading.ts.isoformat()}"
            )
            created, _ = observation.insert_numeric_result(
                cur,
                observed_at=observed_at,
                location_id=location_id,
                parameter_id=parameter_id,
                unit_id=unit_id,
                value=reading.value,
                source_event_id=source_event_id,
                source_file_id=source_file_id,
                observation_key=observation_key,
                source_record_key=source_record_key,
                method_id=method_id,
                extra={"channel_no": reading.channel_no},
            )
            if created:
                new_rows += 1
            else:
                overlapping_rows += 1

        _legacy_upsert_logger(cur, metadata)
        _legacy_upsert_location(cur, metadata, site_timezone)
        legacy_series = _legacy_upsert_series(cur, metadata)
        legacy_rows = [
            (legacy_series[reading.channel_no], reading.ts, reading.value)
            for reading in parsed.readings
            if reading.channel_no in legacy_series
        ]
        if legacy_rows:
            _legacy_upsert_readings(cur, legacy_rows, legacy_file_id)

        observation.update_source_file_status(
            cur,
            source_file_id,
            status=SOURCE_FILE_STATUS[item.status],
            error=_audit_error(item),
            parsed_log=parsed.log_count,
        )
        _legacy_update_import_file(
            cur,
            legacy_file_id,
            status=item.status.value,
            error=_audit_error(item),
            parsed_log=parsed.log_count,
        )

    return FileLoadResult(
        filename=metadata.filename,
        status=item.status,
        log_count=parsed.log_count,
        reading_count=len(parsed.readings),
        new_rows=new_rows,
        overlapping_rows=overlapping_rows,
        duplicate_file=False,
        warnings=list(item.warnings),
        error=item.error,
        file_id=source_file_id,
    )


def _received_at(download_time: datetime, site_timezone: str) -> datetime:
    """Convert the audit download time, falling back to now for odd headers."""

    try:
        return observation.localize_to_utc(download_time, site_timezone)
    except (ObservationLoadError, ValueError):
        from datetime import UTC

        return datetime.now(UTC)


# ---------------------------------------------------------------------------
# Temporary legacy mirror. Remove these helpers with the curated cutover.
# ---------------------------------------------------------------------------


def _legacy_file_id_by_sha(cur: Any, sha256: str) -> int | None:
    cur.execute(
        "SELECT file_id FROM transducer.import_file WHERE sha256 = %s",
        (sha256,),
    )
    row = cur.fetchone()
    return None if row is None else int(row[0])


def _legacy_upsert_logger(cur: Any, metadata: Any) -> None:
    if not metadata.serial_number:
        return
    cur.execute(
        """
        INSERT INTO transducer.logger
            (serial_number, instrument_type, model_number, firmware,
             project_id, last_seen)
        VALUES (%s, %s, %s, %s, %s, now())
        ON CONFLICT (serial_number) DO UPDATE SET
            instrument_type = COALESCE(
                EXCLUDED.instrument_type, transducer.logger.instrument_type
            ),
            model_number = COALESCE(
                EXCLUDED.model_number, transducer.logger.model_number
            ),
            firmware = COALESCE(EXCLUDED.firmware, transducer.logger.firmware),
            project_id = COALESCE(
                EXCLUDED.project_id, transducer.logger.project_id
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


def _legacy_upsert_location(
    cur: Any, metadata: Any, site_timezone: str
) -> int:
    name = metadata.location.strip()
    base_location, is_aquifer_test = derive_location(name)
    if not base_location:
        raise ObservationLoadError(f"invalid location name {name!r}")

    cur.execute(
        """
        INSERT INTO transducer.location
            (name, base_location, is_aquifer_test, latitude, longitude, timezone)
        VALUES (%s, %s, %s, %s, %s, %s)
        ON CONFLICT (name) DO UPDATE SET
            latitude = COALESCE(EXCLUDED.latitude, transducer.location.latitude),
            longitude = COALESCE(
                EXCLUDED.longitude, transducer.location.longitude
            )
        RETURNING location_id
        """,
        (
            name,
            base_location,
            is_aquifer_test,
            _legacy_coordinate(metadata.latitude),
            _legacy_coordinate(metadata.longitude),
            site_timezone,
        ),
    )
    return _legacy_fetch_int(cur, f"legacy location id for {name!r}")


def _legacy_upsert_series(cur: Any, metadata: Any) -> dict[int, int]:
    if not metadata.serial_number:
        raise ObservationLoadError("cannot create legacy series without a serial number")

    series_ids: dict[int, int] = {}
    for channel in metadata.channels:
        cur.execute(
            """
            INSERT INTO transducer.series
                (serial_number, channel_no, identification, unit, data_kind)
            VALUES (%s, %s, %s, %s, 'uncompensated')
            ON CONFLICT
                (serial_number, channel_no, identification, unit, data_kind)
            DO UPDATE SET identification = EXCLUDED.identification
            RETURNING series_id
            """,
            (
                metadata.serial_number,
                channel.channel_no,
                channel.identification,
                channel.unit,
            ),
        )
        series_ids[channel.channel_no] = _legacy_fetch_int(
            cur, f"legacy series id for channel {channel.channel_no}"
        )
    return series_ids


def _legacy_insert_import_file(
    cur: Any, item: PreparedFile, location_id: int | None
) -> int:
    metadata = item.parsed.metadata
    cur.execute(
        """
        INSERT INTO transducer.import_file
            (filename, sha256, download_time, serial_number, location_id,
             start_time, stop_time, num_log, parsed_log, is_compensated,
             data_kind, status, error)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 0, %s, %s, %s, %s)
        ON CONFLICT (sha256) DO NOTHING
        RETURNING file_id
        """,
        (
            metadata.filename,
            metadata.sha256,
            item.download_time,
            metadata.serial_number,
            location_id,
            metadata.start_time,
            metadata.stop_time,
            metadata.num_log,
            metadata.is_compensated,
            "compensated" if metadata.is_compensated else "uncompensated",
            item.status.value,
            _audit_error(item),
        ),
    )
    row = cur.fetchone()
    if row is None:
        # A pre-re-ingest legacy row is expected and reused.
        existing = _legacy_file_id_by_sha(cur, metadata.sha256)
        if existing is None:  # pragma: no cover - conflict means the row exists
            raise ObservationLoadError(
                f"duplicate legacy sha256 for {metadata.filename}"
            )
        return existing
    return int(row[0])


def _legacy_update_import_file(
    cur: Any,
    file_id: int,
    *,
    status: str,
    error: str | None,
    parsed_log: int,
) -> None:
    cur.execute(
        """
        UPDATE transducer.import_file
           SET status = %s, error = %s, parsed_log = %s
         WHERE file_id = %s
        """,
        (status, error, parsed_log, file_id),
    )


def _legacy_upsert_readings(
    cur: Any,
    rows: Sequence[tuple[int, datetime, float]],
    file_id: int,
) -> None:
    cur.execute(
        """
        CREATE TEMP TABLE IF NOT EXISTS legacy_staging_reading (
            series_id bigint NOT NULL,
            ts timestamp(3) NOT NULL,
            value double precision NOT NULL
        ) ON COMMIT DROP
        """
    )
    cur.execute("TRUNCATE legacy_staging_reading")
    with cur.copy(
        "COPY legacy_staging_reading (series_id, ts, value) FROM STDIN"
    ) as copy:
        for row in rows:
            copy.write_row(row)
    cur.execute(
        """
        INSERT INTO transducer.reading (series_id, ts, value, file_id)
        SELECT series_id, ts, value, %s FROM legacy_staging_reading
        ON CONFLICT (series_id, ts) DO UPDATE
           SET value = EXCLUDED.value, file_id = EXCLUDED.file_id
         WHERE EXCLUDED.file_id > transducer.reading.file_id
        """,
        (file_id,),
    )


def _legacy_fetch_int(cur: Any, what: str) -> int:
    row = cur.fetchone()
    if row is None:
        raise ObservationLoadError(f"expected a row for {what}")
    return int(row[0])


def _legacy_coordinate(value: float | None) -> Decimal | None:
    if value is None:
        return None
    return Decimal(str(value)).quantize(COORDINATE_SCALE)


def _record_failure(
    conn: Connection,
    item: PreparedFile,
    exc: Exception,
    site_timezone: str,
) -> None:
    """Best-effort source-file audit row for an unexpected database failure."""

    try:
        with conn.transaction():
            with conn.cursor() as cur:
                metadata = item.parsed.metadata
                source_file_id = observation.source_file_id_by_sha(cur, metadata.sha256)
                if source_file_id is None:
                    source_file_id = observation.insert_source_file(
                        cur,
                        source_type="instrument_continuous",
                        filename=metadata.filename,
                        sha256=metadata.sha256,
                        byte_size=observation.byte_size(item.path),
                        received_at=_received_at(item.download_time, site_timezone),
                        status="error",
                        error=f"database error: {exc}",
                        extra=_source_file_extra(item),
                    )
                observation.update_source_file_status(
                    cur,
                    source_file_id,
                    status="error",
                    error=f"database error: {exc}",
                    parsed_log=item.parsed.log_count,
                )
                legacy_file_id = _legacy_file_id_by_sha(cur, metadata.sha256)
                if legacy_file_id is None:
                    _legacy_upsert_logger(cur, metadata)
                    legacy_location_id = (
                        _legacy_upsert_location(cur, metadata, site_timezone)
                        if metadata.location
                        else None
                    )
                    legacy_file_id = _legacy_insert_import_file(
                        cur, item, legacy_location_id
                    )
                _legacy_update_import_file(
                    cur,
                    legacy_file_id,
                    status=Status.ERROR.value,
                    error=f"database error: {exc}",
                    parsed_log=item.parsed.log_count,
                )
    except Exception:  # noqa: BLE001 - never mask the original failure
        pass


def _failure_result(item: PreparedFile, exc: Exception) -> FileLoadResult:
    return FileLoadResult(
        filename=item.parsed.metadata.filename,
        status=Status.ERROR,
        log_count=item.parsed.log_count,
        reading_count=len(item.parsed.readings),
        new_rows=0,
        overlapping_rows=0,
        duplicate_file=False,
        warnings=list(item.warnings),
        error=f"database error: {exc}",
    )


def _summarize(
    results: Sequence[FileLoadResult],
    prepared: Sequence[PreparedFile],
    dry_run: bool,
) -> LoadSummary:
    compensated = sum(
        1 for item in prepared if item.parsed.metadata.is_compensated
    )

    unique_samples: set[tuple[str | None, datetime]] = set()
    for item in prepared:
        if item.status in (Status.SKIPPED_COMPENSATED, Status.ERROR):
            continue
        serial = item.parsed.metadata.serial_number
        for reading in item.parsed.readings:
            unique_samples.add((serial, reading.ts))

    return LoadSummary(
        dry_run=dry_run,
        files_total=len(prepared),
        compensated_files=compensated,
        uncompensated_files=len(prepared) - compensated,
        imported_files=sum(
            1 for result in results if result.status is Status.IMPORTED
        ),
        warning_files=sum(
            1 for result in results if result.status is Status.WARNING
        ),
        empty_files=sum(1 for result in results if result.status is Status.EMPTY),
        error_files=sum(1 for result in results if result.status is Status.ERROR),
        duplicate_files=sum(1 for result in results if result.duplicate_file),
        redundant_files=_redundant_file_count(prepared),
        new_readings=sum(result.new_rows for result in results),
        overlapping_readings=sum(
            result.overlapping_rows for result in results
        ),
        unique_samples=len(unique_samples),
        results=list(results),
    )


def _audit_error(item: PreparedFile) -> str | None:
    if item.error:
        return item.error
    if item.warnings:
        return "; ".join(item.warnings)
    return None


def _source_file_extra(item: PreparedFile) -> dict[str, object]:
    """Keep legacy-compatible header details on the generic source-file row.

    These values are advisory metadata. They let the Phase 10 compatibility views
    reproduce the old `transducer.import_file` columns without making the legacy
    columns part of the canonical observation model.
    """

    metadata = item.parsed.metadata
    extra: dict[str, object] = {
        "download_time": item.download_time.isoformat(),
        "serial_number": metadata.serial_number,
        "location": metadata.location,
        "num_log": metadata.num_log,
        "is_compensated": metadata.is_compensated,
        "data_kind": "compensated" if metadata.is_compensated else "uncompensated",
    }
    if metadata.start_time is not None:
        extra["start_time"] = metadata.start_time.isoformat()
    if metadata.stop_time is not None:
        extra["stop_time"] = metadata.stop_time.isoformat()
    return extra


def _redundant_file_count(prepared: Sequence[PreparedFile]) -> int:
    """Count uncompensated files whose readings were all seen earlier.

    This mirrors the report's definition, so a fresh load and the database-free
    report agree on the expected 31 fully redundant files.
    """

    seen: set[tuple[str | None, int, datetime]] = set()
    redundant = 0
    for item in prepared:
        metadata = item.parsed.metadata
        if metadata.is_compensated or item.status is Status.ERROR:
            continue
        if not item.parsed.readings:
            continue
        serial = metadata.serial_number
        keys = {
            (serial, reading.channel_no, reading.ts)
            for reading in item.parsed.readings
        }
        if keys <= seen:
            redundant += 1
        else:
            seen |= keys
    return redundant


def _effective_download_time(path: Path, parsed: ParsedFile) -> datetime:
    if parsed.metadata.download_time is not None:
        return parsed.metadata.download_time
    try:
        return datetime.fromtimestamp(path.stat().st_mtime)
    except OSError:
        return datetime.now()
