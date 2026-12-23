# 046 - Observation results chart adapter (Phase 10 frontend)

- Status: closed
- Priority: high
- Owner: unassigned
- Related: `docs/roadmap.md` (Phase 10), `docs/decisions.md` (`ADR-029`), `docs/dashboard.md`, `dashboard/transducer_dashboard/read_client.py`, `dashboard/transducer_dashboard/chart_templates.py`, `dashboard/transducer_dashboard/workspace.py`

## Goal

Add a frontend data-source adapter so charts can use Phase 10 observation results (`/results/points`) without regressing existing legacy logger charts.

## Scope

- Introduce a normalized chart query model in the dashboard (window, points, grouping, y/aggregation, template mapping, filters) with adapters for:
  - legacy grouped points/charts (current default),
  - observation results (`ReadClient.result_points()` / future chart endpoints as available).
- Gate observation-results mode behind a feature flag/config defaulting to legacy behavior until the backend chart/render contract is ready for full parity.
- Expose source-aware filter/mapping options only when observation-results mode is active (source type, parameter, fraction, detection flag, location/serial/channel as supported).
- Define and handle nondetect plotting semantics in UI (`include_nondetects`/`plot_value` behavior) with clear labels.
- Keep existing logger chart behavior unchanged when legacy mode is active.
- Add tests for adapter parameter mapping, legacy fallback/default behavior, and unsupported-field handling.

## Non-goals

- No big-bang removal of legacy `/points` chart path before VM verification/cutover.
- No DB schema or migration changes.
- No full redesign of figure settings UI beyond fields needed for source-aware charting.
- No React rewrite.

## Design questions / assumptions

- `ReadClient.result_points()` exists, but chart PNG/Bokeh/legend rendering endpoints are still legacy-oriented; this ticket may require coordinated backend chart endpoint work or a narrow client-side rendering path. Prefer server-side parity if feasible.
- Template/catalog metadata may need to distinguish legacy vs observation field availability.
- Default must remain safe for current production users (legacy logger charts).

## Acceptance criteria

- [x] Dashboard has an explicit chart data-source adapter/feature flag with legacy as default.
- [ ] Observation-results query mapping supports supported filters (`source_type`, `parameter`, `fraction_type`, `detection_flag`, location/serial/channel, `include_nondetects`).
- [x] Legacy chart behavior is unchanged in default mode.
- [x] UI labels clearly distinguish observation-result fields/nondetect behavior from legacy logger fields.
- [x] Tests cover adapter mapping and fallback behavior.
- [x] Docs note the feature flag/migration status and remaining backend contract work.

## Files likely touched

- `dashboard/transducer_dashboard/read_client.py`
- `dashboard/transducer_dashboard/chart_templates.py`
- `dashboard/transducer_dashboard/workspace.py`
- `dashboard/transducer_dashboard/settings.py`
- `dashboard/tests/test_dashboard_read_client.py`
- `dashboard/tests/test_dashboard_chart_templates.py`
- `dashboard/tests/test_dashboard_workspace.py`
- `docs/dashboard.md`
- `docs/roadmap.md`
