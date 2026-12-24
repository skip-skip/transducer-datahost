"""Owner-only Users page and audit logging."""

from __future__ import annotations

import html
import logging
from typing import Any

import panel as pn

from . import ui_tokens as ui
from .workspace_common import FOCUS_CSS, RESPONSIVE_CSS


class WorkspaceUsersMixin:
    """Workspace mixin: users helpers and callbacks."""

    def _render_users_page(self) -> pn.Column:
        if not self._is_owner() or self.auth_store is None:
            return pn.Column(pn.pane.HTML(ui.banner("Not authorized.", kind="error")))
        notice = getattr(self, "_user_notice", "")
        try:
            users = self.auth_store.list_users()
        except Exception as exc:
            return pn.Column(pn.pane.HTML(ui.banner(f"Failed to load users: {exc}", kind="error")))

        rows = []
        for u in users:
            uid = int(u["user_id"])
            is_self = uid == self.session.user_id
            role_sel = pn.widgets.Select(
                name="Role", options=["owner", "editor"], value=u["role"], width=120
            )
            active_toggle = pn.widgets.Toggle(
                name="Active" if u["is_active"] else "Disabled",
                value=bool(u["is_active"]),
                width=90,
            )
            pw = pn.widgets.PasswordInput(
                name="New password", placeholder="min 12 chars", width=180
            )
            save_btn = pn.widgets.Button(
                name="Save role/active",
                description=f"Save role and active state for {u['email']}",
                button_type=ui.BUTTON_PRIMARY,
                width=130,
            )
            reset_btn = pn.widgets.Button(
                name="Reset password",
                description=f"Reset password for {u['email']}",
                button_type=ui.BUTTON_SECONDARY,
                width=130,
            )

            def _save(_event, user_id=uid, role_sel=role_sel, active_toggle=active_toggle, btn=save_btn):
                with self._pending_button(btn, busy_label="Saving...") as already:
                    if already:
                        return
                    self._admin_update_user(
                        user_id, role=role_sel.value, active=bool(active_toggle.value)
                    )

            def _reset(_event, user_id=uid, pw=pw, btn=reset_btn):
                with self._pending_button(btn, busy_label="Resetting...") as already:
                    if already:
                        return
                    self._admin_reset_password(user_id, pw.value)
                    pw.value = ""

            save_btn.on_click(_save)
            reset_btn.on_click(_reset)
            rows.append(
                pn.Column(
                    pn.pane.HTML(
                        f"<div style='font-weight:600'>{html.escape(str(u['email']))}</div>"
                        f"<div class='td-muted'>id={uid}{' (you)' if is_self else ''} · "
                        f"role={html.escape(str(u['role']))} · active={bool(u['is_active'])} · "
                        f"last login: {html.escape(str(u.get('last_login_at') or 'never'))}</div>"
                    ),
                    pn.Row(
                        role_sel,
                        active_toggle,
                        save_btn,
                        css_classes=["td-form-row"],
                        stylesheets=[FOCUS_CSS, RESPONSIVE_CSS],
                        sizing_mode="stretch_width",
                    ),
                    pn.Row(
                        pw,
                        reset_btn,
                        css_classes=["td-form-row"],
                        stylesheets=[FOCUS_CSS, RESPONSIVE_CSS],
                        sizing_mode="stretch_width",
                    ),
                    pn.layout.Divider(),
                    sizing_mode="stretch_width",
                )
            )

        email = pn.widgets.TextInput(name="Email", placeholder="user@example.com", width=280)
        role = pn.widgets.Select(
            name="Role", options=["editor", "owner"], value="editor", width=140
        )
        password = pn.widgets.PasswordInput(
            name="Initial password", placeholder="min 12 chars", width=220
        )
        create = pn.widgets.Button(
            name="Create user",
            description="Create a new user account",
            button_type=ui.BUTTON_PRIMARY,
            width=140,
        )

        def _create(_event):
            with self._pending_button(create, busy_label="Creating...") as already:
                if already:
                    return
                self._admin_create_user(email.value, password.value, role.value)
                email.value = ""
                password.value = ""
                role.value = "editor"

        create.on_click(_create)
        kind = "error" if any(t in str(notice).lower() for t in ("fail", "error", "not authorized")) else "info"
        notice_html = ui.banner(notice, kind=kind) if notice else ""
        return pn.Column(
            pn.pane.HTML(
                ui.page_header("Users", "Owner-only. Admin-created accounts (no self-serve registration).")
                + notice_html
            ),
            pn.Card(
                pn.Row(
                    email,
                    role,
                    password,
                    create,
                    css_classes=["td-form-row"],
                    stylesheets=[FOCUS_CSS, RESPONSIVE_CSS],
                    sizing_mode="stretch_width",
                ),
                title="Create user",
                sizing_mode="stretch_width",
            ),
            pn.Card(
                pn.Column(
                    *(rows if rows else [pn.pane.HTML(ui.empty_state("No users."))]),
                    css_classes=["td-table-scroll"],
                    stylesheets=[FOCUS_CSS, RESPONSIVE_CSS],
                    sizing_mode="stretch_width",
                    styles={"overflow-x": "auto", "width": "100%", "max-width": "100%"},
                ),
                title="Accounts",
                sizing_mode="stretch_width",
            ),
            sizing_mode="stretch_width",
            styles={"padding": "1rem", "max-width": "1100px"},
            stylesheets=[FOCUS_CSS, RESPONSIVE_CSS],
        )


    def _admin_create_user(self, email: str, password: str, role: str) -> None:
        if self._user_action_pending:
            return
        if not self._require_active_session(action="manage users") or not self._is_owner() or self.auth_store is None:
            self._user_notice = "Not authorized."
            self._render()
            return
        email = (email or "").strip()
        if not email:
            self._user_notice = "Email is required."
            self._render()
            return
        if not password or len(password) < 12:
            self._user_notice = "Initial password is required (minimum 12 characters)."
            self._render()
            return
        self._user_action_pending = True
        try:
            user = self.auth_store.create_user(
                email=email, password=password, role=role, created_by=f"user:{self.session.user_id}"
            )
            self._audit(
                "dashboard.user.create",
                target_user_id=user.get("user_id"),
                target_email=user.get("email"),
                role=role,
            )
            self._user_notice = f"Created user {user.get('email')} ({role})."
        except ValueError as exc:
            self._user_notice = f"Create failed: {exc}"
        except Exception:
            self._user_notice = "Create failed; details were redacted."
        finally:
            self._user_action_pending = False
        self._render()


    def _admin_update_user(self, user_id: int, *, role: str, active: bool) -> None:
        if self._user_action_pending:
            return
        if not self._require_active_session(action="manage users") or not self._is_owner() or self.auth_store is None:
            self._user_notice = "Not authorized."
            self._render()
            return
        self._user_action_pending = True
        try:
            self.auth_store.set_role(user_id, role)
            self.auth_store.set_active(user_id, active)
            self._audit("dashboard.user.update", target_user_id=user_id, role=role, active=active)
            self._user_notice = f"Updated user {user_id}."
        except ValueError as exc:
            self._user_notice = f"Update failed: {exc}"
        except Exception:
            self._user_notice = "Update failed; details were redacted."
        finally:
            self._user_action_pending = False
        self._render()


    def _admin_reset_password(self, user_id: int, password: str) -> None:
        if self._user_action_pending:
            return
        if not self._require_active_session(action="manage users") or not self._is_owner() or self.auth_store is None:
            self._user_notice = "Not authorized."
            self._render()
            return
        if not password or len(password) < 12:
            self._user_notice = "Password reset failed: new password is required (minimum 12 characters)."
            self._render()
            return
        self._user_action_pending = True
        try:
            self.auth_store.reset_password(user_id, password)
            self._audit("dashboard.user.reset_password", target_user_id=user_id)
            self._user_notice = f"Password reset for user {user_id}."
        except ValueError as exc:
            self._user_notice = f"Password reset failed: {exc}"
        except Exception:
            self._user_notice = "Password reset failed; details were redacted."
        finally:
            self._user_action_pending = False
        self._render()


    def _audit(self, action: str, **fields: Any) -> None:
        # No passwords/secrets.
        safe = {k: v for k, v in fields.items() if "password" not in str(k).lower()}
        logging.getLogger(__name__).info(
            "audit action=%s actor_user_id=%s %s", action, self.session.user_id, safe
        )
