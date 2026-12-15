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


class FakeStore:
    shared_items = {}

    def __init__(self, conn):
        self.conn = conn
        self._items = self.__class__.shared_items

    def list(self):
        return list(self._items.values())

    def get(self, config_id):
        return self._items.get(config_id)

    def create(self, record, *, actor=None):
        if record.config_id in self._items:
            raise Exception("duplicate key")
        record.created_at = "2026-01-01T00:00:00+00:00"
        record.updated_at = record.created_at
        record.updated_by = actor
        self._items[record.config_id] = record
        return record

    def update(self, record, *, actor=None, expected_version=None):
        existing = self._items.get(record.config_id)
        if existing is None:
            from transducer_ingest.datasources.errors import ConfigError

            raise ConfigError(f"datasource config not found: {record.config_id}")
        if expected_version is not None and existing.version != expected_version:
            from transducer_ingest.datasources.errors import ConfigError

            raise ConfigError(
                "version conflict for "
                f"{record.config_id}: expected {expected_version}, current {existing.version}"
            )
        existing.name = record.name
        existing.enabled = record.enabled
        existing.endpoint_config = record.endpoint_config
        existing.transform_config = record.transform_config
        existing.metadata = record.metadata
        existing.version = existing.version + 1
        existing.updated_by = actor
        return existing

    def delete(self, config_id):
        return self._items.pop(config_id, None) is not None

    def get_status(self, config_id):
        return {"config_id": config_id, "cursor_state": {}, "last_test_ok": None}

    def record_test(self, config_id, *, ok, summary):
        self.last_test = (config_id, ok, summary)

    def list_runs(self, config_id, *, limit=50):
        return []


class FakeCredStore:
    def __init__(self, conn, master_key=None):
        pass

    def list_metadata(self):
        return []

    def put_secret(self, **kw):
        class M:
            def to_dict(self_):
                return {k: v for k, v in kw.items() if k != "payload"} | {
                    "status": "active",
                    "version": 1,
                    "created_at": None,
                    "updated_at": None,
                    "last_rotated_at": None,
                }

        return M()

    def get_metadata(self, credential_id):
        if credential_id == "exists":

            class M:
                def to_dict(self_):
                    return {
                        "credential_id": "exists",
                        "name": "n",
                        "kind": "generic",
                        "provider": "manual",
                        "scope": None,
                        "status": "active",
                        "version": 1,
                        "created_at": None,
                        "updated_at": None,
                        "last_rotated_at": None,
                    }

            return M()
        return None

    def delete(self, credential_id):
        return credential_id == "exists"


def _client(monkeypatch):
    FakeStore.shared_items = {}
    monkeypatch.setattr("psycopg.connect", lambda *a, **k: FakeConn())
    monkeypatch.setattr("transducer_ingest.datasources.config_store.DbConfigStore", FakeStore)
    monkeypatch.setattr(
        "transducer_ingest.datasources.credential_store.DatasourceCredentialStore", FakeCredStore
    )
    app = create_admin_app(make_settings())
    return TestClient(app)


AUTH = {"Authorization": "Bearer secret-token"}


def test_auth_required(monkeypatch):
    client = _client(monkeypatch)
    r = client.get("/admin/v1/datasources")
    assert r.status_code == 401


def test_datasource_crud(monkeypatch):
    client = _client(monkeypatch)
    body = {
        "config_id": "src1",
        "name": "Source 1",
        "enabled": True,
        "endpoint_config": {
            "connector": {
                "type": "http_pull",
                "engine": "python_httpx",
                "base_url": "https://example.test",
                "path": "/d",
                "method": "GET",
            },
            "auth": {"type": "none"},
            "request": {},
            "response": {"format": "csv"},
            "cursor": {"type": "timestamp", "key": "k"},
            "provenance": {
                "source_type": "instrument_continuous",
                "location_code": "L1",
                "default_timezone": "UTC",
            },
        },
        "transform_config": {
            "type": "mace_webcomm_csv",
            "identity": {"source_event_key": "e", "source_record_key": "r", "observation_key": "o"},
            "target": {"kind": "observation_result"},
        },
        "metadata": {},
    }
    r = client.post("/admin/v1/datasources", json=body, headers=AUTH)
    assert r.status_code == 201
    got = r.json()
    assert got["config_id"] == "src1"
    assert got["version"] == 1

    r = client.get("/admin/v1/datasources", headers=AUTH)
    assert r.status_code == 200
    assert r.json()["count"] == 1

    r = client.get("/admin/v1/datasources/src1", headers=AUTH)
    assert r.status_code == 200
    assert "status" in r.json()

    body["name"] = "Renamed"
    body["version"] = 1
    r = client.put("/admin/v1/datasources/src1", json=body, headers=AUTH)
    assert r.status_code == 200
    assert r.json()["version"] == 2

    r = client.delete("/admin/v1/datasources/src1", headers=AUTH)
    assert r.status_code == 200
    assert r.json()["deleted"] is True


def test_credential_endpoints_redact_payload(monkeypatch):
    client = _client(monkeypatch)
    r = client.post(
        "/admin/v1/credentials",
        json={
            "credential_id": "c1",
            "name": "Cred",
            "kind": "basic",
            "provider": "manual",
            "scope": None,
            "payload": {"username": "u1", "password": "p-secret"},
        },
        headers=AUTH,
    )
    assert r.status_code == 201
    body = r.json()
    assert "payload" not in body
    assert "password" not in str(body)
    assert "p-secret" not in str(body)

    r = client.get("/admin/v1/credentials/exists", headers=AUTH)
    assert r.status_code == 200
    assert "p-secret" not in str(r.json())

    r = client.delete("/admin/v1/credentials/exists", headers=AUTH)
    assert r.status_code == 200
