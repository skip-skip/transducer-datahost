"""Local-only fixtures for the fast dashboard development loops.

This module is not part of the ``transducer_dashboard`` package and is not
copied into the Docker image. It supplies a deterministic fake read client plus
helpers for serving the workspace with ``panel serve`` or the full FastAPI app
with uvicorn.
"""

from __future__ import annotations

import math
import os
import struct
import tempfile
import zlib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import FastAPI

from transducer_dashboard import scenes
from transducer_dashboard.app import create_app
from transducer_dashboard.auth import Session
from transducer_dashboard.read_client import ReadApiError
from transducer_dashboard.settings import DEFAULT_SITE_TIMEZONE, DashboardSettings
from transducer_dashboard.state import AGGREGATIONS, StateStore
from transducer_dashboard.workspace import DashboardShell

DEV_TOKEN = "dev"
DEV_LABEL = "dev"
DEV_SECRET = "dev-only-secret-key-1234567890"
DEV_STATE_DIR_ENV = "DASHBOARD_DEV_STATE_DIR"
DEV_REAL_API_ENV = "DASHBOARD_DEV_REAL_API"
DEV_SEED_ENV = "DASHBOARD_DEV_SEED"
DEV_STATE_DIR_NAME = "transducer-dashboard-dev"
POINT_LIMIT = 96

LOCATIONS = [
    {"location_id": 1, "name": "MCMW-04"},
    {"location_id": 2, "name": "MCDMW-04"},
    {"location_id": 3, "name": "OFFSITE-01"},
]
SERIES = [
    {
        "series_id": 10,
        "serial_number": "1096043",
        "channel_no": 1,
        "identification": "LEVEL",
        "unit": "ft",
        "data_kind": "level",
        "source_type": "logger",
        "parameter": "water_level",
        "fraction_type": "total",
        "detection_flag": "detected",
        "quality_flag": "good",
        "method": "pressure_transducer",
    },
    {
        "series_id": 11,
        "serial_number": "1096043",
        "channel_no": 2,
        "identification": "TEMPERATURE",
        "unit": "C",
        "data_kind": "temperature",
        "source_type": "logger",
        "parameter": "temperature",
        "fraction_type": "total",
        "detection_flag": "detected",
        "quality_flag": "review",
        "method": "thermistor",
    },
    {
        "series_id": 12,
        "serial_number": "1096044",
        "channel_no": 1,
        "identification": "LEVEL",
        "unit": "ft",
        "data_kind": "level",
        "source_type": "lab",
        "parameter": "water_level",
        "fraction_type": "dissolved",
        "detection_flag": "nondetect",
        "quality_flag": "good",
        "method": "grab_sample",
    },
]
SERIES_BY_LOCATION = {1: [10, 11], 2: [12], 3: []}


def _png_chunk(kind: bytes, data: bytes) -> bytes:
    return (
        struct.pack(">I", len(data))
        + kind
        + data
        + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    )


def _demo_png(rows: list[dict[str, Any]]) -> bytes:
    """Return a small deterministic PNG for the local-only fake client."""

    width, height = 64, 32
    color = bytes((70, 130, 180)) if rows else bytes((200, 200, 200))
    scanlines = b"".join(b"\x00" + color * width for _ in range(height))
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", header)
        + _png_chunk(b"IDAT", zlib.compress(scanlines))
        + _png_chunk(b"IEND", b"")
    )


class FakeReadClient:
    """Deterministic in-memory stand-in for ``ReadClient``."""

    def __init__(self, token: str = DEV_TOKEN) -> None:
        self.token = token

    def close(self) -> None:
        return None

    def _check(self, token: str) -> None:
        if token != self.token:
            raise ReadApiError(401, "invalid or expired token")

    def whoami(self, token: str) -> str:
        self._check(token)
        return DEV_LABEL

    def loggers(self, token: str) -> list[dict[str, Any]]:
        self._check(token)
        return []

    def locations(self, token: str) -> list[dict[str, Any]]:
        self._check(token)
        return [dict(row) for row in LOCATIONS]

    def series(
        self,
        token: str,
        *,
        serial: str | None = None,
        limit: int = 1000,
    ) -> list[dict[str, Any]]:
        self._check(token)
        rows = SERIES
        if serial is not None:
            rows = [row for row in rows if row["serial_number"] == serial]
        return [dict(row) for row in rows[:limit]]

    def series_at_location(
        self, token: str, location_id: int, *, limit: int = 1000
    ) -> list[dict[str, Any]]:
        self._check(token)
        series_ids = SERIES_BY_LOCATION.get(location_id, [])
        rows = [row for row in SERIES if row["series_id"] in series_ids]
        return [dict(row) for row in rows[:limit]]

    def series_detail(self, token: str, series_id: int) -> dict[str, Any]:
        self._check(token)
        for row in SERIES:
            if row["series_id"] == series_id:
                return dict(row)
        raise ReadApiError(404, "series not found")

    def points(
        self,
        token: str,
        series_id: int,
        *,
        start: str,
        end: str,
        points: int,
        tz: str = "local",
        location_id: int | None = None,
    ) -> list[dict[str, Any]]:
        self._check(token)
        if not any(row["series_id"] == series_id for row in SERIES):
            raise ReadApiError(404, "series not found")

        try:
            start_dt = datetime.fromisoformat(start)
            end_dt = datetime.fromisoformat(end)
        except ValueError as exc:
            raise ReadApiError(400, "start and end must be ISO timestamps") from exc
        if end_dt <= start_dt:
            return []

        count = max(2, min(points, POINT_LIMIT))
        step = (end_dt - start_dt) / (count - 1)
        base = 2.0 + (series_id % 7)
        amplitude = 0.6 + (series_id % 5) * 0.2
        phase = series_id * 0.7

        rows: list[dict[str, Any]] = []
        for index in range(count):
            timestamp = start_dt + step * index
            value = (
                base
                + amplitude * math.sin(index / 6.0 + phase)
                + 0.15 * math.sin(index / 1.7 + phase)
            )
            rows.append(
                {
                    "ts": timestamp.replace(microsecond=0).isoformat(),
                    "value": round(value, 4),
                }
            )
        return rows

    def grouped_points(
        self,
        token: str,
        *,
        start: str,
        end: str,
        points: int,
        tz: str = "local",
        group_by: str | None = None,
        y: str = "value",
        aggregation: str = "mean",
    ) -> list[dict[str, Any]]:
        """Deterministic stand-in for the grouped ``/points`` endpoint."""

        self._check(token)
        if y != "value":
            raise ReadApiError(400, "y must be one of value")
        if aggregation not in AGGREGATIONS:
            allowed = ", ".join(AGGREGATIONS)
            raise ReadApiError(400, f"aggregation must be one of {allowed}")
        try:
            start_dt = datetime.fromisoformat(start)
            end_dt = datetime.fromisoformat(end)
        except ValueError as exc:
            raise ReadApiError(400, "start and end must be ISO timestamps") from exc
        if end_dt <= start_dt:
            return []

        series_rows = self.series(token)
        grouped: dict[str, list[dict[str, Any]]] = {}
        for series in series_rows:
            label = self._group_value(series, group_by)
            grouped.setdefault(label, []).append(series)

        target = max(2, min(points // max(1, len(grouped)), POINT_LIMIT))
        step = (end_dt - start_dt) / (target - 1)
        rows: list[dict[str, Any]] = []
        for label, members in grouped.items():
            for index in range(target):
                timestamp = start_dt + step * index
                samples: list[float] = []
                for member in members:
                    series_id = member["series_id"]
                    base = 2.0 + (series_id % 7)
                    amplitude = 0.6 + (series_id % 5) * 0.2
                    samples.append(
                        base
                        + amplitude * math.sin(index / 6.0 + series_id * 0.7)
                        + 0.15 * math.sin(index / 1.7 + series_id * 0.7)
                    )
                if aggregation == "count":
                    value = float(len(samples))
                elif aggregation == "min":
                    value = min(samples)
                elif aggregation == "max":
                    value = max(samples)
                elif aggregation == "sum":
                    value = sum(samples)
                else:
                    value = sum(samples) / len(samples)
                rows.append(
                    {
                        "ts": timestamp.replace(microsecond=0).isoformat(),
                        "ts_utc": timestamp.replace(
                            microsecond=0, tzinfo=UTC
                        ).isoformat(),
                        "value": round(value, 4),
                        "min_value": round(min(samples), 4),
                        "max_value": round(max(samples), 4),
                        "n": len(samples),
                        "group": label,
                    }
                )
        return rows

    def readings(
        self,
        token: str,
        *,
        start: str | None = None,
        end: str | None = None,
        serial: str | None = None,
        channel: int | None = None,
        data_kind: str | None = None,
        tz: str = "local",
        limit: int = 1000,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Deterministic paged stand-in for ``ReadClient.readings`` (ticket 052).

        Returns the same ``{"data": [...], "pagination": {...}}`` shape as the
        read API so local dev loops exercise realistic dataset preview/export
        code paths instead of silently skipping ``readings``.
        """

        self._check(token)
        try:
            end_dt = datetime.fromisoformat(end) if end else datetime.now(UTC)
            start_dt = (
                datetime.fromisoformat(start)
                if start
                else end_dt - timedelta(days=7)
            )
        except ValueError as exc:
            raise ReadApiError(400, "start and end must be ISO timestamps") from exc
        if end_dt <= start_dt:
            return {
                "data": [],
                "pagination": {
                    "limit": limit,
                    "offset": offset,
                    "count": 0,
                    "has_more": False,
                },
                "tz": tz,
            }
        rows = self._reading_rows(
            start_dt,
            end_dt,
            serial=serial,
            channel=channel,
            data_kind=data_kind,
        )
        total = len(rows)
        page = rows[max(0, offset) : max(0, offset) + max(0, limit)]
        return {
            "data": page,
            "pagination": {
                "limit": limit,
                "offset": offset,
                "count": len(page),
                "total": total,
                "has_more": max(0, offset) + len(page) < total,
            },
            "tz": tz,
        }

    def _reading_rows(
        self,
        start_dt: datetime,
        end_dt: datetime,
        *,
        serial: str | None = None,
        channel: int | None = None,
        data_kind: str | None = None,
    ) -> list[dict[str, Any]]:
        selected = [
            dict(row)
            for row in SERIES
            if (serial is None or row["serial_number"] == serial)
            and (channel is None or row["channel_no"] == channel)
            and (data_kind is None or row["data_kind"] == data_kind)
        ]
        if not selected:
            return []
        target = max(2, min(POINT_LIMIT // len(selected), 32))
        step = (end_dt - start_dt) / (target - 1)
        rows: list[dict[str, Any]] = []
        for member in selected:
            series_id = member["series_id"]
            location_id, location = self._series_location(series_id)
            base = 2.0 + (series_id % 7)
            amplitude = 0.6 + (series_id % 5) * 0.2
            phase = series_id * 0.7
            for index in range(target):
                ts = start_dt + step * index
                value = (
                    base
                    + amplitude * math.sin(index / 6.0 + phase)
                    + 0.15 * math.sin(index / 1.7 + phase)
                )
                rows.append(
                    {
                        "location": location,
                        "location_id": location_id,
                        "serial_number": member["serial_number"],
                        "channel_no": member["channel_no"],
                        "identification": member["identification"],
                        "unit": member["unit"],
                        "data_kind": member["data_kind"],
                        "series_id": series_id,
                        "file_id": 1000 + series_id,
                        "ts": ts.replace(microsecond=0).isoformat(),
                        "ts_utc": (
                            ts if ts.tzinfo else ts.replace(tzinfo=UTC)
                        ).replace(microsecond=0).astimezone(UTC).isoformat(),
                        "value": round(value, 4),
                        "filename": f"dev-series-{series_id}.xle",
                        "download_time": end_dt.replace(microsecond=0).isoformat(),
                        "is_aquifer_test": False,
                        "timezone": DEFAULT_SITE_TIMEZONE,
                    }
                )
        rows.sort(key=lambda row: (row["ts"], row["series_id"]))
        return rows

    @staticmethod
    def _series_location(series_id: int) -> tuple[int | None, str]:
        for location_id, series_ids in SERIES_BY_LOCATION.items():
            if series_id in series_ids:
                name = next(
                    (row["name"] for row in LOCATIONS if row["location_id"] == location_id),
                    str(location_id),
                )
                return location_id, name
        return None, ""

    def chart_png(self, token: str, *, params: dict[str, Any]) -> bytes:
        """Return a deterministic stand-in for the rendered chart endpoint."""

        rows = self.grouped_points(
            token,
            start=params["start"],
            end=params["end"],
            points=params["points"],
            tz=params.get("tz", "local"),
            group_by=params.get("group_by"),
            y=params.get("y", "value"),
            aggregation=params.get("aggregation", "mean"),
        )
        return _demo_png(rows)

    @staticmethod
    def _group_value(series: dict[str, Any], group_by: str | None) -> str:
        if group_by is None:
            return ""
        columns = {
            "location": "location",
            "series": "series_id",
            "serial": "serial_number",
            "identification": "identification",
            "unit": "unit",
            "data_kind": "data_kind",
            "channel": "channel_no",
            "source_type": "source_type",
            "parameter": "parameter",
            "fraction_type": "fraction_type",
            "detection_flag": "detection_flag",
            "quality_flag": "quality_flag",
            "method": "method",
        }
        column = columns.get(group_by)
        if column is None:
            return ""
        if column == "location":
            for location_id, series_ids in SERIES_BY_LOCATION.items():
                if series["series_id"] in series_ids:
                    return next(
                        (
                            row["name"]
                            for row in LOCATIONS
                            if row["location_id"] == location_id
                        ),
                        str(location_id),
                    )
            return ""
        return str(series[column])


def default_state_dir() -> Path:
    configured = os.environ.get(DEV_STATE_DIR_ENV)
    if configured:
        return Path(configured)
    return Path(tempfile.gettempdir()) / DEV_STATE_DIR_NAME


def build_settings(state_dir: Path | str) -> DashboardSettings:
    return DashboardSettings(
        read_api_url="http://fake-read-api",
        secret_key=DEV_SECRET,
        state_dir=Path(state_dir),
        site_timezone=os.environ.get("SITE_TIMEZONE", DEFAULT_SITE_TIMEZONE),
        cookie_secure=False,
    )


def seed_enabled() -> bool:
    raw = os.environ.get(DEV_SEED_ENV, "1")
    return raw.strip().lower() not in {"0", "false", "no", "off"}


def seed_state(store: StateStore, label: str = DEV_LABEL) -> None:
    """Add a small demo scene when the state has no scenes yet."""

    def operation(data: dict[str, Any]) -> None:
        if data.get("scenes"):
            return

        scene = scenes.create_scene(data, "Demo")
        level = scenes.add_figure(data, scene["id"], 0, 0)
        scenes.update_figure(
            data,
            scene["id"],
            level["id"],
            title="Water level",
            x_label="Time",
            y_label="Water level (ft)",
            mappings={"x": "ts", "y": "value", "color": "identification"},
        )
        temperature = scenes.add_figure(data, scene["id"], 3, 0)
        scenes.update_figure(
            data,
            scene["id"],
            temperature["id"],
            title="Temperature",
            x_label="Time",
            y_label="Temperature (C)",
            mappings={"x": "ts", "y": "value", "color": "identification"},
        )
        scenes.set_ui(
            data,
            label,
            selected_scene_id=scene["id"],
            selected_figure_id=level["id"],
        )

    store.mutate(operation)


def build_store(
    state_dir: Path | str, *, seed: bool | None = None
) -> StateStore:
    store = StateStore(state_dir)
    store.ensure()
    if seed is None:
        seed = seed_enabled()
    if seed:
        seed_state(store)
    return store


def build_shell(
    state_dir: Path | str | None = None,
    *,
    label: str = DEV_LABEL,
    token: str = DEV_TOKEN,
    seed: bool | None = None,
) -> DashboardShell:
    directory = Path(state_dir) if state_dir is not None else default_state_dir()
    store = build_store(directory, seed=seed)
    return DashboardShell(
        store,
        FakeReadClient(token),  # type: ignore[arg-type]
        Session(label=label, token=token),
        build_settings(directory),
    )


def build_app(
    state_dir: Path | str | None = None, *, seed: bool | None = None
) -> FastAPI:
    directory = Path(state_dir) if state_dir is not None else default_state_dir()
    build_store(directory, seed=seed)
    return create_app(build_settings(directory), FakeReadClient())  # type: ignore[arg-type]


__all__ = [
    "DEV_LABEL",
    "DEV_REAL_API_ENV",
    "DEV_SECRET",
    "DEV_SEED_ENV",
    "DEV_STATE_DIR_ENV",
    "DEV_TOKEN",
    "FakeReadClient",
    "build_app",
    "build_settings",
    "build_shell",
    "build_store",
    "default_state_dir",
    "seed_enabled",
    "seed_state",
]
