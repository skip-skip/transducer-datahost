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

    def list(self, *, kind=None):
        items = list(self._items.values())
        if kind:
            items = [r for r in items if r.kind == kind]
        return items

    def get(self, config_id):
        return self._items.get(config_id)

    def _template_for(self, record):
        if (record.kind or "instance") != "instance" or not record.template_id:
            return None
        tpl = self.get(record.template_id)
        if tpl is None:
            from transducer_ingest.datasources.errors import ConfigError
            raise ConfigError(f"template_id {record.template_id!r} was not found")
        if tpl.kind != "template":
            from transducer_ingest.datasources.errors import ConfigError
            raise ConfigError("template_id must reference a config with kind='template'")
        return tpl.to_source_dict()

    def parse_record(self, record, *, require_runnable=False):
        from transducer_ingest.datasources.config import parse_source_config
        return parse_source_config(
            record.to_source_dict(),
            path=f"db:{record.config_id}",
            template=self._template_for(record),
            require_runnable=require_runnable,
        )

    def create(self, record, *, actor=None):
        if record.config_id in self._items:
            raise Exception("duplicate key")
        self.parse_record(record, require_runnable=False)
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
        self.parse_record(record, require_runnable=False)
        existing.name = record.name
        existing.enabled = record.enabled
        existing.kind = record.kind
        existing.template_id = record.template_id
        existing.endpoint_config = record.endpoint_config
        existing.transform_config = record.transform_config
        existing.metadata = record.metadata
        existing.instance_bindings = record.instance_bindings
        existing.instance_overrides = record.instance_overrides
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

def _template_body():
    return {
        "config_id": "tpl1",
        "name": "Template 1",
        "enabled": True,
        "kind": "template",
        "endpoint_config": {
            "api_name": "MACE WebComm",
            "protocol": "http",
            "connector": {"type": "http_pull", "engine": "python_httpx", "base_url": "https://example.test", "path": "/download", "method": "GET"},
            "auth": {"type": "basic"},
            "credential_schema": {"type": "basic", "required_fields": ["username", "password"]},
            "request": {"params": {"start-date": "{cursor.last}"}},
            "response": {"format": "csv", "expect": {"success_status": 200}},
            "cursor": {"type": "timestamp", "field": "timestamp_iso"},
            "provenance": {"source_type": "vendor_cloud", "default_timezone": "UTC"},
            "capabilities": [{"id": "download_csv", "kind": "pull_window", "enabled": True}],
        },
        "transform_config": {
            "type": "mace_webcomm_csv",
            "input_schema": "mace_csv_v1",
            "input": {"format": "csv"},
            "target": {"kind": "observation_result"},
            "identity": {
                "observation_key_template": "{source_id}:{location_code}:{parameter}:{observed_at}",
                "source_record_key_template": "{source_id}:{location_code}:{observed_at}:{parameter}",
            },
            "mappings": [
                {"source": {"field": "Date/Time"}, "target": "observed_at", "transform": "timestamp", "required": True},
                {"source": {"field": "Value"}, "target": "value", "transform": "float", "required": True},
                {"const": "water_level", "target": "parameter"},
                {"const": "m", "target": "unit"},
                {"const": "loc1", "target": "location_code"},
            ],
        },
        "metadata": {"tags": {"vendor": "mace"}},
    }


def _instance_body():
    return {
        "config_id": "inst1",
        "name": "Instance 1",
        "enabled": True,
        "kind": "instance",
        "template_id": "tpl1",
        "endpoint_config": {},
        "transform_config": {},
        "instance_bindings": {"username": "env:MACE_USER", "password": "env:MACE_PASS"},
        "instance_overrides": {"endpoint": {"request": {"params": {"start-date": "{cursor.last}", "site": "A"}}}},
        "metadata": {"tags": {"site": "A"}},
    }


def test_template_instance_crud_and_validation(monkeypatch):
    client = _client(monkeypatch)

    r = client.post("/admin/v1/datasources", json=_template_body(), headers=AUTH)
    assert r.status_code == 201
    tpl = r.json()
    assert tpl["kind"] == "template"
    assert tpl["runnable"] is False

    # template validates without runtime secret refs
    r = client.post("/admin/v1/datasources/tpl1/validate", headers=AUTH)
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["kind"] == "template"
    assert body["runnable"] is False

    # template is not runnable for connection test
    r = client.post("/admin/v1/datasources/tpl1/test-connection", headers=AUTH)
    assert r.status_code == 200
    assert r.json()["ok"] is False
    assert "not runnable" in r.json()["error"].lower()

    # instance missing bindings fails validation clearly
    bad = _instance_body()
    bad["instance_bindings"] = {"username": "env:MACE_USER"}
    r = client.post("/admin/v1/datasources", json=bad, headers=AUTH)
    assert r.status_code == 400
    assert "password" in r.json()["error"]["message"].lower()

    # valid instance-from-template works without copying template config
    r = client.post("/admin/v1/datasources", json=_instance_body(), headers=AUTH)
    assert r.status_code == 201
    inst = r.json()
    assert inst["kind"] == "instance"
    assert inst["template_id"] == "tpl1"
    assert inst["instance_bindings"]["username"] == "env:MACE_USER"

    r = client.get("/admin/v1/datasources?kind=template", headers=AUTH)
    assert r.status_code == 200
    assert r.json()["count"] == 1
    assert r.json()["items"][0]["config_id"] == "tpl1"

    r = client.get("/admin/v1/datasources?kind=instance", headers=AUTH)
    assert r.status_code == 200
    assert r.json()["count"] == 1
    assert r.json()["items"][0]["config_id"] == "inst1"

    r = client.get("/admin/v1/datasources/inst1/status", headers=AUTH)
    assert r.status_code == 200
    assert r.json()["runnable"] is True

    r = client.get("/admin/v1/datasources/tpl1/status", headers=AUTH)
    assert r.status_code == 200
    assert r.json()["runnable"] is False
    assert r.json()["status"] is None

def test_db_config_store_parse_record_template_smoke():
    from transducer_ingest.datasources.config_store import DatasourceConfigRecord, DbConfigStore

    store = DbConfigStore(conn=None)
    b = _template_body()
    rec = DatasourceConfigRecord(
        config_id=b["config_id"],
        name=b["name"],
        enabled=True,
        endpoint_config=b["endpoint_config"],
        transform_config=b["transform_config"],
        metadata=b["metadata"],
        version=1,
        kind="template",
        template_id=None,
        instance_bindings={},
        instance_overrides={},
    )
    cfg = store.parse_record(rec, require_runnable=False)
    assert cfg.kind == "template"
    assert cfg.id == "tpl1"
