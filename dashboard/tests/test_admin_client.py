import httpx

from transducer_dashboard.admin_client import AdminApiError, AdminClient


def test_admin_client_lists_datasources() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer tok"
        assert request.url.path == "/admin/v1/datasources"
        return httpx.Response(200, json={"items": [{"config_id": "mace-a"}], "count": 1})

    transport = httpx.MockTransport(handler)
    client = AdminClient("http://admin", "tok")
    client._client = httpx.Client(base_url="http://admin", transport=transport)
    try:
        items = client.list_datasources()
    finally:
        client.close()
    assert items[0]["config_id"] == "mace-a"


def test_admin_client_surfaces_error() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": {"message": "bad config"}})

    transport = httpx.MockTransport(handler)
    client = AdminClient("http://admin", "tok")
    client._client = httpx.Client(base_url="http://admin", transport=transport)
    try:
        try:
            client.validate_datasource("x")
        except AdminApiError as exc:
            assert exc.status_code == 400
            assert "bad config" in str(exc)
        else:
            raise AssertionError("expected AdminApiError")
    finally:
        client.close()

def test_admin_client_lists_dataset_demands() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer tok"
        if request.url.path == "/admin/v1/dataset-demands":
            return httpx.Response(200, json={"items": [{"dataset_id": "ds1"}], "count": 1})
        if request.url.path == "/admin/v1/dataset-demands/status":
            return httpx.Response(200, json={"items": [{"dataset_id": "ds1", "stale": False}], "count": 1})
        return httpx.Response(404, json={"error": {"message": "no"}})

    transport = httpx.MockTransport(handler)
    client = AdminClient("http://admin", "tok")
    client._client = httpx.Client(base_url="http://admin", transport=transport)
    try:
        assert client.list_dataset_demands()[0]["dataset_id"] == "ds1"
        assert client.list_dataset_demand_status()[0]["stale"] is False
    finally:
        client.close()




def test_admin_client_filters_datasources_by_kind() -> None:
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.params.get("kind"))
        return httpx.Response(200, json={"items": [], "count": 0})

    transport = httpx.MockTransport(handler)
    client = AdminClient("http://admin", "tok")
    client._client = httpx.Client(base_url="http://admin", transport=transport)
    try:
        client.list_datasources(kind="template")
        client.list_datasources(kind="instance")
        client.list_datasources(kind="bogus")
    finally:
        client.close()
    assert seen == ["template", "instance", None]
