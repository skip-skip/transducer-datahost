"""Ticket 051: mounted dashboard smoke tests for critical flows.

Covers FastAPI/Panel login, page renders (dashboards, datasets, connections),
logout, and a representative state mutation path using in-memory fixtures only.
"""

from __future__ import annotations

import re
import threading
import time
from types import SimpleNamespace
from typing import Any

import panel as pn
import pytest
from fastapi.testclient import TestClient

from transducer_dashboard.app import create_app
from transducer_dashboard.auth import (
    COOKIE_NAME,
    CSRF_COOKIE_NAME,
    CSRF_FORM_FIELD,
    Session,
    SessionCodec,
)
from transducer_dashboard.notifications import ChangeBroker
from transducer_dashboard.panel_app import build_view
from transducer_dashboard.read_client import ReadApiError
from transducer_dashboard.settings import DashboardSettings
from transducer_dashboard.state import (
    PAGE_DASHBOARDS,
    PAGE_DATASETS,
    PAGE_DATASOURCES,
    StateStore,
)
from transducer_dashboard.workspace import DashboardShell

SECRET = "smoke-service-token-do-not-log"


class SmokeReadClient:
    def whoami(self, token: str) -> str:
        if token != SECRET:
            raise ReadApiError(401, "invalid or expired token")
        return "smoke-read-key"

    def chart_templates(self, token: str) -> dict[str, Any]:
        return {"templates": []}


class SmokeAuthStore:
    users = {
        1: {
            "user_id": 1,
            "email": "owner@example.com",
            "email_normalized": "owner@example.com",
            "password_hash": "pw:ownerpass12345",
            "role": "owner",
            "is_active": True,
            "must_change_password": False,
            "session_version": 1,
        }
    }

    def count_users(self) -> int:
        return len(self.users)

    def get_by_id(self, user_id: int) -> dict[str, Any] | None:
        return dict(self.users[int(user_id)]) if int(user_id) in self.users else None

    def authenticate(self, email: str, password: str) -> dict[str, Any] | None:
        for user in self.users.values():
            if user["email_normalized"] == email and user["is_active"]:
                if user["password_hash"] == f"pw:{password}":
                    return dict(user)
        return None


class SmokeAdminClient:
    def list_datasources(self, kind: str | None = None) -> list[dict[str, Any]]:
        return []

    def list_dataset_demand_status(self) -> list[dict[str, Any]]:
        return []

    def list_credentials(self) -> list[dict[str, Any]]:
        return []


class SmokeDocument:
    session_context = None

    def __init__(self) -> None:
        self.next_tick: list[Any] = []
        self.periodic: list[tuple[Any, int]] = []
        self.destroyed: list[Any] = []

    def add_next_tick_callback(self, callback: Any) -> None:
        self.next_tick.append(callback)

    def add_periodic_callback(self, callback: Any, period_ms: int) -> None:
        self.periodic.append((callback, period_ms))

    def on_session_destroyed(self, callback: Any) -> None:
        self.destroyed.append(callback)


def _settings(tmp_path: Any) -> DashboardSettings:
    return DashboardSettings(
        read_api_url="http://read-api:8080",
        read_api_token=SECRET,
        secret_key="x" * 32,
        state_dir=tmp_path,
        cookie_secure=False,
        owner_email="owner@example.com",
        owner_password="ownerpass12345",
    )


def _csrf(client: TestClient) -> str:
    resp = client.get("/dashboard/login", follow_redirects=False)
    assert resp.status_code == 200
    match = re.search(rf'name="{CSRF_FORM_FIELD}" value="([^"]+)"', resp.text)
    assert match
    return match.group(1)


def _walk(view: Any):
    yield view
    for child in getattr(view, "objects", None) or []:
        yield from _walk(child)


def _text(view: Any) -> str:
    return "\n".join(
        obj.object for obj in _walk(view) if isinstance(obj, pn.pane.HTML)
    )


def test_mounted_fastapi_login_dashboard_and_logout_smoke(tmp_path: Any) -> None:
    app = create_app(
        _settings(tmp_path),
        SmokeReadClient(),  # type: ignore[arg-type]
        auth_store=SmokeAuthStore(),  # type: ignore[arg-type]
        admin_client=SmokeAdminClient(),  # type: ignore[arg-type]
    )
    with TestClient(app, root_path="/dashboard") as client:
        assert client.get("/health").json() == {"status": "ok"}
        assert 'name="csrf_token"' in client.get("/dashboard/login").text

        login = client.post(
            "/dashboard/login",
            data={
                "email": "owner@example.com",
                "password": "ownerpass12345",
                CSRF_FORM_FIELD: _csrf(client),
            },
            follow_redirects=False,
        )
        assert login.status_code == 303
        assert login.headers["location"].endswith("/dashboard/")
        assert COOKIE_NAME in client.cookies

        mounted = client.get("/")
        assert mounted.status_code == 200
        assert "Transducer dashboard" in mounted.text
        assert SECRET not in mounted.text

        logout = client.post(
            "/dashboard/logout",
            data={CSRF_FORM_FIELD: client.cookies.get(CSRF_COOKIE_NAME)},
            follow_redirects=False,
        )
        assert logout.status_code == 303
        assert any(
            c.startswith(f'{COOKIE_NAME}=""') or c.startswith(f"{COOKIE_NAME}=;")
            for c in logout.headers.get_list("set-cookie")
        )


@pytest.mark.parametrize("page", [None, PAGE_DATASETS, PAGE_DATASOURCES])
def test_mounted_view_renders_critical_pages_without_secrets(
    tmp_path: Any, page: str | None
) -> None:
    codec = SessionCodec("x" * 32, 60)
    cookie = codec.dump(
        user_id=1, email="owner@example.com", role="owner", session_version=1
    )
    store = StateStore(tmp_path)
    store.ensure()
    view = build_view(
        {COOKIE_NAME: cookie},
        codec,
        store,
        SmokeReadClient(),  # type: ignore[arg-type]
        _settings(tmp_path),
        auth_store=SmokeAuthStore(),  # type: ignore[arg-type]
        admin_client=SmokeAdminClient(),  # type: ignore[arg-type]
    )
    text = _text(view)
    assert "Signed in as" in text
    assert SECRET not in text

    if page is not None:
        selectors = [
            obj
            for obj in _walk(view)
            if isinstance(obj, pn.widgets.Select)
            and obj.options.get("Datasets") == PAGE_DATASETS
        ]
        assert selectors
        selectors[0].value = page
        page_text = _text(view)
        assert "Signed in as" in page_text
        assert SECRET not in page_text
        if page == PAGE_DATASETS:
            assert "Datasets" in page_text
        elif page == PAGE_DATASOURCES:
            assert "Templates" in page_text or "API endpoints" in page_text


def test_mounted_shell_mutation_path_persists_and_broadcasts(tmp_path: Any) -> None:
    broker = ChangeBroker()
    settings = _settings(tmp_path)
    store = StateStore(tmp_path)
    store.ensure()
    session = Session(
        user_id=1, email="owner@example.com", role="owner", session_version=1
    )
    owner = DashboardShell(
        store,
        SmokeReadClient(),  # type: ignore[arg-type]
        session,
        settings,
        broker,
        auth_store=SmokeAuthStore(),  # type: ignore[arg-type]
        admin_client=SmokeAdminClient(),  # type: ignore[arg-type]
    )
    observer_doc = SmokeDocument()
    observer = DashboardShell(
        store,
        SmokeReadClient(),  # type: ignore[arg-type]
        session,
        settings,
        broker,
        auth_store=SmokeAuthStore(),  # type: ignore[arg-type]
        admin_client=SmokeAdminClient(),  # type: ignore[arg-type]
    )
    observer._document = observer_doc
    broker.unregister(observer)
    broker.register(observer, observer_doc)

    owner.new_scene_button.clicks += 1
    assert owner.selected_scene_id is not None
    assert store.load()["scenes"][0]["id"] == owner.selected_scene_id
    observer._state = store.load()
    observer._selected_scene_id = owner.selected_scene_id
    observer.refresh()
    assert observer._grid is not None

    figure = owner.create_figure(0, 0)
    assert figure is not None
    assert store.load()["scenes"][0]["figures"][0]["id"] == figure["id"]
    assert len(observer_doc.next_tick) == 1
    observer_doc.next_tick.pop()()
    assert figure["id"] in observer.figure_cards


class SlowMultiPageReadClient(SmokeReadClient):
    """51-page fake at >=100 ms/page with a client-side-only location filter."""

    def __init__(self, *, pages: int = 51, delay: float = 0.12) -> None:
        self.pages = pages
        self.delay = delay
        self.calls = 0
        self._lock = threading.Lock()

    def readings(
        self,
        token: str,
        *,
        limit: int = 1000,
        offset: int = 0,
        **params: Any,
    ) -> dict[str, Any]:
        with self._lock:
            self.calls += 1
        time.sleep(self.delay)
        size = min(limit, 1000, max(0, self.pages * 1000 - offset))
        rows = [
            {
                "ts": "2026-01-02T00:00:00",
                "location": "MCMW-04" if index == 0 else "OTHER",
                "serial_number": "SN1",
                "value": 1.0,
            }
            for index in range(size)
        ]
        return {
            "data": rows,
            "pagination": {"limit": limit, "offset": offset, "count": len(rows)},
        }


def test_mounted_datasets_switch_is_non_blocking_with_slow_multi_page_readings(
    tmp_path: Any,
) -> None:
    from transducer_dashboard import datasets

    slow = SlowMultiPageReadClient(pages=51, delay=0.12)
    settings = _settings(tmp_path)
    store = StateStore(tmp_path)
    store.ensure()
    session = Session(
        user_id=1, email="owner@example.com", role="owner", session_version=1
    )
    shell = DashboardShell(
        store,
        slow,  # type: ignore[arg-type]
        session,
        settings,
        auth_store=SmokeAuthStore(),  # type: ignore[arg-type]
        admin_client=SmokeAdminClient(),  # type: ignore[arg-type]
    )
    for index in range(3):
        ds = shell.create_dataset(f"Slow {index}")
        assert ds is not None
        did = str(ds["id"])

        def set_ops(data, did=did):
            datasets.get_dataset(data, did)["operations"] = [
                datasets.make_date_range(
                    "ts", start="2026-01-01T00:00:00", end="2026-01-31T00:00:00"
                ),
                datasets.make_column_filter(
                    "location", include=["MCMW-04"], exclude=[]
                ),
            ]

        store.mutate(set_ops)
        shell._state = store.load()
    shell._back_to_datasets()
    shell.page_selector.value = PAGE_DASHBOARDS

    doc = SmokeDocument()
    doc.session_context = SimpleNamespace(destroyed=False)
    shell._document = doc  # type: ignore[assignment]

    app = create_app(
        settings,
        slow,  # type: ignore[arg-type]
        auth_store=SmokeAuthStore(),  # type: ignore[arg-type]
        admin_client=SmokeAdminClient(),  # type: ignore[arg-type]
    )
    with TestClient(app) as api:
        start = time.monotonic()
        shell.page_selector.value = PAGE_DATASETS
        elapsed = time.monotonic() - start
        # View swap never waits on the 51-page /readings scans (3 datasets).
        assert elapsed < 0.5
        assert slow.calls <= 3
        assert "Checking..." in _text(shell.view)
        assert api.get("/health").json() == {"status": "ok"}

        marker: list[str] = []
        doc.add_next_tick_callback(lambda: marker.append("ran"))
        doc.next_tick.pop()()
        assert marker == ["ran"]

        shell.page_selector.value = PAGE_DASHBOARDS
        for thread in list(shell._dataset_probe_threads):
            thread.join(3)
        calls_after_cancel = slow.calls
        time.sleep(0.25)
        assert slow.calls == calls_after_cancel
