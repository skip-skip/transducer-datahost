"""Panel frontend mounted inside the FastAPI dashboard service."""

from __future__ import annotations

from collections.abc import Callable, Mapping

import panel as pn

from .admin_client import AdminClient
from .auth import DashboardAuthStore, SessionCodec
from .notifications import ChangeBroker
from .read_client import ReadClient
from .settings import DashboardSettings
from .state import StateStore
from .workspace import DashboardShell

pn.extension("gridstack")


def _sign_in_view() -> pn.Column:
    return pn.Column(
        pn.pane.Markdown("# Transducer dashboard"),
        pn.pane.HTML(
            "<p>Sign in with your dashboard account to open the dashboard.</p>"
            '<p><a href="login">Sign in</a></p>'
        ),
    )


def build_view(
    cookies: Mapping[str, str],
    codec: SessionCodec,
    store: StateStore,
    client: ReadClient,
    settings: DashboardSettings,
    broker: ChangeBroker | None = None,
    auth_store: DashboardAuthStore | None = None,
    admin_client: AdminClient | None = None,
) -> pn.Column:
    """Render the sign-in page or the scene workspace for the request's session."""
    session = codec.from_cookies(cookies)
    if session is None:
        return _sign_in_view()
    # Re-validate session against DB (deactivation/session_version changes).
    if auth_store is not None:
        user = auth_store.get_by_id(session.user_id)
        if (
            user is None
            or not user.get("is_active")
            or int(user.get("session_version") or 0) != session.session_version
            or str(user.get("role")) not in {"owner", "editor"}
        ):
            return _sign_in_view()
        session = type(session)(
            user_id=int(user["user_id"]),
            email=str(user["email"]),
            role=str(user["role"]),
            session_version=int(user["session_version"]),
        )
    return DashboardShell(
        store,
        client,
        session,
        settings,
        broker,
        auth_store=auth_store,
        admin_client=admin_client,
    ).view


def create_panel_app(
    settings: DashboardSettings,
    codec: SessionCodec,
    store: StateStore,
    client: ReadClient,
    broker: ChangeBroker | None = None,
    auth_store: DashboardAuthStore | None = None,
    admin_client: AdminClient | None = None,
) -> Callable[[], pn.Column]:
    """Build the Panel application callable served by FastAPI."""

    def app() -> pn.Column:
        return build_view(
            pn.state.cookies,
            codec,
            store,
            client,
            settings,
            broker,
            auth_store,
            admin_client=admin_client,
        )

    return app
