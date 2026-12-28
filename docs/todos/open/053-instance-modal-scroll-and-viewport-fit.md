# 053 - Instance modal content overflows viewport and is not scrollable

- Status: open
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

- [ ] Opening **Edit instance** (and **Add instance**) on API Endpoints keeps `.dialog-content` fully inside the viewport (`rect.top >= 0` and `rect.bottom <= window.innerHeight`) at 1400x900, 1366x768, 1280x720, and short viewports (e.g. 1024x600), for small (MACE/SolSat) and large (>=10 visible field groups) `instance_form` schemas.
- [ ] When content exceeds the modal's max height, `.dialog-content` has `scrollHeight > clientHeight` and actually scrolls (`scrollTop` changes, mouse wheel / scrollbar works); after scrolling to the bottom, `Cancel`, `Test connection`, and `Save instance` are inside the viewport and clickable via real pointer hit-testing.
- [ ] Running **Test connection** (success and error banner paths) and **Save** validation error banner while modal is open keeps the modal bounded to viewport height and lets the user scroll to see the banner and reach the action buttons.
- [ ] At narrow widths (e.g. 390x844), `.dialog-content` fits within the viewport width with no page-level horizontal overflow, and form inputs / action buttons wrap or shrink so actions remain reachable.
- [ ] At least one close mechanism is reachable without scrolling (Esc and backdrop click, and `✕` when visible) and `Cancel` works after scrolling; closing and reopening the modal resets state as before (`_ds_close_instance_modal`, prefill, unknown-key preservation).
- [ ] `conflict_modal` still opens, closes, and triggers Overwrite/Revert correctly, and fits within small viewports with internal scroll if its message is long.
- [ ] `.\scripts\check_dashboard.ps1` (or the dashboard pytest suite excluding pre-existing `test_dev_fixtures.py` drift) passes.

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
