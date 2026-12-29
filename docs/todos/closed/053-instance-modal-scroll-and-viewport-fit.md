# 053 - Instance modal content overflows viewport and is not scrollable

- Status: closed
- Priority: high
- Owner: unassigned
- Related: `docs/todos/closed/049-dashboard-accessibility-and-responsive-pass.md`, `docs/todos/closed/028-instance-modal-credential-fields.md`, `dashboard/transducer_dashboard/workspace_datasources.py`, `dashboard/transducer_dashboard/workspace_common.py`, `dashboard/transducer_dashboard/workspace_settings.py`, `dashboard/tests/test_dashboard_accessibility.py`, `docs/dashboard.md`

## Problem

The **Edit instance** modal for API endpoint instances (on owner **API Endpoints** page, opened by clicking an instance name, and the identical **Add instance** modal from `_ds_build_instance_modal`) overflows the viewport and cannot be scrolled. On common laptop viewports the `Save instance` and `Test connection` buttons (and sometimes `Cancel`) sit below the bottom of the screen with no way to reach them; reloading or closing via backdrop/Esc is the only escape.

Root cause (verified live in headless Chrome against `create_app`, Panel 1.10.0 / Bokeh 3.10.2):

1. `_ds_build_instance_modal` (`workspace_datasources.py:1116-1135`) builds `pn.Modal(..., width=620, css_classes=["td-modal"], stylesheets=[MODAL_CSS], scroll=True)` with no `max_height` or `max_width`. Its children include all `metadata.instance_form` rows (`_ds_instance_form_fields`, `:425`), a `status` pane (`:850`) that grows when Test/Save banners render (`:1035-1042`, `:1101-1105`), and a fixed-width action row (`Cancel` 90 + `Test connection` 140 + `Save instance` 130, `:943-955`, `:1128`).
2. `MODAL_CSS` (`workspace_common.py:126-137`) does not match the real dialog box:
   - `:host { max-height: calc(100vh - 2rem) !important; max-width: ... }` applies only to the Bokeh Modal host wrapper, which Panel renders at `height: 0; overflow: visible` (measured `height=0`, computed `max-height=868px` at 900px viewport). Panel's own `modal.css` sets `.dialog-container { position: fixed; inset: 0; display: flex }` and `.dialog-content { margin: auto; ... }` with no `max-height`.
   - `.bk-modal-content, .td-modal-body { ... }` match zero elements: Panel 1.10's `ModalView` (`panel/models/modal.ts:100-103`) renders `<div id="pnx_dialog_content" class="dialog-content">` (no `.bk-modal-content`, measured count `0`), and no widget in the codebase has `css_classes=["td-modal-body"]` (measured count `0`).
3. `scroll=True` only adds CSS class `scrollable` (`ListPanel._process_param_change`, `panel/layout/base.py:858-868`; measured host classes `td-modal scrollable`) to that zero-height host. `ModalView` extends Bokeh's `ColumnView` (`modal.ts:2,45`), not Panel's `ColumnView`, and routes children into the plain `.dialog-content` div via `self_target` (`modal.ts:83-85, 115-118`), so neither Bokeh column layout nor Panel's scroll handling bounds it.
4. `.dialog-content` has inline `overflow: auto` and `width: 620px; min-width: 620px`, but `max-height: none` and no inline `max-height` (`clientHeight == scrollHeight` in every test). Once taller than the viewport, vertical `margin: auto` resolves to `0` and the dialog extends off the bottom of the fixed `.dialog-container`; nothing (`content`, host, `.dialog-container`, or `window`) scrolls.

Live measurements (real login, page switch, and instance-row button clicks in Chrome):

- `mace-a` (5 visible field groups, content height `765.7px`) and `solsat-a`:
  - At `1280x720`: `.dialog-content` spans `top=0..765.7`; `Save`/`Test` buttons at `top=709.5, bottom=740.7` (`Save` center `y=725` below viewport; hit-test at its center returns nothing). Setting `scrollTop` on `.dialog-content`, host, `.dialog-container`, or `window` all leave scroll position at `0`.
  - At `1366x768`: barely fits (`top=1.2, bottom=766.8`), still no internal scroll.
- Larger template form (10 visible field groups):
  - At `1400x900` and `1366x768`: `.dialog-content` spans `top=0..1241.6` (`h=1241.6px`); `Save`/`Test` at `top=1185.5..1216.6` are entirely below the viewport and unreachable by scrolling.
- Narrow viewport `390x844`: `.dialog-content` remains `width=620px` (`left=0, right=620`) because inline `min-width: 620px` beats `max-width`.
- Existing tests pass because `dashboard/tests/test_dashboard_accessibility.py:109-115` only checks `modal.scroll is True` and substring presence (`"max-height" in sheet`), and `test_dashboard_accessibility.py:36-37` checks `"max-height"` / `":focus-visible"` substrings in `MODAL_CSS`. Ticket 049's "Modals remain usable on small viewport heights" was therefore closed without layout verification.

## Goal

Make the Add/Edit instance `pn.Modal` (and shared modal styling used by `conflict_modal`) fit within the browser viewport at all screen sizes and scroll its content internally so every field and the `Cancel` / `Test connection` / `Save instance` actions are reachable without browser zoom or reload.

## Scope

- Fix `MODAL_CSS` (`workspace_common.py:126-137`) — or add a modal-specific stylesheet applied to `_ds_build_instance_modal` (`workspace_datasources.py:1116-1135`) and `_build_conflict_modal` (`workspace_settings.py:1130-1140`) — to target `.dialog-content` inside the Panel Modal shadow root (`stylesheets` on `pn.Modal` are in the same shadow root as `.dialog-content`):
  - Set `.dialog-content { max-height: calc(100vh - 2rem) !important; box-sizing: border-box !important; }` (Panel already sets inline `overflow: auto` on `.dialog-content`; ensure vertical scrolling works, e.g. `overflow-y: auto`, without creating a nested inner scrollbar).
  - Constrain width against narrow viewports by overriding inline `width`/`min-width` on `.dialog-content`, not just `:host` — e.g. `width: min(620px, calc(100vw - 2rem)) !important; max-width: calc(100vw - 2rem) !important; min-width: 0 !important;` (adjust `620px`/`520px` appropriately or use `min(100%, ...)` so both modal widths work).
  - Remove or replace the ineffective `.bk-modal-content` selector and the `:host` height/width cap (or leave `:host` only for non-sizing needs); keep `FOCUS_CSS` included in the stylesheet.
  - Do **not** pass CSS strings to `pn.Modal(max_height=..., max_width=...)` — `Layoutable.max_height`/`max_width` are `param.Integer` and raise `ValueError` on strings. Do **not** rely on `scroll=True` for scrolling behavior (it only adds `scrollable` to the 0-height host; it may be kept harmlessly if existing tests still require it, or removed together with test updates).
- Keep modal controls usable while scrolling:
  - Ensure all form inputs (`width=300`/`320` at `:872-874, :892, :910, :928`) and the action row (`:1128`) fit horizontally inside the capped `.dialog-content` width without requiring horizontal page scroll — e.g. allow the action row to wrap on narrow widths (`td-form-row` / `RESPONSIVE_CSS` or flex-wrap) and use stretch/responsive widths for inputs inside the modal columns.
  - Account for `.pnx-dialog-close` (`✕`) being `position: absolute; top: 0` inside `.dialog-content` (it scrolls out of view with content unless overridden): either keep a close path always reachable (Cancel reachable by scrolling, plus Esc and backdrop close) and verify it, or make close/header and/or the action bar sticky (`position: sticky`) so close and Save/Test stay visible. Prefer simplicity; avoid nested competing scrollbars.
  - Ensure status/test banners appearing inside the modal after **Test connection** or **Save** do not push actions out of reach (internal scroll handles growth; test this explicitly).
- Apply the shared fix to `conflict_modal` (`workspace_settings.py:1130-1140`) as well since it uses `MODAL_CSS`, verifying its normal short content still renders centered and behaves identically.
- Update `docs/dashboard.md` (instance modal description around lines 201-234 and the accessibility/responsive manual checklist added in ticket 049) to state that the modal fits the viewport and scrolls internally, with action buttons reachable by scrolling.

## Non-goals

- No redesign of `metadata.instance_form` fields, credential write-only behavior, Test connection / Save payloads, or redacted status messages (tickets 025–028/038).
- No change to page navigation, datasources table layout, or Datasets page instance selectors.
- No new browser-automation test dependency (e.g. Playwright) added to CI; deterministic pytest checks run in CI and browser verification is documented/reproducible.
- No unrelated refactor of `MODAL_CSS` `FOCUS_CSS` focus-outline rules.

## Design questions / assumptions

- Whole `.dialog-content` scroll (simplest, verified) vs. sticky header/action bar: whole-dialog scrolling keeps DOM changes minimal; if sticky actions are chosen, verify Bokeh `pn.Row` inside the Modal shadow root can be styled via a wrapper `css_classes` without breaking button widths.
- `✕` close button scrolling with content vs. sticky close: acceptable either way as long as at least one close affordance is reachable at every scroll position and existing close behavior (`_ds_close_instance_modal` / Cancel) still calls `_render()` and resets `_ds_add_widgets`/`_ds_add_instance_id` (`workspace_datasources.py:480-489, 957-959`).
- Keep `scroll=True` (harmless `scrollable` class on host) or drop it; if dropped, update `test_dashboard_accessibility.py:113` which currently asserts `modal.scroll is True`.

## Acceptance criteria

- [x] Opening **Edit instance** (and **Add instance**) on API Endpoints keeps `.dialog-content` fully inside the viewport (`rect.top >= 0` and `rect.bottom <= window.innerHeight`) at 1400x900, 1366x768, 1280x720, and short viewports (e.g. 1024x600), for small (MACE/SolSat) and large (>=10 visible field groups) `instance_form` schemas.
- [x] When content exceeds the modal's max height, `.dialog-content` has `scrollHeight > clientHeight` and actually scrolls (`scrollTop` changes, mouse wheel / scrollbar works); after scrolling to the bottom, `Cancel`, `Test connection`, and `Save instance` are inside the viewport and clickable via real pointer hit-testing.
- [x] Running **Test connection** (success and error banner paths) and **Save** validation error banner while modal is open keeps the modal bounded to viewport height and lets the user scroll to see the banner and reach the action buttons.
- [x] At narrow widths (e.g. 390x844), `.dialog-content` fits within the viewport width with no page-level horizontal overflow, and form inputs / action buttons wrap or shrink so actions remain reachable.
- [x] At least one close mechanism is reachable without scrolling (Esc and backdrop click, and `✕` when visible) and `Cancel` works after scrolling; closing and reopening the modal resets state as before (`_ds_close_instance_modal`, prefill, unknown-key preservation).
- [x] `conflict_modal` still opens, closes, and triggers Overwrite/Revert correctly, and fits within small viewports with internal scroll if its message is long.
- [x] `.\scripts\check_dashboard.ps1` (or the dashboard pytest suite excluding pre-existing `test_dev_fixtures.py` drift) passes.

## Tests to add

- Update `dashboard/tests/test_dashboard_accessibility.py`:
  - Keep `:focus-visible` and `max-height` checks (`:36-37`) and add assertions that `MODAL_CSS` (or the modal's stylesheets) defines a `.dialog-content` rule containing viewport-relative `max-height` (`100vh`) and width containment (`max-width` or `min-width`), and does not rely solely on `.bk-modal-content` / `.td-modal-body`.
  - In `test_instance_rows_and_modal_are_keyboard_and_small_viewport_friendly` (or a new test), assert the built Edit modal's stylesheet targets `.dialog-content` and includes the viewport height cap; adjust `modal.scroll is True` only if `scroll=True` is intentionally removed.
- Unit tests in `dashboard/tests/test_dashboard_workspace.py` (or accessibility module):
  - Open Edit modal for both `tpl-mace` and `tpl-solsat-rdiws` (and a template with 10+ `instance_form` fields) via `_ds_open_instance_modal(..., existing=...)` and assert `modal` has the fixed stylesheet, `open is True`, and the Cancel/Test/Save row is present among `modal.objects` (guards against restructuring that drops or detaches the action row).
  - Assert `_build_conflict_modal()` carries the same `.dialog-content` max-height rule.
  - Existing modal prefill / unknown-key / credential / save / test-connection tests in `test_dashboard_workspace.py` must pass unchanged.
- Browser verification during implementation (headless Chrome via CDP against `create_app` with `FakeAdminClient` is sufficient; record results in closure notes like ticket 049):
  - Measure `.dialog-content` `getBoundingClientRect()`, `clientHeight`/`scrollHeight`, and `scrollTop` before/after setting scroll at 1400x900, 1280x720, and 390x844 for a 5-field and a 10+ field instance form, plus after triggering a Test connection banner.
  - Update the manual accessibility/responsive checklist in `docs/dashboard.md` with an explicit "Edit instance modal scrolls internally and exposes Save/Test/Cancel at small viewport heights" step.

## Files likely touched

- `dashboard/transducer_dashboard/workspace_common.py` (`MODAL_CSS`, around `:126-137`)
- `dashboard/transducer_dashboard/workspace_datasources.py` (`_ds_build_instance_modal`, `:842-1135` — modal params, input/action-row responsive classes or widths if needed)
- `dashboard/transducer_dashboard/workspace_settings.py` (`_build_conflict_modal`, `:1112-1142` — only if `max_width`/width override differs from `width=520`)
- `dashboard/tests/test_dashboard_accessibility.py`
- `dashboard/tests/test_dashboard_workspace.py` (only if adding modal structure tests)
- `docs/dashboard.md`

## Implementation notes

- `dashboard/transducer_dashboard/workspace_common.py` (`MODAL_CSS`):
  replaced the ineffective `:host` height cap and `.bk-modal-content, .td-modal-body`
  selectors with rules that match Panel 1.10's real dialog DOM inside the `pn.Modal`
  shadow root:
  - `.dialog-content`: `max-height: calc(100vh - 2rem) !important`,
    `max-width: calc(100vw - 2rem) !important`, `min-width: 0 !important`,
    `overflow-y: auto !important`, `box-sizing: border-box !important`,
    `overflow-wrap: anywhere`. `!important` overrides Panel's inline
    `width`/`min-width` (`620px`/`520px`) and `overflow` styles so narrow viewports
    shrink `.dialog-content` instead of overflowing horizontally.
  - `.dialog-content .td-modal-actions`: `flex-wrap: wrap !important`,
    `min-width: 0 !important`, `max-width: 100% !important`,
    `box-sizing: border-box !important`. Bokeh gives the action `pn.Row` an inline
    `min-width: 360px` (sum of button widths `90 + 140 + 130`); overriding it lets
    the row wrap below 360px of inner dialog width. (Caught and fixed during live
    390x844 verification: before `min-width: 0`, `.dialog-content` had
    `scrollWidth=380` vs `clientWidth=343`.)
  - `FOCUS_CSS` is still included. `scroll=True` is kept on both modals (harmless
    `scrollable` class on the 0-height host; existing test assertion preserved).
    No CSS strings are passed to `max_height`/`max_width`.
  - Whole `.dialog-content` scrolls (no nested inner scrollbars, no sticky wrapper
    complexity); `✕` scrolls with content while `Esc` and backdrop click remain
    reachable at any scroll position and `Cancel` is reachable by scrolling.
- `MODAL_ESCAPE_JS` and `bind_modal_escape(modal)` (`workspace_common.py`):
  live testing showed native `Esc` did **not** close `pn.Modal` in Panel 1.10.0.
  Panel's `ModalView` puts `.dialog-container` inside its shadow root, and the
  bundled `a11y-dialog@7` Escape guard checks
  `document.activeElement.closest('[aria-modal="true"]') === this.$el`.
  `document.activeElement` retargets to the shadow host and `closest()` cannot
  cross shadow boundaries, so `hide()` is never called on Escape.
  `bind_modal_escape` registers `modal.jscallback(open=MODAL_ESCAPE_JS,
  **{"event:modal-dialog-event": MODAL_ESCAPE_JS})`:
  - `event:modal-dialog-event` (`ModalDialogEvent`) is required because opening a
    modal in one batched patch creates the client model with `open: true` without
    firing `change:open`. `open` also fires for client-side changes.
  - While the topmost open model on `window.__tdModalEscStack` receives `Escape`
    (capture phase on `document`), the handler calls `ev.preventDefault()`,
    `ev.stopPropagation()`, and sets `model.open = false`. That syncs `open=False`
    to Python (running normal `param` watchers like `_on_conflict_close`) and
    emits `ModalDialogEvent(open=False)` so `ModalView` calls `A11yDialog.hide()`
    (visual hide, overlay removal, a11y-dialog listener cleanup).
  - Listeners detach idempotently on close/rebind and prune closed or unmounted
    models, so no document keydown listeners leak across open/close cycles.
- `dashboard/transducer_dashboard/workspace_datasources.py`:
  - `_ds_open_instance_modal` now mounts via `self._render()` **before** setting
    `modal.open = True`. Previously `open=True` was set before mount, so the model
    was created already open and `Modal._open` (which emits `ModalDialogEvent`
    when `open` changes on an attached model) never fired, leaving
    `a11y-dialog` focus/close wiring uninitialized on first open.
  - `_ds_build_instance_modal`: all `TextInput` and `PasswordInput` fields use
    `width=None, min_width=0, sizing_mode="stretch_width"` instead of fixed
    `width=300`/`320`; the action `pn.Row` keeps `sizing_mode="stretch_width"` and
    adds `css_classes=["td-form-row", "td-modal-actions"]`; returns
    `bind_modal_escape(modal)`.
- `dashboard/transducer_dashboard/workspace_settings.py`
  (`_build_conflict_modal`): action `pn.Row` gets `css_classes=["td-form-row",
  "td-modal-actions"]` and the modal is passed through `bind_modal_escape`
  (keeps existing `modal.param.watch(self._on_conflict_close, "open")`).
- `dashboard/tests/test_dashboard_accessibility.py`: added `_rule_body`,
  `_assert_viewport_bounded_modal_css` (checks `.dialog-content` rule has `100vh`
  max-height, `100vw` max-width, `min-width: 0`, `overflow-y: auto`, `border-box`,
  and rejects `.bk-modal-content`/`.td-modal-body`), and
  `_assert_instance_modal_structure` (checks `open is True`, `MODAL_CSS`, action
  wrapping/`min-width: 0` CSS, Escape callback registration via
  `panel.links.Callback.registry`, presence of Cancel/Test/Save buttons and the
  `.td-modal-actions` row directly in `modal.objects`, and stretch/zero-min-width
  text/password inputs).
  - `test_instance_rows_and_modal_are_keyboard_and_small_viewport_friendly` now
    checks the real `.dialog-content` rule, not just `"max-height" in sheet`.
  - New `test_edit_and_add_instance_modals_are_viewport_bounded_and_keep_actions`
    opens Edit/Add for `tpl-mace` and `tpl-solsat-rdiws` plus a 14-visible-group
    `tpl-large` via `_ds_open_instance_modal(..., existing=...)`, verifies modal
    structure, Cancel state reset (`_ds_add_modal is None`, `_ds_add_widgets == {}`,
    `_ds_add_instance_id is None`), reopen prefill, and unknown-key/override
    preservation.
  - New `test_conflict_modal_uses_viewport_bounded_stylesheet` verifies
    `_build_conflict_modal()`/`conflict_modal` carry `MODAL_CSS` and the Escape
    callback and that short content opens and Overwrite closes and publishes.
- `docs/dashboard.md`: documented viewport-bounded internal scrolling, wrapping
  action row, stretch inputs, and close affordances for the instance and conflict
  modals, and expanded the manual accessibility/responsive checklist step for
  small/large forms at 1400x900, 1366x768, 1280x720, 1024x600, and 390x844.

## Evidence

- `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\check_dashboard.ps1`
  exit `0`: ruff critical rules clean, ruff contract/smoke tests clean, mypy on 8
  pure contract modules clean, **`724 passed`** in `dashboard/tests` (documented
  `test_dev_fixtures.py` exclusion).
- Targeted suites: `dashboard/tests/test_dashboard_accessibility.py` (`7 passed`)
  and `dashboard/tests/test_dashboard_workspace.py -k "modal or conflict or instance"`
  (`38 passed`); existing `test_dashboard_workspace.py` prefill, credential,
  unknown-key, test-connection, and save tests pass unchanged.
- Live headless Chrome (CDP) verification against `create_app` + uvicorn with real
  login (`/login`), page switch, and real row/button clicks using `FakeAdminClient`
  subclasses (`tpl-mace` 5 visible inputs; `tpl-solsat-rdiws`; `tpl-large` with 15
  visible inputs / 15 text inputs). Chrome emulated `prefers-reduced-motion: reduce`
  so Panel's 200ms-delay/400ms `slide-up` animation (`translateY(10%)` in
  `modal.css`) did not skew settled `getBoundingClientRect()` measurements.
  All 22 recorded checks passed:
  - **Small forms (Edit `mace-tpl-a` and `solsat-a`, Add `tpl-solsat-rdiws` via real
    `Template search` + `Add instance` click)** at 1400x900, 1366x768, 1280x720,
    1024x600:
    - `1400x900`: `rect.top=67.16, bottom=832.84` (`h=765.69`), `maxHeight=868px`,
      `clientHeight=766, scrollHeight=766` (fits without scrolling).
    - `1366x768`: `rect.top=16, bottom=752` (`h=736`, `maxHeight=736px`),
      `clientHeight=736, scrollHeight=766` -> internal scroll (`scrollTop` reaches
      `30` on SolSat's 30px overflow; `78` at 1280x720).
    - `1280x720`: `rect.top=16, bottom=704` (`h=688`), `clientHeight=688`,
      `scrollHeight=766`; at bottom `scrollTop=78`, `Cancel`/`Test connection`/
      `Save instance` buttons at `top=647.55, bottom=678.69` all `inView` and
      `hit` (`elementFromPoint` through shadow roots) true. Real CDP `mouseWheel`
      events also move `scrollTop`.
    - `1024x600` (SolSat Add): `rect.left=202, right=822, top=16, bottom=584`
      (`w=620, h=568`), `clientHeight=568, scrollHeight=766`, `scrollTop=198` at
      bottom; `Cancel`, `Test connection`, `Create instance` all reachable.
  - **Large form (15 visible inputs)** for both Edit (`large-a`) and Add
    (`tpl-large`, verified `templateId` and `inputCount=15`): at all four
    viewports `rect` is bounded (`h=868 / 736 / 688 / 568` for `900 / 768 / 720 /
    600` heights, `top=16`, `bottom=innerHeight-16`), `scrollHeight=1834` >
    `clientHeight`, bottom `scrollTop` = `966 / 1098 / 1146 / 1266` and all three
    action buttons are in view and hit-testable. Cancel and reopen preserved
    `unknown_large_key=[1, 2, 3]` and `extra_5="v5"`.
  - **Banners**: Test connection success (`Info: Connection test succeeded for
    MACE Tpl A.`, `top=106.69..141.83`) and error (`Error: Connection test failed
    for MACE Tpl A: auth failed (HTTP 401)`, `top=36.69..71.83`) keep the 1280x720
    dialog at `top=16, bottom=704` (`clientHeight=688`, `scrollHeight` grows to
    `806`); bottom scroll reaches all buttons. Large Add Save validation banner
    (`Error: Missing required fields: Instance name`) keeps the 1024x600 dialog at
    `16..584` (`scrollHeight` `1834 -> 1874`) with bottom actions reachable.
  - **Close paths and state reset**: `✕` without scrolling, `Esc` without
    scrolling, and backdrop click (`hitClass="dialog-overlay"`) each yield
    `visibleDialogsAfter=0` and `model.open=False`. `Cancel` after scrolling
    yields `_ds_add_modal=None`, `_ds_add_widgets={}`, `_ds_add_instance_id=None`,
    and `visibleDialogsAfter=0`.
  - **Narrow 390x844**: for small Edit (`tpl-mace`), large Edit (`tpl-large`), and
    large Add (`tpl-large`), `.dialog-content` is `rect.left=16, right=374`
    (`w=358`, `maxWidth=358px` = `100vw - 2rem`), `rect.top=16, bottom=828`
    (`h=812`); `clientWidth=343, scrollWidth=343` (zero inner horizontal overflow),
    `document.documentElement.scrollWidth=390 == innerWidth` (no page horizontal
    overflow), all input rects end at `maxInputRight=339` (inside content box), and
    bottom buttons are reachable (`scrollTop=63` small, `1132` large; `scrollHeight`
    `875` small, `1944` large).
  - **Conflict modal**: long message is bounded and scrolls at all four viewports
    (`width=520`, `scrollHeight=1189` at 1400x900/1280x720/1024x600 with
    `clientHeight=868/688/568` and bottom `scrollTop=321/501/621`; at 390x844
    `width=358, clientWidth=scrollWidth=343, clientHeight=812, scrollHeight=1720,
    bottomScrollTop=908`), with `Overwrite` and `Revert to server state` reachable
    at the bottom. Real `Overwrite` click at 1280x720 invoked publish with
    `force=True` for `("scene-x", "fig-x")` and closed the modal with
    `_pending_publish=None`. `Esc` at 1400x900, 1024x600, and 390x844 closed the
    modal (`open=False`, hidden in DOM), ran `_on_conflict_close` cleanup
    (`_pending_publish is None`), and left exactly one active Esc handler while
    open (0 after close). Short message at 1400x900 rendered centered
    (`rect.top=361.22, bottom=538.77`, center offset `0.008px` <= 5px) and real
    `Revert to server state` click dropped `fig-short`.

## Closure notes

- Closed 2026-12-28. All 7 acceptance criteria verified by unit tests, full CI,
  and live headless Chrome pointer/wheel/keyboard interaction. No new CI browser
  dependency, no `instance_form` schema/credential payload changes, and no
  changes to datasources table or page navigation.
- Notable findings fixed along the way:
  1. `pn.Modal` in Panel 1.10 renders `.dialog-content` directly in shadow DOM
     (`height: 0` `:host`), so sizing must target `.dialog-content` with
     `!important` against its inline `width`/`min-width`.
  2. Bokeh's inline `min-width` on `pn.Row` action bars blocks flex wrapping at
     narrow widths unless overridden (`min-width: 0 !important`).
  3. `a11y-dialog@7`'s built-in Escape guard is incompatible with shadow-DOM
     modals due to `document.activeElement` retargeting; `bind_modal_escape`
     bridges Escape through Bokeh's `open` property so Python `open` watchers
     and `A11yDialog.hide()` cleanup both run, and setting `open=True` after
     mounting ensures `ModalDialogEvent` fires on initial open.
- Verification scripts, temporary profiles/state dirs, and Chrome/uvicorn
  processes were cleaned up; no orphan listeners left behind.
