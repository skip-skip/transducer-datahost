"""HTTP client for the datasource admin API (server-side only)."""

from __future__ import annotations

from typing import Any

import httpx

from .api_errors import (
    category_for_status,
    format_api_error,
    sanitize_detail,
)


class AdminApiError(RuntimeError):
    def __init__(
        self,
        status_code: int,
        detail: str,
        *,
        category: str | None = None,
        safe_detail: bool = False,
    ) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail
        self.category = category or category_for_status(status_code)
        self.safe_detail = bool(safe_detail)

    @property
    def user_message(self) -> str:
        """Return a redacted, actionable user-facing message."""

        return format_api_error(
            "admin API",
            self.status_code,
            self.detail,
            category=self.category,
            safe_detail=self.safe_detail,
        )


class AdminClient:
    def __init__(self, base_url: str, token: str, timeout: float = 15.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = float(timeout)
        self._client = httpx.Client(
            base_url=self.base_url,
            timeout=httpx.Timeout(self.timeout, connect=min(self.timeout, 5.0)),
        )

    def close(self) -> None:
        self._client.close()

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    def _check(self, response: httpx.Response) -> httpx.Response:
        if response.status_code in (401, 403):
            raise AdminApiError(
                response.status_code,
                "admin API authentication failed",
                category="unauthorized",
            )
        if response.status_code == 404:
            raise AdminApiError(404, "not found", category="not_found")
        if response.status_code >= 400:
            detail = "admin API rejected the request"
            safe_detail = False
            category = category_for_status(response.status_code)
            if category in {"validation", "not_found"}:
                try:
                    payload = response.json()
                    if isinstance(payload, dict):
                        err = payload.get("error")
                        raw = err.get("message") if isinstance(err, dict) else None
                        if not raw:
                            raw = payload.get("detail")
                        if not raw and isinstance(err, dict):
                            raw = err.get("detail")
                        safe = sanitize_detail(raw)
                        if safe:
                            detail = safe
                            safe_detail = True
                except ValueError:
                    pass
            raise AdminApiError(
                response.status_code, detail, category=category, safe_detail=safe_detail
            )
        return response

    def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        try:
            resp = self._client.request(method, path, headers=self._headers(), **kwargs)
        except httpx.TimeoutException as exc:
            raise AdminApiError(
                504, "admin API request timed out", category="unreachable"
            ) from exc
        except httpx.HTTPError as exc:
            raise AdminApiError(
                502, "admin API is unreachable", category="unreachable"
            ) from exc
        self._check(resp)
        if not resp.content:
            return {}
        try:
            return resp.json()
        except ValueError as exc:
            raise AdminApiError(
                502,
                "admin API returned invalid JSON",
                category="invalid_payload",
            ) from exc

    def _expect_dict(self, payload: Any, label: str) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise AdminApiError(
                502,
                f"admin API returned an invalid {label} response",
                category="invalid_payload",
            )
        return payload

    def _expect_items(self, payload: Any, label: str) -> list[dict[str, Any]]:
        data = self._expect_dict(payload, label)
        items = data.get("items")
        if not isinstance(items, list):
            raise AdminApiError(
                502,
                f"admin API returned an invalid {label} list",
                category="invalid_payload",
            )
        return items

    # Datasources
    def list_datasources(self, kind: str | None = None) -> list[dict[str, Any]]:
        params = {"kind": kind} if kind in {"template", "instance"} else None
        return self._expect_items(
            self._request("GET", "/admin/v1/datasources", params=params), "datasources"
        )

    def get_datasource(self, config_id: str) -> dict[str, Any]:
        return self._expect_dict(
            self._request("GET", f"/admin/v1/datasources/{config_id}"), "datasource"
        )

    def create_datasource(self, body: dict[str, Any]) -> dict[str, Any]:
        return self._expect_dict(
            self._request("POST", "/admin/v1/datasources", json=body), "datasource"
        )

    def update_datasource(self, config_id: str, body: dict[str, Any]) -> dict[str, Any]:
        return self._expect_dict(
            self._request("PUT", f"/admin/v1/datasources/{config_id}", json=body),
            "datasource",
        )

    def delete_datasource(self, config_id: str) -> dict[str, Any]:
        return self._expect_dict(
            self._request("DELETE", f"/admin/v1/datasources/{config_id}"),
            "delete datasource",
        )

    def validate_datasource(self, config_id: str) -> dict[str, Any]:
        return self._expect_dict(
            self._request("POST", f"/admin/v1/datasources/{config_id}/validate"),
            "validation",
        )

    def test_connection(
        self, config_id: str, *, secrets: dict[str, str] | None = None
    ) -> dict[str, Any]:
        body = {"secrets": secrets or {}}
        return self._expect_dict(
            self._request(
                "POST", f"/admin/v1/datasources/{config_id}/test-connection", json=body
            ),
            "connection test",
        )

    def test_connection_unsaved(
        self, *, config: dict[str, Any], secrets: dict[str, str] | None = None
    ) -> dict[str, Any]:
        body = {"config": config, "secrets": secrets or {}}
        return self._expect_dict(
            self._request("POST", "/admin/v1/datasources/test-connection", json=body),
            "connection test",
        )

    def datasource_status(self, config_id: str) -> dict[str, Any]:
        return self._expect_dict(
            self._request("GET", f"/admin/v1/datasources/{config_id}/status"), "status"
        )

    def datasource_runs(self, config_id: str, *, limit: int = 20) -> list[dict[str, Any]]:
        return self._expect_items(
            self._request(
                "GET", f"/admin/v1/datasources/{config_id}/runs", params={"limit": limit}
            ),
            "runs",
        )

    # Credentials (metadata only; payload write-only)
    def list_credentials(self) -> list[dict[str, Any]]:
        return self._expect_items(
            self._request("GET", "/admin/v1/credentials"), "credentials"
        )

    def create_credential(self, body: dict[str, Any]) -> dict[str, Any]:
        return self._expect_dict(
            self._request("POST", "/admin/v1/credentials", json=body), "credential"
        )

    def rotate_credential(self, credential_id: str, body: dict[str, Any]) -> dict[str, Any]:
        return self._expect_dict(
            self._request("PUT", f"/admin/v1/credentials/{credential_id}", json=body),
            "credential",
        )

    def delete_credential(self, credential_id: str) -> dict[str, Any]:
        return self._expect_dict(
            self._request("DELETE", f"/admin/v1/credentials/{credential_id}"),
            "delete credential",
        )

    # Dataset demands (DB-backed scheduler demand declarations)
    def list_dataset_demands(self) -> list[dict[str, Any]]:
        return self._expect_items(
            self._request("GET", "/admin/v1/dataset-demands"), "dataset demands"
        )

    def list_dataset_demand_status(self) -> list[dict[str, Any]]:
        return self._expect_items(
            self._request("GET", "/admin/v1/dataset-demands/status"),
            "dataset demand status",
        )

    def create_dataset_demand(self, body: dict[str, Any]) -> dict[str, Any]:
        return self._expect_dict(
            self._request("POST", "/admin/v1/dataset-demands", json=body),
            "dataset demand",
        )

    def update_dataset_demand(self, dataset_id: str, body: dict[str, Any]) -> dict[str, Any]:
        return self._expect_dict(
            self._request("PUT", f"/admin/v1/dataset-demands/{dataset_id}", json=body),
            "dataset demand",
        )

    def delete_dataset_demand(
        self, dataset_id: str, *, target_source_id: str | None = None
    ) -> dict[str, Any]:
        params = {"target_source_id": target_source_id} if target_source_id else None
        return self._expect_dict(
            self._request(
                "DELETE", f"/admin/v1/dataset-demands/{dataset_id}", params=params
            ),
            "delete dataset demand",
        )

    def sync_dataset_demands(self, body: dict[str, Any]) -> dict[str, Any]:
        return self._expect_dict(
            self._request("POST", "/admin/v1/dataset-demands/sync", json=body),
            "dataset demand sync",
        )
