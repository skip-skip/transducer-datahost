"""Ticket 050: authorization for long-lived Panel websocket/live-update sessions."""

from __future__ import annotations

from typing import Any

import pytest

from transducer_dashboard.auth import (
    DEFAULT_LIVE_SESSION_REVALIDATE_SECONDS,
    LiveSessionValidator,
    Session,
    validate_live_session,
)
from transducer_dashboard.notifications import CardChanged, ChangeBroker
from transducer_dashboard.settings import DashboardSettings
from transducer_dashboard.state import StateStore
from transducer_dashboard.workspace import DashboardShell


class FakeAuthStore:
    def __init__(self) -> None:
        self.users: dict[int, dict[str, Any]] = {
            1: {
                "user_id": 1,
                "email": "alice@example.com",
                "role": "owner",
                "is_active": True,
                "session_version": 1,
            },
            2: {
                "user_id": 2,
                "email": "bob@example.com",
                "role": "editor",
                "is_active": True,
                "session_version": 1,
            },
        }
        self.lookups = 0

    def get_by_id(self, user_id: int) -> dict[str, Any] | None:
        self.lookups += 1
        user = self.users.get(int(user_id))
        return dict(user) if user else None


class StubReadClient:
    def chart_templates(self, token: str) -> dict[str, Any]:
        from transducer_dashboard import chart_templates

        return chart_templates.fallback_catalog()

    def chart_png(self, token: str, *, params: dict[str, Any]) -> bytes | None:
        return None

    def result_points(self, token: str, **kwargs: Any) -> list[dict[str, Any]]:
        return []

    def render_chart_bokeh(
        self, token: str, *, params: dict[str, Any], payload: dict[str, Any]
    ) -> dict[str, Any] | None:
        return None

    def render_chart_png(
        self, token: str, *, params: dict[str, Any], payload: dict[str, Any]
    ) -> bytes | None:
        return None

    def render_legend_png(
        self, token: str, *, params: dict[str, Any], payload: dict[str, Any]
    ) -> bytes | None:
        return None

    def legend_entries(
        self, token: str, *, params: dict[str, Any], payload: dict[str, Any]
    ) -> dict[str, Any]:
        return {"channels": [], "groups": []}


class FakeDocument:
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


def _pane_texts(obj: Any) -> list[str]:
    texts: list[str] = []
    value = getattr(obj, "object", None)
    if isinstance(value, str):
        texts.append(value)
    for child in getattr(obj, "objects", []) or []:
        texts.extend(_pane_texts(child))
    return texts


def _make_shell(
    tmp_path: Any,
    *,
    user_id: int,
    auth_store: FakeAuthStore | None,
    broker: ChangeBroker | None = None,
    revalidate_seconds: int = DEFAULT_LIVE_SESSION_REVALIDATE_SECONDS,
    document: FakeDocument | None = None,
) -> DashboardShell:
    store = StateStore(tmp_path)
    store.ensure()
    settings = DashboardSettings(
        read_api_url="http://read-api:8080",
        read_api_token="read-token",
        secret_key="x" * 32,
        state_dir=tmp_path,
        live_session_revalidate_seconds=revalidate_seconds,
        cookie_secure=False,
    )
    user = (auth_store.users[user_id] if auth_store else None) or {
        "user_id": user_id,
        "email": f"user{user_id}@example.com",
        "role": "owner" if user_id == 1 else "editor",
        "is_active": True,
        "session_version": 1,
    }
    session = Session(
        user_id=user_id,
        email=user["email"],
        role=user["role"],
        session_version=int(user["session_version"]),
    )
    shell = DashboardShell(
        store,
        StubReadClient(),  # type: ignore[arg-type]
        session,
        settings,
        broker,
        auth_store=auth_store,
    )
    if document is not None:
        shell._document = document  # type: ignore[assignment]
        if broker is not None:
            broker.unregister(shell)
            broker.register(shell, document)
    return shell


@pytest.mark.parametrize("change", ["inactive", "session_version", "role"])
def test_live_session_validator_detects_revocation_after_ttl(change: str) -> None:
    auth_store = FakeAuthStore()
    session = Session(
        user_id=1, email="alice@example.com", role="owner", session_version=1
    )
    clock = [100.0]
    validator = LiveSessionValidator(auth_store, interval_seconds=30, clock=lambda: clock[0])

    assert validator.check(session) == session
    assert validator.check(session) == session
    assert auth_store.lookups == 1  # bounded within the interval

    if change == "inactive":
        auth_store.users[1]["is_active"] = False
    elif change == "session_version":
        auth_store.users[1]["session_version"] = 2
    else:
        auth_store.users[1]["role"] = "viewer"

    # Still inside the TTL: cached authorization applies to live events.
    assert validator.check(session) == session
    assert auth_store.lookups == 1

    clock[0] += 30
    assert validator.check(session) is None
    assert auth_store.lookups == 2


def test_live_session_validator_refreshes_on_action_and_fails_closed() -> None:
    class BrokenAuth(FakeAuthStore):
        def get_by_id(self, user_id: int) -> dict[str, Any] | None:
            raise RuntimeError("database unavailable")

    auth_store = FakeAuthStore()
    clock = [0.0]
    validator = LiveSessionValidator(auth_store, interval_seconds=60, clock=lambda: clock[0])
    session = Session(user_id=1, email="alice@example.com", role="owner", session_version=1)
    assert validator.check(session) == session

    updated = Session(user_id=1, email="alice@example.com", role="editor", session_version=1)
    auth_store.users[1]["role"] = "editor"
    validator.record(updated)
    clock[0] += 59
    assert validator.check(session) == updated

    broken = LiveSessionValidator(BrokenAuth(), interval_seconds=60, clock=lambda: clock[0])
    assert broken.check(session) is None
    assert validate_live_session(session, BrokenAuth()) is None


def test_broker_unsubscribes_sinks_that_fail_live_authorization() -> None:
    class AuthorizedSink:
        def __init__(self, *, authorized: bool | None = True) -> None:
            self.authorized = authorized
            self.batches: list[list[Any]] = []
            self.checks = 0

        def authorize_live_update(self) -> bool:
            self.checks += 1
            if self.authorized is None:
                raise RuntimeError("session check failed")
            return self.authorized

        def on_remote_changes(self, events: Any) -> None:
            self.batches.append(list(events))

    event = CardChanged("scene", "figure", "figure-1", frozenset({"content"}))

    # Synchronous delivery (no document).
    broker = ChangeBroker()
    origin = AuthorizedSink()
    revoked = AuthorizedSink(authorized=False)
    broken = AuthorizedSink(authorized=None)
    healthy = AuthorizedSink()
    broker.register(origin, None)
    broker.register(revoked, None)
    broker.register(broken, None)
    broker.register(healthy, None)
    broker.publish(event, origin=origin)

    assert healthy.batches == [[event]]
    assert revoked.batches == []
    assert broken.batches == []
    assert broker._subscribers == {id(origin): broker._subscribers[id(origin)],
                                  id(healthy): broker._subscribers[id(healthy)]}

    # Deferred delivery (document flush): revocation between publish and flush.
    doc = FakeDocument()
    scheduled = AuthorizedSink(authorized=True)
    broker2 = ChangeBroker()
    broker2.register(scheduled, doc)
    broker2.publish(event)
    assert len(doc.next_tick) == 1
    scheduled.authorized = False
    doc.next_tick[0]()
    assert scheduled.batches == []
    assert broker2._subscribers == {}


@pytest.mark.parametrize("change", ["inactive", "session_version", "role"])
def test_revoked_live_session_stops_receiving_broker_updates(
    tmp_path: Any, change: str
) -> None:
    auth_store = FakeAuthStore()
    broker = ChangeBroker()
    doc_a = FakeDocument()
    doc_b = FakeDocument()
    shell_a = _make_shell(
        tmp_path / "a", user_id=1, auth_store=auth_store, broker=broker, document=doc_a
    )
    shell_b = _make_shell(
        tmp_path / "b", user_id=2, auth_store=auth_store, broker=broker, document=doc_b
    )
    assert shell_a.create_scene(name="Live scene") is not None
    scene_id = shell_a.selected_scene_id
    assert scene_id is not None
    shell_a._drafts["draft-1"] = {"title": "Unpublished"}
    before_texts = _pane_texts(shell_a.view)

    event = CardChanged(scene_id, "figure", "figure-1", frozenset({"content"}))
    broker.publish(event, origin=shell_b)
    assert len(doc_a.next_tick) == 1
    doc_a.next_tick.pop()()  # healthy delivery
    assert shell_a.authorize_live_update() is True

    if change == "inactive":
        auth_store.users[1]["is_active"] = False
    elif change == "session_version":
        auth_store.users[1]["session_version"] = 2
    else:
        auth_store.users[1]["role"] = "viewer"  # invalid role revokes access

    # Within the bounded TTL, cached authorization still permits one delivery
    # (no extra DB hit). Once the interval lapses, revalidation revokes it.
    broker.publish(event, origin=shell_b)
    assert len(doc_a.next_tick) == 1
    doc_a.next_tick.pop()()  # cached delivery within TTL

    shell_a._live_validator._checked_at = -100.0
    broker.publish(event, origin=shell_b)
    assert doc_a.next_tick == []
    assert broker._subscribers == {id(shell_b): broker._subscribers[id(shell_b)]}

    # Direct remote delivery is also blocked when invoked with stale events.
    shell_a.on_remote_changes([event])
    assert shell_a._drafts == {}
    assert any("session is no longer valid" in t.lower() for t in _pane_texts(shell_a.view))
    assert any("signed in as" in t.lower() for t in before_texts)
    assert shell_a._require_active_session() is False
    assert shell_a._refresh_live_session() is False


def test_revoked_periodic_callback_replaces_view_and_clears_local_state(tmp_path: Any) -> None:
    auth_store = FakeAuthStore()
    broker = ChangeBroker()
    doc = FakeDocument()
    shell = _make_shell(
        tmp_path / "alice",
        user_id=1,
        auth_store=auth_store,
        broker=broker,
        revalidate_seconds=1,
        document=doc,
    )
    shell.create_scene(name="Protected scene")
    assert shell._drafts is not None
    shell._drafts["figure-1"] = {"title": "secret draft"}
    shell._draft_baselines["figure-1"] = (1,)
    shell._pending_publish = ("figure-1", "scene-1")

    # Revalidation cache is bounded: repeated checks do not hit the DB.
    lookups_before = auth_store.lookups
    for _ in range(5):
        assert shell._refresh_live_session() is True
    assert auth_store.lookups == lookups_before

    # Force TTL expiry via the cache clock, then revoke the user.
    shell._live_validator._checked_at = -100.0
    auth_store.users[1]["is_active"] = False
    assert shell._refresh_live_session() is False
    assert shell._session_invalidated is True
    assert id(shell) not in broker._subscribers
    assert shell._drafts == {}
    assert shell._draft_baselines == {}
    assert shell._pending_publish is None
    assert any("session is no longer valid" in t.lower() for t in _pane_texts(shell.view))
    assert shell.create_scene(name="After revocation") is None


def test_periodic_callback_is_registered_with_bounded_interval(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import panel as pn

    broker = ChangeBroker()
    doc = FakeDocument()
    monkeypatch.setattr(type(pn.state), "curdoc", property(lambda self: doc))
    shell = _make_shell(
        tmp_path,
        user_id=1,
        auth_store=None,
        broker=broker,
        revalidate_seconds=12,
        document=doc,
    )
    assert len(doc.periodic) == 1
    callback, period_ms = doc.periodic[0]
    assert period_ms == 12_000
    assert callback == shell._periodic_live_revalidation
    assert shell.authorize_live_update() is True


def test_allowed_role_change_keeps_live_session_and_syncs_role(tmp_path: Any) -> None:
    auth_store = FakeAuthStore()
    broker = ChangeBroker()
    doc = FakeDocument()
    shell = _make_shell(
        tmp_path, user_id=1, auth_store=auth_store, broker=broker, document=doc
    )
    auth_store.users[1]["role"] = "editor"
    shell._live_validator._checked_at = -100.0

    assert shell.authorize_live_update() is True
    assert shell.session.role == "editor"
    assert id(shell) in broker._subscribers

def test_frequent_live_checks_do_not_extend_revalidation_ttl(tmp_path: Any) -> None:
    """Periodic checks must not reset the TTL or postpone DB revalidation."""

    auth_store = FakeAuthStore()
    broker = ChangeBroker()
    doc = FakeDocument()
    clock = [0.0]
    shell = _make_shell(
        tmp_path, user_id=1, auth_store=auth_store, broker=broker, document=doc
    )
    shell._live_validator._clock = lambda: clock[0]
    assert shell._refresh_live_session() is True
    assert auth_store.lookups == 1

    auth_store.users[1]["is_active"] = False
    for tick in (10, 20, 29):
        clock[0] = float(tick)
        assert shell._refresh_live_session() is True
    assert auth_store.lookups == 1

    clock[0] = 30.0
    assert shell._refresh_live_session() is False
    assert auth_store.lookups == 2
    assert shell._session_invalidated is True
    assert id(shell) not in broker._subscribers
    assert any("session is no longer valid" in t.lower() for t in _pane_texts(shell.view))


def test_auth_store_outage_is_bounded_and_fails_closed() -> None:
    class BrokenAuth(FakeAuthStore):
        def get_by_id(self, user_id: int) -> dict[str, Any] | None:
            self.lookups += 1
            raise RuntimeError("database unavailable")

    auth_store = BrokenAuth()
    clock = [0.0]
    validator = LiveSessionValidator(
        auth_store, interval_seconds=30, clock=lambda: clock[0]
    )
    session = Session(user_id=1, email="alice@example.com", role="owner", session_version=1)
    for _ in range(5):
        assert validator.check(session) is None
    assert auth_store.lookups == 1

    clock[0] = 30.0
    assert validator.check(session) is None
    assert auth_store.lookups == 2
