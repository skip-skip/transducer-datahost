import panel as pn
import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from transducer_dashboard.app import CSP_PANEL, CSP_STRICT, _csp_for, create_app
from transducer_dashboard.auth import COOKIE_NAME, CSRF_COOKIE_NAME, CSRF_FORM_FIELD, SessionCodec
from transducer_dashboard.panel_app import build_view
from transducer_dashboard.read_client import ReadApiError
from transducer_dashboard.settings import DashboardSettings
from transducer_dashboard.state import StateStore


class FakeReadClient:
    def whoami(self, token: str) -> str:
        if token != "service-read-token":
            raise ReadApiError(401, "invalid or expired token")
        return "dashboard-service"


class FakeAuthStore:
    def __init__(self):
        self.users = {
            1: {
                "user_id": 1,
                "email": "owner@example.com",
                "email_normalized": "owner@example.com",
                "password_hash": "pw:ownerpass12345",
                "role": "owner",
                "is_active": True,
                "must_change_password": False,
                "session_version": 1,
            },
            2: {
                "user_id": 2,
                "email": "editor@example.com",
                "email_normalized": "editor@example.com",
                "password_hash": "pw:editorpass12345",
                "role": "editor",
                "is_active": True,
                "must_change_password": False,
                "session_version": 1,
            },
        }

    def count_users(self):
        return len(self.users)

    def create_user(self, **kw):
        uid = max(self.users) + 1
        self.users[uid] = {
            "user_id": uid,
            "session_version": 1,
            "is_active": True,
            "must_change_password": False,
            **kw,
        }
        return self.users[uid]

    def get_by_email(self, email: str):
        email = (email or "").strip().lower()
        for u in self.users.values():
            if u["email_normalized"] == email:
                return dict(u)
        return None

    def get_by_id(self, user_id: int):
        u = self.users.get(int(user_id))
        return dict(u) if u else None

    def authenticate(self, email: str, password: str):
        u = self.get_by_email(email)
        if not u or not u.get("is_active"):
            return None
        if u.get("password_hash") != f"pw:{password}":
            return None
        return {
            k: u[k]
            for k in (
                "user_id",
                "email",
                "email_normalized",
                "role",
                "is_active",
                "must_change_password",
                "session_version",
            )
        }

    def list_users(self):
        return list(self.users.values())


def make_settings(tmp_path) -> DashboardSettings:
    return DashboardSettings(
        read_api_url="http://read-api:8080",
        read_api_token="service-read-token",
        secret_key="x" * 32,
        state_dir=tmp_path,
        cookie_secure=False,
        db_password="db-pass",
        owner_email="owner@example.com",
        owner_password="ownerpass12345",
    )


def make_client(tmp_path, root_path: str = "") -> TestClient:
    app = create_app(make_settings(tmp_path), FakeReadClient(), auth_store=FakeAuthStore())
    return TestClient(app, root_path=root_path)


@pytest.fixture
def client(tmp_path):
    with make_client(tmp_path) as test_client:
        yield test_client


def _csrf(client: TestClient) -> str:
    r = client.get("/login")
    assert r.status_code == 200
    # hidden input value
    import re

    m = re.search(r'name="csrf_token" value="([^"]+)"', r.text)
    assert m, r.text
    return m.group(1)


def login(
    test_client: TestClient,
    email: str = "owner@example.com",
    password: str = "ownerpass12345",
    csrf: str | None = None,
):
    csrf = csrf or _csrf(test_client)
    return test_client.post(
        "/login",
        data={"email": email, "password": password, "csrf_token": csrf},
        follow_redirects=False,
    )


def walk(view):
    yield view
    for child in getattr(view, "objects", None) or []:
        yield from walk(child)


def html_text(view) -> str:
    return "\n".join(obj.object for obj in walk(view) if isinstance(obj, pn.pane.HTML))


def button_labels(view) -> list[str]:
    return [obj.label for obj in walk(view) if isinstance(obj, pn.widgets.Button)]


def make_store(tmp_path) -> StateStore:
    store = StateStore(tmp_path)
    store.ensure()
    return store


def build(tmp_path, cookies: dict[str, str]):
    codec = SessionCodec("x" * 32, 60)
    settings = make_settings(tmp_path)
    auth = FakeAuthStore()
    return build_view(
        cookies,
        codec,
        make_store(tmp_path),
        FakeReadClient(),
        settings,
        auth_store=auth,
    )


def test_health_is_public(client: TestClient) -> None:
    assert client.get("/health").json() == {"status": "ok"}


def test_login_page_renders(client: TestClient) -> None:
    response = client.get("/login")

    assert response.status_code == 200
    assert "Email" in response.text
    assert "Password" in response.text

def test_create_app_closes_clients_on_shutdown(tmp_path) -> None:
    read = FakeReadClient()
    admin = FakeReadClient()
    read.closed = False
    admin.closed = False
    read.close = lambda: setattr(read, "closed", True)  # type: ignore[attr-defined]
    admin.close = lambda: setattr(admin, "closed", True)  # type: ignore[attr-defined]
    auth = FakeAuthStore()

    with TestClient(create_app(make_settings(tmp_path), read, auth_store=auth, admin_client=admin)):  # type: ignore[arg-type]
        pass

    assert read.closed is True
    assert admin.closed is True


def test_login_rejects_bad_password(client: TestClient) -> None:
    response = login(client, password="wrong-password")

    assert response.status_code == 401
    assert "Invalid email or password" in response.text


def test_login_rejects_bad_csrf(client: TestClient) -> None:
    response = login(client, csrf="bad-csrf")
    assert response.status_code == 400
    assert "Invalid sign-in request" in response.text


def test_login_sets_hardened_cookie(client: TestClient) -> None:
    response = login(client)

    assert response.status_code == 303
    assert response.headers["location"] == "/"
    # first set-cookie is session cookie
    cookies = response.headers.get_list("set-cookie")
    session_cookie = next(c for c in cookies if c.startswith(f"{COOKIE_NAME}="))
    assert "HttpOnly" in session_cookie
    assert "SameSite=lax" in session_cookie
    assert "Path=/" in session_cookie


def test_login_page_redirects_an_existing_session(client: TestClient) -> None:
    login(client)

    response = client.get("/login", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "/"


def test_logout_clears_the_cookie(client: TestClient) -> None:
    login(client)
    csrf = client.cookies.get("transducer_dashboard_csrf", "x")
    response = client.post("/logout", data={"csrf_token": csrf}, follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"].endswith("/login")
    cookies = response.headers.get_list("set-cookie")
    assert any(c.startswith(f'{COOKIE_NAME}=""') for c in cookies)


def test_root_serves_the_panel_shell(client: TestClient) -> None:
    login(client)
    response = client.get("/")

    assert response.status_code == 200
    assert "<title>Transducer dashboard</title>" in response.text
    assert "static/extensions/panel/panel.min.js" in response.text
    assert "static/extensions/panel/bundled/gridstack/" in response.text
    assert "gridstack-all.js" in response.text
    assert "cdn.jsdelivr" not in response.text
    assert "unpkg.com" not in response.text


def test_panel_serves_its_own_static_assets(client: TestClient) -> None:
    for path in ("/static/extensions/panel/panel.min.js",):
        response = client.get(path)
        assert response.status_code == 200, path
        assert response.headers["content-type"].startswith("application/javascript")
        assert response.content
        # Static assets share the Panel policy; the strict policy starts at
        # the routes that are not part of the mounted application.
        script_src = _directive(response.headers["Content-Security-Policy"], "script-src")
        assert "'unsafe-eval'" in script_src


def _directive(csp: str, name: str) -> str:
    for directive in csp.split(";"):
        directive = directive.strip()
        if directive.startswith(f"{name} "):
            return directive[len(name) + 1 :]
    raise AssertionError(f"{name} missing from {csp}")


@pytest.mark.parametrize(
    ("path", "root_path", "relaxed"),
    [
        ("/", "", True),
        ("/static/extensions/panel/panel.min.js", "", True),
        # Production shape: the proxy strips the prefix and uvicorn prepends
        # --root-path to scope["path"] again, so the path arrives prefixed.
        ("/dashboard/", "/dashboard", True),
        ("/dashboard/static/extensions/panel/panel.min.js", "/dashboard", True),
        ("/dashboard", "/dashboard", True),
        ("/login", "", False),
        ("/dashboard/login", "/dashboard", False),
        ("/dashboard/logout", "/dashboard", False),
        ("/dashboard/health", "/dashboard", False),
    ],
)
def test_csp_is_chosen_from_the_route_path(path: str, root_path: str, relaxed: bool) -> None:
    request = Request({"type": "http", "path": path, "root_path": root_path})

    assert _csp_for(request) == (CSP_PANEL if relaxed else CSP_STRICT)


def test_security_headers_wrap_panel_responses(client: TestClient) -> None:
    response = client.get("/")

    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["Referrer-Policy"] == "same-origin"
    csp = response.headers["Content-Security-Policy"]
    script_src = _directive(csp, "script-src")
    assert "'self'" in script_src
    assert "'unsafe-inline'" in script_src
    assert "'unsafe-eval'" in script_src
    assert "blob:" in script_src
    assert _directive(csp, "style-src") == "'self' 'unsafe-inline'"
    assert _directive(csp, "connect-src") == "'self' ws: wss:"
    assert _directive(csp, "worker-src") == "'self' blob:"
    assert _directive(csp, "frame-ancestors") == "'none'"
    assert _directive(csp, "object-src") == "'none'"


@pytest.mark.parametrize(
    ("method", "path"),
    [("GET", "/login"), ("POST", "/logout"), ("GET", "/health")],
)
def test_strict_csp_covers_the_non_panel_routes(client: TestClient, method: str, path: str) -> None:
    response = client.request(method, path, follow_redirects=False)

    script_src = _directive(response.headers["Content-Security-Policy"], "script-src")
    assert "'self'" in script_src
    assert "'unsafe-inline'" in script_src
    assert "'unsafe-eval'" not in script_src
    assert "blob:" not in script_src


def test_root_path_is_preserved_for_login_and_panel(tmp_path) -> None:
    # TestClient sets scope["root_path"] without prefixing scope["path"], so this
    # only covers the unprefixed shape. test_csp_is_chosen_from_the_route_path
    # covers the prefixed shape that uvicorn produces in production.
    with make_client(tmp_path, root_path="/dashboard") as test_client:
        page = test_client.get("/")
        assert page.status_code == 200
        assert "Transducer dashboard" in page.text
        assert "'unsafe-eval'" in _directive(page.headers["Content-Security-Policy"], "script-src")

        login_page = test_client.get("/dashboard/login")
        assert login_page.status_code == 200
        assert "'unsafe-eval'" not in _directive(
            login_page.headers["Content-Security-Policy"], "script-src"
        )

        import re

        m = re.search(r'name="csrf_token" value="([^"]+)"', login_page.text)
        assert m
        csrf = m.group(1)
        response = test_client.post(
            "/dashboard/login",
            data={"email": "owner@example.com", "password": "ownerpass12345", "csrf_token": csrf},
            follow_redirects=False,
        )
        assert response.status_code == 303
        assert response.headers["location"] == "/dashboard/"
        cookies = response.headers.get_list("set-cookie")
        session_cookie = next(c for c in cookies if c.startswith(f"{COOKIE_NAME}="))
        assert "Path=/dashboard" in session_cookie

        logout_csrf = test_client.cookies.get(CSRF_COOKIE_NAME, "")
        logout = test_client.post(
            "/dashboard/logout", data={"csrf_token": logout_csrf}, follow_redirects=False
        )
        assert logout.headers["location"].endswith("/dashboard/login")


def test_build_view_shows_sign_in_without_a_session(tmp_path) -> None:
    view = build(tmp_path, {})

    assert "Sign in" in html_text(view)


def test_build_view_shows_the_scene_shell_for_a_session(tmp_path) -> None:
    codec = SessionCodec("x" * 32, 60)
    view = build(
        tmp_path,
        {
            COOKIE_NAME: codec.dump(
                user_id=1, email="owner@example.com", role="owner", session_version=1
            )
        },
    )

    text = html_text(view)
    assert "Signed in as" in text
    assert "Sign out" in text
    assert "+ New scene" in button_labels(view)


def test_build_view_escapes_the_session_label(tmp_path) -> None:
    codec = SessionCodec("x" * 32, 60)
    view = build(
        tmp_path,
        {
            COOKIE_NAME: codec.dump(
                user_id=1,
                email="<script>alert(1)</script>@example.com",
                role="owner",
                session_version=1,
            )
        },
    )

    text = html_text(view)
    assert "<script>alert(1)</script>" not in text
    assert "Signed in as" in text


def test_build_view_rejects_an_invalid_cookie(tmp_path) -> None:
    view = build(tmp_path, {COOKIE_NAME: "not-a-signed-cookie"})

    assert "Sign in" in html_text(view)


def test_build_view_owner_sees_users_page_editor_does_not(tmp_path) -> None:
    from transducer_dashboard.workspace import DashboardShell

    codec = SessionCodec("x" * 32, 60)
    settings = make_settings(tmp_path)
    auth = FakeAuthStore()
    owner_shell = DashboardShell(
        make_store(tmp_path),
        FakeReadClient(),
        codec.load(
            codec.dump(user_id=1, email="owner@example.com", role="owner", session_version=1)
        ),
        settings,
        auth_store=auth,
    )
    assert "Users" in owner_shell.page_selector.options

    editor_shell = DashboardShell(
        make_store(tmp_path),
        FakeReadClient(),
        codec.load(
            codec.dump(user_id=2, email="editor@example.com", role="editor", session_version=1)
        ),
        settings,
        auth_store=auth,
    )
    assert "Users" not in editor_shell.page_selector.options


def test_create_app_exposes_the_change_broker(tmp_path) -> None:
    from transducer_dashboard.notifications import ChangeBroker

    client = make_client(tmp_path)

    assert isinstance(client.app.state.change_broker, ChangeBroker)


def test_build_view_registers_the_shell_with_the_broker(tmp_path) -> None:
    from transducer_dashboard.notifications import ChangeBroker

    codec = SessionCodec("x" * 32, 60)
    broker = ChangeBroker()
    settings = make_settings(tmp_path)
    auth = FakeAuthStore()
    build_view(
        {
            COOKIE_NAME: codec.dump(
                user_id=1, email="owner@example.com", role="owner", session_version=1
            )
        },
        codec,
        make_store(tmp_path),
        FakeReadClient(),
        settings,
        broker,
        auth_store=auth,
    )

    assert len(broker._subscribers) == 1

def test_logout_rejects_bad_csrf_and_keeps_session(client: TestClient) -> None:
    login(client)
    before = client.cookies.get(COOKIE_NAME)
    assert before

    response = client.post("/logout", data={"csrf_token": "bad-csrf"}, follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"].endswith("/login")
    # invalid CSRF must not be treated as a validated logout action
    assert client.cookies.get(COOKIE_NAME) == before
    # session still works
    page = client.get("/login", follow_redirects=False)
    assert page.status_code == 303
    assert page.headers["location"] == "/"


def test_logout_accepts_valid_csrf(client: TestClient) -> None:
    login(client)
    csrf = client.cookies.get(CSRF_COOKIE_NAME, "")
    response = client.post("/logout", data={"csrf_token": csrf}, follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"].endswith("/login")
    cookies = response.headers.get_list("set-cookie")
    assert any(c.startswith(f'{COOKIE_NAME}=""') or c.startswith(f"{COOKIE_NAME}=;") for c in cookies)


def test_session_cookie_is_invalidated_after_user_deactivation(tmp_path) -> None:
    auth = FakeAuthStore()
    with TestClient(create_app(make_settings(tmp_path), FakeReadClient(), auth_store=auth)) as test_client:
        login(test_client)
        codec = SessionCodec("x" * 32, 60)
        raw = test_client.cookies.get(COOKIE_NAME)
        assert codec.validated_session_from_cookies({COOKIE_NAME: raw}, auth) is not None

        auth.users[1]["is_active"] = False
        assert codec.validated_session_from_cookies({COOKIE_NAME: raw}, auth) is None
        # login page should no longer treat cookie as authenticated and clears it
        resp = test_client.get("/login", follow_redirects=False)
        assert resp.status_code == 200
        cookies = resp.headers.get_list("set-cookie")
        assert any(c.startswith(f'{COOKIE_NAME}=""') or c.startswith(f"{COOKIE_NAME}=;") for c in cookies)


def test_session_cookie_is_invalidated_after_session_version_bump(tmp_path) -> None:
    auth = FakeAuthStore()
    with TestClient(create_app(make_settings(tmp_path), FakeReadClient(), auth_store=auth)) as test_client:
        login(test_client)
        raw = test_client.cookies.get(COOKIE_NAME)
        auth.users[1]["session_version"] = 2
        resp = test_client.get("/login", follow_redirects=False)
        assert resp.status_code == 200
        assert raw is not None


def test_session_cookie_is_invalidated_after_role_change_to_invalid(tmp_path) -> None:
    auth = FakeAuthStore()
    with TestClient(create_app(make_settings(tmp_path), FakeReadClient(), auth_store=auth)) as test_client:
        login(test_client)
        raw = test_client.cookies.get(COOKIE_NAME)
        auth.users[1]["role"] = "viewer"
        resp = test_client.get("/login", follow_redirects=False)
        assert resp.status_code == 200
        assert raw is not None


def test_build_view_rejects_deactivated_session(tmp_path) -> None:
    codec = SessionCodec("x" * 32, 60)
    auth = FakeAuthStore()
    auth.users[1]["is_active"] = False
    view = build_view(
        {COOKIE_NAME: codec.dump(user_id=1, email="owner@example.com", role="owner", session_version=1)},
        codec,
        make_store(tmp_path),
        FakeReadClient(),
        make_settings(tmp_path),
        auth_store=auth,
    )
    assert "Sign in" in html_text(view)


def test_build_view_rejects_session_version_mismatch(tmp_path) -> None:
    codec = SessionCodec("x" * 32, 60)
    auth = FakeAuthStore()
    auth.users[1]["session_version"] = 99
    view = build_view(
        {COOKIE_NAME: codec.dump(user_id=1, email="owner@example.com", role="owner", session_version=1)},
        codec,
        make_store(tmp_path),
        FakeReadClient(),
        make_settings(tmp_path),
        auth_store=auth,
    )
    assert "Sign in" in html_text(view)


def test_build_view_rejects_role_change(tmp_path) -> None:
    codec = SessionCodec("x" * 32, 60)
    auth = FakeAuthStore()
    auth.users[1]["role"] = "viewer"
    view = build_view(
        {COOKIE_NAME: codec.dump(user_id=1, email="owner@example.com", role="owner", session_version=1)},
        codec,
        make_store(tmp_path),
        FakeReadClient(),
        make_settings(tmp_path),
        auth_store=auth,
    )
    assert "Sign in" in html_text(view)


def test_forms_use_shared_csrf_field_constant(client: TestClient) -> None:
    page = client.get("/login")
    assert f'name="{CSRF_FORM_FIELD}"' in page.text
    assert f'action="login"' in page.text


def test_root_path_logout_rejects_bad_csrf(tmp_path) -> None:
    import re

    with make_client(tmp_path, root_path="/dashboard") as test_client:
        login_page = test_client.get("/dashboard/login")
        m = re.search(r'name="csrf_token" value="([^"]+)"', login_page.text)
        assert m
        signed_in = test_client.post(
            "/dashboard/login",
            data={"email": "owner@example.com", "password": "ownerpass12345", "csrf_token": m.group(1)},
            follow_redirects=False,
        )
        assert signed_in.status_code == 303
        before = test_client.cookies.get(COOKIE_NAME)
        assert before

        response = test_client.post(
            "/dashboard/logout", data={CSRF_FORM_FIELD: "bad-csrf"}, follow_redirects=False
        )
        assert response.status_code == 303
        assert response.headers["location"].endswith("/dashboard/login")
        assert test_client.cookies.get(COOKIE_NAME) == before
        assert test_client.get("/dashboard/login", follow_redirects=False).status_code == 303
