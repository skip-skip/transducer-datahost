from __future__ import annotations

import sys
import types

# admin app lazily imports psycopg; provide stub if not installed in test env.
if "psycopg" not in sys.modules:
    try:
        import psycopg  # noqa: F401
    except Exception:
        mod = types.ModuleType("psycopg")
        mod.connect = lambda *a, **k: None
        sys.modules["psycopg"] = mod

from fastapi.testclient import TestClient

from transducer_ingest.service.admin_app import create_admin_app
from transducer_ingest.service.admin_settings import AdminApiSettings


def make_settings():
    return AdminApiSettings(
        host="localhost",
        port=5432,
        dbname="t",
        user="u",
        password="p",
        tokens={"admin": "secret-token"},
        docs_enabled=False,
    )


class FakeConn:
    def transaction(self):
        class T:
            def __enter__(self_):
                return self_
            def __exit__(self_, *a):
                return False
        return T()
    def close(self):
        pass


class FakeConfigRecord:
    config_id = "mace-example"
    name = "MACE"
    enabled = True
    endpoint_config = {}
    transform_config = {}
    metadata = {}
    version = 2

    def to_source_dict(self):
        return {
            "version": 2,
            "source": {"id": "mace-example", "name": "MACE", "api_name": "mace_webcomm", "enabled": True},
            "endpoint": {
                "api_name": "mace_webcomm",
                "protocol": "https",
                "connector": {"type": "http_pull", "engine": "python_httpx", "base_url": "https://x"},
                "auth": {"type": "basic", "username": "env:U", "password": "env:P"},
                "credential_schema": {"type": "basic", "required_fields": ["username", "password"]},
                "capabilities": [
                    {"id": "download_window", "kind": "pull_window", "method": "GET", "path": "/download", "side_effects": False, "replayable": True, "enabled": True}
                ],
                "request": {"params": {}},
                "response": {"format": "csv"},
                "provenance": {"source_type": "instrument_continuous", "location_code": "SC-2560", "default_timezone": "America/New_York"},
            },
            "transform": {
                "type": "mace_webcomm_csv",
                "input_schema": "mace_webcomm_csv_v1",
                "input": {},
                "identity": {"source_event_key": "a", "source_record_key": "b", "observation_key": "c"},
                "target": {"kind": "observation_result"},
                "mappings": [
                    {"target": "observed_at", "source": {"column": "DateTime"}, "required": True},
                    {"target": "location_code", "const": "SC-2560", "required": True},
                    {"target": "parameter", "const": "LEVEL", "required": True},
                    {"target": "unit", "const": "m", "required": True},
                    {"target": "value", "source": {"column": "Level"}, "required": True},
                ],
            },
        }


class FakeConfigStore:
    def __init__(self, conn):
        self.conn = conn
    def get(self, config_id):
        return FakeConfigRecord() if config_id == "mace-example" else None


class FakeDemandStore:
    items = {}
    def __init__(self, conn):
        self.conn = conn
    def list(self):
        return list(self.items.values())
    def list_for_dataset(self, dataset_id):
        return [v for k,v in self.items.items() if getattr(v,'dataset_id',None)==dataset_id]
    def get(self, dataset_id, target_source_id=None):
        if target_source_id is None:
            for k,v in self.items.items():
                if getattr(v,'dataset_id',None)==dataset_id:
                    return v
            return None
        return self.items.get((dataset_id, target_source_id))
    def upsert(self, rec, actor=None):
        rec.updated_by = actor
        rec.created_by = rec.created_by or actor
        self.items[(rec.dataset_id, rec.target_source_id)] = rec
        return rec
    def delete(self, dataset_id, target_source_id=None):
        if target_source_id is None:
            keys=[k for k in list(self.items.keys()) if isinstance(k,tuple) and k[0]==dataset_id]
            for k in keys: self.items.pop(k,None)
            return bool(keys)
        return self.items.pop((dataset_id, target_source_id), None) is not None
    def sync_dataset_sources(self, *, dataset_id, name, sources, sync, config_store, actor=None):
        # minimal fake: upsert one record per source
        from transducer_ingest.datasources.dataset_demand_store import validate_dataset_demand_payload
        upserted=[]
        for sid in sources:
            rec = validate_dataset_demand_payload({
                'dataset_id': dataset_id,
                'name': name,
                'enabled': bool(sync.get('enabled', True)),
                'target_source_id': sid,
                'target_capability_id': 'download_window',
                'refresh_interval_hours': int(sync.get('refresh_interval_hours',1)),
                'aggregation_method': str(sync.get('aggregation_method','mean')),
                'window_days': sync.get('window_days', 1),
                'window_end_mode': sync.get('window_end_mode', 'today'),
                'window_end_date': sync.get('window_end_date'),
                'frame': sync.get('frame', sync.get('aggregation_window', {'size':1,'unit':'hour'})),
                'filter_definition': [],
            }, config_store=config_store)
            upserted.append(self.upsert(rec, actor=actor).to_api_dict())
        # delete missing
        keep=set(sources)
        for k in [k for k in list(self.items.keys()) if isinstance(k,tuple) and k[0]==dataset_id and k[1] not in keep]:
            self.items.pop(k,None)
        return {'dataset_id': dataset_id, 'upserted': upserted, 'deleted_count': 0, 'source_count': len(sources)}


def test_dataset_demand_crud(monkeypatch):
    monkeypatch.setattr("psycopg.connect", lambda *a, **k: FakeConn())
    monkeypatch.setattr("transducer_ingest.datasources.config_store.DbConfigStore", FakeConfigStore)
    monkeypatch.setattr("transducer_ingest.datasources.dataset_demand_store.DbDatasetDemandStore", FakeDemandStore)
    FakeDemandStore.items = {}

    app = create_admin_app(make_settings())
    client = TestClient(app)
    headers = {"Authorization": "Bearer secret-token"}
    payload = {
        "dataset_id": "ds1",
        "name": "DS1",
        "enabled": True,
        "target_source_id": "mace-example",
        "target_capability_id": "download_window",
        "refresh_interval_hours": 1,
        "aggregation_method": "mean",
        "aggregation_window": {"size": 1, "unit": "hour"},
        "filter_definition": [{"field": "location_code", "op": "eq", "value": "SC-2560"}],
    }

    r = client.post("/admin/v1/dataset-demands", json=payload, headers=headers)
    assert r.status_code == 201
    assert r.json()["dataset_id"] == "ds1"

    r = client.get("/admin/v1/dataset-demands", headers=headers)
    assert r.status_code == 200
    assert r.json()["count"] == 1

    bad = dict(payload)
    bad["refresh_interval_hours"] = 0
    r = client.post("/admin/v1/dataset-demands", json=bad, headers=headers)
    assert r.status_code == 400

    r = client.delete("/admin/v1/dataset-demands/ds1", headers=headers)
    assert r.status_code == 200


def test_dataset_demand_sync(monkeypatch):
    monkeypatch.setattr("psycopg.connect", lambda *a, **k: FakeConn())
    monkeypatch.setattr("transducer_ingest.datasources.config_store.DbConfigStore", FakeConfigStore)
    monkeypatch.setattr("transducer_ingest.datasources.dataset_demand_store.DbDatasetDemandStore", FakeDemandStore)
    FakeDemandStore.items = {}

    app = create_admin_app(make_settings())
    client = TestClient(app)
    headers = {"Authorization": "Bearer secret-token"}
    payload = {
        "dataset_id": "ds1",
        "name": "DS1",
        "sources": ["mace-example"],
        "sync": {
            "enabled": True,
            "refresh_interval_hours": 2,
            "aggregation_method": "max",
            "window_days": 3,
            "window_end_mode": "fixed_date",
            "window_end_date": "2026-01-02",
            "frame": {"size": 15, "unit": "minute"},
        },
    }
    r = client.post("/admin/v1/dataset-demands/sync", json=payload, headers=headers)
    assert r.status_code == 200
    body = r.json()
    assert body["dataset_id"] == "ds1"
    assert body["source_count"] == 1
    assert body["upserted"][0]["target_source_id"] == "mace-example"
    assert body["upserted"][0]["refresh_interval_hours"] == 2
    assert body["upserted"][0]["aggregation_method"] == "max"
    assert body["upserted"][0]["window_days"] == 3
    assert body["upserted"][0]["window_end_mode"] == "fixed_date"
    assert body["upserted"][0]["window_end_date"] == "2026-01-02"
    assert body["upserted"][0]["frame"] == {"size": 15, "unit": "minute"}
    assert body["upserted"][0]["aggregation_window"] == {"size": 15, "unit": "minute"}

    # idempotent
    r = client.post("/admin/v1/dataset-demands/sync", json=payload, headers=headers)
    assert r.status_code == 200
    r = client.get("/admin/v1/dataset-demands", headers=headers)
    assert r.json()["count"] == 1

    # clear sources deletes demand rows
    payload["sources"] = []
    r = client.post("/admin/v1/dataset-demands/sync", json=payload, headers=headers)
    assert r.status_code == 200
    r = client.get("/admin/v1/dataset-demands", headers=headers)
    assert r.json()["count"] == 0


def test_dataset_demand_sync_rejects_unknown_source(monkeypatch):
    monkeypatch.setattr("psycopg.connect", lambda *a, **k: FakeConn())
    monkeypatch.setattr("transducer_ingest.datasources.config_store.DbConfigStore", FakeConfigStore)
    monkeypatch.setattr("transducer_ingest.datasources.dataset_demand_store.DbDatasetDemandStore", FakeDemandStore)
    FakeDemandStore.items = {}

    app = create_admin_app(make_settings())
    client = TestClient(app)
    headers = {"Authorization": "Bearer secret-token"}
    payload = {
        "dataset_id": "ds1",
        "name": "DS1",
        "sources": ["missing-source"],
        "sync": {"enabled": True, "refresh_interval_hours": 1, "aggregation_method": "mean", "window_days": 1, "window_end_mode": "today", "frame": {"size": 1, "unit": "hour"}},
    }
    r = client.post("/admin/v1/dataset-demands/sync", json=payload, headers=headers)
    assert r.status_code == 400
    assert "target_source_id" in str(r.json())
