from __future__ import annotations

import hashlib
import time
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..errors import ConfigError, DatasourceError
from ..models import SecretRef, SourceConfig
from ..runtime import RawBatch
from ..secrets import SecretResolver

try:
    import httpx
except Exception:  # pragma: no cover
    httpx = None  # type: ignore[assignment]

SOAP12_NS = "http://www.w3.org/2003/05/soap-envelope"
SOAP11_NS = "http://schemas.xmlsoap.org/soap/envelope/"
DEFAULT_RDI_NS = "https://romcomm.net/romrdi/"
NO_AUTH_OPS = {"CheckServiceStatus", "GetServerTime", "GetServerTimeZoneOffset"}
SIDE_EFFECT_FREE_OPS = {
    "CheckServiceStatus",
    "GetServerTime",
    "GetServerTimeZoneOffset",
    "GetLastErrorMessage",
}
AUTH_REQUIRED_OPS = {
    "GetLastRecord",
    "GetUnitData",
    "GetQueuedData",
    "QueueCount",
    "GetLastErrorMessage",
}


class SoapConnectorError(DatasourceError):
    def __init__(self, message: str, *, status_code: int | None = None, retryable: bool = False):
        super().__init__(message)
        self.status_code = status_code
        self.retryable = retryable


class SoapWsdlConnector:
    type = "soap_wsdl"

    def __init__(self, resolver: SecretResolver | None = None, transport: Any | None = None):
        self.resolver = resolver or SecretResolver()
        self.transport = transport

    def _resolve_ref(self, ref: SecretRef | None, *, field: str) -> str:
        if ref is None:
            raise ConfigError(f"missing secret reference for {field}", field=field)
        return self.resolver.resolve(ref)

    def _service_url(self, source: SourceConfig) -> str:
        base = source.endpoint.connector.base_url
        if not base:
            raise ConfigError(
                "endpoint.connector.base_url is required",
                field="endpoint.connector.base_url",
            )
        return base

    def _namespace(self, source: SourceConfig) -> str:
        return str(source.endpoint.connector.options.get("namespace") or DEFAULT_RDI_NS)

    def _soap_ns(self, source: SourceConfig) -> str:
        version = str(source.endpoint.connector.options.get("soap_version") or "1.1")
        return SOAP12_NS if version in {"1.2", "12"} else SOAP11_NS

    def build_args(
        self,
        source: SourceConfig,
        *,
        runtime: dict[str, Any] | None = None,
        extra_args: dict[str, Any] | None = None,
        operation: str | None = None,
    ) -> dict[str, Any]:
        runtime = runtime or {}
        now = runtime.get("now") or datetime.now(UTC).replace(microsecond=0).isoformat()
        cursor = dict(runtime.get("cursor") or {})
        window = dict(runtime.get("window") or {})
        if "start" in window:
            cursor.setdefault("start", window["start"])
        if "end" in window:
            cursor.setdefault("end", window["end"])

        args: dict[str, Any] = {}
        for k, v in (source.endpoint.request.args or {}).items():
            args[k] = self._render_value(v, now=now, cursor=cursor, window=window)
        if extra_args:
            for k, v in extra_args.items():
                args[k] = v

        # auth args (RDIws uses UserID/Password operation args)
        auth = source.endpoint.auth
        op = operation or source.endpoint.request.operation
        needs_auth = op in AUTH_REQUIRED_OPS if op else True
        if auth.type == "soap_args" and needs_auth:
            for arg_name, ref in (auth.args or {}).items():
                args[arg_name] = self._resolve_ref(ref, field=f"endpoint.auth.args.{arg_name}")
            if auth.credential and auth.credential.refs:
                for arg_name, ref in auth.credential.refs.items():
                    args.setdefault(
                        arg_name,
                        self._resolve_ref(
                            ref, field=f"endpoint.auth.credential_ref.refs.{arg_name}"
                        ),
                    )
        elif auth.type == "soap_args" and not needs_auth:
            pass
        elif auth.type == "none":
            pass
        else:
            raise ConfigError(
                f"unsupported auth type for soap_wsdl: {auth.type}",
                field="endpoint.auth.type",
            )

        return {k: v for k, v in args.items() if v is not None}

    def _render_value(
        self, value: Any, *, now: str, cursor: dict[str, Any], window: dict[str, Any]
    ) -> Any:
        if isinstance(value, str):
            rendered = value
            rendered = rendered.replace("{runtime.now}", str(now))
            rendered = rendered.replace("{window.start}", str(window.get("start", "")))
            rendered = rendered.replace("{window.end}", str(window.get("end", "")))
            for ck, cv in cursor.items():
                rendered = rendered.replace(f"{{cursor.{ck}}}", str(cv))
            if rendered.startswith("{cursor.") and rendered.endswith("}"):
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
        return value

    def _build_envelope(
        self, operation: str, args: dict[str, Any], *, ns: str, soap_ns: str
    ) -> bytes:
        env = ET.Element(ET.QName(soap_ns, "Envelope"))
        body = ET.SubElement(env, ET.QName(soap_ns, "Body"))
        op = ET.SubElement(body, ET.QName(ns, operation))
        for key, value in args.items():
            if value is None:
                continue
            el = ET.SubElement(op, ET.QName(ns, str(key)))
            el.text = str(value)
        return ET.tostring(env, encoding="utf-8", xml_declaration=True)

    def _headers(self, *, ns: str, soap_ns: str, operation: str) -> dict[str, str]:
        if soap_ns == SOAP12_NS:
            return {
                "Content-Type": f'application/soap+xml; charset=utf-8; action="{ns}{operation}"'
            }
        return {
            "Content-Type": "text/xml; charset=utf-8",
            "SOAPAction": f'"{ns}{operation}"',
        }

    def _parse_fault(self, xml_text: str) -> str | None:
        try:
            root = ET.fromstring(xml_text)
        except Exception:
            return None
        for el in root.iter():
            if el.tag.rsplit("}", 1)[-1] in {"faultstring", "Reason", "Text"}:
                txt = "".join(el.itertext()).strip()
                if txt:
                    return txt
        return None

    def _request(
        self,
        source: SourceConfig,
        *,
        operation: str,
        args: dict[str, Any],
        runtime: dict[str, Any] | None = None,
    ):
        if httpx is None:
            raise ConfigError(
                "httpx is required for soap_wsdl connector runtime",
                field="endpoint.connector.engine",
            )
        url = self._service_url(source)
        ns = self._namespace(source)
        soap_ns = self._soap_ns(source)
        payload = self._build_envelope(operation, args, ns=ns, soap_ns=soap_ns)
        headers = self._headers(ns=ns, soap_ns=soap_ns, operation=operation)
        timeout = source.endpoint.connector.timeout_s
        retry = source.endpoint.connector.retry
        last_exc: Exception | None = None

        with httpx.Client(
            timeout=timeout, follow_redirects=True, transport=self.transport
        ) as client:
            for attempt in range(max(1, retry.max_attempts)):
                try:
                    resp = client.post(url, content=payload, headers=headers)
                except httpx.TimeoutException:
                    last_exc = SoapConnectorError(
                        "SOAP request timed out after "
                        f"{retry.max_attempts} attempt(s) for {operation}",
                        retryable=True,
                    )
                except httpx.HTTPError as exc:
                    last_exc = SoapConnectorError(
                        "SOAP request failed "
                        f"({exc.__class__.__name__}) for {operation}; check endpoint/network",
                        retryable=True,
                    )
                else:
                    if resp.status_code in retry.retry_on and attempt < retry.max_attempts - 1:
                        time.sleep(max(0.0, float(retry.backoff_s)) * (2**attempt))
                        continue
                    return resp
                if attempt >= retry.max_attempts - 1:
                    break
                time.sleep(max(0.0, float(retry.backoff_s)) * (2**attempt))
        if last_exc:
            raise last_exc
        raise SoapConnectorError(f"SOAP request failed for {operation}", retryable=True)

    def _guard_operation(self, source: SourceConfig, operation: str) -> None:
        if operation == "GetQueuedData":
            allow = bool(source.endpoint.connector.options.get("allow_queue_drain"))
            if not allow:
                raise ConfigError(
                    "GetQueuedData is side-effectful (marks records delivered) and is disabled by "
                    "default; set endpoint.connector.options.allow_queue_drain=true only with "
                    "explicit operator approval",
                    field="endpoint.request.operation",
                )

    def _enforce_window_guard(self, operation: str, args: dict[str, Any]) -> list[str]:
        warnings: list[str] = []
        if operation == "GetQueuedData":
            limit = args.get("RecordLimit")
            if limit is not None:
                try:
                    n = int(limit)
                except Exception as exc:
                    raise ConfigError(
                        f"GetQueuedData RecordLimit must be an integer: {limit!r}",
                        field="endpoint.request.args.RecordLimit",
                    ) from exc
                if n < 1 or n > 999:
                    raise ConfigError(
                        "GetQueuedData RecordLimit must be between 1 and 999 for consuming fetches",
                        field="endpoint.request.args.RecordLimit",
                    )
            return warnings
        if operation != "GetUnitData":
            return warnings
        start = args.get("StartDate")
        end = args.get("EndDate")
        if not start or not end:
            return warnings
        try:
            s = datetime.fromisoformat(str(start).replace("Z", "+00:00"))
            e = datetime.fromisoformat(str(end).replace("Z", "+00:00"))
        except Exception:
            warnings.append("GetUnitData window could not be parsed for 30-day guard check")
            return warnings
        days = abs((e - s).days)
        if days > 30 or (days == 30 and (e - s).total_seconds() > 30 * 86400):
            raise ConfigError(
                f"GetUnitData window exceeds 30 days ({days} days); split into <=30 day windows",
                field="endpoint.request.args",
            )
        return warnings

    def _redact_fault(self, fault: str) -> str:
        # Never include credentials; keep message actionable but generic where needed.
        lower = fault.lower()
        if any(token in lower for token in ["sql", "injection", "select ", "drop ", "insert "]):
            return (
                "service rejected request (possible invalid input/lockout); "
                "check request parameters"
            )
        if any(token in lower for token in ["password", "userid", "login", "credential", "locked"]):
            return "authentication failed or account locked; verify credentials and retry policy"
        # scrub anything that looks like a password assignment
        return fault[:300]

    def fetch(
        self,
        source: SourceConfig,
        *,
        runtime: dict[str, Any] | None = None,
        operation: str | None = None,
        extra_args: dict[str, Any] | None = None,
    ) -> RawBatch:
        op = operation or source.endpoint.request.operation
        if not op:
            raise ConfigError(
                "endpoint.request.operation is required for soap_wsdl",
                field="endpoint.request.operation",
            )
        self._guard_operation(source, op)
        args = self.build_args(source, runtime=runtime, extra_args=extra_args, operation=op)
        guard_warnings = self._enforce_window_guard(op, args)
        resp = self._request(source, operation=op, args=args, runtime=runtime)
        body = resp.content or b""
        fault = self._parse_fault(resp.text or "")

        meta = {
            "fetched_at": datetime.now(UTC).isoformat(),
            "operation": op,
            "sha256": hashlib.sha256(body).hexdigest(),
            "byte_size": len(body),
            "window": (runtime or {}).get("window", {}),
            "guard_warnings": guard_warnings,
        }
        request_meta = {
            "url": str(resp.request.url),
            "method": resp.request.method,
            "operation": op,
            "arg_names": sorted(args.keys()),  # names only, never values
        }
        batch = RawBatch(
            source_id=source.id,
            connector_type=self.type,
            request=request_meta,
            payload_bytes=body,
            content_type=resp.headers.get("content-type"),
            status_code=resp.status_code,
            headers={k: v for k, v in resp.headers.items() if k.lower() not in {"set-cookie"}},
            cursor=(runtime or {}).get("cursor", {}) or {},
            metadata=meta,
        )

        if resp.status_code >= 400:
            msg = self._redact_fault(fault) if fault else f"HTTP {resp.status_code}"
            if resp.status_code in {401, 403}:
                raise SoapConnectorError(
                    f"SOAP auth failed ({msg}); check credential refs/permissions",
                    status_code=resp.status_code,
                )
            if resp.status_code == 429 or 500 <= resp.status_code <= 599:
                raise SoapConnectorError(
                    f"SOAP transient/server error ({msg}) for {op}",
                    status_code=resp.status_code,
                    retryable=True,
                )
            raise SoapConnectorError(
                f"SOAP request failed ({msg}) for {op}", status_code=resp.status_code
            )

        if fault:
            safe_fault = self._redact_fault(fault)
            lower = fault.lower()
            if "exceeded the maximum number of days" in lower:
                raise ConfigError(
                    "GetUnitData window exceeds 30-day service limit; split into <=30 day windows",
                    field="endpoint.request.args",
                )
            if any(
                t in lower
                for t in ["password", "userid", "login", "credential", "locked", "attempt"]
            ):
                raise SoapConnectorError(
                    f"SOAP operation {op} rejected: {safe_fault}",
                    status_code=resp.status_code,
                    retryable=False,
                )
            if any(t in lower for t in ["sql", "injection"]):
                raise SoapConnectorError(
                    f"SOAP operation {op} rejected: {safe_fault}",
                    status_code=resp.status_code,
                    retryable=False,
                )
            raise SoapConnectorError(
                f"SOAP operation {op} returned fault: {safe_fault}",
                status_code=resp.status_code,
            )

        text = (resp.text or "").lower()
        if "exceeded the maximum number of days" in text:
            raise ConfigError(
                "GetUnitData window exceeds 30-day service limit; split into <=30 day windows",
                field="endpoint.request.args",
            )
        return batch

    def test_connection(
        self, source: SourceConfig, *, runtime: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        # Side-effect free operations only; no queue-drain calls.
        # These operations do not require credentials.
        checks = []
        for op in ("CheckServiceStatus", "GetServerTime"):
            try:
                # do not include configured operation args/auth args for side-effect-free checks
                resp = self._request(source, operation=op, args={}, runtime=runtime)
                fault = self._parse_fault(resp.text or "")
                if resp.status_code >= 400 or fault:
                    msg = self._redact_fault(fault) if fault else f"HTTP {resp.status_code}"
                    raise SoapConnectorError(
                        f"SOAP request failed ({msg}) for {op}", status_code=resp.status_code
                    )
                checks.append({"operation": op, "ok": True, "status_code": resp.status_code})
            except Exception as exc:
                checks.append({"operation": op, "ok": False, "error": str(exc)})
                break
        ok = bool(checks) and all(c.get("ok") for c in checks)
        return {
            "ok": ok,
            "source_id": source.id,
            "checks": checks,
            "side_effect_free": True,
        }

    def preview_fetch(
        self,
        source: SourceConfig,
        *,
        runtime: dict[str, Any] | None = None,
        max_bytes: int = 2048,
    ) -> dict[str, Any]:
        batch = self.fetch(source, runtime=runtime)
        return {
            "ok": True,
            "source_id": source.id,
            "operation": batch.metadata.get("operation"),
            "status_code": batch.status_code,
            "byte_size": batch.metadata.get("byte_size"),
            "preview_text": batch.payload_bytes[:max_bytes].decode("utf-8", errors="replace"),
        }


def save_raw_artifact(batch: RawBatch, artifacts_dir: str | Path) -> Path:
    root = Path(artifacts_dir) / batch.source_id
    root.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    digest = batch.metadata.get("sha256") or hashlib.sha256(batch.payload_bytes).hexdigest()
    op = batch.metadata.get("operation") or "soap"
    path = root / f"{ts}_{op}_{digest[:12]}.xml"
    path.write_bytes(batch.payload_bytes)
    return path
