"""Ticket 051: ReadClient and AdminClient response contracts.

Deterministic contract tests against representative API fixtures: success
payloads, 204 no-content chart responses, 401/404/422/5xx error envelopes,
malformed payloads, and redacted admin error handling.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
from typing import Any

import httpx
import pytest

from transducer_dashboard.admin_client import AdminApiError, AdminClient
from transducer_dashboard.read_client import ReadApiError, ReadClient

PNG = b"\x89PNG\r\n\x1a\ncontract-png-fixture"
BOKEH_DOC = {"doc": {"roots": []}, "root_id": "p1"}
SECRET = "super-secret-token-9f8e7d6c"


@contextmanager
def _read_client(handler: Callable[[httpx.Request], httpx.Response]):
    client = ReadClient("http://read-api:8080")
    client._client = httpx.Client(
        base_url="http://read-api:8080", transport=httpx.MockTransport(handler)
    )
    try:
        yield client
    finally:
        client.close()


@contextmanager
def _admin_client(handler: Callable[[httpx.Request], httpx.Response]):
    client = AdminClient("http://admin-api:8080", "admin-token")
    client._client = httpx.Client(
        base_url="http://admin-api:8080", transport=httpx.MockTransport(handler)
    )
    try:
        yield client
    finally:
        client.close()


@pytest.mark.parametrize(
    ("status", "category"),
    [
        (401, "unauthorized"),
        (403, "unauthorized"),
        (404, "not_found"),
        (400, "validation"),
        (422, "validation"),
        (429, "unreachable"),
        (500, "unreachable"),
        (502, "unreachable"),
        (503, "unreachable"),
        (504, "unreachable"),
    ],
)
def test_read_client_error_envelope_contract(status: int, category: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == f"Bearer {SECRET}"
        return httpx.Response(
            status,
            json={"detail": f"upstream failure mentioning {SECRET}"},
        )

    with _read_client(handler) as client:
        with pytest.raises(ReadApiError) as excinfo:
            client.whoami(SECRET)
    error = excinfo.value
    assert error.status_code == status
    assert error.category == category
    assert f"HTTP {status}" in error.user_message
    assert SECRET not in error.user_message
    if status in (400, 422):
        assert "upstream failure" not in error.user_message  # strict redaction
    assert "HTTP" in error.user_message


def test_read_client_204_no_content_contracts() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        return httpx.Response(204)

    with _read_client(handler) as client:
        assert client.chart_png("t", params={"start": "a"}) is None
        assert client.render_chart_png("t", params={}, payload={}) is None
        assert client.render_chart_bokeh("t", params={}, payload={}) is None
        assert client.render_legend_png("t", params={}, payload={}) is None

    assert seen == [
        "/charts/timeseries.png",
        "/charts/render.png",
        "/charts/render.bokeh",
        "/charts/legend.png",
    ]


def test_read_client_success_payload_contracts() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/whoami":
            return httpx.Response(200, json={"label": "read-key"})
        if path == "/readings":
            return httpx.Response(
                200, json={"data": [{"ts": "2026-01-01", "value": 1}], "count": 1}
            )
        if path == "/charts/templates":
            return httpx.Response(200, json={"templates": [{"name": "timeseries"}]})
        if path == "/charts/render.bokeh":
            return httpx.Response(200, json=BOKEH_DOC)
        if path == "/charts/legend":
            return httpx.Response(200, json={"channels": ["A"], "groups": ["G"]})
        if path == "/charts/render.png":
            return httpx.Response(200, content=PNG, headers={"content-type": "image/png"})
        if path == "/results/points":
            assert request.url.params["include_nondetects"] == "true"
            return httpx.Response(200, json={"data": [{"ts": "2026-01-01", "value": 2}]})
        return httpx.Response(404)

    with _read_client(handler) as client:
        assert client.whoami("t") == "read-key"
        assert client.readings("t", start="2026-01-01")["count"] == 1
        assert client.chart_templates("t")["templates"][0]["name"] == "timeseries"
        assert client.render_chart_bokeh("t", params={}, payload={}) == BOKEH_DOC
        assert client.legend_entries("t", params={}, payload={})["channels"] == ["A"]
        assert client.render_chart_png("t", params={}, payload={}) == PNG
        points = client.result_points(
            "t", start="a", end="b", points=10, include_nondetects=True
        )
        assert points[0]["value"] == 2


@pytest.mark.parametrize(
    ("path", "response", "status", "category"),
    [
        ("/whoami", {"label": 123}, 502, "invalid_payload"),
        ("/whoami", "not-a-dict", 502, "invalid_payload"),
        ("/loggers", {"data": "not-a-list"}, 502, "invalid_payload"),
        ("/loggers", "not-a-dict", 502, "invalid_payload"),
        ("/readings", {"data": "not-a-list"}, 502, "invalid_payload"),
        ("/series/7", {"data": ["not-a-dict"]}, 404, "not_found"),
        ("/charts/templates", [{"name": "bad"}], 502, "invalid_payload"),
        ("/charts/legend", ["bad"], 502, "invalid_payload"),
    ],
)
def test_read_client_rejects_malformed_json_payloads(
    path: str, response: Any, status: int, category: str
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == path
        return httpx.Response(200, json=response)

    with _read_client(handler) as client:
        with pytest.raises(ReadApiError) as excinfo:
            if path == "/whoami":
                client.whoami("t")
            elif path == "/loggers":
                client.loggers("t")
            elif path == "/readings":
                client.readings("t")
            elif path == "/series/7":
                client.series_detail("t", 7)
            elif path == "/charts/templates":
                client.chart_templates("t")
            else:
                client.legend_entries("t", params={}, payload={})
    assert excinfo.value.status_code == status
    assert excinfo.value.category == category


def test_read_client_rejects_invalid_json_and_chart_bytes() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/loggers":
            return httpx.Response(200, content=b"{broken")
        if request.url.path == "/charts/render.png":
            return httpx.Response(200, content=b"not-a-png", headers={"content-type": "image/png"})
        if request.url.path == "/charts/render.bokeh":
            return httpx.Response(200, json={"doc": {}})
        if request.url.path == "/charts/legend.png":
            return httpx.Response(200, content=PNG, headers={"content-type": "text/plain"})
        return httpx.Response(404)

    with _read_client(handler) as client:
        with pytest.raises(ReadApiError) as bad_json:
            client.loggers("t")
        assert bad_json.value.category == "invalid_payload"
        with pytest.raises(ReadApiError) as bad_png:
            client.render_chart_png("t", params={}, payload={})
        assert bad_png.value.category == "invalid_payload"
        with pytest.raises(ReadApiError) as bad_bokeh:
            client.render_chart_bokeh("t", params={}, payload={})
        assert bad_bokeh.value.category == "invalid_payload"
        with pytest.raises(ReadApiError) as bad_type:
            client.render_legend_png("t", params={}, payload={})
        assert bad_type.value.category == "invalid_payload"


def test_read_client_transport_failures_redact_network_details() -> None:
    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("connection to internal-host:5432 timed out", request=request)

    def connect_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"failed to reach {SECRET}@internal-host", request=request)

    with _read_client(timeout_handler) as client:
        with pytest.raises(ReadApiError) as excinfo:
            client.loggers("t")
    assert excinfo.value.status_code == 504
    assert excinfo.value.category == "unreachable"
    assert "internal-host" not in excinfo.value.user_message

    with _read_client(connect_handler) as client:
        with pytest.raises(ReadApiError) as excinfo:
            client.loggers("t")
    assert excinfo.value.status_code == 502
    assert SECRET not in excinfo.value.user_message


@pytest.mark.parametrize(
    ("status", "category"),
    [
        (401, "unauthorized"),
        (403, "unauthorized"),
        (404, "not_found"),
        (400, "validation"),
        (422, "validation"),
        (500, "unreachable"),
        (503, "unreachable"),
    ],
)
def test_admin_client_error_envelope_contract(status: int, category: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer admin-token"
        return httpx.Response(
            status,
            json={"error": {"message": f"invalid credential {SECRET}"}},
        )

    with _admin_client(handler) as client:
        with pytest.raises(AdminApiError) as excinfo:
            client.list_datasources()
    error = excinfo.value
    assert error.status_code == status
    assert error.category == category
    assert f"HTTP {status}" in error.user_message
    assert SECRET not in error.user_message
    assert "credential" not in error.user_message.lower()


def test_admin_client_success_payload_and_empty_body_contracts() -> None:
    seen: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        path = request.url.path
        if path == "/admin/v1/datasources/tpl-1/test-connection":
            return httpx.Response(200, json={"ok": True, "checks": []})
        if path == "/admin/v1/datasources" and request.method == "POST":
            return httpx.Response(201, json={"config_id": "inst-1"})
        if path == "/admin/v1/dataset-demands/sync":
            return httpx.Response(204)
        if path == "/admin/v1/credentials":
            return httpx.Response(200, json={"items": [{"credential_id": "cred-1"}]})
        if path == "/admin/v1/dataset-demands/status":
            return httpx.Response(200, json={"items": [{"dataset_id": "ds1"}]})
        return httpx.Response(404, json={"error": {"message": "missing"}})

    with _admin_client(handler) as client:
        assert client.test_connection("tpl-1", secrets={"password": SECRET})["ok"] is True
        assert client.create_datasource({"config_id": "inst-1"})["config_id"] == "inst-1"
        assert client.sync_dataset_demands({"datasets": []}) == {}
        assert client.list_credentials()[0]["credential_id"] == "cred-1"
        assert client.list_dataset_demand_status()[0]["dataset_id"] == "ds1"

    assert seen == [
        ("POST", "/admin/v1/datasources/tpl-1/test-connection"),
        ("POST", "/admin/v1/datasources"),
        ("POST", "/admin/v1/dataset-demands/sync"),
        ("GET", "/admin/v1/credentials"),
        ("GET", "/admin/v1/dataset-demands/status"),
    ]


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"items": "bad"}, "invalid datasources list"),
        (["not-a-dict"], "invalid datasources response"),
        (b"{broken", "invalid JSON"),
    ],
)
def test_admin_client_rejects_malformed_payloads(payload: Any, expected: str) -> None:
    if isinstance(payload, bytes):
        response = httpx.Response(200, content=payload)
    else:
        response = httpx.Response(200, json=payload)
    with _admin_client(lambda _request: response) as client:
        with pytest.raises(AdminApiError) as excinfo:
            client.list_datasources()
    assert excinfo.value.category == "invalid_payload"
    assert excinfo.value.status_code == 502
    assert expected.lower() in str(excinfo.value).lower()
    assert "invalid payload" in excinfo.value.user_message.lower()
    assert "check the API logs" in excinfo.value.user_message


def test_admin_client_transport_failures_and_non_json_error_body() -> None:
    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("timed out", request=request)

    with _admin_client(timeout_handler) as client:
        with pytest.raises(AdminApiError) as excinfo:
            client.datasource_status("inst-1")
    assert excinfo.value.status_code == 504
    assert excinfo.value.category == "unreachable"

    def bad_gateway(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(502, content=b"<html>bad gateway</html>")

    with _admin_client(bad_gateway) as client:
        with pytest.raises(AdminApiError) as excinfo:
            client.datasource_status("inst-1")
    assert excinfo.value.status_code == 502
    assert "bad gateway" not in excinfo.value.user_message
