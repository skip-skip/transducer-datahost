"""Shared categorization and redaction for read/admin API errors.

Client errors carry a stable category and a safe, single-line user message so
workspace components can show actionable feedback without leaking upstream
payloads, bearer tokens, or credential values.
"""

from __future__ import annotations

import re
from typing import Any

CATEGORY_HINTS: dict[str, str] = {
    "unauthorized": "check the service token and permissions",
    "not_found": "the requested resource no longer exists",
    "validation": "check the request and retry",
    "unreachable": "check API availability and retry",
    "invalid_payload": "check the API logs for a malformed response",
    "upstream_error": "check the API logs and retry",
}

CATEGORY_LABELS: dict[str, str] = {
    "unauthorized": "authentication failed or access was denied",
    "not_found": "resource not found",
    "validation": "request rejected as invalid",
    "unreachable": "service unreachable or timed out",
    "invalid_payload": "returned an invalid payload",
    "upstream_error": "returned an error",
}

_SECRET_KEYWORD = (
    r"password|passwd|token|secret|credential|authorization|api[_-]?key|bearer"
)
_SECRET_DETAIL = re.compile(
    rf"(?i)("
    rf"bearer\s+\S+"
    rf"|https?://[^\s/@]+:[^\s/@]+@"
    rf"|['\"]?{_SECRET_KEYWORD}['\"]?\s*[:=]\s*['\"]?[^\s,'\"}}]+"
    rf")"
)
_OPAQUE_DETAIL = re.compile(r"([A-Za-z0-9_\-]{24,}|[A-Fa-f0-9]{16,})")


def category_for_status(status_code: int) -> str:
    """Map an HTTP status to a stable error category."""

    try:
        code = int(status_code)
    except (TypeError, ValueError):
        return "upstream_error"
    if code in (401, 403):
        return "unauthorized"
    if code == 404:
        return "not_found"
    if code in (400, 405, 409, 422):
        return "validation"
    if code in (408, 429, 500, 502, 503, 504):
        return "unreachable"
    return "upstream_error"


def sanitize_detail(detail: Any, *, strict: bool = True) -> str:
    """Return a safe single-line detail, or an empty string when unsafe."""

    text = str(detail or "").strip()
    if not text:
        return ""
    if len(text) > 200 or any(c in text for c in ("\r", "\n")):
        return ""
    if _SECRET_DETAIL.search(text):
        return ""
    if strict and _OPAQUE_DETAIL.search(text):
        return ""
    return text


def format_api_error(
    service: str,
    status_code: int,
    detail: str = "",
    *,
    category: str | None = None,
    safe_detail: bool = False,
) -> str:
    """Build a redacted, actionable user message for an API error."""

    cat = category or category_for_status(status_code)
    label = CATEGORY_LABELS.get(cat, CATEGORY_LABELS["upstream_error"])
    hint = CATEGORY_HINTS.get(cat, CATEGORY_HINTS["upstream_error"])
    safe = sanitize_detail(detail) if safe_detail else ""
    message = f"{service} {label} (HTTP {status_code}); {hint}."
    if safe:
        message = f"{message} Details: {safe}"
    return message


def safe_error_text(exc: BaseException, *, service: str = "API") -> str:
    """Return a safe user-facing message for any client/workspace exception."""

    user_message = getattr(exc, "user_message", None)
    if isinstance(user_message, str) and user_message:
        return user_message
    if hasattr(exc, "category") and hasattr(exc, "status_code"):
        return format_api_error(
            service,
            getattr(exc, "status_code"),
            str(getattr(exc, "detail", "") or ""),
            category=str(getattr(exc, "category")),
            safe_detail=bool(getattr(exc, "safe_detail", False)),
        )
    detail = sanitize_detail(exc)
    if detail and not any(
        marker in detail.lower()
        for marker in ("traceback", "exception", "httpx", "sqlite", "file ", "c:\\", "/home/")
    ):
        return f"{service} request failed; {detail}."
    return f"{service} request failed; details were redacted. Retry or check the API logs."
