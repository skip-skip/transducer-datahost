"""HTTP client for the datasource admin API (server-side only)."""

from __future__ import annotations

from typing import Any

import httpx


class AdminApiError(RuntimeError):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class AdminClient:
    def __init__(self, base_url: str, token: str, timeout: float = 15.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self._client = httpx.Client(base_url=self.base_url, timeout=timeout)

    def close(self) -> None:
        self._client.close()

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    def _check(self, response: httpx.Response) -> httpx.Response:
        if response.status_code == 401:
            raise AdminApiError(401, "admin API authentication failed")
        if response.status_code >= 400:
            detail = "admin API rejected the request"
            try:
                payload = response.json()
                if isinstance(payload, dict):
                    err = payload.get("error")
                    if isinstance(err, dict) and err.get("message"):
                        detail = str(err["message"])
                    elif payload.get("detail"):
                        detail = str(payload["detail"])
            except ValueError:
                pass
            raise AdminApiError(response.status_code, detail)
        return response

    def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        try:
            resp = self._client.request(method, path, headers=self._headers(), **kwargs)
        except httpx.HTTPError as exc:
            raise AdminApiError(502, "admin API is unreachable") from exc
        self._check(resp)
        if not resp.content:
            return None
        try:
            return resp.json()
        except ValueError as exc:
            raise AdminApiError(502, "admin API returned invalid JSON") from exc

    # Datasources
    def list_datasources(self, kind: str | None = None) -> list[dict[str, Any]]:
        params = {"kind": kind} if kind in {"template", "instance"} else None
        payload = self._request("GET", "/admin/v1/datasources", params=params)
        items = payload.get("items") if isinstance(payload, dict) else None
        return items if isinstance(items, list) else []

    def get_datasource(self, config_id: str) -> dict[str, Any]:
        payload = self._request("GET", f"/admin/v1/datasources/{config_id}")
        return payload if isinstance(payload, dict) else {}

    def create_datasource(self, body: dict[str, Any]) -> dict[str, Any]:
        payload = self._request("POST", "/admin/v1/datasources", json=body)
        return payload if isinstance(payload, dict) else {}

    def update_datasource(self, config_id: str, body: dict[str, Any]) -> dict[str, Any]:
        payload = self._request("PUT", f"/admin/v1/datasources/{config_id}", json=body)
        return payload if isinstance(payload, dict) else {}

    def delete_datasource(self, config_id: str) -> dict[str, Any]:
        payload = self._request("DELETE", f"/admin/v1/datasources/{config_id}")
        return payload if isinstance(payload, dict) else {}

    def validate_datasource(self, config_id: str) -> dict[str, Any]:
        payload = self._request("POST", f"/admin/v1/datasources/{config_id}/validate")
        return payload if isinstance(payload, dict) else {}

    def test_connection(
        self, config_id: str, *, secrets: dict[str, str] | None = None
    ) -> dict[str, Any]:
        body = {"secrets": secrets or {}}
        payload = self._request(
            "POST", f"/admin/v1/datasources/{config_id}/test-connection", json=body
        )
        return payload if isinstance(payload, dict) else {}

    def test_connection_unsaved(
        self, *, config: dict[str, Any], secrets: dict[str, str] | None = None
    ) -> dict[str, Any]:
        body = {"config": config, "secrets": secrets or {}}
        payload = self._request("POST", "/admin/v1/datasources/test-connection", json=body)
        return payload if isinstance(payload, dict) else {}

    def datasource_status(self, config_id: str) -> dict[str, Any]:
        payload = self._request("GET", f"/admin/v1/datasources/{config_id}/status")
        return payload if isinstance(payload, dict) else {}

    def datasource_runs(self, config_id: str, *, limit: int = 20) -> list[dict[str, Any]]:
        payload = self._request(
            "GET", f"/admin/v1/datasources/{config_id}/runs", params={"limit": limit}
        )
        items = payload.get("items") if isinstance(payload, dict) else None
        return items if isinstance(items, list) else []

    # Credentials (metadata only; payload write-only)
    def list_credentials(self) -> list[dict[str, Any]]:
        payload = self._request("GET", "/admin/v1/credentials")
        items = payload.get("items") if isinstance(payload, dict) else None
        return items if isinstance(items, list) else []

    def create_credential(self, body: dict[str, Any]) -> dict[str, Any]:
        payload = self._request("POST", "/admin/v1/credentials", json=body)
        return payload if isinstance(payload, dict) else {}

    def rotate_credential(self, credential_id: str, body: dict[str, Any]) -> dict[str, Any]:
        payload = self._request("PUT", f"/admin/v1/credentials/{credential_id}", json=body)
        return payload if isinstance(payload, dict) else {}

    def delete_credential(self, credential_id: str) -> dict[str, Any]:
        payload = self._request("DELETE", f"/admin/v1/credentials/{credential_id}")
        return payload if isinstance(payload, dict) else {}

    # Dataset demands (DB-backed scheduler demand declarations)
    def list_dataset_demands(self) -> list[dict[str, Any]]:
        payload = self._request("GET", "/admin/v1/dataset-demands")
        items = payload.get("items") if isinstance(payload, dict) else None
        return items if isinstance(items, list) else []

    def list_dataset_demand_status(self) -> list[dict[str, Any]]:
        payload = self._request("GET", "/admin/v1/dataset-demands/status")
        items = payload.get("items") if isinstance(payload, dict) else None
        return items if isinstance(items, list) else []

    def create_dataset_demand(self, body: dict[str, Any]) -> dict[str, Any]:
        payload = self._request("POST", "/admin/v1/dataset-demands", json=body)
        return payload if isinstance(payload, dict) else {}

    def update_dataset_demand(self, dataset_id: str, body: dict[str, Any]) -> dict[str, Any]:
        payload = self._request("PUT", f"/admin/v1/dataset-demands/{dataset_id}", json=body)
        return payload if isinstance(payload, dict) else {}

    def delete_dataset_demand(self, dataset_id: str, *, target_source_id: str | None = None) -> dict[str, Any]:
        params = {"target_source_id": target_source_id} if target_source_id else None
        payload = self._request("DELETE", f"/admin/v1/dataset-demands/{dataset_id}", params=params)
        return payload if isinstance(payload, dict) else {}

    def sync_dataset_demands(self, body: dict[str, Any]) -> dict[str, Any]:
        payload = self._request("POST", "/admin/v1/dataset-demands/sync", json=body)
        return payload if isinstance(payload, dict) else {}
