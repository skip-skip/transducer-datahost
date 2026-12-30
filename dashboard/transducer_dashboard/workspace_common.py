"""Shared workspace styling, layout constants, and UI helpers.

These helpers are intentionally free of shell state so they can be reused by
every page mixin and unit-tested directly.
"""

from __future__ import annotations

import html
import json
from contextlib import contextmanager
from copy import deepcopy
from typing import Any

import panel as pn

from . import datasets, scenes
from . import ui_tokens as ui
from .api_errors import safe_error_text
from .auth import (
    CSRF_COOKIE_NAME,
    CSRF_FORM_FIELD,
    LOGIN_ROUTE,
    LOGOUT_ROUTE,
    validate_live_session,
)
from .notifications import ChangeEvent
from .state import (
    PAGE_DASHBOARDS,
    PAGE_DATASETS,
    PAGE_DATASOURCES,
    PAGE_USERS,
    PAGES,
    StateError,
)

RAIL_TAB_WIDTH = 44


def retry_button(label: str, callback: Any) -> pn.widgets.Button:
    """Build a small consistent retry control for a failed section/card."""

    button = pn.widgets.Button(
        label=label,
        button_type=ui.BUTTON_SECONDARY,
        width=110,
        margin=(4, 0, 0, 0),
        description=label,
        css_classes=["td-retry-button"],
        stylesheets=[FOCUS_CSS],
    )
    button.on_click(lambda _event: callback())
    return button


def row_open_button(
    label: str, callback: Any, *, width: int = 220, description: str | None = None
) -> pn.widgets.Button:
    """Build a keyboard-operable row action with an explicit accessible name."""

    button = pn.widgets.Button(
        name=label,
        label=label,
        button_type=ui.BUTTON_QUIET,
        align="start",
        width=width,
        margin=0,
        description=description or f"Open {label}",
        css_classes=["td-row-open"],
        stylesheets=[FOCUS_CSS],
    )
    button.on_click(callback)
    return button


def scrollable_table(*objects: Any) -> pn.Column:
    """Wrap table header/rows so narrow viewports scroll instead of clipping."""

    return pn.Column(
        *objects,
        css_classes=["td-table-scroll"],
        stylesheets=[FOCUS_CSS, RESPONSIVE_CSS],
        sizing_mode="stretch_width",
        styles={
            "width": "100%",
            "max-width": "100%",
            "overflow-x": "auto",
            "overflow-y": "visible",
        },
        margin=0,
    )


FOCUS_CSS = ui.FOCUS_CSS


RESPONSIVE_CSS = """
.td-table-scroll {
  width: 100%;
  max-width: 100%;
  overflow-x: auto;
  overflow-y: visible;
}
.td-table-head, .td-table-row { flex-wrap: nowrap; }
.td-header-bar { flex-wrap: wrap; }
.td-form-row { flex-wrap: wrap; }
@media (max-width: 900px) {
  .td-header-bar {
    grid-template-columns: auto 1fr !important;
    gap: 0.5rem !important;
    padding: 0.5rem 0.75rem !important;
  }
  .td-header-center { display: none !important; }
  .td-header-right {
    flex-wrap: wrap !important;
    justify-content: flex-end !important;
    gap: 0.4rem !important;
    font-size: 0.85rem;
  }
  .td-form-row { gap: 0.5rem !important; }
  .td-page-header, .td-section-header, .td-banner { overflow-wrap: anywhere; }
}
"""


# Panel 1.10 renders <div class="dialog-content"> directly inside pn.Modal's shadow
# root (no .bk-modal-content) and installs pn.Modal(stylesheets=[...]) into that same
# shadow root. Inline width/overflow styles on .dialog-content are overridden with
# !important here; :host is a 0-height wrapper and is intentionally left unsized.
MODAL_CSS = f"""
.dialog-content {{
  max-height: calc(100vh - 2rem) !important;
  max-width: calc(100vw - 2rem) !important;
  min-width: 0 !important;
  overflow-y: auto !important;
  box-sizing: border-box !important;
  overflow-wrap: anywhere;
}}
.dialog-content .td-modal-actions {{
  flex-wrap: wrap !important;
  min-width: 0 !important;
  max-width: 100% !important;
  box-sizing: border-box !important;
}}
{FOCUS_CSS}
"""


MODAL_ESCAPE_JS = r"""
const isEvent = cb_obj && typeof cb_obj.event_name === 'string';
const model = isEvent ? (cb_obj.model || cb_obj.origin) : cb_obj;
if (!model) return;
const isOpen = isEvent ? Boolean(cb_obj.open) : Boolean(model.open);
const stack = window.__tdModalEscStack || (window.__tdModalEscStack = []);

const detach = (m) => {
  if (m.__tdEscHandler) {
    document.removeEventListener('keydown', m.__tdEscHandler, true);
    m.__tdEscHandler = null;
  }
  const i = stack.indexOf(m);
  if (i !== -1) stack.splice(i, 1);
};
const prune = () => {
  for (let i = stack.length - 1; i >= 0; i--) {
    if (!stack[i].open || !stack[i].document) detach(stack[i]);
  }
};

detach(model);
prune();

if (isOpen) {
  stack.push(model);
  model.__tdEscHandler = (ev) => {
    if (ev.key !== 'Escape') return;
    prune();
    if (!model.open) return;
    if (stack.length && stack[stack.length - 1] !== model) return;
    ev.preventDefault();
    ev.stopPropagation();
    // Syncs open=False to Python; ModalDialogEvent(open=False) then runs
    // A11yDialog.hide() cleanup on the client.
    model.open = false;
  };
  document.addEventListener('keydown', model.__tdEscHandler, true);
}
"""


def bind_modal_escape(modal: pn.Modal) -> pn.Modal:
    """Make Escape close a ``pn.Modal`` in Panel 1.10's shadow DOM.

    Panel 1.10's bundled ``a11y-dialog@7`` Escape guard checks
    ``document.activeElement.closest('[aria-modal="true"]') === this.$el``.
    Because ``.dialog-container`` lives inside ``ModalView``'s shadow root,
    ``document.activeElement`` retargets to the shadow host and ``closest()``
    cannot cross shadow boundaries, so native Escape never calls ``hide()``.

    Hook both ``ModalDialogEvent`` (emitted by ``Modal._open`` on every Python
    ``open`` change, including when the modal is created and opened in one
    patch batch) and ``open`` property changes (client-side changes such as
    ``✕`` / backdrop). While ``open`` is True, attach a capture-phase Escape
    listener that sets ``model.open = false`` so Bokeh syncs ``open=False`` to
    Python (running normal ``open`` watchers such as conflict cleanup) and
    ``ModalDialogEvent(open=False)`` runs ``A11yDialog.hide()`` cleanup (visual
    hide and listener removal). The listener detaches itself on close and
    prunes models removed from the document.
    """
    modal.jscallback(
        open=MODAL_ESCAPE_JS,
        **{"event:modal-dialog-event": MODAL_ESCAPE_JS},
    )
    return modal


DRAWER_WIDTH = 340


HEADER_HEIGHT = 56


SHELL_CSS = """
.td-shell { background: #f5f6f8; }
.td-shell :focus-visible { outline-offset: 2px; }
.td-rail { background: #fff; }
.td-rail-card { border: 0; }
.td-canvas { background: #fff; padding: 1rem 1.25rem; }
.td-muted { color: #5b6472; }
.td-empty {
  border: 1px dashed #b8c0cc;
  border-radius: 0.4rem;
  padding: 2rem 1rem;
  text-align: center;
  color: #5b6472;
}
.td-status { margin: 0.25rem 0; }
.td-status-error { color: #a11616; }
.td-scene-button { text-align: left; }
.td-pill { display:inline-block; }
.td-banner { margin: 0.25rem 0; }
""" + FOCUS_CSS + RESPONSIVE_CSS


HEADER_GRID_STYLE = (
    "position:fixed;top:0;left:0;right:0;width:100vw;"
    f"height:{HEADER_HEIGHT}px;box-sizing:border-box;z-index:5000;"
    "display:grid;grid-template-columns:1fr auto 1fr;align-items:center;"
    "gap:1rem;background:#fff;border-bottom:1px solid #d8dde6;"
    "padding:0.65rem 1rem;"
)


HEADER_CENTER_STYLE = (
    "justify-self:center;min-width:0;max-width:60vw;text-align:center;"
    "white-space:nowrap;overflow:hidden;text-overflow:ellipsis;"
)


HEADER_RIGHT_STYLE = "justify-self:end;display:flex;align-items:center;gap:0.75rem;"


MUTED_STYLE = "color:#5b6472;"


AGGREGATION_OPTIONS = {
    "Mean": "mean",
    "Minimum": "min",
    "Maximum": "max",
    "Count": "count",
    "Sum": "sum",
}


ASPECT_OPTIONS = {
    "Auto": "auto",
    "4:3": "4:3",
    "3:2": "3:2",
    "16:9": "16:9",
    "1:1": "1:1",
    "2:1": "2:1",
}


SCALE_OPTIONS = {"Linear": "linear", "Log": "log"}


RENDERER_OPTIONS = {"Matplotlib (PNG)": "matplotlib", "Bokeh (interactive)": "bokeh"}


PAGE_OPTIONS = {
    "Dashboards": PAGE_DASHBOARDS,
    "Datasets": PAGE_DATASETS,
}


PAGE_OPTIONS_OWNER = {
    "Dashboards": PAGE_DASHBOARDS,
    "Datasets": PAGE_DATASETS,
    "API Endpoints": PAGE_DATASOURCES,
    "Users": PAGE_USERS,
}


PAGE_LABELS = {value: label for label, value in PAGE_OPTIONS_OWNER.items()}


NOTICE_CSS = """
:host {
  position: fixed;
  right: 7.5rem;
  bottom: 1rem;
  z-index: 9999;
  width: auto;
  max-width: min(28rem, calc(100vw - 9rem));
  pointer-events: none;
}
.td-notice {
  margin: 0;
  padding: 0.5rem 0.9rem;
  border: 1px solid #d8dde6;
  border-radius: 0.4rem;
  background: #fff;
  box-shadow: 0 4px 16px rgba(0, 0, 0, 0.16);
  color: #1d2433;
  animation: td-notice-dismiss 3s forwards;
}
.td-notice-error { color: #a11616; border-color: #e3b4b4; }
@keyframes td-notice-dismiss {
  0%, 85% { opacity: 1; }
  100% { opacity: 0; visibility: hidden; }
}
"""


SPEEDDIAL_CSS = """
:host {
  position: fixed;
  right: 1rem;
  bottom: 1rem;
  z-index: 9000;
  width: 64px !important;
  height: auto !important;
  min-width: 0 !important;
  overflow: visible !important;
}
"""


# Capture-phase shadow-root guard that makes the native MUI SpeedDial click-only
# in Lock mode (warning FAB). MUI opens on hover and focus natively; window-level
# listeners cannot see unretargeted events across Bokeh's nested shadow roots.
# Plain string (no // comments): Bokeh embeds jscallback code inside a
# 'use strict' function with a trailing catch clause.
SPEEDDIAL_GUARD_JS = """
if (window.__tdDialGuardStarted) return;
window.__tdDialGuardStarted = true;
var observedRoots = new WeakMap();
var scheduled = false;
var pendingScan = [];
function queueScan(root) {
  pendingScan.push(root);
  if (scheduled) return;
  scheduled = true;
  Promise.resolve().then(function () {
    scheduled = false;
    var roots = pendingScan;
    pendingScan = [];
    for (var i = 0; i < roots.length; i++) scan(roots[i]);
  });
}
function attachSr(sr) {
  if (!sr || observedRoots.has(sr)) return;
  observedRoots.set(sr, true);
  function handler(e) {
    var fab = sr.querySelector('.MuiSpeedDial-fab');
    if (!fab || !fab.classList || !fab.classList.contains('MuiFab-warning')) return;
    if (e.type === 'focusin') {
      if (e.target === fab) e.stopPropagation();
      return;
    }
    var btn = e.target && e.target.closest ? e.target.closest('button') : null;
    if (!btn || btn === fab) e.stopPropagation();
  }
  sr.addEventListener('mouseover', handler, true);
  sr.addEventListener('pointerover', handler, true);
  sr.addEventListener('focusin', handler, true);
  if (typeof MutationObserver !== 'undefined') {
    var obs = new MutationObserver(function () { queueScan(sr); });
    obs.observe(sr, {childList: true, subtree: true});
    observedRoots.set(sr, obs);
  }
}
function scan(root) {
  if (!root || !root.querySelectorAll) return;
  var elements = root.querySelectorAll('*');
  for (var i = 0; i < elements.length; i++) {
    var el = elements[i];
    if (el.shadowRoot) {
      attachSr(el.shadowRoot);
      scan(el.shadowRoot);
    }
  }
}
if (typeof MutationObserver !== 'undefined') {
  var docObs = new MutationObserver(function () { queueScan(document); });
  docObs.observe(document.documentElement, {childList: true, subtree: true});
}
scan(document);
"""


TOOL_OPTIONS = {
    "lock": {"label": "Lock", "icon": "lock"},
    "figure": {"label": "Figure", "icon": "insert_chart"},
    "legend": {"label": "Legend", "icon": "list"},
}


LEGEND_CHANNEL_LABELS = {
    "color": "Color",
    "marker": "Marker",
    "style": "Line style",
}


RAIL_CSS = """
:host {
  min-width: 0 !important;
  max-width: none !important;
  width: max-content !important;
}
"""


DRAWER_CSS = f"""
:host {{
  display: flex !important;
  flex-direction: row !important;
  align-items: stretch !important;
  align-self: stretch !important;
  flex: 0 0 auto !important;
  gap: 0 !important;
  overflow: visible !important;
  height: auto !important;
  width: auto !important;
  min-width: 0 !important;
  max-width: none !important;
  background: #fff;
  box-shadow: none !important;
  outline: none !important;
}}
.card-header {{
  flex: 0 0 {RAIL_TAB_WIDTH}px !important;
  width: {RAIL_TAB_WIDTH}px !important;
  min-height: 0 !important;
  height: auto !important;
  align-self: stretch !important;
  margin-right: 0 !important;
  padding: 0.5rem 0 !important;
  position: static !important;
  display: flex !important;
  flex-direction: column !important;
  align-items: center !important;
  justify-content: flex-start !important;
  border: 0 !important;
  border-right: 1px solid #d8dde6;
  border-bottom: 1px solid #d8dde6;
  border-radius: 0 !important;
  background: #fff !important;
}}
.card-button {{
  margin: 0 0 0.5rem 0 !important;
  flex: none;
  position: relative !important;
  transform: rotate(0deg) !important;
  transform-origin: center !important;
  transition: transform 0.25s ease !important;
}}
.card-button:has(svg.icon-tabler-chevron-down) {{
  transform: rotate(180deg) !important;
}}
.card-button svg {{
  visibility: hidden !important;
}}
.card-button::after {{
  content: "" !important;
  position: absolute !important;
  top: 50% !important;
  left: 50% !important;
  width: 7px !important;
  height: 7px !important;
  margin: -3.5px 0 0 -3.5px !important;
  border-style: solid !important;
  border-color: #1d2433 !important;
  border-width: 2px 2px 0 0 !important;
  box-sizing: border-box !important;
  transform: rotate(45deg) !important;
}}
.card-header-row {{
  align-self: stretch !important;
  justify-content: center !important;
  align-items: center !important;
  margin: 0 !important;
  padding: 0 !important;
  width: auto !important;
  height: auto !important;
  max-height: none !important;
}}
.td-card-body {{
  flex: 0 0 {DRAWER_WIDTH}px !important;
  width: {DRAWER_WIDTH}px !important;
  max-width: calc(100vw - {RAIL_TAB_WIDTH}px) !important;
  min-width: 0 !important;
  height: auto !important;
  align-self: stretch !important;
  overflow-y: auto !important;
  background: #fff;
  border: 1px solid #d8dde6;
  border-left: 0;
  padding: 0.75rem;
  box-shadow: 6px 0 16px rgba(0, 0, 0, 0.12);
}}
""" + FOCUS_CSS


DRAWER_TITLE_CSS = """
:host {
  writing-mode: vertical-rl;
  transform: rotate(180deg);
  align-self: center !important;
  font-size: 1rem;
  font-weight: 600;
  white-space: nowrap;
  margin: 0 !important;
  padding: 0 !important;
}
"""


def _json_dumps(value: Any) -> str:
    return json.dumps(value, indent=2, sort_keys=False)


def _json_loads_maybe(raw: str, default: Any) -> Any:
    raw = (raw or '').strip()
    if not raw:
        return deepcopy(default)
    return json.loads(raw)


def _tags_to_text(tags: Any) -> str:
    if not isinstance(tags, dict):
        return ''
    lines = []
    for k, v in tags.items():
        lines.append(f"{k}={v}")
    return '\n'.join(lines)


def _tags_from_text(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in (text or '').splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        if '=' in line:
            k, v = line.split('=', 1)
        elif ':' in line:
            k, v = line.split(':', 1)
        else:
            k, v = line, ''
        k = k.strip(); v = v.strip()
        if k:
            out[k] = v
    return out


class PublishConflict(Exception):
    """Raised inside a state mutation when publishing would overwrite a change."""


def drawer_title(text: str) -> pn.pane.HTML:
    """A vertical tab label that reads bottom-to-top."""

    return pn.pane.HTML(
        f"<span>{html.escape(text)}</span>",
        css_classes=["td-drawer-title"],
        stylesheets=[DRAWER_TITLE_CSS],
        margin=0,
    )


@contextmanager
def pending_button_guard(button: Any, *, busy_label: str | None = None):
    """Disable a button during an action and restore its original state.

    Yields ``True`` when the button is already guarded against duplicate
    submission, ``False`` when this caller owns the pending action.
    """

    if button is None:
        yield False
        return
    if bool(getattr(button, "disabled", False)) and bool(getattr(button, "_td_pending", False)):
        yield True
        return
    prev_disabled = bool(getattr(button, "disabled", False))
    prev_name = getattr(button, "name", None)
    prev_label = getattr(button, "label", None)
    setattr(button, "_td_pending", True)
    try:
        button.disabled = True
        if busy_label:
            if hasattr(button, "name") and prev_name is not None:
                button.name = busy_label
            if hasattr(button, "label") and prev_label is not None:
                button.label = busy_label
        yield False
    finally:
        if hasattr(button, "name") and prev_name is not None:
            button.name = prev_name
        if hasattr(button, "label") and prev_label is not None:
            button.label = prev_label
        button.disabled = prev_disabled
        setattr(button, "_td_pending", False)


class WorkspaceCommonMixin:
    """Workspace mixin: common helpers and callbacks."""

    def _current_validated_session(self):
        """Return current session revalidated against auth store, or None."""
        return validate_live_session(
            getattr(self, "session", None), getattr(self, "auth_store", None)
        )

    def _sync_validated_session(
        self, current: Any, *, refresh_cache: bool = False
    ) -> None:
        """Keep session identity in sync with DB; optionally refresh the cache.

        Cache hits during live-update authorization must not extend the TTL,
        otherwise frequent updates would postpone DB revalidation indefinitely.
        """

        session = getattr(self, "session", None)
        if (
            str(getattr(session, "role", "")) != current.role
            or str(getattr(session, "email", "")) != current.email
            or int(getattr(session, "session_version", 0)) != current.session_version
        ):
            self.session = current
        validator = getattr(self, "_live_validator", None)
        if validator is not None and refresh_cache:
            validator.record(current)

    def _invalidate_live_session(self) -> None:
        """Stop live updates and clear session-local state on revocation."""

        self._session_invalidated = True
        cancel_probes = getattr(self, "_invalidate_dataset_probes", None)
        if callable(cancel_probes):
            cancel_probes()
        validator = getattr(self, "_live_validator", None)
        if validator is not None:
            validator.invalidate()
        broker = getattr(self, "_broker", None)
        if broker is not None:
            broker.unregister(self)
        for field in (
            "_drafts",
            "_draft_baselines",
            "_dataset_sync_pending",
            "_dataset_export_pending",
        ):
            container = getattr(self, field, None)
            if isinstance(container, (dict, set)):
                container.clear()
        for field in (
            "_pending_publish",
            "_figure_delete_confirm_id",
            "_legend_delete_confirm_id",
            "_dataset_delete_confirm_id",
        ):
            if hasattr(self, field):
                setattr(self, field, None)
        self._clear_notice()
        self._view.objects = [
            pn.Column(
                pn.pane.Markdown("# Transducer dashboard"),
                pn.pane.HTML(
                    "<p>Your session is no longer valid. "
                    f'<a href="{LOGIN_ROUTE.lstrip("/")}">Sign in again</a>.</p>'
                ),
            )
        ]

    def _require_active_session(self, *, action: str = "continue") -> bool:
        """Revalidate session before sensitive Panel mutations/actions.

        Returns True when action may proceed. On invalidation, drops the live
        subscription and replaces the view with a sign-in prompt. When no auth
        store is configured (e.g. tests/legacy wiring), the existing session is
        accepted.
        """
        if getattr(self, "_session_invalidated", False):
            return False
        auth_store = getattr(self, "auth_store", None)
        if auth_store is None:
            return True
        current = self._current_validated_session()
        if current is None:
            self._invalidate_live_session()
            return False
        self._sync_validated_session(current, refresh_cache=True)
        return True

    def authorize_live_update(self) -> bool:
        """Revalidate a long-lived websocket session on a bounded interval.

        Used by ``ChangeBroker`` before queuing/flushing remote changes and by
        the Panel document periodic callback. Fails closed on revocation or
        auth-store errors.
        """

        if getattr(self, "_session_invalidated", False):
            return False
        validator = getattr(self, "_live_validator", None)
        if validator is None:
            return self._require_active_session(action="receive live updates")
        current = validator.check(getattr(self, "session", None))
        if current is None:
            self._invalidate_live_session()
            return False
        self._sync_validated_session(current)
        return True

    def _refresh_live_session(self) -> bool:
        """Periodic websocket revalidation (no DB hit within the TTL)."""

        return self.authorize_live_update()

    def _periodic_live_revalidation(self) -> None:
        """Document periodic-callback wrapper with the expected None return."""

        self._refresh_live_session()

    def _notify(self, message: str, *, error: bool = False) -> None:
        # The sequence number restarts the CSS fade when the same message is
        # shown again before the pane's value would otherwise be unchanged.
        seq = self._view_state.notice.next()
        banner = ui.banner(message, kind="error" if error else "info")
        self.notice.object = banner.replace("<div ", f'<div data-seq="{seq}" ', 1)
        self.notice.visible = True


    def _show_notice(self, message: str, level: str = "error") -> None:
        """Show an inline notice near the affected workflow."""
        self._notify(message, error=str(level).lower() == "error")


    def _clear_notice(self) -> None:
        self.notice.object = ""
        self.notice.visible = False


    def _recover(
        self,
        message: str,
        *,
        exc: BaseException | None = None,
        reload: bool | None = None,
    ) -> None:
        """Show a scoped error without losing selection, drafts, or other cards.

        A full state reload is reserved for true state conflicts/corruption
        (``StateError`` or explicit ``reload=True``). Ordinary domain errors
        keep all unaffected workspace context; selections are adjusted only if
        the selected object no longer exists.
        """

        should_reload = isinstance(exc, StateError) if reload is None else reload
        if should_reload:
            previous = self._selected_scene_id
            self._state = self.store.load()
            self._selected_scene_id = self._resolve_scene(previous)
            self._selected_figure_id = None
            self._selected_legend_id = None
            self._delete_confirm = False
            self._notify(message, error=True)
            self.refresh()
            return

        selection_changed = False
        if (
            self._selected_scene_id is not None
            and scenes.find_scene(self._state, self._selected_scene_id) is None
        ):
            self._selected_scene_id = self._resolve_scene(None)
            self._selected_figure_id = None
            self._selected_legend_id = None
            selection_changed = True
        if (
            self._selected_dataset_id is not None
            and datasets.find_dataset(self._state, self._selected_dataset_id) is None
        ):
            self._selected_dataset_id = None
            selection_changed = True
        self._notify(message, error=True)
        if selection_changed:
            self.refresh()


    def _publish_change(self, event: ChangeEvent) -> None:
        if self._broker is not None:
            self._broker.publish(event, origin=self)


    def _schedule_document(self, callback: Any) -> None:
        if self._document is None:
            callback()
            return
        try:
            self._document.add_next_tick_callback(callback)
        except Exception:
            # The session may have gone away between delivery and the follow-up
            # chart load. A reconnect rebuilds from state.
            return


    def _render_header(self) -> pn.Row:
        label = html.escape(getattr(self.session, "email", self.session.label))
        scene = (
            scenes.find_scene(self._state, self._selected_scene_id)
            if self._selected_scene_id is not None
            else None
        )
        if self._selected_page == PAGE_DATASETS:
            summary = (
                f"<strong>Datasets</strong> "
                f'<span class="td-muted" style="{MUTED_STYLE}">· define data subsets</span>'
            )
        elif scene is None:
            summary = f'<span class="td-muted" style="{MUTED_STYLE}">No scene selected</span>'
        else:
            count = len(scene["figures"])
            legend_count = len(scene.get("legends", []))
            summary = (
                f"<strong>{html.escape(scene['name'])}</strong> "
                f'<span class="td-muted" style="{MUTED_STYLE}">· {count} '
                f"figure{'s' if count != 1 else ''}"
            )
            if legend_count:
                summary += f" · {legend_count} legend{'s' if legend_count != 1 else ''}"
            summary += "</span>"

        page_options = PAGE_OPTIONS_OWNER if self._is_owner() else PAGE_OPTIONS
        page_value = (
            self._selected_page if self._selected_page in page_options.values() else PAGE_DASHBOARDS
        )
        center_html = f'<div class="td-header-center" style="{HEADER_CENTER_STYLE}">{summary}</div>'
        csrf_token = html.escape(pn.state.cookies.get(CSRF_COOKIE_NAME, ""))
        # Relative action resolves under the app root_path (/dashboard/ in prod).
        logout_action = LOGOUT_ROUTE.lstrip("/")
        right_html = (
            f'<div class="td-header-right" style="{HEADER_RIGHT_STYLE}">'
            f'<span class="td-muted" style="{MUTED_STYLE}">'
            f"Signed in as {label}</span>"
            f'<form method="post" action="{logout_action}" style="margin:0">'
            f'<input type="hidden" name="{CSRF_FORM_FIELD}" value="{csrf_token}">'
            '<button type="submit" aria-label="Sign out" title="Sign out">Sign out</button></form>'
            "</div>"
        )

        # Reuse the persistent header subtree (and page_selector widget) so
        # _view.objects swaps never release and re-create its Bokeh model.
        if (
            self.header is None
            or self.header_bar is None
            or self.page_selector is None
            or self.header_center is None
            or self.header_right is None
        ):
            self.page_selector = pn.widgets.Select(
                name="Page",
                options=page_options,
                value=page_value,
                width=160,
                margin=0,
                sizing_mode="fixed",
            )
            self.page_selector.param.watch(self._on_page_change, "value")

            left = pn.Row(
                self.page_selector,
                sizing_mode="fixed",
                width=220,
                margin=0,
                styles={"justify-self": "start", "align-items": "center"},
            )
            center = pn.pane.HTML(
                center_html,
                sizing_mode="stretch_width",
                margin=0,
            )
            right = pn.pane.HTML(
                right_html,
                sizing_mode="stretch_width",
                margin=0,
            )
            header_bar = pn.Row(
                left,
                center,
                right,
                css_classes=["td-header-bar"],
                stylesheets=[RESPONSIVE_CSS],
                height=HEADER_HEIGHT,
                sizing_mode="stretch_width",
                margin=0,
                styles={
                    "position": "fixed",
                    "top": "0",
                    "left": "0",
                    "right": "0",
                    "width": "100vw",
                    "box-sizing": "border-box",
                    "z-index": "5000",
                    "display": "grid",
                    "grid-template-columns": "1fr auto 1fr",
                    "align-items": "center",
                    "gap": "1rem",
                    "background": "#fff",
                    "border-bottom": "1px solid #d8dde6",
                    "padding": "0.65rem 1rem",
                },
            )
            # Flow placeholder so content starts below fixed header.
            self.header = pn.Column(
                header_bar,
                pn.Spacer(height=HEADER_HEIGHT, sizing_mode="stretch_width", margin=0),
                sizing_mode="stretch_width",
                height=HEADER_HEIGHT,
                margin=0,
            )
            self.header_bar = header_bar
            self.header_left = left
            self.header_center = center
            self.header_right = right
            return self.header

        if self.page_selector.options != page_options:
            self.page_selector.options = page_options
        if self.page_selector.value != page_value:
            # _on_page_change returns early because value == _selected_page.
            self.page_selector.value = page_value
        if self.header_center.object != center_html:
            self.header_center.object = center_html
        if self.header_right.object != right_html:
            self.header_right.object = right_html
        return self.header


    def _on_page_change(self, event: Any) -> None:
        page = event.new
        if page not in PAGES or page == self._selected_page:
            return
        previous_page = self._selected_page
        # Invalidate any in-flight dataset probes before replacing their widgets.
        bump_epoch = getattr(self, "_bump_dataset_render_epoch", None)
        if callable(bump_epoch):
            bump_epoch()
        self._selected_page = page
        self._cancel_pending_publish()
        self._ds_close_instance_modal()
        self._delete_confirm = False
        self._dataset_delete_confirm_id = None
        self._clear_notice()
        try:
            # Swap the visible view first; persist only after it succeeds so a
            # failed render never strands the dropdown against the old canvas.
            self.refresh()
        except Exception as exc:
            self._selected_page = previous_page
            if self.page_selector is not None:
                self.page_selector.value = previous_page
            label = PAGE_LABELS.get(page, page)
            self._notify(
                f"Could not open {label}: {safe_error_text(exc, service='dashboard')}",
                error=True,
            )
            try:
                self.refresh()
            except Exception:
                # Keep the error banner visible even if rollback rendering fails.
                pass
            return
        self._save_ui()


    @contextmanager
    def _pending_button(self, button: Any, *, busy_label: str | None = None):
        with pending_button_guard(button, busy_label=busy_label) as already:
            yield already


    @staticmethod
    def _template_setting_widget(field: dict[str, Any], value: Any) -> Any:
        """Build one control for a template's declared setting field."""

        default = field.get("default")
        options = field.get("options") or []
        if options:
            option_map = {str(option): option for option in options}
            current = value if value in option_map.values() else default
            if current not in option_map.values():
                current = next(iter(option_map.values()))
            widget: Any = pn.widgets.Select(
                label=field["label"],
                options=option_map,
                value=current,
                sizing_mode="stretch_width",
            )
        elif isinstance(default, bool):
            current = value if isinstance(value, bool) else default
            widget = pn.widgets.Checkbox(
                label=field["label"],
                value=bool(current),
                sizing_mode="stretch_width",
            )
        elif isinstance(default, (int, float)) and not isinstance(default, bool):
            current = value if isinstance(value, (int, float)) else default
            widget = pn.widgets.FloatInput(
                label=field["label"],
                value=float(current),
                sizing_mode="stretch_width",
            )
        else:
            widget = pn.widgets.TextInput(
                label=field["label"],
                value="" if value is None else str(value),
                sizing_mode="stretch_width",
            )
        if field["description"]:
            widget.description = field["description"]
        return widget


    @staticmethod
    def _settings_heading(label: str) -> pn.pane.HTML:
        return pn.pane.HTML(
            f'<p style="margin:0.5rem 0 0.25rem;font-weight:600;'
            f'color:#1d2433;">{html.escape(label)}</p>'
        )


    @staticmethod
    def _option_value(options: dict[str, str], value: str) -> str:
        """Return a stored value that is still offered, or the first option."""

        return value if value in options.values() else next(iter(options.values()))


    @staticmethod
    def _option_map(rows: list[tuple[str, str]]) -> dict[str, str]:
        """Build ``{label: value}`` options, which is what Panel's Select expects.

        A list of ``(label, value)`` tuples is *not* treated as label/value pairs
        by Panel: the values become the tuples themselves and the value is reset
        to ``None`` on first render. Suffix duplicate labels so every option stays
        addressable.
        """

        options: dict[str, str] = {}
        for label, value in rows:
            candidate = label
            suffix = 2
            while candidate in options:
                candidate = f"{label} ({suffix})"
                suffix += 1
            options[candidate] = value
        return options
