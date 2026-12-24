"""Shared UI tokens and small presentation helpers for the dashboard.

These helpers keep non-canvas pages visually consistent without introducing a
frontend build system. They return plain strings/styles used by Panel widgets.
"""

from __future__ import annotations

import html
from typing import Any

# -- spacing / layout ---------------------------------------------------------
SPACE_XS = "0.25rem"
SPACE_SM = "0.5rem"
SPACE_MD = "0.75rem"
SPACE_LG = "1rem"
SPACE_XL = "1.25rem"

RADIUS_SM = "0.35rem"
RADIUS_MD = "0.5rem"
RADIUS_PILL = "999px"
BORDER = "1px solid #d8dde6"
BORDER_SUBTLE = "1px solid #eef1f5"

# -- typography ---------------------------------------------------------------
FONT_SIZE_SM = "0.85rem"
FONT_SIZE_MD = "0.95rem"
FONT_SIZE_LG = "1.1rem"
FONT_WEIGHT_LABEL = "600"

# -- neutral palette ----------------------------------------------------------
COLOR_TEXT = "#1d2433"
COLOR_MUTED = "#5b6472"
COLOR_FOCUS = "#1f6feb"
COLOR_SURFACE = "#ffffff"
COLOR_SURFACE_ALT = "#fbfcfe"
COLOR_BORDER = "#d8dde6"
COLOR_BORDER_SUBTLE = "#eef1f5"
COLOR_EMPTY_BG = "#ffffff"

# -- semantic status colors (text + soft background/border) -------------------
STATUS_STYLES: dict[str, dict[str, str]] = {
    "healthy": {"label": "Healthy", "color": "#1a7f37", "bg": "#ecf8ef", "border": "#b7dfc3"},
    "failed": {"label": "Failed", "color": "#b42318", "bg": "#fdeceb", "border": "#f3c7c3"},
    "not_checked": {
        "label": "Not checked",
        "color": "#5b6472",
        "bg": "#f3f5f8",
        "border": "#d8dde6",
    },
    "missing_credentials": {
        "label": "Missing credentials",
        "color": "#9a6700",
        "bg": "#fff8e6",
        "border": "#ead8a3",
    },
    "disabled": {"label": "Disabled", "color": "#5b6472", "bg": "#f3f5f8", "border": "#d8dde6"},
}

# Button hierarchy mapping for Panel widgets.
BUTTON_PRIMARY = "primary"
BUTTON_SECONDARY = "default"
BUTTON_DANGER = "danger"
BUTTON_QUIET = "light"  # for inline row-name actions; not a primary CTA

# Visible keyboard focus hook applied to shell, drawers, tables, modals, and canvas.
FOCUS_CSS = f"""
.bk-btn:focus-visible,
button:focus-visible,
input:focus-visible,
select:focus-visible,
textarea:focus-visible,
[tabindex]:focus-visible {{
  outline: 3px solid {COLOR_FOCUS} !important;
  outline-offset: 2px !important;
  box-shadow: 0 0 0 2px #fff !important;
}}
"""


def muted_text(text: str, *, tag: str = "div") -> str:
    """Render muted secondary text."""

    return f"<{tag} class='td-muted' style='color:{COLOR_MUTED};'>{html.escape(str(text))}</{tag}>"


def status_pill(status: str, *, text: str | None = None) -> str:
    """Render a semantic status pill with a visible text label.

    ``status`` is a semantic key (e.g. ``healthy``). ``text`` defaults to the
    canonical label for that status but can be overridden for context-specific
    wording while keeping the same semantic styling.
    """

    key = str(status or "").strip().lower().replace(" ", "_").replace("-", "_")
    style = STATUS_STYLES.get(key, STATUS_STYLES["not_checked"])
    label = style["label"] if text is None else str(text)
    return (
        "<span class='td-pill' "
        f"style='display:inline-block;padding:0.15rem 0.55rem;border-radius:{RADIUS_PILL};"
        f"font-size:{FONT_SIZE_SM};font-weight:{FONT_WEIGHT_LABEL};line-height:1.4;"
        f"color:{style['color']};background:{style['bg']};border:1px solid {style['border']};"
        "white-space:nowrap;'>"
        f"{html.escape(label)}</span>"
    )


def connection_status_kind(last_ok: Any) -> str:
    """Map a connection-check result to a semantic status key."""

    if last_ok is True:
        return "healthy"
    if last_ok is False:
        return "failed"
    return "not_checked"


def connection_status_label(last_ok: Any) -> str:
    """Human label for a connection-check result."""

    if last_ok is True:
        return "healthy"
    if last_ok is False:
        return "failed"
    return "not checked"


def banner(message: str, *, kind: str = "info") -> str:
    """Render an inline info/error banner with text (not color-only)."""

    is_error = str(kind).lower() == "error"
    fg = "#b42318" if is_error else COLOR_MUTED
    bg = "#fdeceb" if is_error else "#f3f5f8"
    border = "#f3c7c3" if is_error else COLOR_BORDER
    label = "Error" if is_error else "Info"
    return (
        f"<div class='td-banner td-banner-{('error' if is_error else 'info')}' "
        f"style='margin:{SPACE_XS} 0;padding:{SPACE_SM} {SPACE_MD};border-radius:{RADIUS_SM};"
        f"color:{fg};background:{bg};border:1px solid {border};'>"
        f"<strong>{label}:</strong> {html.escape(str(message))}</div>"
    )


def empty_state(message: str) -> str:
    """Render a consistent empty-state block."""

    return (
        "<div class='td-empty' "
        f"style='padding:{SPACE_LG};border:1px dashed #b8c0cc;border-radius:{RADIUS_SM};"
        f"color:{COLOR_MUTED};background:{COLOR_EMPTY_BG};'>{html.escape(str(message))}</div>"
    )


def page_header(title: str, subtitle: str = "") -> str:
    """Render a consistent page title/subtitle block."""

    sub = (
        f"<p class='td-muted' style='margin:{SPACE_XS} 0 0 0;color:{COLOR_MUTED};'>"
        f"{html.escape(str(subtitle))}</p>"
        if subtitle
        else ""
    )
    return (
        f"<div class='td-page-header' style='margin:0;'>"
        f"<h2 style='margin:0;color:{COLOR_TEXT};font-size:{FONT_SIZE_LG};'>{html.escape(str(title))}</h2>"
        f"{sub}</div>"
    )


def section_title(title: str, subtitle: str = "") -> str:
    """Render a consistent section/card header block."""

    sub = (
        f"<p class='td-muted' style='margin:{SPACE_XS} 0 {SPACE_SM} 0;color:{COLOR_MUTED};'>"
        f"{html.escape(str(subtitle))}</p>"
        if subtitle
        else ""
    )
    return (
        f"<div class='td-section-header'>"
        f"<h3 style='margin:0 0 {SPACE_XS} 0;color:{COLOR_TEXT};'>{html.escape(str(title))}</h3>"
        f"{sub}</div>"
    )


def field_label(label: str, *, required: bool = False, help_text: str = "") -> str:
    """Render a field label with optional required marker and help text."""

    req = (
        f" <span aria-label='required' style='color:#b42318;'>*</span>" if required else ""
    )
    help_html = (
        f"<div class='td-muted' style='margin-top:{SPACE_XS};color:{COLOR_MUTED};font-size:{FONT_SIZE_SM};'>"
        f"{html.escape(str(help_text))}</div>"
        if help_text
        else ""
    )
    return (
        f"<div style='margin:0 0 {SPACE_XS} 0;font-weight:{FONT_WEIGHT_LABEL};color:{COLOR_TEXT};'>"
        f"{html.escape(str(label))}{req}</div>{help_html}"
    )


def table_header_styles() -> dict[str, str]:
    return {
        "padding": f"{SPACE_SM} {SPACE_XS}",
        "border-bottom": BORDER,
        "align-items": "center",
        "gap": SPACE_MD,
        "position": "sticky",
        "top": "0",
        "background": COLOR_SURFACE,
        "z-index": "2",
    }


def table_row_styles() -> dict[str, str]:
    return {
        "padding": "0.55rem 0.25rem",
        "border-bottom": BORDER_SUBTLE,
        "align-items": "center",
        "gap": SPACE_MD,
    }
