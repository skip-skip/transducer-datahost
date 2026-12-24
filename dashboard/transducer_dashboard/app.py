"""FastAPI service hosting the Panel dashboard over the read-only transducer API.

The service authenticates dashboard users with local email/password accounts.
After login it uses a server-side service token to call the read-only API.
Dashboard UI state is stored as JSON on a Docker volume.
"""

from __future__ import annotations

import html
import logging
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from panel.io.fastapi import add_applications

logger = logging.getLogger(__name__)

from .admin_client import AdminClient
from .auth import (
    COOKIE_NAME,
    CSRF_COOKIE_NAME,
    CSRF_FORM_FIELD,
    LOGIN_ROUTE,
    LOGOUT_ROUTE,
    DashboardAuthStore,
    LoginRateLimiter,
    Session,
    SessionCodec,
    bootstrap_owner_if_needed,
    csrf_tokens_match,
    new_csrf_token,
)
from .notifications import ChangeBroker
from .panel_app import create_panel_app
from .read_client import ReadClient
from .settings import DashboardSettings, SettingsError
from .state import StateStore

_CSP_TEMPLATE = (
    "default-src 'self'; "
    "script-src {script_src}; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; "
    "font-src 'self' data:; "
    "connect-src 'self' ws: wss:; "
    "worker-src 'self' blob:; "
    "frame-ancestors 'none'; "
    "base-uri 'self'; "
    "form-action 'self'; "
    "object-src 'none'"
)
CSP_STRICT = _CSP_TEMPLATE.format(script_src="'self' 'unsafe-inline'")
CSP_PANEL = _CSP_TEMPLATE.format(script_src="'self' 'unsafe-inline' 'unsafe-eval' blob:")


def _csp_for(request: Request) -> str:
    path = request.scope.get("path", "/")
    root_path = request.scope.get("root_path", "")
    if root_path and path.startswith(root_path):
        path = path[len(root_path) :] or "/"
    if path == "/" or path.startswith("/static/"):
        return CSP_PANEL
    return CSP_STRICT


def _login_page(error: str | None, *, csrf_token: str) -> str:
    alert = ""
    if error:
        alert = f'<p class="error" role="alert">{html.escape(error)}</p>'
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Sign in - Transducer dashboard</title>
  <style>
    body {{ margin: 0; font-family: system-ui, sans-serif; background: #f5f6f8; color: #1d2433; }}
    main {{ max-width: 26rem; margin: 12vh auto; padding: 2rem; background: #fff;
            border: 1px solid #d8dde6; border-radius: 0.5rem; }}
    h1 {{ margin-top: 0; font-size: 1.4rem; }}
    label {{ display: block; margin: 0.8rem 0 0.4rem; font-weight: 600; }}
    input {{ box-sizing: border-box; width: 100%; padding: 0.6rem; font: inherit;
             border: 1px solid #9aa4b5; border-radius: 0.3rem; }}
    button {{ margin-top: 1rem; padding: 0.6rem 1.2rem; font: inherit; cursor: pointer; }}
    .error {{ color: #a11616; }}
  </style>
</head>
<body>
  <main>
    <h1>Transducer dashboard</h1>
    <p>Sign in with your dashboard account.</p>
    {alert}
    <form method="post" action="{LOGIN_ROUTE.lstrip('/')}">
      <input type="hidden" name="{CSRF_FORM_FIELD}" value="{html.escape(csrf_token)}">
      <label for="email">Email</label>
      <input id="email" name="email" type="email" autocomplete="username" required autofocus>
      <label for="password">Password</label>
      <input id="password" name="password" type="password" autocomplete="current-password" required>
      <button type="submit">Sign in</button>
    </form>
  </main>
</body>
</html>"""


def _dashboard_url(request: Request) -> str:
    root_path = (request.scope.get("root_path") or "").rstrip("/")
    return f"{root_path}/"


def _startup_config_warnings(settings: DashboardSettings) -> list[str]:
    warnings: list[str] = []
    if not settings.cookie_secure:
        warnings.append(
            "DASHBOARD_COOKIE_SECURE is false; use HTTPS and DASHBOARD_COOKIE_SECURE=true outside local development"
        )
    if bool(settings.owner_email) != bool(settings.owner_password):
        warnings.append(
            "DASHBOARD_OWNER_EMAIL and DASHBOARD_OWNER_PASSWORD should both be set for owner bootstrap"
        )
    return warnings


def create_app(
    settings: DashboardSettings | None = None,
    read_client: ReadClient | None = None,
    auth_store: DashboardAuthStore | None = None,
    admin_client: AdminClient | None = None,
) -> FastAPI:
    settings = settings or DashboardSettings.from_env()
    for message in _startup_config_warnings(settings):
        logger.warning("Dashboard config warning: %s", message)
    client = read_client or ReadClient(settings.read_api_url, timeout=settings.request_timeout)
    store = StateStore(settings.state_dir)
    store.ensure()

    auth = auth_store or DashboardAuthStore(settings.db_dsn())
    bootstrap_owner_if_needed(auth, email=settings.owner_email, password=settings.owner_password)
    if admin_client is None and settings.admin_api_url and settings.admin_api_token:
        admin_client = AdminClient(
            settings.admin_api_url,
            settings.admin_api_token,
            timeout=settings.request_timeout,
        )

    codec = SessionCodec(settings.secret_key, settings.session_max_age)
    limiter = LoginRateLimiter(
        max_attempts=settings.login_rate_limit_max_attempts,
        window_seconds=settings.login_rate_limit_window_seconds,
    )
    change_broker = ChangeBroker()

    def _close_http_clients() -> None:
        """Release long-lived HTTP connection pools on ASGI shutdown."""

        for candidate in (client, admin_client):
            close = getattr(candidate, "close", None)
            if not callable(close):
                continue
            try:
                close()
            except Exception:
                pass

    @asynccontextmanager
    async def _lifespan(_app: FastAPI):
        try:
            yield
        finally:
            _close_http_clients()

    app = FastAPI(
        title="Transducer dashboard",
        version="2.0.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=_lifespan,
    )

    add_applications(
        {
            "/": create_panel_app(
                settings,
                codec,
                store,
                client,
                change_broker,
                auth,
                admin_client=admin_client,
            )
        },
        app=app,
        title="Transducer dashboard",
        location=False,
    )

    def cookie_path(request: Request) -> str:
        return request.scope.get("root_path") or "/"

    def read_session(request: Request) -> Session | None:
        # Shared validation: decode cookie + enforce active role/session_version in DB.
        return codec.validated_session_from_cookies(request.cookies, auth)

    def ensure_csrf_cookie(request: Request, response: Response, token: str | None = None) -> str:
        token = token or request.cookies.get(CSRF_COOKIE_NAME) or new_csrf_token()
        response.set_cookie(
            CSRF_COOKIE_NAME,
            token,
            max_age=settings.session_max_age,
            httponly=False,
            secure=settings.cookie_secure,
            samesite="lax",
            path=cookie_path(request),
        )
        return token

    @app.middleware("http")
    async def security_headers(request: Request, call_next: Any) -> Response:
        response = await call_next(request)
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        response.headers.setdefault("Content-Security-Policy", _csp_for(request))
        return response

    @app.get(LOGIN_ROUTE, name="login_page", response_class=HTMLResponse)
    def login_page(request: Request) -> Response:
        if read_session(request) is not None:
            return RedirectResponse(_dashboard_url(request), status_code=303)
        csrf = request.cookies.get(CSRF_COOKIE_NAME) or new_csrf_token()
        resp = HTMLResponse(_login_page(None, csrf_token=csrf))
        ensure_csrf_cookie(request, resp, csrf)
        if request.cookies.get(COOKIE_NAME):
            # Clear a revoked/expired session cookie on the sign-in page so
            # browsers stop sending it on subsequent requests.
            resp.delete_cookie(COOKIE_NAME, path=cookie_path(request))
        return resp

    @app.post(LOGIN_ROUTE, name="login")
    def login(
        request: Request,
        email: str = Form(""),
        password: str = Form(""),
        csrf_token: str = Form("", alias=CSRF_FORM_FIELD),
    ) -> Response:
        cookie_csrf = request.cookies.get(CSRF_COOKIE_NAME)
        if not csrf_tokens_match(cookie_csrf, csrf_token):
            csrf = cookie_csrf or new_csrf_token()
            resp = HTMLResponse(
                _login_page("Invalid sign-in request. Please try again.", csrf_token=csrf),
                status_code=400,
            )
            ensure_csrf_cookie(request, resp, csrf)
            return resp

        email_norm = (email or "").strip().lower()
        ip = request.client.host if request.client else "unknown"
        key = f"{ip}|{email_norm}"
        if not limiter.check(key) or not limiter.check(ip):
            csrf = cookie_csrf or new_csrf_token()
            resp = HTMLResponse(
                _login_page(
                    "Too many sign-in attempts. Please wait and try again.", csrf_token=csrf
                ),
                status_code=429,
            )
            ensure_csrf_cookie(request, resp, csrf)
            return resp

        user = auth.authenticate(email_norm, password)
        if user is None:
            limiter.record_failure(key)
            limiter.record_failure(ip)
            csrf = cookie_csrf or new_csrf_token()
            resp = HTMLResponse(
                _login_page("Invalid email or password.", csrf_token=csrf), status_code=401
            )
            ensure_csrf_cookie(request, resp, csrf)
            return resp

        limiter.clear(key)
        response = RedirectResponse(_dashboard_url(request), status_code=303)
        response.set_cookie(
            COOKIE_NAME,
            codec.dump(
                user_id=int(user["user_id"]),
                email=str(user["email"]),
                role=str(user["role"]),
                session_version=int(user["session_version"]),
            ),
            max_age=settings.session_max_age,
            httponly=True,
            secure=settings.cookie_secure,
            samesite="lax",
            path=cookie_path(request),
        )
        # rotate csrf token on login
        response.set_cookie(
            CSRF_COOKIE_NAME,
            new_csrf_token(),
            max_age=settings.session_max_age,
            httponly=False,
            secure=settings.cookie_secure,
            samesite="lax",
            path=cookie_path(request),
        )
        return response

    @app.post(LOGOUT_ROUTE, name="logout")
    def logout(request: Request, csrf_token: str = Form("", alias=CSRF_FORM_FIELD)) -> Response:
        cookie_csrf = request.cookies.get(CSRF_COOKIE_NAME)
        if not csrf_tokens_match(cookie_csrf, csrf_token):
            # Reject mutation when CSRF is invalid: do not clear an authenticated session.
            # This is not a validated logout action.
            response = RedirectResponse(request.url_for("login_page"), status_code=303)
            return response

        response = RedirectResponse(request.url_for("login_page"), status_code=303)
        response.delete_cookie(COOKIE_NAME, path=cookie_path(request))
        response.delete_cookie(CSRF_COOKIE_NAME, path=cookie_path(request))
        return response

    @app.get("/health", name="health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    app.state.settings = settings
    app.state.read_client = client
    app.state.store = store
    app.state.session_codec = codec
    app.state.auth_store = auth
    app.state.change_broker = change_broker
    return app


def main() -> int:
    import uvicorn

    try:
        DashboardSettings.from_env()
    except SettingsError as exc:
        raise SystemExit(str(exc)) from exc

    uvicorn.run(
        "transducer_dashboard.app:create_app",
        factory=True,
        host="0.0.0.0",
        port=8080,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
