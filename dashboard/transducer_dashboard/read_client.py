"""HTTP client for the existing read-only API."""

from __future__ import annotations

from typing import Any

import httpx


class ReadApiError(RuntimeError):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class ReadClient:
    def __init__(self, base_url: str, timeout: float = 15.0) -> None:
        self.base_url = base_url.rstrip("/")
        self._client = httpx.Client(base_url=self.base_url, timeout=timeout)

    def close(self) -> None:
        self._client.close()

    def _check_response(self, response: httpx.Response) -> httpx.Response:
        if response.status_code == 401:
            raise ReadApiError(401, "invalid or expired token")
        if response.status_code == 404:
            raise ReadApiError(404, "not found")
        if response.status_code >= 400:
            detail = "read API rejected the request"
            try:
                payload = response.json()
                if isinstance(payload, dict) and payload.get("detail"):
                    detail = str(payload["detail"])
            except ValueError:
                pass
            raise ReadApiError(response.status_code, detail)
        return response

    def _request(
        self, token: str, path: str, params: dict[str, Any] | None = None
    ) -> httpx.Response:
        try:
            response = self._client.get(
                path,
                params=params,
                headers={"Authorization": f"Bearer {token}"},
            )
        except httpx.HTTPError as exc:
            raise ReadApiError(502, "read API is unreachable") from exc
        return self._check_response(response)

    def _post(
        self,
        token: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        payload: dict[str, Any] | None = None,
    ) -> httpx.Response:
        try:
            response = self._client.post(
                path,
                params=params,
                json=payload,
                headers={"Authorization": f"Bearer {token}"},
            )
        except httpx.HTTPError as exc:
            raise ReadApiError(502, "read API is unreachable") from exc
        return self._check_response(response)

    def _get(
        self, token: str, path: str, params: dict[str, Any] | None = None
    ) -> Any:
        response = self._request(token, path, params)
        try:
            return response.json()
        except ValueError as exc:
            raise ReadApiError(502, "read API returned invalid JSON") from exc

    def whoami(self, token: str) -> str:
        payload = self._get(token, "/whoami")
        label = payload.get("label") if isinstance(payload, dict) else None
        if not isinstance(label, str) or not label:
            raise ReadApiError(502, "read API did not return a token label")
        return label

    def loggers(self, token: str) -> list[dict[str, Any]]:
        payload = self._get(token, "/loggers")
        data = payload.get("data") if isinstance(payload, dict) else None
        return data if isinstance(data, list) else []

    def locations(self, token: str) -> list[dict[str, Any]]:
        payload = self._get(token, "/locations")
        data = payload.get("data") if isinstance(payload, dict) else None
        return data if isinstance(data, list) else []

    def series_at_location(
        self, token: str, location_id: int, *, limit: int = 1000
    ) -> list[dict[str, Any]]:
        payload = self._get(
            token, f"/locations/{location_id}/series", params={"limit": limit}
        )
        data = payload.get("data") if isinstance(payload, dict) else None
        return data if isinstance(data, list) else []

    def series(
        self,
        token: str,
        *,
        serial: str | None = None,
        limit: int = 1000,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"limit": limit}
        if serial is not None:
            params["serial"] = serial
        payload = self._get(token, "/series", params=params)
        data = payload.get("data") if isinstance(payload, dict) else None
        return data if isinstance(data, list) else []

    def series_detail(self, token: str, series_id: int) -> dict[str, Any]:
        payload = self._get(token, f"/series/{series_id}")
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            raise ReadApiError(404, "series not found")
        return data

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
        """Return a page of reading rows from the read API."""

        params: dict[str, Any] = {"tz": tz, "limit": limit, "offset": offset}
        for key, value in (
            ("start", start),
            ("end", end),
            ("serial", serial),
            ("channel", channel),
            ("data_kind", data_kind),
        ):
            if value is not None:
                params[key] = value
        payload = self._get(token, "/readings", params=params)
        if not isinstance(payload, dict):
            raise ReadApiError(502, "read API returned an invalid readings response")
        data = payload.get("data")
        if not isinstance(data, list):
            payload = {**payload, "data": []}
        return payload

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
        params: dict[str, Any] = {
            "start": start,
            "end": end,
            "points": points,
            "tz": tz,
        }
        if location_id is not None:
            params["location_id"] = location_id
        payload = self._get(
            token,
            f"/series/{series_id}/points",
            params=params,
        )
        data = payload.get("data") if isinstance(payload, dict) else None
        return data if isinstance(data, list) else []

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
        """Bucket readings across series, split by one categorical column."""

        params: dict[str, Any] = {
            "start": start,
            "end": end,
            "points": points,
            "tz": tz,
            "y": y,
            "aggregation": aggregation,
        }
        if group_by is not None:
            params["group_by"] = group_by
        payload = self._get(token, "/points", params=params)
        data = payload.get("data") if isinstance(payload, dict) else None
        return data if isinstance(data, list) else []

    def chart_templates(self, token: str) -> dict[str, Any]:
        """Fetch geofig's data-free template catalog from the read API."""

        payload = self._get(token, "/charts/templates")
        if not isinstance(payload, dict):
            raise ReadApiError(502, "read API returned an invalid template catalog")
        return payload

    @staticmethod
    def _png_bytes(response: httpx.Response) -> bytes | None:
        if response.status_code == 204:
            return None
        content_type = response.headers.get("content-type", "")
        if not content_type.lower().startswith("image/png"):
            raise ReadApiError(502, "read API returned a non-PNG chart")
        if not response.content.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ReadApiError(502, "read API returned an invalid PNG")
        return response.content

    def chart_png(
        self, token: str, *, params: dict[str, Any]
    ) -> bytes | None:
        """Fetch the legacy server-rendered chart, or ``None`` for no data."""

        response = self._request(token, "/charts/timeseries.png", params=params)
        return self._png_bytes(response)

    def render_chart_png(
        self,
        token: str,
        *,
        params: dict[str, Any],
        payload: dict[str, Any],
    ) -> bytes | None:
        """Fetch a template-driven chart, or ``None`` for an empty range."""

        response = self._post(
            token,
            "/charts/render.png",
            params=params,
            payload=payload,
        )
        return self._png_bytes(response)

    def render_chart_bokeh(
        self,
        token: str,
        *,
        params: dict[str, Any],
        payload: dict[str, Any],
    ) -> dict[str, Any] | None:
        """Fetch an interactive template chart, or ``None`` for an empty range."""

        response = self._post(
            token,
            "/charts/render.bokeh",
            params=params,
            payload=payload,
        )
        if response.status_code == 204:
            return None
        try:
            item = response.json()
        except ValueError as exc:
            raise ReadApiError(
                502, "read API returned an invalid Bokeh document"
            ) from exc
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("doc"), dict)
            or not isinstance(item.get("root_id"), str)
        ):
            raise ReadApiError(502, "read API returned an invalid Bokeh document")
        return item

    def render_legend_png(
        self,
        token: str,
        *,
        params: dict[str, Any],
        payload: dict[str, Any],
    ) -> bytes | None:
        """Fetch a linked figure's legend image, or ``None`` when it is empty."""

        response = self._post(
            token,
            "/charts/legend.png",
            params=params,
            payload=payload,
        )
        return self._png_bytes(response)

    def legend_entries(
        self,
        token: str,
        *,
        params: dict[str, Any],
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        """Fetch a linked figure's legend groups and supported channels."""

        response = self._post(
            token,
            "/charts/legend",
            params=params,
            payload=payload,
        )
        try:
            data = response.json()
        except ValueError as exc:
            raise ReadApiError(502, "read API returned invalid JSON") from exc
        if not isinstance(data, dict):
            raise ReadApiError(502, "read API returned an invalid legend")
        return data

    def result_points(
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
    ) -> list[dict[str, Any]]:
        """Bucket curated observation results, split by one category."""

        params: dict[str, Any] = {
            "start": start,
            "end": end,
            "points": points,
            "tz": tz,
            "y": y,
            "aggregation": aggregation,
            "include_nondetects": include_nondetects,
        }
        if group_by is not None:
            params["group_by"] = group_by
        for key, value in (
            ("location_id", location_id),
            ("location", location),
            ("parameter", parameter),
            ("source_type", source_type),
            ("serial", serial),
            ("channel", channel),
            ("fraction_type", fraction_type),
            ("detection_flag", detection_flag),
            ("method", method),
            ("quality_flag", quality_flag),
        ):
            if value is not None:
                params[key] = value
        payload = self._get(token, "/results/points", params=params)
        data = payload.get("data") if isinstance(payload, dict) else None
        return data if isinstance(data, list) else []
