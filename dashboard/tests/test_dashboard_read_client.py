import json

import httpx
import pytest

from transducer_dashboard.read_client import ReadApiError, ReadClient


def make_client(handler) -> ReadClient:
    client = ReadClient("http://read-api:8080")
    client._client = httpx.Client(
        base_url="http://read-api:8080", transport=httpx.MockTransport(handler)
    )
    return client


def test_whoami_forwards_bearer_token() -> None:
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(200, json={"label": "alice"})

    client = make_client(handler)

    assert client.whoami("secret") == "alice"
    assert seen == {"path": "/whoami", "auth": "Bearer secret"}


def test_401_becomes_read_api_error() -> None:
    client = make_client(lambda request: httpx.Response(401, json={"detail": "no"}))

    with pytest.raises(ReadApiError) as excinfo:
        client.whoami("bad")

    assert excinfo.value.status_code == 401


def test_loggers_series_and_points() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/loggers":
            return httpx.Response(200, json={"data": [{"serial_number": "123"}]})
        if request.url.path == "/series":
            assert request.url.params["serial"] == "123"
            return httpx.Response(200, json={"data": [{"series_id": 7}]})
        if request.url.path == "/series/7":
            return httpx.Response(200, json={"data": {"series_id": 7, "unit": "m"}})
        if request.url.path == "/series/7/points":
            assert request.url.params["points"] == "500"
            assert request.url.params["tz"] == "local"
            return httpx.Response(
                200, json={"data": [{"ts": "2026-01-01T00:00:00", "value": 1.5}]}
            )
        return httpx.Response(404)

    client = make_client(handler)

    assert client.loggers("t")[0]["serial_number"] == "123"
    assert client.series("t", serial="123")[0]["series_id"] == 7
    assert client.series_detail("t", 7)["unit"] == "m"
    assert client.points(
        "t", 7, start="a", end="b", points=500
    )[0]["value"] == 1.5


def test_missing_series_raises_404() -> None:
    client = make_client(lambda request: httpx.Response(404, json={"detail": "x"}))

    with pytest.raises(ReadApiError) as excinfo:
        client.series_detail("t", 99)

    assert excinfo.value.status_code == 404


def test_locations_and_location_scoped_series() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/locations":
            return httpx.Response(
                200, json={"data": [{"location_id": 3, "name": "MCMW-04"}]}
            )
        if request.url.path == "/locations/3/series":
            assert request.url.params["limit"] == "1000"
            return httpx.Response(200, json={"data": [{"series_id": 9}]})
        return httpx.Response(404)

    client = make_client(handler)

    assert client.locations("t")[0]["name"] == "MCMW-04"
    assert client.series_at_location("t", 3)[0]["series_id"] == 9


def test_points_forward_location_scope() -> None:
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/series/9/points":
            seen["location_id"] = request.url.params.get("location_id")
            return httpx.Response(200, json={"data": [{"value": 1.0}]})
        return httpx.Response(404)

    client = make_client(handler)

    assert client.points(
        "t", 9, start="a", end="b", points=5, location_id=3
    )[0]["value"] == 1.0
    assert seen["location_id"] == "3"

    client.points("t", 9, start="a", end="b", points=5)
    assert seen["location_id"] is None


def test_grouped_points_forwards_window_and_group() -> None:
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/points"
        seen.update(request.url.params)
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "ts": "2026-11-10T00:00:00",
                        "value": 1.0,
                        "group": "LEVEL",
                    }
                ]
            },
        )

    client = make_client(handler)

    rows = client.grouped_points(
        "t",
        start="a",
        end="b",
        points=50,
        tz="local",
        group_by="identification",
    )

    assert rows[0]["group"] == "LEVEL"
    assert dict(seen) == {
        "start": "a",
        "end": "b",
        "points": "50",
        "tz": "local",
        "y": "value",
        "aggregation": "mean",
        "group_by": "identification",
    }

    seen.clear()
    client.grouped_points("t", start="a", end="b", points=50)
    assert "group_by" not in seen
    assert seen["y"] == "value"
    assert seen["aggregation"] == "mean"


def test_grouped_points_forwards_y_and_aggregation() -> None:
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/points"
        seen.update(request.url.params)
        return httpx.Response(200, json={"data": []})

    client = make_client(handler)

    client.grouped_points(
        "t",
        start="a",
        end="b",
        points=50,
        y="min_value",
        aggregation="sum",
    )

    assert seen["y"] == "min_value"
    assert seen["aggregation"] == "sum"


def test_chart_png_forwards_params_and_returns_bytes() -> None:
    seen = {}
    png = b"\x89PNG\r\n\x1a\nimage"

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/charts/timeseries.png"
        seen.update(request.url.params)
        assert request.headers.get("authorization") == "Bearer secret"
        return httpx.Response(200, content=png, headers={"content-type": "image/png"})

    client = make_client(handler)

    result = client.chart_png(
        "secret",
        params={
            "start": "a",
            "end": "b",
            "points": 50,
            "x": "ts_utc",
            "group_by": "identification",
            "width": 640,
        },
    )

    assert result == png
    assert dict(seen) == {
        "start": "a",
        "end": "b",
        "points": "50",
        "x": "ts_utc",
        "group_by": "identification",
        "width": "640",
    }


def test_chart_templates_forwards_the_bearer_token() -> None:
    seen = {}
    catalog = {"schema": "geofig-engine/template-description", "templates": []}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/charts/templates"
        assert request.method == "GET"
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(200, json=catalog)

    client = make_client(handler)

    assert client.chart_templates("secret") == catalog
    assert seen == {"auth": "Bearer secret"}


def test_chart_templates_rejects_a_non_object_payload() -> None:
    client = make_client(lambda request: httpx.Response(200, json=[]))

    with pytest.raises(ReadApiError, match="invalid template catalog"):
        client.chart_templates("t")


def test_render_chart_png_forwards_query_and_json_body() -> None:
    seen = {}
    png = b"\x89PNG\r\n\x1a\nimage"

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/charts/render.png"
        assert request.method == "POST"
        seen["params"] = dict(request.url.params)
        seen["body"] = json.loads(request.content)
        seen["auth"] = request.headers.get("authorization")
        assert request.headers["content-type"].startswith("application/json")
        return httpx.Response(200, content=png, headers={"content-type": "image/png"})

    client = make_client(handler)

    result = client.render_chart_png(
        "secret",
        params={"start": "a", "end": "b", "points": 50, "aggregation": "sum"},
        payload={
            "template": "timeseries",
            "mapping": {"x": "ts", "y": "value"},
            "settings": {"title": "Level"},
        },
    )

    assert result == png
    assert seen == {
        "params": {"start": "a", "end": "b", "points": "50", "aggregation": "sum"},
        "body": {
            "template": "timeseries",
            "mapping": {"x": "ts", "y": "value"},
            "settings": {"title": "Level"},
        },
        "auth": "Bearer secret",
    }


def test_render_chart_png_treats_204_as_no_data() -> None:
    client = make_client(lambda request: httpx.Response(204))

    assert (
        client.render_chart_png("t", params={}, payload={"template": "timeseries"})
        is None
    )


def test_render_chart_png_reports_validation_errors() -> None:
    client = make_client(
        lambda request: httpx.Response(400, json={"detail": "unknown chart template"})
    )

    with pytest.raises(ReadApiError) as excinfo:
        client.render_chart_png(
            "t", params={}, payload={"template": "missing"}
        )

    assert excinfo.value.status_code == 400
    assert excinfo.value.detail == "unknown chart template"


def test_render_chart_bokeh_forwards_query_and_returns_the_document() -> None:
    seen = {}
    item = {"target_id": None, "root_id": "p1", "doc": {"roots": []}}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/charts/render.bokeh"
        assert request.method == "POST"
        seen["params"] = dict(request.url.params)
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json=item)

    client = make_client(handler)

    result = client.render_chart_bokeh(
        "secret",
        params={"start": "a", "end": "b", "points": 50},
        payload={"template": "timeseries", "renderer": "bokeh"},
    )

    assert result == item
    assert seen == {
        "params": {"start": "a", "end": "b", "points": "50"},
        "body": {"template": "timeseries", "renderer": "bokeh"},
    }


def test_render_chart_bokeh_treats_204_as_no_data() -> None:
    client = make_client(lambda request: httpx.Response(204))

    assert (
        client.render_chart_bokeh(
            "t", params={}, payload={"template": "timeseries", "renderer": "bokeh"}
        )
        is None
    )


def test_render_chart_bokeh_rejects_a_malformed_document() -> None:
    client = make_client(
        lambda request: httpx.Response(200, json={"root_id": "p1"})
    )

    with pytest.raises(ReadApiError) as excinfo:
        client.render_chart_bokeh(
            "t", params={}, payload={"template": "timeseries", "renderer": "bokeh"}
        )

    assert excinfo.value.status_code == 502
    assert excinfo.value.detail == "read API returned an invalid Bokeh document"


def test_chart_png_treats_204_as_no_data() -> None:
    client = make_client(lambda request: httpx.Response(204))

    assert client.chart_png("t", params={"start": "a"}) is None


def test_chart_png_rejects_a_non_png_response() -> None:
    client = make_client(
        lambda request: httpx.Response(200, json={"detail": "wrong endpoint"})
    )

    with pytest.raises(ReadApiError) as excinfo:
        client.chart_png("t", params={"start": "a"})

    assert "non-PNG" in str(excinfo.value)


def test_chart_png_rejects_an_invalid_png_signature() -> None:
    client = make_client(
        lambda request: httpx.Response(
            200, content=b"not-a-png", headers={"content-type": "image/png"}
        )
    )

    with pytest.raises(ReadApiError) as excinfo:
        client.chart_png("t", params={"start": "a"})

    assert "invalid PNG" in str(excinfo.value)


def test_result_points_forwards_window_filters_and_nondetects() -> None:
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/results/points"
        seen.update(request.url.params)
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "ts": "2026-11-10T00:00:00",
                        "ts_utc": "2026-11-10T05:00:00+00:00",
                        "value": 1.0,
                        "group": "logger",
                    }
                ]
            },
        )

    client = make_client(handler)

    rows = client.result_points(
        "t",
        start="a",
        end="b",
        points=50,
        tz="utc",
        group_by="source_type",
        y="value",
        aggregation="max",
        include_nondetects=True,
        location_id=3,
        parameter="water_level",
        source_type="logger",
        channel=1,
        quality_flag="good",
    )

    assert rows[0]["group"] == "logger"
    assert dict(seen) == {
        "start": "a",
        "end": "b",
        "points": "50",
        "tz": "utc",
        "y": "value",
        "aggregation": "max",
        "include_nondetects": "true",
        "group_by": "source_type",
        "location_id": "3",
        "parameter": "water_level",
        "source_type": "logger",
        "channel": "1",
        "quality_flag": "good",
    }

    seen.clear()
    client.result_points("t", start="a", end="b", points=50)
    assert "group_by" not in seen
    assert seen["include_nondetects"] == "false"
    assert seen["aggregation"] == "mean"


def test_transport_failure_becomes_502() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    client = make_client(handler)

    with pytest.raises(ReadApiError) as excinfo:
        client.loggers("t")

    assert excinfo.value.status_code == 502


def test_read_client_redacts_validation_error_detail() -> None:
    client = make_client(
        lambda request: httpx.Response(422, json={"detail": 'invalid "password": "hunter2"'})
    )
    with pytest.raises(ReadApiError) as excinfo:
        client.whoami("t")
    assert excinfo.value.category == "validation"
    assert excinfo.value.status_code == 422
    assert "hunter2" not in excinfo.value.user_message
    assert "password" not in excinfo.value.user_message.lower()
    assert "HTTP 422" in excinfo.value.user_message


def test_read_client_redacts_bearer_and_userinfo_details() -> None:
    client = make_client(
        lambda request: httpx.Response(400, json={"detail": "Bearer eyJhbGciOiJIUzI1NiJ9.abcdefghijklmnop"})
    )
    with pytest.raises(ReadApiError) as excinfo:
        client.whoami("t")
    assert "eyJhbGciOiJIUzI1NiJ9" not in excinfo.value.user_message

    client = make_client(
        lambda request: httpx.Response(400, json={"detail": "connection to https://user:supersecret@host failed"})
    )
    with pytest.raises(ReadApiError) as excinfo:
        client.whoami("t")
    assert "supersecret" not in excinfo.value.user_message


def test_read_client_malformed_list_payload_is_not_silently_empty() -> None:
    client = make_client(lambda request: httpx.Response(200, json={"data": {"oops": 1}}))
    with pytest.raises(ReadApiError) as excinfo:
        client.loggers("t")
    assert excinfo.value.category == "invalid_payload"
    assert "invalid payload" in excinfo.value.user_message.lower()
