# 055 - Default Figure settings tray closed and rotate tray arrows 180 degrees

- Status: closed
- Priority: medium
- Owner: unassigned
- Related: `docs/dashboard.md`, `dashboard/transducer_dashboard/workspace.py`, `dashboard/transducer_dashboard/workspace_state.py`, `dashboard/transducer_dashboard/workspace_common.py`, `dashboard/transducer_dashboard/workspace_settings.py`, `dashboard/transducer_dashboard/workspace_scenes.py`, `dashboard/tests/test_dashboard_workspace.py`

## Problem

Two small tray UX mismatches on the Dashboards page:

1. **Figure settings starts open on page load.** Both `SelectionState.settings_collapsed` (`workspace_state.py:42`) and `DashboardShell.__init__`'s `self._settings_collapsed = False` (`workspace.py:217`) default to `False`. Both must change because `Workspace` inherits `ViewStateMixin` (`workspace.py:171`) backed by `self._view_state = ShellViewState()` (`:191`) whose `SelectionState` fields map via `_state_property` (`workspace_state.py:198-222`), and `__init__` then overwrites `self._settings_collapsed` directly at `workspace.py:217`.
2. **Tray arrow icons rotate to `down` when open instead of pointing `left` after a full 180° turn.** Both rail trays are `pn.Card`s styled by `DRAWER_CSS` (`workspace_common.py:317-381`, passed as `stylesheets=[DRAWER_CSS]`):
   - Scenes tray: `_render_tray` (`workspace_scenes.py:1108-1127`, `stylesheets=[DRAWER_CSS]` at `:1122`)
   - Settings tray (`Figure settings` or `Legend settings` depending on selection, `workspace_settings.py:50-52`): `_render_settings` (`workspace_settings.py:42-62`, `stylesheets=[DRAWER_CSS]` at `:57`)

   Panel's `CardView` (`panel/models/card.ts`) renders `chevron-right` when collapsed and `chevron-down` when expanded, and `_collapse()` (`card.ts:277`) swaps `this.button_el.children[0].innerHTML` in place. Consequently:
   - A CSS `transition` on `.card-button svg` does **not** animate between open and closed because Panel replaces the SVG markup via `innerHTML`; transitions only run reliably on the persistent `div.card-button` wrapper.
   - Native open/closed directions are right (closed) -> down (open), a 90° change, whereas the requirement is a **full 180° rotation** with arrows pointing **right when closed** and **left when open** on both trays.

Verified live in headless Chrome against `create_app` (real login, Panel 1.10):

- Keeping `div.card-button` as the animated element (`transform: rotate(0deg)` closed, `rotate(180deg)` open via `:has(svg.icon-tabler-chevron-down)`, `transition: transform 0.25s ease`), hiding the native `<svg>` with `visibility: hidden` (preserves layout box), and drawing a chevron on `.card-button::after` (7px square, `border-width: 2px 2px 0 0`, `rotate(45deg)` so the corner tip points right at 0° base rotation) produced:
  - Closed: total tip angle `45°` -> tip points **right** (`dx > 0.5`).
  - Open: total tip angle `225°` -> tip points **left** (`dx < -0.5`).
  - Smooth tween on real header/arrow clicks: sampled computed rotation progressed `54 -> 149 -> 195 -> 217 -> 225` degrees during open, and settled back to `45°` right on close.
- With settings defaulting to closed, initial page load had `settings_card.collapsed is True` and `tray_card.collapsed is False` (Scenes still respects its persisted `scenes_tray_collapsed`).
- Opening Figure settings in-session, then doing a full page reload, returned Figure settings to closed (`collapsed is True`) because `_load` (`workspace.py:472-486`) and `_save_ui` (`:561-583`) never read or persist `settings_collapsed` (`UI_KEYS` in `state.py:178-187` contains only `scenes_tray_collapsed` for tray collapse). Meanwhile explicit open/close in-session survives shell `_render()` rebuilds via `_on_settings_toggle` (`workspace_scenes.py:199-200`) and `collapsed=self._settings_collapsed` (`workspace_settings.py:53`).

## Goal

On opening (or reloading) the Dashboards page, the Figure/Legend settings drawer is **closed by default** (while remaining session-local and preserving explicit open state across in-session shell rebuilds). Both the **Scenes** and **Figure settings** (including **Legend settings**) drawer arrows rotate a full **180°** on toggle so they point **right when closed** and **left when open**.

## Scope

- Default Figure/Legend settings tray to closed on page open/reload:
  - Set `settings_collapsed: bool = True` in `SelectionState` (`workspace_state.py:42`).
  - Set `self._settings_collapsed = True` in `DashboardShell.__init__` (`workspace.py:217`).
  - Do **not** add `settings_collapsed` to `UI_KEYS` (`state.py:178-187`), `_load` (`workspace.py:472-486`), or `_save_ui` (`:561-583`). Keeping it out of persisted `ui` state is what makes a full reload reset it to closed while `_on_settings_toggle` (`workspace_scenes.py:199-200`) keeps explicit user toggles intact across `_render()` (`workspace.py:599-623`) and `_render_settings` (`workspace_settings.py:53`).
  - Applies to the settings card regardless of whether its title is `"Figure settings"` or `"Legend settings"` (`workspace_settings.py:50-52`, title update in `workspace_scenes.py:797-800`).
  - Leave Scenes tray default and persistence unchanged: `scenes_tray_collapsed` default `False` in `state.py:226`, restored in `_load` (`workspace.py:476`), persisted by `_save_ui` via `_on_tray_toggle` (`workspace_scenes.py:194-196`, `:561-583`).
- 180° arrow rotation on both trays via `DRAWER_CSS` (`workspace_common.py:317-381`), which is already passed to both `tray_card` (`workspace_scenes.py:1122`) and `settings_card` (`workspace_settings.py:57`):
  - Append/merge rules equivalent to the verified snippet:
    ```css
    .card-button {
      position: relative !important;
      transform: rotate(0deg) !important;
      transform-origin: center !important;
      transition: transform 0.25s ease !important;
    }
    .card-button:has(svg.icon-tabler-chevron-down) {
      transform: rotate(180deg) !important;
    }
    .card-button svg {
      visibility: hidden !important;
    }
    .card-button::after {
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
    }
    ```
    (`DRAWER_CSS` is injected into `pn.Card`'s shadow root where `.card-button` and its `<svg>` live. Both cards set `header_background="#fff"` and `header_color="#1d2433"` (`workspace_scenes.py:1119-1120`, `workspace_settings.py:54-55`), so `border-color: #1d2433` matches the header text color.)
  - Do **not** modify `DRAWER_TITLE_CSS` (`workspace_common.py:384-395`) or `drawer_title` (`:440-448`): `DRAWER_TITLE_CSS` rotates the vertical title label text (`:host { transform: rotate(180deg) }` so text reads bottom-to-top) and is unrelated to `.card-button`. The two transforms must not be conflated.
  - Keep the `:has(...)` selector and `.card-button` transition inside `DRAWER_CSS` (shadow-scoped); browsers without `:has()` support would still toggle the card via the button itself.
- Update `docs/dashboard.md`:
  - Left rail description at `:423-433`: currently says "its arrow points right when the drawer is closed and down when it is open" — update to state the arrow points **right when closed** and **left when open**, rotating a full 180° on toggle.
  - Scenes drawer bullet (`:435-441`) / Figure settings drawer bullets (`:487-489`): document that **Scenes** collapse state still persists per token label (default open), whereas **Figure settings** (and Legend settings) defaults to **closed on page open/reload** and its collapse state remains session-only (explicit open/close during a session survives drawer content updates and selecting/creating items, and resets to closed on reload).

## Non-goals

- No change to Scenes tray persisted `scenes_tray_collapsed` behavior, `UI_KEYS`, or stored JSON schema.
- No change to the 340 px drawer body width, ribbon/full-height rail layout, `td-rail-card` flow order, vertical bottom-to-top title text (`DRAWER_TITLE_CSS` / `drawer_title`), or drawer z-index/styles beyond `.card-button`.
- No change to drawer contents, settings drafts/Publish logic, or legend settings auto-save behavior.
- No new browser-automation dependency in CI.

## Design questions / assumptions

- **CSS chevron on `.card-button::after` vs rotating native `<svg>`:** rotating native `chevron-right` (`0deg`) and `chevron-down` (`rotate(90deg)`) directly is a simpler alternative that also yields right-when-closed / left-when-open (since `chevron-down` tip down rotated +90° clockwise points left), but it swaps `innerHTML` in `_collapse()` (`card.ts:277`) and therefore **cannot smoothly tween** (it snaps). The recommended `::after` chevron + persistent `.card-button` rotation above is the verified approach when a true animated 180° rotation is desired, which matches "tray arrows should rotate a full 180 degrees upon opening". Prefer the recommended snippet; only use the native-svg shortcut if animated rotation is explicitly dropped and tests are adjusted accordingly.
- **Keyboard/click toggle:** arrow CSS only changes presentation; `pn.Card` native header/button click toggling and `collapsed` param watches (`_on_tray_toggle`, `_on_settings_toggle`) are untouched.

## Acceptance criteria

- [x] Fresh browser session / full page load on Dashboards shows Figure settings tray **closed** (`shell.settings_card.collapsed is True` and `shell._settings_collapsed is True`) and Scenes tray at its persisted/default state (open by default for a clean profile).
- [x] The settings tray behaves identically (defaults closed on load, session-local toggle) when its header reads **Legend settings** (a legend pane is selected) as when it reads **Figure settings**.
- [x] Opening Figure settings in-session, causing shell rebuilds (e.g. creating/selecting a scene or figure), and toggling other UI keeps the user's explicit open (or closed) setting in place during that browser session; performing a full page reload returns Figure settings to **closed** and does not write a settings-collapse key into persisted `ui` state (`store.load()["ui"][label]` gains no `settings_collapsed` / settings-collapse key).
- [x] Scenes tray collapse state still persists across full reload per user label (`scenes_tray_collapsed` saved and restored as before).
- [x] On both **Scenes** and **Figure settings** / **Legend settings** trays, a closed drawer shows an arrow pointing **right** and an open drawer shows an arrow pointing **left**, and toggling animates a full 180° rotation (computed transform of the arrow element transitions smoothly between closed and open states rather than snapping to `chevron-down`).
- [x] Vertical drawer title text still reads bottom-to-top unchanged (no change to `DRAWER_TITLE_CSS` / `drawer_title`), and clicking either the drawer header or `.card-button` toggles the tray as before.
- [x] `.\scripts\check_dashboard.ps1` (or the dashboard pytest suite excluding pre-existing `test_dev_fixtures.py` drift) passes.

## Tests to add

- Update `dashboard/tests/test_dashboard_workspace.py`:
  - Initial empty-state card assertions (`:245-246`): change `assert shell.settings_card.collapsed is False` to `is True`; keep `assert shell.tray_card.collapsed is False`.
  - `test_settings_collapse_is_ephemeral` (`:855-865`): currently sets `shell.settings_card.collapsed = True` and asserts `reloaded.settings_card.collapsed is False` (`:865`). Rewrite to cover the new default and session behavior:
    - Assert fresh `shell.settings_card.collapsed is True` (and `shell._settings_collapsed is True`).
    - Open explicitly (`shell.settings_card.collapsed = False`, driving the card's `collapsed` watch / `_on_settings_toggle`) and assert `shell.settings_card.collapsed is False` and `shell._settings_collapsed is False`.
    - Trigger a shell rebuild (`shell.create_scene()` or `shell._render()`) and assert `shell.settings_card.collapsed is False` (explicit open survives rebuild) and the persisted `store.load()["ui"][shell.session.label]` has no `settings_collapsed` key.
    - Create a fresh `reloaded, _ = make_shell(tmp_path)` and assert `reloaded.settings_card.collapsed is True` (reload resets to closed).
  - Add or extend a CSS unit test asserting `DRAWER_CSS` contains `.card-button` rotation rules for both states (`rotate(0deg)` closed, `rotate(180deg)` with `svg.icon-tabler-chevron-down` open) and a `transition` on `transform`, and that `DRAWER_TITLE_CSS` is unchanged (still has its own title rotation rule).
  - Audit the rest of `dashboard/tests/` for assumptions that `settings_card` starts open (settings widget interaction tests that read `settings_body` usually work regardless of `collapsed`, but check any test asserting visibility/collapsed defaults or layout positions; `:1311-1324` already sets `collapsed = True` explicitly). Leave `scenes_tray_collapsed` fixtures in `test_dashboard_scenes.py` / `test_dashboard_datasets.py` unchanged.
- Browser verification during implementation (headless Chrome via CDP against `create_app` with fake clients and real login; record results in closure notes):
  - On initial load and after reload, assert `settings_card.collapsed` and verify DOM `.card-button` computed rotation (`getComputedStyle(btn).transform` and `getComputedStyle(btn, '::after').transform` combined tip angle: `45°` -> tip right when closed, `225°` -> tip left when open) for both Scenes and Settings cards by clicking each real header/arrow via CDP mouse events.
  - Sample computed transform mid-toggle (e.g. every 50 ms after click) to confirm a smooth transition between `0°` and `180°` base rotation rather than an instant snap, and confirm explicit Settings open is lost (returns to closed) on full reload while Scenes persisted state survives.
  - Update `docs/dashboard.md` manual checklist so the left-rail check states right-when-closed / left-when-open arrows with 180° rotation and Figure settings closed by default on reload.

## Files likely touched

- `dashboard/transducer_dashboard/workspace_state.py` (`SelectionState.settings_collapsed`, `:42`)
- `dashboard/transducer_dashboard/workspace.py` (`self._settings_collapsed` initial value, `:217`)
- `dashboard/transducer_dashboard/workspace_common.py` (`DRAWER_CSS`, `:317-381`)
- `dashboard/tests/test_dashboard_workspace.py`
- `docs/dashboard.md`

## Implementation notes

- Both defaults were flipped: `SelectionState.settings_collapsed: bool = True` in
  `dashboard/transducer_dashboard/workspace_state.py:42` and
  `self._settings_collapsed = True` in `DashboardShell.__init__`
  (`dashboard/transducer_dashboard/workspace.py:229`). `UI_KEYS`, `_load`,
  `_save_ui`, `state.py` schema, and `_on_tray_toggle` are untouched; Scenes still
  persists `scenes_tray_collapsed` (default `False`). `_on_settings_toggle`
  (`workspace_scenes.py:200-201`) only sets `_settings_collapsed` in memory, so
  explicit toggles survive `_render()` (`collapsed=self._settings_collapsed` in
  `_render_settings`) and header updates, and a fresh shell resets to closed.
- `DRAWER_CSS` (`workspace_common.py:472-499`) keeps its existing `.card-button`
  `margin` / `flex` lines and adds `position: relative !important`,
  `transform: rotate(0deg) !important`, `transform-origin: center !important`,
  `transition: transform 0.25s ease !important`, the
  `.card-button:has(svg.icon-tabler-chevron-down)` `rotate(180deg)` rule, hides the
  native `svg` with `visibility: hidden !important`, and draws the 7px `::after`
  chevron at `rotate(45deg)`. `DRAWER_TITLE_CSS`, `drawer_title`, 340px body width,
  rail layout, and z-index were not modified. Both `tray_card` and `settings_card`
  already pass `stylesheets=[DRAWER_CSS]` and `header=drawer_title(...)`.
- Tests:
  - Updated empty-state assertion (`settings_card.collapsed is True` and
    `_settings_collapsed is True`), extended `test_rail_is_a_full_height_ribbon_row`
    to assert `DRAWER_TITLE_CSS` still has `transform: rotate(180deg)`, updated the
    matching default assertion in `test_dev_fixtures.py`.
  - Added `test_drawer_arrows_rotate_180_degrees_and_titles_stay_vertical` (both
    cards load `DRAWER_CSS` and their headers load `DRAWER_TITLE_CSS`, `.card-button`
    0/180/transition/`svg` hidden/`::after` rules, `DRAWER_TITLE_CSS` unchanged).
  - Rewrote `test_settings_collapse_is_ephemeral` to cover initial closed state,
    explicit open surviving `create_scene()`/`_render()`/`create_figure()`, explicit
    close surviving rebuilds, no `settings_collapsed` (or settings-collapse key) in
    `store.load()["ui"][label]`, and fresh `make_shell` defaulting to closed.
  - Added `test_legend_settings_defaults_closed_and_toggle_is_ephemeral` creating
    a legend span and asserting the header is `Legend settings`, closed by default
    on fresh and reloaded shells, session-local explicit toggle across `_render()`,
    and nothing persisted for settings collapse.
  - Audited `dashboard/tests/` for `settings_card` / `settings_collapsed` / `.collapsed`
    assumptions; no other test depended on settings starting open (full CI green).
- Updated `docs/dashboard.md`: persisted `ui` rules paragraph, left-rail arrow
  direction (right when closed / left when open, full 180° animated turn), Scenes
  persistence/default-open bullet, Figure settings closed-by-default/session-only
  bullet, Legend settings collapse behavior bullet, manual checklist item 7, and
  the non-canvas/accessibility checklist left-rail item (header or `.card-button`
  click toggles, bottom-to-top title unchanged).

## Evidence

- `py_compile` on `workspace.py`, `workspace_state.py`, `workspace_common.py`,
  `test_dashboard_workspace.py`, `test_dev_fixtures.py`: exit `0`.
- Targeted workspace/settings/legend CSS & collapse tests: `25 passed`.
- `dashboard/tests/test_dev_fixtures.py` standalone check (excluded from CI):
  `12 passed, 2 failed` — only the two pre-existing signature-drift `TypeError`s
  (`Session.__init__() got an unexpected keyword argument 'label'` in
  `dev_fixtures.py:556`, `DashboardSettings.__init__() missing ... 'read_api_token'`
  in `dev_fixtures.py:480`), identical to pre-055 baseline.
- Full CI `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\check_dashboard.ps1`
  (exit `0`): ruff critical rules `All checks passed!`, ruff contract/smoke
  `All checks passed!`, mypy `Success: no issues found in 8 source files`,
  pytest **`730 passed in 134.10s`** (728 post-054 baseline + 2 new tests).
- Live headless Chrome CDP verification (`verify_055.py`, Chromium via
  `C:\Program Files\Google\Chrome\Application\chrome.exe --headless=new`,
  viewport `1400x900`, `create_app` + uvicorn on `127.0.0.1`, real `/login` form
  fill and Sign in click, production CSP, `cookie_secure=False`):
  - Initial load on clean profile (`label = "user:1"`): Python
    `tray_card.collapsed=False` (`_tray_collapsed=False`) and
    `settings_card.collapsed=True` (`_settings_collapsed=True`), header
    `<span>Figure settings</span>`, on-disk `ui` `{}` (no settings-collapse key).
    Scenes DOM base angle `180`, `::after` `45`, total tip `225` (`dx = -0.707`,
    points left, native `svg.icon-tabler-chevron-down` hidden); Figure settings
    base angle `0`, `::after` `45`, total tip `45` (`dx = +0.707`, points right,
    native `svg.icon-tabler-chevron-right` hidden). `btnTransition` contains
    `transform`, `::after` `content` non-none and visible, and title host computed
    `transform` is `matrix(-1, 0, 0, -1, 0, 0)` with `writing-mode: vertical-rl`
    on all checks.
  - Smooth 180° transitions sampled per animation frame over 550ms (`rAF`, 35
    samples each, `DOMMatrixReadOnly` angle of `div.card-button` computed
    transform), driven by real `Input.dispatchMouseEvent` clicks. All four had
    11 intermediate angles strictly between `5` and `175` degrees and settled
    exactly (`0` closed, `180` open):
    - Scenes close via `.card-button`: mid-samples `[170.9, 152.5, 126.9, 99.9, 76.3, 57.1, 41.9, 30, 20.7, 13.5, 8.2]` -> `0` (native svg `chevron-right` when closed).
    - Scenes open via header title text: mid-samples `[9.1, 27.4, 53.1, 80.1, 103.6, 122.9, 138.1, 150, 159.3, 166.5, 171.8]` -> `180` (native svg `chevron-down` when open).
    - Figure settings open via `.card-button`: mid-samples `[9.1, 27.5, 53.3, 80.1, 103.7, 122.9, 138.1, 150, 159.3, 166.5, 171.8]` -> `180`.
    - Figure settings close via header title text: mid-samples `[170.9, 152.6, 126.9, 100, 76.4, 57.2, 41.9, 30, 20.7, 13.6, 8.2]` -> `0`.
    - Cross-checks also passed: Scenes header closes (`collapsed=True`), Scenes
      `.card-button` opens (`collapsed=False`), Figure settings header opens
      (`collapsed=False`), Figure settings `.card-button` closes (`collapsed=True`).
    - Settled geometry after each toggle: closed `baseAngle=0, afterAngle=45, totalTipAngle=45, tipDx=0.707, svgClass=...icon-tabler-chevron-right`; open `baseAngle=180, afterAngle=45, totalTipAngle=225, tipDx=-0.707, svgClass=...icon-tabler-chevron-down`.
  - Session persistence across rebuilds (Figure settings): explicit `.card-button`
    click open (`collapsed=False, _settings_collapsed=False`), then scheduled
    `create_scene()` + `create_figure(0, 0)` + `_render()` completed and DOM
    stabilized -> still `collapsed=False, _settings_collapsed=False` with open
    DOM geometry (`180`/`45`/`225`/`tipDx=-0.707`) and persisted `ui` keys only
    `['page', 'scenes_tray_collapsed', 'selected_dataset_id', 'selected_figure_id', 'selected_legend_id', 'selected_scene_id']`
    (no settings-collapse key). Explicit header click closed (`collapsed=True`),
    then `_render()` -> still `collapsed=True` with closed geometry (`0`/`45`/`45`).
  - Legend settings (AC 2): after `set_tool("legend")` + `create_legend_span` in a
    free 2x1 slot + `_render()`, header became `<span>Legend settings</span>` with
    `settings_card.collapsed=True` (`_settings_collapsed=True`) and right-pointing
    closed geometry (`baseAngle=0`, total tip `45`, `dx=+0.707`). Real click on
    `.card-button` opened it (`collapsed=False`, total tip `225`, `dx=-0.707`);
    `_render()` preserved `collapsed=False`; real header click closed it again.
  - Full reload behavior (`Page.reload(ignoreCache=True)`, session cookie kept
    user logged in):
    - With Figure settings explicitly open (`collapsed=False` before reload),
      clicking Scenes closed persisted `scenes_tray_collapsed: true` to
      `state.json` `ui["user:1"]` while omitting any settings-collapse key.
      After reload #1: Scenes `collapsed=True` (DOM `baseAngle=0`, tip `45` right),
      Figure settings `collapsed=True` (`_settings_collapsed=True`, DOM `baseAngle=0`,
      tip `45` right), `on_disk_ui` had `scenes_tray_collapsed=True` and no
      settings-collapse key.
    - Clicking Scenes `.card-button` reopened it (`scenes_tray_collapsed` saved
      `false` on disk). After reload #2: Scenes `collapsed=False` (DOM `baseAngle=180`,
      tip `225` left), Figure settings `collapsed=True` (DOM `baseAngle=0`, tip
      `45` right), on-disk `ui` keys `['page', 'scenes_tray_collapsed', 'selected_dataset_id', 'selected_figure_id', 'selected_legend_id', 'selected_scene_id']`
      (no key with both `settings` and `collapse`).

## Closure notes

- Closed 2026-12-29. All 7 acceptance criteria verified via unit tests, full CI
  (`730 passed`), and live headless Chrome CDP real-mouse interaction on both
  drawer headers and `.card-button` arrows, smooth rAF rotation sampling, and
  full page reloads.
- Non-goals respected: no `UI_KEYS`/JSON schema changes, `scenes_tray_collapsed`
  persistence unchanged, `DRAWER_TITLE_CSS`/`drawer_title`/340px body width/rail
  flow/z-index unchanged, no new browser dependency in CI, and pre-existing user
  working-tree edits left untouched.
- CDP harness note: because shell `_render()` and `settings_card.header` updates
  replace `pn.Card` / header DOM nodes, CDP click checks wait for DOM and Python
  card-identity stability before measuring coordinates and dispatch `mouseMoved`
  before press/release (real user clicks behave normally; this only avoids
  clicking detached nodes during scheduled test callbacks).
- Temporary verification scripts, Chrome profile, state dir, and spawned
  Chrome/uvicorn processes were cleaned up; no orphan listeners left behind.
