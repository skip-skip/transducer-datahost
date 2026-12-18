from __future__ import annotations

from datetime import UTC, datetime

from transducer_ingest.datasources.demand_planner import (
    is_due,
    make_bucket_identity,
    make_bucket_job_key,
    make_job_key,
    plan_dataset_pull,
    plan_reduced_source_pulls,
    window_for_hourly_cadence,
    window_for_spec,
)
from transducer_ingest.datasources.dataset_demand_store import DatasetDemandRecord


class FakeCfg:
    def __init__(self, config_id="mace-example", enabled=True, *, side_effects=False, cap_enabled=True, kind="pull_window"):
        self.config_id = config_id
        self.enabled = enabled
        self.endpoint_config = {
            "capabilities": [
                {"id": "download_window", "kind": kind, "enabled": cap_enabled, "side_effects": side_effects}
            ]
        }


def _demand(**overrides):
    base = dict(
        dataset_id="ds1",
        name="DS1",
        enabled=True,
        owner=None,
        description=None,
        tags={},
        target_source_id="mace-example",
        target_capability_id="download_window",
        refresh_interval_hours=1,
        aggregation_method="mean",
        window_days=1,
        window_end_mode="today",
        window_end_date=None,
        frame={"size": 1, "unit": "hour"},
        filter_definition=[],
        freshness_policy={},
        retention_policy={},
        metadata={},
    )
    base.update(overrides)
    return DatasetDemandRecord(**base)


def test_window_for_hourly_cadence_is_deterministic():
    now = datetime(2026, 1, 2, 15, 37, tzinfo=UTC)
    w = window_for_hourly_cadence(now=now, refresh_interval_hours=1, lookback_hours=0)
    assert w == {"start": "2026-01-02T14:00:00Z", "end": "2026-01-02T15:00:00Z"}


def test_window_for_spec_today_is_sliding_and_deterministic():
    now = datetime(2026, 1, 2, 15, 37, tzinfo=UTC)
    w = window_for_spec(now=now, window_days=2, window_end_mode="today", window_end_date=None)
    assert w == {"start": "2025-12-31T15:00:00Z", "end": "2026-01-02T15:00:00Z"}
    # Boundary advances with the UTC hour, producing a new job key.
    later = datetime(2026, 1, 2, 16, 5, tzinfo=UTC)
    w2 = window_for_spec(now=later, window_days=2, window_end_mode="today", window_end_date=None)
    assert w2["end"] == "2026-01-02T16:00:00Z"
    spec = {"window_days": 2, "window_end_mode": "today", "window_end_date": None}
    k1 = make_bucket_job_key(source_id="s", capability_id="c", window=w, aggregation_method="mean", frame={"size":1,"unit":"hour"}, window_spec=spec)
    k2 = make_bucket_job_key(source_id="s", capability_id="c", window=w2, aggregation_method="mean", frame={"size":1,"unit":"hour"}, window_spec=spec)
    assert k1 != k2


def test_window_for_spec_fixed_date_is_exact_day_range():
    now = datetime(2026, 1, 9, 12, 0, tzinfo=UTC)  # should not affect fixed window
    w = window_for_spec(now=now, window_days=2, window_end_mode="fixed_date", window_end_date="2026-01-02")
    assert w == {"start": "2026-01-01T00:00:00Z", "end": "2026-01-03T00:00:00Z"}


def test_is_due_when_no_last_success():
    assert is_due(now=datetime(2026,1,2,tzinfo=UTC), refresh_interval_hours=1, last_success_at=None) is True


def test_not_due_when_recent_success():
    now = datetime(2026, 1, 2, 15, 5, tzinfo=UTC)
    assert is_due(now=now, refresh_interval_hours=1, last_success_at="2026-01-02T14:30:00Z") is False


def test_plan_due_pull_has_job_key_and_window():
    plan = plan_dataset_pull(_demand(), source_config=FakeCfg(), source_state=None, now=datetime(2026,1,2,15,5,tzinfo=UTC))
    assert plan is not None
    assert plan.due is True
    assert plan.reason == "due"
    assert plan.window["end"] == "2026-01-02T15:00:00Z"
    assert plan.window["start"] == "2026-01-01T15:00:00Z"
    assert plan.window_spec == {"window_days": 1, "window_end_mode": "today", "window_end_date": None}
    assert plan.frame == {"size": 1, "unit": "hour"}
    assert len(plan.job_key) == 64


def test_plan_skips_disabled_dataset():
    plan = plan_dataset_pull(_demand(enabled=False), source_config=FakeCfg(), source_state=None, now=datetime(2026,1,2,15,5,tzinfo=UTC))
    assert plan.reason == "dataset_disabled"
    assert plan.due is False


def test_plan_blocks_side_effect_capability_by_default():
    plan = plan_dataset_pull(_demand(), source_config=FakeCfg(side_effects=True), source_state=None, now=datetime(2026,1,2,15,5,tzinfo=UTC))
    assert plan.reason == "side_effect_blocked"
    assert plan.due is False


def test_job_key_changes_with_window():
    a = make_job_key(dataset_id="ds1", source_id="s", capability_id="c", window={"start":"a","end":"b"}, aggregation_method="mean", frame={"size":1,"unit":"hour"})
    b = make_job_key(dataset_id="ds1", source_id="s", capability_id="c", window={"start":"a","end":"c"}, aggregation_method="mean", frame={"size":1,"unit":"hour"})
    assert a != b


def test_bucket_job_key_ignores_dataset_and_normalizes_frame():
    a = make_bucket_job_key(source_id="s", capability_id="c", window={"start":"a","end":"b"}, aggregation_method="MEAN", frame={"size":1,"unit":"HOUR"})
    b = make_bucket_job_key(source_id="s", capability_id="c", window={"start":"a","end":"b"}, aggregation_method="mean", frame={"size":1,"unit":"hour"})
    assert a == b


def test_bucket_identity_separates_window_spec_and_frame():
    base = dict(source_id="s", capability_id="c", aggregation_method="mean")
    a = make_bucket_identity(**base, frame={"size":1,"unit":"hour"}, window_spec={"window_days":1,"window_end_mode":"today","window_end_date":None})
    b = make_bucket_identity(**base, frame={"size":15,"unit":"minute"}, window_spec={"window_days":1,"window_end_mode":"today","window_end_date":None})
    c = make_bucket_identity(**base, frame={"size":1,"unit":"hour"}, window_spec={"window_days":2,"window_end_mode":"today","window_end_date":None})
    d = make_bucket_identity(**base, frame={"size":1,"unit":"hour"}, window_spec={"window_days":1,"window_end_mode":"fixed_date","window_end_date":"2026-01-02"})
    assert len({a,b,c,d}) == 4


def test_plan_reduced_source_pulls_collapses_same_bucket_and_min_refresh():
    now = datetime(2026,1,2,15,5,tzinfo=UTC)
    d1 = _demand(dataset_id="ds1", refresh_interval_hours=6)
    d2 = _demand(dataset_id="ds2", refresh_interval_hours=2, filter_definition=[{"field":"location_code","op":"eq","value":"X"}])
    cfg = FakeCfg()
    reduced, skipped = plan_reduced_source_pulls([d1, d2], source_configs={"mace-example": cfg}, source_states={"mace-example": None}, now=now)
    assert not skipped
    assert len(reduced) == 1
    p = reduced[0]
    assert p.refresh_interval_hours == 2  # min wins
    assert p.due is True
    # Coverage window comes from spec: 1-day sliding window ending at UTC hour floor.
    assert p.window == {"start": "2026-01-01T15:00:00Z", "end": "2026-01-02T15:00:00Z"}
    assert sorted(p.contributing_dataset_ids or []) == ["ds1", "ds2"]
    assert p.job_key == p.bucket_key


def test_plan_reduced_source_pulls_separates_different_frames_and_windows():
    now = datetime(2026,1,2,15,5,tzinfo=UTC)
    d1 = _demand(dataset_id="ds1", aggregation_method="mean", frame={"size":1,"unit":"hour"})
    d2 = _demand(dataset_id="ds2", aggregation_method="max", frame={"size":15,"unit":"minute"})
    d3 = _demand(dataset_id="ds3", aggregation_method="mean", frame={"size":1,"unit":"hour"}, window_days=2)
    cfg = FakeCfg()
    reduced, skipped = plan_reduced_source_pulls([d1, d2, d3], source_configs={"mace-example": cfg}, source_states={"mace-example": None}, now=now)
    assert not skipped
    assert len(reduced) == 3
    assert {(p.aggregation_method, tuple(sorted(p.frame.items())), p.window_spec["window_days"]) for p in reduced} == {
        ("mean", (("size",1),("unit","hour")), 1),
        ("max", (("size",15),("unit","minute")), 1),
        ("mean", (("size",1),("unit","hour")), 2),
    }


def test_plan_reduced_source_pulls_no_active_demands():
    reduced, skipped = plan_reduced_source_pulls([], source_configs={}, source_states={}, now=datetime(2026,1,2,15,5,tzinfo=UTC))
    assert reduced == []
    assert skipped == []


def test_plan_reduced_source_pulls_is_idempotent():
    now = datetime(2026,1,2,15,5,tzinfo=UTC)
    d1 = _demand(dataset_id="ds1", refresh_interval_hours=2)
    d2 = _demand(dataset_id="ds2", refresh_interval_hours=6)
    cfg = FakeCfg()
    a, sa = plan_reduced_source_pulls([d1, d2], source_configs={"mace-example": cfg}, source_states={"mace-example": None}, now=now)
    b, sb = plan_reduced_source_pulls([d1, d2], source_configs={"mace-example": cfg}, source_states={"mace-example": None}, now=now)
    assert [p.to_dict() for p in a] == [p.to_dict() for p in b]
    assert sa == sb == []
    assert len(a) == 1
    assert a[0].job_key == b[0].job_key
