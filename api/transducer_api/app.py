"""Read-only FastAPI service over the ``transducer_read`` role.

All endpoints are parameterized SQL over the curated views. The service never
sees ``transducer_ingest`` or the admin credentials, and it has no mutation
routes.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import math
import time
from collections import OrderedDict
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from psycopg import Connection
from psycopg.rows import dict_row
from pydantic import BaseModel, Field

from . import geofig_charts
from .auth import TokenIdentity, TokenRegistry, make_bearer_dependency
from .settings import ReadSettings

logger = logging.getLogger(__name__)

TZ_CHOICES = {"local", "utc"}
CHART_CACHE_TTL_SECONDS = 60
CHART_CACHE_MAX_ENTRIES = 64
CHART_CACHE_CONTROL = f"private, max-age={CHART_CACHE_TTL_SECONDS}"
IMPORT_STATUSES = {
    "imported",
    "warning",
    "empty",
    "error",
    "skipped_duplicate",
    "skipped_compensated",
}
INTERVALS = {"hour", "day"}


class ChartRenderRequest(BaseModel):
    """Template-driven mapping and presentation settings for one chart."""

    template: str
    mapping: dict[str, str | None] = Field(default_factory=dict)
    settings: dict[str, Any] = Field(default_factory=dict)
    template_settings: dict[str, Any] = Field(default_factory=dict)
    # Renderer target: ``matplotlib`` renders a PNG, ``bokeh`` returns an
    # interactive document. The PNG endpoints keep accepting this field so a
    # single payload shape works for every chart request.
    renderer: str = "matplotlib"


class LegendRenderRequest(ChartRenderRequest):
    """A chart request plus the legend channels the pane leaves out."""

    hidden_channels: list[str] = Field(default_factory=list)
    fontsize: float = 9.0


# User-facing mapping names mapped to curated-view columns. Only these columns
# can become a chart's Color mapping, so the value can never be raw SQL.
GROUP_BY_COLUMNS = {
    "location": "location",
    "series": "series_id",
    "serial": "serial_number",
    "identification": "identification",
    "unit": "unit",
    "data_kind": "data_kind",
    "channel": "channel_no",
}
# Curated observation-view columns offered as result-chart Color mappings.
RESULT_GROUP_BY_COLUMNS = {
    "location": "location",
    "parameter": "parameter_code",
    "unit": "unit",
    "source_type": "source_type",
    "method": "method_code",
    "fraction_type": "fraction_type",
    "detection_flag": "detection_flag",
    "quality_flag": "quality_flag",
    "serial": "serial_number",
    "channel": "channel_no",
}
# Y-data maps to curated-view columns; aggregation names map to SQL functions.
# Both are whitelisted so neither setting can inject raw SQL.
Y_COLUMNS = {"value": "value"}
AGGREGATE_FUNCTIONS = {
    "mean": "avg",
    "min": "min",
    "max": "max",
    "count": "count",
    "sum": "sum",
}


def _jsonable(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (ipaddress.IPv4Address, ipaddress.IPv6Address)):
        return str(value)
    return value


def _rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{key: _jsonable(value) for key, value in row.items()} for row in rows]


def _parse_local_bound(value: str, site_timezone: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=f"invalid timestamp {value!r}; use ISO-8601",
        ) from exc
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(ZoneInfo(site_timezone)).replace(tzinfo=None)
    return parsed


def _window(start: datetime, end: datetime, max_days: int) -> None:
    if end < start:
        raise HTTPException(status_code=400, detail="end must be on or after start")
    if end - start > timedelta(days=max_days):
        raise HTTPException(
            status_code=400,
            detail=f"time window exceeds the {max_days}-day limit",
        )


def _limit(value: int, maximum: int) -> int:
    if value < 1:
        raise HTTPException(status_code=400, detail="limit must be positive")
    return min(value, maximum)


def create_app(settings: ReadSettings | None = None) -> FastAPI:
    settings = settings or ReadSettings.from_env()
    registry = TokenRegistry(settings.tokens)
    require_token = make_bearer_dependency(registry)

    app = FastAPI(
        title="Transducer read API",
        version="1.0.0",
        docs_url="/docs" if settings.docs_enabled else None,
        redoc_url=None,
        openapi_url="/openapi.json" if settings.docs_enabled else None,
    )

    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(settings.cors_origins),
            allow_methods=["GET", "POST"],
            allow_headers=["Authorization", "Content-Type"],
        )

    # Charts are expensive to render and identical requests repeat when a scene
    # opens. The cache is per-app instance, keyed only by request parameters
    # (never by credential), and bounded so a busy scene cannot grow without
    # limit.
    # Values are PNG bytes for image renders and Bokeh document JSON for
    # interactive renders; ``None`` caches an empty window.
    chart_cache: OrderedDict[
        str, tuple[float, bytes | dict[str, Any] | None]
    ] = OrderedDict()

    def _chart_cache_get(
        key: str,
    ) -> tuple[bytes | dict[str, Any] | None, bool]:
        item = chart_cache.get(key)
        if item is None:
            return None, False
        expires_at, image = item
        if expires_at <= time.monotonic():
            chart_cache.pop(key, None)
            return None, False
        chart_cache.move_to_end(key)
        return image, True

    def _chart_cache_put(
        key: str, image: bytes | dict[str, Any] | None
    ) -> None:
        chart_cache[key] = (time.monotonic() + CHART_CACHE_TTL_SECONDS, image)
        chart_cache.move_to_end(key)
        while len(chart_cache) > CHART_CACHE_MAX_ENTRIES:
            chart_cache.popitem(last=False)

    def _chart_response(
        image: bytes | dict[str, Any] | None,
    ) -> Response:
        headers = {"Cache-Control": CHART_CACHE_CONTROL}
        if image is None:
            return Response(status_code=204, headers=headers)
        if isinstance(image, dict):
            return JSONResponse(content=image, headers=headers)
        return Response(content=image, media_type="image/png", headers=headers)

    def get_conn() -> Generator[Connection, None, None]:
        conn = settings.database.connect()
        try:
            yield conn
        finally:
            conn.close()

    # Router-level authentication runs before the per-request database
    # connection, so an unauthenticated caller cannot consume connections.
    router = APIRouter(dependencies=[Depends(require_token)])

    @app.get("/health")
    def health() -> JSONResponse:
        try:
            with settings.database.connect() as conn:
                conn.execute("SELECT 1")
        except Exception:  # noqa: BLE001 - health reports, never raises
            return JSONResponse(
                status_code=503,
                content={"status": "unavailable", "database": "unavailable"},
            )
        return JSONResponse(content={"status": "ok", "database": "ok"})

    @router.get("/whoami")
    def whoami(
        identity: TokenIdentity = Depends(require_token),
    ) -> dict[str, str]:
        return {"label": identity.label}

    @router.get("/loggers")
    def loggers(
        conn: Connection = Depends(get_conn),
    ) -> dict[str, Any]:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                SELECT
                    l.serial_number,
                    l.instrument_type,
                    l.model_number,
                    l.firmware,
                    l.project_id,
                    l.first_seen,
                    l.last_seen,
                    count(DISTINCT s.series_id) AS series_count,
                    max(r.ts) AS latest_reading
                FROM transducer.logger l
                LEFT JOIN transducer.series s
                    ON s.serial_number = l.serial_number
                LEFT JOIN transducer.reading r
                    ON r.series_id = s.series_id
                GROUP BY
                    l.serial_number, l.instrument_type, l.model_number,
                    l.firmware, l.project_id, l.first_seen, l.last_seen
                ORDER BY l.serial_number
                """
            )
            return {"data": _rows(list(cur.fetchall()))}

    @router.get("/locations")
    def locations(
        conn: Connection = Depends(get_conn),
    ) -> dict[str, Any]:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                SELECT location_id, name, base_location, is_aquifer_test,
                       latitude, longitude, timezone
                FROM transducer.location
                ORDER BY name
                """
            )
            return {"data": _rows(list(cur.fetchall()))}

    @router.get("/locations/{location_id}/series")
    def location_series(
        location_id: int,
        limit: int = Query(1000),
        offset: int = 0,
        conn: Connection = Depends(get_conn),
    ) -> dict[str, Any]:
        limit = _limit(limit, settings.max_rows)
        offset = max(0, offset)
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                "SELECT 1 FROM transducer.location WHERE location_id = %s",
                (location_id,),
            )
            if cur.fetchone() is None:
                raise HTTPException(status_code=404, detail="location not found")
            # Location is not a column of `series`: it reaches readings only
            # through import_file. v_reading exposes that join to the read
            # role, so the counts below cover readings recorded at this
            # location even when the logger also served others.
            cur.execute(
                """
                SELECT
                    s.series_id, s.serial_number, s.channel_no,
                    s.identification, s.unit, s.data_kind,
                    count(*) AS reading_count,
                    min(vr.ts) AS first_reading,
                    max(vr.ts) AS last_reading
                FROM transducer.series s
                JOIN transducer.v_reading vr ON vr.series_id = s.series_id
                WHERE vr.location_id = %s
                GROUP BY s.series_id, s.serial_number, s.channel_no,
                         s.identification, s.unit, s.data_kind
                ORDER BY s.serial_number, s.channel_no, s.identification
                LIMIT %s OFFSET %s
                """,
                (location_id, limit, offset),
            )
            rows = list(cur.fetchall())
        return {
            "data": _rows(rows),
            "pagination": {"limit": limit, "offset": offset, "count": len(rows)},
        }

    @router.get("/series")
    def series(
        serial: str | None = None,
        identification: str | None = None,
        unit: str | None = None,
        data_kind: str | None = None,
        limit: int = Query(1000),
        offset: int = 0,
        conn: Connection = Depends(get_conn),
    ) -> dict[str, Any]:
        limit = _limit(limit, settings.max_rows)
        offset = max(0, offset)
        clauses: list[str] = []
        params: list[Any] = []
        for column, value in (
            ("s.serial_number", serial),
            ("s.identification", identification),
            ("s.unit", unit),
            ("s.data_kind", data_kind),
        ):
            if value is not None:
                clauses.append(f"{column} = %s")
                params.append(value)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.extend([limit, offset])

        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                f"""
                SELECT
                    s.series_id, s.serial_number, s.channel_no,
                    s.identification, s.unit, s.data_kind,
                    count(r.*) AS reading_count,
                    min(r.ts) AS first_reading,
                    max(r.ts) AS last_reading
                FROM transducer.series s
                LEFT JOIN transducer.reading r USING (series_id)
                {where}
                GROUP BY s.series_id, s.serial_number, s.channel_no,
                         s.identification, s.unit, s.data_kind
                ORDER BY s.serial_number, s.channel_no, s.identification
                LIMIT %s OFFSET %s
                """,
                tuple(params),
            )
            rows = list(cur.fetchall())
        return {
            "data": _rows(rows),
            "pagination": {"limit": limit, "offset": offset, "count": len(rows)},
        }

    @router.get("/readings")
    def readings(
        start: str,
        end: str,
        serial: str | None = None,
        channel: int | None = None,
        identification: str | None = None,
        unit: str | None = None,
        location: str | None = None,
        series_id: int | None = None,
        data_kind: str | None = None,
        tz: str = "local",
        limit: int = Query(1000),
        offset: int = 0,
        conn: Connection = Depends(get_conn),
    ) -> dict[str, Any]:
        if tz not in TZ_CHOICES:
            raise HTTPException(status_code=400, detail="tz must be local or utc")
        limit = _limit(limit, settings.max_rows)
        offset = max(0, offset)
        start_dt = _parse_local_bound(start, settings.site_timezone)
        end_dt = _parse_local_bound(end, settings.site_timezone)
        _window(start_dt, end_dt, settings.max_window_days)

        clauses = ["ts >= %s", "ts <= %s"]
        params: list[Any] = [start_dt, end_dt]
        for column, value in (
            ("serial_number", serial),
            ("channel_no", channel),
            ("identification", identification),
            ("unit", unit),
            ("location", location),
            ("series_id", series_id),
            ("data_kind", data_kind),
        ):
            if value is not None:
                clauses.append(f"{column} = %s")
                params.append(value)

        order_column = "ts_utc" if tz == "utc" else "ts"
        params.extend([limit + 1, offset])
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                f"""
                SELECT
                    series_id, serial_number, location_id, location,
                    is_aquifer_test, timezone, data_kind, channel_no,
                    identification, unit, ts, ts_utc, value, file_id,
                    filename, download_time
                FROM transducer.v_reading_utc
                WHERE {' AND '.join(clauses)}
                ORDER BY {order_column}, series_id
                LIMIT %s OFFSET %s
                """,
                tuple(params),
            )
            rows = list(cur.fetchall())

        has_more = len(rows) > limit
        rows = rows[:limit]
        return {
            "data": _rows(rows),
            "pagination": {
                "limit": limit,
                "offset": offset,
                "count": len(rows),
                "has_more": has_more,
            },
            "tz": tz,
        }

    @router.get("/readings/latest")
    def latest_readings(
        serial: str | None = None,
        channel: int | None = None,
        data_kind: str | None = None,
        limit: int = Query(1000),
        conn: Connection = Depends(get_conn),
    ) -> dict[str, Any]:
        limit = _limit(limit, settings.max_rows)
        clauses: list[str] = []
        params: list[Any] = []
        for column, value in (
            ("serial_number", serial),
            ("channel_no", channel),
            ("data_kind", data_kind),
        ):
            if value is not None:
                clauses.append(f"{column} = %s")
                params.append(value)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)

        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                f"""
                WITH latest AS (
                    SELECT DISTINCT ON (series_id) *
                    FROM transducer.v_reading_utc
                    {where}
                    ORDER BY series_id, ts DESC
                )
                SELECT *
                FROM latest
                ORDER BY serial_number, channel_no
                LIMIT %s
                """,
                tuple(params),
            )
            rows = list(cur.fetchall())
        return {
            "data": _rows(rows),
            "pagination": {"limit": limit, "count": len(rows)},
        }

    @router.get("/imports")
    def imports(
        status: str | None = None,
        serial: str | None = None,
        location: str | None = None,
        start: str | None = None,
        end: str | None = None,
        limit: int = Query(1000),
        offset: int = 0,
        conn: Connection = Depends(get_conn),
    ) -> dict[str, Any]:
        if status is not None and status not in IMPORT_STATUSES:
            raise HTTPException(status_code=400, detail="invalid status filter")
        limit = _limit(limit, settings.max_rows)
        offset = max(0, offset)

        clauses: list[str] = []
        params: list[Any] = []
        for column, value in (
            ("status", status),
            ("serial_number", serial),
            ("location", location),
        ):
            if value is not None:
                clauses.append(f"{column} = %s")
                params.append(value)
        if start is not None:
            clauses.append("download_time >= %s")
            params.append(_parse_local_bound(start, settings.site_timezone))
        if end is not None:
            clauses.append("download_time <= %s")
            params.append(_parse_local_bound(end, settings.site_timezone))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.extend([limit + 1, offset])

        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                f"""
                SELECT
                    file_id, filename, sha256, download_time, serial_number,
                    location_id, location, is_aquifer_test, start_time,
                    stop_time, num_log, parsed_log, is_compensated,
                    data_kind, status, error, imported_at
                FROM transducer.v_import
                {where}
                ORDER BY download_time DESC, file_id DESC
                LIMIT %s OFFSET %s
                """,
                tuple(params),
            )
            rows = list(cur.fetchall())

        has_more = len(rows) > limit
        rows = rows[:limit]
        return {
            "data": _rows(rows),
            "pagination": {
                "limit": limit,
                "offset": offset,
                "count": len(rows),
                "has_more": has_more,
            },
        }

    @router.get("/series/{series_id}")
    def series_detail(
        series_id: int,
        conn: Connection = Depends(get_conn),
    ) -> dict[str, Any]:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                SELECT
                    s.series_id, s.serial_number, s.channel_no,
                    s.identification, s.unit, s.data_kind,
                    count(r.*) AS reading_count,
                    min(r.ts) AS first_reading,
                    max(r.ts) AS last_reading
                FROM transducer.series s
                LEFT JOIN transducer.reading r USING (series_id)
                WHERE s.series_id = %s
                GROUP BY s.series_id, s.serial_number, s.channel_no,
                         s.identification, s.unit, s.data_kind
                """,
                (series_id,),
            )
            row = cur.fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="series not found")
        return {"data": _jsonable(row)}

    @router.get("/series/{series_id}/points")
    def series_points(
        series_id: int,
        start: str,
        end: str,
        points: int = Query(2000),
        tz: str = "local",
        location_id: int | None = None,
        conn: Connection = Depends(get_conn),
    ) -> dict[str, Any]:
        if tz not in TZ_CHOICES:
            raise HTTPException(status_code=400, detail="tz must be local or utc")
        points = _limit(points, settings.max_rows)
        start_dt = _parse_local_bound(start, settings.site_timezone)
        end_dt = _parse_local_bound(end, settings.site_timezone)
        _window(start_dt, end_dt, settings.max_window_days)

        # Optional location scope. Loggers move between locations, so one
        # series can mix deployments; filtering through v_reading_utc keeps
        # the buckets to readings recorded at the requested location.
        clauses = ["series_id = %s", "ts >= %s", "ts <= %s"]
        filter_params: list[Any] = [series_id, start_dt, end_dt]
        if location_id is not None:
            clauses.append("location_id = %s")
            filter_params.append(location_id)
        where = " AND ".join(clauses)

        # Bucket so that the inclusive [start, end] range yields at most
        # ``points`` rows, no matter how many raw readings it contains.
        span_seconds = (end_dt - start_dt).total_seconds()
        if points == 1:
            width_seconds = max(1, math.ceil(span_seconds))
        else:
            width_seconds = max(1, math.ceil(span_seconds / (points - 1)))
        width = f"{width_seconds} seconds"

        if tz == "utc":
            origin = start_dt.replace(
                tzinfo=ZoneInfo(settings.site_timezone)
            ).astimezone(UTC)
            sql = f"""
                WITH bucketed AS (
                    SELECT
                        date_bin(%s::interval, ts_utc, %s::timestamptz) AS bucket,
                        timezone,
                        value
                    FROM transducer.v_reading_utc
                    WHERE {where}
                )
                SELECT
                    bucket AT TIME ZONE max(timezone) AS ts,
                    bucket AS ts_utc,
                    avg(value) AS value,
                    min(value) AS min_value,
                    max(value) AS max_value,
                    count(*) AS n
                FROM bucketed
                GROUP BY bucket
                ORDER BY bucket
            """
            params: tuple[Any, ...] = (width, origin, *filter_params)
        else:
            sql = f"""
                WITH bucketed AS (
                    SELECT
                        date_bin(%s::interval, ts, %s::timestamp) AS bucket,
                        timezone,
                        value
                    FROM transducer.v_reading_utc
                    WHERE {where}
                )
                SELECT
                    bucket AS ts,
                    bucket AT TIME ZONE max(timezone) AS ts_utc,
                    avg(value) AS value,
                    min(value) AS min_value,
                    max(value) AS max_value,
                    count(*) AS n
                FROM bucketed
                GROUP BY bucket
                ORDER BY bucket
            """
            params = (width, start_dt, *filter_params)

        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(sql, params)
            rows = list(cur.fetchall())
        return {
            "series_id": series_id,
            "location_id": location_id,
            "points": points,
            "bucket_seconds": width_seconds,
            "tz": tz,
            "data": _rows(rows),
        }

    @router.get("/points")
    def grouped_points(
        start: str,
        end: str,
        points: int = Query(2000),
        tz: str = "local",
        group_by: str | None = None,
        y: str = "value",
        aggregation: str = "mean",
        series_id: int | None = None,
        serial: str | None = None,
        channel: int | None = None,
        identification: str | None = None,
        unit: str | None = None,
        location_id: int | None = None,
        location: str | None = None,
        data_kind: str | None = None,
        conn: Connection = Depends(get_conn),
    ) -> dict[str, Any]:
        """Bucket readings across series, optionally split by one category."""

        if tz not in TZ_CHOICES:
            raise HTTPException(status_code=400, detail="tz must be local or utc")
        if group_by is not None and group_by not in GROUP_BY_COLUMNS:
            allowed = ", ".join(GROUP_BY_COLUMNS)
            raise HTTPException(
                status_code=400, detail=f"group_by must be one of {allowed}"
            )
        if y not in Y_COLUMNS:
            allowed = ", ".join(Y_COLUMNS)
            raise HTTPException(status_code=400, detail=f"y must be one of {allowed}")
        if aggregation not in AGGREGATE_FUNCTIONS:
            allowed = ", ".join(AGGREGATE_FUNCTIONS)
            raise HTTPException(
                status_code=400, detail=f"aggregation must be one of {allowed}"
            )
        points = _limit(points, settings.max_rows)
        start_dt = _parse_local_bound(start, settings.site_timezone)
        end_dt = _parse_local_bound(end, settings.site_timezone)
        _window(start_dt, end_dt, settings.max_window_days)

        clauses = ["ts >= %s", "ts <= %s"]
        filter_params: list[Any] = [start_dt, end_dt]
        for column, value in (
            ("series_id", series_id),
            ("serial_number", serial),
            ("channel_no", channel),
            ("identification", identification),
            ("unit", unit),
            ("location_id", location_id),
            ("location", location),
            ("data_kind", data_kind),
        ):
            if value is not None:
                clauses.append(f"{column} = %s")
                filter_params.append(value)
        where = " AND ".join(clauses)

        group_column = GROUP_BY_COLUMNS.get(group_by) if group_by else None
        with conn.cursor(row_factory=dict_row) as cur:
            groups: list[str] = []
            if group_column:
                cur.execute(
                    f"""
                    SELECT DISTINCT COALESCE({group_column}::text, '') AS grp
                    FROM transducer.v_reading_utc
                    WHERE {where}
                    ORDER BY grp
                    """,
                    tuple(filter_params),
                )
                groups = [str(row["grp"]) for row in cur.fetchall()]

        # Share the global row budget across categories so a Color mapping with
        # many distinct values cannot multiply the response size without bound.
        target = max(1, points // max(1, len(groups)))
        span_seconds = (end_dt - start_dt).total_seconds()
        if target == 1:
            width_seconds = max(1, math.ceil(span_seconds))
        else:
            width_seconds = max(1, math.ceil(span_seconds / (target - 1)))
        width = f"{width_seconds} seconds"

        group_expr = (
            "''::text"
            if group_column is None
            else f"COALESCE({group_column}::text, '')"
        )
        # ``grp`` is constant when no grouping column is selected, but
        # PostgreSQL still requires it in GROUP BY because the outer query
        # projects the CTE column. Grouping by a constant is harmless.
        group_dims = ", grp"
        value_column = Y_COLUMNS[y]
        aggregate_function = AGGREGATE_FUNCTIONS[aggregation]
        aggregate_expr = (
            "count(*)"
            if aggregate_function == "count"
            else f"{aggregate_function}(value)"
        )
        if tz == "utc":
            origin = start_dt.replace(
                tzinfo=ZoneInfo(settings.site_timezone)
            ).astimezone(UTC)
            params: tuple[Any, ...] = (width, origin, *filter_params)
            bucket_expr = "date_bin(%s::interval, ts_utc, %s::timestamptz)"
            ts_expr = "bucket AT TIME ZONE max(timezone)"
            ts_utc_expr = "bucket"
        else:
            params = (width, start_dt, *filter_params)
            bucket_expr = "date_bin(%s::interval, ts, %s::timestamp)"
            ts_expr = "bucket"
            ts_utc_expr = "bucket AT TIME ZONE max(timezone)"
        sql = f"""
            WITH bucketed AS (
                SELECT
                    {bucket_expr} AS bucket,
                    {group_expr} AS grp,
                    timezone,
                    {value_column} AS value
                FROM transducer.v_reading_utc
                WHERE {where}
            )
            SELECT
                {ts_expr} AS ts,
                {ts_utc_expr} AS ts_utc,
                {aggregate_expr} AS value,
                min(value) AS min_value,
                max(value) AS max_value,
                count(*) AS n,
                grp AS "group"
            FROM bucketed
            GROUP BY bucket{group_dims}
            ORDER BY bucket{group_dims}
        """
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(sql, params)
            rows = list(cur.fetchall())
        return {
            "group_by": group_by,
            "groups": groups,
            "y": y,
            "aggregation": aggregation,
            "points": points,
            "bucket_seconds": width_seconds,
            "tz": tz,
            "data": _rows(rows),
        }

    @router.get("/charts/timeseries.png")
    def timeseries_png(
        start: str,
        end: str,
        points: int = Query(2000),
        tz: str = "local",
        x: str = "ts",
        group_by: str | None = None,
        y: str = "value",
        aggregation: str = "mean",
        series_id: int | None = None,
        serial: str | None = None,
        channel: int | None = None,
        identification: str | None = None,
        unit: str | None = None,
        location_id: int | None = None,
        location: str | None = None,
        data_kind: str | None = None,
        width: int = 900,
        height: int = 300,
        title: str | None = None,
        x_label: str = "Time",
        y_label: str = "Value",
        conn: Connection = Depends(get_conn),
    ) -> Response:
        """Render the legacy grouped-points query into a PNG with geofig."""

        if x not in geofig_charts.X_COLUMNS:
            raise HTTPException(status_code=400, detail="x must be ts or ts_utc")
        if not geofig_charts.MIN_WIDTH <= width <= geofig_charts.MAX_WIDTH:
            raise HTTPException(
                status_code=400,
                detail=(
                    "width must be between "
                    f"{geofig_charts.MIN_WIDTH} and {geofig_charts.MAX_WIDTH}"
                ),
            )
        if not geofig_charts.MIN_HEIGHT <= height <= geofig_charts.MAX_HEIGHT:
            raise HTTPException(
                status_code=400,
                detail=(
                    "height must be between "
                    f"{geofig_charts.MIN_HEIGHT} and {geofig_charts.MAX_HEIGHT}"
                ),
            )
        if any(
            len(label) > 120
            for label in (title or "", x_label, y_label)
        ):
            raise HTTPException(
                status_code=400, detail="title, x_label and y_label must be <= 120 chars"
            )

        cache_params: dict[str, Any] = {
            "start": start,
            "end": end,
            "points": points,
            "tz": tz,
            "x": x,
            "group_by": group_by,
            "y": y,
            "aggregation": aggregation,
            "series_id": series_id,
            "serial": serial,
            "channel": channel,
            "identification": identification,
            "unit": unit,
            "location_id": location_id,
            "location": location,
            "data_kind": data_kind,
            "width": width,
            "height": height,
            "title": title,
            "x_label": x_label,
            "y_label": y_label,
            "site_timezone": settings.site_timezone,
        }
        cache_key = json.dumps(
            cache_params, sort_keys=True, separators=(",", ":"), default=str
        )
        cached, hit = _chart_cache_get(cache_key)
        if hit:
            return _chart_response(cached)

        payload = grouped_points(
            start=start,
            end=end,
            points=points,
            tz=tz,
            group_by=group_by,
            y=y,
            aggregation=aggregation,
            series_id=series_id,
            serial=serial,
            channel=channel,
            identification=identification,
            unit=unit,
            location_id=location_id,
            location=location,
            data_kind=data_kind,
            conn=conn,
        )
        rows = payload["data"]
        if not rows:
            _chart_cache_put(cache_key, None)
            return _chart_response(None)
        try:
            image = geofig_charts.render_timeseries_png(
                rows,
                site_timezone=settings.site_timezone,
                x_column=x,
                y_column=y,
                color_column=group_by,
                title=title,
                x_label=x_label,
                y_label=y_label,
                width=width,
                height=height,
            )
        except Exception as exc:  # noqa: BLE001 - never expose renderer internals
            logger.exception("legacy chart rendering failed")
            raise HTTPException(status_code=500, detail="chart rendering failed") from exc
        _chart_cache_put(cache_key, image)
        return _chart_response(image)

    @router.get("/charts/templates")
    def chart_templates() -> dict[str, Any]:
        """Return geofig's mapping descriptions without importing a renderer."""

        try:
            catalog = geofig_charts.describe_templates()
            if "columns" not in catalog:
                catalog["columns"] = [
                    dict(column) for column in geofig_charts.DATA_COLUMNS
                ]
            return catalog
        except geofig_charts.GeofigUnavailable as exc:
            logger.exception("template catalog is unavailable")
            raise HTTPException(
                status_code=503, detail="template catalog is unavailable"
            ) from exc

    def _validate_chart_request(
        payload: ChartRenderRequest,
    ) -> tuple[str, dict[str, str], dict[str, Any], dict[str, Any]]:
        template = payload.template.strip()
        if not template or len(template) > 120:
            raise HTTPException(status_code=400, detail="invalid chart template")
        try:
            description = geofig_charts.describe_template(template)
        except geofig_charts.GeofigUnavailable as exc:
            raise HTTPException(
                status_code=503, detail="chart renderer is unavailable"
            ) from exc
        except KeyError as exc:
            raise HTTPException(status_code=400, detail="unknown chart template") from exc
        try:
            mapping = geofig_charts.validate_mapping(description, payload.mapping)
            chart_settings = geofig_charts.normalize_settings(payload.settings)
            template_settings = geofig_charts.validate_template_settings(
                description, payload.template_settings
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return template, mapping, chart_settings, template_settings

    def _renderer_name(payload: ChartRenderRequest) -> str:
        try:
            return geofig_charts.normalize_renderer(payload.renderer)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    def _template_chart_rows(
        payload: ChartRenderRequest,
        *,
        start: str,
        end: str,
        points: int,
        tz: str,
        aggregation: str,
        series_id: int | None,
        serial: str | None,
        channel: int | None,
        identification: str | None,
        unit: str | None,
        location_id: int | None,
        location: str | None,
        data_kind: str | None,
        conn: Connection,
    ) -> tuple[
        str,
        dict[str, str],
        dict[str, Any],
        dict[str, Any],
        int,
        list[dict[str, Any]],
    ]:
        if tz not in TZ_CHOICES:
            raise HTTPException(status_code=400, detail="tz must be local or utc")
        if aggregation not in AGGREGATE_FUNCTIONS:
            allowed = ", ".join(AGGREGATE_FUNCTIONS)
            raise HTTPException(
                status_code=400, detail=f"aggregation must be one of {allowed}"
            )
        points = _limit(points, settings.max_rows)
        template, mapping, chart_settings, template_settings = _validate_chart_request(
            payload
        )
        query = grouped_points(
            start=start,
            end=end,
            points=points,
            tz=tz,
            group_by=geofig_charts.group_column_for_mapping(mapping),
            y="value",
            aggregation=aggregation,
            series_id=series_id,
            serial=serial,
            channel=channel,
            identification=identification,
            unit=unit,
            location_id=location_id,
            location=location,
            data_kind=data_kind,
            conn=conn,
        )
        return (
            template,
            mapping,
            chart_settings,
            template_settings,
            points,
            query["data"],
        )

    def _template_cache_key(
        *,
        template: str,
        mapping: dict[str, str],
        chart_settings: dict[str, Any],
        template_settings: dict[str, Any],
        aggregation: str,
        start: str,
        end: str,
        points: int,
        tz: str,
        series_id: int | None,
        serial: str | None,
        channel: int | None,
        identification: str | None,
        unit: str | None,
        location_id: int | None,
        location: str | None,
        data_kind: str | None,
        extra: dict[str, Any] | None = None,
    ) -> str:
        cache_params: dict[str, Any] = {
            "template": template,
            "mapping": mapping,
            "settings": chart_settings,
            "template_settings": template_settings,
            "aggregation": aggregation,
            "start": start,
            "end": end,
            "points": points,
            "tz": tz,
            "series_id": series_id,
            "serial": serial,
            "channel": channel,
            "identification": identification,
            "unit": unit,
            "location_id": location_id,
            "location": location,
            "data_kind": data_kind,
            "site_timezone": settings.site_timezone,
        }
        if extra:
            cache_params.update(extra)
        return json.dumps(
            cache_params, sort_keys=True, separators=(",", ":"), default=str
        )

    @router.post("/charts/render.png")
    def render_chart(
        payload: ChartRenderRequest,
        start: str,
        end: str,
        points: int = Query(2000),
        tz: str = "local",
        aggregation: str = "mean",
        series_id: int | None = None,
        serial: str | None = None,
        channel: int | None = None,
        identification: str | None = None,
        unit: str | None = None,
        location_id: int | None = None,
        location: str | None = None,
        data_kind: str | None = None,
        conn: Connection = Depends(get_conn),
    ) -> Response:
        """Render a template's declared mappings over legacy ``/points`` buckets."""

        # This endpoint is the PNG compatibility surface; the renderer field is
        # validated for a consistent 400 but the image is always matplotlib.
        _renderer_name(payload)
        (
            template,
            mapping,
            chart_settings,
            template_settings,
            points,
            rows,
        ) = _template_chart_rows(
            payload,
            start=start,
            end=end,
            points=points,
            tz=tz,
            aggregation=aggregation,
            series_id=series_id,
            serial=serial,
            channel=channel,
            identification=identification,
            unit=unit,
            location_id=location_id,
            location=location,
            data_kind=data_kind,
            conn=conn,
        )

        cache_key = _template_cache_key(
            template=template,
            mapping=mapping,
            chart_settings=chart_settings,
            template_settings=template_settings,
            aggregation=aggregation,
            start=start,
            end=end,
            points=points,
            tz=tz,
            series_id=series_id,
            serial=serial,
            channel=channel,
            identification=identification,
            unit=unit,
            location_id=location_id,
            location=location,
            data_kind=data_kind,
            extra={"renderer": "matplotlib", "kind": "image"},
        )
        cached, hit = _chart_cache_get(cache_key)
        if hit:
            return _chart_response(cached)

        if not rows:
            _chart_cache_put(cache_key, None)
            return _chart_response(None)
        try:
            image = geofig_charts.render_png(
                rows,
                site_timezone=settings.site_timezone,
                template=template,
                mapping=mapping,
                settings=chart_settings,
                template_settings=template_settings,
            )
        except NotImplementedError as exc:
            # Polar templates reject axis-scale assignment; that is a request
            # problem, not an internal renderer failure.
            raise HTTPException(
                status_code=400,
                detail="chart settings are not supported by this template",
            ) from exc
        except Exception as exc:  # noqa: BLE001 - never expose renderer internals
            logger.exception("template chart rendering failed")
            raise HTTPException(status_code=500, detail="chart rendering failed") from exc
        _chart_cache_put(cache_key, image)
        return _chart_response(image)

    @router.post("/charts/render.bokeh")
    def render_chart_bokeh(
        payload: ChartRenderRequest,
        start: str,
        end: str,
        points: int = Query(2000),
        tz: str = "local",
        aggregation: str = "mean",
        series_id: int | None = None,
        serial: str | None = None,
        channel: int | None = None,
        identification: str | None = None,
        unit: str | None = None,
        location_id: int | None = None,
        location: str | None = None,
        data_kind: str | None = None,
        conn: Connection = Depends(get_conn),
    ) -> Response:
        """Render a template as an interactive Bokeh document."""

        renderer = _renderer_name(payload)
        if renderer != "bokeh":
            raise HTTPException(
                status_code=400,
                detail="renderer must be bokeh for /charts/render.bokeh",
            )
        (
            template,
            mapping,
            chart_settings,
            template_settings,
            points,
            rows,
        ) = _template_chart_rows(
            payload,
            start=start,
            end=end,
            points=points,
            tz=tz,
            aggregation=aggregation,
            series_id=series_id,
            serial=serial,
            channel=channel,
            identification=identification,
            unit=unit,
            location_id=location_id,
            location=location,
            data_kind=data_kind,
            conn=conn,
        )

        cache_key = _template_cache_key(
            template=template,
            mapping=mapping,
            chart_settings=chart_settings,
            template_settings=template_settings,
            aggregation=aggregation,
            start=start,
            end=end,
            points=points,
            tz=tz,
            series_id=series_id,
            serial=serial,
            channel=channel,
            identification=identification,
            unit=unit,
            location_id=location_id,
            location=location,
            data_kind=data_kind,
            extra={"renderer": "bokeh", "kind": "document"},
        )
        cached, hit = _chart_cache_get(cache_key)
        if hit:
            return _chart_response(cached)

        if not rows:
            _chart_cache_put(cache_key, None)
            return _chart_response(None)
        try:
            document = geofig_charts.render_bokeh(
                rows,
                site_timezone=settings.site_timezone,
                template=template,
                mapping=mapping,
                settings=chart_settings,
                template_settings=template_settings,
            )
        except geofig_charts.GeofigUnavailable as exc:
            raise HTTPException(
                status_code=503,
                detail="the Bokeh renderer is unavailable",
            ) from exc
        except NotImplementedError as exc:
            raise HTTPException(
                status_code=400,
                detail="this template is not supported by the Bokeh renderer",
            ) from exc
        except Exception as exc:  # noqa: BLE001 - never expose renderer internals
            logger.exception("Bokeh chart rendering failed")
            raise HTTPException(
                status_code=500, detail="chart rendering failed"
            ) from exc
        _chart_cache_put(cache_key, document)
        return _chart_response(document)

    def _legend_options(
        payload: LegendRenderRequest,
    ) -> tuple[tuple[str, ...], float]:
        try:
            hidden = geofig_charts.normalize_hidden_channels(
                payload.hidden_channels
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        fontsize = float(payload.fontsize)
        if not math.isfinite(fontsize) or not (
            geofig_charts.MIN_LEGEND_FONT_SIZE
            <= fontsize
            <= geofig_charts.MAX_LEGEND_FONT_SIZE
        ):
            raise HTTPException(
                status_code=400,
                detail=(
                    "fontsize must be between "
                    f"{geofig_charts.MIN_LEGEND_FONT_SIZE} and "
                    f"{geofig_charts.MAX_LEGEND_FONT_SIZE}"
                ),
            )
        return hidden, fontsize

    @router.post("/charts/legend.png")
    def render_legend_chart(
        payload: LegendRenderRequest,
        start: str,
        end: str,
        points: int = Query(2000),
        tz: str = "local",
        aggregation: str = "mean",
        series_id: int | None = None,
        serial: str | None = None,
        channel: int | None = None,
        identification: str | None = None,
        unit: str | None = None,
        location_id: int | None = None,
        location: str | None = None,
        data_kind: str | None = None,
        conn: Connection = Depends(get_conn),
    ) -> Response:
        """Render the legend of a template chart without the chart itself."""

        renderer = _renderer_name(payload)
        hidden, fontsize = _legend_options(payload)
        (
            template,
            mapping,
            chart_settings,
            template_settings,
            points,
            rows,
        ) = _template_chart_rows(
            payload,
            start=start,
            end=end,
            points=points,
            tz=tz,
            aggregation=aggregation,
            series_id=series_id,
            serial=serial,
            channel=channel,
            identification=identification,
            unit=unit,
            location_id=location_id,
            location=location,
            data_kind=data_kind,
            conn=conn,
        )
        cache_key = _template_cache_key(
            template=template,
            mapping=mapping,
            chart_settings=chart_settings,
            template_settings=template_settings,
            aggregation=aggregation,
            start=start,
            end=end,
            points=points,
            tz=tz,
            series_id=series_id,
            serial=serial,
            channel=channel,
            identification=identification,
            unit=unit,
            location_id=location_id,
            location=location,
            data_kind=data_kind,
            extra={
                "kind": "legend",
                "renderer": renderer,
                "hidden_channels": list(hidden),
                "fontsize": fontsize,
            },
        )
        cached, hit = _chart_cache_get(cache_key)
        if hit:
            return _chart_response(cached)

        if not rows:
            _chart_cache_put(cache_key, None)
            return _chart_response(None)
        try:
            image = geofig_charts.render_legend_png(
                rows,
                site_timezone=settings.site_timezone,
                template=template,
                mapping=mapping,
                settings=chart_settings,
                template_settings=template_settings,
                hidden_channels=hidden,
                fontsize=fontsize,
            )
        except NotImplementedError as exc:
            # Polar templates reject axis-scale assignment; that is a request
            # problem, not an internal renderer failure.
            raise HTTPException(
                status_code=400,
                detail="chart settings are not supported by this template",
            ) from exc
        except Exception as exc:  # noqa: BLE001 - never expose renderer internals
            logger.exception("legend rendering failed")
            raise HTTPException(
                status_code=500, detail="legend rendering failed"
            ) from exc
        _chart_cache_put(cache_key, image)
        return _chart_response(image)

    @router.post("/charts/legend")
    def legend_chart(
        payload: LegendRenderRequest,
        start: str,
        end: str,
        points: int = Query(2000),
        tz: str = "local",
        aggregation: str = "mean",
        series_id: int | None = None,
        serial: str | None = None,
        channel: int | None = None,
        identification: str | None = None,
        unit: str | None = None,
        location_id: int | None = None,
        location: str | None = None,
        data_kind: str | None = None,
        conn: Connection = Depends(get_conn),
    ) -> dict[str, Any]:
        """Return a linked figure's legend groups and supported channels."""

        # The groups are target-independent, but validate the field so an
        # invalid renderer fails the same way on every chart endpoint.
        _renderer_name(payload)
        hidden, _ = _legend_options(payload)
        (
            template,
            mapping,
            chart_settings,
            template_settings,
            _points,
            rows,
        ) = _template_chart_rows(
            payload,
            start=start,
            end=end,
            points=points,
            tz=tz,
            aggregation=aggregation,
            series_id=series_id,
            serial=serial,
            channel=channel,
            identification=identification,
            unit=unit,
            location_id=location_id,
            location=location,
            data_kind=data_kind,
            conn=conn,
        )
        if not rows:
            return {"channels": [], "groups": []}
        try:
            return geofig_charts.legend_model(
                rows,
                site_timezone=settings.site_timezone,
                template=template,
                mapping=mapping,
                settings=chart_settings,
                template_settings=template_settings,
                hidden_channels=hidden,
            )
        except NotImplementedError as exc:
            raise HTTPException(
                status_code=400,
                detail="chart settings are not supported by this template",
            ) from exc
        except Exception as exc:  # noqa: BLE001 - never expose renderer internals
            logger.exception("legend inspection failed")
            raise HTTPException(
                status_code=500, detail="legend inspection failed"
            ) from exc

    @router.get("/results/points")
    def result_points(
        start: str,
        end: str,
        points: int = Query(2000),
        tz: str = "local",
        group_by: str | None = None,
        y: str = "value",
        aggregation: str = "mean",
        include_nondetects: bool = False,
        location_id: int | None = None,
        location: str | None = None,
        parameter: str | None = None,
        source_type: str | None = None,
        serial: str | None = None,
        channel: int | None = None,
        fraction_type: str | None = None,
        detection_flag: str | None = None,
        method: str | None = None,
        quality_flag: str | None = None,
        conn: Connection = Depends(get_conn),
    ) -> dict[str, Any]:
        """Bucket observation results, optionally split by one category."""

        if tz not in TZ_CHOICES:
            raise HTTPException(status_code=400, detail="tz must be local or utc")
        if group_by is not None and group_by not in RESULT_GROUP_BY_COLUMNS:
            allowed = ", ".join(RESULT_GROUP_BY_COLUMNS)
            raise HTTPException(
                status_code=400, detail=f"group_by must be one of {allowed}"
            )
        if y not in Y_COLUMNS:
            allowed = ", ".join(Y_COLUMNS)
            raise HTTPException(status_code=400, detail=f"y must be one of {allowed}")
        if aggregation not in AGGREGATE_FUNCTIONS:
            allowed = ", ".join(AGGREGATE_FUNCTIONS)
            raise HTTPException(
                status_code=400, detail=f"aggregation must be one of {allowed}"
            )
        points = _limit(points, settings.max_rows)
        start_dt = _parse_local_bound(start, settings.site_timezone)
        end_dt = _parse_local_bound(end, settings.site_timezone)
        _window(start_dt, end_dt, settings.max_window_days)

        # The observation view stores instants in observed_at and naive
        # site-local times alongside them. The site timezone is bound like
        # every other value; only whitelisted identifiers become SQL text.
        site_timezone = settings.site_timezone
        value_clause = (
            "((value_kind = 'numeric' AND value_num IS NOT NULL) OR "
            "(value_kind = 'nondetect' AND plot_value IS NOT NULL))"
            if include_nondetects
            else "(value_kind = 'numeric' AND value_num IS NOT NULL)"
        )
        clauses = [
            "observed_at >= (%s AT TIME ZONE %s)",
            "observed_at <= (%s AT TIME ZONE %s)",
            value_clause,
        ]
        filter_params: list[Any] = [
            start_dt,
            site_timezone,
            end_dt,
            site_timezone,
        ]
        for column, value in (
            ("location_id", location_id),
            ("location", location),
            ("parameter_code", parameter),
            ("source_type", source_type),
            ("serial_number", serial),
            ("channel_no", channel),
            ("fraction_type", fraction_type),
            ("detection_flag", detection_flag),
            ("method_code", method),
            ("quality_flag", quality_flag),
        ):
            if value is not None:
                clauses.append(f"{column} = %s")
                filter_params.append(value)
        where = " AND ".join(clauses)

        group_column = RESULT_GROUP_BY_COLUMNS.get(group_by) if group_by else None
        with conn.cursor(row_factory=dict_row) as cur:
            groups: list[str] = []
            if group_column:
                cur.execute(
                    f"""
                    SELECT DISTINCT COALESCE({group_column}::text, '') AS grp
                    FROM observation.v_result
                    WHERE {where}
                    ORDER BY grp
                    """,
                    tuple(filter_params),
                )
                groups = [str(row["grp"]) for row in cur.fetchall()]

        # Share the global row budget across categories so a Color mapping with
        # many distinct values cannot multiply the response size without bound.
        target = max(1, points // max(1, len(groups)))
        span_seconds = (end_dt - start_dt).total_seconds()
        if target == 1:
            width_seconds = max(1, math.ceil(span_seconds))
        else:
            width_seconds = max(1, math.ceil(span_seconds / (target - 1)))
        width = f"{width_seconds} seconds"

        group_expr = (
            "''::text"
            if group_column is None
            else f"COALESCE({group_column}::text, '')"
        )
        # ``grp`` is constant when no grouping column is selected, but
        # PostgreSQL still requires it in GROUP BY because the outer query
        # projects the CTE column. Grouping by a constant is harmless.
        group_dims = ", grp"
        value_column = "plot_value" if include_nondetects else "value_num"
        aggregate_function = AGGREGATE_FUNCTIONS[aggregation]
        aggregate_expr = (
            "count(*)"
            if aggregate_function == "count"
            else f"{aggregate_function}(value)"
        )
        if tz == "utc":
            origin = start_dt.replace(
                tzinfo=ZoneInfo(site_timezone)
            ).astimezone(UTC)
            # Placeholders are numbered by their order in the final SQL text:
            # the SELECT timezone conversion appears before the CTE bucket.
            params: tuple[Any, ...] = (site_timezone, width, origin, *filter_params)
            bucket_expr = "date_bin(%s::interval, observed_at, %s::timestamptz)"
            ts_expr = "bucket AT TIME ZONE %s"
            ts_utc_expr = "bucket"
        else:
            params = (site_timezone, width, site_timezone, start_dt, *filter_params)
            bucket_expr = (
                "date_bin(%s::interval, observed_at AT TIME ZONE %s, %s::timestamp)"
            )
            ts_expr = "bucket"
            ts_utc_expr = "bucket AT TIME ZONE %s"
        sql = f"""
            WITH bucketed AS (
                SELECT
                    {bucket_expr} AS bucket,
                    {group_expr} AS grp,
                    {value_column} AS value
                FROM observation.v_result
                WHERE {where}
            )
            SELECT
                {ts_expr} AS ts,
                {ts_utc_expr} AS ts_utc,
                {aggregate_expr} AS value,
                min(value) AS min_value,
                max(value) AS max_value,
                count(*) AS n,
                grp AS "group"
            FROM bucketed
            GROUP BY bucket{group_dims}
            ORDER BY bucket{group_dims}
        """
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(sql, params)
            rows = list(cur.fetchall())
        return {
            "group_by": group_by,
            "groups": groups,
            "y": y,
            "aggregation": aggregation,
            "points": points,
            "bucket_seconds": width_seconds,
            "tz": tz,
            "data": _rows(rows),
        }

    @router.get("/series/{series_id}/summary")
    def series_summary(
        series_id: int,
        start: str,
        end: str,
        interval: str = "day",
        tz: str = "local",
        conn: Connection = Depends(get_conn),
    ) -> dict[str, Any]:
        if interval not in INTERVALS:
            raise HTTPException(status_code=400, detail="interval must be hour or day")
        if tz not in TZ_CHOICES:
            raise HTTPException(status_code=400, detail="tz must be local or utc")
        start_dt = _parse_local_bound(start, settings.site_timezone)
        end_dt = _parse_local_bound(end, settings.site_timezone)
        _window(start_dt, end_dt, settings.max_window_days)

        bucket_column = "ts_utc" if tz == "utc" else "ts"
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                f"""
                SELECT
                    date_trunc(%s, {bucket_column}) AS bucket,
                    count(*) AS reading_count,
                    min(value) AS min_value,
                    max(value) AS max_value,
                    avg(value) AS avg_value
                FROM transducer.v_reading_utc
                WHERE series_id = %s AND ts >= %s AND ts <= %s
                GROUP BY bucket
                ORDER BY bucket
                """,
                (interval, series_id, start_dt, end_dt),
            )
            rows = list(cur.fetchall())
        return {
            "series_id": series_id,
            "interval": interval,
            "tz": tz,
            "data": _rows(rows),
        }

    app.include_router(router)
    return app


def main() -> int:
    import uvicorn

    uvicorn.run(
        "transducer_api.app:create_app",
        factory=True,
        host="0.0.0.0",
        port=8080,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
