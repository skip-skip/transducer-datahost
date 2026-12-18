from __future__ import annotations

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


def _demand(*, enabled=True, source_id="src1", kind="instance"):
    return DatasetDemandRecord(
        dataset_id="ds1",
        name="DS1",
        enabled=enabled,
        owner=None,
        description=None,
        tags={},
        target_source_id=source_id,
        target_capability_id="cap1",
        refresh_interval_hours=24,
        aggregation_method="mean",
        aggregation_window={"type":"rolling_hours","hours":24},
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
                DatasetDemandRecord(
                    dataset_id="ds2", name="DS2", enabled=True, owner=None, description=None, tags={},
                    target_source_id="src1", target_capability_id="cap1", refresh_interval_hours=6,
                    aggregation_method="mean", aggregation_window={"type":"rolling_hours","hours":24},
                    filter_definition=[{"field":"location_code","op":"eq","value":"X"}],
                    freshness_policy={}, retention_policy={}, metadata={},
                ),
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


def test_scheduler_separates_buckets_for_different_agg_window(monkeypatch):
    conn = FakeConn()
    class TwoDemand:
        def __init__(self, conn): pass
        def list(self):
            return [
                _demand(),
                DatasetDemandRecord(
                    dataset_id="ds2", name="DS2", enabled=True, owner=None, description=None, tags={},
                    target_source_id="src1", target_capability_id="cap1", refresh_interval_hours=24,
                    aggregation_method="max", aggregation_window={"type":"rolling_hours","hours":1},
                    filter_definition=[], freshness_policy={}, retention_policy={}, metadata={},
                ),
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
