from __future__ import annotations

from datetime import UTC, datetime

from transducer_ingest.datasources.scheduler import run_demand_scheduler_once
from transducer_ingest.datasources.dataset_demand_store import DatasetDemandRecord


class FakeCursor:
    def __init__(self, conn):
        self.conn = conn
        self._rows = []
    def execute(self, sql, params=None):
        self.conn.calls.append((sql, params))
        sqln = " ".join(sql.split())
        if sqln.startswith("SELECT 1 FROM ingest.datasource_run"):
            # no previous success
            self._rows = []
        else:
            self._rows = []
    def fetchone(self):
        return self._rows[0] if self._rows else None
    def fetchall(self):
        return list(self._rows)
    def __enter__(self):
        return self
    def __exit__(self, *a):
        return False


class FakeConn:
    def __init__(self):
        self.calls = []
        self.committed = False
        self.rolled_back = False
    def cursor(self):
        return FakeCursor(self)
    def commit(self):
        self.committed = True
    def rollback(self):
        self.rolled_back = True
    def transaction(self):
        class T:
            def __enter__(self_): return self_
            def __exit__(self_, *a): return False
        return T()


class FakeCfg:
    config_id = "mace-example"
    name = "MACE"
    enabled = True
    endpoint_config = {"capabilities": [{"id":"download_window","kind":"pull_window","enabled":True,"side_effects":False}]}
    transform_config = {}
    metadata = {}
    version = 2
    def to_source_dict(self):
        return {"version":2,"source":{"id":"mace-example","name":"MACE","api_name":"mace_webcomm","enabled":True},"endpoint":self.endpoint_config,"transform":self.transform_config}


class FakeConfigStore:
    def __init__(self, conn): pass
    def get(self, config_id): return FakeCfg() if config_id=="mace-example" else None
    def get_status(self, config_id): return None


class FakeDemandStore:
    def __init__(self, conn): pass
    def list(self):
        return [DatasetDemandRecord(
            dataset_id="ds1", name="DS1", enabled=True, owner=None, description=None, tags={},
            target_source_id="mace-example", target_capability_id="download_window", refresh_interval_hours=1,
            aggregation_method="mean", aggregation_window={"size":1,"unit":"hour"}, filter_definition=[], freshness_policy={}, retention_policy={}, metadata={}
        )]


class FakeCredStore:
    def __init__(self, conn): pass


def test_scheduler_dry_run_plans_due_job(monkeypatch):
    conn = FakeConn()
    monkeypatch.setattr("transducer_ingest.datasources.scheduler.DbDatasetDemandStore", FakeDemandStore)
    monkeypatch.setattr("transducer_ingest.datasources.scheduler.DbConfigStore", FakeConfigStore)
    monkeypatch.setattr("transducer_ingest.datasources.scheduler.DatasourceCredentialStore", FakeCredStore)
    monkeypatch.setattr("transducer_ingest.datasources.scheduler.SecretResolver", lambda credential_store=None: object())

    res = run_demand_scheduler_once(conn, now=datetime(2026,1,2,15,5,tzinfo=UTC), dry_run=True).to_dict()
    assert len(res["planned"]) == 1
    assert len(res["executed"]) == 1
    assert res["executed"][0]["status"] == "planned"
    assert res["executed"][0]["dataset_id"] == "ds1"


def test_scheduler_skips_when_no_active_demand(monkeypatch):
    conn = FakeConn()
    class EmptyDemand(FakeDemandStore):
        def list(self): return []
    monkeypatch.setattr("transducer_ingest.datasources.scheduler.DbDatasetDemandStore", EmptyDemand)
    monkeypatch.setattr("transducer_ingest.datasources.scheduler.DbConfigStore", FakeConfigStore)
    monkeypatch.setattr("transducer_ingest.datasources.scheduler.DatasourceCredentialStore", FakeCredStore)
    monkeypatch.setattr("transducer_ingest.datasources.scheduler.SecretResolver", lambda credential_store=None: object())
    res = run_demand_scheduler_once(conn, now=datetime(2026,1,2,15,5,tzinfo=UTC), dry_run=True).to_dict()
    assert res["planned"] == []
    assert res["executed"] == []
