from __future__ import annotations

import base64
import hashlib
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

from ..errors import ConfigError, DatasourceError
from ..models import SecretRef, SourceConfig
from ..runtime import RawBatch
from ..secrets import SecretResolver

try:
    import httpx
except Exception:  # pragma: no cover
    httpx = None  # type: ignore[assignment]


class ConnectorRuntimeError(DatasourceError):
    """Raised for connector runtime failures (redacted)."""

    def __init__(self, message: str, *, status_code: int | None = None, retryable: bool = False):
        super().__init__(message)
        self.status_code = status_code
        self.retryable = retryable


class HttpPullConnector:
    type = "http_pull"

    def __init__(
        self,
        resolver: SecretResolver | None = None,
        transport: Any | None = None,
    ):
        self.resolver = resolver or SecretResolver()
        self.transport = transport

    def _resolve_ref(self, ref: SecretRef | None, *, field: str) -> str:
        if ref is None:
            raise ConfigError(f"missing secret reference for {field}", field=field)
        return self.resolver.resolve(ref)

    def build_headers(self, source: SourceConfig) -> dict[str, str]:
        auth = source.endpoint.auth
        headers: dict[str, str] = {}
        for k, v in source.endpoint.request.headers.items():
            headers[str(k)] = str(v)

        if auth.type == "basic":
            username = (
                self._resolve_ref(auth.username, field="endpoint.auth.username")
                if auth.username
                else None
            )
            password = (
                self._resolve_ref(auth.password, field="endpoint.auth.password")
                if auth.password
                else None
            )
            if auth.credential and auth.credential.refs:
                username = username or self._resolve_ref(
                    auth.credential.refs.get("username"),
                    field="endpoint.auth.credential_ref.refs.username",
                )
                password = password or self._resolve_ref(
                    auth.credential.refs.get("password"),
                    field="endpoint.auth.credential_ref.refs.password",
                )
            if not username or not password:
                raise ConfigError(
                    "basic auth requires username and password secret refs",
                    field="endpoint.auth",
                )
            token = base64.b64encode(f"{username}:{password}".encode()).decode("ascii")
            headers["Authorization"] = f"Basic {token}"
        elif auth.type == "bearer":
            token_ref = auth.token or (auth.credential.ref if auth.credential else None)
            headers["Authorization"] = (
                f"Bearer {self._resolve_ref(token_ref, field='endpoint.auth.token')}"
            )
        elif auth.type == "header_api_key":
            token_ref = auth.token or (auth.credential.ref if auth.credential else None)
            header_name = str(auth.params.get("header_name", "X-API-Key"))
            headers[header_name] = self._resolve_ref(token_ref, field="endpoint.auth.token")
        elif auth.type == "none":
            pass
        elif auth.type in {"query_api_key", "soap_args"}:
            # handled elsewhere
            pass
        else:
            raise ConfigError(
                f"unsupported auth type for http_pull: {auth.type}",
                field="endpoint.auth.type",
            )
        return headers

    def build_params(
        self, source: SourceConfig, *, runtime: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        now, cursor, window = self._runtime_context(runtime)
        params: dict[str, Any] = {}
        for key, value in source.endpoint.request.params.items():
            params[key] = self._render_value(value, now=now, cursor=cursor, window=window)

        auth = source.endpoint.auth
        if auth.type == "query_api_key":
            token_ref = auth.token or (auth.credential.ref if auth.credential else None)
            query_name = str(auth.params.get("query_name", "api_key"))
            params[query_name] = self._resolve_ref(token_ref, field="endpoint.auth.token")
        # drop None params so optional window bounds can be omitted
        return {k: v for k, v in params.items() if v is not None}

    def _render_value(
        self, value: Any, *, now: str, cursor: dict[str, Any], window: dict[str, Any]
    ) -> Any:
        if isinstance(value, str):
            rendered = value
            rendered = rendered.replace("{runtime.now}", str(now))
            for wk, wv in window.items():
                rendered = rendered.replace("{" + f"window.{wk}" + "}", "" if wv is None else str(wv))
            for ck, cv in cursor.items():
                rendered = rendered.replace("{" + f"cursor.{ck}" + "}", "" if cv is None else str(cv))
            # unresolved optional placeholder -> None (common for optional cursor/window bounds)
            if ((rendered.startswith("{cursor.") or rendered.startswith("{window.")) and rendered.endswith("}")):
                return None
            return rendered
        if isinstance(value, dict):
            if "cursor" in value:
                return cursor.get(str(value["cursor"]))
            if "window" in value:
                return window.get(str(value["window"]))
            if "runtime" in value and value["runtime"] == "now":
                return now
            if "const" in value:
                return value["const"]
            return {
                k: self._render_value(v, now=now, cursor=cursor, window=window)
                for k, v in value.items()
            }
        if isinstance(value, list):
            return [self._render_value(v, now=now, cursor=cursor, window=window) for v in value]
        return value

    def _runtime_context(self, runtime: dict[str, Any] | None = None) -> tuple[str, dict[str, Any], dict[str, Any]]:
        runtime = runtime or {}
        now = runtime.get("now") or datetime.now(UTC).replace(microsecond=0).isoformat()
        cursor = dict(runtime.get("cursor") or {})
        window = dict(runtime.get("window") or {})
        # common aliases
        if "start" in window and "start" not in cursor:
            cursor.setdefault("start", window["start"])
            cursor.setdefault("last_observed_at", window["start"])
        if "end" in window and "end" not in cursor:
            cursor.setdefault("end", window["end"])
        return str(now), cursor, window

    def build_body(self, source: SourceConfig, *, runtime: dict[str, Any] | None = None) -> Any:
        body = source.endpoint.request.body
        if body is None:
            return None
        if isinstance(body, dict) and not body:
            return None
        if isinstance(body, list) and not body:
            return None
        now, cursor, window = self._runtime_context(runtime)
        return self._render_value(body, now=now, cursor=cursor, window=window)

    @staticmethod
    def _redacted_body_meta(body: Any) -> dict[str, Any] | None:
        """Return non-sensitive body metadata for request capture.

        Never records body values because bodies may contain secrets or PII.
        """
        if body is None:
            return None
        if isinstance(body, dict):
            return {"present": True, "type": "object", "keys": sorted(str(k) for k in body.keys())}
        if isinstance(body, list):
            return {"present": True, "type": "array", "length": len(body)}
        return {"present": True, "type": type(body).__name__}

    def build_url(self, source: SourceConfig) -> str:
        base = source.endpoint.connector.base_url or ""
        path = source.endpoint.connector.path or ""
        if not base:
            raise ConfigError(
                "endpoint.connector.base_url is required", field="endpoint.connector.base_url"
            )
        return urljoin(base.rstrip("/") + "/", path.lstrip("/")) if path else base

    def _redacted_url(self, url: str, *, source: SourceConfig) -> str:
        # Redact query_api_key value if present.
        try:
            from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

            parts = urlsplit(url)
            qp = list(parse_qsl(parts.query, keep_blank_values=True))
            secret_names = set()
            if source.endpoint.auth.type == "query_api_key":
                secret_names.add(str(source.endpoint.auth.params.get("query_name", "api_key")))
            redacted = [(k, "***" if k in secret_names else v) for k, v in qp]
            return urlunsplit(
                (parts.scheme, parts.netloc, parts.path, urlencode(redacted), parts.fragment)
            )
        except Exception:
            return url

    def _request(self, source: SourceConfig, *, runtime: dict[str, Any] | None = None):
        if httpx is None:
            raise ConfigError(
                "httpx is required for http_pull connector runtime (install ingest dependencies)",
                field="endpoint.connector.engine",
            )
        url = self.build_url(source)
        headers = self.build_headers(source)
        params = self.build_params(source, runtime=runtime)
        body = self.build_body(source, runtime=runtime)
        method = source.endpoint.connector.method.upper()
        timeout = source.endpoint.connector.timeout_s
        retry = source.endpoint.connector.retry
        last_exc: Exception | None = None
        last_resp: httpx.Response | None = None

        request_kwargs: dict[str, Any] = {"headers": headers, "params": params}
        if body is not None:
            # JSON payloads (including GraphQL POST bodies) are the supported body shape.
            request_kwargs["json"] = body

        with httpx.Client(
            timeout=timeout, follow_redirects=True, transport=self.transport
        ) as client:
            for attempt in range(max(1, retry.max_attempts)):
                try:
                    resp = client.request(method, url, **request_kwargs)
                except httpx.TimeoutException as exc:
                    last_exc = exc
                    if attempt >= retry.max_attempts - 1:
                        raise ConnectorRuntimeError(
                            f"HTTP request timed out after {retry.max_attempts} attempt(s)",
                            retryable=True,
                        ) from None
                    time.sleep(max(0.0, float(retry.backoff_s)) * (2**attempt))
                    continue
                except httpx.HTTPError as exc:
                    last_exc = exc
                    if attempt >= retry.max_attempts - 1:
                        raise ConnectorRuntimeError(
                            "HTTP request failed "
                            f"({exc.__class__.__name__}); check endpoint URL/network",
                            retryable=True,
                        ) from None
                    time.sleep(max(0.0, float(retry.backoff_s)) * (2**attempt))
                    continue

                last_resp = resp
                if resp.status_code in retry.retry_on and attempt < retry.max_attempts - 1:
                    time.sleep(max(0.0, float(retry.backoff_s)) * (2**attempt))
                    continue
                return resp

        if last_resp is not None:
            return last_resp
        if last_exc:
            raise ConnectorRuntimeError(
                "HTTP request failed before receiving a response", retryable=True
            ) from None
        raise ConnectorRuntimeError("HTTP request failed without response", retryable=True)

    def fetch(self, source: SourceConfig, *, runtime: dict[str, Any] | None = None) -> RawBatch:
        resp = self._request(source, runtime=runtime)
        redacted_url = self._redacted_url(str(resp.request.url), source=source)
        body = self.build_body(source, runtime=runtime)
        request_meta = {
            "url": redacted_url,
            "method": resp.request.method,
            # never include auth/secret headers
            "headers": {
                k: v
                for k, v in resp.request.headers.items()
                if k.lower() not in {"authorization", "x-api-key", "cookie", "set-cookie"}
            },
            "params": {
                k: (
                    "***"
                    if source.endpoint.auth.type == "query_api_key"
                    and k == str(source.endpoint.auth.params.get("query_name", "api_key"))
                    else v
                )
                for k, v in dict(resp.request.url.params).items()
            },
            "body": self._redacted_body_meta(body),
        }
        expected_empty = source.endpoint.response.expect.get("empty_status")
        if expected_empty is not None and int(expected_empty) == resp.status_code:
            payload = b""
        else:
            payload = resp.content
        batch = RawBatch(
            source_id=source.id,
            connector_type=self.type,
            request=request_meta,
            payload_bytes=payload,
            content_type=resp.headers.get("content-type"),
            status_code=resp.status_code,
            headers={k: v for k, v in resp.headers.items() if k.lower() not in {"set-cookie"}},
            cursor=(runtime or {}).get("cursor", {}) or {},
            metadata={"fetched_at": datetime.now(UTC).isoformat(), "url": redacted_url},
        )
        batch.metadata["sha256"] = hashlib.sha256(payload).hexdigest()
        batch.metadata["byte_size"] = len(payload)
        batch.metadata["window"] = (runtime or {}).get("window", {})

        if resp.status_code >= 400:
            self._raise_http_status(resp, source)
        # success/empty
        return batch

    def _raise_http_status(self, resp: Any, source: SourceConfig) -> None:
        status = resp.status_code
        if status in {401, 403}:
            raise ConnectorRuntimeError(
                f"HTTP {status} authentication/authorization failed for source '{source.id}'; "
                "check configured credential refs and permissions",
                status_code=status,
                retryable=False,
            )
        if status == 400:
            raise ConnectorRuntimeError(
                f"HTTP 400 bad request for source '{source.id}'; "
                "check request params/window values",
                status_code=status,
                retryable=False,
            )
        if status == 404:
            raise ConnectorRuntimeError(
                f"HTTP 404 not found for source '{source.id}'; check base_url/path",
                status_code=status,
                retryable=False,
            )
        if status == 429 or 500 <= status <= 599:
            raise ConnectorRuntimeError(
                f"HTTP {status} transient/server error for source '{source.id}' after retry policy",
                status_code=status,
                retryable=True,
            )
        raise ConnectorRuntimeError(
            f"HTTP {status} unexpected response for source '{source.id}'",
            status_code=status,
            retryable=False,
        )

    def test_connection(
        self, source: SourceConfig, *, runtime: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        # side-effect free read endpoint; 200/204 both considered success.
        batch = self.fetch(source, runtime=runtime)
        ok = batch.status_code in {200, 204}
        return {
            "ok": ok,
            "source_id": source.id,
            "status_code": batch.status_code,
            "byte_size": batch.metadata.get("byte_size"),
            "sha256": batch.metadata.get("sha256"),
            "url": batch.request.get("url"),
            "empty": batch.status_code
            == int(source.endpoint.response.expect.get("empty_status", 204)),
        }

    def preview_fetch(
        self,
        source: SourceConfig,
        *,
        runtime: dict[str, Any] | None = None,
        max_bytes: int = 2048,
    ) -> dict[str, Any]:
        batch = self.fetch(source, runtime=runtime)
        preview = batch.payload_bytes[:max_bytes]
        return {
            "ok": True,
            "source_id": source.id,
            "status_code": batch.status_code,
            "byte_size": batch.metadata.get("byte_size"),
            "preview_text": preview.decode("utf-8", errors="replace"),
        }


def save_raw_artifact(batch: RawBatch, artifacts_dir: str | Path) -> Path:
    root = Path(artifacts_dir) / batch.source_id
    root.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    digest = batch.metadata.get("sha256") or hashlib.sha256(batch.payload_bytes).hexdigest()
    is_csv = "csv" in (batch.content_type or "").lower() or str(
        batch.request.get("url", "")
    ).endswith("/download")
    ext = ".csv" if is_csv else ".bin"
    path = root / f"{ts}_{digest[:12]}{ext}"
    path.write_bytes(batch.payload_bytes)
    return path
