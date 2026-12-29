# 054 - Replace custom tool selector with native Panel SpeedDial

- Status: closed
- Priority: medium
- Owner: unassigned
- Related: `docs/dashboard-panel-design.md`, `docs/dashboard.md`, `dashboard/transducer_dashboard/workspace_scenes.py`, `dashboard/transducer_dashboard/workspace_common.py`, `dashboard/transducer_dashboard/workspace.py`, `dashboard/tests/test_dashboard_workspace.py`, `dashboard/tests/test_dashboard_accessibility.py`

## Problem

The Dashboards canvas tool selector (`_build_tool_dial`, `dashboard/transducer_dashboard/workspace_scenes.py:803-847`) is a hand-built `pn.Column` containing `self.tool_button` plus a `self.tool_options` `pn.Column` of three `pn.widgets.Button`s (`self.tool_buttons`). It requires bespoke open/close state (`self._dial_open`, `_on_tool_button_click`, `_on_tool_select`, `SelectionState.dial_open`), custom CSS (`SPEEDDIAL_CSS`, `workspace_common.py:259-291`), and manual visibility toggling, and it does not behave like a standard speed dial (hover to open in draw modes, click-only to open in Lock).

The original design doc (`docs/dashboard-panel-design.md:472-496`) cited `pn.widgets.SpeedDial`, which does not exist in Panel 1.10 (`AttributeError`). The actual native widget shipped by Panel 1.10 / `panel-material-ui` 0.16.7 is `pn.ui.SpeedDial` (also `pn.ui.widgets.SpeedDial`, `panel_material_ui.widgets.menus.SpeedDial`).

Verified live in headless Chrome against `create_app` (Panel 1.10 / `panel-material-ui` 0.16.7 / MUI v7, real login and production CSP from `app.py`):

- `pn.ui.SpeedDial` bundles (`/static/extensions/panel-material-ui/...`) and its `material-icons` / `roboto` fonts load same-origin from the app server with **zero external network requests**, **zero HTTP >=400 responses**, and **zero uncaught JS exceptions** under the existing `CSP_PANEL` (`app.py:42-66`; `'unsafe-eval'` is already present, so `CustomJS`/`jscallback` works). No `app.py` CSP change is required. (~1.4 MB local MUI/React bundle loads on Dashboards only.)
- `dial.items` entries are dicts `{"label": ..., "icon": ..., "tool": ...}`; item index `0` sits immediately above the main FAB for `direction="up"`. Material icon ligatures render for `"lock"`, `"insert_chart"`, `"list"`. (FontAwesome names such as `"chart-line"` in `TOOL_OPTIONS` at `workspace_common.py:294-298` render as literal text in Material's icon font — do not pass `"chart-line"` as an item `icon`.)
- `dial.color` `"warning"` applies MUI class `MuiFab-warning` (`rgb(237, 108, 2)`) to the main FAB and `"primary"` applies `MuiFab-primary` (`rgb(25, 118, 210)`).
- `dial.on_click(cb)` passes the full Python item dict (`value["tool"]` works) and auto-sets `dial.active` (index) and `dial.value` (dict) via `_process_click`/`MenuBase`. `active` is not rendered visually by `SpeedDial.jsx` (main FAB icon stays `icon` or the default `+`/`×` `MuiSpeedDialIcon`).
- `label` sets the main FAB `aria-label` (plus native `aria-haspopup="true"`, `aria-expanded`, `aria-controls`). `persistent_tooltips=True` renders inline `.MuiSpeedDialAction-staticTooltipLabel` badges when open and gives each `button[role="menuitem"]` an accessible name (`"Lock"`, `"Figure"`, `"Legend"`) via `aria-labelledby`.
- `dial.disabled = True` disables both hover and click opening of the FAB (verified).
- Native MUI open/close behavior: opens on hover, click, and main-FAB focus; closes on mouse-leave, `Escape` (and refocuses the FAB), or clicking the main FAB while open. `pn.ui.SpeedDial` has **no `open` parameter** and does not auto-close when an action is selected. Keyboard `ArrowUp` from the FAB opens and focuses an action; `Enter` on a focused FAB fires native click.
- Lock click-only behavior is **not** natively configurable from Python (`pn.ui.SpeedDial` forwards `FabProps` (`color`, `disabled`, `size`) but not `disableHoverListener`/`disableFocusListener`), and MUI's open-on-focus comes from React `onFocus` (`focusin`) and open-on-hover from `onMouseOver`/`onPointerOver`.
  - Capture listeners on `window` are unreliable here because Bokeh nests shadow roots (events retarget at `window`, `mouseover` does not cross shadow boundaries as expected). Listeners attached in the capture phase directly to the SpeedDial's shadow root (`ReactComponent` `ShadowRoot`) work reliably and see unretargeted `e.target`.
  - `focusin` must be blocked **only when `e.target` is the main FAB**, never on action buttons. MUI `SpeedDial` `onBlur` schedules a `0 ms` close timer that descendant `onFocus` cancels via `clearTimeout`; blocking action `focusin` closes the dial before an action click lands (verified). Blocking main-FAB `focusin` also prevents `Escape`'s refocus from re-opening the menu (verified).
  - Bokeh `jscallback` pitfalls verified from `panel/links.py` and live runs:
    - Pass JS **strings**, never `CustomJS` instances (`jscallback` stringifies non-string values into `try { CustomJS(...) } catch(err) { console.log(err) }` -> `SyntaxError`).
    - Use dotted model path `"data.color"` (`ReactComponent` stores widget params on `model.data`). Plain `"color"` does not resolve on `ReactComponent` and is silently skipped.
    - Register `jscallback` during `_build_tool_dial` (before `get_root()` runs).
    - Bokeh compiles JS callbacks inside a `'use strict'` function body: use comment-free JS or `/* ... */` only — `//` line comments cause `SyntaxError: Unexpected token ')'`.
  - A one-time shadow-root capture guard with `MutationObserver` attachment survived Dashboards -> Datasets -> Dashboards page switches while locked (guard stayed active on the re-mounted shadow root even though `color` did not change again on remount).

## Goal

Replace the custom button column with a native `pn.ui.SpeedDial` fixed to the bottom-right of the Dashboards canvas. In `lock` mode the FAB uses `color="warning"` and opens only on click (not hover or focus); in `figure` and `legend` modes the FAB uses `color="primary"` and opens on hover (and click). Preserve tool semantics, lock guards, grid sync, session-local tool default (`"figure"`), no-scene disabled state, and accessibility.

## Scope

- Rewrite `_build_tool_dial` (`workspace_scenes.py:803-847`) and `_refresh_tool` (`:886-896`) around `self.dial = pn.ui.SpeedDial(...)` and remove `_on_tool_button_click`/`_on_tool_select` and the `tool_button`/`tool_buttons`/`tool_options` button-column structure.
  - `items` order: `Lock` (index 0, adjacent to FAB), `Figure` (index 1), `Legend` (index 2), e.g.:
    `{"label": "Lock", "icon": "lock", "tool": "lock"}`, `{"label": "Figure", "icon": "insert_chart", "tool": "figure"}`, `{"label": "Legend", "icon": "list", "tool": "legend"}`.
    Use Material icon names (`lock`, `insert_chart`, `list` — or explicit inline `<svg>` strings if a chart-line icon is preferred over `insert_chart`); do not use `"chart-line"`. Keep a small mapping/index helper (`tool` -> item index) so `_refresh_tool` can sync `dial.active` if desired.
  - Parameters: `direction="up"`, `size="medium"`, `color="primary"` initially, `label="Canvas tool"` (or active-tool-aware label such as `"Canvas tool: Figure"` — keep stable and descriptive), `margin=0`, `persistent_tooltips=True`. Leave `icon` unset unless an active-tool icon on the FAB is explicitly chosen (note `open_icon` is ignored by MUI when `icon` is set; default `+`/`×` rotation is fine).
  - Keep `dial.on_click` selection handling: validate `isinstance(value, dict)` and `value.get("tool") in TOOL_OPTIONS`, ignore when `self._selected_scene_id is None`, otherwise call `self.set_tool(tool)` (`workspace_scenes.py:861-874`).
  - Keep `set_tool` / `set_locked` public behavior unchanged: `set_tool` still validates `tool`, sets `_tool` and `_locked = tool == "lock"`, syncs `self._grid.tool` / `self._grid.locked` when `_grid` is not None, calls `set_locked` on all `_figure_cards` and `_legend_cards`, and calls `_refresh_tool()`. `set_locked(True)` still selects `"lock"`; `set_locked(False)` from `"lock"` still selects `"figure"`. Tool remains session-local (`"figure"` default on page load/reload).
  - Remove `self._dial_open = False` in `set_tool` (`:866`) or leave `_dial_open` unused/deprecated cleanly (remove `dial_open` from `SelectionState` (`workspace_state.py:49`) if nothing else references it — grep found references only in `workspace.py:221`, `workspace_state.py:49`, `workspace_scenes.py`, and dial tests). Do **not** assign `dial.open = False` (`open` is not a parameter and raises on param assignment).
  - Document native MUI close behavior (closes on mouse-leave, Escape, or main-FAB click; selecting an action in hover mode leaves the MUI menu open until pointer leaves, which matches native `SpeedDial`). Do not add custom DOM-click workarounds to force-close on select.
  - `_refresh_tool` updates `self.dial` properties:
    - `self.dial.disabled = self._selected_scene_id is None`
    - `self.dial.color = "warning" if self._locked else "primary"`
    - Keep `self.dial.active` consistent with `_tool` index (only assign when changed, so there are no redundant param events). Note `disabled=True` already blocks both hover and click in MUI.
  - `lock_control` alias (`workspace.py:377-379`) and attribute declarations (`workspace.py:299-303`, plus `SPEEDDIAL_CSS` import/`__all__` at `workspace.py:74,143`): update or remove obsolete `tool_button`/`tool_buttons`/`tool_options`/`lock_control` attributes and type annotations consistently, updating all tests that referenced them. Keep `self.tool_dial` as the container added to `self._view.objects` on Dashboards only (`workspace.py:621-622`), built once in `__init__` and refreshed via `_refresh_tool()` in `_render` (`:612`).
- Positioning and styling:
  - Update `SPEEDDIAL_CSS` (`workspace_common.py:259-291`) (or a replacement stylesheet assigned on `self.tool_dial`) so the wrapper stays `position: fixed; right: 1rem; bottom: 1rem; z-index: 9000` and sizes to the native dial rather than `max-content` button rows. Verified wrapper CSS on a `pn.Column(self.dial, css_classes=["td-speeddial"], stylesheets=[SPEED_DIAL_CSS, FOCUS_CSS], margin=0)`:
    ```css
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
    ```
    (`width: 64px` with `overflow: visible` and `height: auto` gives a 48x48 MUI medium FAB centered at `(1344, 860)` on a `1400x900` viewport, clear of the notice banner at `right: 7.5rem` in `NOTICE_CSS`, `workspace_common.py:231-255`, and allows action buttons/tooltips to overflow above the FAB without clipping.) Keep `FOCUS_CSS` and clean up dead `.td-speeddial-options` / `.td-speeddial-main` rules.
- Lock-mode click-only guard (client-side):
  - Install via `self.dial.jscallback(**{"data.color": GUARD_JS})` inside `_build_tool_dial` using a **plain string** `GUARD_JS` (comment-free or `/* */` comments only) so it is registered before `get_root()` and fires on the first `color` change into lock (`"primary"` -> `"warning"`). Because `locked`/`tool` are session-ephemeral and always start unlocked/`primary`, lock cannot be entered before the first `color` change; once installed, the guard persists on `window` and observes DOM/shadow-root mutations so it covers all current and future SpeedDial shadow roots (including page-switch remounts where `color` stays `"warning"`).
  - Verified guard logic (reference implementation — keep semantics identical if refactored):
    - One-time guard flag on `window` (e.g. `window.__tdDialGuardStarted`) to prevent duplicate installers/observers.
    - `attachSr(sr)` marks each `ShadowRoot` once (e.g. `sr.__tdDialGuardSr`) and adds **capture** listeners on that shadow root for `mouseover`, `pointerover`, and `focusin`.
    - In the handler, find `fab = sr.querySelector('.MuiSpeedDial-fab')` and return immediately unless `fab` exists and has class `MuiFab-warning` (lock color; this makes the guard inert in `primary`/figure/legend mode without needing to sync JS state on tool change).
      - For `focusin`: `if (e.target === fab) e.stopPropagation();` — never stop `focusin` on action buttons or other nodes.
      - For `mouseover`/`pointerover`: `var btn = e.target && e.target.closest ? e.target.closest('button') : null; if (!btn || btn === fab) e.stopPropagation();` — blocks hover on the main FAB (and non-button root gaps inside the dial while closed) while letting hover events on action buttons pass through so hovering an open lock menu does not close it.
    - `scan(root)` walks elements and recurses into `el.shadowRoot`, calling `attachSr` on shadow roots; attach a `MutationObserver` (`{childList: true, subtree: true}`) to `document.documentElement` and to discovered shadow roots (each observed once) that re-runs `scan` (optionally microtask-coalesced), and call `scan(document)` once immediately on install.
- Accessibility:
  - Main FAB has accessible name from `label` (`aria-label`), plus native `aria-haspopup="true"`, `aria-expanded`, and `aria-controls`.
  - Action buttons (`role="menuitem"`) have accessible names `"Lock"`, `"Figure"`, `"Legend"` via `label` + `persistent_tooltips=True` (`aria-labelledby`).
  - Keyboard support: Tab reaches the FAB; in hover modes focus/hover opens and `ArrowUp`/`ArrowDown` navigates actions and `Enter` selects; in lock mode FAB focus alone does not open, `Enter`/`Space` click opens, `ArrowUp` opens and focuses an action, action focus/arrow navigation works (guard never blocks action `focusin`), and `Escape` closes and returns focus to the FAB without re-opening. Verify `Enter`/`Space` activation in a live browser during implementation (Enter verified; Space uses native button click in MUI).
  - Main FAB `label` should remain descriptive of the control (e.g. `"Canvas tool"`); current tool is conveyed by item selection, color in lock mode, and optionally label text if chosen consistently in tests.
- Docs:
  - Update `docs/dashboard.md:509-529` to describe the native `pn.ui.SpeedDial` (bottom-right FAB, Lock/Figure/Legend actions above it, `primary` color + hover/click to open in Figure/Legend, `warning` color + click-only to open in Lock, disabled when no scene is selected, tool still session-local starting on Figure after reload, native close on mouse-leave/Escape/FAB click).
  - Update manual checklist item 6 (`docs/dashboard.md:919` area) and console/CSP checklist (`:943-965` area, noting local `panel-material-ui` bundle/font loads from `/static/extensions/panel-material-ui/` are expected same-origin requests, not external CDN calls).
  - Update `docs/dashboard-panel-design.md:472-496` to reference `pn.ui.SpeedDial` (not nonexistent `pn.widgets.SpeedDial`) and document the lock-only click/hover guard design.

## Non-goals

- No change to tool semantics: Lock still disables moving/resizing/painting/selection; Figure and Legend keep their existing paint/drag/create behaviors and placeholders (`workspace_scenes.py:861-883` and grid handling).
- No persistence of selected tool, lock state, or speed-dial open state across reloads (`_save_ui`/`UI_KEYS` unchanged).
- No change to `app.py` CSP headers, authentication, read/admin APIs, or `NOTICE_CSS` position.
- No custom active-tool icon on the FAB required (default MUI `+`/`×` icon is fine; `active` index alone does not change FAB icon).
- No new browser-automation dependency in CI; pytest unit tests run in CI and headless-Chrome verification is run and recorded during implementation.

## Design questions / assumptions

- **Tooltips:** `persistent_tooltips=True` was verified to render inline text labels next to each action when open and to supply accessible names via `aria-labelledby` without popper portals. If compact non-persistent tooltips are preferred, verify accessible names separately (check `SpeedDial.jsx` before switching, since `_item_keys` filters item props sent to JS to `label`, `icon`, `avatar`, `color`). Keeping `persistent_tooltips=True` is the verified default recommendation.
- **Main FAB label vs icon:** `label` sets `aria-label` on the FAB (it is not drawn as visible text on the FAB). Keep `label="Canvas tool"` (static) for a stable accessible name; do not rely on `active` to display a label/icon.
- **Closing after selecting an action from Lock:** native MUI behavior keeps the dial open after action click until mouse-leave/Escape/FAB click. That was verified and is acceptable (and expected native behavior). Do not try to set `dial.open = False` (parameter does not exist). If product later insists on auto-close on select, treat as a separate follow-up requiring a verified close mechanism (e.g. programmatic `Escape` keydown or FAB click via `CustomJS`) — out of scope here.
- **Lock guard trigger:** `"data.color"` `jscallback` is sufficient because entering lock always transitions `color` from `"primary"` to `"warning"` (lock is never restored on load), and once installed the guard lives on `window` + `MutationObserver`s for the page lifetime. Do not block `focusin` anywhere other than the main FAB, and do not attach the guard to `window` instead of shadow roots (both failed verification).

## Acceptance criteria

- [x] `self.tool_dial` contains a native `pn.ui.SpeedDial` (`self.dial`) as its dial widget, fixed at bottom-right (`position: fixed`, `right: 1rem`, `bottom: 1rem` in `tool_dial.stylesheets`), shown on the Dashboards page and absent from the DOM on other pages.
- [x] Dial items are Lock, Figure, Legend with Material-compatible icons (`lock`, `insert_chart`, `list` or valid inline SVG), labels `"Lock"` / `"Figure"` / `"Legend"`, `direction="up"`, `persistent_tooltips=True`, and accessible names on both the main FAB (`aria-label`) and each action button.
- [x] Tool starts as `"figure"` (`locked=False`) on session start and after full page reload; clicking **Legend** switches `shell.tool == "legend"`, clicking **Figure** switches to `"figure"`, and clicking **Lock** sets `shell.tool == "lock"`, `shell.locked is True`, `grid.tool == "lock"`, `grid.locked is True`, and locks figure/legend cards. `set_tool` and `set_locked` continue to work programmatically and unknown tool names still raise `ValueError`.
- [x] FAB color is `primary` (`MuiFab-primary`) in `figure` and `legend` modes and `warning` (`MuiFab-warning`) in `lock` mode, both in Python (`dial.color`) and in the rendered DOM.
- [x] In `figure` and `legend` modes, hovering the main FAB with the mouse opens the speed dial actions without clicking, and hovering the FAB while locked does not open it.
- [x] In `lock` mode, clicking the main FAB opens the actions; `focus()` on the FAB does not open it; pressing `Enter` on the focused FAB opens it; hovering action buttons keeps the dial open and clicking an action (e.g. Legend or Figure) switches to that tool and back to `color="primary"`.
- [x] In `lock` mode, `Escape` closes an open dial and leaves it closed (no focus-induced reopen, including when Escape is pressed while an action button is focused), and moving the mouse away closes it.
- [x] After switching from Dashboards to Datasets and back to Dashboards while in Lock mode, the dial is rendered only on Dashboards, is `warning`/locked, blocks hover on the main FAB, and opens on click.
- [x] When no scene is selected (`selected_scene_id is None`), `dial.disabled` is `True` and neither hover nor click opens the dial; selecting or creating a scene sets `dial.disabled` to `False`. Dial clicks when no scene is selected are no-ops on tool state.
- [x] No external (non-app-origin) network requests occur when loading or using the dial; all `panel-material-ui` JS/CSS and icon/font requests are same-origin and return HTTP 200 with no CSP violations, no uncaught JS exceptions, and no Bokeh callback syntax errors.
- [x] `.\scripts\check_dashboard.ps1` (dashboard pytest suite excluding pre-existing `test_dev_fixtures.py` drift) passes.

## Tests to add

- Update `dashboard/tests/test_dashboard_workspace.py:677-761` (dial tests) and all other references to `tool_button`, `tool_buttons`, `tool_options`, and `_dial_open` (grep the full `dashboard/` tree):
  - `test_the_tool_dial_starts_on_figure` (`:677-689`): assert `shell.tool == "figure"`, `shell.locked is False`, `isinstance(shell.dial, pn.ui.SpeedDial)` (import `panel as pn`), `[item["tool"] for item in shell.dial.items] == ["lock", "figure", "legend"]`, `shell.dial.color == "primary"`, `shell.dial.label`, `shell.view.objects[-1] is shell.tool_dial`, and `"position: fixed"` / `"right: 1rem"` / `"bottom: 1rem"` in `shell.tool_dial.stylesheets` (keep `self.tool_dial.stylesheets` populated with these rules). Drop `tool_options.visible` and `tool_button.icon == "chart-line"` assertions (replace icon assertions with Material icon names in `dial.items`).
  - `test_the_tool_dial_is_disabled_until_a_scene_is_selected` (`:692-699`): assert `shell.dial.disabled is True` before scene creation and `False` after `shell.create_scene()`.
  - `test_the_tool_dial_switches_between_figure_legend_and_lock` and surrounding dial interaction tests (`:702-737`): replace `shell.tool_button.clicks += 1` / `tool_options.visible` / `tool_buttons[...].clicks` with invoking the registered `dial` click callback deterministically (e.g. invoking the `on_click` callback with `{"label": ..., "icon": ..., "tool": ...}` payloads, or driving `_process_click` with the item index) and verifying `_refresh_tool` syncs `dial.color`/`dial.disabled`/`dial.active`. Assert:
    - Selecting `"lock"` dict sets `shell.tool == "lock"`, `shell.locked is True`, and after `_refresh_tool` `shell.dial.color == "warning"`, `shell.dial.active == 0`.
    - Selecting `"legend"` dict sets `shell.tool == "legend"`, `shell.locked is False`, `shell.dial.color == "primary"`, `shell.dial.active == 2`.
    - Selecting `"figure"` dict sets `shell.tool == "figure"`, `shell.dial.color == "primary"`, `shell.dial.active == 1`.
    - A non-dict payload, unknown `tool` key in dict, or payload when `selected_scene_id is None` leaves tool state unchanged.
  - Keep lock/guard behavior tests (`set_tool`/`set_locked` tests at `:738-759` and `:1204-1248`) passing unchanged (or updating only if `tool_dial` internals were asserted).
  - Add a unit test that the client-side guard JS callback is registered on the dial's model callbacks (inspect `dial.js_callbacks` keys to assert `"data.color"` or `data` -> `color` registration with non-empty string code, and assert the code string contains `'MuiFab-warning'`, `'mouseover'`, `'focusin'` and only stops `focusin` propagation when `e.target === fab`).
  - If `SelectionState.dial_open` is removed, remove/update any `dial_open` references; verify `shell.tool_dial` is present in `shell.view.objects` only on Dashboards after switching pages.
- Update `dashboard/tests/test_dashboard_accessibility.py:117-119`:
  - Replace `shell.tool_button.description` and `shell.tool_buttons.values()` checks with `assert shell.dial.label` and `assert all(item.get("label") for item in shell.dial.items)` (plus `shell.dial.persistent_tooltips is True` since static tooltips supply accessible names).
- Browser verification during implementation (headless Chrome via CDP against `create_app` with `FakeReadClient`/`FakeAuthStore`/`FakeAdminClient` and real login/CSP; record results in closure notes):
  - Reproduce every acceptance criterion above, including `focus()` vs Enter vs click in lock, action-button focus + Escape without reopen, hover on action buttons while lock-open, Dashboards -> Datasets -> Dashboards remount in lock, no-scene disabled hover/click, and `Network`/`Runtime` checks showing zero external requests, zero HTTP >=400, and zero uncaught exceptions (filter out known pre-existing Bokeh `W-1005` and `"DOM node 'grid' could not be found"` shell rebuild warnings).
  - Update `docs/dashboard.md` manual checklist item 6 with explicit steps for hover-open in Figure/Legend, warning color + click-only open in Lock, Escape close without reopen, and arrow-key/Enter action selection.

## Files likely touched

- `dashboard/transducer_dashboard/workspace_scenes.py` (`_build_tool_dial` `:803-847`, `_on_tool_button_click`/`_on_tool_select` `:850-858`, `set_tool` `:861-874`, `_refresh_tool` `:886-896`)
- `dashboard/transducer_dashboard/workspace_common.py` (`SPEEDDIAL_CSS` `:259-291`, `TOOL_OPTIONS` icons `:294-298` or a SpeedDial-specific item/icon mapping)
- `dashboard/transducer_dashboard/workspace.py` (imports/`__all__` `:74,143`, `_dial_open` `:221`, dial attribute declarations `:299-303`, build/`lock_control` alias `:377-379`)
- `dashboard/transducer_dashboard/workspace_state.py` (`SelectionState.dial_open` `:49` only if removed)
- `dashboard/tests/test_dashboard_workspace.py`
- `dashboard/tests/test_dashboard_accessibility.py`
- `docs/dashboard.md`
- `docs/dashboard-panel-design.md`

## Implementation notes

- `dashboard/transducer_dashboard/workspace_scenes.py`: `_build_tool_dial` now
  builds `self.dial = pn.ui.SpeedDial(...)` from `TOOL_OPTIONS` order (`Lock`,
  `Figure`, `Legend`) with `direction="up"`, `size="medium"`, `color="primary"`,
  `label="Canvas tool"`, `margin=0`, `persistent_tooltips=True`; registers
  `self.dial.on_click(self._on_tool_select)` and
  `self.dial.jscallback(**{"data.color": SPEEDDIAL_GUARD_JS})` before
  `get_root()`, then wraps it in `self.tool_dial = pn.Column(self.dial,
  css_classes=["td-speeddial"], stylesheets=[SPEEDDIAL_CSS, FOCUS_CSS], margin=0)`.
  `_on_tool_select(value)` validates a dict payload whose `"tool"` is in
  `TOOL_OPTIONS` and ignores clicks when `_selected_scene_id is None`.
  `_refresh_tool` sets `dial.disabled`, `dial.color` (`"warning"` in Lock,
  `"primary"` otherwise), and `dial.active` only when the index changes.
  Removed `_on_tool_button_click`, `_dial_open` handling, and the old button
  column; `set_tool` / `set_locked` semantics are unchanged.
- `dashboard/transducer_dashboard/workspace_common.py`: rewrote `SPEEDDIAL_CSS`
  for the native FAB (`width: 64px !important`, `height: auto !important`,
  `min-width: 0 !important`, `overflow: visible !important`, fixed at
  `right: 1rem; bottom: 1rem; z-index: 9000`), removed dead
  `.td-speeddial-options` / `.td-speeddial-main` rules, added comment-free
  `SPEEDDIAL_GUARD_JS`, and changed `TOOL_OPTIONS["figure"]["icon"]` from
  `"chart-line"` to Material icon `"insert_chart"`.
- `SPEEDDIAL_GUARD_JS` installs once (`window.__tdDialGuardStarted`) via a
  `MutationObserver` over `document.documentElement` and discovered shadow
  roots; capture listeners on each SpeedDial `ShadowRoot` for `mouseover`,
  `pointerover`, and `focusin` return immediately unless `.MuiSpeedDial-fab`
  has `MuiFab-warning`. For `focusin` it stops propagation only when
  `e.target === fab`; for hover events it stops propagation only when no
  ancestor `button` exists or the hovered button is the FAB (so hovering an
  open lock menu keeps it open). Native MUI close behavior (mouse-leave,
  `Escape`, FAB click) is preserved.
- `dashboard/transducer_dashboard/workspace.py` and `workspace_state.py`:
  exported `SPEEDDIAL_GUARD_JS`, declared `self.dial: pn.ui.SpeedDial`, removed
  `lock_control`, `tool_button`, `tool_buttons`, `tool_options`, `_dial_open`,
  and `SelectionState.dial_open` / `_dial_open` property. `self.tool_dial` is
  still built once in `__init__` and included in `self.view.objects` only on
  the Dashboards page.
- `dashboard/tests/test_dashboard_workspace.py`: rewrote dial tests to drive
  `shell.dial._on_click_callbacks` directly, added tests for invalid/no-scene
  payloads, guard JS registration on `panel.links.Callback.registry[shell.dial]`
  (`data.color` path), page-only presence, and unknown tool rejection.
- `dashboard/tests/test_dashboard_accessibility.py`: replaced old button
  description assertions with `shell.dial.label`, item labels, and
  `persistent_tooltips is True`.
- `docs/dashboard.md` and `docs/dashboard-panel-design.md`: documented the
  native `pn.ui.SpeedDial`, primary/warning modes, click-only lock guard, and
  expected same-origin `panel-material-ui` bundle/font loads; updated manual
  checklist item 6 and console/CSP checklist.

## Evidence

- `python -m py_compile` on all six changed Python files: exit 0.
- Targeted `pytest dashboard/tests/test_dashboard_workspace.py
  dashboard/tests/test_dashboard_accessibility.py -q`: 239 passed.
- Full CI `powershell -NoProfile -ExecutionPolicy Bypass -File
  .\scripts\check_dashboard.ps1`: ruff (critical + contract/smoke) and mypy
  (pure contract modules) clean; `728 passed in 106.04s` (dashboard pytest
  suite excluding pre-existing `test_dev_fixtures.py` drift).
- Live headless Chrome CDP verification against `create_app` +
  uvicorn (`127.0.0.1`, `root_path=""`), real `/login` form submission, `1400x900`
  viewport, smoke auth/read/admin clients, and production `CSP_PANEL`:
  - Login reached `/` with 1 shell; native FAB measured `48x48` at `(1344, 860)`,
    `.td-speeddial` wrapper `position: fixed; right: 16px; bottom: 16px;
    z-index: 9000; width: 64px; overflow: visible`; `aria-label="Canvas tool"`,
    `aria-haspopup="true"`, `aria-expanded="false"`, `aria-controls="Canvastool-actions"`,
    three action buttons with accessible names `Lock`, `Figure`, `Legend` via
    `aria-labelledby` and visible static tooltips when open.
  - Initial state (`figure`, `locked=False`, `primary`/`MuiFab-primary`,
    `disabled=True` with no scene): hover and click did not open, and dial click
    callbacks were no-ops. Creating a scene enabled the dial; full page reload
    reset tool to `figure` / `primary`.
  - Hover on the `primary` FAB opened all three actions without clicking;
    mouse-leave closed it. Real clicks on Legend, Figure, and Lock updated
    `shell.tool`, `shell.locked`, `grid.tool`, `grid.locked`, and figure-card
    lock state; Lock turned the FAB `MuiFab-warning` (`rgb(237, 108, 2)`).
  - In Lock mode: 0.85s FAB hover and `focus()` did not open; `Enter` opened;
    hovering an open action button kept the menu open; clicking Legend switched
    back to `figure`-family editing and `MuiFab-primary`.
  - In Lock mode: `Escape` with an action focused, `ArrowUp`-focused action,
    and FAB-focused all closed the dial with no reopen after 0.8s; mouse-leave
    also closed it.
  - Dashboards -> Datasets -> Dashboards remount while Locked: FAB absent on
    Datasets, reappeared `MuiFab-warning`/locked on Dashboards with guard still
    active (hover blocked, click opened). With no scene selected after remount,
    the `Mui-disabled` warning FAB did not open on hover or click and callbacks
    were no-ops; reselecting the scene re-enabled it.
  - Network/Runtime audit: 140 requests (35 same-origin
    `/static/extensions/panel-material-ui/` assets), 0 external requests,
    0 HTTP >=400, 0 loading failures, 0 console errors, 0 CSP violations,
    0 syntax errors, 0 uncaught exceptions.

## Closure notes

- Closed 2026-12-29. All 11 acceptance criteria verified via unit tests, full
  CI, and live headless Chrome pointer/keyboard interaction across all ACs.
  No `app.py` CSP changes, no new CI browser dependency, no tool semantic
  changes, no persisted tool/lock/dial-open state, and no plaintext secrets in
  code, logs, or responses.
- Panel 1.10 / `panel-material-ui` 0.16.7 findings applied: use `pn.ui.SpeedDial`
  (not nonexistent `pn.widgets.SpeedDial`), Material icon names (not
  FontAwesome `"chart-line"`), `jscallback` with plain comment-free string on
  `"data.color"`, and shadow-root capture listeners for the Lock click-only
  guard (window-level listeners and blocking action `focusin` both fail).
- Temporary verification scripts, Chrome profile, state dir, and spawned
  Chrome/uvicorn processes were cleaned up; no orphan listeners left behind.
