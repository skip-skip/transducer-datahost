from __future__ import annotations

import json
from datetime import UTC, datetime

from transducer_ingest.datasources.scheduler import run_demand_scheduler_once
from transducer_ingest.datasources.demand_planner import plan_dataset_pull
from transducer_ingest.datasources.dataset_demand_store import DatasetDemandRecord
from transducer_ingest.datasources.config_store import DatasourceConfigRecord


class FakeConn:
    def __init__(self):
        self.commits = 0
        self.rollbacks = 0
        self.rows = []
    def commit(self):
        self.commits += 1
    def rollback(self):
        self.rollbacks += 1
    def cursor(self):
        conn = self
        class C:
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
            def execute(self, sql, params=None):
                self._sql = sql
                self._params = params
            def fetchone(self):
                # idempotency check => no existing success
                return None
            def fetchall(self):
                return []
        return C()


def _demand(*, enabled=True, source_id="src1", kind="instance", dataset_id="ds1", refresh_interval_hours=24, aggregation_method="mean", frame=None, window_days=1, window_end_mode="today", window_end_date=None):
    return DatasetDemandRecord(
        dataset_id=dataset_id,
        name=dataset_id.upper(),
        enabled=enabled,
        owner=None,
        description=None,
        tags={},
        target_source_id=source_id,
        target_capability_id="cap1",
        refresh_interval_hours=refresh_interval_hours,
        aggregation_method=aggregation_method,
        window_days=window_days,
        window_end_mode=window_end_mode,
        window_end_date=window_end_date,
        frame=frame or {"size":1, "unit":"hour"},
        filter_definition=[],
        freshness_policy={},
        retention_policy={},
        metadata={},
    )


class FakeDemandStore:
    def __init__(self, conn):
        pass
    def list(self):
        return [_demand()]


class FakeConfigStore:
    def __init__(self, conn):
        pass
    def get(self, config_id):
        return DatasourceConfigRecord(
            config_id=config_id,
            name="S",
            enabled=True,
            endpoint_config={"capabilities":[{"id":"cap1","enabled":True,"side_effects":False,"kind":"pull_window"}]},
            transform_config={},
            metadata={},
            version=1,
            kind="instance",
        )
    def get_status(self, config_id):
        return {}
    def resolve_source_dict(self, rec):
        return rec.to_source_dict()


class FakeCredStore:
    def __init__(self, conn):
        pass


def test_scheduler_reduces_same_bucket_to_one_pull(monkeypatch):
    conn = FakeConn()
    class TwoDemand:
        def __init__(self, conn): pass
        def list(self):
            return [
                _demand(),
                _demand(dataset_id="ds2", refresh_interval_hours=6, frame={"size":1,"unit":"hour"}),
            ]
    monkeypatch.setattr("transducer_ingest.datasources.scheduler.DbDatasetDemandStore", TwoDemand)
    monkeypatch.setattr("transducer_ingest.datasources.scheduler.DbConfigStore", FakeConfigStore)
    monkeypatch.setattr("transducer_ingest.datasources.scheduler.DatasourceCredentialStore", FakeCredStore)
    monkeypatch.setattr("transducer_ingest.datasources.scheduler.SecretResolver", lambda credential_store=None: object())

    res = run_demand_scheduler_once(conn, now=datetime(2026,1,2,15,5,tzinfo=UTC), dry_run=True).to_dict()
    assert len(res["planned"]) == 1
    assert len(res["executed"]) == 1
    p = res["planned"][0]
    assert p["refresh_interval_hours"] == 6  # min wins
    assert sorted(p["contributing_dataset_ids"]) == ["ds1", "ds2"]
    assert p["contributing_dataset_count"] == 2
    assert p["frame"] == {"size":1,"unit":"hour"}
    assert p["window_spec"] == {"window_days":1,"window_end_mode":"today","window_end_date":None}
    assert p["aggregation_window"] == p["frame"]


def test_scheduler_separates_buckets_for_different_agg_window(monkeypatch):
    conn = FakeConn()
    class TwoDemand:
        def __init__(self, conn): pass
        def list(self):
            return [
                _demand(),
                _demand(dataset_id="ds2", refresh_interval_hours=24, aggregation_method="max", frame={"size":15,"unit":"minute"}),
            ]
    monkeypatch.setattr("transducer_ingest.datasources.scheduler.DbDatasetDemandStore", TwoDemand)
    monkeypatch.setattr("transducer_ingest.datasources.scheduler.DbConfigStore", FakeConfigStore)
    monkeypatch.setattr("transducer_ingest.datasources.scheduler.DatasourceCredentialStore", FakeCredStore)
    monkeypatch.setattr("transducer_ingest.datasources.scheduler.SecretResolver", lambda credential_store=None: object())

    res = run_demand_scheduler_once(conn, now=datetime(2026,1,2,15,5,tzinfo=UTC), dry_run=True).to_dict()
    assert len(res["planned"]) == 2
    # same source tick limit means second is deferred by source rate limit
    assert len([e for e in res["executed"] if e.get("status") == "planned"]) == 1
    assert any(s.get("reason") == "source_rate_limited" for s in res["skipped"])
    assert {tuple(sorted(p["frame"].items())) for p in res["planned"]} == {(("size",1),("unit","hour")), (("size",15),("unit","minute"))}


def test_scheduler_dry_run_plans_due_job(monkeypatch):
    conn = FakeConn()
    monkeypatch.setattr("transducer_ingest.datasources.scheduler.DbDatasetDemandStore", FakeDemandStore)
    monkeypatch.setattr("transducer_ingest.datasources.scheduler.DbConfigStore", FakeConfigStore)
    monkeypatch.setattr("transducer_ingest.datasources.scheduler.DatasourceCredentialStore", FakeCredStore)
    monkeypatch.setattr("transducer_ingest.datasources.scheduler.SecretResolver", lambda credential_store=None: object())

    res = run_demand_scheduler_once(conn, now=datetime(2026,1,2,15,5,tzinfo=UTC), dry_run=True).to_dict()
    assert len(res["planned"]) == 1
    assert res["planned"][0]["due"] is True
    assert len(res["executed"]) == 1
    assert res["executed"][0]["status"] == "planned"


def test_scheduler_skips_when_no_active_demand(monkeypatch):
    conn = FakeConn()
    class EmptyDemand:
        def __init__(self, conn): pass
        def list(self): return []
    monkeypatch.setattr("transducer_ingest.datasources.scheduler.DbDatasetDemandStore", EmptyDemand)
    monkeypatch.setattr("transducer_ingest.datasources.scheduler.DbConfigStore", FakeConfigStore)
    monkeypatch.setattr("transducer_ingest.datasources.scheduler.DatasourceCredentialStore", FakeCredStore)
    monkeypatch.setattr("transducer_ingest.datasources.scheduler.SecretResolver", lambda credential_store=None: object())
    res = run_demand_scheduler_once(conn, now=datetime(2026,1,2,15,5,tzinfo=UTC), dry_run=True).to_dict()
    assert res["planned"] == []
    assert res["executed"] == []


def test_scheduler_ignores_template_sources(monkeypatch):
    conn = FakeConn()
    class TemplateConfigStore(FakeConfigStore):
        def get(self, config_id):
            rec = super().get(config_id)
            rec.kind = "template"
            rec.enabled = True
            return rec
    monkeypatch.setattr("transducer_ingest.datasources.scheduler.DbDatasetDemandStore", FakeDemandStore)
    monkeypatch.setattr("transducer_ingest.datasources.scheduler.DbConfigStore", TemplateConfigStore)
    monkeypatch.setattr("transducer_ingest.datasources.scheduler.DatasourceCredentialStore", FakeCredStore)
    monkeypatch.setattr("transducer_ingest.datasources.scheduler.SecretResolver", lambda credential_store=None: object())
    res = run_demand_scheduler_once(conn, now=datetime(2026,1,2,15,5,tzinfo=UTC), dry_run=True).to_dict()
    assert res["executed"] == []
    assert any(s.get("reason") == "template_not_runnable" for s in res["skipped"])


def test_planner_marks_template_not_runnable():
    demand = _demand()
    cfg = DatasourceConfigRecord(
        config_id="tpl1", name="Tpl", enabled=True,
        endpoint_config={"capabilities":[{"id":"cap1","enabled":True,"kind":"pull_window"}]},
        transform_config={}, metadata={}, version=1, kind="template",
    )
    plan = plan_dataset_pull(demand, source_config=cfg, source_state={}, now=datetime(2026,1,2,15,5,tzinfo=UTC))
    assert plan is not None
    assert plan.due is False
    assert plan.reason == "template_not_runnable"


def test_scheduler_skips_already_satisfied_job(monkeypatch):
    conn = FakeConn()
    monkeypatch.setattr("transducer_ingest.datasources.scheduler.DbDatasetDemandStore", FakeDemandStore)
    monkeypatch.setattr("transducer_ingest.datasources.scheduler.DbConfigStore", FakeConfigStore)
    monkeypatch.setattr("transducer_ingest.datasources.scheduler.DatasourceCredentialStore", FakeCredStore)
    monkeypatch.setattr("transducer_ingest.datasources.scheduler.SecretResolver", lambda credential_store=None: object())
    monkeypatch.setattr("transducer_ingest.datasources.scheduler._existing_success_for_job", lambda *a, **k: True)

    res = run_demand_scheduler_once(conn, now=datetime(2026, 1, 2, 15, 5, tzinfo=UTC), dry_run=True).to_dict()
    assert res["planned"][0]["job_key"]
    assert res["executed"] == []
    assert any(s.get("reason") == "already_satisfied" for s in res["skipped"])


def test_scheduler_records_window_spec_and_frame_in_cache_metadata(monkeypatch):
    class RecordingConn(FakeConn):
        def __init__(self):
            super().__init__()
            self.statements: list[tuple[str, tuple]] = []

        def cursor(self):
            cur = super().cursor()
            original_execute = cur.execute

            def execute(sql, params=None):
                self.statements.append((sql, params))
                return original_execute(sql, params)

            cur.execute = execute
            return cur

    conn = RecordingConn()

    class TwoDemand:
        def __init__(self, conn): pass
        def list(self):
            return [_demand(), _demand(dataset_id="ds2", refresh_interval_hours=6)]

    monkeypatch.setattr("transducer_ingest.datasources.scheduler.DbDatasetDemandStore", TwoDemand)
    monkeypatch.setattr("transducer_ingest.datasources.scheduler.DbConfigStore", FakeConfigStore)
    monkeypatch.setattr("transducer_ingest.datasources.scheduler.DatasourceCredentialStore", FakeCredStore)
    monkeypatch.setattr("transducer_ingest.datasources.scheduler.SecretResolver", lambda credential_store=None: object())

    run_demand_scheduler_once(conn, now=datetime(2026, 1, 2, 15, 5, tzinfo=UTC), dry_run=True)

    inserts = [params for sql, params in conn.statements if "INSERT INTO cache.dataset_window" in sql]
    assert len(inserts) == 2  # one provenance row per contributing dataset
    for params in inserts:
        assert json.loads(params[6]) == {"size": 1, "unit": "hour"}
        assert json.loads(params[7]) == {"window_days": 1, "window_end_mode": "today", "window_end_date": None}
        metadata = json.loads(params[11])
        assert sorted(metadata["contributing_dataset_ids"]) == ["ds1", "ds2"]
        assert metadata["frame"] == {"size": 1, "unit": "hour"}
        assert metadata["window_spec"]["window_days"] == 1


def test_scheduler_includes_window_spec_and_fixed_window_job_is_stable(monkeypatch):
    conn = FakeConn()
    class FixedDemand:
        def __init__(self, conn): pass
        def list(self):
            return [_demand(dataset_id="ds1", window_days=2, window_end_mode="fixed_date", window_end_date="2026-01-02", frame={"size":1,"unit":"hour"})]
    monkeypatch.setattr("transducer_ingest.datasources.scheduler.DbDatasetDemandStore", FixedDemand)
    monkeypatch.setattr("transducer_ingest.datasources.scheduler.DbConfigStore", FakeConfigStore)
    monkeypatch.setattr("transducer_ingest.datasources.scheduler.DatasourceCredentialStore", FakeCredStore)
    monkeypatch.setattr("transducer_ingest.datasources.scheduler.SecretResolver", lambda credential_store=None: object())

    a = run_demand_scheduler_once(conn, now=datetime(2026,1,5,15,5,tzinfo=UTC), dry_run=True).to_dict()
    b = run_demand_scheduler_once(conn, now=datetime(2026,1,6,1,0,tzinfo=UTC), dry_run=True).to_dict()
    pa = a["planned"][0]
    pb = b["planned"][0]
    assert pa["window"] == {"start": "2026-01-01T00:00:00Z", "end": "2026-01-03T00:00:00Z"}
    assert pa["window"] == pb["window"]
    assert pa["job_key"] == pb["job_key"]  # deterministic fixed window
    assert pa["window_spec"]["window_end_mode"] == "fixed_date"
    assert pa["frame"] == {"size":1,"unit":"hour"}
