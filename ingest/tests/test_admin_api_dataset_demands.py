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
    def get(self, dataset_id):
        return self.items.get(dataset_id)
    def upsert(self, rec, actor=None):
        rec.updated_by = actor
        rec.created_by = rec.created_by or actor
        self.items[rec.dataset_id] = rec
        return rec
    def delete(self, dataset_id):
        return self.items.pop(dataset_id, None) is not None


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
