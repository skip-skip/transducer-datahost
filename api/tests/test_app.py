from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from transducer_api.app import (
    _jsonable,
    _limit,
    _parse_local_bound,
    _window,
    create_app,
)
from transducer_api.settings import ReadSettings


class FakeCursor:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, *args, **kwargs):
        return None

    def fetchall(self):
        return []

    def fetchone(self):
        return None


class FakeConnection:
    def cursor(self, row_factory=None):
        return FakeCursor()

    def execute(self, *args, **kwargs):
        return None

    def close(self):
        return None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FakeDatabase:
    def connect(self):
        return FakeConnection()


def make_settings() -> ReadSettings:
    return ReadSettings(database=FakeDatabase(), tokens={"test": "token"})


def test_parse_local_bound_naive() -> None:
    assert _parse_local_bound("2026-01-15T12:00:00", "UTC") == datetime(
        2026, 1, 15, 12, 0
    )


def test_parse_local_bound_converts_utc() -> None:
    assert _parse_local_bound("2026-01-15T12:00:00Z", "UTC") == datetime(
        2026, 1, 15, 12, 0
    )


def test_parse_local_bound_rejects_garbage() -> None:
    with pytest.raises(HTTPException) as excinfo:
        _parse_local_bound("not-a-date", "UTC")
    assert excinfo.value.status_code == 400


def test_window_enforces_limit() -> None:
    start = datetime(2026, 1, 1)
    _window(start, start + timedelta(days=31), 31)
    with pytest.raises(HTTPException):
        _window(start, start + timedelta(days=32), 31)
    with pytest.raises(HTTPException):
        _window(start, start - timedelta(days=1), 31)


def test_limit_clamps_to_maximum() -> None:
    assert _limit(5, 100) == 5
    assert _limit(500, 100) == 100
    with pytest.raises(HTTPException):
        _limit(0, 100)


def test_jsonable_serializes_database_types() -> None:
    assert _jsonable(Decimal("1.25")) == 1.25
    assert _jsonable(datetime(2026, 1, 15, 12, 0)) == "2026-01-15T12:00:00"


def test_health_does_not_require_a_token() -> None:
    client = TestClient(create_app(make_settings()))

    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok"}


def test_endpoints_require_a_bearer_token() -> None:
    client = TestClient(create_app(make_settings()))

    response = client.get("/loggers")

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


def test_unauthenticated_request_does_not_open_a_database_connection() -> None:
    class ExplodingDatabase:
        def connect(self):
            raise AssertionError("database connection opened before authentication")

    settings = ReadSettings(database=ExplodingDatabase(), tokens={"test": "token"})
    client = TestClient(create_app(settings))

    response = client.get("/loggers")

    assert response.status_code == 401


def test_authenticated_request_reaches_the_database() -> None:
    client = TestClient(create_app(make_settings()))

    response = client.get(
        "/loggers", headers={"Authorization": "Bearer token"}
    )

    assert response.status_code == 200
    assert response.json() == {"data": []}


def test_readings_rejects_unknown_timezone() -> None:
    client = TestClient(create_app(make_settings()))

    response = client.get(
        "/readings",
        params={
            "start": "2026-01-01",
            "end": "2026-01-02",
            "tz": "bogus",
        },
        headers={"Authorization": "Bearer token"},
    )

    assert response.status_code == 400


def test_whoami_returns_the_token_label() -> None:
    client = TestClient(create_app(make_settings()))

    response = client.get("/whoami", headers={"Authorization": "Bearer token"})

    assert response.status_code == 200
    assert response.json() == {"label": "test"}


def test_whoami_requires_a_token() -> None:
    client = TestClient(create_app(make_settings()))

    assert client.get("/whoami").status_code == 401


def test_series_detail_returns_404_when_missing() -> None:
    client = TestClient(create_app(make_settings()))

    response = client.get(
        "/series/999", headers={"Authorization": "Bearer token"}
    )

    assert response.status_code == 404


def test_location_series_returns_404_when_location_missing() -> None:
    client = TestClient(create_app(make_settings()))

    response = client.get(
        "/locations/999/series", headers={"Authorization": "Bearer token"}
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "location not found"


def test_location_series_scopes_counts_to_the_location() -> None:
    statements: list[str] = []
    params_log: list[tuple] = []

    class LoggingCursor(FakeCursor):
        def execute(self, statement, params=None):
            statements.append(statement)
            params_log.append(params)

        def fetchone(self):
            return {"ok": 1}

        def fetchall(self):
            return [
                {
                    "series_id": 7,
                    "serial_number": "1096043",
                    "channel_no": 1,
                    "identification": "LEVEL",
                    "unit": "m",
                    "data_kind": "uncompensated",
                    "reading_count": 5,
                    "first_reading": datetime(2026, 1, 1),
                    "last_reading": datetime(2026, 1, 2),
                }
            ]

    class LoggingConnection(FakeConnection):
        def cursor(self, row_factory=None):
            return LoggingCursor()

    class LoggingDatabase:
        def connect(self):
            return LoggingConnection()

    settings = ReadSettings(database=LoggingDatabase(), tokens={"test": "token"})
    client = TestClient(create_app(settings))

    response = client.get(
        "/locations/3/series", headers={"Authorization": "Bearer token"}
    )

    assert response.status_code == 200
    rows = response.json()["data"]
    assert rows[0]["series_id"] == 7
    assert rows[0]["reading_count"] == 5
    # The series query reaches readings through the read-role view and is
    # parameterized by the requested location.
    assert "v_reading" in statements[1]
    assert "vr.location_id = %s" in statements[1]
    assert params_log[1] == (3, 1000, 0)


def test_series_points_rejects_unknown_timezone() -> None:
    client = TestClient(create_app(make_settings()))

    response = client.get(
        "/series/1/points",
        params={
            "start": "2026-01-01",
            "end": "2026-01-02",
            "tz": "bogus",
        },
        headers={"Authorization": "Bearer token"},
    )

    assert response.status_code == 400


def test_series_points_rejects_oversized_window() -> None:
    client = TestClient(create_app(make_settings()))

    response = client.get(
        "/series/1/points",
        params={
            "start": "2026-01-01",
            "end": "2026-03-01",
        },
        headers={"Authorization": "Bearer token"},
    )

    assert response.status_code == 400


def test_series_points_returns_bounded_bucket_count() -> None:
    captured: dict[str, object] = {}

    class CapturingCursor(FakeCursor):
        def execute(self, statement, params=None):
            captured["statement"] = statement
            captured["params"] = params

    class CapturingConnection(FakeConnection):
        def cursor(self, row_factory=None):
            return CapturingCursor()

    class CapturingDatabase:
        def connect(self):
            return CapturingConnection()

    settings = ReadSettings(
        database=CapturingDatabase(), tokens={"test": "token"}
    )
    client = TestClient(create_app(settings))

    response = client.get(
        "/series/1/points",
        params={
            "start": "2026-01-01T00:00:00",
            "end": "2026-01-02T00:00:00",
            "points": 100,
        },
        headers={"Authorization": "Bearer token"},
    )

    assert response.status_code == 200
    # One day spread over at most 100 inclusive buckets => ~873 s per bucket.
    assert response.json()["bucket_seconds"] == 873
    assert captured["params"][0] == "873 seconds"
    assert "location_id = %s" not in captured["statement"]


def test_series_points_accepts_a_location_scope() -> None:
    captured: dict[str, object] = {}

    class CapturingCursor(FakeCursor):
        def execute(self, statement, params=None):
            captured["statement"] = statement
            captured["params"] = params

    class CapturingConnection(FakeConnection):
        def cursor(self, row_factory=None):
            return CapturingCursor()

    class CapturingDatabase:
        def connect(self):
            return CapturingConnection()

    settings = ReadSettings(
        database=CapturingDatabase(), tokens={"test": "token"}
    )
    client = TestClient(create_app(settings))

    response = client.get(
        "/series/1/points",
        params={
            "start": "2026-01-01T00:00:00",
            "end": "2026-01-02T00:00:00",
            "points": 100,
            "location_id": 5,
        },
        headers={"Authorization": "Bearer token"},
    )

    assert response.status_code == 200
    assert "location_id = %s" in captured["statement"]
    assert 5 in captured["params"]
    assert response.json()["location_id"] == 5


def test_series_points_location_scope_works_in_utc_mode() -> None:
    captured: dict[str, object] = {}

    class CapturingCursor(FakeCursor):
        def execute(self, statement, params=None):
            captured["statement"] = statement
            captured["params"] = params

    class CapturingConnection(FakeConnection):
        def cursor(self, row_factory=None):
            return CapturingCursor()

    class CapturingDatabase:
        def connect(self):
            return CapturingConnection()

    settings = ReadSettings(
        database=CapturingDatabase(), tokens={"test": "token"}
    )
    client = TestClient(create_app(settings))

    response = client.get(
        "/series/1/points",
        params={
            "start": "2026-01-01T00:00:00",
            "end": "2026-01-02T00:00:00",
            "points": 100,
            "tz": "utc",
            "location_id": 5,
        },
        headers={"Authorization": "Bearer token"},
    )

    assert response.status_code == 200
    assert "location_id = %s" in captured["statement"]
    assert captured["params"][-1] == 5


def test_grouped_points_rejects_unknown_group_by() -> None:
    client = TestClient(create_app(make_settings()))

    response = client.get(
        "/points",
        params={
            "start": "2026-01-01T00:00:00",
            "end": "2026-01-02T00:00:00",
            "group_by": "identification; DROP TABLE readings",
        },
        headers={"Authorization": "Bearer token"},
    )

    assert response.status_code == 400
    assert "group_by" in response.json()["detail"]


def test_grouped_points_shares_the_row_budget_across_groups() -> None:
    statements: list[str] = []
    params_log: list[tuple] = []

    class RecordingCursor(FakeCursor):
        def execute(self, statement, params=None):
            statements.append(statement)
            params_log.append(params)

        def fetchall(self):
            if len(statements) == 1:
                return [{"grp": "LEVEL"}, {"grp": "TEMPERATURE"}]
            return []

    class RecordingConnection(FakeConnection):
        def cursor(self, row_factory=None):
            return RecordingCursor()

    class RecordingDatabase:
        def connect(self):
            return RecordingConnection()

    settings = ReadSettings(
        database=RecordingDatabase(), tokens={"test": "token"}
    )
    client = TestClient(create_app(settings))

    response = client.get(
        "/points",
        params={
            "start": "2026-01-01T00:00:00",
            "end": "2026-01-02T00:00:00",
            "points": 100,
            "group_by": "identification",
        },
        headers={"Authorization": "Bearer token"},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["groups"] == ["LEVEL", "TEMPERATURE"]
    assert payload["group_by"] == "identification"
    assert payload["y"] == "value"
    assert payload["aggregation"] == "mean"
    # One day across 100 points and two groups => 50 buckets/group => 1764 s.
    assert payload["bucket_seconds"] == 1764
    assert params_log[1][0] == "1764 seconds"
    assert "COALESCE(identification::text, '')" in statements[1]
    assert 'grp AS "group"' in statements[1]
    assert "GROUP BY bucket, grp" in statements[1]


@pytest.mark.parametrize("path", ["/points", "/results/points"])
def test_grouped_endpoints_always_group_by_grp(path: str) -> None:
    statements: list[str] = []

    class RecordingCursor(FakeCursor):
        def execute(self, statement, params=None):
            statements.append(statement)

    class RecordingConnection(FakeConnection):
        def cursor(self, row_factory=None):
            return RecordingCursor()

    class RecordingDatabase:
        def connect(self):
            return RecordingConnection()

    settings = ReadSettings(
        database=RecordingDatabase(), tokens={"test": "token"}
    )
    client = TestClient(create_app(settings))

    response = client.get(
        path,
        params={
            "start": "2026-01-01T00:00:00",
            "end": "2026-01-02T00:00:00",
        },
        headers={"Authorization": "Bearer token"},
    )

    assert response.status_code == 200
    assert len(statements) == 1
    assert 'grp AS "group"' in statements[0]
    assert "GROUP BY bucket, grp" in statements[0]
    assert "ORDER BY bucket, grp" in statements[0]


def test_grouped_points_applies_optional_filters() -> None:
    captured: dict[str, object] = {}

    class CapturingCursor(FakeCursor):
        def execute(self, statement, params=None):
            captured["statement"] = statement
            captured["params"] = params

    class CapturingConnection(FakeConnection):
        def cursor(self, row_factory=None):
            return CapturingCursor()

    class CapturingDatabase:
        def connect(self):
            return CapturingConnection()

    settings = ReadSettings(
        database=CapturingDatabase(), tokens={"test": "token"}
    )
    client = TestClient(create_app(settings))

    response = client.get(
        "/points",
        params={
            "start": "2026-01-01T00:00:00",
            "end": "2026-01-02T00:00:00",
            "series_id": 7,
            "location_id": 3,
            "data_kind": "level",
        },
        headers={"Authorization": "Bearer token"},
    )

    assert response.status_code == 200
    statement = str(captured["statement"])
    assert "series_id = %s" in statement
    assert "location_id = %s" in statement
    assert "data_kind = %s" in statement
    assert response.json()["groups"] == []
    assert response.json()["group_by"] is None
    assert response.json()["y"] == "value"
    assert response.json()["aggregation"] == "mean"


@pytest.mark.parametrize(
    ("params", "detail_key"),
    [
        ({"y": "min_value"}, "y"),
        ({"aggregation": "median"}, "aggregation"),
    ],
)
def test_grouped_points_rejects_unknown_y_and_aggregation(
    params: dict[str, str], detail_key: str
) -> None:
    client = TestClient(create_app(make_settings()))

    response = client.get(
        "/points",
        params={
            "start": "2026-01-01T00:00:00",
            "end": "2026-01-02T00:00:00",
            **params,
        },
        headers={"Authorization": "Bearer token"},
    )

    assert response.status_code == 400
    assert detail_key in response.json()["detail"]


@pytest.mark.parametrize(
    ("aggregation", "expression"),
    [
        ("mean", "avg(value)"),
        ("min", "min(value)"),
        ("max", "max(value)"),
        ("count", "count(*)"),
        ("sum", "sum(value)"),
    ],
)
def test_grouped_points_uses_the_selected_aggregation(
    aggregation: str, expression: str
) -> None:
    captured: dict[str, object] = {}

    class CapturingCursor(FakeCursor):
        def execute(self, statement, params=None):
            captured["statement"] = statement

    class CapturingConnection(FakeConnection):
        def cursor(self, row_factory=None):
            return CapturingCursor()

    class CapturingDatabase:
        def connect(self):
            return CapturingConnection()

    settings = ReadSettings(
        database=CapturingDatabase(), tokens={"test": "token"}
    )
    client = TestClient(create_app(settings))

    response = client.get(
        "/points",
        params={
            "start": "2026-01-01T00:00:00",
            "end": "2026-01-02T00:00:00",
            "points": 100,
            "y": "value",
            "aggregation": aggregation,
        },
        headers={"Authorization": "Bearer token"},
    )

    assert response.status_code == 200
    assert f"{expression} AS value" in str(captured["statement"])
    payload = response.json()
    assert payload["y"] == "value"
    assert payload["aggregation"] == aggregation


def test_result_points_requires_a_bearer_token() -> None:
    client = TestClient(create_app(make_settings()))

    response = client.get(
        "/results/points",
        params={"start": "2026-01-01", "end": "2026-01-02"},
    )

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


def test_result_points_rejects_unknown_group_by() -> None:
    client = TestClient(create_app(make_settings()))

    response = client.get(
        "/results/points",
        params={
            "start": "2026-01-01",
            "end": "2026-01-02",
            "group_by": "parameter; DROP TABLE observation",
        },
        headers={"Authorization": "Bearer token"},
    )

    assert response.status_code == 400
    detail = response.json()["detail"]
    assert "group_by must be one of" in detail
    assert "parameter" in detail
    assert "quality_flag" in detail


@pytest.mark.parametrize(
    ("params", "detail_key"),
    [
        ({"y": "min_value"}, "y"),
        ({"aggregation": "median"}, "aggregation"),
        ({"tz": "bogus"}, "tz"),
    ],
)
def test_result_points_rejects_unknown_settings(
    params: dict[str, str], detail_key: str
) -> None:
    client = TestClient(create_app(make_settings()))

    response = client.get(
        "/results/points",
        params={
            "start": "2026-01-01T00:00:00",
            "end": "2026-01-02T00:00:00",
            **params,
        },
        headers={"Authorization": "Bearer token"},
    )

    assert response.status_code == 400
    assert detail_key in response.json()["detail"]


def test_result_points_echoes_the_request_and_shares_the_row_budget() -> None:
    statements: list[str] = []
    params_log: list[tuple] = []

    class RecordingCursor(FakeCursor):
        def execute(self, statement, params=None):
            statements.append(statement)
            params_log.append(params)

        def fetchall(self):
            if len(statements) == 1:
                return [{"grp": "logger"}, {"grp": "lab"}]
            return [
                {
                    "ts": "2026-01-01T00:00:00",
                    "ts_utc": "2026-01-01T05:00:00+00:00",
                    "value": 1.5,
                    "min_value": 1.0,
                    "max_value": 2.0,
                    "n": 2,
                    "group": "logger",
                }
            ]

    class RecordingConnection(FakeConnection):
        def cursor(self, row_factory=None):
            return RecordingCursor()

    class RecordingDatabase:
        def connect(self):
            return RecordingConnection()

    settings = ReadSettings(
        database=RecordingDatabase(), tokens={"test": "token"}
    )
    client = TestClient(create_app(settings))

    response = client.get(
        "/results/points",
        params={
            "start": "2026-01-01T00:00:00",
            "end": "2026-01-02T00:00:00",
            "points": 100,
            "group_by": "source_type",
            "tz": "utc",
            "include_nondetects": "true",
        },
        headers={"Authorization": "Bearer token"},
    )

    assert response.status_code == 200
    payload = response.json()
    assert set(payload) == {
        "group_by",
        "groups",
        "y",
        "aggregation",
        "points",
        "bucket_seconds",
        "tz",
        "data",
    }
    assert payload["group_by"] == "source_type"
    assert payload["groups"] == ["logger", "lab"]
    assert payload["y"] == "value"
    assert payload["aggregation"] == "mean"
    assert payload["points"] == 100
    assert payload["tz"] == "utc"
    assert payload["bucket_seconds"] == 1764
    assert params_log[1][1] == "1764 seconds"
    row = payload["data"][0]
    assert set(row) == {
        "ts",
        "ts_utc",
        "value",
        "min_value",
        "max_value",
        "n",
        "group",
    }
    assert "COALESCE(source_type::text, '')" in statements[1]
    assert 'grp AS "group"' in statements[1]
    assert "GROUP BY bucket, grp" in statements[1]


def test_result_points_uses_the_observation_view_and_bound_timezone() -> None:
    captured: dict[str, object] = {}

    class CapturingCursor(FakeCursor):
        def execute(self, statement, params=None):
            captured["statement"] = statement
            captured["params"] = params

    class CapturingConnection(FakeConnection):
        def cursor(self, row_factory=None):
            return CapturingCursor()

    class CapturingDatabase:
        def connect(self):
            return CapturingConnection()

    settings = ReadSettings(
        database=CapturingDatabase(),
        tokens={"test": "token"},
        site_timezone="America/New_York",
    )
    client = TestClient(create_app(settings))

    response = client.get(
        "/results/points",
        params={
            "start": "2026-01-01T00:00:00",
            "end": "2026-01-02T00:00:00",
            "points": 100,
        },
        headers={"Authorization": "Bearer token"},
    )

    assert response.status_code == 200
    statement = str(captured["statement"])
    assert "FROM observation.v_result" in statement
    assert "observed_at >= (%s AT TIME ZONE %s)" in statement
    assert "observed_at <= (%s AT TIME ZONE %s)" in statement
    assert (
        "date_bin(%s::interval, observed_at AT TIME ZONE %s, %s::timestamp)"
        in statement
    )
    assert "bucket AT TIME ZONE %s AS ts_utc" in statement
    params = tuple(captured["params"])
    assert params[0] == "America/New_York"
    assert params[2] == "America/New_York"
    assert "America/New_York" not in statement


def test_result_points_utc_mode_buckets_instants() -> None:
    captured: dict[str, object] = {}

    class CapturingCursor(FakeCursor):
        def execute(self, statement, params=None):
            captured["statement"] = statement
            captured["params"] = params

    class CapturingConnection(FakeConnection):
        def cursor(self, row_factory=None):
            return CapturingCursor()

    class CapturingDatabase:
        def connect(self):
            return CapturingConnection()

    settings = ReadSettings(
        database=CapturingDatabase(), tokens={"test": "token"}
    )
    client = TestClient(create_app(settings))

    response = client.get(
        "/results/points",
        params={
            "start": "2026-01-01T00:00:00",
            "end": "2026-01-02T00:00:00",
            "points": 100,
            "tz": "utc",
        },
        headers={"Authorization": "Bearer token"},
    )

    assert response.status_code == 200
    statement = str(captured["statement"])
    assert "date_bin(%s::interval, observed_at, %s::timestamptz)" in statement
    assert "bucket AT TIME ZONE %s AS ts" in statement
    assert "bucket AS ts_utc" in statement
    params = tuple(captured["params"])
    assert params[0] == "America/New_York"
    assert params[2].tzinfo is UTC


@pytest.mark.parametrize(
    ("include_nondetects", "value_clause", "value_column"),
    [
        (
            False,
            "(value_kind = 'numeric' AND value_num IS NOT NULL)",
            "value_num AS value",
        ),
        (
            True,
            "((value_kind = 'numeric' AND value_num IS NOT NULL) OR "
            "(value_kind = 'nondetect' AND plot_value IS NOT NULL))",
            "plot_value AS value",
        ),
    ],
)
def test_result_points_selects_nondetects_only_when_asked(
    include_nondetects: bool, value_clause: str, value_column: str
) -> None:
    statements: list[str] = []

    class RecordingCursor(FakeCursor):
        def execute(self, statement, params=None):
            statements.append(statement)

    class RecordingConnection(FakeConnection):
        def cursor(self, row_factory=None):
            return RecordingCursor()

    class RecordingDatabase:
        def connect(self):
            return RecordingConnection()

    settings = ReadSettings(
        database=RecordingDatabase(), tokens={"test": "token"}
    )
    client = TestClient(create_app(settings))

    response = client.get(
        "/results/points",
        params={
            "start": "2026-01-01T00:00:00",
            "end": "2026-01-02T00:00:00",
            "include_nondetects": str(include_nondetects).lower(),
        },
        headers={"Authorization": "Bearer token"},
    )

    assert response.status_code == 200
    assert value_clause in statements[-1]
    assert value_column in statements[-1]


def test_result_points_binds_every_optional_filter() -> None:
    captured: dict[str, object] = {}

    class CapturingCursor(FakeCursor):
        def execute(self, statement, params=None):
            captured["statement"] = statement
            captured["params"] = params

    class CapturingConnection(FakeConnection):
        def cursor(self, row_factory=None):
            return CapturingCursor()

    class CapturingDatabase:
        def connect(self):
            return CapturingConnection()

    settings = ReadSettings(
        database=CapturingDatabase(), tokens={"test": "token"}
    )
    client = TestClient(create_app(settings))
    filters = {
        "location_id": 3,
        "location": "MCMW-04",
        "parameter": "water_level",
        "source_type": "logger",
        "serial": "1096043",
        "channel": 1,
        "fraction_type": "total",
        "detection_flag": "detected",
        "method": "pressure_transducer",
        "quality_flag": "good",
    }

    response = client.get(
        "/results/points",
        params={
            "start": "2026-01-01T00:00:00",
            "end": "2026-01-02T00:00:00",
            "group_by": "parameter",
            **filters,
        },
        headers={"Authorization": "Bearer token"},
    )

    assert response.status_code == 200
    statement = str(captured["statement"])
    for column in (
        "location_id",
        "location",
        "parameter_code",
        "source_type",
        "serial_number",
        "channel_no",
        "fraction_type",
        "detection_flag",
        "method_code",
        "quality_flag",
    ):
        assert f"{column} = %s" in statement
    assert "COALESCE(parameter_code::text, '')" in statement
    params = tuple(captured["params"])
    assert set(filters.values()).issubset(set(params))

