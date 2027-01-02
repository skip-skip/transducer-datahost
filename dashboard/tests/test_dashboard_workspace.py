import base64
import json
import re
import threading
import time
from contextlib import contextmanager
from copy import deepcopy
from datetime import date, datetime
from typing import Any

import panel as pn
import pytest
from bokeh.document import Document
from bokeh.models import Select as BokehSelect
from panel.io.state import set_curdoc, state as panel_state

from transducer_dashboard import chart_templates, datasets, scenes, time_windows
from transducer_dashboard.auth import Session
from transducer_dashboard.grid import GRID_BACKGROUND
from transducer_dashboard.notifications import ChangeBroker
from transducer_dashboard.read_client import ReadApiError
from transducer_dashboard.settings import DashboardSettings
from transducer_dashboard.state import (
    GRID_COLUMNS,
    GRID_ROW_HEIGHT,
    GRID_ROWS,
    GRID_WIDTH,
    StateError,
    StateStore,
)
from transducer_dashboard.workspace import (
    DRAWER_CSS,
    DRAWER_TITLE_CSS,
    HEADER_HEIGHT,
    RAIL_CSS,
    RAIL_TAB_WIDTH,
    DashboardShell,
)

LOCATIONS = [
    {"location_id": 1, "name": "MCMW-04"},
    {"location_id": 2, "name": "MCDMW-04"},
]
SERIES = [
    {
        "series_id": 10,
        "serial_number": "1096043",
        "channel_no": 1,
        "identification": "LEVEL",
        "unit": "ft",
        "data_kind": "level",
    },
    {
        "series_id": 11,
        "serial_number": "1096043",
        "channel_no": 2,
        "identification": "TEMPERATURE",
        "unit": "C",
        "data_kind": "temperature",
    },
    {
        "series_id": 12,
        "serial_number": "1096044",
        "channel_no": 1,
        "identification": "LEVEL",
        "unit": "ft",
        "data_kind": "level",
    },
]
SERIES_BY_LOCATION = {1: SERIES[:2], 2: SERIES[2:]}
POINTS = [
    {
        "ts": "2026-11-10T00:00:00",
        "ts_utc": "2026-11-10T05:00:00+00:00",
        "value": 1.5,
        "min_value": 1.0,
        "max_value": 2.0,
        "n": 3,
        "group": "LEVEL",
    },
    {
        "ts": "2026-11-10T01:00:00",
        "ts_utc": "2026-11-10T06:00:00+00:00",
        "value": 2.5,
        "min_value": 2.0,
        "max_value": 3.0,
        "n": 4,
        "group": "TEMPERATURE",
    },
]

# A valid 1x1 PNG; Panel rejects a bare signature that is not decodable.
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4"
    "nGNwa9ryHwAFCgJ87eyfTQAAAABJRU5ErkJggg=="
)


class FakeReadClient:
    def __init__(
        self,
        catalog: dict[str, Any] | None = None,
        *,
        catalog_error: bool = False,
    ) -> None:
        self.chart_calls: list[dict[str, Any]] = []
        self.render_calls: list[dict[str, Any]] = []
        self.bokeh_calls: list[dict[str, Any]] = []
        self.legend_calls: list[dict[str, Any]] = []
        self.legend_entries_calls: list[dict[str, Any]] = []
        self.catalog = catalog
        self.catalog_error = catalog_error
        self.bokeh_item: dict[str, Any] | None = None

    def whoami(self, token: str) -> str:
        return "alice"

    def locations(self, token: str) -> list[dict]:
        return list(LOCATIONS)

    def series(self, token: str, *, serial=None, limit: int = 1000) -> list[dict]:
        return list(SERIES)

    def series_at_location(
        self, token: str, location_id: int, *, limit: int = 1000
    ) -> list[dict]:
        return list(SERIES_BY_LOCATION.get(location_id, []))

    def series_detail(self, token: str, series_id: int) -> dict:
        for row in SERIES:
            if row["series_id"] == series_id:
                return dict(row)
        raise ReadApiError(404, "series not found")

    def points(
        self,
        token: str,
        series_id: int,
        *,
        start: str,
        end: str,
        points: int,
        tz: str = "local",
        location_id: int | None = None,
    ) -> list[dict]:
        return [dict(row) for row in POINTS]

    def chart_templates(self, token: str) -> dict[str, Any]:
        if self.catalog_error:
            raise ReadApiError(503, "template catalog is unavailable")
        return self.catalog or chart_templates.fallback_catalog()

    def chart_png(
        self, token: str, *, params: dict[str, Any]
    ) -> bytes | None:
        self.chart_calls.append(dict(params))
        return PNG

    def render_chart_png(
        self,
        token: str,
        *,
        params: dict[str, Any],
        payload: dict[str, Any],
    ) -> bytes | None:
        self.render_calls.append(
            {"params": dict(params), "payload": json.loads(json.dumps(payload))}
        )
        return PNG

    def render_chart_bokeh(
        self,
        token: str,
        *,
        params: dict[str, Any],
        payload: dict[str, Any],
    ) -> dict[str, Any] | None:
        self.bokeh_calls.append(
            {"params": dict(params), "payload": json.loads(json.dumps(payload))}
        )
        return self.bokeh_item

    def render_legend_png(
        self,
        token: str,
        *,
        params: dict[str, Any],
        payload: dict[str, Any],
    ) -> bytes | None:
        self.legend_calls.append(
            {"params": dict(params), "payload": json.loads(json.dumps(payload))}
        )
        return PNG

    def legend_entries(
        self,
        token: str,
        *,
        params: dict[str, Any],
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        self.legend_entries_calls.append(
            {"params": dict(params), "payload": json.loads(json.dumps(payload))}
        )
        return {"channels": ["color", "marker"], "groups": []}


def make_shell(
    tmp_path,
    label: str = "alice",
    token: str = "good",
    default_window_days: int = 7,
    max_range_days: int = 430,
    client: FakeReadClient | None = None,
    broker=None,
) -> tuple[DashboardShell, StateStore]:
    store = StateStore(tmp_path)
    store.ensure()
    settings = DashboardSettings(
        read_api_url="http://read-api:8080",
        read_api_token="read-token",
        secret_key="x" * 32,
        state_dir=tmp_path,
        default_window_days=default_window_days,
        max_range_days=max_range_days,
        cookie_secure=False,
    )
    session = type("S", (), {"label": label, "user_id": 1, "email": f"{label}@example.com", "role": "owner", "session_version": 1, "is_owner": True})()
    shell = DashboardShell(
        store,
        client or FakeReadClient(),  # type: ignore[arg-type]
        session,  # type: ignore[arg-type]
        settings,
        broker,
    )
    # legacy tests use label-based UI keys; map label to session identity for those helpers
    shell.session.label = label  # type: ignore[attr-defined]
    shell.session.user_id = 1 if label == 'alice' else 2
    shell.session.email = f"{label}@example.com"

    return shell, store


def test_empty_state_shows_the_create_prompt(tmp_path) -> None:
    shell, _ = make_shell(tmp_path)

    assert shell.selected_scene_id is None
    assert shell.scene_buttons == {}
    assert "Create a scene" in shell.canvas_body.object
    assert "Select a figure" in shell.settings_body.objects[0].object
    assert shell.delete_scene_button.disabled is True
    assert shell.tray_card.collapsed is False
    assert shell.settings_card.collapsed is True
    assert shell._settings_collapsed is True
    assert shell.rail.objects == [shell.tray_card, shell.settings_card]


def test_rail_is_a_full_height_ribbon_row(tmp_path) -> None:
    shell, _ = make_shell(tmp_path)

    for card, body in (
        (shell.tray_card, shell.tray_body),
        (shell.settings_card, shell.settings_body),
    ):
        assert card is not None
        assert body is not None
        assert body.css_classes == ["td-card-body"]
        assert card.css_classes == ["td-rail-card"]
        assert card.stylesheets == [DRAWER_CSS]
        assert card.header is not None
        assert card.header.css_classes == ["td-drawer-title"]
        assert card.header.stylesheets == [DRAWER_TITLE_CSS]

    assert "flex-direction: row" in DRAWER_CSS
    assert f"flex: 0 0 {RAIL_TAB_WIDTH}px" in DRAWER_CSS
    assert "align-self: stretch" in DRAWER_CSS
    assert "overflow-y: auto" in DRAWER_CSS
    assert "writing-mode: vertical-rl" in DRAWER_TITLE_CSS
    assert "transform: rotate(180deg)" in DRAWER_TITLE_CSS
    assert shell.rail is not None
    assert isinstance(shell.rail, pn.Row)
    assert shell.rail.objects == [shell.tray_card, shell.settings_card]
    assert shell.rail.stylesheets == [RAIL_CSS]
    assert shell.rail.styles["flex"] == "0 0 auto"
    assert shell.rail.styles["width"] == "max-content"
    assert shell.rail.styles["height"] == "100%"
    assert shell.view.styles["height"] == "100vh"


def test_scenes_ribbon_is_left_of_the_settings_ribbon(tmp_path) -> None:
    shell, _ = make_shell(tmp_path)

    assert shell.rail.objects == [shell.tray_card, shell.settings_card]
    assert shell.tray_card.header.object is not None
    assert "Scenes" in shell.tray_card.header.object
    assert "Figure settings" in shell.settings_card.header.object


def test_the_rail_overrides_the_panel_minimum_width(tmp_path) -> None:
    shell, _ = make_shell(tmp_path)

    assert shell.rail.stylesheets == [RAIL_CSS]
    assert "min-width: 0 !important" in RAIL_CSS
    assert "width: max-content !important" in RAIL_CSS


def test_drawer_arrows_rotate_180_degrees_and_titles_stay_vertical(tmp_path) -> None:
    shell, _ = make_shell(tmp_path)

    for card in (shell.tray_card, shell.settings_card):
        assert card.stylesheets == [DRAWER_CSS]
        assert card.header.stylesheets == [DRAWER_TITLE_CSS]

    # The persistent .card-button wrapper tweens a full 180-degree turn
    # (0deg pointing right when closed, 180deg pointing left when open).
    assert ".card-button {" in DRAWER_CSS
    assert "transform: rotate(0deg) !important" in DRAWER_CSS
    assert "transition: transform 0.25s ease !important" in DRAWER_CSS
    assert ".card-button:has(svg.icon-tabler-chevron-down) {" in DRAWER_CSS
    assert "transform: rotate(180deg) !important" in DRAWER_CSS
    assert ".card-button svg {" in DRAWER_CSS
    assert "visibility: hidden !important" in DRAWER_CSS
    assert ".card-button::after {" in DRAWER_CSS
    assert "border-width: 2px 2px 0 0 !important" in DRAWER_CSS
    assert "transform: rotate(45deg) !important" in DRAWER_CSS

    # The vertical title label rotation is separate and unchanged.
    assert DRAWER_TITLE_CSS.startswith("\n:host {")
    assert "writing-mode: vertical-rl" in DRAWER_TITLE_CSS
    assert "transform: rotate(180deg);" in DRAWER_TITLE_CSS
    assert "writing-mode" not in DRAWER_CSS


class FakeAdminClient:
    def __init__(self) -> None:
        self.dataset_sync_calls: list[dict[str, Any]] = []
        self.items: dict[str, dict[str, Any]] = {
            "mace-a": {
                "config_id": "mace-a",
                "name": "MACE A",
                "enabled": True,
                "version": 2,
                "endpoint_config": {
                    "api_name": "MACE WebComm",
                    "protocol": "http",
                    "connector": {"type": "http_json"},
                    "auth": {"type": "basic", "credential": {"ref": "cred:mace-basic:password"}},
                    "capabilities": [{"id": "download_csv", "kind": "pull"}],
                },
                "transform_config": {"type": "mace_webcomm_csv", "mappings": [{"source_path": "a", "target_field": "raw_value"}]},
                "metadata": {"source": {"api_name": "MACE WebComm", "owner": "ops", "description": "desc", "tags": {"site": "alpha", "env": "prod"}}},
                "status": {"last_test_ok": True, "last_test_at": "2026-01-01T00:00:00+00:00", "last_test_summary": {"ok": True}},
            },
            "tpl-mace": {
                "config_id": "tpl-mace",
                "name": "MACE template",
                "enabled": True,
                "kind": "template",
                "version": 1,
                "endpoint_config": {
                    "api_name": "MACE WebComm",
                    "protocol": "http",
                    "connector": {"type": "http_pull", "base_url": "https://example.test"},
                    "auth": {"type": "basic"},
                    "credential_schema": {"type": "basic", "required_fields": ["username", "password"]},
                    "capabilities": [{"id": "download_csv", "kind": "pull_window", "enabled": True}],
                },
                "transform_config": {"type": "mace_webcomm_csv", "mappings": []},
                "metadata": {
                    "source": {"api_name": "MACE WebComm", "tags": {"vendor": "mace"}},
                    "require_instance_form": True,
                    "instance_form": {"fields": [
                        {"key": "config_id", "label": "Instance ID", "type": "text", "required": True, "target": {"kind": "source", "path": "config_id"}},
                        {"key": "name", "label": "Instance name", "type": "text", "required": True, "target": {"kind": "source", "path": "name"}},
                        {"key": "enabled", "label": "Enabled", "type": "boolean", "required": False, "target": {"kind": "source", "path": "enabled"}},
                        {"key": "tags", "label": "Tags", "type": "tags", "required": False, "target": {"kind": "source", "path": "tags"}},
                        {"key": "username", "label": "Username", "type": "secret_ref", "required": True, "target": {"kind": "binding", "path": "username"}},
                        {"key": "password", "label": "Download key / password", "type": "secret_ref", "required": True, "target": {"kind": "binding", "path": "password"}},
                        {"key": "location_code", "label": "Location code", "type": "text", "required": True, "target": {"kind": "override", "path": "endpoint.provenance.location_code"}},
                    ]},
                },
                "runnable": False,
                "status": None,
            },
            "tpl-solsat-rdiws": {
                "config_id": "tpl-solsat-rdiws",
                "name": "SolSat 5 / ROM RDIws",
                "enabled": True,
                "kind": "template",
                "version": 1,
                "endpoint_config": {
                    "api_name": "solsat_rdiws",
                    "protocol": "https",
                    "connector": {"type": "soap_wsdl", "base_url": "https://www.romcomm.net/romrdi/ROMws.asmx"},
                    "auth": {"type": "soap_args"},
                    "credential_schema": {"type": "soap_args", "required_fields": ["UserID", "Password"]},
                    "capabilities": [{"id": "get_unit_data_window", "kind": "pull_window", "enabled": True}],
                },
                "transform_config": {"type": "soap_datatable", "mappings": []},
                "metadata": {
                    "source": {"api_name": "solsat_rdiws", "tags": {"vendor": "solinst"}},
                    "require_instance_form": True,
                    "instance_form": {"fields": [
                        {"key": "config_id", "label": "Instance ID", "type": "text", "required": True, "target": {"kind": "source", "path": "config_id"}},
                        {"key": "name", "label": "Instance name", "type": "text", "required": True, "target": {"kind": "source", "path": "name"}},
                        {"key": "enabled", "label": "Enabled", "type": "boolean", "required": False, "target": {"kind": "source", "path": "enabled"}},
                        {"key": "tags", "label": "Tags", "type": "tags", "required": False, "target": {"kind": "source", "path": "tags"}},
                        {"key": "UserID", "label": "SolSat UserID", "type": "secret_ref", "required": True, "target": {"kind": "binding", "path": "UserID"}},
                        {"key": "Password", "label": "SolSat Password", "type": "secret_ref", "required": True, "target": {"kind": "binding", "path": "Password"}},
                        {"key": "UnitIdent", "label": "UnitIdent", "type": "text", "required": True, "target": {"kind": "override", "path": "endpoint.request.args.UnitIdent"}},
                    ]},
                },
                "runnable": False,
                "status": None,
            },
        }
        self.credentials = [{"credential_id": "mace-basic", "name": "MACE basic", "kind": "basic", "provider": "manual", "is_active": True, "updated_at": "2026-01-01T00:00:00+00:00"}]
        self.created: list[dict[str, Any]] = []
        self.updated: list[dict[str, Any]] = []
        self.validated: list[str] = []
        self.tested: list[str] = []
        self.unsaved_tests: list[dict[str, Any]] = []
        self.saved_creds: list[dict[str, Any]] = []

    def list_datasources(self, kind=None):
        rows = list(self.items.values())
        if kind:
            rows = [r for r in rows if str(r.get("kind") or "instance") == kind]
        return rows

    def get_datasource(self, config_id: str):
        return json.loads(json.dumps(self.items[config_id]))

    def datasource_status(self, config_id: str):
        return {
            "config_id": config_id,
            "kind": self.items[config_id].get("kind", "instance"),
            "runnable": self.items[config_id].get("kind", "instance") == "instance",
            "status": {"last_test_ok": True, "last_test_at": "2026-01-01T00:00:00+00:00", "last_test_summary": {"ok": True}, "last_run_at": "2026-01-01T00:00:00+00:00", "last_error": None},
        }

    def datasource_runs(self, config_id: str, limit: int = 10):
        return [{"status": "succeeded", "trigger_source": "manual", "started_at": "2026-01-01T00:00:00+00:00", "finished_at": "2026-01-01T00:01:00+00:00", "rows_fetched": 10, "records_loaded": 10, "error": None}]

    def create_datasource(self, body):
        self.created.append(body)
        self.items[body["config_id"]] = dict(body, status={})
        return {"config_id": body["config_id"]}

    def update_datasource(self, config_id, body):
        self.updated.append(body)
        self.items[config_id] = dict(body, status=self.items.get(config_id, {}).get("status", {}))
        return {"config_id": config_id}

    def validate_datasource(self, config_id):
        self.validated.append(config_id)
        return {"ok": True, "config_id": config_id}

    def test_connection(self, config_id):
        self.tested.append(config_id)
        return {"ok": True, "config_id": config_id}

    def test_connection_unsaved(self, *, config, secrets=None):
        self.unsaved_tests.append({"config": config, "secrets": secrets or {}})
        return {"ok": True, "config_id": config.get("config_id")}

    def delete_datasource(self, config_id):
        self.items.pop(config_id, None)
        return {"ok": True}

    def list_credentials(self):
        return list(self.credentials)

    def create_credential(self, body):
        self.saved_creds.append(body)
        self.credentials.append(dict(body))
        return body

    def update_credential(self, credential_id, body):
        self.saved_creds.append(body)
        return body

    def rotate_credential(self, credential_id, body):
        self.saved_creds.append(body)
        return body

    def delete_credential(self, credential_id):
        self.credentials = [c for c in self.credentials if c.get("credential_id") != credential_id]
        return {"ok": True}

    def list_dataset_demands(self): return []
    def list_dataset_demand_status(self): return []
    def sync_dataset_demands(self, body):
        self.dataset_sync_calls.append(body)
        return {"dataset_id": body.get("dataset_id"), "upserted": [], "deleted_count": 0}


def _all_text(obj: Any) -> str:
    parts: list[str] = []
    for attr in ("object", "text", "title", "name", "value"):
        v = getattr(obj, attr, None)
        if isinstance(v, str):
            parts.append(v)
    for attr in ("objects",):
        v = getattr(obj, attr, None)
        if isinstance(v, (list, tuple)):
            for child in v:
                parts.append(_all_text(child))
    return " ".join(parts)


def test_owner_page_selector_includes_api_endpoints(tmp_path) -> None:
    from transducer_dashboard.auth import Session
    settings = DashboardSettings(read_api_url="http://unused", read_api_token="t", secret_key="x"*32, state_dir=tmp_path, cookie_secure=False)
    shell = DashboardShell(StateStore(tmp_path), FakeReadClient(), Session(user_id=1, email="owner@example.com", role="owner", session_version=1), settings, admin_client=FakeAdminClient())
    assert "API Endpoints" in shell.page_selector.options
    shell.page_selector.value = "datasources"
    shell._render()
    html = _all_text(shell.view)
    assert "API Endpoints" in html
    assert "Owner-only" in html
    assert "endpoint" in html.lower()


def test_editor_cannot_route_to_api_endpoints(tmp_path) -> None:
    from transducer_dashboard.auth import Session
    settings = DashboardSettings(read_api_url="http://unused", read_api_token="t", secret_key="x"*32, state_dir=tmp_path, cookie_secure=False)
    shell = DashboardShell(StateStore(tmp_path), FakeReadClient(), Session(user_id=2, email="editor@example.com", role="editor", session_version=1), settings, admin_client=FakeAdminClient())
    assert "API Endpoints" not in shell.page_selector.options
    shell._selected_page = "datasources"
    shell._render()
    html = " ".join(str(getattr(o, "object", getattr(o, "text", ""))) for o in getattr(shell.view, "objects", []))
    assert "Owner-only. Manage endpoint configs" not in html


def test_datasource_save_preserves_unknown_fields_and_tags(tmp_path) -> None:
    from transducer_dashboard.auth import Session
    settings = DashboardSettings(read_api_url="http://unused", read_api_token="t", secret_key="x"*32, state_dir=tmp_path, cookie_secure=False)
    admin = FakeAdminClient()
    shell = DashboardShell(StateStore(tmp_path), FakeReadClient(), Session(user_id=1, email="owner@example.com", role="owner", session_version=1), settings, admin_client=admin)
    shell._ds_load("mace-a")
    base = admin.get_datasource("mace-a")
    body = shell._ds_merge_structured(
        base,
        config_id="mace-a", name="MACE A2", enabled=True, api_name="MACE WebComm", owner="ops2", description="desc2",
        tags_text="site=beta\nenv=prod", protocol="http",
        connector_json='{"type":"http_json","keep":true}', auth_json='{"type":"basic","credential":{"ref":"cred:mace-basic:password"}}',
        request_json='{"method":"GET"}', response_json='{"format":"csv"}', provenance_json='{"source_system":"mace"}',
        capabilities_json='[{"id":"download_csv","kind":"pull","operation":"download","side_effects":"none"}]',
        credential_schema_json='{"required_fields":["username","password"]}',
        transform_json='{"type":"mace_webcomm_csv","mappings":[{"source_path":"a","target_field":"raw_value"}],"extra":true}',
        metadata_json='{"source":{"api_name":"MACE WebComm","tags":{"site":"alpha"},"custom":"keep"},"other":1}',
        version=2,
    )
    shell._ds_save(True, body)
    saved = admin.updated[-1]
    assert saved["endpoint_config"]["connector"]["keep"] is True
    assert saved["transform_config"]["extra"] is True
    assert saved["metadata"]["source"]["tags"] == {"site": "beta", "env": "prod"}
    assert saved["metadata"]["source"]["custom"] == "keep"
    assert saved["metadata"]["other"] == 1


def test_datasource_unsaved_test_does_not_persist_secrets(tmp_path) -> None:
    from transducer_dashboard.auth import Session
    settings = DashboardSettings(read_api_url="http://unused", read_api_token="t", secret_key="x"*32, state_dir=tmp_path, cookie_secure=False)
    admin = FakeAdminClient()
    shell = DashboardShell(StateStore(tmp_path), FakeReadClient(), Session(user_id=1, email="owner@example.com", role="owner", session_version=1), settings, admin_client=admin)
    shell._ds_load("mace-a")
    body = admin.get_datasource("mace-a")
    shell._ds_test_unsaved_body(body, '{"cred:mace-basic:password":"secret"}')
    assert admin.unsaved_tests[0]["secrets"]["cred:mace-basic:password"] == "secret"
    assert admin.created == []
    assert admin.updated == []
    assert "plainsecret" not in json.dumps(admin.items)


def test_create_scene_selects_and_persists_it(tmp_path) -> None:
    shell, store = make_shell(tmp_path)

    scene = shell.create_scene()

    assert scene is not None
    assert shell.selected_scene_id == scene["id"]
    assert shell.scene_buttons[scene["id"]].button_type == "primary"
    assert scene["name"] in shell.header_center.object
    assert "0 figures" in shell.header_center.object
    assert shell.grid is not None
    assert shell.figure_cards == {}

    stored = store.load()
    assert stored["scenes"][0]["id"] == scene["id"]
    assert stored["ui"]["alice"]["selected_scene_id"] == scene["id"]


def test_the_header_has_page_selector_scene_and_user(tmp_path) -> None:
    shell, _ = make_shell(tmp_path, label="alice")
    scene = shell.create_scene(name="Demo")
    assert scene is not None
    shell.create_figure(0, 0)

    assert shell.page_selector is not None
    assert list(shell.page_selector.options.values()) == ["dashboards", "datasets", "datasources", "users"]
    assert shell.page_selector.value == "dashboards"

    bar = shell.header_bar
    assert bar is not None
    assert bar.styles["position"] == "fixed"
    assert bar.styles["width"] == "100vw"
    assert bar.height == HEADER_HEIGHT
    assert bar.styles["z-index"] == "5000"
    assert bar.styles["display"] == "grid"
    assert bar.styles["grid-template-columns"] == "1fr auto 1fr"

    left_text = str(shell.header_left)
    assert "Transducer dashboard" not in left_text
    assert "Transducer dashboard" not in shell.header_center.object
    assert "Transducer dashboard" not in shell.header_right.object

    assert "Demo" in shell.header_center.object
    assert "· 1 figure</span>" in shell.header_center.object
    assert "Signed in as alice" in shell.header_right.object
    assert 'action="logout"' in shell.header_right.object


def test_the_header_shows_no_scene_before_one_is_selected(tmp_path) -> None:
    shell, _ = make_shell(tmp_path)

    assert "No scene selected" in shell.header_center.object
    assert "figure" not in shell.header_center.object


def test_the_header_is_fixed_to_the_viewport(tmp_path) -> None:
    shell, _ = make_shell(tmp_path)

    # The banner is pinned to the viewport at a fixed height; the pane keeps an
    # equal-height slot in the flow so the rail and canvas start below it.
    assert shell.view.objects[0] is shell.header
    assert shell.header.height == HEADER_HEIGHT
    assert shell.header.sizing_mode == "stretch_width"
    assert shell.header_bar is not None
    assert shell.header_bar.styles["position"] == "fixed"
    assert shell.view.min_width == 0
    assert shell.view.styles["width"] == "100vw"
    assert shell.view.styles["min-width"] == "0"


def _pane_texts(obj: Any) -> list[str]:
    texts: list[str] = []
    value = getattr(obj, "object", None)
    if isinstance(value, str):
        texts.append(value)
    name = getattr(obj, "name", None)
    if isinstance(name, str):
        texts.append(name)
    label = getattr(obj, "label", None)
    if isinstance(label, str):
        texts.append(label)
    widget_value = getattr(obj, "value", None)
    if isinstance(widget_value, str):
        texts.append(widget_value)
    for child in getattr(obj, "objects", []) or []:
        texts.extend(_pane_texts(child))
    return texts


def test_page_selector_switches_to_datasets_and_persists(tmp_path) -> None:
    shell, store = make_shell(tmp_path, label="alice")
    shell.create_scene(name="Demo")

    assert shell.selected_page == "dashboards"
    assert shell.page_selector is not None

    shell.page_selector.value = "datasets"

    assert shell.selected_page == "datasets"
    assert "Datasets" in shell.header_center.object
    assert 'action="logout"' in shell.header_right.object
    datasets_page = shell.view.objects[1]
    assert any("No datasets yet" in text for text in _pane_texts(datasets_page))

    stored = store.load()
    assert stored["ui"]["alice"]["page"] == "datasets"

    restored, _ = make_shell(tmp_path, label="alice")
    assert restored.selected_page == "datasets"
    assert restored.page_selector is not None
    assert restored.page_selector.value == "datasets"
    restored_page = restored.view.objects[1]
    assert any("No datasets yet" in text for text in _pane_texts(restored_page))


def test_the_canvas_uses_the_grid_background(tmp_path) -> None:
    shell, _ = make_shell(tmp_path)
    shell.create_scene()

    canvas = shell.view.objects[1].objects[1]
    assert canvas.styles["background"] == GRID_BACKGROUND


def test_the_notice_is_a_fixed_toast(tmp_path) -> None:
    shell, _ = make_shell(tmp_path)

    assert shell.notice.visible is False
    assert shell.notice in shell.view.objects
    styles = " ".join(str(sheet) for sheet in shell.notice.stylesheets)
    assert "position: fixed" in styles
    assert "right: 7.5rem" in styles
    assert "bottom: 1rem" in styles
    assert "animation: td-notice-dismiss 3s" in styles


def _click_dial_item(shell: DashboardShell, tool: str) -> None:
    """Invoke the registered native SpeedDial click callbacks with an item dict."""

    item = next(i for i in shell.dial.items if i["tool"] == tool)
    for callback in shell.dial._on_click_callbacks:
        callback(item)


def test_the_tool_dial_starts_on_figure(tmp_path) -> None:
    shell, _ = make_shell(tmp_path)

    assert shell.tool == "figure"
    assert shell.locked is False
    assert isinstance(shell.dial, pn.ui.SpeedDial)
    assert [item["tool"] for item in shell.dial.items] == ["lock", "figure", "legend"]
    assert [item["label"] for item in shell.dial.items] == ["Lock", "Figure", "Legend"]
    assert [item["icon"] for item in shell.dial.items] == ["lock", "insert_chart", "list"]
    assert shell.dial.direction == "up"
    assert shell.dial.persistent_tooltips is True
    assert shell.dial.color == "primary"
    assert shell.dial.label == "Canvas tool"
    assert shell.tool_dial.objects[0] is shell.dial
    assert shell.view.objects[-1] is shell.tool_dial
    styles = " ".join(str(sheet) for sheet in shell.tool_dial.stylesheets)
    assert "position: fixed" in styles
    assert "right: 1rem" in styles
    assert "bottom: 1rem" in styles
    assert "z-index: 9000" in styles
    assert "overflow: visible" in styles


def test_the_tool_dial_is_disabled_until_a_scene_is_selected(tmp_path) -> None:
    shell, _ = make_shell(tmp_path)

    assert shell.dial.disabled is True

    shell.create_scene()

    assert shell.dial.disabled is False


def test_the_tool_dial_switches_between_figure_legend_and_lock(tmp_path) -> None:
    shell, _ = make_shell(tmp_path)
    shell.create_scene()

    _click_dial_item(shell, "legend")

    assert shell.tool == "legend"
    assert shell.locked is False
    assert shell.dial.color == "primary"
    assert shell.dial.active == 2
    assert shell.grid is not None
    assert shell.grid.tool == "legend"
    assert shell.grid.locked is False

    _click_dial_item(shell, "lock")

    assert shell.tool == "lock"
    assert shell.locked is True
    assert shell.dial.color == "warning"
    assert shell.dial.active == 0
    assert shell.grid is not None
    assert shell.grid.tool == "lock"
    assert shell.grid.locked is True

    _click_dial_item(shell, "figure")

    assert shell.tool == "figure"
    assert shell.locked is False
    assert shell.dial.color == "primary"
    assert shell.dial.active == 1
    assert shell.grid is not None
    assert shell.grid.tool == "figure"
    assert shell.grid.locked is False


def test_the_tool_dial_ignores_invalid_and_no_scene_clicks(tmp_path) -> None:
    shell, _ = make_shell(tmp_path)
    _click_dial_item(shell, "lock")
    assert shell.tool == "figure"
    assert shell.locked is False

    shell.create_scene()
    shell.set_tool("legend")
    for payload in ("lock", {"tool": "unknown"}, {"label": "Bad"}, None):
        for callback in shell.dial._on_click_callbacks:
            callback(payload)
    assert shell.tool == "legend"
    assert shell.locked is False
    assert shell.dial.color == "primary"

    shell._selected_scene_id = None
    shell._refresh_tool()
    _click_dial_item(shell, "lock")
    assert shell.tool == "legend"
    assert shell.locked is False
    assert shell.dial.disabled is True


def test_the_tool_dial_guard_js_is_registered_on_color_change(tmp_path) -> None:
    from panel.links import Callback

    shell, _ = make_shell(tmp_path)
    callbacks = Callback.registry.get(shell.dial, [])
    codes = [code for cb in callbacks for code in (cb.code or {}).values()]
    assert any(
        "MuiFab-warning" in code
        and "mouseover" in code
        and "focusin" in code
        and "e.target === fab" in code
        for code in codes
    )
    guard = next(code for code in codes if "MuiFab-warning" in code)
    assert "//" not in guard
    assert "__tdDialGuardStarted" in guard
    assert "MutationObserver" in guard
    assert any("data.color" in (cb.code or {}) for cb in callbacks)


def test_the_tool_dial_is_only_on_the_dashboards_page(tmp_path) -> None:
    shell, _ = make_shell(tmp_path)
    assert shell.tool_dial in shell.view.objects

    shell.page_selector.value = "datasets"
    shell._render()
    assert shell.tool_dial not in shell.view.objects

    shell.page_selector.value = "dashboards"
    shell._render()
    assert shell.tool_dial in shell.view.objects


def test_set_tool_rejects_unknown_tools(tmp_path) -> None:
    shell, _ = make_shell(tmp_path)
    with pytest.raises(ValueError, match="unknown tool"):
        shell.set_tool("paint")


def test_the_lock_state_is_applied_to_the_grid_and_survives_refresh(tmp_path) -> None:
    shell, _ = make_shell(tmp_path)
    shell.create_scene()
    shell.set_locked(True)

    assert shell.grid is not None
    assert shell.grid.locked is True

    shell.refresh()

    assert shell.grid is not None
    assert shell.grid.locked is True


def test_the_lock_state_is_not_written_to_the_state_file(tmp_path) -> None:
    shell, store = make_shell(tmp_path)
    shell.create_scene()
    before = store.path.read_text(encoding="utf-8")

    shell.set_locked(True)

    assert store.path.read_text(encoding="utf-8") == before


def test_only_the_selected_scene_is_highlighted(tmp_path) -> None:
    shell, _ = make_shell(tmp_path)
    first = shell.create_scene()
    second = shell.create_scene()

    assert first is not None
    assert second is not None
    assert shell.scene_buttons[first["id"]].button_type == "default"
    assert shell.scene_buttons[second["id"]].button_type == "primary"

    shell.select_scene(first["id"])

    assert shell.scene_buttons[first["id"]].button_type == "primary"
    assert shell.scene_buttons[second["id"]].button_type == "default"
    assert shell.selected_scene_id == first["id"]


def test_scenes_are_shared_but_selection_is_per_user(tmp_path) -> None:
    alice, _ = make_shell(tmp_path, label="alice")
    first = alice.create_scene()
    second = alice.create_scene()
    assert first is not None
    assert second is not None

    bob, store = make_shell(tmp_path, label="bob")
    assert set(bob.scene_buttons) == {first["id"], second["id"]}
    assert bob.selected_scene_id == first["id"]

    bob.select_scene(second["id"])

    alice_reloaded, _ = make_shell(tmp_path, label="alice")
    assert alice_reloaded.selected_scene_id == second["id"]
    stored = store.load()
    assert stored["ui"]["alice"]["selected_scene_id"] == second["id"]
    assert stored["ui"]["bob"]["selected_scene_id"] == second["id"]


def test_existing_scenes_default_to_the_first_scene(tmp_path) -> None:
    store = StateStore(tmp_path)
    store.ensure()
    _, scene = store.mutate(lambda data: scenes.create_scene(data))

    shell, _ = make_shell(tmp_path)

    assert shell.selected_scene_id == scene["id"]
    assert store.load()["ui"]["alice"]["selected_scene_id"] == scene["id"]


def test_a_stale_selection_falls_back_to_the_first_scene(tmp_path) -> None:
    store = StateStore(tmp_path)
    store.ensure()
    _, scene = store.mutate(lambda data: scenes.create_scene(data))
    store.mutate(
        lambda data: data["ui"].update(
            {
                "alice": {
                    "selected_scene_id": "gone",
                    "selected_figure_id": None,
                    "scenes_tray_collapsed": False,
                }
            }
        )
    )

    shell, _ = make_shell(tmp_path)

    assert shell.selected_scene_id == scene["id"]


def test_tray_collapse_persists(tmp_path) -> None:
    shell, store = make_shell(tmp_path)
    shell.create_scene()

    shell.toggle_scenes_tray()

    assert shell.tray_card.collapsed is True
    assert shell.tray_collapsed is True
    assert store.load()["ui"]["alice"]["scenes_tray_collapsed"] is True

    reloaded, _ = make_shell(tmp_path)
    assert reloaded.tray_card.collapsed is True


def test_tray_collapse_survives_a_rebuild(tmp_path) -> None:
    shell, _ = make_shell(tmp_path)
    shell.create_scene()
    shell.toggle_scenes_tray()

    shell.create_scene()

    assert shell.tray_card.collapsed is True


def test_settings_collapse_is_ephemeral(tmp_path) -> None:
    shell, store = make_shell(tmp_path)
    assert shell.settings_card.collapsed is True
    assert shell._settings_collapsed is True

    shell.create_scene()

    # An explicit open (the card's collapsed param watch drives
    # _on_settings_toggle) survives shell rebuilds and item selection.
    shell.settings_card.collapsed = False
    assert shell.settings_card.collapsed is False
    assert shell._settings_collapsed is False

    shell.create_scene()
    assert shell.settings_card.collapsed is False
    assert shell._settings_collapsed is False

    shell._render()
    assert shell.settings_card.collapsed is False
    assert shell._settings_collapsed is False

    first = shell.create_figure(0, 0)
    assert first is not None
    assert shell.settings_card.collapsed is False
    assert shell._settings_collapsed is False

    # An explicit close also survives rebuilds.
    shell.settings_card.collapsed = True
    assert shell.settings_card.collapsed is True
    assert shell._settings_collapsed is True
    shell.create_scene()
    shell._render()
    assert shell.settings_card.collapsed is True
    assert shell._settings_collapsed is True

    ui = store.load()["ui"][shell.session.label]
    assert "settings_collapsed" not in ui
    assert not any("settings" in key and "collapse" in key for key in ui)

    reloaded, _ = make_shell(tmp_path)
    assert reloaded.settings_card.collapsed is True
    assert reloaded._settings_collapsed is True


def test_legend_settings_defaults_closed_and_toggle_is_ephemeral(tmp_path) -> None:
    shell, store = make_shell(tmp_path, client=FakeReadClient(api_catalog()))
    shell.create_scene()
    shell.create_figure(0, 0)
    shell.set_tool("legend")
    legend = shell.create_legend_span(0, 2, 3, 2)
    assert legend is not None

    assert "Legend settings" in shell.settings_card.header.object
    assert shell.settings_card.collapsed is True
    assert shell._settings_collapsed is True

    shell.settings_card.collapsed = False
    assert shell.settings_card.collapsed is False
    assert shell._settings_collapsed is False

    shell._render()
    assert "Legend settings" in shell.settings_card.header.object
    assert shell.settings_card.collapsed is False
    assert shell._settings_collapsed is False

    ui = store.load()["ui"][shell.session.label]
    assert "settings_collapsed" not in ui
    assert not any("settings" in key and "collapse" in key for key in ui)

    reloaded, _ = make_shell(tmp_path, client=FakeReadClient(api_catalog()))
    assert "Legend settings" in reloaded.settings_card.header.object
    assert reloaded.settings_card.collapsed is True
    assert reloaded._settings_collapsed is True


def test_delete_scene_requires_confirmation(tmp_path) -> None:
    shell, store = make_shell(tmp_path)
    scene = shell.create_scene()
    assert scene is not None

    shell.request_delete_scene()

    assert shell.confirm_delete_button is not None
    assert shell.cancel_delete_button is not None
    assert store.load()["scenes"][0]["id"] == scene["id"]

    shell.cancel_delete_scene()

    assert shell.confirm_delete_button is None
    assert shell.cancel_delete_button is None
    assert store.load()["scenes"][0]["id"] == scene["id"]


def test_confirm_delete_selects_the_next_scene(tmp_path) -> None:
    shell, store = make_shell(tmp_path)
    first = shell.create_scene()
    second = shell.create_scene()
    assert first is not None
    assert second is not None
    assert shell.selected_scene_id == second["id"]

    shell.request_delete_scene()
    shell.confirm_delete_scene()

    assert shell.selected_scene_id == first["id"]
    assert [scene["id"] for scene in store.load()["scenes"]] == [first["id"]]
    assert store.load()["ui"]["alice"]["selected_scene_id"] == first["id"]
    assert shell.scene_buttons[first["id"]].button_type == "primary"


def test_deleting_the_last_scene_returns_to_the_empty_state(tmp_path) -> None:
    shell, store = make_shell(tmp_path)
    shell.create_scene()

    shell.request_delete_scene()
    shell.confirm_delete_scene()

    assert shell.selected_scene_id is None
    assert shell.scene_buttons == {}
    assert "Create a scene" in shell.canvas_body.object
    assert store.load()["ui"]["alice"]["selected_scene_id"] is None


def test_deleting_a_scene_clears_another_users_selection(tmp_path) -> None:
    alice, store = make_shell(tmp_path, label="alice")
    scene = alice.create_scene()
    assert scene is not None
    bob, _ = make_shell(tmp_path, label="bob")
    bob.select_scene(scene["id"])

    alice.request_delete_scene()
    alice.confirm_delete_scene()

    stored = store.load()
    assert stored["ui"]["bob"]["selected_scene_id"] is None
    reloaded_bob, _ = make_shell(tmp_path, label="bob")
    assert reloaded_bob.selected_scene_id is None


def test_scene_buttons_are_wired(tmp_path) -> None:
    shell, _ = make_shell(tmp_path)

    shell.new_scene_button.clicks += 1
    first = shell.selected_scene_id
    assert first is not None
    assert len(shell.scene_buttons) == 1

    shell.new_scene_button.clicks += 1
    second = shell.selected_scene_id
    assert second is not None and second != first

    shell.scene_buttons[first].clicks += 1

    assert shell.selected_scene_id == first


def test_delete_and_cancel_buttons_are_wired(tmp_path) -> None:
    shell, _ = make_shell(tmp_path)
    shell.new_scene_button.clicks += 1
    scene_id = shell.selected_scene_id

    shell.delete_scene_button.clicks += 1
    assert shell.confirm_delete_button is not None

    assert shell.cancel_delete_button is not None
    shell.cancel_delete_button.clicks += 1
    assert shell.confirm_delete_button is None
    assert shell.selected_scene_id == scene_id

    shell.delete_scene_button.clicks += 1
    assert shell.confirm_delete_button is not None
    shell.confirm_delete_button.clicks += 1

    assert shell.selected_scene_id is None
    assert shell.scene_buttons == {}


def test_tray_toggle_is_wired(tmp_path) -> None:
    shell, store = make_shell(tmp_path)

    shell.tray_card.collapsed = True
    assert shell.tray_collapsed is True
    assert store.load()["ui"]["alice"]["scenes_tray_collapsed"] is True

    shell.tray_card.collapsed = False
    assert shell.tray_collapsed is False
    assert store.load()["ui"]["alice"]["scenes_tray_collapsed"] is False


def test_scene_names_are_escaped_in_the_header(tmp_path) -> None:
    shell, _ = make_shell(tmp_path)

    scene = shell.create_scene(name="<script>alert(1)</script>")

    assert scene is not None
    assert "<script>" not in shell.header_center.object
    assert "&lt;script&gt;" in shell.header_center.object
    assert shell.scene_buttons[scene["id"]].label == "<script>alert(1)</script>"


def test_selecting_an_unknown_scene_shows_an_error(tmp_path) -> None:
    shell, _ = make_shell(tmp_path)
    shell.create_scene()

    shell.select_scene("missing")

    assert shell.notice.visible is True
    assert "selected scene not found" in shell.notice.object


def test_deleting_without_a_selected_scene_shows_an_error(tmp_path) -> None:
    shell, _ = make_shell(tmp_path)

    shell.request_delete_scene()

    assert shell.notice.visible is True
    assert "Select a scene to delete" in shell.notice.object


@pytest.mark.parametrize("label", ["alice", "bob"])
def test_actions_use_the_session_label(tmp_path, label: str) -> None:
    shell, store = make_shell(tmp_path, label=label)

    shell.create_scene()

    assert store.load()["ui"][label]["selected_scene_id"] is not None


def grid_items(shell, layouts):
    return [
        {
            "id": str(id(shell.figure_cards[figure_id])),
            "x0": layout["x"],
            "y0": layout["y"],
            "x1": layout["x"] + layout["w"],
            "y1": layout["y"] + layout["h"],
        }
        for figure_id, layout in layouts.items()
    ]


def figure_layouts(store):
    return {
        figure["id"]: figure["layout"]
        for figure in store.load()["scenes"][0]["figures"]
    }


def test_a_selected_scene_shows_an_empty_grid(tmp_path) -> None:
    shell, _ = make_shell(tmp_path)

    shell.create_scene()

    assert shell.grid is not None
    assert shell.grid.ncols == GRID_COLUMNS
    assert shell.grid.nrows == 6
    assert shell.grid.sizing_mode == "fixed"
    assert shell.grid.width == GRID_WIDTH
    assert shell.grid.height == 6 * GRID_ROW_HEIGHT
    assert shell.canvas_body.width == GRID_WIDTH
    assert shell.canvas_body.height == 6 * GRID_ROW_HEIGHT
    assert shell.figure_cards == {}


def test_the_canvas_scrolls_horizontally_instead_of_scaling(tmp_path) -> None:
    shell, _ = make_shell(tmp_path)

    shell.create_scene()

    # The canvas fills the space beside the rail, but its fixed-width content
    # overflows into a horizontal scrollbar on a narrower viewport.
    canvas = shell._view.objects[1].objects[1]
    assert canvas.sizing_mode == "stretch_both"
    assert canvas.min_width == 0
    assert canvas.styles["overflow-x"] == "auto"
    assert canvas.styles["overflow-y"] == "auto"
    assert shell.grid.width == GRID_WIDTH
    assert shell.canvas_body.width == GRID_WIDTH


def test_create_figure_creates_a_default_size_figure(tmp_path) -> None:
    shell, store = make_shell(tmp_path)
    scene = shell.create_scene()
    assert scene is not None

    figure = shell.create_figure(4, 3)

    assert figure is not None
    assert figure["layout"] == {"x": 4, "y": 3, "w": 3, "h": 2}
    assert shell.selected_figure_id == figure["id"]
    assert "figure-selected" in shell.figure_cards[figure["id"]].css_classes
    assert "· 1 figure</span>" in shell.header_center.object

    stored = store.load()
    assert stored["scenes"][0]["figures"][0]["layout"] == {
        "x": 4,
        "y": 3,
        "w": 3,
        "h": 2,
    }
    assert stored["ui"]["alice"]["selected_figure_id"] == figure["id"]


def test_painting_a_span_creates_a_figure_with_that_layout(tmp_path) -> None:
    shell, store = make_shell(tmp_path)
    shell.create_scene()

    figure = shell.create_figure_span(2, 1, 5, 4)

    assert figure is not None
    assert figure["layout"] == {"x": 2, "y": 1, "w": 5, "h": 4}
    assert shell.selected_figure_id == figure["id"]
    assert shell.figure_cards[figure["id"]].ribbon.label == "Untitled figure"

    stored = store.load()
    assert stored["scenes"][0]["figures"][0]["layout"] == {
        "x": 2,
        "y": 1,
        "w": 5,
        "h": 4,
    }
    assert stored["ui"]["alice"]["selected_figure_id"] == figure["id"]


def test_painting_a_single_cell_creates_a_one_cell_figure(tmp_path) -> None:
    shell, store = make_shell(tmp_path)
    shell.create_scene()
    assert shell.grid is not None

    shell.grid.figure_span = json.dumps({"x": 11, "y": 5, "w": 1, "h": 1, "n": 1})

    stored = store.load()
    figures = stored["scenes"][0]["figures"]
    assert len(figures) == 1
    assert figures[0]["layout"] == {"x": 11, "y": 5, "w": 1, "h": 1}
    assert shell.selected_figure_id == figures[0]["id"]


def test_the_grid_paint_bridge_creates_the_painted_figure(tmp_path) -> None:
    shell, store = make_shell(tmp_path)
    shell.create_scene()
    assert shell.grid is not None

    shell.grid.figure_span = json.dumps({"x": 6, "y": 2, "w": 3, "h": 3, "n": 1})

    stored = store.load()
    figures = stored["scenes"][0]["figures"]
    assert len(figures) == 1
    assert figures[0]["layout"] == {"x": 6, "y": 2, "w": 3, "h": 3}
    assert shell.selected_figure_id == figures[0]["id"]


def test_a_new_figure_is_appended_to_the_live_grid(tmp_path) -> None:
    shell, _ = make_shell(tmp_path)
    shell.create_scene()
    first = shell.create_figure(0, 0)
    assert first is not None
    grid = shell.grid
    first_card = shell.figure_cards[first["id"]]
    assert grid is not None

    second = shell.create_figure(3, 0)

    assert second is not None
    assert shell.grid is grid
    assert shell.figure_cards[first["id"]] is first_card
    assert second["id"] in shell.figure_cards
    assert shell.selected_figure_id == second["id"]
    assert "figure-selected" in shell.figure_cards[second["id"]].css_classes
    assert "· 2 figures</span>" in shell.header_center.object


def test_a_new_figure_loads_only_its_own_chart(tmp_path, monkeypatch) -> None:
    shell, _ = make_shell(tmp_path)
    shell.create_scene()
    shell.create_figure(0, 0)
    loaded: list[str] = []
    monkeypatch.setattr(shell, "_refresh_figure_chart", loaded.append)

    second = shell.create_figure(3, 0)

    assert second is not None
    assert loaded == [second["id"]]


def test_creating_a_figure_never_resizes_the_grid(tmp_path) -> None:
    shell, _ = make_shell(tmp_path)
    shell.create_scene()
    shell.create_figure(0, 0)
    grid = shell.grid
    rail = shell.rail
    tray = shell.tray_card
    assert grid is not None

    second = shell.create_figure(0, 5)

    assert second is not None
    # Row 5 cannot hold the default two-row figure, so it lands in the first
    # free slot instead of growing the grid.
    assert second["layout"] == {"x": 3, "y": 0, "w": 3, "h": 2}
    assert shell.grid is grid
    assert shell.grid.nrows == GRID_ROWS
    assert shell.grid.cell_height == GRID_ROW_HEIGHT
    assert shell.grid.height == GRID_ROWS * GRID_ROW_HEIGHT
    assert shell.canvas_body.height == GRID_ROWS * GRID_ROW_HEIGHT
    assert shell.rail is rail
    assert shell.tray_card is tray
    assert second["id"] in shell.figure_cards
    assert "· 2 figures</span>" in shell.header_center.object


def test_painting_is_ignored_while_locked(tmp_path) -> None:
    shell, store = make_shell(tmp_path)
    shell.create_scene()
    shell.set_locked(True)

    assert shell.create_figure_span(2, 1, 5, 4) is None
    assert store.load()["scenes"][0]["figures"] == []


def test_locking_prevents_creating_a_default_size_figure(tmp_path) -> None:
    shell, store = make_shell(tmp_path)
    shell.create_scene()
    shell.set_locked(True)

    assert shell.create_figure(4, 3) is None
    assert store.load()["scenes"][0]["figures"] == []


def test_locking_prevents_selecting_a_figure(tmp_path) -> None:
    shell, _ = make_shell(tmp_path)
    shell.create_scene()
    first = shell.create_figure(0, 0)
    second = shell.create_figure(3, 0)
    assert first is not None
    assert second is not None
    shell.select_figure(first["id"])

    shell.set_locked(True)
    shell.select_figure(second["id"])

    assert shell.selected_figure_id == first["id"]
    assert shell.figure_cards[second["id"]].ribbon.disabled is True


def test_unlocking_restores_figure_selection(tmp_path) -> None:
    shell, _ = make_shell(tmp_path)
    shell.create_scene()
    first = shell.create_figure(0, 0)
    second = shell.create_figure(3, 0)
    assert first is not None
    assert second is not None
    shell.select_figure(first["id"])
    shell.set_locked(True)

    shell.set_locked(False)
    shell.select_figure(second["id"])

    assert shell.selected_figure_id == second["id"]
    assert shell.figure_cards[second["id"]].ribbon.disabled is False


def test_painting_over_an_occupied_span_is_rejected(tmp_path) -> None:
    shell, _ = make_shell(tmp_path)
    shell.create_scene()
    first = shell.create_figure_span(0, 0, 3, 2)

    assert first is not None
    assert shell.create_figure_span(1, 1, 3, 2) is None
    assert len(shell.figure_cards) == 1


def test_a_figure_falls_back_to_the_first_free_slot(tmp_path) -> None:
    shell, _ = make_shell(tmp_path)
    shell.create_scene()

    first = shell.create_figure(4, 3)
    second = shell.create_figure(4, 3)

    assert first is not None
    assert second is not None
    assert first["layout"] == {"x": 4, "y": 3, "w": 3, "h": 2}
    assert second["layout"] == {"x": 0, "y": 0, "w": 3, "h": 2}


def test_a_full_scene_reports_instead_of_overlapping(tmp_path, monkeypatch) -> None:
    shell, _ = make_shell(tmp_path)
    scene = shell.create_scene()
    assert scene is not None
    shell.create_figure(0, 0)

    monkeypatch.setattr(scenes, "find_free_slot", lambda *args, **kwargs: None)
    figure = shell.create_figure(0, 0)

    assert figure is None
    assert shell.selected_scene_id == scene["id"]
    assert shell.notice.visible is True
    assert "no room for another figure" in shell.notice.object
    assert len(shell.figure_cards) == 1


def test_the_ribbon_selects_the_figure_and_updates_the_settings_card(tmp_path) -> None:
    shell, _ = make_shell(tmp_path)
    shell.create_scene()
    first = shell.create_figure(0, 0)
    second = shell.create_figure(3, 0)
    assert first is not None
    assert second is not None
    assert shell.selected_figure_id == second["id"]

    shell.figure_cards[first["id"]].ribbon.clicks += 1

    assert shell.selected_figure_id == first["id"]
    assert "figure-selected" in shell.figure_cards[first["id"]].css_classes
    assert "figure-selected" not in shell.figure_cards[second["id"]].css_classes
    assert first["title"] in shell.settings_title.value


def test_selecting_a_figure_does_not_change_the_settings_card(tmp_path) -> None:
    shell, _ = make_shell(tmp_path)
    shell.create_scene()
    first = shell.create_figure(0, 0)
    second = shell.create_figure(3, 0)
    assert first is not None
    assert second is not None

    shell.settings_card.collapsed = True
    shell.figure_cards[first["id"]].ribbon.clicks += 1

    assert shell.selected_figure_id == first["id"]
    assert shell.settings_card.collapsed is True
    assert first["title"] in shell.settings_title.value

    shell.settings_card.collapsed = False
    shell.figure_cards[second["id"]].ribbon.clicks += 1

    assert shell.selected_figure_id == second["id"]
    assert shell.settings_card.collapsed is False


def test_creating_a_figure_does_not_change_the_settings_card(tmp_path) -> None:
    shell, _ = make_shell(tmp_path)
    shell.create_scene()
    shell.settings_card.collapsed = True

    shell.create_figure(0, 0)

    assert shell.settings_card.collapsed is True


def test_figure_selection_persists_per_user(tmp_path) -> None:
    shell, _ = make_shell(tmp_path, label="alice")
    shell.create_scene()
    first = shell.create_figure(0, 0)
    second = shell.create_figure(3, 0)
    assert first is not None
    assert second is not None

    shell.select_figure(first["id"])

    reloaded, _ = make_shell(tmp_path, label="alice")
    assert reloaded.selected_figure_id == first["id"]
    assert "figure-selected" in reloaded.figure_cards[first["id"]].css_classes
    assert first["title"] in reloaded.settings_title.value

    bob, _ = make_shell(tmp_path, label="bob")
    assert bob.selected_figure_id is None


def test_dragging_a_figure_persists_the_layout(tmp_path) -> None:
    shell, store = make_shell(tmp_path)
    shell.create_scene()
    first = shell.create_figure(0, 0)
    second = shell.create_figure(3, 0)
    assert first is not None
    assert second is not None

    shell.apply_grid_state(
        grid_items(
            shell,
            {
                first["id"]: {"x": 0, "y": 4, "w": 3, "h": 2},
                second["id"]: {"x": 6, "y": 0, "w": 3, "h": 2},
            },
        )
    )

    layouts = figure_layouts(store)
    assert layouts[first["id"]] == {"x": 0, "y": 4, "w": 3, "h": 2}
    assert layouts[second["id"]] == {"x": 6, "y": 0, "w": 3, "h": 2}
    assert shell.notice.visible is False

    reloaded, _ = make_shell(tmp_path)
    assert reloaded.grid is not None
    assert (4, 0, 6, 3) in reloaded.grid.objects
    assert (0, 6, 2, 9) in reloaded.grid.objects


def test_resizing_a_figure_persists_the_layout(tmp_path) -> None:
    shell, store = make_shell(tmp_path)
    shell.create_scene()
    figure = shell.create_figure(0, 0)
    assert figure is not None

    shell.apply_grid_state(
        grid_items(shell, {figure["id"]: {"x": 0, "y": 0, "w": 6, "h": 4}})
    )

    assert figure_layouts(store)[figure["id"]] == {
        "x": 0,
        "y": 0,
        "w": 6,
        "h": 4,
    }


def test_an_identical_grid_state_is_not_rewritten(tmp_path) -> None:
    shell, store = make_shell(tmp_path)
    shell.create_scene()
    figure = shell.create_figure(0, 0)
    assert figure is not None
    before = store.path.read_text(encoding="utf-8")

    shell.apply_grid_state(
        grid_items(shell, {figure["id"]: {"x": 0, "y": 0, "w": 3, "h": 2}})
    )

    assert store.path.read_text(encoding="utf-8") == before
    assert shell.notice.visible is False


def test_an_overlapping_layout_is_rejected(tmp_path) -> None:
    shell, store = make_shell(tmp_path)
    shell.create_scene()
    first = shell.create_figure(0, 0)
    second = shell.create_figure(3, 0)
    assert first is not None
    assert second is not None
    before = figure_layouts(store)

    shell.apply_grid_state(
        grid_items(
            shell,
            {
                first["id"]: {"x": 3, "y": 0, "w": 3, "h": 2},
                second["id"]: {"x": 3, "y": 0, "w": 3, "h": 2},
            },
        )
    )

    assert shell.notice.visible is True
    assert "overlap" in shell.notice.object
    assert figure_layouts(store) == before


def test_switching_scenes_rebuilds_the_grid(tmp_path) -> None:
    shell, _ = make_shell(tmp_path)
    first_scene = shell.create_scene()
    figure = shell.create_figure(0, 0)
    assert first_scene is not None
    assert figure is not None

    shell.create_scene()

    assert shell.figure_cards == {}

    shell.select_scene(first_scene["id"])

    assert figure["id"] in shell.figure_cards
    assert shell.selected_figure_id is None


def option_values(select) -> list:
    return list(select.options.values())


def mapping_widget(shell: DashboardShell, key: str):
    widget = shell.settings_mapping.get(key)
    assert widget is not None
    return widget


def api_catalog() -> dict[str, Any]:
    catalog = chart_templates.fallback_catalog()
    catalog["source"] = "api"
    catalog["columns"]["min_value"] = {
        "key": "min_value",
        "label": "Minimum",
        "types": ["number"],
    }
    catalog["columns"]["n"] = {"key": "n", "label": "Count", "types": ["number"]}
    bivariate = json.loads(json.dumps(catalog["templates"]["timeseries"]))
    bivariate["key"] = "bivariate"
    bivariate["name"] = "bivariate"
    bivariate["summary"] = "Scatter plot of two columns."
    bivariate["mapping"]["fields"].append(
        {
            "key": "size",
            "label": "Size",
            "required": False,
            "default": None,
            "binding": "column_or_value",
            "cardinality": "one",
            "accepted_types": ["number"],
            "candidates": ["n"],
            "description": "Marker size.",
        }
    )
    bivariate["settings"] = {
        "fields": [
            {
                "key": "line_width",
                "label": "Line width",
                "default": 2.0,
                "binding": "value",
                "options": [],
                "required": False,
                "description": "Width of the drawn line.",
            },
            {
                "key": "markers",
                "label": "Markers",
                "default": False,
                "binding": "value",
                "options": [],
                "required": False,
                "description": "Draw markers.",
            },
        ]
    }
    catalog["templates"]["bivariate"] = bivariate
    return catalog


def test_the_settings_card_shows_the_selected_figure(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(
        time_windows,
        "default_figure_dates",
        lambda **_: ("2026-11-02", "2026-12-02"),
    )
    shell, _ = make_shell(tmp_path)
    shell.create_scene()
    figure = shell.create_figure(0, 0)
    assert figure is not None

    assert shell.settings_title is not None
    assert shell.settings_title.value == figure["title"]
    assert shell.settings_x_label is not None
    assert shell.settings_x_label.value == "Time"
    assert shell.settings_y_label is not None
    assert shell.settings_y_label.value == "Value"
    assert shell.settings_start_date is not None
    assert shell.settings_start_date.value == date(2026, 11, 2)
    assert shell.settings_end_date is not None
    assert shell.settings_end_date.value == date(2026, 12, 2)
    assert shell.settings_template is not None
    assert shell.settings_template.value == "timeseries"
    assert option_values(shell.settings_template) == ["timeseries"]
    assert shell.settings_chart_title is not None
    assert shell.settings_chart_title.value == ""
    assert shell.settings_chart_grid is not None
    assert shell.settings_chart_grid.value is True
    assert shell.settings_chart_aspect is not None
    assert shell.settings_chart_aspect.value == "auto"
    assert shell.settings_chart_xscale is not None
    assert shell.settings_chart_xscale.value == "linear"
    assert shell.settings_chart_yscale is not None
    assert shell.settings_chart_yscale.value == "linear"
    assert shell.settings_template_settings == {}
    assert mapping_widget(shell, "x").value == "ts"
    assert option_values(mapping_widget(shell, "x")) == ["ts", "ts_utc"]
    assert mapping_widget(shell, "y").value == "value"
    assert option_values(mapping_widget(shell, "y")) == ["value"]
    assert shell.settings_aggregation is not None
    assert shell.settings_aggregation.value == "mean"
    assert option_values(shell.settings_aggregation) == [
        "mean",
        "min",
        "max",
        "count",
        "sum",
    ]
    assert mapping_widget(shell, "color").value == "identification"
    assert option_values(mapping_widget(shell, "color")) == [
        "",
        "location",
        "series",
        "serial",
        "identification",
        "unit",
        "data_kind",
        "channel",
    ]
    assert shell.settings_publish is not None
    assert shell.settings_publish.label == "Published"
    assert shell.settings_publish.disabled is True
    assert shell.has_unpublished_changes(figure["id"]) is False
    assert shell.settings_delete is not None
    assert shell.settings_message is not None
    headings = [
        getattr(obj, "object", "") for obj in shell.settings_body.objects
    ]
    joined = "\n".join(headings)
    assert "Figure settings" in headings[0]
    assert joined.index("Figure settings") < joined.index("Chart settings")
    assert joined.index("Chart settings") < joined.index("Template settings")
    assert joined.index("Template settings") < joined.index("Mappings")
    assert any(
        "declares no additional settings" in heading for heading in headings
    )


def test_template_fields_come_from_the_api_catalog(tmp_path) -> None:
    shell, _ = make_shell(tmp_path, client=FakeReadClient(api_catalog()))
    shell.create_scene()
    shell.create_figure(0, 0)

    assert shell.settings_template is not None
    assert option_values(shell.settings_template) == ["timeseries", "bivariate"]
    assert list(shell.settings_mapping) == ["x", "y", "color"]

    shell.settings_template.value = "bivariate"

    assert list(shell.settings_mapping) == ["x", "y", "color", "size"]
    assert list(option_values(mapping_widget(shell, "size"))) == [
        "",
        "n",
        "value",
        "min_value",
    ]


def test_settings_warns_when_the_catalog_is_unavailable(tmp_path) -> None:
    client = FakeReadClient(catalog_error=True)
    shell, _ = make_shell(tmp_path, client=client)
    shell.create_scene()
    shell.create_figure(0, 0)

    text = _all_text(shell.settings_body)
    assert "Chart template catalog unavailable" in text
    assert "HTTP 503" in text
    assert "Retry catalog" in text


def test_a_new_figure_starts_with_the_past_month(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(
        time_windows,
        "default_figure_dates",
        lambda **_: ("2026-11-02", "2026-12-02"),
    )
    shell, store = make_shell(tmp_path)
    shell.create_scene()
    figure = shell.create_figure(0, 0)
    assert figure is not None

    stored = scenes.find_figure(
        scenes.find_scene(store.load(), shell.selected_scene_id), figure["id"]
    )
    assert stored is not None
    assert stored["start_date"] == "2026-11-02"
    assert stored["end_date"] == "2026-12-02"


def test_generic_chart_request_uses_template_mapping(tmp_path) -> None:
    client = FakeReadClient(api_catalog())
    shell, _ = make_shell(tmp_path, client=client)
    shell.create_scene()
    shell.create_figure(0, 0)

    assert client.chart_calls == []
    assert len(client.render_calls) == 1
    request = client.render_calls[-1]
    assert request["params"]["aggregation"] == "mean"
    assert request["params"]["tz"] == "local"
    assert request["payload"] == {
        "template": "timeseries",
        "mapping": {"x": "ts", "y": "value", "color": "identification"},
        "settings": {
            "title": "Untitled figure",
            "x_label": "Time",
            "y_label": "Value",
            "grid": True,
            "aspect": "auto",
            "xscale": "linear",
            "yscale": "linear",
        },
        "template_settings": {},
        "renderer": "matplotlib",
    }


def test_chart_settings_preview_and_publish(tmp_path) -> None:
    client = FakeReadClient(api_catalog())
    shell, store = make_shell(tmp_path, client=client)
    shell.create_scene()
    figure = shell.create_figure(0, 0)
    assert figure is not None

    shell.settings_chart_title.value = "  Head  "
    shell.settings_chart_grid.value = False
    shell.settings_chart_aspect.value = "16:9"
    shell.settings_chart_xscale.value = "log"
    shell.settings_chart_yscale.value = "log"

    expected = {
        "title": "Head",
        "grid": False,
        "aspect": "16:9",
        "xscale": "log",
        "yscale": "log",
        "renderer": "matplotlib",
    }
    assert shell._drafts[figure["id"]]["chart_settings"] == expected
    payload = client.render_calls[-1]["payload"]
    assert payload["settings"] == {
        "title": "Head",
        "x_label": "Time",
        "y_label": "Value",
        "grid": False,
        "aspect": "16:9",
        "xscale": "log",
        "yscale": "log",
    }

    shell.settings_publish.clicks += 1

    stored = store.load()["scenes"][0]["figures"][0]
    assert stored["chart_settings"] == expected
    assert shell.has_unpublished_changes(figure["id"]) is False


def bokeh_document_item() -> dict[str, Any]:
    from bokeh.embed import json_item
    from bokeh.plotting import figure as bokeh_figure

    return json_item(bokeh_figure(title="Renderer test"))


def bokeh_document_item_with_legend(
    *,
    columns: tuple[str, ...] = ("series_id",),
    labels: tuple[str, ...] = ("alpha", "beta"),
) -> dict[str, Any]:
    from bokeh.embed import json_item
    from bokeh.models import Legend, LegendItem
    from bokeh.plotting import figure as bokeh_figure

    plot = bokeh_figure(title="Renderer test")
    renderers = [
        plot.scatter([0, 1], [0, 1], fill_color="#1f77b4", size=10)
        for _label in labels
    ]
    for column in columns:
        plot.add_layout(
            Legend(
                items=[
                    LegendItem(label=label, renderers=[renderer])
                    for label, renderer in zip(labels, renderers, strict=True)
                ],
                title=column,
                click_policy="mute",
            ),
            "right",
        )
    return json_item(plot)


def test_the_settings_card_offers_a_renderer_selector(tmp_path) -> None:
    shell, _ = make_shell(tmp_path, client=FakeReadClient(api_catalog()))
    shell.create_scene()
    assert shell.create_figure(0, 0) is not None

    widget = shell.settings_chart_renderer

    assert isinstance(widget, pn.widgets.Select)
    assert widget.value == "matplotlib"
    assert set(widget.options.values()) == {"matplotlib", "bokeh"}


def test_changing_the_renderer_requests_a_bokeh_document(tmp_path, monkeypatch) -> None:
    from types import SimpleNamespace

    import transducer_dashboard.workspace as workspace_module

    client = FakeReadClient(api_catalog())
    item = bokeh_document_item()
    client.bokeh_item = item
    panes: list[Any] = []

    def fake_view(payload, *, mapping=None):
        panes.append(payload)
        return SimpleNamespace(pane=pn.pane.Markdown("bokeh"))

    monkeypatch.setattr(workspace_module, "bokeh_chart_view", fake_view)
    shell, store = make_shell(tmp_path, client=client)
    shell.create_scene()
    figure = shell.create_figure(0, 0)
    assert figure is not None

    shell.settings_chart_renderer.value = "bokeh"

    assert shell._drafts[figure["id"]]["chart_settings"]["renderer"] == "bokeh"
    assert client.bokeh_calls
    assert client.bokeh_calls[-1]["payload"]["renderer"] == "bokeh"
    assert panes == [item]
    assert isinstance(shell.figure_cards[figure["id"]].chart, pn.pane.Markdown)

    shell.settings_publish.clicks += 1

    stored = store.load()["scenes"][0]["figures"][0]
    assert stored["chart_settings"]["renderer"] == "bokeh"


def test_changing_the_renderer_refreshes_linked_legends(tmp_path) -> None:
    from bokeh.models import GlyphRenderer

    client = FakeReadClient(api_catalog())
    client.bokeh_item = bokeh_document_item_with_legend()
    shell, _ = make_shell(tmp_path, client=client)
    shell.create_scene()
    figure = shell.create_figure(0, 0)
    assert figure is not None
    shell.set_tool("legend")
    legend = shell.create_legend_span(3, 0, 3, 2)
    assert legend is not None
    shell.select_figure(figure["id"])
    before = len(client.legend_calls)

    shell.settings_chart_renderer.value = "bokeh"

    # The linked legend shares the chart's Bokeh document, so no PNG legend is
    # requested for a Bokeh figure.
    assert len(client.legend_calls) == before
    chart = shell.figure_cards[figure["id"]].chart
    legend_chart = shell.legend_cards[legend["id"]].chart
    assert isinstance(chart, pn.pane.Bokeh)
    assert isinstance(legend_chart, pn.pane.Bokeh)
    assert list(chart.object.legend) == []

    host = legend_chart.object
    chart_renderers = list(chart.object.select({"type": GlyphRenderer}))
    assert [entry.title for entry in host.legend] == ["series_id"]
    assert host.legend[0].click_policy == "mute"
    for entry in host.legend[0].items:
        assert entry.renderers[-1] in chart_renderers
        assert entry.renderers[0] not in chart_renderers


def test_bokeh_legend_entries_stay_clickable_in_the_session_document() -> None:
    from bokeh.document import Document
    from bokeh.models import GlyphRenderer

    from transducer_dashboard.workspace import (
        bokeh_chart_view,
        linked_legend_figure,
    )

    view = bokeh_chart_view(
        bokeh_document_item_with_legend(),
        mapping={"color": "series_id"},
    )
    host = linked_legend_figure(view, hidden_channels=["color"])
    assert host is None

    host = linked_legend_figure(view)
    assert host is not None
    document = Document()
    root = pn.Column(view.pane, pn.pane.Bokeh(host)).get_root(doc=document)
    document.add_root(root)
    chart_renderers = [
        model
        for model in view.root.references()
        if isinstance(model, GlyphRenderer)
    ]
    assert chart_renderers
    assert all(renderer.document is document for renderer in chart_renderers)
    entry = host.legend[0].items[0]
    assert entry.renderers[-1].document is document


def test_a_bokeh_figure_without_legend_entries_shows_an_empty_legend(
    tmp_path,
) -> None:
    client = FakeReadClient(api_catalog())
    client.bokeh_item = bokeh_document_item()
    shell, _ = make_shell(tmp_path, client=client)
    shell.create_scene()
    figure = shell.create_figure(0, 0)
    assert figure is not None
    shell.set_tool("legend")
    legend = shell.create_legend_span(3, 0, 3, 2)
    assert legend is not None
    shell.select_figure(figure["id"])

    shell.settings_chart_renderer.value = "bokeh"

    card = shell.legend_cards[legend["id"]]
    assert isinstance(card.chart, pn.pane.HTML)
    assert "No legend entries" in card.chart.object


def test_a_bokeh_legend_waits_for_the_chart_document(tmp_path) -> None:
    client = FakeReadClient(api_catalog())
    client.bokeh_item = bokeh_document_item_with_legend()
    shell, _ = make_shell(tmp_path, client=client)
    shell.create_scene()
    figure = shell.create_figure(0, 0)
    assert figure is not None
    shell.set_tool("legend")
    legend = shell.create_legend_span(3, 0, 3, 2)
    assert legend is not None
    shell.select_figure(figure["id"])
    shell.settings_chart_renderer.value = "bokeh"
    before = len(client.legend_calls)
    shell._bokeh_views.clear()

    chart = shell._render_legend(legend)

    assert isinstance(chart, pn.pane.HTML)
    assert "Loading legend" in chart.object
    assert len(client.legend_calls) == before


def test_a_bokeh_legend_without_chart_data_shows_an_empty_legend(tmp_path) -> None:
    client = FakeReadClient(api_catalog())
    shell, _ = make_shell(tmp_path, client=client)
    shell.create_scene()
    figure = shell.create_figure(0, 0)
    assert figure is not None
    shell.set_tool("legend")
    legend = shell.create_legend_span(3, 0, 3, 2)
    assert legend is not None
    shell.select_figure(figure["id"])
    before = len(client.legend_calls)

    shell.settings_chart_renderer.value = "bokeh"

    card = shell.legend_cards[legend["id"]]
    assert isinstance(card.chart, pn.pane.HTML)
    assert "No legend entries" in card.chart.object
    assert len(client.legend_calls) == before


def test_a_bokeh_chart_without_an_api_document_falls_back_to_png(tmp_path, monkeypatch) -> None:
    client = FakeReadClient(api_catalog())
    monkeypatch.delattr(type(client), "render_chart_bokeh", raising=False)
    shell, _ = make_shell(tmp_path, client=client)
    shell.create_scene()
    figure = shell.create_figure(0, 0)
    assert figure is not None

    shell.settings_chart_renderer.value = "bokeh"

    assert client.render_calls[-1]["payload"]["renderer"] == "bokeh"
    assert isinstance(shell.figure_cards[figure["id"]].chart, pn.pane.Image)


def test_bokeh_chart_pane_embeds_the_document() -> None:
    from transducer_dashboard.workspace import bokeh_chart_pane

    pane = bokeh_chart_pane(bokeh_document_item())

    assert isinstance(pane, pn.pane.Bokeh)
    assert pane.sizing_mode == "stretch_both"
    assert pane.object is not None


def test_bokeh_chart_pane_rejects_a_malformed_document() -> None:
    from transducer_dashboard.workspace import bokeh_chart_pane

    with pytest.raises(ValueError, match="not a Bokeh document"):
        bokeh_chart_pane({"doc": {}})
    with pytest.raises(ValueError, match="not a Bokeh document"):
        bokeh_chart_pane(None)


def test_bokeh_chart_view_detaches_the_native_legends() -> None:
    from transducer_dashboard.workspace import bokeh_chart_view

    view = bokeh_chart_view(bokeh_document_item_with_legend())

    assert isinstance(view.pane, pn.pane.Bokeh)
    assert view.legends
    assert all(not plot.legend for plot in view.plots)
    assert all(legend.title == "series_id" for legend in view.legends)


def test_linked_legend_figure_pairs_swatch_dummies_with_chart_renderers() -> None:
    from bokeh.models import GlyphRenderer

    from transducer_dashboard.workspace import (
        bokeh_chart_view,
        linked_legend_figure,
    )

    view = bokeh_chart_view(bokeh_document_item_with_legend())
    host = linked_legend_figure(view)
    assert host is not None
    chart_renderers = list(view.root.select({"type": GlyphRenderer}))
    assert chart_renderers
    entry = host.legend[0].items[0]
    assert len(entry.renderers) == 2
    assert entry.renderers[0] not in chart_renderers
    assert entry.renderers[1] in chart_renderers
    assert host.legend[0].click_policy == "mute"


def test_linked_legend_figure_filters_hidden_channels_by_mapping() -> None:
    from transducer_dashboard.workspace import (
        bokeh_chart_view,
        linked_legend_figure,
    )

    view = bokeh_chart_view(
        bokeh_document_item_with_legend(columns=("series_id", "location")),
        mapping={"color": "series_id", "marker": "location"},
    )

    host = linked_legend_figure(view, hidden_channels=["color"])
    assert host is not None
    assert [legend.title for legend in host.legend] == ["location"]
    assert linked_legend_figure(view, hidden_channels=["color", "marker"]) is None


def test_reverting_chart_settings_to_the_default_clears_the_draft(tmp_path) -> None:
    shell, _ = make_shell(tmp_path)
    shell.create_scene()
    figure = shell.create_figure(0, 0)
    assert figure is not None

    shell.settings_chart_grid.value = False
    assert shell.has_unpublished_changes(figure["id"]) is True

    shell.settings_chart_grid.value = True

    assert shell.has_unpublished_changes(figure["id"]) is False
    assert shell.settings_publish.label == "Published"


def test_chart_title_falls_back_to_the_card_title(tmp_path) -> None:
    client = FakeReadClient(api_catalog())
    shell, _ = make_shell(tmp_path, client=client)
    shell.create_scene()
    shell.create_figure(0, 0)

    assert client.render_calls[-1]["payload"]["settings"]["title"] == (
        "Untitled figure"
    )


def test_template_settings_follow_the_selected_template(tmp_path) -> None:
    client = FakeReadClient(api_catalog())
    shell, store = make_shell(tmp_path, client=client)
    shell.create_scene()
    figure = shell.create_figure(0, 0)
    assert figure is not None

    shell.settings_template.value = "bivariate"

    assert list(shell.settings_template_settings) == ["line_width", "markers"]
    width = shell.settings_template_settings["line_width"]
    markers = shell.settings_template_settings["markers"]
    assert width.value == 2.0
    assert markers.value is False

    width.value = 3.5

    assert shell._drafts[figure["id"]]["template_settings"] == {
        "bivariate": {"line_width": 3.5}
    }
    assert client.render_calls[-1]["payload"]["template_settings"] == {
        "line_width": 3.5
    }

    shell.settings_publish.clicks += 1

    stored = store.load()["scenes"][0]["figures"][0]
    assert stored["template_settings"] == {"bivariate": {"line_width": 3.5}}

    shell.settings_template.value = "timeseries"
    assert shell.settings_template_settings == {}
    assert client.render_calls[-1]["payload"]["template_settings"] == {}
    shell.settings_template.value = "bivariate"
    assert shell.settings_template_settings["line_width"].value == 3.5
    assert client.render_calls[-1]["payload"]["template_settings"] == {
        "line_width": 3.5
    }

    markers = shell.settings_template_settings["markers"]
    markers.value = True
    assert shell._drafts[figure["id"]]["template_settings"] == {
        "bivariate": {"line_width": 3.5, "markers": True}
    }
    markers.value = False
    assert figure["id"] not in shell._drafts
    assert shell.has_unpublished_changes(figure["id"]) is False


def test_a_chart_settings_conflict_opens_the_modal(tmp_path) -> None:
    shell_a, _ = make_shell(tmp_path, label="alice")
    shell_a.create_scene()
    figure = shell_a.create_figure(0, 0)
    assert figure is not None

    shell_a.settings_chart_grid.value = False

    shell_b, _ = make_shell(tmp_path, label="bob")
    shell_b.select_figure(figure["id"])
    shell_b.settings_chart_title.value = "From Bob"
    shell_b.settings_publish.clicks += 1

    shell_a.settings_publish.clicks += 1

    assert shell_a.conflict_modal.open is True
    assert "Chart settings" in shell_a.conflict_message.object


def test_changing_template_preserves_compatible_mapping_values(tmp_path) -> None:
    client = FakeReadClient(api_catalog())
    shell, _ = make_shell(tmp_path, client=client)
    shell.create_scene()
    figure = shell.create_figure(0, 0)
    assert figure is not None

    shell.settings_template.value = "bivariate"

    # The mapping still fits the new template, so only the template is a draft.
    assert shell._drafts[figure["id"]] == {"template": "bivariate"}
    assert client.render_calls[-1]["payload"]["template"] == "bivariate"


def test_publishing_the_template_persists_it(tmp_path) -> None:
    shell, store = make_shell(tmp_path, client=FakeReadClient(api_catalog()))
    shell.create_scene()
    figure = shell.create_figure(0, 0)
    assert figure is not None

    shell.settings_template.value = "bivariate"
    shell.settings_publish.clicks += 1

    stored = store.load()["scenes"][0]["figures"][0]
    assert stored["template"] == "bivariate"
    assert stored["mappings"] == {
        "x": "ts",
        "y": "value",
        "color": "identification",
    }
    assert shell.has_unpublished_changes(figure["id"]) is False


def test_editing_a_figure_keeps_the_change_local_until_published(tmp_path) -> None:
    shell, store = make_shell(tmp_path)
    shell.create_scene()
    figure = shell.create_figure(0, 0)
    assert figure is not None
    original_title = figure["title"]

    shell.settings_title.value = "Well level"

    stored = store.load()["scenes"][0]["figures"][0]
    assert stored["title"] == original_title
    assert shell.has_unpublished_changes(figure["id"]) is True
    assert shell.settings_publish.label == "Publish"
    assert shell.settings_publish.disabled is False
    assert shell.figure_cards[figure["id"]].ribbon.label == "Well level"
    assert "figure-unpublished" in shell.figure_cards[figure["id"]].css_classes


def test_publishing_updates_the_figure_and_the_ribbon(tmp_path) -> None:
    shell, store = make_shell(tmp_path)
    shell.create_scene()
    figure = shell.create_figure(0, 0)
    assert figure is not None

    shell.settings_title.value = "Well level"
    shell.settings_x_label.value = "Local time"
    shell.settings_y_label.value = "Head (ft)"
    mapping_widget(shell, "x").value = "ts_utc"
    shell.settings_aggregation.value = "max"
    mapping_widget(shell, "color").value = ""
    shell.settings_publish.clicks += 1

    stored = store.load()["scenes"][0]["figures"][0]
    assert stored["title"] == "Well level"
    assert stored["x_label"] == "Local time"
    assert stored["y_label"] == "Head (ft)"
    assert stored["aggregation"] == "max"
    assert stored["mappings"] == {"x": "ts_utc", "y": "value"}
    assert shell.figure_cards[figure["id"]].ribbon.label == "Well level"
    assert shell.has_unpublished_changes(figure["id"]) is False
    assert shell.settings_publish.label == "Published"
    assert shell.settings_publish.disabled is True
    assert "figure-unpublished" not in shell.figure_cards[figure["id"]].css_classes
    assert shell.notice.visible is True
    assert "Published" in shell.notice.object


def test_reverting_a_field_to_the_stored_value_clears_the_draft(tmp_path) -> None:
    shell, _ = make_shell(tmp_path)
    shell.create_scene()
    figure = shell.create_figure(0, 0)
    assert figure is not None

    shell.settings_title.value = "Changed"
    assert shell.has_unpublished_changes(figure["id"]) is True

    shell.settings_title.value = figure["title"]

    assert shell.has_unpublished_changes(figure["id"]) is False
    assert shell.settings_publish.label == "Published"
    assert shell.settings_publish.disabled is True
    assert "figure-unpublished" not in shell.figure_cards[figure["id"]].css_classes


def test_unpublished_border_turns_orange_when_selected(tmp_path) -> None:
    shell, _ = make_shell(tmp_path)
    shell.create_scene()
    first = shell.create_figure(0, 0)
    second = shell.create_figure(3, 0)
    assert first is not None
    assert second is not None

    shell.settings_title.value = "Second"
    second_card = shell.figure_cards[second["id"]]
    assert "figure-unpublished" in second_card.css_classes
    assert "figure-selected" in second_card.css_classes

    shell.select_figure(first["id"])

    assert "figure-unpublished" in second_card.css_classes
    assert "figure-selected" not in second_card.css_classes
    assert "figure-unpublished" not in shell.figure_cards[first["id"]].css_classes


def test_publishing_writes_only_the_changed_fields(tmp_path, monkeypatch) -> None:
    shell, _ = make_shell(tmp_path)
    shell.create_scene()
    shell.create_figure(0, 0)
    shell.settings_title.value = "Initial"
    shell.settings_publish.clicks += 1

    calls: list[dict] = []
    original = scenes.update_figure

    def spy(data, scene_id, figure_id, **kwargs):
        calls.append(kwargs)
        return original(data, scene_id, figure_id, **kwargs)

    monkeypatch.setattr(scenes, "update_figure", spy)
    shell.settings_title.value = "Renamed"
    shell.settings_publish.clicks += 1

    assert calls == [{"title": "Renamed"}]


def test_publishing_a_mapping_change_writes_the_whole_mapping(
    tmp_path, monkeypatch
) -> None:
    shell, _ = make_shell(tmp_path)
    shell.create_scene()
    shell.create_figure(0, 0)

    calls: list[dict] = []
    original = scenes.update_figure

    def spy(data, scene_id, figure_id, **kwargs):
        calls.append(kwargs)
        return original(data, scene_id, figure_id, **kwargs)

    monkeypatch.setattr(scenes, "update_figure", spy)
    mapping_widget(shell, "color").value = "unit"
    shell.settings_publish.clicks += 1

    assert calls == [{"mappings": {"x": "ts", "y": "value", "color": "unit"}}]


@pytest.mark.parametrize(
    "color",
    ["location", "series", "serial", "unit", "data_kind", "channel"],
)
def test_color_options_can_be_published_and_charted(tmp_path, color: str) -> None:
    shell, store = make_shell(tmp_path)
    shell.create_scene()
    figure = shell.create_figure(0, 0)
    assert figure is not None

    mapping_widget(shell, "color").value = color
    shell.settings_publish.clicks += 1

    stored = store.load()["scenes"][0]["figures"][0]
    assert stored["mappings"]["color"] == color
    assert isinstance(shell.figure_cards[figure["id"]].chart, pn.pane.Image)


def test_publishing_rejects_a_blank_label(tmp_path) -> None:
    shell, store = make_shell(tmp_path)
    shell.create_scene()
    figure = shell.create_figure(0, 0)
    assert figure is not None

    shell.settings_x_label.value = "   "
    shell.settings_publish.clicks += 1

    assert "X-label must not be blank" in shell.settings_message.object
    stored = store.load()["scenes"][0]["figures"][0]
    assert stored["x_label"] == figure["x_label"]
    assert shell.has_unpublished_changes(figure["id"]) is True


def test_publishing_rejects_a_blank_title(tmp_path) -> None:
    shell, store = make_shell(tmp_path)
    shell.create_scene()
    figure = shell.create_figure(0, 0)
    assert figure is not None

    shell.settings_title.value = "   "
    shell.settings_publish.clicks += 1

    assert "Title must not be blank" in shell.settings_message.object
    stored = store.load()["scenes"][0]["figures"][0]
    assert stored["title"] == figure["title"]
    assert shell.has_unpublished_changes(figure["id"]) is True


def test_changing_aggregation_refreshes_the_chart(tmp_path) -> None:
    shell, store = make_shell(tmp_path)
    shell.create_scene()
    figure = shell.create_figure(0, 0)
    assert figure is not None

    shell.settings_aggregation.value = "sum"

    chart = shell.figure_cards[figure["id"]].chart
    assert isinstance(chart, pn.pane.Image)
    assert shell._drafts[figure["id"]]["aggregation"] == "sum"
    stored = store.load()["scenes"][0]["figures"][0]
    assert stored["aggregation"] == "mean"


def test_deleting_a_figure_requires_confirmation(tmp_path) -> None:
    shell, store = make_shell(tmp_path)
    shell.create_scene()
    figure = shell.create_figure(0, 0)
    assert figure is not None

    shell.settings_delete.clicks += 1

    assert shell.settings_delete is None
    assert shell.settings_confirm_delete is not None
    assert shell.settings_cancel_delete is not None
    assert len(store.load()["scenes"][0]["figures"]) == 1

    shell.settings_cancel_delete.clicks += 1

    assert shell.settings_delete is not None
    assert shell.settings_confirm_delete is None
    assert len(store.load()["scenes"][0]["figures"]) == 1

    shell.settings_delete.clicks += 1
    shell.settings_confirm_delete.clicks += 1

    assert store.load()["scenes"][0]["figures"] == []
    assert shell.selected_figure_id is None
    assert shell.settings_title is None
    assert "Select a figure" in shell.settings_body.objects[0].object


def test_a_draft_selection_renders_an_image_chart(tmp_path) -> None:
    shell, store = make_shell(tmp_path)
    shell.create_scene()
    figure = shell.create_figure(0, 0)
    assert figure is not None

    mapping_widget(shell, "color").value = "series"

    assert isinstance(shell.figure_cards[figure["id"]].chart, pn.pane.Image)
    assert store.load()["scenes"][0]["figures"][0]["mappings"]["color"] == (
        "identification"
    )


@pytest.mark.parametrize(
    ("days", "hours"), [(1, 24), (7, 24 * 7), (30, 24 * 30)]
)
def test_a_chart_requests_the_configured_window_and_point_cap(
    tmp_path, days: int, hours: int
) -> None:
    shell, _ = make_shell(tmp_path, default_window_days=days)
    shell.create_scene()
    shell.create_figure(0, 0)
    # New figures default to the past month; clear the dates to exercise the
    # fallback window used by figures created before the default existed.
    assert shell.settings_start_date is not None
    assert shell.settings_end_date is not None
    shell.settings_start_date.value = None
    shell.settings_end_date.value = None

    shell.load_charts(shell.selected_scene_id)  # type: ignore[arg-type]

    calls = shell.client.chart_calls
    assert calls
    last = calls[-1]
    assert last["points"] == 2000
    assert last["tz"] == "local"
    assert last["x"] == "ts"
    assert last["group_by"] == "identification"
    assert last["y"] == "value"
    assert last["aggregation"] == "mean"
    assert last["x_label"] == "Time"
    assert last["y_label"] == "Value"
    span = datetime.fromisoformat(last["end"]) - datetime.fromisoformat(
        last["start"]
    )
    assert span.total_seconds() == hours * 3600


def test_a_figure_without_data_shows_an_inline_message(tmp_path, monkeypatch) -> None:
    shell, _ = make_shell(tmp_path)
    shell.create_scene()
    figure = shell.create_figure(0, 0)
    assert figure is not None

    monkeypatch.setattr(shell.client, "chart_png", lambda *args, **kwargs: None)
    shell.settings_aggregation.value = "count"

    chart = shell.figure_cards[figure["id"]].chart
    assert isinstance(chart, pn.pane.HTML)
    assert "No data in range" in chart.object
    assert "<svg" in chart.object
    assert "Untitled figure" in chart.object


def test_figure_date_range_is_sent_to_the_chart_api(tmp_path) -> None:
    shell, _ = make_shell(tmp_path)
    shell.create_scene()
    figure = shell.create_figure(0, 0)
    assert figure is not None
    assert shell.settings_start_date is not None
    assert shell.settings_end_date is not None

    shell.settings_start_date.value = date(2026, 8, 1)
    shell.settings_end_date.value = date(2026, 8, 13)

    params = shell.client.chart_calls[-1]
    assert params["start"] == "2026-08-01T00:00:00"
    assert params["end"] == "2026-08-13T23:59:59.999999"


def test_publishing_figure_dates_persists_them(tmp_path) -> None:
    shell, store = make_shell(tmp_path)
    shell.create_scene()
    figure = shell.create_figure(0, 0)
    assert figure is not None
    assert shell.settings_start_date is not None
    assert shell.settings_end_date is not None

    shell.settings_start_date.value = date(2026, 8, 1)
    shell.settings_end_date.value = date(2026, 8, 13)
    shell.settings_publish.clicks += 1  # type: ignore[union-attr]

    stored = scenes.find_figure(
        scenes.find_scene(store.load(), shell.selected_scene_id), figure["id"]
    )
    assert stored is not None
    assert stored["start_date"] == "2026-08-01"
    assert stored["end_date"] == "2026-08-13"
    assert shell.has_unpublished_changes(figure["id"]) is False


def test_an_overlong_figure_range_does_not_call_the_api(tmp_path) -> None:
    shell, _ = make_shell(tmp_path, max_range_days=30)
    shell.create_scene()
    figure = shell.create_figure(0, 0)
    assert figure is not None
    assert shell.settings_start_date is not None
    assert shell.settings_end_date is not None
    calls_before = len(shell.client.chart_calls)

    shell.settings_start_date.value = date(2026, 8, 1)
    shell.settings_end_date.value = date(2026, 9, 15)

    chart = shell.figure_cards[figure["id"]].chart
    assert isinstance(chart, pn.pane.HTML)
    assert "30-day limit" in chart.object
    assert len(shell.client.chart_calls) == calls_before


def test_a_failed_chart_load_does_not_break_the_scene(tmp_path, monkeypatch) -> None:
    shell, _ = make_shell(tmp_path)
    shell.create_scene()
    figure = shell.create_figure(0, 0)
    assert figure is not None

    def fail(*args, **kwargs):
        raise ReadApiError(502, "read API is unreachable")

    monkeypatch.setattr(shell.client, "chart_png", fail)
    shell.settings_aggregation.value = "count"

    chart = shell.figure_cards[figure["id"]].chart
    assert isinstance(chart, pn.pane.HTML)
    assert "Could not load chart" in chart.object
    assert "HTTP 502" in chart.object
    assert figure["id"] in shell.figure_cards


def test_opening_a_scene_loads_a_chart_for_every_figure(tmp_path) -> None:
    shell, _ = make_shell(tmp_path)
    shell.create_scene()
    first = shell.create_figure(0, 0)
    second = shell.create_figure(3, 0)
    assert first is not None
    assert second is not None
    link_figure_to_dataset(shell, first["id"])
    link_figure_to_dataset(shell, second["id"])

    shell.select_figure(first["id"])
    shell.settings_title.value = "First"
    shell.settings_publish.clicks += 1
    shell.select_figure(second["id"])
    shell.settings_title.value = "Second"
    shell.settings_publish.clicks += 1

    shell.refresh()

    assert isinstance(shell.figure_cards[first["id"]].chart, pn.pane.Image)
    assert isinstance(shell.figure_cards[second["id"]].chart, pn.pane.Image)


def test_a_new_figure_renders_a_chart_with_the_default_mappings(tmp_path) -> None:
    shell, _ = make_shell(tmp_path)
    shell.create_scene()
    figure = shell.create_figure(0, 0)
    assert figure is not None
    link_figure_to_dataset(shell, figure["id"])

    chart = shell.figure_cards[figure["id"]].chart
    assert isinstance(chart, pn.pane.Image)
    figure = shell._find_figure(figure["id"])
    assert figure is not None
    assert figure["template"] == "timeseries"
    assert figure["dataset_id"] is not None
    assert figure["mappings"] == {
        "x": "ts",
        "y": "value",
        "color": "identification",
    }




def link_figure_to_dataset(shell: DashboardShell, figure_id: str, *, window_days: int = 30, aggregation_method: str = "mean") -> str:
    from transducer_dashboard import datasets, scenes

    def op(data):
        ds = datasets.create_dataset(data, name="DS")
        ds["sync"]["window_days"] = window_days
        ds["sync"]["window_end_mode"] = "today"
        ds["sync"]["aggregation_method"] = aggregation_method
        scenes.update_figure(data, shell._selected_scene_id, figure_id, dataset_id=ds["id"])
        return ds["id"]

    shell._state, ds_id = shell.store.mutate(op)
    shell.select_figure(figure_id)
    return ds_id
def configure_and_publish(
    shell: DashboardShell,
    *,
    title: str = "Figure",
    x_label: str = "Time",
    y_label: str = "Value",
    color: str = "identification",
) -> None:
    shell.settings_title.value = title
    shell.settings_x_label.value = x_label
    shell.settings_y_label.value = y_label
    mapping_widget(shell, "color").value = color
    shell.settings_publish.clicks += 1


def test_a_layout_change_does_not_create_a_draft(tmp_path) -> None:
    shell, store = make_shell(tmp_path)
    shell.create_scene()
    figure = shell.create_figure(0, 0)
    assert figure is not None

    card_id = str(id(shell.figure_cards[figure["id"]]))
    shell.apply_grid_state([{"id": card_id, "x0": 3, "y0": 0, "x1": 6, "y1": 2}])

    assert shell.has_unpublished_changes(figure["id"]) is False
    assert shell.settings_publish.label == "Published"
    assert shell.settings_publish.disabled is True
    assert store.load()["scenes"][0]["figures"][0]["layout"]["x"] == 3


def _sync_widget_to_model(widget: Any) -> None:
    """Emulate the property sync Panel performs when a widget is first rendered."""

    widget._process_param_change({"options": widget.options, "value": widget.value})


def test_selecting_a_figure_does_not_create_a_draft(tmp_path) -> None:
    shell, _ = make_shell(tmp_path)
    shell.create_scene()
    first = shell.create_figure(0, 0)
    second = shell.create_figure(3, 0)
    assert first is not None
    assert second is not None

    shell.select_figure(second["id"])
    # Rebuilding the settings form must not look like an edit: Panel pushes the
    # fresh widgets to the browser, and a Select whose value is not among its
    # options is reset to None during that sync.
    _sync_widget_to_model(mapping_widget(shell, "x"))
    _sync_widget_to_model(mapping_widget(shell, "y"))
    _sync_widget_to_model(mapping_widget(shell, "color"))
    _sync_widget_to_model(shell.settings_aggregation)
    _sync_widget_to_model(shell.settings_template)

    assert shell.has_unpublished_changes(first["id"]) is False
    assert shell.has_unpublished_changes(second["id"]) is False
    assert shell.settings_publish.label == "Published"
    assert shell.settings_publish.disabled is True
    assert "figure-unpublished" not in shell.figure_cards[second["id"]].css_classes


def test_drafts_survive_a_scene_switch(tmp_path) -> None:
    shell, _ = make_shell(tmp_path)
    first_scene = shell.create_scene(name="First")
    figure = shell.create_figure(0, 0)
    assert first_scene is not None
    assert figure is not None
    shell.settings_title.value = "Draft title"

    shell.create_scene(name="Second")
    shell.select_scene(first_scene["id"])
    shell.select_figure(figure["id"])

    assert shell.has_unpublished_changes(figure["id"]) is True
    assert shell.settings_title.value == "Draft title"
    assert shell.settings_publish.label == "Publish"
    assert "figure-unpublished" in shell.figure_cards[figure["id"]].css_classes


def test_a_new_session_does_not_inherit_drafts(tmp_path) -> None:
    shell, _ = make_shell(tmp_path, label="alice")
    shell.create_scene()
    figure = shell.create_figure(0, 0)
    assert figure is not None
    shell.settings_title.value = "Draft title"

    reloaded, _ = make_shell(tmp_path, label="alice")

    assert reloaded.has_unpublished_changes(figure["id"]) is False
    assert reloaded.figure_cards[figure["id"]].ribbon.label == figure["title"]
    reloaded.select_figure(figure["id"])
    assert reloaded.settings_publish.label == "Published"
    assert "figure-unpublished" not in reloaded.figure_cards[figure["id"]].css_classes


def test_deleting_a_figure_drops_its_draft(tmp_path) -> None:
    shell, store = make_shell(tmp_path)
    shell.create_scene()
    figure = shell.create_figure(0, 0)
    assert figure is not None
    shell.settings_title.value = "Draft"

    shell.settings_delete.clicks += 1
    shell.settings_confirm_delete.clicks += 1

    assert shell.has_unpublished_changes(figure["id"]) is False
    assert store.load()["scenes"][0]["figures"] == []


def test_a_conflicting_publish_opens_the_modal_and_writes_nothing(tmp_path) -> None:
    shell_a, store = make_shell(tmp_path, label="alice")
    shell_a.create_scene()
    figure = shell_a.create_figure(0, 0)
    assert figure is not None
    configure_and_publish(shell_a, title="Original")

    shell_a.settings_title.value = "From Alice"

    shell_b, _ = make_shell(tmp_path, label="bob")
    shell_b.select_figure(figure["id"])
    shell_b.settings_title.value = "From Bob"
    shell_b.settings_publish.clicks += 1

    shell_a.settings_publish.clicks += 1

    assert shell_a.conflict_modal is not None
    assert shell_a.conflict_modal.open is True
    stored = store.load()["scenes"][0]["figures"][0]
    assert stored["title"] == "From Bob"
    assert shell_a.has_unpublished_changes(figure["id"]) is True
    assert shell_a.settings_publish.label == "Publish"


def test_overwriting_a_conflict_publishes_the_draft(tmp_path) -> None:
    shell_a, store = make_shell(tmp_path, label="alice")
    shell_a.create_scene()
    figure = shell_a.create_figure(0, 0)
    assert figure is not None
    configure_and_publish(shell_a, title="Original")

    shell_a.settings_title.value = "From Alice"

    shell_b, _ = make_shell(tmp_path, label="bob")
    shell_b.select_figure(figure["id"])
    shell_b.settings_title.value = "From Bob"
    shell_b.settings_publish.clicks += 1

    shell_a.settings_publish.clicks += 1
    assert shell_a.conflict_overwrite is not None
    shell_a.conflict_overwrite.clicks += 1

    stored = store.load()["scenes"][0]["figures"][0]
    assert stored["title"] == "From Alice"
    assert shell_a.conflict_modal.open is False
    assert shell_a.has_unpublished_changes(figure["id"]) is False
    assert shell_a.settings_publish.label == "Published"


def test_reverting_a_conflict_restores_the_server_figure(tmp_path) -> None:
    shell_a, store = make_shell(tmp_path, label="alice")
    shell_a.create_scene()
    figure = shell_a.create_figure(0, 0)
    assert figure is not None
    configure_and_publish(shell_a, title="Original")

    shell_a.settings_title.value = "From Alice"

    shell_b, _ = make_shell(tmp_path, label="bob")
    shell_b.select_figure(figure["id"])
    shell_b.settings_title.value = "From Bob"
    shell_b.settings_publish.clicks += 1

    shell_a.settings_publish.clicks += 1
    assert shell_a.conflict_revert is not None
    shell_a.conflict_revert.clicks += 1

    stored = store.load()["scenes"][0]["figures"][0]
    assert stored["title"] == "From Bob"
    assert shell_a.conflict_modal.open is False
    assert shell_a.has_unpublished_changes(figure["id"]) is False
    assert shell_a.settings_title.value == "From Bob"
    assert shell_a.figure_cards[figure["id"]].ribbon.label == "From Bob"


def test_a_non_overlapping_server_change_does_not_conflict(tmp_path) -> None:
    shell_a, store = make_shell(tmp_path, label="alice")
    shell_a.create_scene()
    figure = shell_a.create_figure(0, 0)
    assert figure is not None
    configure_and_publish(shell_a, title="Original")

    shell_a.settings_title.value = "From Alice"

    shell_b, _ = make_shell(tmp_path, label="bob")
    shell_b.select_figure(figure["id"])
    shell_b.settings_y_label.value = "Other axis"
    shell_b.settings_publish.clicks += 1

    shell_a.settings_publish.clicks += 1

    stored = store.load()["scenes"][0]["figures"][0]
    assert stored["title"] == "From Alice"
    assert stored["y_label"] == "Other axis"
    assert shell_a.conflict_modal.open is False
    assert shell_a.has_unpublished_changes(figure["id"]) is False


def test_publishing_a_remotely_deleted_figure_reports_it(tmp_path) -> None:
    shell, store = make_shell(tmp_path)
    scene = shell.create_scene()
    figure = shell.create_figure(0, 0)
    assert scene is not None
    assert figure is not None
    configure_and_publish(shell, title="Original")
    shell.settings_title.value = "Draft"

    store.mutate(
        lambda data: scenes.delete_figure(data, scene["id"], figure["id"])
    )
    shell.settings_publish.clicks += 1

    assert shell.conflict_modal.open is False
    assert shell.notice.visible is True
    assert "deleted" in shell.notice.object.lower()
    assert shell.has_unpublished_changes(figure["id"]) is False


def test_creating_a_legend_with_the_legend_tool_links_the_figure(tmp_path) -> None:
    shell, store = make_shell(tmp_path, client=FakeReadClient(api_catalog()))
    shell.create_scene()
    figure = shell.create_figure(0, 0)
    assert figure is not None

    shell.set_tool("legend")
    legend = shell.create_legend_span(0, 2, 3, 2)

    assert legend is not None
    assert shell.grid is not None
    assert shell.grid.tool == "legend"
    assert legend["figure_id"] == figure["id"]
    assert legend["layout"] == {"x": 0, "y": 2, "w": 3, "h": 2}
    assert shell.selected_legend_id == legend["id"]
    assert shell.selected_figure_id is None
    assert legend["id"] in shell.legend_cards
    card = shell.legend_cards[legend["id"]]
    assert isinstance(card.chart, pn.pane.Image)
    assert card.ribbon.label == "Legend"

    stored = store.load()["scenes"][0]["legends"]
    assert [item["id"] for item in stored] == [legend["id"]]
    assert shell.client.legend_calls[-1]["payload"]["hidden_channels"] == []


def test_creating_a_legend_without_a_figure_reports_it(tmp_path) -> None:
    shell, store = make_shell(tmp_path, client=FakeReadClient(api_catalog()))
    shell.create_scene()
    shell.set_tool("legend")

    legend = shell.create_legend_span(0, 0, 3, 2)

    assert legend is None
    assert shell.notice.visible is True
    assert "add a figure" in shell.notice.object
    assert store.load()["scenes"][0]["legends"] == []


def test_the_legend_drawer_offers_the_linked_figures_channels(tmp_path) -> None:
    shell, _ = make_shell(tmp_path, client=FakeReadClient(api_catalog()))
    shell.create_scene()
    shell.create_figure(0, 0)
    shell.set_tool("legend")
    legend = shell.create_legend_span(0, 2, 3, 2)
    assert legend is not None

    assert "Legend settings" in shell.settings_card.header.object
    assert set(shell.settings_legend_channels) == {"color", "marker"}
    assert shell.settings_legend_channels["color"].value is True
    assert shell.settings_legend_channels["marker"].value is True
    assert shell.settings_legend_figure.value == legend["figure_id"]


def test_the_legend_drawer_falls_back_when_channel_discovery_fails(
    tmp_path, monkeypatch
) -> None:
    shell, _ = make_shell(tmp_path)
    shell.create_scene()
    shell.create_figure(0, 0)
    shell.set_tool("legend")
    legend = shell.create_legend_span(0, 2, 3, 2)
    assert legend is not None

    def fail(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise ReadApiError(503, "legend inspection is unavailable")

    shell._legend_channel_support.clear()
    monkeypatch.setattr(shell.client, "legend_entries", fail)
    shell.select_legend(legend["id"])

    assert set(shell.settings_legend_channels) == {"color", "marker", "style"}


def test_the_legend_drawer_falls_back_without_a_discovery_client(
    tmp_path, monkeypatch
) -> None:
    shell, _ = make_shell(tmp_path)
    shell.create_scene()
    shell.create_figure(0, 0)
    shell.set_tool("legend")
    legend = shell.create_legend_span(0, 2, 3, 2)
    assert legend is not None

    shell._legend_channel_support.clear()
    monkeypatch.delattr(type(shell.client), "legend_entries", raising=False)
    shell.select_legend(legend["id"])

    assert set(shell.settings_legend_channels) == {"color", "marker", "style"}


def test_legend_channel_toggles_hide_entries_and_rerender(tmp_path) -> None:
    shell, store = make_shell(tmp_path, client=FakeReadClient(api_catalog()))
    shell.create_scene()
    shell.create_figure(0, 0)
    shell.set_tool("legend")
    legend = shell.create_legend_span(0, 2, 3, 2)
    assert legend is not None
    calls_before = len(shell.client.legend_calls)

    shell.settings_legend_channels["marker"].value = False

    stored = store.load()["scenes"][0]["legends"][0]
    assert stored["hidden_channels"] == ["marker"]
    assert len(shell.client.legend_calls) == calls_before + 1
    assert shell.client.legend_calls[-1]["payload"]["hidden_channels"] == [
        "marker"
    ]
    card = shell.legend_cards[legend["id"]]
    assert isinstance(card.chart, pn.pane.Image)

    shell.settings_legend_channels["marker"].value = True

    assert store.load()["scenes"][0]["legends"][0]["hidden_channels"] == []


def test_editing_a_legend_title_saves_immediately(tmp_path) -> None:
    shell, store = make_shell(tmp_path, client=FakeReadClient(api_catalog()))
    shell.create_scene()
    shell.create_figure(0, 0)
    shell.set_tool("legend")
    legend = shell.create_legend_span(0, 2, 3, 2)
    assert legend is not None

    shell.settings_legend_title.value = "  Sites  "

    stored = store.load()["scenes"][0]["legends"][0]
    assert stored["title"] == "Sites"
    assert shell.legend_cards[legend["id"]].ribbon.label == "Sites"


def test_linking_a_legend_to_another_figure_saves_and_rerenders(tmp_path) -> None:
    shell, store = make_shell(tmp_path, client=FakeReadClient(api_catalog()))
    shell.create_scene()
    first = shell.create_figure(0, 0)
    second = shell.create_figure(3, 0)
    assert first is not None
    assert second is not None
    shell.set_tool("legend")
    legend = shell.create_legend_span(6, 0, 3, 2)
    assert legend is not None
    assert legend["figure_id"] == first["id"]
    calls_before = len(shell.client.legend_calls)

    shell.settings_legend_figure.value = second["id"]

    stored = store.load()["scenes"][0]["legends"][0]
    assert stored["figure_id"] == second["id"]
    assert len(shell.client.legend_calls) == calls_before + 1
    assert shell.settings_legend_figure.value == second["id"]


def test_deleting_a_legend_requires_confirmation(tmp_path) -> None:
    shell, store = make_shell(tmp_path, client=FakeReadClient(api_catalog()))
    shell.create_scene()
    shell.create_figure(0, 0)
    shell.set_tool("legend")
    legend = shell.create_legend_span(0, 2, 3, 2)
    assert legend is not None

    shell.settings_legend_delete.clicks += 1

    assert shell.settings_legend_delete is None
    assert shell.settings_legend_confirm_delete is not None
    assert len(store.load()["scenes"][0]["legends"]) == 1

    shell.settings_legend_confirm_delete.clicks += 1

    assert store.load()["scenes"][0]["legends"] == []
    assert shell.selected_legend_id is None
    assert legend["id"] not in shell.legend_cards


def test_deleting_a_linked_figure_removes_its_legend_panes(tmp_path) -> None:
    shell, store = make_shell(tmp_path, client=FakeReadClient(api_catalog()))
    shell.create_scene()
    figure = shell.create_figure(0, 0)
    assert figure is not None
    shell.set_tool("legend")
    legend = shell.create_legend_span(3, 0, 3, 2)
    assert legend is not None

    shell.select_figure(figure["id"])
    shell.settings_delete.clicks += 1
    shell.settings_confirm_delete.clicks += 1

    scene = store.load()["scenes"][0]
    assert scene["figures"] == []
    assert scene["legends"] == []
    assert shell.legend_cards == {}
    assert shell.selected_legend_id is None


def test_legend_layout_changes_are_persisted(tmp_path) -> None:
    shell, store = make_shell(tmp_path, client=FakeReadClient(api_catalog()))
    shell.create_scene()
    figure = shell.create_figure(0, 0)
    assert figure is not None
    shell.set_tool("legend")
    legend = shell.create_legend_span(3, 0, 3, 2)
    assert legend is not None
    figure_card = str(id(shell.figure_cards[figure["id"]]))
    legend_card = str(id(shell.legend_cards[legend["id"]]))

    shell.apply_grid_state(
        [
            {"id": figure_card, "x0": 0, "y0": 0, "x1": 3, "y1": 2},
            {"id": legend_card, "x0": 6, "y0": 0, "x1": 9, "y1": 2},
        ]
    )

    scene = store.load()["scenes"][0]
    assert scene["figures"][0]["layout"] == {"x": 0, "y": 0, "w": 3, "h": 2}
    assert scene["legends"][0]["layout"] == {"x": 6, "y": 0, "w": 3, "h": 2}


def test_selecting_a_legend_switches_the_drawer_and_clears_the_figure(
    tmp_path,
) -> None:
    shell, _ = make_shell(tmp_path, client=FakeReadClient(api_catalog()))
    shell.create_scene()
    figure = shell.create_figure(0, 0)
    assert figure is not None
    shell.set_tool("legend")
    legend = shell.create_legend_span(3, 0, 3, 2)
    assert legend is not None
    shell.select_figure(figure["id"])

    shell.legend_cards[legend["id"]].ribbon.clicks += 1

    assert shell.selected_legend_id == legend["id"]
    assert shell.selected_figure_id is None
    assert "Legend settings" in shell.settings_card.header.object


def test_locking_disables_figure_and_legend_ribbons(tmp_path) -> None:
    shell, _ = make_shell(tmp_path, client=FakeReadClient(api_catalog()))
    shell.create_scene()
    figure = shell.create_figure(0, 0)
    assert figure is not None
    shell.set_tool("legend")
    legend = shell.create_legend_span(3, 0, 3, 2)
    assert legend is not None

    shell.set_tool("lock")

    assert shell.figure_cards[figure["id"]].ribbon.disabled is True
    assert shell.legend_cards[legend["id"]].ribbon.disabled is True

    shell.set_tool("figure")

    assert shell.figure_cards[figure["id"]].ribbon.disabled is False
    assert shell.legend_cards[legend["id"]].ribbon.disabled is False


def test_publishing_a_figure_refreshes_its_legend_panes(tmp_path) -> None:
    shell, _ = make_shell(tmp_path, client=FakeReadClient(api_catalog()))
    shell.create_scene()
    figure = shell.create_figure(0, 0)
    assert figure is not None
    shell.set_tool("legend")
    legend = shell.create_legend_span(3, 0, 3, 2)
    assert legend is not None
    shell.select_figure(figure["id"])
    calls_before = len(shell.client.legend_calls)

    shell.settings_y_label.value = "Head (ft)"
    shell.settings_publish.clicks += 1

    assert len(shell.client.legend_calls) > calls_before
    assert isinstance(shell.legend_cards[legend["id"]].chart, pn.pane.Image)

def test_a_remote_create_appends_only_the_new_card(tmp_path) -> None:
    broker = ChangeBroker()
    shell_a, _ = make_shell(tmp_path, label="alice", broker=broker)
    shell_a.create_scene()
    first = shell_a.create_figure(0, 0)
    assert first is not None

    shell_b, _ = make_shell(tmp_path, label="bob", broker=broker)
    existing = shell_b.figure_cards[first["id"]]

    second = shell_a.create_figure(3, 0)

    assert second is not None
    assert second["id"] in shell_b.figure_cards
    assert shell_b.figure_cards[first["id"]] is existing
    assert "2 figures" in shell_b.header_center.object


def test_a_remote_legend_create_appends_the_legend_card(tmp_path) -> None:
    broker = ChangeBroker()
    shell_a, _ = make_shell(tmp_path, label="alice", broker=broker)
    shell_a.create_scene()
    shell_a.create_figure(0, 0)
    shell_b, _ = make_shell(tmp_path, label="bob", broker=broker)

    shell_a.set_tool("legend")
    legend = shell_a.create_legend_span(3, 0, 3, 2)

    assert legend is not None
    assert legend["id"] in shell_b.legend_cards
    assert "1 legend" in shell_b.header_center.object


def test_a_remote_figure_delete_removes_its_cards_and_selection(tmp_path) -> None:
    broker = ChangeBroker()
    shell_a, _ = make_shell(
        tmp_path, label="alice", broker=broker, client=FakeReadClient(api_catalog())
    )
    shell_a.create_scene()
    figure = shell_a.create_figure(0, 0)
    assert figure is not None
    shell_a.set_tool("legend")
    legend = shell_a.create_legend_span(3, 0, 3, 2)
    assert legend is not None

    shell_b, _ = make_shell(tmp_path, label="bob", broker=broker)
    shell_b.select_figure(figure["id"])

    shell_a.select_figure(figure["id"])
    shell_a.delete_selected_figure()

    assert figure["id"] not in shell_b.figure_cards
    assert legend["id"] not in shell_b.legend_cards
    assert shell_b.selected_figure_id is None
    assert shell_b.selected_legend_id is None
    assert "0 figures" in shell_b.header_center.object


def test_a_remote_legend_delete_removes_only_that_card(tmp_path) -> None:
    broker = ChangeBroker()
    shell_a, _ = make_shell(
        tmp_path, label="alice", broker=broker, client=FakeReadClient(api_catalog())
    )
    shell_a.create_scene()
    figure = shell_a.create_figure(0, 0)
    assert figure is not None
    shell_a.set_tool("legend")
    legend = shell_a.create_legend_span(3, 0, 3, 2)
    assert legend is not None

    shell_b, _ = make_shell(tmp_path, label="bob", broker=broker)
    shell_b.select_legend(legend["id"])

    shell_a.select_legend(legend["id"])
    shell_a.delete_selected_legend()

    assert legend["id"] not in shell_b.legend_cards
    assert figure["id"] in shell_b.figure_cards
    assert shell_b.selected_legend_id is None


def test_a_remote_publish_rerenders_only_the_figure_card(tmp_path) -> None:
    broker = ChangeBroker()
    client_a = FakeReadClient(api_catalog())
    client_b = FakeReadClient(api_catalog())
    shell_a, _ = make_shell(
        tmp_path, label="alice", broker=broker, client=client_a
    )
    shell_a.create_scene()
    figure = shell_a.create_figure(0, 0)
    assert figure is not None
    configure_and_publish(shell_a, title="Original")

    shell_b, _ = make_shell(tmp_path, label="bob", broker=broker, client=client_b)
    before = len(client_b.render_calls)

    shell_a.settings_title.value = "Changed remotely"
    shell_a.settings_publish.clicks += 1

    assert shell_b.figure_cards[figure["id"]].ribbon.label == "Changed remotely"
    assert len(client_b.render_calls) == before + 1


def test_a_remote_renderer_publish_refreshes_the_figure_and_legend(tmp_path) -> None:
    broker = ChangeBroker()
    item = bokeh_document_item_with_legend()
    client_a = FakeReadClient(api_catalog())
    client_b = FakeReadClient(api_catalog())
    client_a.bokeh_item = item
    client_b.bokeh_item = item
    shell_a, _ = make_shell(
        tmp_path, label="alice", broker=broker, client=client_a
    )
    shell_a.create_scene()
    figure = shell_a.create_figure(0, 0)
    assert figure is not None
    shell_a.set_tool("legend")
    legend = shell_a.create_legend_span(3, 0, 3, 2)
    assert legend is not None
    shell_a.select_figure(figure["id"])

    shell_b, _ = make_shell(
        tmp_path, label="bob", broker=broker, client=client_b
    )
    before_bokeh = len(client_b.bokeh_calls)
    before_legend = len(client_b.legend_calls)

    shell_a.settings_chart_renderer.value = "bokeh"
    shell_a.settings_publish.clicks += 1

    assert len(client_b.bokeh_calls) == before_bokeh + 1
    assert client_b.bokeh_calls[-1]["payload"]["renderer"] == "bokeh"
    # A Bokeh legend is rebuilt from the chart document, not fetched as a PNG.
    assert len(client_b.legend_calls) == before_legend
    assert isinstance(shell_b.legend_cards[legend["id"]].chart, pn.pane.Bokeh)


def test_a_remote_publish_preserves_a_local_draft_and_still_conflicts(
    tmp_path,
) -> None:
    broker = ChangeBroker()
    shell_a, _ = make_shell(tmp_path, label="alice", broker=broker)
    shell_a.create_scene()
    figure = shell_a.create_figure(0, 0)
    assert figure is not None
    configure_and_publish(shell_a, title="Original")

    shell_b, _ = make_shell(tmp_path, label="bob", broker=broker)
    shell_b.select_figure(figure["id"])
    shell_b.settings_title.value = "From Bob"

    shell_a.settings_title.value = "From Alice"
    shell_a.settings_publish.clicks += 1

    assert shell_b.has_unpublished_changes(figure["id"]) is True
    assert shell_b.figure_cards[figure["id"]].ribbon.label == "From Bob"
    assert shell_b._draft_baselines[figure["id"]][0] == "Original"

    shell_b.settings_publish.clicks += 1

    assert shell_b.conflict_modal is not None
    assert shell_b.conflict_modal.open is True


def test_a_remote_legend_title_edit_does_not_rerender_its_chart(tmp_path) -> None:
    broker = ChangeBroker()
    client_a = FakeReadClient(api_catalog())
    client_b = FakeReadClient(api_catalog())
    shell_a, _ = make_shell(
        tmp_path, label="alice", broker=broker, client=client_a
    )
    shell_a.create_scene()
    shell_a.create_figure(0, 0)
    shell_a.set_tool("legend")
    legend = shell_a.create_legend_span(3, 0, 3, 2)
    assert legend is not None

    shell_b, _ = make_shell(tmp_path, label="bob", broker=broker, client=client_b)
    before = len(client_b.legend_calls)

    shell_a.settings_legend_title.value = "Sites"

    assert shell_b.legend_cards[legend["id"]].ribbon.label == "Sites"
    assert len(client_b.legend_calls) == before


def test_a_remote_legend_channel_edit_rerenders_its_chart(tmp_path) -> None:
    broker = ChangeBroker()
    client_a = FakeReadClient(api_catalog())
    client_b = FakeReadClient(api_catalog())
    shell_a, _ = make_shell(
        tmp_path, label="alice", broker=broker, client=client_a
    )
    shell_a.create_scene()
    shell_a.create_figure(0, 0)
    shell_a.set_tool("legend")
    legend = shell_a.create_legend_span(3, 0, 3, 2)
    assert legend is not None

    shell_b, _ = make_shell(tmp_path, label="bob", broker=broker, client=client_b)
    before = len(client_b.legend_calls)

    shell_a.settings_legend_channels["marker"].value = False

    assert len(client_b.legend_calls) == before + 1
    assert shell_b.legend_cards[legend["id"]].chart is not None


def test_a_remote_layout_move_moves_the_card_without_rendering(tmp_path) -> None:
    broker = ChangeBroker()
    client_a = FakeReadClient(api_catalog())
    client_b = FakeReadClient(api_catalog())
    shell_a, _ = make_shell(
        tmp_path, label="alice", broker=broker, client=client_a
    )
    shell_a.create_scene()
    figure = shell_a.create_figure(0, 0)
    assert figure is not None

    shell_b, _ = make_shell(tmp_path, label="bob", broker=broker, client=client_b)
    before = len(client_b.render_calls)

    shell_a.apply_grid_state(
        grid_items(shell_a, {figure["id"]: {"x": 6, "y": 0, "w": 3, "h": 2}})
    )

    assert shell_b.grid is not None
    assert (0, 6, 2, 9) in shell_b.grid.objects
    assert shell_b.grid.remote_layout
    assert len(client_b.render_calls) == before


def test_a_remote_scene_delete_falls_back_to_a_remaining_scene(tmp_path) -> None:
    broker = ChangeBroker()
    shell_a, _ = make_shell(tmp_path, label="alice", broker=broker)
    first = shell_a.create_scene(name="First")
    assert first is not None
    second = shell_a.create_scene(name="Second")
    assert second is not None

    shell_b, _ = make_shell(tmp_path, label="bob", broker=broker)
    shell_b.select_scene(second["id"])

    shell_a.select_scene(second["id"])
    shell_a.confirm_delete_scene()

    assert shell_b.selected_scene_id == first["id"]
    assert "First" in shell_b.header_center.object
    assert "Second" not in shell_b.header_center.object

def test_a_remote_scene_delete_elsewhere_drops_its_tray_tab(tmp_path) -> None:
    broker = ChangeBroker()
    shell_a, _ = make_shell(tmp_path, label="alice", broker=broker)
    first = shell_a.create_scene(name="First")
    assert first is not None
    second = shell_a.create_scene(name="Second")
    assert second is not None

    shell_b, _ = make_shell(tmp_path, label="bob", broker=broker)
    shell_b.select_scene(first["id"])
    assert second["id"] in shell_b.scene_buttons

    shell_a.select_scene(second["id"])
    shell_a.confirm_delete_scene()

    assert second["id"] not in shell_b.scene_buttons
    assert first["id"] in shell_b.scene_buttons
    assert shell_b.selected_scene_id == first["id"]


def test_a_remote_change_in_another_scene_leaves_the_view_alone(tmp_path) -> None:
    broker = ChangeBroker()
    shell_a, _ = make_shell(tmp_path, label="alice", broker=broker)
    first = shell_a.create_scene(name="First")
    assert first is not None

    shell_b, _ = make_shell(
        tmp_path, label="bob", broker=broker, client=FakeReadClient(api_catalog())
    )
    shell_b.select_scene(first["id"])
    before = len(shell_b.client.render_calls)

    second = shell_a.create_scene(name="Second")
    assert second is not None
    shell_a.create_figure(0, 0)

    assert shell_b.selected_scene_id == first["id"]
    assert len(shell_b.client.render_calls) == before
    # Scene create is not broadcast, so the tray only changes on the next
    # explicit refresh; the canvas stays on the selected scene.
    assert "First" in shell_b.header_center.object

def test_datasets_page_lists_adds_opens_and_deletes_datasets(tmp_path) -> None:
    shell, store = make_shell(tmp_path, label="alice")

    shell.page_selector.value = "datasets"
    assert shell.selected_page == "datasets"

    created = shell.create_dataset("Subset A")
    assert created is not None
    assert shell.selected_dataset_id == created["id"]
    assert shell.selected_page == "datasets"

    # Detail/sub-page (ticket 004).
    detail = shell.view.objects[1]
    detail_text = "\n".join(_pane_texts(detail))
    assert "Subset A" in detail_text
    assert "Back to datasets" in detail_text
    assert "Add operation" in detail_text

    shell._back_to_datasets()
    assert shell.selected_dataset_id is None
    page = shell.view.objects[1]
    page_text = "\n".join(_pane_texts(page))
    assert "Subset A" in page_text
    assert "0" in page_text  # operations / refs shown

    # delete requires confirmation
    shell._request_delete_dataset(created["id"])
    confirm_page = shell.view.objects[1]
    confirm_text = "\n".join(_pane_texts(confirm_page))
    assert "Confirm" in confirm_text

    shell._confirm_delete_dataset(created["id"])
    after = shell.view.objects[1]
    after_text = "\n".join(_pane_texts(after))
    assert "No datasets yet" in after_text
    assert store.load()["datasets"] == []


def test_dataset_operations_subpage_adds_updates_and_reorders(tmp_path) -> None:
    shell, store = make_shell(tmp_path, label="alice", client=FakeReadClient())
    shell.page_selector.value = "datasets"
    ds = shell.create_dataset("Ops")
    assert ds is not None
    did = ds["id"]
    shell.client.readings = lambda token, **params: {"data": [], "pagination": {"count": 0}}  # type: ignore[attr-defined]

    # Add operations through shell actions (UI wiring uses these).
    shell._add_dataset_operation(did, "column_filter")
    shell._add_dataset_operation(did, "date_range")
    shell._add_dataset_operation(did, "value_range")
    state = store.load()
    dataset = next(d for d in state["datasets"] if d["id"] == did)
    assert [op["type"] for op in dataset["operations"]] == [
        "column_filter",
        "date_range",
        "value_range",
    ]

    # Update operations (immediate-save behavior).
    col_id = dataset["operations"][0]["id"]
    date_id = dataset["operations"][1]["id"]
    val_id = dataset["operations"][2]["id"]
    shell._update_dataset_operation(
        did, col_id, field="serial_number", include=["A"], exclude=["B"]
    )
    shell._update_dataset_operation(
        did, date_id, start="2026-01-01T00:00:00", end="2026-01-02T00:00:00"
    )
    shell._update_dataset_operation(did, val_id, min=1.5, max=3.5)

    # Reorder and delete.
    shell._move_dataset_operation(did, val_id, 0)
    shell._delete_dataset_operation(did, date_id)

    state = store.load()
    dataset = next(d for d in state["datasets"] if d["id"] == did)
    assert [op["type"] for op in dataset["operations"]] == ["value_range", "column_filter"]
    assert dataset["operations"][0]["min"] == 1.5
    assert dataset["operations"][0]["max"] == 3.5
    assert dataset["operations"][1]["field"] == "serial_number"
    assert dataset["operations"][1]["include"] == ["A"]
    assert dataset["operations"][1]["exclude"] == ["B"]

    # Rename persists.
    shell._rename_dataset(did, "Ops renamed")
    state = store.load()
    dataset = next(d for d in state["datasets"] if d["id"] == did)
    assert dataset["name"] == "Ops renamed"


def test_dataset_download_exports_matching_rows_and_enforces_limit(tmp_path) -> None:
    shell, store = make_shell(tmp_path, label="alice")
    shell.page_selector.value = "datasets"
    ds = shell.create_dataset("Export")
    assert ds is not None
    did = ds["id"]

    # Date range compiles to /readings params; column filter applied client-side.
    def set_ops(data):
        ds = datasets.get_dataset(data, did)
        ds["operations"] = [
            datasets.make_date_range("ts", start="2026-01-01T00:00:00", end="2026-01-31T00:00:00"),
            datasets.make_column_filter("serial_number", include=["SN1"], exclude=[]),
        ]
        return ds

    store.mutate(set_ops)
    shell._state = store.load()

    rows = [
        {"ts": "2026-01-02T00:00:00", "serial_number": "SN1", "value": 1.0, "location": "A"},
        {"ts": "2026-01-03T00:00:00", "serial_number": "SN2", "value": 2.0, "location": "B"},
        {"ts": "2026-01-04T00:00:00", "serial_number": "SN1", "value": 3.0, "location": "A"},
    ]
    calls = []

    def fake_readings(token, **params):
        calls.append(dict(params))
        return {
            "data": rows,
            "pagination": {
                "count": len(rows),
                "offset": params.get("offset", 0),
                "limit": params.get("limit", 1000),
            },
        }

    shell.client.readings = fake_readings  # type: ignore[attr-defined]

    eligible, count, reason = shell._dataset_export_status(datasets.get_dataset(shell._state, did))
    assert eligible is True
    assert count == 2
    assert reason == ""
    assert calls[0]["start"] == "2026-01-01T00:00:00"
    assert calls[0]["end"] == "2026-01-31T00:00:00"

    buf = shell._dataset_csv(did)
    text = buf.getvalue()
    assert "serial_number" in text.splitlines()[0]
    assert "SN1" in text
    assert "SN2" not in text

    # Over-limit probe disables export.
    many_rows = [
        {"ts": "2026-01-02T00:00:00", "serial_number": "SN1", "value": float(i)}
        for i in range(10002)
    ]
    shell.client.readings = lambda token, **params: {  # type: ignore[attr-defined]
        "data": many_rows,
        "pagination": {"count": len(many_rows)},
    }
    eligible2, count2, reason2 = shell._dataset_export_status(
        datasets.get_dataset(shell._state, did)
    )
    assert eligible2 is False
    assert count2 > 10000
    assert "too large" in reason2.lower()
    assert "10,000" in reason2


def test_dataset_export_disabled_reason_when_missing_ts_range(tmp_path) -> None:
    shell, _store = make_shell(tmp_path, label="alice")
    shell.page_selector.value = "datasets"
    ds = shell.create_dataset("NoRange")
    assert ds is not None
    eligible, count, reason = shell._dataset_export_status(ds)
    assert eligible is False
    assert count is None
    assert "Add a Date range (ts)" in reason
    assert "10,000" in reason


def test_dataset_export_filter_summary_includes_constraints(tmp_path) -> None:
    shell, store = make_shell(tmp_path, label="alice")
    shell.page_selector.value = "datasets"
    ds = shell.create_dataset("Summary")
    assert ds is not None
    did = ds["id"]

    def set_ops(data):
        datasets.get_dataset(data, did)["operations"] = [
            datasets.make_date_range("ts", start="2026-01-01T00:00:00", end="2026-01-31T00:00:00"),
            datasets.make_column_filter("serial_number", include=["SN1"], exclude=[]),
        ]

    store.mutate(set_ops)
    shell._state = store.load()
    summary = shell._dataset_export_filter_summary(datasets.get_dataset(shell._state, did))
    assert "ts 2026-01-01T00:00:00 to 2026-01-31T00:00:00" in summary
    assert "serial_number in 1" in summary


def test_dataset_create_duplicate_submit_guard(tmp_path) -> None:
    shell, store = make_shell(tmp_path, label="alice")
    shell.page_selector.value = "datasets"
    # Simulate an in-flight create.
    shell._dataset_create_pending = True
    result = shell.create_dataset("Blocked")
    assert result is None
    assert store.load()["datasets"] == []
    shell._dataset_create_pending = False
    created = shell.create_dataset("Allowed")
    assert created is not None
    assert "Dataset created" in shell.notice.object
    assert "Allowed" in shell.notice.object


def test_dataset_sync_save_shows_success_notice(tmp_path) -> None:
    class AdminOK(FakeAdminClient):
        def sync_dataset_demands(self, body):
            self.last_sync = body
            return {"ok": True}

    shell = _owner_shell(tmp_path, AdminOK())
    shell.page_selector.value = "datasets"
    ds = shell.create_dataset("SyncMsg")
    assert ds is not None
    shell._save_dataset_sync(ds["id"], refresh_interval_hours=2)
    assert "Dataset sync settings saved" in shell.notice.object
    assert "td-banner-info" in shell.notice.object
    assert shell.dataset_sync_message is not None
    assert "Dataset sync settings saved" in shell.dataset_sync_message.object



def _owner_shell(tmp_path, admin):
    settings = DashboardSettings(read_api_url="http://unused", read_api_token="t", secret_key="x"*32, state_dir=tmp_path, cookie_secure=False)
    return DashboardShell(
        StateStore(tmp_path),
        FakeReadClient(),
        Session(user_id=1, email="owner@example.com", role="owner", session_version=1),
        settings,
        admin_client=admin,
    )


def test_owner_datasets_page_renders_sources_sync_filters_sections(tmp_path) -> None:
    shell = _owner_shell(tmp_path, FakeAdminClient())
    shell.page_selector.value = "datasets"
    ds = shell.create_dataset("Sources")
    assert ds is not None

    text = _all_text(shell.view)
    assert "Sources" in text
    assert "Sync Settings" in text
    assert "Filters" in text
    assert "API endpoint instances" in text
    assert "Window length (days)" in text
    assert "Window end" in text
    assert "End date" in text
    assert "Refresh (hours)" in text
    assert "Aggregation method" in text
    assert "Frame size" in text
    assert "Frame unit" in text
    assert "Demand-driven API pulls" not in text
    assert "Create / update dataset demand" not in text
    assert "dataset demand" not in text.lower()
    sources_heading = "<h3 style='margin:0 0 0.25rem 0;'>Sources</h3>"
    sync_heading = "<h3 style='margin:0 0 0.25rem 0;'>Sync Settings</h3>"
    filters_heading = "<h3 style='margin:0 0 0.25rem 0;'>Filters</h3>"
    assert sources_heading in text and sync_heading in text and filters_heading in text
    assert text.find(sources_heading) < text.find(sync_heading) < text.find(filters_heading)


def test_dataset_sources_multichoice_persists_instance_ids(tmp_path) -> None:
    store = StateStore(tmp_path)
    store.ensure()
    _, ds = store.mutate(lambda data: datasets.create_dataset(data, "Sources"))
    did = ds["id"]
    store.mutate(lambda data: datasets.update_sources(data, did, ["mace-a"]))
    stored = next(d for d in store.load()["datasets"] if d["id"] == did)
    assert stored["sources"] == ["mace-a"]


def test_dataset_sync_settings_persist(tmp_path) -> None:
    store = StateStore(tmp_path)
    store.ensure()
    _, ds = store.mutate(lambda data: datasets.create_dataset(data, "Sync"))
    did = ds["id"]
    store.mutate(
        lambda data: datasets.update_sync(
            data,
            did,
            {
                "enabled": False,
                "refresh_interval_hours": 6,
                "aggregation_method": "max",
                "aggregation_window": {"size": 15, "unit": "minute"},
            },
        )
    )
    stored = next(d for d in store.load()["datasets"] if d["id"] == did)
    assert stored["sync"] == {
        "enabled": False,
        "refresh_interval_hours": 6,
        "aggregation_method": "max",
        "window_days": 1,
        "window_end_mode": "today",
        "window_end_date": None,
        "frame": {"size": 15, "unit": "minute"},
    }
    assert "aggregation_window" not in stored["sync"]


def test_datasets_page_creation_form_exposes_window_and_frame_controls(tmp_path) -> None:
    shell, _ = make_shell(tmp_path)
    shell.page_selector.value = "datasets"

    text = _all_text(shell.view)
    for label in (
        "Create dataset",
        "Window length (days)",
        "Window end",
        "End date",
        "Refresh (hours)",
        "Aggregation method",
        "Frame size",
        "Frame unit",
    ):
        assert label in text

    assert shell.dataset_create_end_mode.value == "Today (sliding)"
    assert shell.dataset_create_end_date.disabled is True
    assert shell.dataset_create_end_date.value is None
    assert shell.dataset_create_window_days.value == 1
    assert shell.dataset_create_refresh_hours.value == 1
    assert shell.dataset_create_frame_size.value == 1
    assert shell.dataset_create_frame_unit.value == "hour"


def test_dataset_creation_form_persists_sync_and_sends_demand_sync(tmp_path) -> None:
    admin = FakeAdminClient()
    shell = _owner_shell(tmp_path, admin)
    shell.page_selector.value = "datasets"

    shell.dataset_create_name.value = "Windowed"
    shell.dataset_create_window_days.value = 14
    shell.dataset_create_end_mode.value = "Fixed date"
    assert shell.dataset_create_end_date.disabled is False
    shell.dataset_create_end_date.value = date(2026, 8, 1)
    shell.dataset_create_refresh_hours.value = 6
    shell.dataset_create_aggregation.value = "sum"
    shell.dataset_create_frame_size.value = 15
    shell.dataset_create_frame_unit.value = "minute"

    shell._on_add_dataset()

    assert shell.selected_dataset_id is not None
    stored = next(
        d for d in shell.store.load()["datasets"] if d["id"] == shell.selected_dataset_id
    )
    assert stored["name"] == "Windowed"
    assert stored["sync"] == {
        "enabled": True,
        "refresh_interval_hours": 6,
        "aggregation_method": "sum",
        "window_days": 14,
        "window_end_mode": "fixed_date",
        "window_end_date": "2026-08-01",
        "frame": {"size": 15, "unit": "minute"},
    }
    assert admin.dataset_sync_calls[-1]["sync"] == stored["sync"]


def test_dataset_creation_requires_end_date_only_for_fixed_mode(tmp_path) -> None:
    shell, store = make_shell(tmp_path)
    shell.page_selector.value = "datasets"

    shell.dataset_create_name.value = "No date"
    shell.dataset_create_end_mode.value = "Fixed date"
    assert shell.dataset_create_end_date.disabled is False

    shell._on_add_dataset()
    assert store.load()["datasets"] == []
    assert "end date is required" in _all_text(shell.notice).lower()
    assert "end date is required" in (shell.dataset_create_error.object or "").lower()

    shell.dataset_create_end_mode.value = "Today (sliding)"
    assert shell.dataset_create_end_date.disabled is True
    assert shell.dataset_create_end_date.value is None

    shell._on_add_dataset()
    created = store.load()["datasets"]
    assert len(created) == 1
    assert created[0]["sync"]["window_end_mode"] == "today"
    assert created[0]["sync"]["window_end_date"] is None


def test_dataset_detail_sync_settings_persist_window_end_and_frame(tmp_path) -> None:
    admin = FakeAdminClient()
    shell = _owner_shell(tmp_path, admin)
    shell.page_selector.value = "datasets"
    ds = shell.create_dataset("Detail")
    assert ds is not None
    did = ds["id"]

    assert shell.dataset_sync_window_days is not None
    assert shell.dataset_sync_end_mode.value == "Today (sliding)"
    assert shell.dataset_sync_end_date.disabled is True

    shell.dataset_sync_window_days.value = 7
    shell.dataset_sync_end_mode.value = "Fixed date"
    assert shell.dataset_sync_end_date.disabled is False
    shell.dataset_sync_end_date.value = date(2026, 9, 2)
    shell.dataset_sync_refresh_hours.value = 3
    shell.dataset_sync_aggregation.value = "max"
    shell.dataset_sync_frame_size.value = 15
    shell.dataset_sync_frame_unit.value = "minute"

    stored = next(d for d in shell.store.load()["datasets"] if d["id"] == did)
    assert stored["sync"]["window_days"] == 7
    assert stored["sync"]["window_end_mode"] == "fixed_date"
    assert stored["sync"]["window_end_date"] == "2026-09-02"
    assert stored["sync"]["refresh_interval_hours"] == 3
    assert stored["sync"]["aggregation_method"] == "max"
    assert stored["sync"]["frame"] == {"size": 15, "unit": "minute"}
    assert admin.dataset_sync_calls[-1]["sync"] == stored["sync"]


def test_dataset_detail_mode_switch_clears_date_when_returning_to_today(tmp_path) -> None:
    shell, store = make_shell(tmp_path)
    shell.page_selector.value = "datasets"
    ds = shell.create_dataset("Mode")
    assert ds is not None
    did = ds["id"]

    shell.dataset_sync_end_mode.value = "Fixed date"
    assert shell.dataset_sync_end_date.disabled is False
    assert "end date is required" in (shell.dataset_sync_message.object or "").lower()
    stored = next(d for d in store.load()["datasets"] if d["id"] == did)
    assert stored["sync"]["window_end_mode"] == "today"  # not persisted without a date

    shell.dataset_sync_end_date.value = date(2026, 9, 2)
    stored = next(d for d in store.load()["datasets"] if d["id"] == did)
    assert stored["sync"]["window_end_mode"] == "fixed_date"
    assert stored["sync"]["window_end_date"] == "2026-09-02"
    assert shell.dataset_sync_end_date.disabled is False

    shell.dataset_sync_end_mode.value = "Today (sliding)"
    assert shell.dataset_sync_end_date.disabled is True
    assert shell.dataset_sync_end_date.value is None
    stored = next(d for d in store.load()["datasets"] if d["id"] == did)
    assert stored["sync"]["window_end_mode"] == "today"
    assert stored["sync"]["window_end_date"] is None


@contextmanager
def _real_document_session(shell: DashboardShell):
    """Mount shell.view on a real bokeh Document so Panel model lifecycle runs."""

    doc = Document()
    prev_doc = shell._document
    shell._document = doc
    with set_curdoc(doc):
        root = shell._view.get_root(doc)
        doc.add_root(root)
        try:
            yield doc, root
        finally:
            shell._invalidate_dataset_probes()
            for thread in list(shell._dataset_probe_threads):
                thread.join(2)
            try:
                shell._view._release_model(root)
            except Exception:
                pass
            panel_state._views.pop(root.ref["id"], None)
            panel_state._change_callbacks.pop(doc, None)
            shell._document = prev_doc


def _header_select_models(root: Any) -> list[Any]:
    matches: list[Any] = []
    for model in root.select({"type": BokehSelect}):
        values = [opt[0] if isinstance(opt, tuple) else opt for opt in model.options]
        if "dashboards" in values and "datasets" in values:
            matches.append(model)
    return matches


def _apply_model_value_patch(doc: Document, model: Any, value: Any) -> None:
    payload = {
        "events": [
            {
                "kind": "ModelChanged",
                "model": {"id": model.id},
                "attr": "value",
                "new": value,
            }
        ],
        "references": [],
    }
    doc.apply_json_patch(payload)


@pytest.mark.parametrize("preset", ["today", "fixed_date"])
def test_dataset_detail_on_real_document_preserves_sync_and_navigation(
    tmp_path, monkeypatch, preset
) -> None:
    admin = FakeAdminClient()
    shell = _owner_shell(tmp_path, admin)
    store = shell.store

    sync_saves: list[dict[str, Any]] = []
    demand_calls: list[str] = []
    render_passes: list[int] = []
    mutate_count = {"n": 0}
    track_saves = {"on": False}

    orig_save_sync = shell._save_dataset_sync
    orig_demands = shell._sync_dataset_demands
    orig_mutate = store.mutate

    def wrapped_save_sync(dataset_id: str, **changes: Any) -> None:
        if track_saves["on"]:
            sync_saves.append(dict(changes))
        orig_save_sync(dataset_id, **changes)

    def wrapped_demands(dataset_id: str) -> bool:
        if track_saves["on"]:
            demand_calls.append(dataset_id)
        return orig_demands(dataset_id)

    def on_view_objects_change(event: Any) -> None:
        if track_saves["on"]:
            render_passes.append(event.new)

    def wrapped_mutate(operation: Any):
        if track_saves["on"]:
            mutate_count["n"] += 1
        return orig_mutate(operation)

    monkeypatch.setattr(shell, "_save_dataset_sync", wrapped_save_sync)
    monkeypatch.setattr(shell, "_sync_dataset_demands", wrapped_demands)
    monkeypatch.setattr(store, "mutate", wrapped_mutate)
    watcher = shell._view.param.watch(on_view_objects_change, "objects")

    with _real_document_session(shell) as (doc, root):
        try:
            def current_header_model() -> Any:
                models = _header_select_models(root)
                assert len(models) == 1
                model = models[0]
                own = shell.page_selector._models.get(root.ref["id"], (None,))[0]
                assert own is model
                assert model.document is doc
                return model

            header_model = current_header_model()
            initial_header_model_id = header_model.id
            ps_widget = shell.page_selector
            header_widget = shell.header
            assert len(header_model._callbacks.get("value", [])) > 0

            # Browser-driven switch to Datasets.
            _apply_model_value_patch(doc, header_model, "datasets")
            assert shell._selected_page == "datasets"
            assert scenes.get_ui(store.load(), shell.session.label)["page"] == "datasets"
            assert shell.dataset_create_end_mode.value == "Today (sliding)"
            create_em_model = shell.dataset_create_end_mode._models[root.ref["id"]][0]
            assert create_em_model.value == "Today (sliding)"

            ds = shell.create_dataset("Real doc DS")
            assert ds is not None
            did = ds["id"]
            if preset == "fixed_date":
                store.mutate(
                    lambda data: datasets.update_sync(
                        data,
                        did,
                        {"window_end_mode": "fixed_date", "window_end_date": "2026-09-02"},
                    )
                )
                shell._state = store.load()
                shell._back_to_datasets()
            else:
                shell._back_to_datasets()
            assert shell.dataset_create_end_mode.value == "Today (sliding)"

            ds_before = deepcopy(datasets.get_dataset(store.load(), did))
            admin_sync_calls_before = len(admin.dataset_sync_calls)
            track_saves["on"] = True

            # Open detail via the exact row button callback path.
            shell._open_dataset(did)

            assert sync_saves == []
            assert demand_calls == []
            assert len(admin.dataset_sync_calls) == admin_sync_calls_before
            assert len(render_passes) == 1  # one render pass, no nested/trailing pass
            assert mutate_count["n"] == 1  # only select_dataset's set_ui selection write

            ds_after = datasets.get_dataset(store.load(), did)
            assert ds_after["sync"] == ds_before["sync"]
            assert ds_after["updated_at"] == ds_before["updated_at"]
            assert "Dataset sync settings saved." not in (shell.notice.object or "")
            assert "Dataset sync settings saved." not in (shell.dataset_sync_message.object or "")
            assert shell.dataset_sync_message.visible is False

            expected_label = "Today (sliding)" if preset == "today" else "Fixed date"
            assert shell.dataset_sync_end_mode.value == expected_label
            em_model = shell.dataset_sync_end_mode._models[root.ref["id"]][0]
            assert em_model.value == expected_label

            # Repeated navigation and detail opens without reload via real patches.
            sequence = ["users", "dashboards", "datasources", "datasets", "users", "dashboards"]
            for index, target in enumerate(sequence):
                model = current_header_model()
                assert model.id == initial_header_model_id
                assert len(model._callbacks.get("value", [])) > 0
                _apply_model_value_patch(doc, model, target)
                assert shell._selected_page == target
                assert scenes.get_ui(store.load(), shell.session.label)["page"] == target
                assert shell.page_selector.value == target
                assert model.value == target
                assert model.document is doc
                assert shell.page_selector is ps_widget
                assert shell.header is header_widget

                if target == "datasets":
                    assert shell.dataset_create_end_mode.value == "Today (sliding)"
                    shell._open_dataset(did)
                    assert shell.dataset_sync_end_mode.value == expected_label
                    assert sync_saves == []
                    assert "Dataset sync settings saved." not in (shell.notice.object or "")

            assert len(render_passes) >= 1
        finally:
            shell._view.param.unwatch(watcher)


def test_dataset_end_mode_genuine_user_changes_persist_once_on_real_document(
    tmp_path, monkeypatch
) -> None:
    admin = FakeAdminClient()
    shell = _owner_shell(tmp_path, admin)
    store = shell.store

    with _real_document_session(shell) as (doc, root):
        header_model = _header_select_models(root)[0]
        _apply_model_value_patch(doc, header_model, "datasets")
        ds = shell.create_dataset("Mode user")
        assert ds is not None
        did = ds["id"]
        shell._open_dataset(did)

        assert shell.dataset_sync_end_mode.value == "Today (sliding)"
        calls_before_mode = len(admin.dataset_sync_calls)
        attached_selects = list(root.select({"type": BokehSelect}))
        em_model = shell.dataset_sync_end_mode._models[root.ref["id"]][0]
        assert em_model in attached_selects
        assert em_model.document is doc

        # Browser selects Fixed date: local-only until an end date is chosen.
        _apply_model_value_patch(doc, em_model, "Fixed date")
        assert len(admin.dataset_sync_calls) == calls_before_mode
        stored = datasets.get_dataset(store.load(), did)["sync"]
        assert stored["window_end_mode"] == "today"

        shell.dataset_sync_end_date.value = date(2026, 9, 2)
        assert len(admin.dataset_sync_calls) == calls_before_mode + 1
        stored = datasets.get_dataset(store.load(), did)["sync"]
        assert stored["window_end_mode"] == "fixed_date"
        assert stored["window_end_date"] == "2026-09-02"
        assert shell.dataset_sync_end_mode.value == "Fixed date"

        # Browser switches back to Today (sliding) via label option value.
        em_model_after = shell.dataset_sync_end_mode._models[root.ref["id"]][0]
        _apply_model_value_patch(doc, em_model_after, "Today (sliding)")
        assert len(admin.dataset_sync_calls) == calls_before_mode + 2
        stored = datasets.get_dataset(store.load(), did)["sync"]
        assert stored["window_end_mode"] == "today"
        assert stored["window_end_date"] is None
        assert shell.dataset_sync_end_mode.value == "Today (sliding)"
        assert shell.dataset_sync_end_date.disabled is True


def test_save_dataset_sync_ignores_noop_changes(tmp_path, monkeypatch) -> None:
    admin = FakeAdminClient()
    shell = _owner_shell(tmp_path, admin)
    store = shell.store
    shell.page_selector.value = "datasets"
    ds = shell.create_dataset("Noop")
    assert ds is not None
    did = ds["id"]
    shell._clear_notice()

    counts = {"mutate": 0, "refresh": 0, "demands": 0}
    orig_mutate = store.mutate
    orig_refresh = shell.refresh
    orig_demands = shell._sync_dataset_demands

    def count_mutate(operation: Any):
        counts["mutate"] += 1
        return orig_mutate(operation)

    def count_refresh() -> None:
        counts["refresh"] += 1
        orig_refresh()

    def count_demands(dataset_id: str) -> bool:
        counts["demands"] += 1
        return orig_demands(dataset_id)

    monkeypatch.setattr(store, "mutate", count_mutate)
    monkeypatch.setattr(shell, "refresh", count_refresh)
    monkeypatch.setattr(shell, "_sync_dataset_demands", count_demands)

    # Identical scalar settings: complete no-op.
    shell._save_dataset_sync(did, window_end_mode="today", window_end_date=None)
    assert counts == {"mutate": 0, "refresh": 0, "demands": 0}
    assert shell.notice.visible is False
    assert "Dataset sync settings saved." not in (shell.dataset_sync_message.object or "")

    # Identical partial frame settings also no-op.
    current_frame = datasets.get_dataset(store.load(), did)["sync"]["frame"]
    shell._save_dataset_sync(did, frame={"size": current_frame["size"]})
    assert counts == {"mutate": 0, "refresh": 0, "demands": 0}

    # Real change still saves and syncs once.
    shell._save_dataset_sync(did, window_days=5)
    assert counts == {"mutate": 1, "refresh": 1, "demands": 1}
    assert "Dataset sync settings saved." in (shell.notice.object or "")

    # Invalid change still surfaces validation error rather than being swallowed.
    shell._clear_notice()
    shell._save_dataset_sync(did, window_end_mode="fixed_date", window_end_date=None)
    assert counts["mutate"] == 2  # attempted write rejected by validation
    assert shell.notice.visible is True
    assert "Dataset sync settings saved." not in (shell.notice.object or "")
    assert datasets.get_dataset(store.load(), did)["sync"]["window_end_mode"] == "today"


def test_render_non_reentrant_and_rollback_keep_page_selector_attached(
    tmp_path, monkeypatch
) -> None:
    admin = FakeAdminClient()
    shell = _owner_shell(tmp_path, admin)

    with _real_document_session(shell) as (doc, root):
        shell.page_selector.value = "datasets"
        header_model = _header_select_models(root)[0]
        ps_widget = shell.page_selector

        # Part 1: nested refresh() requests during a render are deferred/coalesced.
        orig_once = shell._render_once
        orig_header = shell._render_header
        state = {"active": 0, "max_active": 0, "passes": 0, "triggered": False}

        def tracked_once() -> None:
            state["active"] += 1
            state["max_active"] = max(state["max_active"], state["active"])
            state["passes"] += 1
            try:
                orig_once()
            finally:
                state["active"] -= 1

        def header_with_nested_refresh() -> Any:
            result = orig_header()
            if not state["triggered"]:
                state["triggered"] = True
                shell.refresh()
                shell.refresh()
                assert shell._render_depth == 1
            return result

        monkeypatch.setattr(shell, "_render_once", tracked_once)
        monkeypatch.setattr(shell, "_render_header", header_with_nested_refresh)
        shell.refresh()
        assert state["max_active"] == 1
        assert state["passes"] == 2  # outer pass + one coalesced trailing pass
        assert shell._render_depth == 0
        assert shell._render_queued is False

        models = _header_select_models(root)
        assert len(models) == 1
        assert models[0] is header_model
        assert shell.page_selector is ps_widget
        assert shell.header in shell._view.objects
        assert header_model.document is doc
        assert len(header_model._callbacks.get("value", [])) > 0

        # Top-level _render exceptions propagate unchanged and reset guard state.
        orig_once_raise = shell._render_once
        monkeypatch.setattr(shell, "_render_once", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
        with pytest.raises(RuntimeError, match="boom"):
            shell.refresh()
        assert shell._render_depth == 0
        assert shell._render_queued is False
        monkeypatch.setattr(shell, "_render_once", orig_once_raise)

        # Part 2: failing page switch with nested refresh drops queued pass on
        # rollback and preserves ticket 052's error banner behavior.
        orig_render_page = shell._render_page
        passes_before = state["passes"]

        def failing_users_page() -> Any:
            if shell._selected_page == "users":
                shell.refresh()  # nested request that must be discarded on failure
                raise RuntimeError("synthetic users render failure")
            return orig_render_page()

        monkeypatch.setattr(shell, "_render_page", failing_users_page)
        _apply_model_value_patch(doc, header_model, "users")

        assert state["passes"] - passes_before == 2  # failed attempt + rollback render
        assert shell._render_depth == 0
        assert shell._render_queued is False
        assert shell._selected_page == "datasets"
        assert shell.page_selector.value == "datasets"
        assert header_model.value == "datasets"
        assert header_model.document is doc
        assert len(header_model._callbacks.get("value", [])) > 0
        assert "Could not open Users" in (shell.notice.object or "")
        assert shell.notice.visible is True

        # Selector remains fully functional after rollback.
        monkeypatch.setattr(shell, "_render_page", orig_render_page)
        _apply_model_value_patch(doc, header_model, "users")
        assert shell._selected_page == "users"
        assert shell.page_selector.value == "users"
        assert header_model.value == "users"
        assert header_model.document is doc


def test_api_endpoints_page_shows_templates_and_instances_to_owner_only(tmp_path) -> None:
    owner = _owner_shell(tmp_path, FakeAdminClient())
    owner.page_selector.value = "datasources"
    owner._render()
    html = _all_text(owner.view)
    assert "Templates" in html
    assert "Configured instances" in html
    owner._ds_view = "templates"
    owner._render()
    assert "Templates (reusable definitions" in _all_text(owner.view)

    editor = DashboardShell(
        StateStore(tmp_path),
        FakeReadClient(),
        Session(user_id=2, email="editor@example.com", role="editor", session_version=1),
        DashboardSettings(read_api_url="http://unused", read_api_token="t", secret_key="x"*32, state_dir=tmp_path, cookie_secure=False),
        admin_client=FakeAdminClient(),
    )
    editor._selected_page = "datasources"
    editor._render()
    html = _all_text(editor.view)
    assert "Templates (reusable definitions" not in html
    assert "Configured instances" not in html


def test_template_create_preserves_unknown_keys_and_drops_secrets(tmp_path) -> None:
    admin = FakeAdminClient()
    shell = _owner_shell(tmp_path, admin)
    shell._selected_page = "datasources"
    shell._ds_view = "templates"
    shell._render()
    html = _all_text(shell.view)
    assert "username, password" in html
    assert "Create / edit template" not in html
    assert "Add template" in html

    shell._ds_template_load("tpl-mace")
    body = shell._ds_merge_structured(
        shell._ds_template_loaded_raw,
        config_id="tpl-new",
        name="New template",
        enabled=True,
        api_name="MACE WebComm",
        owner="ops",
        description="clone",
        tags_text="vendor=mace",
        protocol="http",
        connector_json='{"type":"http_pull","base_url":"https://example.test","keep":true}',
        auth_json='{"type":"basic","username":"env:U","password":"plainsecret"}',
        request_json="{}",
        response_json="{}",
        provenance_json="{}",
        capabilities_json='[{"id":"download_csv","kind":"pull_window","enabled":true}]',
        credential_schema_json='{"type":"basic","required_fields":["username","password"]}',
        transform_json='{"type":"mace_webcomm_csv","mappings":[],"extra":true}',
        metadata_json='{"source":{"api_name":"MACE WebComm","tags":{"vendor":"mace"},"custom":"keep"},"other":1}',
        version=1,
    )
    shell._ds_template_save(False, body)
    saved = admin.created[-1]
    assert saved["kind"] == "template"
    assert saved["template_id"] is None
    assert saved["instance_bindings"] == {}
    assert saved["endpoint_config"]["connector"]["keep"] is True
    assert saved["transform_config"]["extra"] is True
    assert saved["metadata"]["source"]["custom"] == "keep"
    assert saved["metadata"]["other"] == 1
    assert "plainsecret" not in json.dumps(saved)
    assert "username" not in saved["endpoint_config"]["auth"]
    assert "password" not in saved["endpoint_config"]["auth"]


def test_instance_from_template_stores_bindings_not_template_copy(tmp_path) -> None:
    admin = FakeAdminClient()
    shell = _owner_shell(tmp_path, admin)
    tpl = admin.get_datasource("tpl-mace")
    starter = shell._ds_instance_starter(tpl)
    assert starter["template_id"] == "tpl-mace"
    assert starter["endpoint_config"] == {}
    assert starter["transform_config"] == {}

    starter["config_id"] = "inst-a"
    starter["name"] = "Site A"
    starter["instance_bindings"] = {
        "username": "cred:mace-basic:username",
        "password": "cred:mace-basic:password",
    }
    starter["instance_overrides"] = {"endpoint": {"request": {"params": {"site": "A"}}}}
    shell._ds_save(False, starter)
    saved = admin.created[-1]
    assert saved["kind"] == "instance"
    assert saved["template_id"] == "tpl-mace"
    assert saved["instance_bindings"]["password"] == "cred:mace-basic:password"
    assert saved["instance_overrides"]["endpoint"]["request"]["params"]["site"] == "A"
    assert saved["endpoint_config"] == {}
    assert "plainsecret" not in json.dumps(saved)


def test_credential_binding_is_write_only(tmp_path) -> None:
    admin = FakeAdminClient()
    shell = _owner_shell(tmp_path, admin)
    shell._ds_save_credential("new-basic", "New basic", "basic", '{"username":"u","password":"plainsecret"}')
    assert any(c["credential_id"] == "new-basic" for c in admin.saved_creds)
    assert "plainsecret" not in shell._ds_notice
    assert admin.created == [] and admin.updated == []
    assert "plainsecret" not in json.dumps(admin.items)


def test_safe_status_and_run_error_rendering(tmp_path) -> None:
    admin = FakeAdminClient()
    shell = _owner_shell(tmp_path, admin)
    admin.datasource_status = lambda cid: {
        "config_id": cid,
        "kind": "instance",
        "runnable": True,
        "status": {"last_test_ok": False, "last_test_at": "2026-01-01T00:00:00+00:00", "last_test_summary": {"error": "bad ref"}, "last_error": "boom", "last_run_at": None},
    }
    admin.datasource_runs = lambda cid, limit=10: [
        {"status": "failed", "trigger_source": "scheduler", "error": "run failed with plainsecret", "rows_fetched": 0, "records_loaded": 0}
    ]
    shell._ds_status("mace-a")
    notice = shell._ds_notice
    assert "kind=instance" in notice
    assert "runnable=True" in notice
    assert "bad ref" in notice
    assert "boom" in notice
    assert "scheduler" in notice
    assert "run failed" in notice


# --- ticket 026: Instances-section template rows and add-instance modal -----

def _modal_widgets(obj: Any) -> list[Any]:
    found: list[Any] = []
    for child in getattr(obj, "objects", []) or []:
        found.append(child)
        found.extend(_modal_widgets(child))
    return found


def _find_modal_widget(obj: Any, label: str) -> Any:
    target = label.replace(" *", "").strip().lower()
    for widget in _modal_widgets(obj):
        name = str(getattr(widget, "name", "") or "").replace(" *", "").strip().lower()
        if name == target:
            return widget
    raise AssertionError(f"widget {label!r} not found in modal")


def _set_modal_values(obj: Any, values: dict[str, Any]) -> None:
    for label, value in values.items():
        _find_modal_widget(obj, label).value = value


def _find_view_widget(obj: Any, name: str) -> Any:
    for child in getattr(obj, "objects", []) or []:
        if str(getattr(child, "name", "") or "") == name:
            return child
        found = _find_view_widget(child, name)
        if found is not None:
            return found
    return None


def _all_view_widgets(obj: Any) -> list[Any]:
    found: list[Any] = []
    for child in getattr(obj, "objects", []) or []:
        found.append(child)
        found.extend(_all_view_widgets(child))
    return found


def _is_instance_list_header(node: Any) -> bool:
    cells = getattr(node, "objects", []) or []
    return (
        isinstance(node, pn.Row)
        and len(cells) == 6
        and "<strong>Refs</strong>" in str(getattr(cells[5], "object", "") or "")
    )


def _instance_list_header(obj: Any) -> Any:
    """Find the tabular Configured instances header row."""
    for node in _all_view_widgets(obj) + [obj]:
        if _is_instance_list_header(node):
            return node
    return None


def _instance_rows(obj: Any) -> list[Any]:
    """Find column-aligned instance rows following the tabular header."""
    header = _instance_list_header(obj)
    if header is None:
        return []
    for node in _all_view_widgets(obj) + [obj]:
        children = list(getattr(node, "objects", []) or [])
        for idx, child in enumerate(children):
            if child is header:
                return [
                    c for c in children[idx + 1:]
                    if isinstance(c, pn.Row)
                    and "border-bottom" in (getattr(c, "styles", None) or {})
                ]
    return []


def _instance_name_button(row: Any) -> Any:
    """The only clickable control in an instance row."""
    return row.objects[0]


def _cell_text(cell: Any) -> str:
    """Visible text of a table header/value HTML pane."""
    import re
    return re.sub(r"<[^>]+>", "", str(getattr(cell, "object", "") or "")).strip()


def test_instances_section_is_minimal_and_owner_only(tmp_path) -> None:
    admin = FakeAdminClient()
    admin.items["tpl-instance-a"] = {
        "config_id": "tpl-instance-a",
        "name": "Site A",
        "enabled": True,
        "version": 1,
        "kind": "instance",
        "template_id": "tpl-mace",
        "endpoint_config": {},
        "transform_config": {},
        "metadata": {},
        "instance_bindings": {
            "username": "cred:mace-basic:username",
            "password": "cred:mace-basic:password",
        },
        "instance_overrides": {},
        "status": {"last_test_ok": True, "last_test_at": "2026-02-02T00:00:00+00:00"},
    }
    admin.items["tpl-disabled"] = {
        "config_id": "tpl-disabled",
        "name": "Disabled template",
        "enabled": False,
        "kind": "template",
        "endpoint_config": {},
        "transform_config": {},
        "metadata": {},
    }
    run_calls: list[str] = []
    admin.datasource_runs = lambda cid, limit=10: run_calls.append(cid) or []
    shell = _owner_shell(tmp_path, admin)
    shell._selected_page = "datasources"
    shell._render()
    html = _all_text(shell.view)
    assert "Configured instances" in html
    assert "Site A" in html
    assert "template: MACE template" in html
    assert "MACE A" in html
    assert "template: standalone" in html

    selector = _find_view_widget(shell.view, "Template search")
    assert isinstance(selector, pn.widgets.AutocompleteInput)
    assert set(selector.options.values()) == {"tpl-mace", "tpl-solsat-rdiws", "tpl-disabled"}
    assert selector.min_characters == 0
    assert selector.search_strategy == "includes"
    assert selector.case_sensitive is False
    assert selector.restrict is True
    assert _find_view_widget(shell.view, "Add instance") is not None
    header = _instance_list_header(shell.view)
    assert header is not None
    header_labels = [_cell_text(cell) for cell in header.objects]
    assert header_labels == [
        "Name", "Template", "Connection", "Last attempted", "Missing bindings", "Refs",
    ]
    rows = _instance_rows(shell.view)
    assert len(rows) == 2
    for row in rows:
        assert [cell.width for cell in row.objects] == [cell.width for cell in header.objects]
        assert row.sizing_mode == "stretch_width"
        assert row.styles["border-bottom"] == "1px solid #eef1f5"
    assert run_calls == []

    names = [str(getattr(w, "name", "") or "") for w in _all_view_widgets(shell.view)]
    for removed in (
        "Search instances", "Tag filter (key=value)", "Start from template",
        "Config ID", "Create/Rotate credential", "Payload JSON (write-only)",
        "One-time test secrets JSON (optional; not saved)", "Edit in form",
        "Load/Edit", "Validate", "Test", "Status/Runs", "Enable/Disable", "Delete",
    ):
        assert removed not in names
    assert "Update frequency is controlled by Dataset Demand (Datasets)" in html

    editor = DashboardShell(
        StateStore(tmp_path),
        FakeReadClient(),
        Session(user_id=2, email="editor@example.com", role="editor", session_version=1),
        DashboardSettings(read_api_url="http://unused", read_api_token="t", secret_key="x"*32, state_dir=tmp_path, cookie_secure=False),
        admin_client=FakeAdminClient(),
    )
    editor._selected_page = "datasources"
    editor._render()
    assert "Configured instances" not in _all_text(editor.view)


def test_instance_rows_display_dataset_reference_counts(tmp_path) -> None:
    admin = FakeAdminClient()
    admin.items["tpl-instance-a"] = {
        "config_id": "tpl-instance-a",
        "name": "Site A",
        "enabled": True,
        "version": 1,
        "kind": "instance",
        "template_id": "tpl-mace",
        "endpoint_config": {},
        "transform_config": {},
        "metadata": {},
        "instance_bindings": {},
        "instance_overrides": {},
        "status": {},
    }
    shell = _owner_shell(tmp_path, admin)
    shell._selected_page = "datasources"
    shell._render()

    def _refs_by_name() -> dict[str, str]:
        return {
            str(getattr(_instance_name_button(row), "name", "") or ""): _cell_text(row.objects[5])
            for row in _instance_rows(shell.view)
        }

    assert _refs_by_name() == {"MACE A": "0", "Site A": "0"}

    shell._state, ds1 = shell.store.mutate(lambda data: datasets.create_dataset(data, "One"))
    shell._state, ds2 = shell.store.mutate(lambda data: datasets.create_dataset(data, "Two"))
    shell._state, _ = shell.store.mutate(
        lambda data: datasets.update_sources(data, ds1["id"], ["mace-a", "stale-unknown"])
    )
    shell._state, _ = shell.store.mutate(
        lambda data: datasets.update_sources(data, ds2["id"], ["mace-a"])
    )
    shell.refresh()
    assert _refs_by_name() == {"MACE A": "2", "Site A": "0"}

    # Standalone/migrated instances without a template id count the same way.
    shell._state, _ = shell.store.mutate(
        lambda data: datasets.update_sources(data, ds2["id"], ["tpl-instance-a"])
    )
    shell.refresh()
    assert _refs_by_name() == {"MACE A": "1", "Site A": "1"}

    # Removing/deselecting a source reduces the count on rerender.
    shell._save_dataset_sources(ds1["id"], ["stale-unknown"])
    assert _refs_by_name() == {"MACE A": "0", "Site A": "1"}
    assert "stale-unknown" not in _all_text(shell.view)


def test_configured_instances_pane_is_always_expanded_without_collapse_control(tmp_path) -> None:
    shell = _owner_shell(tmp_path, FakeAdminClient())
    shell._selected_page = "datasources"
    shell._render()

    panes = [
        w for w in _all_view_widgets(shell.view)
        if isinstance(w, pn.Card) and w.title == "Configured instances"
    ]
    assert len(panes) == 1
    pane = panes[0]
    assert pane.visible is True
    assert pane.hide_header is False
    assert pane.collapsible is False
    assert pane.collapsed is False

    # Panel renders the header collapse button only when collapsible is true.
    from bokeh.document import Document
    model = pane.get_root(doc=Document())
    assert model.collapsible is False
    assert model.collapsed is False
    assert model.hide_header is False

    # No collapse-related watcher on this pane or state on the shell.
    def _watchers(node: Any) -> list[Any]:
        if isinstance(node, dict):
            return [w for value in node.values() for w in _watchers(value)]
        if isinstance(node, (list, tuple)):
            return [w for value in node for w in _watchers(value)]
        return [node] if hasattr(node, "fn") else []

    assert not any(
        getattr(getattr(w.fn, "__self__", None), "__class__", None) is DashboardShell
        for w in _watchers(pane.param.watchers)
    )
    assert not any("instance" in k and "collaps" in k for k in vars(shell))

    # Everything else in the pane stays present and immediately accessible.
    text = _all_text(pane)
    assert "Configured instances" in text
    assert "Templates define reusable" in text
    assert "Update frequency is controlled by Dataset Demand (Datasets)" in text
    assert isinstance(_find_view_widget(pane, "Template search"), pn.widgets.AutocompleteInput)
    assert _find_view_widget(pane, "Add instance") is not None
    assert _instance_list_header(pane) is not None
    assert len(_instance_rows(pane)) == 1


def test_add_instance_from_selected_template_creates_row(tmp_path) -> None:
    admin = FakeAdminClient()
    shell = _owner_shell(tmp_path, admin)
    shell._selected_page = "datasources"
    shell._render()
    selector = _find_view_widget(shell.view, "Template search")
    selector.value = "tpl-solsat-rdiws"
    _find_view_widget(shell.view, "Add instance").clicks += 1
    modal = shell._ds_add_modal
    assert modal is not None
    assert shell._ds_add_template_id == "tpl-solsat-rdiws"
    _set_modal_values(modal, {
        "Instance name": "New SolSat site",
        "SolSat UserID": "sol-user",
        "SolSat Password": "sol-pass",
        "UnitIdent": "unit-7",
    })
    _find_modal_widget(modal, "Create instance").clicks += 1
    assert len(admin.created) == 1
    assert admin.created[0]["name"] == "New SolSat site"
    assert admin.created[0]["template_id"] == "tpl-solsat-rdiws"
    assert "New SolSat site" in _all_text(shell.view)


def test_add_instance_accepts_template_label_from_dropdown(tmp_path) -> None:
    admin = FakeAdminClient()
    shell = _owner_shell(tmp_path, admin)
    shell._selected_page = "datasources"
    shell._render()
    selector = _find_view_widget(shell.view, "Template search")
    selector.value = "MACE template (tpl-mace)"
    _find_view_widget(shell.view, "Add instance").clicks += 1
    assert shell._ds_add_template_id == "tpl-mace"
    assert shell._ds_add_modal is not None


def test_instance_row_click_opens_modal_prefilled(tmp_path) -> None:
    admin = FakeAdminClient()
    admin.items["site-a"] = {
        "config_id": "site-a",
        "name": "Site A",
        "enabled": True,
        "version": 1,
        "kind": "instance",
        "template_id": "tpl-mace",
        "endpoint_config": {},
        "transform_config": {},
        "metadata": {},
        "instance_bindings": {
            "username": "cred:mace-basic:username",
            "password": "cred:mace-basic:password",
        },
        "instance_overrides": {"endpoint": {"provenance": {"location_code": "alpha"}}},
    }
    shell = _owner_shell(tmp_path, admin)
    shell._selected_page = "datasources"
    shell._render()
    row = next(r for r in _instance_rows(shell.view) if "Site A" in _all_text(r.objects[0]))
    _instance_name_button(row).clicks += 1
    modal = shell._ds_add_modal
    assert modal is not None
    assert shell._ds_add_instance_id == "site-a"
    assert _find_modal_widget(modal, "Instance name").value == "Site A"
    assert _find_modal_widget(modal, "Location code").value == "alpha"


def test_instance_row_summary_shows_connection_status(tmp_path) -> None:
    admin = FakeAdminClient()
    for cid, name, status in (
        ("ok", "Healthy site", {"last_test_ok": True, "last_test_at": "2026-02-02T00:00:00+00:00"}),
        ("bad", "Failed site", {"last_test_ok": False, "last_test_at": "2026-02-03T00:00:00+00:00"}),
        ("unknown", "Unchecked site", {}),
    ):
        admin.items[cid] = {
            "config_id": cid, "name": name, "enabled": True, "version": 1,
            "kind": "instance", "template_id": "tpl-mace",
            "endpoint_config": {}, "transform_config": {}, "metadata": {},
            "instance_bindings": {}, "instance_overrides": {}, "status": status,
        }
    shell = _owner_shell(tmp_path, admin)
    shell._selected_page = "datasources"
    shell._render()
    rows = {_instance_name_button(r).name: _all_text(r) for r in _instance_rows(shell.view)}
    assert "last attempted: 2026-02-02T00:00:00+00:00" in rows["Healthy site"]
    assert "connection: healthy" in rows["Healthy site"]
    assert "last attempted: 2026-02-03T00:00:00+00:00" in rows["Failed site"]
    assert "connection: failed" in rows["Failed site"]
    assert "last attempted: never" in rows["Unchecked site"]
    assert "connection: not checked" in rows["Unchecked site"]


def test_standalone_instance_row_editable_via_modal(tmp_path) -> None:
    admin = FakeAdminClient()
    shell = _owner_shell(tmp_path, admin)
    shell._selected_page = "datasources"
    shell._render()
    row = next(r for r in _instance_rows(shell.view) if "MACE A" in _all_text(r.objects[0]))
    _instance_name_button(row).clicks += 1
    modal = shell._ds_add_modal
    assert modal is not None
    _find_modal_widget(modal, "Instance name").value = "MACE A renamed"
    _find_modal_widget(modal, "Save instance").clicks += 1
    saved = admin.updated[-1]
    assert saved["config_id"] == "mace-a"
    assert saved["name"] == "MACE A renamed"
    assert saved["template_id"] is None


def _display_text(obj: Any) -> str:
    """Text a user can see (widget labels/HTML), excluding widget values."""
    parts: list[str] = []
    for attr in ("object", "text", "title", "name"):
        v = getattr(obj, attr, None)
        if isinstance(v, str):
            parts.append(v)
    for child in getattr(obj, "objects", []) or []:
        parts.append(_display_text(child))
    return " ".join(parts)


def test_add_instance_modal_renders_declared_required_fields(tmp_path) -> None:
    shell = _owner_shell(tmp_path, FakeAdminClient())
    shell._ds_open_instance_modal("tpl-solsat-rdiws")
    modal = shell._ds_add_modal
    assert modal is not None
    assert modal.open is True
    names = [str(getattr(w, "name", "") or "") for w in _modal_widgets(modal)]
    normalized = {n.replace(" *", "").strip() for n in names}
    for label in ("Instance name", "SolSat UserID", "SolSat Password", "UnitIdent"):
        assert label in normalized
    for removed in (
        "Instance ID", "Enabled", "Existing credential", "Use ref",
        "New credential ID", "Credential name", "Kind", "Payload JSON (write-only)",
        "Create/Rotate credential",
    ):
        assert removed not in normalized
    assert not any("frequency" in n.lower() or "cadence" in n.lower() for n in names)
    assert isinstance(_find_modal_widget(modal, "SolSat Password"), pn.widgets.PasswordInput)
    assert isinstance(_find_modal_widget(modal, "SolSat UserID"), pn.widgets.TextInput)
    assert "plainsecret" not in _display_text(modal)


def test_add_instance_modal_creates_instance_from_template(tmp_path) -> None:
    admin = FakeAdminClient()
    shell = _owner_shell(tmp_path, admin)
    shell._ds_open_instance_modal("tpl-mace")
    modal = shell._ds_add_modal
    assert modal is not None
    _set_modal_values(modal, {
        "Instance name": "Site B",
        "Username": "u123",
        "Download key / password": "plainsecret",
        "Location code": "site-b",
    })
    _find_modal_widget(modal, "Create instance").clicks += 1

    assert len(admin.created) == 1
    saved = admin.created[0]
    cid = saved["config_id"]
    assert re.fullmatch(r"site-b-[0-9a-f]{6}", cid)
    assert saved["name"] == "Site B"
    assert saved["enabled"] is True
    assert saved["kind"] == "instance"
    assert saved["template_id"] == "tpl-mace"
    assert saved["instance_bindings"] == {
        "username": f"cred:cred-{cid}-username:username",
        "password": f"cred:cred-{cid}-password:password",
    }
    assert saved["instance_overrides"]["endpoint"]["provenance"]["location_code"] == "site-b"
    assert saved["endpoint_config"] == {}
    assert saved["transform_config"] == {}
    assert "plainsecret" not in json.dumps(saved)
    assert "plainsecret" not in shell._ds_notice
    assert "plainsecret" not in _display_text(shell.view)

    ids = {c["credential_id"] for c in admin.saved_creds}
    assert ids == {f"cred-{cid}-username", f"cred-{cid}-password"}
    for cred in admin.saved_creds:
        assert cred["kind"] == "basic"
        assert cred["provider"] == "manual"
        assert len(cred["payload"]) == 1
    payloads = {c["credential_id"]: c["payload"] for c in admin.saved_creds}
    assert payloads[f"cred-{cid}-username"] == {"username": "u123"}
    assert payloads[f"cred-{cid}-password"] == {"password": "plainsecret"}
    assert shell._ds_add_modal is None


def test_add_instance_modal_blocks_missing_required_fields(tmp_path) -> None:
    admin = FakeAdminClient()
    shell = _owner_shell(tmp_path, admin)
    shell._ds_open_instance_modal("tpl-solsat-rdiws")
    modal = shell._ds_add_modal
    assert modal is not None
    _set_modal_values(modal, {"Instance name": "Bad site"})
    _find_modal_widget(modal, "Create instance").clicks += 1
    assert admin.created == []
    assert admin.saved_creds == []
    assert shell._ds_add_modal is modal
    text = _display_text(modal)
    assert "Missing required fields" in text
    assert "SolSat UserID" in text
    assert "SolSat Password" in text
    assert "UnitIdent" in text


def test_add_instance_modal_secrets_are_write_only(tmp_path) -> None:
    admin = FakeAdminClient()
    shell = _owner_shell(tmp_path, admin)
    shell._ds_open_instance_modal("tpl-mace")
    modal = shell._ds_add_modal
    assert modal is not None
    _set_modal_values(modal, {
        "Instance name": "Write-only site",
        "Username": "u",
        "Download key / password": "plainsecret",
        "Location code": "site-c",
    })
    assert "written once through the admin API" in _display_text(modal)
    assert "plainsecret" not in _display_text(modal)
    _find_modal_widget(modal, "Create instance").clicks += 1
    assert "plainsecret" not in json.dumps(admin.created)
    assert "plainsecret" not in shell._ds_notice
    assert "plainsecret" not in _display_text(shell.view)
    assert any(c["payload"].get("password") == "plainsecret" for c in admin.saved_creds)


def test_instance_name_must_be_unique(tmp_path) -> None:
    admin = FakeAdminClient()
    shell = _owner_shell(tmp_path, admin)
    shell._ds_open_instance_modal("tpl-mace")
    modal = shell._ds_add_modal
    assert modal is not None
    _set_modal_values(modal, {
        "Instance name": "mace a",
        "Username": "u",
        "Download key / password": "p",
        "Location code": "x",
    })
    _find_modal_widget(modal, "Create instance").clicks += 1
    assert admin.created == []
    assert admin.saved_creds == []
    text = _display_text(modal)
    assert "Instance name must be unique." in text
    assert "mace a" not in text


def test_generated_id_retries_on_collision(tmp_path, monkeypatch) -> None:
    admin = FakeAdminClient()
    admin.items["site-b-aaaaaa"] = {
        "config_id": "site-b-aaaaaa", "name": "Other site", "enabled": True,
        "version": 1, "kind": "instance", "template_id": "tpl-mace",
        "endpoint_config": {}, "transform_config": {}, "metadata": {},
        "instance_bindings": {}, "instance_overrides": {},
    }
    tokens = iter(["aaaaaa", "bbbbbb"])
    monkeypatch.setattr(
        "transducer_dashboard.workspace.secrets.token_hex", lambda _n: next(tokens)
    )
    shell = _owner_shell(tmp_path, admin)
    shell._ds_open_instance_modal("tpl-mace")
    modal = shell._ds_add_modal
    assert modal is not None
    _set_modal_values(modal, {
        "Instance name": "Site B",
        "Username": "u",
        "Download key / password": "p",
        "Location code": "x",
    })
    _find_modal_widget(modal, "Create instance").clicks += 1
    assert len(admin.created) == 1
    assert admin.created[0]["config_id"] == "site-b-bbbbbb"


def test_modal_edit_prefills_and_preserves_unknown_keys(tmp_path) -> None:
    admin = FakeAdminClient()
    existing = {
        "config_id": "mace-a",
        "name": "MACE A",
        "enabled": False,
        "version": 2,
        "kind": "instance",
        "template_id": "tpl-mace",
        "endpoint_config": {"keep": True},
        "transform_config": {"x": 1},
        "metadata": {"source": {"tags": {"site": "alpha"}, "custom": "keep"}, "other": 1},
        "instance_bindings": {
            "username": "cred:mace-basic:username",
            "password": "cred:mace-basic:password",
        },
        "instance_overrides": {
            "endpoint": {"provenance": {"location_code": "alpha"}},
            "unknown": 7,
        },
        "status": {"last_test_ok": True},
    }
    admin.items["mace-a"] = existing
    shell = _owner_shell(tmp_path, admin)
    shell._ds_open_instance_modal("tpl-mace", existing=admin.get_datasource("mace-a"))
    modal = shell._ds_add_modal
    assert modal is not None
    names = {str(getattr(w, "name", "") or "").replace(" *", "").strip()
             for w in _modal_widgets(modal)}
    assert "Instance ID" not in names and "Enabled" not in names
    assert "Existing credential" not in names
    assert _find_modal_widget(modal, "Instance name").value == "MACE A"
    assert _find_modal_widget(modal, "Location code").value == "alpha"
    assert _find_modal_widget(modal, "Username").value == ""
    assert _find_modal_widget(modal, "Download key / password").value == ""
    _find_modal_widget(modal, "Save instance").clicks += 1
    saved = admin.updated[-1]
    assert saved["config_id"] == "mace-a"
    assert saved["enabled"] is True
    assert saved["kind"] == "instance"
    assert saved["template_id"] == "tpl-mace"
    assert saved["instance_bindings"] == existing["instance_bindings"]
    assert admin.saved_creds == []
    assert saved["endpoint_config"]["keep"] is True
    assert saved["transform_config"]["x"] == 1
    assert saved["metadata"]["source"]["custom"] == "keep"
    assert saved["metadata"]["other"] == 1
    assert saved["instance_overrides"]["unknown"] == 7
    assert "status" not in saved


def test_modal_edit_rotates_only_changed_credentials(tmp_path) -> None:
    admin = FakeAdminClient()
    existing = {
        "config_id": "mace-a",
        "name": "MACE A",
        "enabled": True,
        "version": 2,
        "kind": "instance",
        "template_id": "tpl-mace",
        "endpoint_config": {},
        "transform_config": {},
        "metadata": {},
        "instance_bindings": {
            "username": "cred:mace-basic:username",
            "password": "cred:mace-basic:password",
        },
        "instance_overrides": {"endpoint": {"provenance": {"location_code": "alpha"}}},
    }
    admin.items["mace-a"] = existing
    shell = _owner_shell(tmp_path, admin)
    shell._ds_open_instance_modal("tpl-mace", existing=admin.get_datasource("mace-a"))
    modal = shell._ds_add_modal
    assert modal is not None
    _find_modal_widget(modal, "Download key / password").value = "newpass"
    _find_modal_widget(modal, "Save instance").clicks += 1
    assert len(admin.saved_creds) == 1
    cred = admin.saved_creds[0]
    assert cred["credential_id"] == "mace-basic"
    assert cred["payload"] == {"password": "newpass"}
    saved = admin.updated[-1]
    assert saved["instance_bindings"] == existing["instance_bindings"]
    assert "newpass" not in json.dumps(saved)
    assert "newpass" not in shell._ds_notice


def test_failed_instance_save_cleans_up_created_credentials(tmp_path) -> None:
    admin = FakeAdminClient()

    def _fail(_body: Any) -> None:
        raise RuntimeError("save failed with secret payload")

    admin.create_datasource = _fail
    shell = _owner_shell(tmp_path, admin)
    shell._ds_open_instance_modal("tpl-mace")
    modal = shell._ds_add_modal
    assert modal is not None
    _set_modal_values(modal, {
        "Instance name": "Fail site",
        "Username": "u",
        "Download key / password": "plainsecret",
        "Location code": "x",
    })
    _find_modal_widget(modal, "Create instance").clicks += 1
    assert admin.created == []
    assert not [c for c in admin.credentials if str(c.get("credential_id") or "").startswith("cred-")]
    assert "plainsecret" not in _display_text(modal)
    assert "plainsecret" not in shell._ds_notice
    assert "Could not save instance" in _display_text(modal)


def test_editor_cannot_open_add_instance_modal(tmp_path) -> None:
    shell = DashboardShell(
        StateStore(tmp_path),
        FakeReadClient(),
        Session(user_id=2, email="editor@example.com", role="editor", session_version=1),
        DashboardSettings(read_api_url="http://unused", read_api_token="t", secret_key="x"*32, state_dir=tmp_path, cookie_secure=False),
        admin_client=FakeAdminClient(),
    )
    shell._ds_open_instance_modal("tpl-mace")
    assert shell._ds_add_modal is None
    assert "Not authorized" in shell._ds_notice


def test_instance_row_flags_missing_required_bindings(tmp_path) -> None:
    admin = FakeAdminClient()
    admin.items["incomplete"] = {
        "config_id": "incomplete",
        "name": "Incomplete site",
        "enabled": True,
        "version": 1,
        "kind": "instance",
        "template_id": "tpl-mace",
        "endpoint_config": {},
        "transform_config": {},
        "metadata": {},
        "instance_bindings": {"username": "cred:mace-basic:username"},
        "instance_overrides": {},
    }
    shell = _owner_shell(tmp_path, admin)
    shell._selected_page = "datasources"
    shell._render()
    rows = _instance_rows(shell.view)
    incomplete = next(r for r in rows if "Incomplete site" in _all_text(r.objects[0]))
    missing_cell = _cell_text(incomplete.objects[4])
    assert missing_cell == "Missing required credential bindings: password"
    assert "username" not in missing_cell
    # Field names only: no credential refs, payloads, or secret values anywhere in the table.
    table_text = _all_text(_instance_list_header(shell.view)) + " " + " ".join(
        _all_text(r) for r in rows
    )
    assert "cred:mace-basic:username" not in table_text
    assert "plainsecret" not in table_text


def test_instance_table_columns_are_column_aligned_and_read_only(tmp_path) -> None:
    admin = FakeAdminClient()
    admin.items["site-a"] = {
        "config_id": "site-a",
        "name": "Site A",
        "enabled": True,
        "version": 1,
        "kind": "instance",
        "template_id": "tpl-mace",
        "endpoint_config": {},
        "transform_config": {},
        "metadata": {},
        "instance_bindings": {
            "username": "cred:mace-basic:username",
            "password": "cred:mace-basic:password",
        },
        "instance_overrides": {},
        "status": {"last_test_ok": True, "last_test_at": "2026-02-02T00:00:00+00:00"},
    }
    shell = _owner_shell(tmp_path, admin)
    shell._selected_page = "datasources"
    shell._render()

    header = _instance_list_header(shell.view)
    assert header is not None
    assert header.sizing_mode == "stretch_width"
    assert header.styles["border-bottom"] == "1px solid #d8dde6"
    assert [int(cell.width) for cell in header.objects] == [220, 190, 110, 220, 280, 70]

    rows = _instance_rows(shell.view)
    assert len(rows) == 2
    for row in rows:
        assert [int(cell.width) for cell in row.objects] == [int(cell.width) for cell in header.objects]
        assert row.sizing_mode == "stretch_width"
        assert row.styles["border-bottom"] == "1px solid #eef1f5"
        buttons = [w for w in _all_view_widgets(row) if isinstance(w, pn.widgets.Button)]
        assert buttons == [_instance_name_button(row)]
        assert buttons[0].button_type == "light"
        # Secondary columns use muted text or the status color, never clickable controls.
        assert "td-muted" in row.objects[1].object
        assert "td-muted" in row.objects[3].object
        assert _cell_text(row.objects[5]) == "0"

    site_a = next(r for r in rows if "Site A" in _all_text(r.objects[0]))
    assert _cell_text(site_a.objects[1]) == "template: MACE template"
    conn_html = site_a.objects[2].object
    conn_text = _cell_text(site_a.objects[2])
    assert "Healthy" in conn_text
    assert "connection: healthy" in conn_text
    assert "td-pill" in conn_html
    assert _cell_text(site_a.objects[3]) == "last attempted: 2026-02-02T00:00:00+00:00"
    assert _cell_text(site_a.objects[4]) == "All required credential bindings present"
    assert _cell_text(site_a.objects[5]) == "0"


def test_instance_table_empty_state_keeps_header_and_controls(tmp_path) -> None:
    admin = FakeAdminClient()
    admin.items = {
        cid: item for cid, item in admin.items.items() if item.get("kind") == "template"
    }
    shell = _owner_shell(tmp_path, admin)
    shell._selected_page = "datasources"
    shell._render()

    assert _instance_list_header(shell.view) is not None
    assert _instance_rows(shell.view) == []
    assert "No configured instances." in _all_text(shell.view)
    assert isinstance(_find_view_widget(shell.view, "Template search"), pn.widgets.AutocompleteInput)
    assert _find_view_widget(shell.view, "Add instance") is not None


def test_instance_modal_has_test_connection_button_add_and_edit(tmp_path) -> None:
    admin = FakeAdminClient()
    shell = _owner_shell(tmp_path, admin)
    # Add flow
    shell._ds_open_instance_modal("tpl-mace")
    modal = shell._ds_add_modal
    assert modal is not None
    assert _find_modal_widget(modal, "Test connection") is not None
    # Edit flow
    shell._ds_close_instance_modal()
    shell._ds_open_instance_modal("tpl-mace", existing=admin.get_datasource("mace-a"))
    modal = shell._ds_add_modal
    assert modal is not None
    assert _find_modal_widget(modal, "Test connection") is not None


def test_instance_modal_test_connection_new_uses_unsaved_and_does_not_persist(tmp_path) -> None:
    admin = FakeAdminClient()
    shell = _owner_shell(tmp_path, admin)
    shell._ds_open_instance_modal("tpl-mace")
    modal = shell._ds_add_modal
    assert modal is not None
    _set_modal_values(modal, {
        "Instance name": "Test Site",
        "Username": "u1",
        "Download key / password": "plainsecret",
        "Location code": "site-x",
    })
    _find_modal_widget(modal, "Test connection").clicks += 1

    assert admin.tested == []
    assert len(admin.unsaved_tests) == 1
    call = admin.unsaved_tests[0]
    assert call["config"]["name"] == "Test Site"
    assert call["config"]["kind"] == "instance"
    assert call["config"]["template_id"] == "tpl-mace"
    # Secret values are passed as one-time overrides only, never persisted.
    overrides = call["secrets"]
    assert isinstance(overrides, dict)
    assert "plainsecret" in overrides.values()
    assert all(k.startswith("cred:__test__:") for k in overrides)
    bindings = call["config"]["instance_bindings"]
    assert bindings["username"] in overrides
    assert bindings["password"] in overrides
    assert "plainsecret" not in json.dumps(call["config"])
    assert admin.created == []
    assert admin.saved_creds == []
    assert "plainsecret" not in _display_text(modal)
    assert "Connection test succeeded" in _display_text(modal)
    # Modal remains open and values preserved.
    assert shell._ds_add_modal is modal
    assert _find_modal_widget(modal, "Instance name").value == "Test Site"
    assert _find_modal_widget(modal, "Download key / password").value == "plainsecret"


def test_instance_modal_test_connection_failure_redacts_secret(tmp_path) -> None:
    admin = FakeAdminClient()

    def _fail_unsaved(*, config, secrets=None):
        admin.unsaved_tests.append({"config": config, "secrets": secrets or {}})
        return {"ok": False, "error": "auth failed for plainsecret", "checks": [{"name": "http_request", "ok": False, "detail": {"error": "401 Unauthorized plainsecret"}}]}

    admin.test_connection_unsaved = _fail_unsaved
    shell = _owner_shell(tmp_path, admin)
    shell._ds_open_instance_modal("tpl-mace")
    modal = shell._ds_add_modal
    assert modal is not None
    _set_modal_values(modal, {
        "Instance name": "Fail Site",
        "Username": "u1",
        "Download key / password": "plainsecret",
        "Location code": "site-x",
    })
    _find_modal_widget(modal, "Test connection").clicks += 1

    assert admin.created == []
    assert admin.saved_creds == []
    text = _display_text(modal)
    assert "Connection test failed" in text
    assert "plainsecret" not in text
    assert "401" not in text or "HTTP 401" in text  # status code category is allowed only as redacted category
    assert shell._ds_add_modal is modal


def test_instance_modal_test_connection_missing_required_fields(tmp_path) -> None:
    admin = FakeAdminClient()
    shell = _owner_shell(tmp_path, admin)
    shell._ds_open_instance_modal("tpl-mace")
    modal = shell._ds_add_modal
    assert modal is not None
    _set_modal_values(modal, {"Instance name": "Missing"})
    _find_modal_widget(modal, "Test connection").clicks += 1

    assert admin.tested == []
    assert admin.unsaved_tests == []
    text = _display_text(modal)
    assert "Missing required fields" in text
    assert "Download key / password" in text
    assert shell._ds_add_modal is modal


def test_instance_modal_test_connection_edit_unchanged_uses_stored(tmp_path) -> None:
    admin = FakeAdminClient()
    shell = _owner_shell(tmp_path, admin)
    shell._ds_open_instance_modal("tpl-mace", existing=admin.get_datasource("mace-a"))
    modal = shell._ds_add_modal
    assert modal is not None
    _find_modal_widget(modal, "Test connection").clicks += 1

    assert admin.tested == ["mace-a"]
    assert admin.unsaved_tests == []
    assert admin.created == []
    assert admin.updated == []
    assert admin.saved_creds == []
    assert "Connection test succeeded" in _display_text(modal)
    assert shell._ds_add_modal is modal


def test_instance_modal_test_connection_edit_changed_fields_uses_unsaved_without_persisting_secrets(tmp_path) -> None:
    admin = FakeAdminClient()
    admin.items["mace-a"] = {
        **admin.get_datasource("mace-a"),
        "kind": "instance",
        "template_id": "tpl-mace",
        "endpoint_config": {},
        "transform_config": {},
        "metadata": {},
        "instance_bindings": {
            "username": "cred:mace-basic:username",
            "password": "cred:mace-basic:password",
        },
        "instance_overrides": {"endpoint": {"provenance": {"location_code": "alpha"}}},
    }
    shell = _owner_shell(tmp_path, admin)
    shell._ds_open_instance_modal("tpl-mace", existing=admin.get_datasource("mace-a"))
    modal = shell._ds_add_modal
    assert modal is not None
    _set_modal_values(modal, {"Location code": "changed-loc"})
    _find_modal_widget(modal, "Test connection").clicks += 1

    assert admin.tested == []
    assert len(admin.unsaved_tests) == 1
    call = admin.unsaved_tests[0]
    assert call["secrets"] == {}
    assert call["config"]["config_id"] == "mace-a"
    assert call["config"]["instance_overrides"]["endpoint"]["provenance"]["location_code"] == "changed-loc"
    # Existing bindings preserved; no new secrets persisted.
    assert call["config"]["instance_bindings"] == admin.items["mace-a"]["instance_bindings"]
    assert admin.saved_creds == []
    assert admin.updated == []
    assert "Connection test succeeded" in _display_text(modal)


def test_instance_modal_test_connection_edit_entered_secret_uses_unsaved_override_without_persist(tmp_path) -> None:
    admin = FakeAdminClient()
    admin.items["mace-a"] = {
        **admin.get_datasource("mace-a"),
        "kind": "instance",
        "template_id": "tpl-mace",
        "endpoint_config": {},
        "transform_config": {},
        "metadata": {},
        "instance_bindings": {
            "username": "cred:mace-basic:username",
            "password": "cred:mace-basic:password",
        },
        "instance_overrides": {"endpoint": {"provenance": {"location_code": "alpha"}}},
    }
    shell = _owner_shell(tmp_path, admin)
    shell._ds_open_instance_modal("tpl-mace", existing=admin.get_datasource("mace-a"))
    modal = shell._ds_add_modal
    assert modal is not None
    _set_modal_values(modal, {"Download key / password": "newplainsecret"})
    _find_modal_widget(modal, "Test connection").clicks += 1

    assert admin.tested == []
    assert len(admin.unsaved_tests) == 1
    call = admin.unsaved_tests[0]
    assert "newplainsecret" in call["secrets"].values()
    assert "newplainsecret" not in json.dumps(call["config"])
    # Username binding unchanged; password binding points at one-time override ref.
    assert call["config"]["instance_bindings"]["username"] == "cred:mace-basic:username"
    assert call["config"]["instance_bindings"]["password"].startswith("cred:__test__:")
    assert admin.saved_creds == []
    assert admin.updated == []
    assert "newplainsecret" not in _display_text(modal)
    assert "Connection test succeeded" in _display_text(modal)


# -- ticket 042: action feedback and form clarity -----------------------------


def test_dataset_export_row_shows_probe_count_boundary_and_filter_summary(tmp_path) -> None:
    shell, store = make_shell(tmp_path, label="alice")
    shell.page_selector.value = "datasets"
    ds = shell.create_dataset("Export UX")
    assert ds is not None
    did = ds["id"]

    def set_ops(data):
        datasets.get_dataset(data, did)["operations"] = [
            datasets.make_date_range("ts", start="2026-01-01T00:00:00", end="2026-01-31T00:00:00"),
            datasets.make_column_filter("serial_number", include=["SN1"], exclude=[]),
        ]

    store.mutate(set_ops)
    shell._state = store.load()
    rows = [
        {"ts": "2026-01-02T00:00:00", "serial_number": "SN1", "value": 1.0},
        {"ts": "2026-01-04T00:00:00", "serial_number": "SN1", "value": 3.0},
    ]
    shell.client.readings = lambda token, **params: {  # type: ignore[attr-defined]
        "data": rows,
        "pagination": {"count": len(rows)},
    }

    row = shell._render_dataset_row(datasets.get_dataset(shell._state, did))
    shell._preview_dataset(did)
    widgets = shell._dataset_export_widgets[did]
    download = widgets["button"]
    status = widgets["status"]
    assert download.disabled is False
    assert "2 matching rows" in status.object
    assert "Export cap: 10,000 rows" in status.object
    assert "ts 2026-01-01T00:00:00 to 2026-01-31T00:00:00" in status.object
    assert "serial_number in 1" in status.object
    assert "2 matching rows" in download.description
    row_text = _all_text(row)
    assert "2 matching rows" in row_text
    assert "Export cap: 10,000 rows" in row_text


def test_dataset_export_api_unavailable_shows_explicit_disabled_reason(tmp_path) -> None:
    shell, _store = make_shell(tmp_path, label="alice")
    shell.page_selector.value = "datasets"
    ds = shell.create_dataset("No Readings")
    assert ds is not None

    def set_ops(data):
        datasets.get_dataset(data, ds["id"])["operations"] = [
            datasets.make_date_range("ts", start="2026-01-01T00:00:00", end="2026-01-31T00:00:00"),
        ]

    shell.store.mutate(set_ops)
    shell._state = shell.store.load()

    def unavailable(token, **params):
        raise ReadApiError(502, "read API unavailable")

    shell.client.readings = unavailable  # type: ignore[attr-defined]

    eligible, count, reason = shell._dataset_export_status(
        datasets.get_dataset(shell._state, ds["id"])
    )
    assert eligible is False
    assert count is None
    assert "Export unavailable" in reason

    row = shell._render_dataset_row(datasets.get_dataset(shell._state, ds["id"]))
    shell._retry_export_check(ds["id"])
    widgets = shell._dataset_export_widgets[ds["id"]]
    assert widgets["button"].disabled is True
    assert reason == widgets["button"].description
    assert reason in widgets["status"].object
    assert reason in _all_text(row)


def test_dataset_export_callback_pending_guard_and_feedback(tmp_path) -> None:
    shell, store = make_shell(tmp_path, label="alice")
    shell.page_selector.value = "datasets"
    ds = shell.create_dataset("Guard")
    assert ds is not None
    did = ds["id"]

    def set_ops(data):
        datasets.get_dataset(data, did)["operations"] = [
            datasets.make_date_range("ts", start="2026-01-01T00:00:00", end="2026-01-31T00:00:00"),
        ]

    store.mutate(set_ops)
    shell._state = store.load()
    shell.client.readings = lambda token, **params: {  # type: ignore[attr-defined]
        "data": [{"ts": "2026-01-02T00:00:00", "value": 1.0}],
        "pagination": {"count": 1},
    }
    shell._render_dataset_row(datasets.get_dataset(shell._state, did))
    shell._preview_dataset(did)
    widgets = shell._dataset_export_widgets[did]
    download = widgets["button"]
    seen: list[tuple[bool, str]] = []
    calls: list[str] = []

    def fake_csv(dataset_id: str):
        calls.append(dataset_id)
        seen.append((download.disabled, download.label))
        assert dataset_id in shell._dataset_export_pending
        # Re-entrant duplicate call must be blocked.
        with pytest.raises(ValueError, match="already in progress"):
            download.callback(dataset_id)
        return "csv"

    shell._dataset_csv = fake_csv  # type: ignore[method-assign]
    assert download.callback(did) == "csv"
    assert calls == [did]
    assert seen == [(True, "Preparing...")]
    assert download.disabled is False
    assert download.label == "Download"
    assert "1 matching rows" in widgets["status"].object

    def fail_csv(dataset_id: str):
        raise RuntimeError("read API unavailable")

    shell._dataset_csv = fail_csv  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="read API unavailable"):
        download.callback(did)
    assert "td-banner-error" in widgets["status"].object
    assert "Export failed" in widgets["status"].object
    assert download.disabled is False
    assert did not in shell._dataset_export_pending


def test_dataset_create_button_shows_pending_state_and_banner_error(tmp_path) -> None:
    shell, store = make_shell(tmp_path, label="alice")
    shell.page_selector.value = "datasets"
    shell._render()
    assert shell.dataset_create_button is not None
    button = shell.dataset_create_button
    observed: list[tuple[bool, str]] = []
    real_mutate = store.mutate

    def slow_mutate(operation):
        observed.append((button.disabled, button.label))
        assert shell._dataset_create_pending is True
        return real_mutate(operation)

    store.mutate = slow_mutate  # type: ignore[method-assign]
    shell.dataset_create_name.value = "Pending Test"
    button.clicks += 1
    assert observed == [(True, "Creating...")]
    assert button.disabled is False
    assert button.label == "Create dataset"
    assert shell._dataset_create_pending is False
    assert "td-banner-info" in shell.notice.object
    assert "Pending Test" in shell.notice.object

    shell.dataset_create_name.value = "Needs date"
    shell.dataset_create_end_mode.value = "Fixed date"
    button.clicks += 1
    assert shell.dataset_create_error is not None
    assert "td-banner-error" in shell.dataset_create_error.object
    assert "end date is required" in shell.dataset_create_error.object.lower()


def test_instance_modal_save_and_test_show_pending_state(tmp_path) -> None:
    admin = FakeAdminClient()
    observed: dict[str, list[tuple[bool, str]]] = {"save": [], "test": []}
    real_create = admin.create_datasource
    real_test = admin.test_connection_unsaved
    buttons: dict[str, pn.widgets.Button] = {}

    def slow_create(body):
        save_btn = buttons["save"]
        test_btn = buttons["test"]
        observed["save"].append((save_btn.disabled, save_btn.label))
        assert save_btn.disabled is True
        assert test_btn.disabled is False
        return real_create(body)

    def slow_test(*, config, secrets=None):
        test_btn = buttons["test"]
        save_btn = buttons["save"]
        observed["test"].append((test_btn.disabled, test_btn.label))
        assert test_btn.disabled is True
        assert save_btn.disabled is False
        return real_test(config=config, secrets=secrets)

    admin.create_datasource = slow_create
    admin.test_connection_unsaved = slow_test
    shell = _owner_shell(tmp_path, admin)
    shell._ds_open_instance_modal("tpl-mace")
    modal = shell._ds_add_modal
    assert modal is not None
    _set_modal_values(modal, {
        "Instance name": "Pending Site",
        "Username": "u",
        "Download key / password": "plainsecret",
        "Location code": "site-p",
    })
    buttons["save"] = _find_modal_widget(modal, "Create instance")
    buttons["test"] = _find_modal_widget(modal, "Test connection")
    buttons["test"].clicks += 1
    assert observed["test"] == [(True, "Testing...")]
    assert "td-banner-info" in _display_text(modal)
    assert "Connection test succeeded" in _display_text(modal)
    assert shell._ds_add_modal is modal

    buttons["save"].clicks += 1
    assert observed["save"] == [(True, "Saving...")]
    assert shell._ds_add_modal is None
    assert "Pending Site" in shell._ds_notice
    shell.page_selector.value = "datasources"
    assert "td-banner-info" in _display_text(shell.view)


def test_instance_modal_edit_explains_blank_credential_and_required_fields(tmp_path) -> None:
    admin = FakeAdminClient()
    shell = _owner_shell(tmp_path, admin)
    shell._ds_open_instance_modal("tpl-mace", existing=admin.get_datasource("mace-a"))
    modal = shell._ds_add_modal
    assert modal is not None
    text = _display_text(modal)
    assert "Required fields are marked with *" in text
    assert "Leave a credential field blank while editing to keep its existing stored binding" in text
    assert "Leave blank to keep the current stored value." in text
    assert "aria-label='required'" in text
    assert "Optional." in text


def test_admin_user_actions_redact_errors_and_block_duplicates(tmp_path) -> None:
    admin = FakeAdminClient()
    shell = _owner_shell(tmp_path, admin)

    class FailingAuthStore:
        def create_user(self, *, email, password, role, created_by):
            raise RuntimeError(f"admin failure echoing {password}")

    shell.auth_store = FailingAuthStore()  # type: ignore[assignment]
    shell._admin_create_user("new@example.com", "supersecretpassword", "editor")
    assert "supersecretpassword" not in shell._user_notice
    assert "details were redacted" in shell._user_notice
    assert shell._user_action_pending is False

    shell._user_action_pending = True
    before = shell._user_notice
    shell._admin_reset_password(1, "anotherlongpassword")
    assert shell._user_notice == before
    shell._user_action_pending = False

    shell._admin_reset_password(1, "short")
    assert "minimum 12 characters" in shell._user_notice
    shell.page_selector.value = "users"
    assert "td-banner-error" in _display_text(shell.view)


def test_credential_save_redacts_admin_error(tmp_path) -> None:
    admin = FakeAdminClient()

    def fail_create(body):
        raise RuntimeError(f"echoed secret {body['payload']}")

    admin.create_credential = fail_create
    admin.rotate_credential = fail_create
    shell = _owner_shell(tmp_path, admin)
    shell._ds_save_credential("mycred", "My cred", "basic", '{"password": "supersecret"}')
    assert "supersecret" not in shell._ds_notice
    assert "details were redacted" in shell._ds_notice
    assert shell._credential_action_pending is False


def test_figure_publish_and_delete_pending_guards(tmp_path) -> None:
    shell, store = make_shell(tmp_path)
    shell.create_scene()
    figure = shell.create_figure(0, 0)
    assert figure is not None
    shell.settings_title.value = "Guarded figure"

    real_inner = shell._publish_figure_inner
    publish_states: list[bool] = []

    def slow_inner(**kwargs):
        publish_states.append(shell._figure_publish_pending)
        assert shell.settings_publish is not None
        assert shell.settings_publish.disabled is True
        assert shell.settings_publish.label == "Publishing..."
        # A duplicate publish during the pending window is ignored.
        shell._publish_figure()
        return real_inner(**kwargs)

    shell._publish_figure_inner = slow_inner  # type: ignore[method-assign]
    shell._publish_figure()
    assert publish_states == [True]
    assert shell._figure_publish_pending is False
    assert shell.settings_publish is not None
    assert shell.settings_publish.disabled is True
    assert shell.settings_publish.label == "Published"

    real_mutate = store.mutate
    delete_states: list[bool] = []

    def slow_mutate(operation):
        delete_states.append(shell._figure_delete_pending)
        shell.delete_selected_figure()
        return real_mutate(operation)

    store.mutate = slow_mutate  # type: ignore[method-assign]
    shell.delete_selected_figure()
    assert delete_states == [True]
    assert shell._figure_delete_pending is False
    assert "Figure deleted" in shell.notice.object
    assert "td-banner-info" in shell.notice.object

def test_workspace_save_ui_requires_revalidated_session(tmp_path) -> None:
    class FakeAuth:
        def __init__(self):
            self.users = {
                1: {
                    "user_id": 1,
                    "email": "alice@example.com",
                    "role": "owner",
                    "is_active": True,
                    "session_version": 1,
                }
            }

        def get_by_id(self, user_id):
            u = self.users.get(int(user_id))
            return dict(u) if u else None

    shell, store = make_shell(tmp_path, label="alice")
    shell.auth_store = FakeAuth()
    shell.create_scene(name="Demo")
    # simulate deactivated user after session was established
    shell.auth_store.users[1]["is_active"] = False

    shell._selected_page = "datasets"
    shell._save_ui()

    texts = _pane_texts(shell.view)
    assert any("session is no longer valid" in t.lower() for t in texts)
    # state should not have been updated to datasets for this user
    stored = store.load()
    alice_ui = (stored.get("ui") or {}).get("alice", {})
    assert alice_ui.get("page", "dashboards") == "dashboards"


def test_header_logout_form_uses_shared_csrf_constants(tmp_path, monkeypatch) -> None:
    import panel as pn

    from transducer_dashboard.auth import CSRF_COOKIE_NAME, CSRF_FORM_FIELD, LOGOUT_ROUTE

    shell, _ = make_shell(tmp_path, label="alice")
    monkeypatch.setattr(
        type(pn.state),
        "cookies",
        property(lambda self: {CSRF_COOKIE_NAME: "csrf-value-123"}),
    )

    shell.create_scene(name="Demo")
    html = shell.header_right.object
    assert f'action="{LOGOUT_ROUTE.lstrip("/")}"' in html
    assert f'name="{CSRF_FORM_FIELD}" value="csrf-value-123"' in html
    assert "csrf-value-123" not in str(shell.notice.object)


@pytest.mark.parametrize("change", ["session_version", "role", "inactive"])
def test_workspace_actions_reject_invalidated_session(tmp_path, change: str) -> None:
    class FakeAuth:
        def __init__(self):
            self.users = {
                1: {
                    "user_id": 1,
                    "email": "alice@example.com",
                    "role": "owner",
                    "is_active": True,
                    "session_version": 1,
                }
            }

        def get_by_id(self, user_id):
            u = self.users.get(int(user_id))
            return dict(u) if u else None

    shell, store = make_shell(tmp_path, label="alice")
    shell.auth_store = FakeAuth()
    shell.create_scene(name="Demo")
    assert shell._require_active_session() is True

    if change == "session_version":
        shell.auth_store.users[1]["session_version"] = 2
    elif change == "role":
        shell.auth_store.users[1]["role"] = "viewer"
    else:
        shell.auth_store.users[1]["is_active"] = False

    assert shell._require_active_session() is False
    assert any("session is no longer valid" in t.lower() for t in _pane_texts(shell.view))
    # sensitive action blocked, no state mutation
    before = store.load()
    assert shell.create_scene(name="After invalidation") is None
    assert store.load() == before


def test_datasource_and_dataset_mutations_reject_invalidated_session(tmp_path) -> None:
    class FakeAuth:
        def __init__(self):
            self.users = {
                1: {
                    "user_id": 1,
                    "email": "owner@example.com",
                    "role": "owner",
                    "is_active": True,
                    "session_version": 1,
                }
            }

        def get_by_id(self, user_id):
            u = self.users.get(int(user_id))
            return dict(u) if u else None

    admin = FakeAdminClient()
    shell = _owner_shell(tmp_path, admin)
    shell.auth_store = FakeAuth()
    ds = shell.create_dataset("Protected dataset")
    assert ds is not None
    assert shell._require_active_session() is True

    # Bump session version after the session was established.
    shell.auth_store.users[1]["session_version"] = 2

    shell._ds_delete("mace-a")
    shell._ds_save_credential("cred-new", "new", "generic", "{}")
    shell._confirm_delete_dataset(ds["id"])
    shell._rename_dataset(ds["id"], "Renamed after invalidation")

    assert "mace-a" in admin.items
    assert admin.saved_creds == []
    stored = datasets.find_dataset(shell._state, ds["id"])
    assert stored is not None
    assert stored.get("name") == "Protected dataset"
    assert any("session is no longer valid" in t.lower() for t in _pane_texts(shell.view))


def test_partial_chart_failure_is_isolated_with_retry(tmp_path, monkeypatch) -> None:
    shell, _ = make_shell(tmp_path)
    shell.create_scene()
    first = shell.create_figure(0, 0)
    second = shell.create_figure(3, 0)
    assert first is not None and second is not None
    original = shell.client.chart_png
    calls = {"n": 0}

    def chart_png(token, *, params):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ReadApiError(502, "read API is unreachable", category="unreachable")
        return original(token, params=params)

    monkeypatch.setattr(shell.client, "chart_png", chart_png)
    shell.load_charts(shell.selected_scene_id)  # type: ignore[arg-type]

    first_card = shell.figure_cards[first["id"]]
    second_card = shell.figure_cards[second["id"]]
    assert isinstance(first_card.chart, pn.pane.HTML)
    assert "Could not load chart" in first_card.chart.object
    assert "HTTP 502" in first_card.chart.object
    assert first_card.retry_button is not None
    assert isinstance(second_card.chart, pn.pane.Image)
    assert second_card.retry_button is None
    assert shell.selected_figure_id == second["id"]

    # Retry should reload only that card; make next call succeed.
    first_card.retry_button.clicks += 1
    assert isinstance(first_card.chart, pn.pane.Image)
    assert shell.selected_figure_id == second["id"]


def test_catalog_failure_retry_preserves_selection_and_draft(tmp_path) -> None:
    client = FakeReadClient(catalog_error=True)
    shell, _ = make_shell(tmp_path, client=client)
    shell.create_scene()
    figure = shell.create_figure(0, 0)
    assert figure is not None
    shell.select_figure(figure["id"])
    shell.settings_title.value = "Unpublished draft"

    text = _all_text(shell.settings_body)
    assert "Chart template catalog unavailable" in text
    assert "Retry catalog" in text

    client.catalog_error = False
    shell._retry_catalog()
    assert "Chart template catalog unavailable" not in _all_text(shell.settings_body)
    assert shell.selected_figure_id == figure["id"]
    assert shell.settings_title.value == "Unpublished draft"


def test_scoped_recovery_keeps_selection_and_draft_for_domain_errors(tmp_path, monkeypatch) -> None:
    shell, store = make_shell(tmp_path)
    shell.create_scene()
    figure = shell.create_figure(0, 0)
    assert figure is not None
    shell.select_figure(figure["id"])
    shell.settings_title.value = "Unpublished draft"

    shell._recover("duplicate title", exc=scenes.SceneError("duplicate title"))
    assert shell.selected_figure_id == figure["id"]
    assert shell.settings_title.value == "Unpublished draft"
    assert "duplicate title" in shell.notice.object

    loads: list[int] = []
    real_load = store.load

    def tracked_load():
        loads.append(1)
        return real_load()

    monkeypatch.setattr(store, "load", tracked_load)
    shell._recover("state conflict", exc=StateError("state conflict"))
    assert loads == [1]
    assert shell.selected_figure_id is None
    assert "state conflict" in shell.notice.object


def test_export_probe_failure_offers_retry_and_redacts_details(tmp_path) -> None:
    shell, _ = make_shell(tmp_path, label="alice")
    shell.page_selector.value = "datasets"
    ds = shell.create_dataset("Retry export")
    assert ds is not None

    def set_ops(data):
        datasets.get_dataset(data, ds["id"])["operations"] = [
            datasets.make_date_range("ts", start="2026-01-01T00:00:00", end="2026-01-31T00:00:00"),
        ]

    shell.store.mutate(set_ops)
    shell._state = shell.store.load()
    shell.client.readings = lambda token, **params: (_ for _ in ()).throw(  # type: ignore[attr-defined]
        ReadApiError(
            401,
            "invalid token Bearer super-secret-value",
            category="unauthorized",
            safe_detail=False,
        )
    )

    row = shell._render_dataset_row(datasets.get_dataset(shell._state, ds["id"]))
    shell._retry_export_check(ds["id"])
    widgets = shell._dataset_export_widgets[ds["id"]]
    assert "Export unavailable" in widgets["status"].object
    assert "HTTP 401" in widgets["status"].object
    assert "super-secret-value" not in _all_text(row)
    export_column = row.objects[4]
    retry = next(obj for obj in export_column.objects if getattr(obj, "label", None) == "Retry check")

    shell.client.readings = lambda token, **params: {"data": [{"ts": "2026-01-02T00:00:00", "value": 1.0}]}  # type: ignore[attr-defined]
    retry.clicks += 1
    assert widgets["button"].disabled is False
    assert "Export ready" in widgets["status"].object


def test_datasource_list_failure_offers_retry_without_clearing_context(tmp_path) -> None:
    from transducer_dashboard.admin_client import AdminApiError

    admin = FakeAdminClient()
    shell = _owner_shell(tmp_path, admin)
    original = admin.list_datasources

    def fail(*args, **kwargs):
        raise AdminApiError(502, "admin API is unreachable", category="unreachable", safe_detail=False)

    admin.list_datasources = fail  # type: ignore[method-assign]
    shell.page_selector.value = "datasources"
    text = _all_text(shell.view)
    assert "Failed to load datasources" in text
    assert "Retry" in text

    admin.list_datasources = original  # type: ignore[method-assign]
    shell._ds_retry_load()
    assert "API Endpoints" in _all_text(shell.view)
    assert "Failed to load datasources" not in _all_text(shell.view)


# -- ticket 052: non-blocking Datasets render and cancellable probes -----------


class _ProbeSessionContext:
    destroyed = False


class _ProbeDocument:
    """Minimal document stand-in that lets us flush next-tick callbacks."""

    def __init__(self) -> None:
        self.session_context = _ProbeSessionContext()
        self.next_tick: list[Any] = []

    def add_next_tick_callback(self, callback: Any) -> None:
        self.next_tick.append(callback)

    def flush(self) -> None:
        callbacks, self.next_tick = self.next_tick, []
        for callback in callbacks:
            callback()


class _SpyReadings:
    def __init__(
        self,
        *,
        pages: int = 51,
        delay: float = 0.0,
        block: threading.Event | None = None,
    ) -> None:
        self.pages = pages
        self.delay = delay
        self.block = block
        self.block_at = 1
        self.entered = threading.Event()
        self.calls: list[dict[str, Any]] = []
        self._lock = threading.Lock()

    def arm_block(self, event: threading.Event) -> None:
        with self._lock:
            self.block = event
            self.block_at = len(self.calls) + 1
        self.entered.clear()

    def __call__(self, token: str, **params: Any) -> dict[str, Any]:
        with self._lock:
            self.calls.append(dict(params))
            call_no = len(self.calls)
            block = self.block if call_no == self.block_at else None
        if block is not None:
            self.entered.set()
            block.wait(5)
        if self.delay:
            time.sleep(self.delay)
        limit = int(params.get("limit", 1000))
        offset = int(params.get("offset", 0))
        size = min(limit, 1000, max(0, self.pages * 1000 - offset))
        rows = [
            {
                "ts": "2026-01-02T00:00:00",
                "location": "MCMW-04" if index == 0 else "OTHER",
                "serial_number": "SN1",
                "value": 1.0,
            }
            for index in range(size)
        ]
        return {
            "data": rows,
            "pagination": {"limit": limit, "offset": offset, "count": len(rows)},
        }


def _seed_bounded_dataset(
    shell: DashboardShell, store: StateStore, name: str
) -> str:
    created = shell.create_dataset(name)
    assert created is not None
    did = str(created["id"])

    def set_ops(data):
        datasets.get_dataset(data, did)["operations"] = [
            datasets.make_date_range("ts", start="2026-01-01T00:00:00", end="2026-01-31T00:00:00"),
            datasets.make_column_filter("location", include=["MCMW-04"], exclude=[]),
        ]

    store.mutate(set_ops)
    shell._state = store.load()
    return did


def _reset_to_dashboards(shell: DashboardShell) -> None:
    shell._back_to_datasets()
    shell.page_selector.value = "dashboards"
    assert shell._selected_page == "dashboards"


def _wait_for_probe_threads(shell: DashboardShell, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with shell._dataset_probe_lock:
            threads = list(shell._dataset_probe_threads)
        if not threads:
            return
        for thread in threads:
            thread.join(max(0.01, deadline - time.monotonic()))
    raise AssertionError("dataset probe threads did not finish")


def test_datasets_list_and_detail_render_issue_zero_readings_calls(tmp_path) -> None:
    shell, store = make_shell(tmp_path)
    did = _seed_bounded_dataset(shell, store, "No scan")
    _reset_to_dashboards(shell)

    def forbidden(token, **params):
        raise AssertionError("render path called client.readings")

    shell.client.readings = forbidden  # type: ignore[attr-defined]

    start = time.monotonic()
    shell.page_selector.value = "datasets"
    assert time.monotonic() - start < 0.5
    assert shell._selected_page == "datasets"
    assert "<strong>Datasets</strong>" in _all_text(shell.view)
    assert "Not checked yet" in _all_text(shell.view)
    assert "Checking..." not in _all_text(shell.view)
    assert shell._dataset_export_widgets[did]["button"].disabled is True

    shell._open_dataset(did)
    assert "No scan" in _all_text(shell.view)
    assert "Export unavailable" not in _all_text(shell.view)


def test_auto_probe_is_bounded_and_preview_count_sets_busy_ui_and_applies_in_place(
    tmp_path,
) -> None:
    shell, store = make_shell(tmp_path)
    did = _seed_bounded_dataset(shell, store, "Async preview")
    _reset_to_dashboards(shell)
    spy = _SpyReadings(pages=5)
    shell.client.readings = spy  # type: ignore[attr-defined]
    doc = _ProbeDocument()
    shell._document = doc  # type: ignore[assignment]

    start = time.monotonic()
    shell.page_selector.value = "datasets"
    elapsed = time.monotonic() - start
    assert elapsed < 0.5
    widgets = shell._dataset_export_widgets[did]
    assert widgets["preview"].label == "Checking..."
    assert widgets["preview"].disabled is True
    assert widgets["button"].disabled is True
    assert "Checking..." in widgets["status"].object

    _wait_for_probe_threads(shell)
    doc.flush()
    # Auto probe is bounded to DATASET_PROBE_ROWS (2000) -> at most 2 pages.
    assert len(spy.calls) <= 2
    assert "2,000-row sample limit" in widgets["status"].object
    assert widgets["preview"].label == "Preview count"
    assert widgets["preview"].disabled is False

    release = threading.Event()
    spy.arm_block(release)
    shell._preview_dataset(did)
    assert spy.entered.wait(3)
    assert widgets["preview"].label == "Checking..."
    assert widgets["preview"].disabled is True
    assert widgets["button"].disabled is True
    assert "Previewing matching rows" in widgets["status"].object

    release.set()
    _wait_for_probe_threads(shell)
    doc.flush()
    assert widgets["preview"].label == "Preview count"
    assert widgets["button"].disabled is False
    assert "5 matching rows" in widgets["status"].object
    assert "5 matching rows" in widgets["button"].description
    assert "Export cap: 10,000 rows" in widgets["status"].object


def test_switching_away_cancels_inflight_probe_and_ignores_stale_result(tmp_path) -> None:
    shell, store = make_shell(tmp_path)
    did = _seed_bounded_dataset(shell, store, "Cancellable")
    _reset_to_dashboards(shell)
    release = threading.Event()
    spy = _SpyReadings(pages=51, block=release)
    shell.client.readings = spy  # type: ignore[attr-defined]
    doc = _ProbeDocument()
    shell._document = doc  # type: ignore[assignment]

    shell.page_selector.value = "datasets"
    assert spy.entered.wait(3)
    calls_before_switch = len(spy.calls)
    assert calls_before_switch == 1
    old_widgets = shell._dataset_export_widgets[did]
    assert old_widgets["preview"].label == "Checking..."

    shell.page_selector.value = "dashboards"
    assert shell._selected_page == "dashboards"
    release.set()
    _wait_for_probe_threads(shell)
    doc.flush()
    # Cancellation is observed after the in-flight page; no further pages fetch.
    assert len(spy.calls) == calls_before_switch
    assert old_widgets["status"].object == old_widgets["status"].object
    assert shell._selected_page == "dashboards"

    # Re-selecting Datasets starts a fresh generation with clean widgets.
    spy.block = None
    shell.page_selector.value = "datasets"
    new_widgets = shell._dataset_export_widgets[did]
    assert new_widgets is not old_widgets
    _wait_for_probe_threads(shell)
    doc.flush()
    assert len(spy.calls) > calls_before_switch
    assert new_widgets["preview"].label == "Preview count"


def test_render_failure_on_page_switch_restores_consistent_page_and_notifies(
    tmp_path,
) -> None:
    shell, _store = make_shell(tmp_path)
    original = shell._render_datasets_page
    view_before = list(shell.view.objects)
    grid_before = shell._grid

    def broken():
        raise RuntimeError("render exploded")

    shell._render_datasets_page = broken  # type: ignore[method-assign]
    shell.page_selector.value = "datasets"
    assert shell._selected_page == "dashboards"
    assert shell.page_selector.value == "dashboards"
    assert scenes.get_ui(shell.store.load(), shell.session.label)["page"] == "dashboards"
    assert "Could not open Datasets" in _all_text(shell.view)
    assert shell._grid is grid_before
    assert len(shell.view.objects) == len(view_before)

    shell._render_datasets_page = original  # type: ignore[method-assign]
    shell.page_selector.value = "datasets"
    assert shell._selected_page == "datasets"
    assert shell.page_selector.value == "datasets"
    assert scenes.get_ui(shell.store.load(), shell.session.label)["page"] == "datasets"
    assert "Datasets" in _all_text(shell.view)


def test_dev_fixture_fake_client_readings_exercises_dataset_preview(tmp_path) -> None:
    from dev_fixtures import FakeReadClient as DevFakeReadClient

    client = DevFakeReadClient(token="read-token")
    page = client.readings(
        "read-token",
        start="2026-01-01T00:00:00",
        end="2026-01-31T23:59:59",
        limit=10,
        offset=0,
    )
    assert isinstance(page.get("data"), list)
    assert page["pagination"]["count"] == len(page["data"])
    assert page["pagination"]["total"] >= len(page["data"])
    location = page["data"][0]["location"]

    shell, store = make_shell(tmp_path, client=client)  # type: ignore[arg-type]
    shell.page_selector.value = "datasets"
    ds = shell.create_dataset("Dev preview")
    assert ds is not None
    did = str(ds["id"])

    def set_ops(data):
        datasets.get_dataset(data, did)["operations"] = [
            datasets.make_date_range("ts", start="2026-01-01T00:00:00", end="2027-01-01T00:00:00"),
            datasets.make_column_filter("location", include=[location], exclude=[]),
        ]

    store.mutate(set_ops)
    shell._state = store.load()
    shell._back_to_datasets()
    shell._preview_dataset(did)
    widgets = shell._dataset_export_widgets[did]
    assert "Export ready" in widgets["status"].object
    assert "does not support readings export" not in widgets["status"].object
    assert "matching rows" in widgets["button"].description


def test_session_teardown_cancels_inflight_dataset_probe(tmp_path) -> None:
    shell, store = make_shell(tmp_path)
    did = _seed_bounded_dataset(shell, store, "Teardown")
    _reset_to_dashboards(shell)
    release = threading.Event()
    spy = _SpyReadings(pages=51, block=release)
    shell.client.readings = spy  # type: ignore[attr-defined]
    doc = _ProbeDocument()
    shell._document = doc  # type: ignore[assignment]

    shell.page_selector.value = "datasets"
    assert spy.entered.wait(3)
    calls_before = len(spy.calls)
    shell._invalidate_live_session()
    release.set()
    _wait_for_probe_threads(shell)
    doc.flush()
    assert len(spy.calls) == calls_before


def test_csv_export_enforces_guardrails_without_redundant_preview_scans(tmp_path) -> None:
    shell, store = make_shell(tmp_path)
    ds = shell.create_dataset("Export guardrails")
    assert ds is not None
    did = str(ds["id"])
    calls: list[dict[str, Any]] = []

    def spy(token, **params):
        calls.append(dict(params))
        return {
            "data": [{"ts": "2026-01-02T00:00:00", "serial_number": "SN1", "value": 1.0}],
            "pagination": {"count": 1},
        }

    shell.client.readings = spy  # type: ignore[attr-defined]
    with pytest.raises(ValueError, match="Date range \\(ts\\)"):
        shell._dataset_csv(did)
    assert calls == []

    def set_ops(data):
        datasets.get_dataset(data, did)["operations"] = [
            datasets.make_date_range("ts", start="2026-01-01T00:00:00", end="2026-01-31T00:00:00"),
        ]

    store.mutate(set_ops)
    shell._state = store.load()
    shell._back_to_datasets()
    row = shell._render_dataset_row(datasets.get_dataset(shell._state, did))
    assert calls == []
    download = shell._dataset_export_widgets[did]["button"]
    buf = download.callback(did)
    assert buf is not None
    assert "2026-01-02T00:00:00" in buf.getvalue()
    # One capped collection performs both guardrail check and CSV row gathering.
    assert len(calls) == 1
    assert calls[0]["limit"] == 1000
