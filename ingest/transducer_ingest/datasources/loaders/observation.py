from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from ..models import SourceConfig
from ..runtime import CanonicalBatch, RawBatch

if TYPE_CHECKING:
    pass


class DatasourceLoadError(ValueError):
    """Raised when a canonical datasource batch cannot be loaded."""


def _parse_observed_at(value: str | None) -> datetime:
    if not value:
        raise DatasourceLoadError("canonical record is missing observed_at")
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except Exception as exc:
        raise DatasourceLoadError(f"invalid observed_at {value!r}") from exc
    if dt.tzinfo is None:
        raise DatasourceLoadError(f"observed_at must include timezone/offset: {value!r}")
    return dt.astimezone(UTC)


def _obs():
    from ... import observation  # lazy: keeps datasource dry-run/tests light

    return observation


def _ensure_method(cur: Any, code: str, name: str | None = None) -> int:
    cur.execute(
        """
        INSERT INTO observation.method (code, name)
        VALUES (%s, %s)
        ON CONFLICT (code) DO UPDATE SET name = COALESCE(EXCLUDED.name, observation.method.name)
        RETURNING method_id
        """,
        (code, name or code),
    )
    row = cur.fetchone()
    if row is None:
        raise DatasourceLoadError(f"could not resolve method {code!r}")
    return int(row[0])


def _ensure_parameter(cur: Any, code: str) -> int:
    cur.execute("SELECT parameter_id FROM observation.parameter WHERE code = %s", (code,))
    row = cur.fetchone()
    if row is None:
        cur.execute(
            """
            INSERT INTO observation.parameter (code, name)
            VALUES (%s, %s)
            ON CONFLICT (code) DO UPDATE SET name = EXCLUDED.name
            RETURNING parameter_id
            """,
            (code, code.replace("_", " ").title()),
        )
        row = cur.fetchone()
        if row is None:
            raise DatasourceLoadError(f"could not resolve parameter {code!r}")
    return int(row[0])


def _ensure_unit(cur: Any, code: str) -> int:
    cur.execute("SELECT unit_id FROM observation.unit WHERE code = %s", (code,))
    row = cur.fetchone()
    if row is not None:
        return int(row[0])
    # Minimal additive unit creation for datasource-driven values.
    symbol = code
    dimension = "unknown"
    cur.execute(
        """
        INSERT INTO observation.unit (code, symbol, dimension)
        VALUES (%s, %s, %s)
        ON CONFLICT (code) DO UPDATE SET symbol = EXCLUDED.symbol
        RETURNING unit_id
        """,
        (code, symbol, dimension),
    )
    row = cur.fetchone()
    if row is None:
        raise DatasourceLoadError(f"could not resolve unit {code!r}")
    return int(row[0])


def _ensure_parameter_unit(cur: Any, parameter_id: int, unit_id: int) -> None:
    cur.execute(
        """
        INSERT INTO observation.parameter_unit (parameter_id, unit_id, is_canonical)
        VALUES (%s, %s, false)
        ON CONFLICT (parameter_id, unit_id) DO NOTHING
        """,
        (parameter_id, unit_id),
    )


def _get_or_create_source_event(
    cur: Any,
    *,
    source_type: str,
    source_key: str,
    source_file_id: int,
    location_id: int,
    event_at: datetime,
    notes: str | None,
) -> int:
    cur.execute(
        "SELECT source_event_id FROM observation.source_event WHERE source_key = %s",
        (source_key,),
    )
    existing = cur.fetchone()
    if existing is not None:
        return int(existing[0])

    source_type_id = _obs().lookup_source_type_id(cur, source_type)
    cur.execute(
        """
        INSERT INTO observation.source_event
            (source_type_id, source_key, source_file_id, location_id, event_at, notes)
        VALUES (%s, %s, %s, %s, %s, %s)
        ON CONFLICT (source_key) DO NOTHING
        RETURNING source_event_id
        """,
        (source_type_id, source_key, source_file_id, location_id, event_at, notes),
    )
    row = cur.fetchone()
    if row is None:
        cur.execute(
            "SELECT source_event_id FROM observation.source_event WHERE source_key = %s",
            (source_key,),
        )
        row = cur.fetchone()
    if row is None:
        raise DatasourceLoadError(f"failed to create source_event for {source_key!r}")
    return int(row[0])


def _ensure_source_instrument(cur: Any, *, source_event_id: int, acquisition_mode: str) -> None:
    cur.execute(
        """
        INSERT INTO observation.source_instrument
            (source_event_id, instrument_serial, acquisition_mode)
        VALUES (%s, NULL, %s)
        ON CONFLICT (source_event_id) DO NOTHING
        """,
        (source_event_id, acquisition_mode),
    )


def load_canonical_batch(
    conn: Any,
    *,
    source: SourceConfig,
    raw_batch: RawBatch,
    canonical: CanonicalBatch,
    artifact_path: str | None = None,
    runtime: dict[str, Any] | None = None,
    credential_refs: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Load a canonical datasource batch into observation.* idempotently.

    Runs inside the caller-provided connection/transaction. Caller controls commit.
    """
    runtime = runtime or {}
    now = datetime.now(UTC)
    source_type = source.endpoint.provenance.source_type
    if source_type not in {"instrument_continuous", "instrument_discrete"}:
        raise DatasourceLoadError(f"unsupported source_type for datasource loader: {source_type!r}")
    method_code = str(
        (source.transform.target.get("defaults") or {}).get("method_code") or "logger"
    )
    window = runtime.get("window") or {}
    run_id = str(runtime.get("run_id") or raw_batch.metadata.get("sha256") or "")

    extra = {
        "source_id": source.id,
        "source_name": source.name,
        "connector_type": raw_batch.connector_type,
        "transform_type": canonical.transform_type,
        "request": {
            "url": raw_batch.request.get("url"),
            "method": raw_batch.request.get("method"),
            "operation": raw_batch.request.get("operation"),
            "arg_names": raw_batch.request.get("arg_names"),
            "param_names": sorted((raw_batch.request.get("params") or {}).keys()),
        },
        "window": window,
        "artifact_path": artifact_path,
        "credential_refs": credential_refs or {},
        "warnings": canonical.warnings[:100],
        "run_id": run_id,
    }

    payload_sha = str(raw_batch.metadata.get("sha256") or "")
    if not payload_sha:
        raise DatasourceLoadError("raw batch is missing sha256 metadata")

    filename = f"datasource/{source.id}/{payload_sha}"

    created_results = 0
    skipped_results = 0
    event_ids: set[int] = set()

    with conn.cursor() as cur:
        existing_file_id = _obs().source_file_id_by_sha(cur, payload_sha)
        if existing_file_id is not None:
            return {
                "ok": True,
                "duplicate_payload": True,
                "source_file_id": existing_file_id,
                "source_id": source.id,
                "payload_sha256": payload_sha,
                "record_count": len(canonical.records),
                "created_results": 0,
                "skipped_results": len(canonical.records),
                "warnings": canonical.warnings[:100],
            }

        source_file_id = _obs().insert_source_file(
            cur,
            source_type=source_type,
            filename=filename,
            sha256=payload_sha,
            byte_size=raw_batch.metadata.get("byte_size"),
            received_at=now,
            status="imported" if not canonical.warnings else "warning",
            error="; ".join(canonical.warnings[:5]) if canonical.warnings else None,
            extra=extra,
        )

        method_id = _ensure_method(cur, method_code)

        max_observed_at: datetime | None = None
        grouped: dict[str, list[Any]] = {}
        for rec in canonical.records:
            grouped.setdefault(rec.source_event_key or f"{source.id}:{payload_sha}", []).append(rec)

        for event_key, records in grouped.items():
            first = records[0]
            location_code = first.location_code or source.endpoint.provenance.location_code
            if not location_code:
                raise DatasourceLoadError(
                    "canonical record missing location_code and no provenance default"
                )
            location_id = _obs().upsert_location(
                cur,
                str(location_code),
                source.endpoint.provenance.default_timezone or "UTC",
            )
            event_at = _parse_observed_at(first.observed_at)
            source_event_id = _get_or_create_source_event(
                cur,
                source_type=source_type,
                source_key=event_key,
                source_file_id=source_file_id,
                location_id=location_id,
                event_at=event_at,
                notes=f"datasource={source.id} sha256={payload_sha}",
            )
            event_ids.add(source_event_id)

            if source_type in {"instrument_continuous", "instrument_discrete"}:
                _ensure_source_instrument(
                    cur,
                    source_event_id=source_event_id,
                    acquisition_mode=(
                        "continuous" if source_type == "instrument_continuous" else "discrete"
                    ),
                )

            for rec in records:
                try:
                    if rec.parameter is None or rec.unit is None or rec.observed_at is None:
                        raise DatasourceLoadError(
                            "canonical record missing parameter/unit/observed_at"
                        )
                    if rec.value is None:
                        raise DatasourceLoadError("canonical record missing numeric value")
                    rec_location_code = rec.location_code or location_code
                    rec_location_id = location_id
                    if rec_location_code != location_code:
                        rec_location_id = _obs().upsert_location(
                            cur,
                            str(rec_location_code),
                            source.endpoint.provenance.default_timezone or "UTC",
                        )
                    parameter_id = _ensure_parameter(cur, str(rec.parameter))
                    unit_id = _ensure_unit(cur, str(rec.unit))
                    _ensure_parameter_unit(cur, parameter_id, unit_id)
                    observed_at = _parse_observed_at(rec.observed_at)
                    if max_observed_at is None or observed_at > max_observed_at:
                        max_observed_at = observed_at
                    created, _sup = _obs().insert_numeric_result(
                        cur,
                        observed_at=observed_at,
                        location_id=rec_location_id,
                        parameter_id=parameter_id,
                        unit_id=unit_id,
                        value=float(rec.value),
                        source_event_id=source_event_id,
                        source_file_id=source_file_id,
                        observation_key=rec.observation_key,
                        source_record_key=rec.source_record_key,
                        method_id=method_id,
                        extra=rec.extra or {},
                    )
                    if created:
                        created_results += 1
                    else:
                        skipped_results += 1
                except _obs().ObservationLoadError:
                    raise
                except Exception as exc:
                    raise DatasourceLoadError(
                        f"failed loading record key={rec.source_record_key!r}: {exc}"
                    ) from exc

        cur.execute(
            """
            UPDATE observation.source_file
               SET extra = extra || %s::jsonb
             WHERE source_file_id = %s
            """,
            (
                _obs().jsonb(
                    {
                        "record_count": len(canonical.records),
                        "created_results": created_results,
                        "skipped_results": skipped_results,
                        "source_event_count": len(event_ids),
                    }
                ),
                source_file_id,
            ),
        )

    return {
        "ok": True,
        "duplicate_payload": False,
        "source_file_id": source_file_id,
        "source_id": source.id,
        "payload_sha256": payload_sha,
        "record_count": len(canonical.records),
        "created_results": created_results,
        "skipped_results": skipped_results,
        "source_event_count": len(event_ids),
        "max_observed_at": max_observed_at.isoformat() if max_observed_at else None,
        "warnings": canonical.warnings[:100],
    }
