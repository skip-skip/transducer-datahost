from __future__ import annotations

import pytest

from transducer_ingest.datasources.dataset_demand_store import (
    default_capability_for_source,
    validate_dataset_demand_payload,
    validate_filter_definition,
)
from transducer_ingest.datasources.errors import ConfigError


class FakeConfigStore:
    def __init__(self, rec):
        self.rec = rec

    def get(self, config_id):
        if self.rec and self.rec.config_id == config_id:
            return self.rec
        return None


class FakeCfg:
    def __init__(self, config_id="mace-example", enabled=True):
        self.config_id = config_id
        self.enabled = enabled
        self.name = "MACE"
        self.metadata = {}

    def to_source_dict(self):
        return {
            "version": 2,
            "source": {"id": self.config_id, "name": self.name, "api_name": "mace_webcomm", "enabled": self.enabled},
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


def _payload(**overrides):
    base = {
        "dataset_id": "ds-level-hourly",
        "name": "SC-2560 Level hourly",
        "enabled": True,
        "target_source_id": "mace-example",
        "target_capability_id": "download_window",
        "refresh_interval_hours": 1,
        "aggregation_method": "mean",
        "window_days": 1,
        "window_end_mode": "today",
        "window_end_date": None,
        "frame": {"size": 1, "unit": "hour"},
        "filter_definition": [
            {"field": "location_code", "op": "eq", "value": "SC-2560"},
            {"field": "parameter", "op": "eq", "value": "LEVEL"},
        ],
    }
    base.update(overrides)
    return base


def test_validate_dataset_demand_payload_ok():
    rec = validate_dataset_demand_payload(_payload(), config_store=FakeConfigStore(FakeCfg()))
    assert rec.dataset_id == "ds-level-hourly"
    assert rec.refresh_interval_hours == 1
    assert rec.frame["unit"] == "hour"
    assert rec.aggregation_window["unit"] == "hour"  # compat alias
    assert rec.window_days == 1
    assert rec.window_end_mode == "today"
    assert rec.filter_definition[0]["field"] == "location_code"


def test_validate_accepts_legacy_aggregation_window_as_frame():
    payload = _payload()
    payload.pop("frame", None)
    payload["aggregation_window"] = {"size": 15, "unit": "minute"}
    rec = validate_dataset_demand_payload(payload, config_store=FakeConfigStore(FakeCfg()))
    assert rec.frame == {"size": 15, "unit": "minute"}


def test_validate_rejects_non_hour_increment():
    with pytest.raises(ConfigError) as exc:
        validate_dataset_demand_payload(_payload(refresh_interval_hours=0))
    assert "refresh_interval_hours" in str(exc.value)


def test_validate_rejects_bad_aggregation_method():
    with pytest.raises(ConfigError) as exc:
        validate_dataset_demand_payload(_payload(aggregation_method="median"))
    assert "aggregation_method" in str(exc.value)


def test_validate_rejects_bad_frame_unit():
    with pytest.raises(ConfigError) as exc:
        validate_dataset_demand_payload(_payload(frame={"size": 5, "unit": "week"}))
    assert "frame.unit" in str(exc.value)


def test_validate_rejects_bad_window_spec():
    with pytest.raises(ConfigError):
        validate_dataset_demand_payload(_payload(window_days=0))
    with pytest.raises(ConfigError):
        validate_dataset_demand_payload(_payload(window_end_mode="fixed_date", window_end_date=None))
    with pytest.raises(ConfigError):
        validate_dataset_demand_payload(_payload(window_end_mode="today", window_end_date="2026-01-01"))


def test_validate_rejects_noncanonical_filter_field():
    with pytest.raises(ConfigError) as exc:
        validate_filter_definition([{"field": "serial", "op": "eq", "value": "x"}])
    assert "canonical" in str(exc.value)


def test_validate_rejects_missing_target_capability():
    with pytest.raises(ConfigError) as exc:
        validate_dataset_demand_payload(_payload(target_capability_id="nope"), config_store=FakeConfigStore(FakeCfg()))
    assert "target_capability_id" in str(exc.value)


def test_validate_rejects_disabled_source():
    with pytest.raises(ConfigError) as exc:
        validate_dataset_demand_payload(_payload(), config_store=FakeConfigStore(FakeCfg(enabled=False)))
    assert "disabled" in str(exc.value)

def test_default_capability_prefers_non_side_effect_window():
    cfg = FakeCfg()
    assert default_capability_for_source(cfg) == "download_window"

class FakeTemplateCfg:
    def __init__(self, config_id='tpl-mace', enabled=True):
        self.config_id = config_id
        self.enabled = enabled
        self.name = 'MACE template'
        self.kind = 'template'
        self.template_id = None
        self.metadata = {}

    def to_source_dict(self):
        return {
            'version': 2,
            'source': {'id': self.config_id, 'name': self.name, 'api_name': 'mace_webcomm', 'enabled': self.enabled, 'kind': 'template'},
            'endpoint': {
                'api_name': 'mace_webcomm',
                'protocol': 'https',
                'connector': {'type': 'http_pull', 'engine': 'python_httpx', 'base_url': 'https://example.test'},
                'auth': {'type': 'basic', 'username': 'binding:username', 'password': 'binding:password'},
                'credential_schema': {'type': 'basic', 'required_fields': ['username', 'password']},
                'capabilities': [
                    {'id': 'download_window', 'kind': 'pull_window', 'method': 'GET', 'path': '/download', 'side_effects': False, 'replayable': True, 'enabled': True}
                ],
                'request': {'params': {}},
                'response': {'format': 'csv'},
                'provenance': {'source_type': 'instrument_continuous', 'location_code': 'SC-2560', 'default_timezone': 'America/New_York'},
            },
            'transform': {
                'type': 'mace_webcomm_csv',
                'input_schema': 'mace_webcomm_csv_v1',
                'input': {},
                'identity': {'source_event_key': 'a', 'source_record_key': 'b', 'observation_key': 'c'},
                'target': {'kind': 'observation_result'},
                'mappings': [
                    {'target': 'observed_at', 'source': {'column': 'DateTime'}, 'required': True},
                    {'target': 'location_code', 'const': 'SC-2560', 'required': True},
                    {'target': 'parameter', 'const': 'LEVEL', 'required': True},
                    {'target': 'unit', 'const': 'm', 'required': True},
                    {'target': 'value', 'source': {'column': 'Level'}, 'required': True},
                ],
            },
        }


class FakeInstanceCfg:
    def __init__(self, config_id='mace-inst-1', template_id='tpl-mace', enabled=True):
        self.config_id = config_id
        self.enabled = enabled
        self.name = 'Mace instance'
        self.kind = 'instance'
        self.template_id = template_id
        self.metadata = {}
        self.endpoint_config = {}
        self.transform_config = {}
        self.instance_bindings = {'username': 'cred:1:username', 'password': 'cred:2:password'}
        self.instance_overrides = {}

    def to_source_dict(self):
        return {
            'version': 2,
            'source': {'id': self.config_id, 'name': self.name, 'api_name': 'mace_webcomm', 'enabled': self.enabled, 'kind': 'instance', 'template_id': self.template_id},
            'endpoint': {},
            'transform': {},
            'metadata': {},
            'instance_bindings': self.instance_bindings,
            'instance_overrides': self.instance_overrides,
        }


class FakeTemplateAwareConfigStore:
    def __init__(self, recs):
        self.recs = {r.config_id: r for r in recs}

    def get(self, config_id):
        return self.recs.get(config_id)

    def parse_record(self, record, *, require_runnable=False):
        from transducer_ingest.datasources.config import parse_source_config
        template = None
        if getattr(record, 'kind', 'instance') == 'instance' and getattr(record, 'template_id', None):
            tpl = self.get(record.template_id)
            if tpl is None:
                raise ConfigError(f"template_id {record.template_id!r} was not found", field='template_id')
            template = tpl.to_source_dict()
        return parse_source_config(record.to_source_dict(), path=f'db:{record.config_id}', template=template, require_runnable=require_runnable)


def test_default_capability_resolves_template_backed_instance():
    store = FakeTemplateAwareConfigStore([FakeTemplateCfg(), FakeInstanceCfg()])
    inst = store.get('mace-inst-1')
    assert default_capability_for_source(inst, config_store=store) == 'download_window'


def test_validate_dataset_demand_payload_resolves_template_backed_instance():
    store = FakeTemplateAwareConfigStore([FakeTemplateCfg(), FakeInstanceCfg()])
    rec = validate_dataset_demand_payload(_payload(target_source_id='mace-inst-1', target_capability_id='download_window'), config_store=store)
    assert rec.target_source_id == 'mace-inst-1'
    assert rec.target_capability_id == 'download_window'
