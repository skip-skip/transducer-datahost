"""Owner-only API Endpoints page: templates, instances, and credentials."""

from __future__ import annotations

import html
import json
import re
import secrets
from copy import deepcopy
from typing import Any

import panel as pn

from . import datasets
from . import ui_tokens as ui
from .api_errors import safe_error_text
from .workspace_common import (
    MODAL_CSS,
    RESPONSIVE_CSS,
    _json_dumps,
    _tags_from_text,
    _tags_to_text,
    bind_modal_escape,
    retry_button,
    row_open_button,
)


class WorkspaceDatasourcesMixin:
    """Workspace mixin: datasources helpers and callbacks."""

    def _render_datasources_page(self) -> pn.Column:
        if not self._is_owner() or self.admin_client is None:
            msg = "Datasource admin API is not configured." if self._is_owner() else "Not authorized."
            return pn.Column(pn.pane.HTML(ui.banner(msg, kind="error" if self._is_owner() else "info")))
        notice = getattr(self, "_ds_notice", "")
        try:
            items = self.admin_client.list_datasources()
        except Exception as exc:
            return pn.Column(
                pn.pane.HTML(ui.banner(
                    f"Failed to load datasources: {safe_error_text(exc, service='admin API')}",
                    kind="error",
                )),
                retry_button("Retry", self._ds_retry_load),
                margin=0,
            )
        templates = [ds for ds in items if str(ds.get("kind") or "instance") == "template"]
        instances = [ds for ds in items if str(ds.get("kind") or "instance") == "instance"]

        notice_html = ""
        if notice:
            kind = "error" if any(token in str(notice).lower() for token in ("fail", "error", "could not")) else "info"
            notice_html = ui.banner(str(notice), kind=kind)
        header = pn.pane.HTML(
            ui.page_header(
                "API Endpoints",
                "Owner-only. Manage endpoint templates and instances with safe status. No secret values are shown.",
            )
            + notice_html
        )
        tpl_btn = pn.widgets.Button(
            name="Templates",
            description="Show templates",
            button_type=ui.BUTTON_PRIMARY if self._ds_view == "templates" else ui.BUTTON_SECONDARY,
            width=120,
        )
        inst_btn = pn.widgets.Button(
            name="Instances",
            description="Show configured instances",
            button_type=ui.BUTTON_PRIMARY if self._ds_view != "templates" else ui.BUTTON_SECONDARY,
            width=120,
        )

        def _show_templates(_event):
            self._ds_view = "templates"
            self._ds_close_instance_modal()
            self._render()

        def _show_instances(_event):
            self._ds_view = "instances"
            self._ds_close_instance_modal()
            self._render()

        tpl_btn.on_click(_show_templates)
        inst_btn.on_click(_show_instances)
        if self._ds_view == "templates":
            body = self._render_template_views(templates, notice)
        else:
            body = self._render_instance_views(instances, templates)
        return pn.Column(
            header,
            pn.Row(inst_btn, tpl_btn, sizing_mode="stretch_width"),
            body,
            sizing_mode="stretch_width",
            styles={"padding": "1rem", "max-width": "1200px"},
        )


    def _render_instance_views(
        self, items: list[dict[str, Any]], templates: list[dict[str, Any]]
    ) -> pn.Column:
        """Minimal Instances view: a template picker, Add, and one row per instance."""
        # Searchable dropdown: every available template is offered, including
        # disabled ones (a disabled template only blocks instance resolution).
        tpl_options: dict[str, str] = {}
        for tpl in templates:
            tid = str(tpl.get("config_id") or "")
            if tid:
                tpl_options[f"{tpl.get('name') or tid} ({tid})"] = tid
        template_select = pn.widgets.AutocompleteInput(
            name="Template search",
            options=tpl_options or {"(no templates available)": ""},
            value=next(iter(tpl_options.values()), ""),
            placeholder="Search templates...",
            min_characters=0,
            search_strategy="includes",
            case_sensitive=False,
            restrict=True,
            width=340,
        )
        add_btn = pn.widgets.Button(name="Add instance", description="Add a configured instance", button_type=ui.BUTTON_PRIMARY, width=130)

        def _add_instance(_event: Any) -> None:
            raw = str(template_select.value or "").strip()
            # Accept either the underlying id or the displayed label.
            tid = tpl_options.get(raw, raw)
            if not tid:
                self._ds_notice = "Select a template first."
                self._render()
                return
            self._ds_open_instance_modal(tid)

        add_btn.on_click(_add_instance)

        ref_counts = datasets.count_instance_references(
            self._state, [str(ds.get("config_id") or "") for ds in items]
        )
        rows: list[Any] = []
        for ds in items:
            cid = str(ds.get("config_id") or "")
            rows.append(self._render_instance_row(ds, templates, ref_counts.get(cid, 0)))
        if not items:
            rows.append(
                pn.pane.HTML(
                    ui.empty_state("No configured instances."),
                    sizing_mode="stretch_width",
                    margin=0,
                )
            )

        return pn.Card(
            pn.pane.HTML(
                ui.muted_text(
                    "Templates define reusable endpoint contracts; instances supply credential/site bindings and are the "
                    "runnable units. Update frequency is controlled by Dataset Demand (Datasets), not here."
                )
            ),
            pn.Row(
                template_select,
                add_btn,
                sizing_mode="stretch_width",
                styles={"align-items": "end", "gap": ui.SPACE_MD},
            ),
            self._render_instance_list_header(),
            *rows,
            title="Configured instances",
            collapsible=False,
            collapsed=False,
            css_classes=["td-table-scroll"],
            styles={"overflow-x": "auto", "max-width": "100%"},
            sizing_mode="stretch_width",
        )


    def _render_instance_list_header(self) -> pn.Row:
        """Header for the tabular Configured instances list (mirrors Datasets rows)."""
        return pn.Row(
            pn.pane.HTML("<strong>Name</strong>", width=220, margin=0),
            pn.pane.HTML("<strong>Template</strong>", width=190, margin=0),
            pn.pane.HTML("<strong>Connection</strong>", width=110, margin=0),
            pn.pane.HTML("<strong>Last attempted</strong>", width=220, margin=0),
            pn.pane.HTML("<strong>Missing bindings</strong>", width=280, margin=0),
            pn.pane.HTML("<strong>Refs</strong>", width=70, margin=0),
            css_classes=["td-table-head"],
            stylesheets=[RESPONSIVE_CSS],
            sizing_mode="stretch_width",
            styles=ui.table_header_styles(),
            margin=0,
        )


    def _render_instance_row(
        self, ds: dict[str, Any], templates: list[dict[str, Any]], refs: int = 0
    ) -> pn.Row:
        """One column-aligned instance row; only the name opens the instance modal."""
        cid = str(ds.get("config_id") or "")
        name = str(ds.get("name") or cid)
        status = ds.get("status") if isinstance(ds.get("status"), dict) else {}
        last_attempt = str(status.get("last_test_at") or "never")
        last_ok = status.get("last_test_ok")
        check = ui.connection_status_label(last_ok)
        pill = ui.status_pill(ui.connection_status_kind(last_ok), text=check.title())
        tpl_rec = next(
            (t for t in templates if str(t.get("config_id")) == str(ds.get("template_id"))),
            None,
        )
        tpl_label = str((tpl_rec or {}).get("name") or ds.get("template_id") or "standalone")
        bound = ds.get("instance_bindings") if isinstance(ds.get("instance_bindings"), dict) else {}
        missing = [
            f for f in self._ds_required_credential_fields(tpl_rec)
            if not str(bound.get(f) or "").strip()
        ]

        missing_text = (
            "Missing required credential bindings: " + ", ".join(missing)
            if missing
            else "All required credential bindings present"
        )

        name_button = row_open_button(
            name,
            lambda _event, record=ds: self._ds_open_instance_row(record),
            width=220,
            description=f"Open instance {name}",
        )

        return pn.Row(
            name_button,
            pn.pane.HTML(ui.muted_text(f"template: {tpl_label}"), width=190, margin=0),
            pn.pane.HTML(
                f"<div>{pill}<div class='td-muted' style='margin-top:0.2rem;color:{ui.COLOR_MUTED};font-size:{ui.FONT_SIZE_SM};'>connection: {html.escape(check)}</div></div>",
                width=110,
                margin=0,
            ),
            pn.pane.HTML(ui.muted_text(f"last attempted: {last_attempt}"), width=220, margin=0),
            pn.pane.HTML(ui.muted_text(missing_text), width=280, margin=0),
            pn.pane.HTML(ui.muted_text(str(int(refs))), width=70, margin=0),
            css_classes=["td-table-row"],
            stylesheets=[RESPONSIVE_CSS],
            sizing_mode="stretch_width",
            styles=ui.table_row_styles(),
            margin=0,
        )


    def _ds_retry_load(self) -> None:
        """Retry the datasource/list load without clearing modal or page context."""

        if not self._require_active_session(action="retry datasource load"):
            return
        self._ds_notice = ""
        self._render()

    def _render_template_views(self, templates: list[dict[str, Any]], notice: str) -> pn.Column:
        """Templates are reusable definitions: no runtime status, no secret inputs."""
        search = pn.widgets.TextInput(name="Search templates", placeholder="name / id / api", width=220)
        tag_filter = pn.widgets.TextInput(name="Tag filter (key=value)", width=200)
        add_btn = pn.widgets.Button(
            name="Add template",
            description="Add a template definition",
            button_type=ui.BUTTON_PRIMARY,
            width=130,
        )
        add_btn.on_click(lambda _e: self._ds_open_template_modal(None))

        def _matches(tpl: dict[str, Any]) -> bool:
            endpoint = tpl.get("endpoint_config") if isinstance(tpl.get("endpoint_config"), dict) else {}
            meta = tpl.get("metadata") if isinstance(tpl.get("metadata"), dict) else {}
            source = meta.get("source") if isinstance(meta.get("source"), dict) else {}
            text = " ".join(str(tpl.get(k) or "") for k in ("config_id", "name")) + " " + str(
                source.get("api_name") or endpoint.get("api_name") or ""
            )
            term = (search.value or "").strip().lower()
            if term and term not in text.lower():
                return False
            wanted = _tags_from_text(tag_filter.value or "")
            tags = source.get("tags") if isinstance(source.get("tags"), dict) else {}
            return all(str(tags.get(k, "")) == str(v) for k, v in wanted.items())

        rows: list[Any] = []
        for tpl in templates:
            if not _matches(tpl):
                continue
            rows.append(self._render_template_row(tpl))
        if not rows:
            rows.append(
                pn.pane.HTML(ui.empty_state("No endpoint templates."), sizing_mode="stretch_width", margin=0)
            )

        return pn.Column(
            pn.Card(
                pn.Row(
                    search,
                    tag_filter,
                    add_btn,
                    css_classes=["td-form-row"],
                    stylesheets=[RESPONSIVE_CSS],
                    sizing_mode="stretch_width",
                    styles={"align-items": "end", "gap": ui.SPACE_MD},
                ),
                pn.pane.HTML(
                    ui.muted_text(
                        "Templates define reusable endpoint contracts and credential field names only. "
                        "Click a template name to edit; runtime secrets belong on instances."
                    ),
                    margin=(0, 0, 8, 0),
                ),
                self._render_template_list_header(),
                *rows,
                title="Templates (reusable definitions, no runtime status)",
                collapsible=False,
                collapsed=False,
                css_classes=["td-table-scroll"],
                styles={"overflow-x": "auto", "max-width": "100%"},
                sizing_mode="stretch_width",
            ),
            sizing_mode="stretch_width",
        )

    def _render_template_list_header(self) -> pn.Row:
        return pn.Row(
            pn.pane.HTML("<strong>Name</strong>", width=220, margin=0),
            pn.pane.HTML("<strong>ID / API</strong>", width=220, margin=0),
            pn.pane.HTML("<strong>Protocol</strong>", width=120, margin=0),
            pn.pane.HTML("<strong>Capabilities</strong>", width=110, margin=0),
            pn.pane.HTML("<strong>Credential fields</strong>", width=240, margin=0),
            pn.pane.HTML("<strong>Status</strong>", width=120, margin=0),
            css_classes=["td-table-head"],
            stylesheets=[RESPONSIVE_CSS],
            sizing_mode="stretch_width",
            styles=ui.table_header_styles(),
            margin=0,
        )

    def _render_template_row(self, tpl: dict[str, Any]) -> pn.Row:
        tid = str(tpl.get("config_id") or "")
        endpoint = tpl.get("endpoint_config") if isinstance(tpl.get("endpoint_config"), dict) else {}
        meta = tpl.get("metadata") if isinstance(tpl.get("metadata"), dict) else {}
        source = meta.get("source") if isinstance(meta.get("source"), dict) else {}
        caps = endpoint.get("capabilities") if isinstance(endpoint.get("capabilities"), list) else []
        required = self._ds_required_credential_fields(tpl)
        enabled = bool(tpl.get("enabled", True))
        status_kind = "healthy" if enabled else "disabled"
        status_label = "Enabled" if enabled else "Disabled"
        name = str(tpl.get("name") or tid)

        name_button = row_open_button(
            name,
            lambda _event, record=tpl: self._ds_open_template_modal(record),
            width=220,
            description=f"Edit template {name}",
        )
        api = str(source.get("api_name") or endpoint.get("api_name") or "(unset)")
        proto = str(endpoint.get("protocol") or "(unset)")
        cred = ", ".join(required) or "(none)"
        return pn.Row(
            name_button,
            pn.pane.HTML(ui.muted_text(f"id: {tid} | api: {api}"), width=220, margin=0),
            pn.pane.HTML(ui.muted_text(proto), width=120, margin=0),
            pn.pane.HTML(ui.muted_text(str(len(caps))), width=110, margin=0),
            pn.pane.HTML(ui.muted_text(cred), width=240, margin=0),
            pn.pane.HTML(
                f"<div>{ui.status_pill(status_kind, text=status_label)}"
                f"<div class='td-muted' style='margin-top:0.2rem;color:{ui.COLOR_MUTED};font-size:{ui.FONT_SIZE_SM};'>v={html.escape(str(tpl.get('version') or 1))}</div></div>",
                width=120,
                margin=0,
            ),
            css_classes=["td-table-row"],
            stylesheets=[RESPONSIVE_CSS],
            sizing_mode="stretch_width",
            styles=ui.table_row_styles(),
            margin=0,
        )
    def _ds_parse_json(self, label: str, raw: str, default: Any) -> Any:
        raw = (raw or "").strip()
        if not raw:
            return deepcopy(default)
        try:
            return json.loads(raw)
        except Exception as exc:
            raise ValueError(f"{label} must be valid JSON: {exc}") from exc


    def _ds_required_credential_fields(self, tpl: dict[str, Any] | None) -> list[str]:
        endpoint = (tpl or {}).get("endpoint_config")
        schema = endpoint.get("credential_schema") if isinstance(endpoint, dict) else {}
        if not isinstance(schema, dict):
            return []
        fields = schema.get("required_fields")
        if isinstance(fields, list):
            return [str(f) for f in fields if str(f).strip()]
        declared = schema.get("fields")
        if isinstance(declared, dict):
            return [str(k) for k, v in declared.items() if isinstance(v, dict) and v.get("required", True)]
        return []


    def _ds_instance_form_fields(self, tpl: dict[str, Any] | None) -> list[dict[str, Any]]:
        """Return the template-declared instance form fields (ticket 025 schema).

        Legacy templates without ``metadata.instance_form`` get a safe derived
        form (identity fields + credential bindings) so they remain usable in
        the Instances section.
        """
        meta = (tpl or {}).get("metadata")
        form = meta.get("instance_form") if isinstance(meta, dict) else None
        fields = form.get("fields") if isinstance(form, dict) else None
        if isinstance(fields, list):
            return [f for f in fields if isinstance(f, dict)]
        derived: list[dict[str, Any]] = [
            {"key": "config_id", "label": "Instance ID", "type": "text", "required": True,
             "target": {"kind": "source", "path": "config_id"}},
            {"key": "name", "label": "Instance name", "type": "text", "required": True,
             "target": {"kind": "source", "path": "name"}},
            {"key": "enabled", "label": "Enabled", "type": "boolean", "required": False,
             "target": {"kind": "source", "path": "enabled"}},
            {"key": "tags", "label": "Tags", "type": "tags", "required": False,
             "target": {"kind": "source", "path": "tags"}},
        ]
        for field_name in self._ds_required_credential_fields(tpl):
            derived.append(
                {"key": field_name, "label": field_name, "type": "secret_ref", "required": True,
                 "target": {"kind": "binding", "path": field_name}}
            )
        return derived


    @staticmethod
    def _ds_get_path(obj: Any, dotted: str, default: Any = None) -> Any:
        cur = obj
        for part in str(dotted or "").split("."):
            if not isinstance(cur, dict) or part not in cur:
                return default
            cur = cur[part]
        return cur


    @staticmethod
    def _ds_set_path(obj: dict[str, Any], dotted: str, value: Any) -> None:
        parts = [p for p in str(dotted or "").split(".") if p]
        if not parts:
            return
        cur = obj
        for part in parts[:-1]:
            nxt = cur.get(part)
            if not isinstance(nxt, dict):
                nxt = {}
                cur[part] = nxt
            cur = nxt
        cur[parts[-1]] = value


    def _ds_close_instance_modal(self) -> None:
        if self._ds_add_modal is not None:
            try:
                self._ds_add_modal.open = False
            except Exception:
                pass
        self._ds_add_modal = None
        self._ds_add_widgets = {}
        self._ds_add_template_id = None
        self._ds_add_instance_id = None


    def _ds_open_instance_row(self, record: dict[str, Any]) -> None:
        """Open the modal for a configured instance, standalone rows included."""
        self._ds_open_instance_modal(str(record.get("template_id") or ""), existing=record)


    def _ds_open_instance_modal(
        self, template_id: str, existing: dict[str, Any] | None = None
    ) -> None:
        if not self._require_active_session(action="open instance modal"):
            return
        if not self._is_owner() or self.admin_client is None:
            self._ds_notice = "Not authorized."
            self._render()
            return
        if not template_id and not existing:
            self._ds_notice = "Select a template first."
            self._render()
            return

        tpl: dict[str, Any] | None = None
        if template_id:
            try:
                candidate = self.admin_client.get_datasource(template_id)
            except Exception:
                candidate = None
            if isinstance(candidate, dict) and str(candidate.get("kind") or "instance") == "template":
                tpl = candidate
            elif existing is None:
                self._ds_notice = f"{template_id} is not a template."
                self._render()
                return

        if tpl is None:
            # Legacy/standalone instances stay editable now that the advanced
            # editor is gone: derive a form from the instance's own config.
            record = existing or {}
            endpoint = (
                record.get("endpoint_config")
                if isinstance(record.get("endpoint_config"), dict) else {}
            )
            tpl = {
                "config_id": "",
                "name": str(record.get("name") or "standalone"),
                "endpoint_config": endpoint,
                "metadata": {},
            }

        self._ds_add_template_id = template_id or None
        self._ds_add_instance_id = str((existing or {}).get("config_id") or "") or None
        modal = self._ds_build_instance_modal(tpl, existing or {})
        self._ds_add_modal = modal
        # Mount first so open=True is sent as an open change to the client
        # (fires ModalDialogEvent and the modal's client-side open callbacks).
        self._render()
        modal.open = True


    def _ds_collect_instance_modal_body(
        self, tpl: dict[str, Any], existing: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, str]]:
        """Build an instance body plus pending secret values from modal widgets.

        Secret values are returned separately so they are only ever sent as
        write-only credential payloads; they never enter the stored config.
        """
        if isinstance(existing, dict) and existing.get("config_id"):
            body = deepcopy(existing)
        else:
            body = self._ds_instance_starter(tpl)
        bindings = deepcopy(body.get("instance_bindings")) if isinstance(body.get("instance_bindings"), dict) else {}
        overrides = deepcopy(body.get("instance_overrides")) if isinstance(body.get("instance_overrides"), dict) else {}
        meta = deepcopy(body.get("metadata")) if isinstance(body.get("metadata"), dict) else {}
        source = deepcopy(meta.get("source")) if isinstance(meta.get("source"), dict) else {}
        pending: dict[str, str] = {}

        for key, info in self._ds_add_widgets.items():
            widget = info["widget"]
            field = info["field"]
            target = field.get("target") if isinstance(field.get("target"), dict) else {}
            tkind = str(target.get("kind") or "source")
            tpath = str(target.get("path") or key)
            value = widget.value

            if tkind == "binding":
                secret = str(value or "").strip()
                if secret:
                    pending[tpath] = secret
                # Blank means keep the existing binding ref; never store values.
                continue
            if tpath in ("config_id", "enabled") and tkind == "source":
                # Generated on save / always enabled; not user-controlled.
                continue
            if tkind == "override":
                self._ds_set_path(overrides, tpath, value)
                continue
            if tpath == "name":
                body[tpath] = str(value or "").strip()
            elif tpath == "tags":
                source["tags"] = _tags_from_text(str(value or ""))
            elif tpath in ("api_name", "owner", "description"):
                text = str(value or "").strip()
                if text:
                    source[tpath] = text
                else:
                    source.pop(tpath, None)
            else:
                self._ds_set_path(body, tpath, value)

        meta["source"] = source
        body["metadata"] = meta
        body["instance_bindings"] = bindings
        body["instance_overrides"] = overrides
        body["kind"] = "instance"
        body["enabled"] = True
        # A standalone/migrated instance has no template; keep a null ref rather
        # than writing an empty string into the saved config.
        body["template_id"] = str(tpl["config_id"]) if tpl.get("config_id") else None
        body.pop("runnable", None)
        body.pop("status", None)
        return body, pending


    def _ds_instance_modal_missing(
        self, body: dict[str, Any], pending: dict[str, str], is_edit: bool
    ) -> list[str]:
        """Client-side required check. Returns redacted labels only (no values)."""
        missing: list[str] = []
        bindings = body.get("instance_bindings") if isinstance(body.get("instance_bindings"), dict) else {}
        for key, info in self._ds_add_widgets.items():
            field = info["field"]
            if not field.get("required", True):
                continue
            target = field.get("target") if isinstance(field.get("target"), dict) else {}
            tkind = str(target.get("kind") or "source")
            tpath = str(target.get("path") or key)
            label = str(field.get("label") or key)
            if tpath in ("config_id", "enabled") and tkind == "source":
                continue
            if tkind == "binding":
                value = pending.get(tpath, "")
                if not value and is_edit:
                    value = bindings.get(tpath, "")
                if not str(value or "").strip():
                    missing.append(label)
                continue
            if tkind == "override":
                value = self._ds_get_path(body.get("instance_overrides") or {}, tpath, "")
            elif tpath == "name":
                value = body.get("name", "")
            elif tpath == "tags":
                value = self._ds_get_path(body.get("metadata") or {}, "source.tags", {})
            else:
                value = self._ds_get_path(body, tpath, "")
            if isinstance(value, bool):
                continue
            if isinstance(value, dict):
                if not value:
                    missing.append(label)
            elif value is None or not str(value).strip():
                missing.append(label)
        return missing


    @staticmethod
    def _ds_is_secret_field(label: str, key: str) -> bool:
        text = f"{label} {key}".lower()
        markers = ("password", "passwd", "token", "secret", "key", "credential", "authorization")
        return any(marker in text for marker in markers)


    @staticmethod
    def _ds_generated_instance_id(name: str) -> str:
        slug = re.sub(r"[^a-z0-9]+", "-", str(name or "").strip().lower()).strip("-")
        return f"{slug or 'instance'}-{secrets.token_hex(3)}"


    @staticmethod
    def _ds_credential_id_for_field(config_id: str, field: str) -> str:
        clean = re.sub(r"[^a-z0-9]+", "-", str(field or "").strip().lower()).strip("-")
        return f"cred-{config_id}-{clean or 'credential'}"


    @staticmethod
    def _ds_existing_credential_id(ref: str) -> str:
        parts = str(ref or "").split(":", 2)
        if len(parts) == 3 and parts[0] == "cred" and parts[1]:
            return parts[1]
        return ""


    def _ds_instance_records(self) -> list[dict[str, Any]]:
        if self.admin_client is None:
            return []
        rows = self.admin_client.list_datasources(kind="instance")
        return [r for r in rows if isinstance(r, dict)]


    def _ds_apply_instance_credentials(
        self,
        tpl: dict[str, Any],
        body: dict[str, Any],
        pending: dict[str, str],
        existing_bindings: dict[str, Any],
    ) -> list[str]:
        """Create/rotate write-only credentials; return created ids for cleanup."""
        created: list[str] = []
        if not pending:
            return created
        endpoint = tpl.get("endpoint_config") if isinstance(tpl.get("endpoint_config"), dict) else {}
        schema = endpoint.get("credential_schema") if isinstance(endpoint.get("credential_schema"), dict) else {}
        kind = str(schema.get("type") or "generic") or "generic"
        config_id = str(body.get("config_id") or "")
        name = str(body.get("name") or config_id)
        bindings = body.get("instance_bindings") if isinstance(body.get("instance_bindings"), dict) else {}
        body["instance_bindings"] = bindings

        for field, value in pending.items():
            old_ref = str(existing_bindings.get(field) or "")
            legacy_id = self._ds_existing_credential_id(old_ref)
            cred_id = legacy_id or self._ds_credential_id_for_field(config_id, field)
            cred_body = {
                "credential_id": cred_id,
                "name": f"{name} ({field})",
                "kind": kind,
                "provider": "manual",
                "scope": None,
                "payload": {field: value},
            }
            try:
                if legacy_id:
                    self.admin_client.rotate_credential(cred_id, cred_body)
                else:
                    self.admin_client.create_credential(cred_body)
                    created.append(cred_id)
            except Exception:
                # Admin errors may mention payloads; surface a redacted message.
                raise ValueError(f"Could not save credential field {field}; value not shown.") from None
            bindings[field] = f"cred:{cred_id}:{field}"
        return created


    def _ds_cleanup_created_credentials(self, credential_ids: list[str]) -> None:
        if self.admin_client is None:
            return
        for cred_id in credential_ids:
            try:
                self.admin_client.delete_credential(cred_id)
            except Exception:
                pass


    @staticmethod
    def _ds_redacted_test_error(result: Any) -> str:
        """Return a short, secret-safe test failure summary."""
        if not isinstance(result, dict):
            return "connection test failed"

        def _classify(name: str, err: Any, *, status: Any = None) -> str | None:
            if status is not None and str(status).strip() != "":
                return f"{name} failed (HTTP {status})"
            if not isinstance(err, str) or not err:
                return None
            lower = err.lower()
            if "timeout" in lower:
                return f"{name} timed out"
            if "unauthorized" in lower or "forbidden" in lower or "401" in lower or "403" in lower:
                return f"{name} authentication failed"
            if "name or service not known" in lower or "nodename nor servname" in lower or "dns" in lower:
                return f"{name} DNS lookup failed"
            if "httpx is required" in lower or "missing dependency" in lower or "no module named" in lower:
                return f"{name} failed (missing runtime dependency)"
            if "missing required" in lower or "credential" in lower or "secret" in lower:
                return "missing or invalid credentials/configuration"
            if "connection" in lower:
                return f"{name} could not connect"
            return None

        checks = result.get("checks")
        if isinstance(checks, list):
            for check in checks:
                if not isinstance(check, dict) or check.get("ok", True):
                    continue
                name = str(check.get("name") or check.get("operation") or "check")
                detail = check.get("detail")
                if isinstance(detail, dict):
                    msg = _classify(name, detail.get("error"), status=detail.get("status_code"))
                    if msg:
                        return msg
                msg = _classify(name, check.get("error"), status=check.get("status_code"))
                if msg:
                    return msg
                return f"{name} failed"

        err = result.get("error")
        if isinstance(err, str) and err:
            lower = err.lower()
            if "httpx is required" in lower or "missing dependency" in lower or "no module named" in lower:
                return "connection test failed (missing runtime dependency)"
            if "missing required" in lower or "credential" in lower or "secret" in lower:
                return "missing or invalid credentials/configuration"
            if "timeout" in lower:
                return "connection timed out"
            if "name or service not known" in lower or "nodename nor servname" in lower or "dns" in lower:
                return "DNS lookup failed"
            if "connect" in lower:
                return "could not connect"
        status = result.get("status_code")
        if status is not None and str(status).strip() != "":
            return f"connection test failed (HTTP {status})"
        return "connection test failed"


    @staticmethod
    def _ds_instance_modal_unchanged_for_test(body: dict[str, Any], stored: dict[str, Any]) -> bool:
        """True when edit-modal test can safely use stored config/credentials.

        Compares only fields the modal can change. Missing legacy defaults
        (kind/template_id/bindings/overrides) are normalized so unchanged
        edits of older records still use the stored test endpoint.
        """
        if not isinstance(stored, dict) or not stored:
            return False
        b = deepcopy(body)
        s = deepcopy(stored)

        def _emptyish(v: Any) -> bool:
            if v is None or v == "" or v == {} or v == []:
                return True
            if isinstance(v, dict):
                return all(_emptyish(x) for x in v.values())
            if isinstance(v, list):
                return all(_emptyish(x) for x in v)
            return False

        # Normalize legacy/missing fields the modal always sets.
        if not s.get("kind"):
            s["kind"] = b.get("kind") or "instance"
        if not s.get("template_id"):
            s["template_id"] = b.get("template_id")
        if not isinstance(s.get("instance_bindings"), dict):
            s["instance_bindings"] = {}
        if not isinstance(s.get("instance_overrides"), dict):
            s["instance_overrides"] = {}
        if not isinstance(b.get("instance_bindings"), dict):
            b["instance_bindings"] = {}
        if not isinstance(b.get("instance_overrides"), dict):
            b["instance_overrides"] = {}

        # Modal may materialize empty default override trees for fields not
        # present in legacy records; treat those as unchanged.
        if _emptyish(s.get("instance_overrides")) and _emptyish(b.get("instance_overrides")):
            s["instance_overrides"] = {}
            b["instance_overrides"] = {}

        # The modal forces enabled=True; don't treat that normalization as a
        # user change when deciding whether a stored-credential test is safe.
        s["enabled"] = True
        b["enabled"] = True

        keys = (
            "config_id",
            "name",
            "kind",
            "template_id",
            "endpoint_config",
            "transform_config",
            "metadata",
            "instance_bindings",
            "instance_overrides",
        )
        return all(b.get(k) == s.get(k) for k in keys)


    def _ds_build_instance_modal(
        self, tpl: dict[str, Any], existing: dict[str, Any]
    ) -> pn.Modal:
        """Build the Instances-section form from template-declared fields."""
        tid = str(tpl.get("config_id") or "")
        is_edit = bool(self._ds_add_instance_id)
        widgets: dict[str, Any] = {}
        rows: list[Any] = []
        status = pn.pane.HTML("", sizing_mode="stretch_width")

        for field in self._ds_instance_form_fields(tpl):
            key = str(field.get("key") or "")
            label = str(field.get("label") or key)
            required = bool(field.get("required", True))
            ftype = str(field.get("type") or "text")
            target = field.get("target") if isinstance(field.get("target"), dict) else {}
            tkind = str(target.get("kind") or "source")
            tpath = str(target.get("path") or key)
            shown = f"{label}{' *' if required else ''}"

            if tkind == "source" and tpath in ("config_id", "enabled"):
                continue

            help_text = str(field.get("help") or "").strip()
            if tkind == "binding":
                # Direct secret value input; stored refs/values are never shown.
                binding_help = "Leave blank to keep the current stored value." if is_edit else "Required. Value is stored once; only a reference is saved."
                if help_text:
                    binding_help = f"{help_text} {binding_help}"
                if self._ds_is_secret_field(label, key):
                    widget = pn.widgets.PasswordInput(
                        name=shown,
                        placeholder="Leave blank to keep current value" if is_edit else "",
                        width=None,
                        min_width=0,
                        sizing_mode="stretch_width",
                    )
                else:
                    widget = pn.widgets.TextInput(
                        name=shown,
                        placeholder="Leave blank to keep current value" if is_edit else "",
                        width=None,
                        min_width=0,
                        sizing_mode="stretch_width",
                    )
                widgets[key] = {"widget": widget, "field": field}
                rows.append(
                    pn.Column(
                        pn.pane.HTML(ui.field_label(label, required=required, help_text=binding_help), margin=0),
                        widget,
                        sizing_mode="stretch_width",
                        margin=(0, 0, 8, 0),
                    )
                )
                continue

            if tkind == "override":
                value = self._ds_get_path(existing.get("instance_overrides") or {}, tpath, "")
                if isinstance(value, bool):
                    widget = pn.widgets.Checkbox(name=shown, value=value)
                else:
                    widget = pn.widgets.TextInput(
                        name=shown,
                        value="" if value is None else str(value),
                        width=None,
                        min_width=0,
                        sizing_mode="stretch_width",
                    )
                widgets[key] = {"widget": widget, "field": field}
                rows.append(
                    pn.Column(
                        pn.pane.HTML(ui.field_label(label, required=required, help_text=help_text or "Optional override for this instance."), margin=0),
                        widget,
                        sizing_mode="stretch_width",
                        margin=(0, 0, 8, 0),
                    )
                )
                continue

            meta = existing.get("metadata") if isinstance(existing.get("metadata"), dict) else {}
            source = meta.get("source") if isinstance(meta.get("source"), dict) else {}
            if tpath == "name":
                value = existing.get("name", "")
                widget = pn.widgets.TextInput(
                    name=shown,
                    value="" if value is None else str(value),
                    width=None,
                    min_width=0,
                    sizing_mode="stretch_width",
                )
                help_text = help_text or "A unique name for this instance."
            elif tpath in ("api_name", "owner", "description"):
                value = source.get(tpath, "")
                widget = pn.widgets.TextInput(
                    name=shown,
                    value="" if value is None else str(value),
                    width=None,
                    min_width=0,
                    sizing_mode="stretch_width",
                )
                help_text = help_text or ("Optional." if not required else "")
            elif tpath == "tags":
                tags = source.get("tags") if isinstance(source.get("tags"), dict) else {}
                widget = pn.widgets.TextAreaInput(
                    name=shown, value=_tags_to_text(tags), height=80, sizing_mode="stretch_width"
                )
                help_text = help_text or "Optional. One key=value per line."
            elif ftype == "boolean":
                widget = pn.widgets.Checkbox(name=shown, value=bool(self._ds_get_path(existing, tpath, False)))
            else:
                widget = pn.widgets.TextInput(
                    name=shown,
                    value=str(self._ds_get_path(existing, tpath, "") or ""),
                    width=None,
                    min_width=0,
                    sizing_mode="stretch_width",
                )
            widgets[key] = {"widget": widget, "field": field}
            rows.append(
                pn.Column(
                    pn.pane.HTML(ui.field_label(label, required=required, help_text=help_text), margin=0),
                    widget,
                    sizing_mode="stretch_width",
                    margin=(0, 0, 8, 0),
                )
            )

        self._ds_add_widgets = widgets

        save_btn = pn.widgets.Button(
            name="Save instance" if is_edit else "Create instance",
            description="Save instance configuration",
            button_type="primary",
            width=130,
        )
        test_btn = pn.widgets.Button(
            name="Test connection",
            description="Test connection with these settings",
            button_type="default",
            width=140,
        )
        cancel_btn = pn.widgets.Button(name="Cancel", description="Close instance modal", width=90)

        def _on_cancel(_event: Any) -> None:
            self._ds_close_instance_modal()
            self._render()

        def _on_test(_event: Any) -> None:
            with self._pending_button(test_btn, busy_label="Testing...") as already:
                if already:
                    return
                if not self._require_active_session(action="test instance connection"):
                    return
                try:
                    body, pending = self._ds_collect_instance_modal_body(tpl, existing)
                    name = str(body.get("name") or "").strip()
                    if not name:
                        raise ValueError("Missing required fields: Instance name")
                    records = self._ds_instance_records()
                    current_id = str(self._ds_add_instance_id or "")
                    used_names = {
                        str(r.get("name") or "").strip().casefold()
                        for r in records
                        if str(r.get("config_id") or "") != current_id
                    }
                    if name.casefold() in used_names:
                        raise ValueError("Instance name must be unique.")

                    if is_edit:
                        body["config_id"] = current_id
                    else:
                        # Unsaved test requires a config id for validation; use a
                        # deterministic placeholder that is never persisted.
                        body["config_id"] = current_id or self._ds_generated_instance_id(name)

                    old_bindings = (
                        existing.get("instance_bindings")
                        if isinstance(existing.get("instance_bindings"), dict)
                        else {}
                    )

                    # Never persist secrets for a connection test.
                    # - Existing instance, no entered secrets, and no modal changes:
                    #   test stored config so status may be recorded by admin API.
                    # - New instances / entered secret values / non-secret edits:
                    #   test unsaved config. Secret values are passed only as one-time
                    #   overrides and never written to the credential store.
                    stored = (
                        self.admin_client.get_datasource(current_id)
                        if is_edit and current_id and self.admin_client is not None
                        else {}
                    )
                    if is_edit and not pending and self._ds_instance_modal_unchanged_for_test(body, stored):
                        res = self.admin_client.test_connection(current_id)
                    else:
                        overrides: dict[str, str] = {}
                        bindings = (
                            body.get("instance_bindings")
                            if isinstance(body.get("instance_bindings"), dict)
                            else {}
                        )
                        body["instance_bindings"] = bindings
                        if is_edit and not pending:
                            # Edit with non-secret changes: keep stored credential refs.
                            for k, v in old_bindings.items():
                                if not str(bindings.get(k) or "").strip():
                                    bindings[k] = v

                        missing = self._ds_instance_modal_missing(body, pending, is_edit)
                        if missing:
                            raise ValueError("Missing required fields: " + ", ".join(missing))

                        for field, value in pending.items():
                            ref = f"cred:__test__:{field}"
                            bindings[field] = ref
                            overrides[ref] = value
                        res = self.admin_client.test_connection_unsaved(config=body, secrets=overrides)

                    ok = bool(res.get("ok")) if isinstance(res, dict) else False
                    target = str(body.get("name") or body.get("config_id") or "instance")
                    if ok:
                        status.object = ui.banner(f"Connection test succeeded for {target}.", kind="info")
                    else:
                        summary = self._ds_redacted_test_error(res)
                        status.object = ui.banner(f"Connection test failed for {target}: {summary}", kind="error")
                except ValueError as exc:
                    status.object = ui.banner(str(exc), kind="error")
                except Exception:
                    status.object = ui.banner("Connection test failed; details were redacted.", kind="error")

        def _on_save(_event: Any) -> None:
            with self._pending_button(save_btn, busy_label="Saving...") as already:
                if already:
                    return
                if not self._require_active_session(action="save instance"):
                    return
                created: list[str] = []
                try:
                    body, pending = self._ds_collect_instance_modal_body(tpl, existing)
                    name = str(body.get("name") or "").strip()
                    if not name:
                        raise ValueError("Missing required fields: Instance name")
                    records = self._ds_instance_records()
                    used_ids = {str(r.get("config_id")) for r in records if r.get("config_id")}
                    current_id = str(self._ds_add_instance_id or "")
                    used_names = {
                        str(r.get("name") or "").strip().casefold()
                        for r in records
                        if str(r.get("config_id") or "") != current_id
                    }
                    if name.casefold() in used_names:
                        raise ValueError("Instance name must be unique.")
                    if is_edit:
                        body["config_id"] = current_id
                    else:
                        generated = ""
                        for _ in range(20):
                            candidate = self._ds_generated_instance_id(name)
                            if candidate not in used_ids:
                                generated = candidate
                                break
                        if not generated:
                            raise ValueError("Could not generate a unique instance id.")
                        body["config_id"] = generated

                    missing = self._ds_instance_modal_missing(body, pending, is_edit)
                    if missing:
                        raise ValueError("Missing required fields: " + ", ".join(missing))

                    old_bindings = existing.get("instance_bindings") if isinstance(existing.get("instance_bindings"), dict) else {}
                    created = self._ds_apply_instance_credentials(tpl, body, pending, old_bindings)
                    if is_edit:
                        self.admin_client.update_datasource(body["config_id"], body)
                        self._audit("dashboard.datasource.update", config_id=body["config_id"])
                        verb = "Updated"
                    else:
                        self.admin_client.create_datasource(body)
                        self._audit("dashboard.datasource.create", config_id=body["config_id"])
                        verb = "Created"
                    self._ds_notice = f"{verb} instance '{body.get('name') or body['config_id']}' ({body['config_id']})."
                    self._ds_selected_id = body["config_id"]
                    self._ds_loaded_raw = body
                    self._ds_close_instance_modal()
                    self._render()
                except ValueError as exc:
                    # Our own validation messages contain labels only, never values.
                    self._ds_cleanup_created_credentials(created)
                    status.object = ui.banner(str(exc), kind="error")
                except Exception:
                    # Admin errors may echo payloads; surface a redacted message.
                    self._ds_cleanup_created_credentials(created)
                    status.object = ui.banner("Could not save instance; no values were stored.", kind="error")

        save_btn.on_click(_on_save)
        test_btn.on_click(_on_test)
        cancel_btn.on_click(_on_cancel)

        title = (
            f"Edit instance {self._ds_add_instance_id}"
            if is_edit
            else f"Add instance from {tpl.get('name') or tid or 'standalone'}"
        )
        modal = pn.Modal(
            pn.pane.HTML(f"<h3>{html.escape(title)}</h3>"),
            pn.pane.HTML(
                "<p class='td-muted'>Required fields are marked with *; optional fields are unmarked. "
                "Credential values are write-only: values are written once through the admin API and only "
                "reference strings are stored in the instance. "
                "Leave a credential field blank while editing to keep its existing stored binding. "
                "Use Test connection to check the current values before saving. "
                "Refresh cadence is controlled by Dataset Demand, not here.</p>"
            ),
            status,
            *rows,
            pn.Row(
                cancel_btn,
                test_btn,
                save_btn,
                sizing_mode="stretch_width",
                css_classes=["td-form-row", "td-modal-actions"],
            ),
            width=620,
            css_classes=["td-modal"],
            stylesheets=[MODAL_CSS],
            scroll=True,
            show_close_button=True,
            background_close=True,
        )
        return bind_modal_escape(modal)


    def _ds_template_auth_definition(self, auth: Any) -> dict[str, Any]:
        """Strip runtime secret refs from a template's auth definition."""
        clean = deepcopy(auth) if isinstance(auth, dict) else {}
        for key in ("username", "password", "token", "credential"):
            clean.pop(key, None)
        if isinstance(clean.get("args"), dict):
            clean["args"] = {}
        return clean


    def _ds_inherited_summary(self, tpl: dict[str, Any]) -> Any:
        endpoint = tpl.get("endpoint_config") if isinstance(tpl.get("endpoint_config"), dict) else {}
        transform = tpl.get("transform_config") if isinstance(tpl.get("transform_config"), dict) else {}
        caps = endpoint.get("capabilities") if isinstance(endpoint.get("capabilities"), list) else []
        required = self._ds_required_credential_fields(tpl)
        return pn.pane.HTML(
            "<p class='td-muted'>Inherited from template "
            + html.escape(str(tpl.get("config_id") or ""))
            + ": api="
            + html.escape(str(endpoint.get("api_name") or "(unset)"))
            + " protocol="
            + html.escape(str(endpoint.get("protocol") or "(unset)"))
            + " capabilities="
            + str(len(caps))
            + " transform="
            + html.escape(str(transform.get("type") or "(unset)"))
            + " required credentials="
            + html.escape(", ".join(required) or "(none)")
            + ". Template JSON is read-only here; use the Templates view to edit it.</p>"
        )


    def _ds_instance_starter(self, tpl: dict[str, Any]) -> dict[str, Any]:
        """Build a blank instance that references a template without copying its definition."""
        return {
            "config_id": "",
            "name": "",
            "enabled": True,
            "version": 1,
            "kind": "instance",
            "template_id": str(tpl.get("config_id") or ""),
            "endpoint_config": {},
            "transform_config": {},
            "metadata": {"source": {"tags": {}}},
            "instance_bindings": {},
            "instance_overrides": {},
        }


    def _ds_default_body(self) -> dict[str, Any]:
        return {
            "config_id": "",
            "name": "",
            "enabled": True,
            "endpoint_config": {"connector": {}, "auth": {}, "request": {}, "response": {}, "provenance": {}, "capabilities": [], "credential_schema": {}},
            "transform_config": {"type": "", "mappings": []},
            "metadata": {"source": {"api_name": "", "owner": "", "description": "", "tags": {}, "metadata": {}}},
            "version": 1,
        }


    def _ds_merge_structured(self, base: dict[str, Any], *, config_id: str, name: str, enabled: bool, api_name: str, owner: str, description: str, tags_text: str, protocol: str, connector_json: str, auth_json: str, request_json: str, response_json: str, provenance_json: str, capabilities_json: str, credential_schema_json: str, transform_json: str, metadata_json: str, version: int) -> dict[str, Any]:
        body = deepcopy(base) if isinstance(base, dict) else self._ds_default_body()
        body["config_id"] = config_id.strip()
        body["name"] = name.strip()
        body["enabled"] = bool(enabled)
        body["version"] = int(version) if version else 1

        endpoint = body.get("endpoint_config") if isinstance(body.get("endpoint_config"), dict) else {}
        endpoint = deepcopy(endpoint)
        endpoint["connector"] = self._ds_parse_json("Connector JSON", connector_json, endpoint.get("connector", {}))
        endpoint["auth"] = self._ds_parse_json("Auth JSON", auth_json, endpoint.get("auth", {}))
        endpoint["request"] = self._ds_parse_json("Request JSON", request_json, endpoint.get("request", {}))
        endpoint["response"] = self._ds_parse_json("Response JSON", response_json, endpoint.get("response", {}))
        endpoint["provenance"] = self._ds_parse_json("Provenance JSON", provenance_json, endpoint.get("provenance", {}))
        endpoint["capabilities"] = self._ds_parse_json("Capabilities JSON", capabilities_json, endpoint.get("capabilities", []))
        endpoint["credential_schema"] = self._ds_parse_json("Credential schema JSON", credential_schema_json, endpoint.get("credential_schema", {}))
        if protocol.strip():
            endpoint["protocol"] = protocol.strip()
        elif "protocol" in endpoint and not endpoint.get("protocol"):
            endpoint.pop("protocol", None)
        if api_name.strip():
            endpoint["api_name"] = api_name.strip()
        body["endpoint_config"] = endpoint

        body["transform_config"] = self._ds_parse_json("Transform JSON", transform_json, body.get("transform_config", {}))

        metadata = self._ds_parse_json("Metadata JSON", metadata_json, body.get("metadata", {}))
        if not isinstance(metadata, dict):
            raise ValueError("Metadata JSON must be an object")
        source_meta = metadata.get("source") if isinstance(metadata.get("source"), dict) else {}
        source_meta = deepcopy(source_meta)
        source_meta["tags"] = _tags_from_text(tags_text)
        if api_name.strip():
            source_meta["api_name"] = api_name.strip()
        if owner.strip():
            source_meta["owner"] = owner.strip()
        elif "owner" in source_meta and not owner.strip():
            source_meta.pop("owner", None)
        if description.strip():
            source_meta["description"] = description.strip()
        elif "description" in source_meta and not description.strip():
            source_meta.pop("description", None)
        metadata["source"] = source_meta
        body["metadata"] = metadata
        return body


    def _ds_form_from_record(self, rec: dict[str, Any]) -> dict[str, Any]:
        rec = deepcopy(rec or {})
        endpoint = rec.get("endpoint_config") if isinstance(rec.get("endpoint_config"), dict) else {}
        transform = rec.get("transform_config") if isinstance(rec.get("transform_config"), dict) else {}
        metadata = rec.get("metadata") if isinstance(rec.get("metadata"), dict) else {}
        source_meta = metadata.get("source") if isinstance(metadata.get("source"), dict) else {}
        tags = source_meta.get("tags") if isinstance(source_meta.get("tags"), dict) else {}
        return {
            "config_id": rec.get("config_id", ""),
            "name": rec.get("name", ""),
            "enabled": bool(rec.get("enabled", True)),
            "api_name": source_meta.get("api_name") or endpoint.get("api_name") or "",
            "owner": source_meta.get("owner") or "",
            "description": source_meta.get("description") or "",
            "tags_text": _tags_to_text(tags),
            "protocol": endpoint.get("protocol") or "",
            "connector_json": _json_dumps(endpoint.get("connector", {})),
            "auth_json": _json_dumps(endpoint.get("auth", {})),
            "request_json": _json_dumps(endpoint.get("request", {})),
            "response_json": _json_dumps(endpoint.get("response", {})),
            "provenance_json": _json_dumps(endpoint.get("provenance", {})),
            "capabilities_json": _json_dumps(endpoint.get("capabilities", [])),
            "credential_schema_json": _json_dumps(endpoint.get("credential_schema", {})),
            "transform_json": _json_dumps(transform),
            "metadata_json": _json_dumps(metadata),
            "version": int(rec.get("version") or 1),
        }


    def _ds_body(self, config_id, name, enabled, endpoint, transform, metadata, version) -> dict[str, Any]:
        # Back-compat shim for older call sites/tests.
        base = self._ds_loaded_raw or self._ds_default_body()
        return self._ds_merge_structured(
            base,
            config_id=config_id, name=name, enabled=enabled, api_name="", owner="", description="", tags_text="",
            protocol="", connector_json=endpoint if isinstance(endpoint, str) else _json_dumps(endpoint),
            auth_json="{}", request_json="{}", response_json="{}", provenance_json="{}", capabilities_json="[]",
            credential_schema_json="{}", transform_json=transform if isinstance(transform, str) else _json_dumps(transform),
            metadata_json=metadata if isinstance(metadata, str) else _json_dumps(metadata), version=version,
        )


    def _ds_save(self, update: bool, config_id_or_body, name=None, enabled=None, endpoint=None, transform=None, metadata=None, version=None) -> None:
        if not self._require_active_session(action="save datasource"):
            return
        if not self._is_owner() or self.admin_client is None:
            self._ds_notice = "Not authorized."; self._render(); return
        try:
            if isinstance(config_id_or_body, dict):
                body = config_id_or_body
            else:
                body = self._ds_body(config_id_or_body, name, enabled, endpoint, transform, metadata, version)
            if not body.get("config_id") or not body.get("name"):
                raise ValueError("config_id and name are required")
            if update:
                self.admin_client.update_datasource(body["config_id"], body)
                self._audit("dashboard.datasource.update", config_id=body["config_id"])
                self._ds_notice = f"Updated {body['config_id']}"
            else:
                self.admin_client.create_datasource(body)
                self._audit("dashboard.datasource.create", config_id=body["config_id"])
                self._ds_notice = f"Created {body['config_id']}"
            self._ds_selected_id = body["config_id"]
            self._ds_loaded_raw = body
        except Exception as exc:
            self._ds_notice = f"Save failed: {safe_error_text(exc, service='admin API')}"
        self._render()


    def _ds_load(self, config_id: str) -> None:
        if not self._is_owner() or self.admin_client is None: return
        try:
            rec = self.admin_client.get_datasource(config_id)
            self._ds_loaded_raw = rec
            self._ds_selected_id = config_id
            self._ds_notice = f"Loaded {config_id}"
        except Exception as exc:
            self._ds_notice = f"Load failed: {safe_error_text(exc, service='admin API')}"
        self._render()


    def _ds_close_template_modal(self) -> None:
        if self._ds_add_modal is not None:
            try:
                self._ds_add_modal.open = False
            except Exception:
                pass
        self._ds_add_modal = None
        self._ds_template_modal_widgets = {}
        self._ds_template_selected_id = None
        self._ds_template_loaded_raw = None

    def _ds_open_template_modal(self, record: dict[str, Any] | None = None, *, clone: bool = False) -> None:
        if not self._require_active_session(action="open template modal"):
            return
        if not self._is_owner() or self.admin_client is None:
            self._ds_notice = "Not authorized."
            self._render()
            return
        existing = deepcopy(record) if isinstance(record, dict) else self._ds_default_body()
        is_edit = bool(existing.get("config_id")) and not clone
        if clone:
            existing["config_id"] = ""
            existing["name"] = f"{record.get('name') or record.get('config_id') or 'Template'} copy"
            existing["kind"] = "template"
            existing["template_id"] = None
            existing.pop("status", None)
            existing.pop("runnable", None)
        existing.setdefault("kind", "template")
        existing.setdefault("template_id", None)
        self._ds_template_selected_id = str(existing.get("config_id") or "") or None
        self._ds_template_loaded_raw = deepcopy(existing)
        modal = self._ds_build_template_modal(existing, is_edit=is_edit)
        self._ds_add_modal = modal
        self._render()
        modal.open = True

    def _ds_collect_template_modal_body(self) -> dict[str, Any]:
        w = self._ds_template_modal_widgets
        base = self._ds_template_loaded_raw or self._ds_default_body()
        body = self._ds_merge_structured(
            base,
            config_id=str(w["config_id"].value or ""),
            name=str(w["name"].value or ""),
            enabled=bool(w["enabled"].value),
            api_name=str(w["api_name"].value or ""),
            owner=str(w["owner"].value or ""),
            description=str(w["description"].value or ""),
            tags_text=str(w["tags_text"].value or ""),
            protocol=str(w["protocol"].value or ""),
            connector_json=str(w["connector_json"].value or ""),
            auth_json=str(w["auth_json"].value or ""),
            request_json=str(w["request_json"].value or ""),
            response_json=str(w["response_json"].value or ""),
            provenance_json=str(w["provenance_json"].value or ""),
            capabilities_json=str(w["capabilities_json"].value or ""),
            credential_schema_json=str(w["credential_schema_json"].value or ""),
            transform_json=str(w["transform_json"].value or ""),
            metadata_json=str(w["metadata_json"].value or ""),
            version=int(w["version"].value or 1),
        )
        body["kind"] = "template"
        body["template_id"] = None
        body["instance_bindings"] = {}
        body["instance_overrides"] = {}
        body["endpoint_config"]["auth"] = self._ds_template_auth_definition(body["endpoint_config"].get("auth"))
        body.pop("runnable", None)
        body.pop("status", None)
        return body

    def _ds_build_template_modal(self, existing: dict[str, Any], *, is_edit: bool) -> pn.Modal:
        form = self._ds_form_from_record(existing or self._ds_default_body())
        status = pn.pane.HTML("", sizing_mode="stretch_width")

        config_id = pn.widgets.TextInput(name="Template ID *", value=str(form["config_id"]), width=None, min_width=0, sizing_mode="stretch_width", disabled=is_edit)
        name = pn.widgets.TextInput(name="Name *", value=str(form["name"]), width=None, min_width=0, sizing_mode="stretch_width")
        enabled = pn.widgets.Checkbox(name="Enabled (available to instances)", value=bool(form["enabled"]))
        version = pn.widgets.IntInput(name="Version (for update)", value=int(form["version"]), start=1, width=160)
        api_name = pn.widgets.TextInput(name="API name", value=str(form["api_name"]), width=None, min_width=0, sizing_mode="stretch_width")
        owner = pn.widgets.TextInput(name="Owner", value=str(form["owner"]), width=None, min_width=0, sizing_mode="stretch_width")
        protocol = pn.widgets.TextInput(name="Protocol (http/soap/etc)", value=str(form["protocol"]), width=None, min_width=0, sizing_mode="stretch_width")
        description = pn.widgets.TextAreaInput(name="Description", value=str(form["description"]), height=60, sizing_mode="stretch_width")
        tags_text = pn.widgets.TextAreaInput(name="Tags (one per line, key=value)", value=str(form["tags_text"]), height=80, sizing_mode="stretch_width")
        connector_json = pn.widgets.TextAreaInput(name="Connector JSON", value=str(form["connector_json"]), height=120, sizing_mode="stretch_width")
        auth_json = pn.widgets.TextAreaInput(
            name="Auth definition JSON (type only; no secret refs or values)",
            value=_json_dumps(self._ds_template_auth_definition(self._ds_parse_json("Auth JSON", form["auth_json"], {}))),
            height=90,
            sizing_mode="stretch_width",
        )
        request_json = pn.widgets.TextAreaInput(name="Request JSON", value=str(form["request_json"]), height=90, sizing_mode="stretch_width")
        response_json = pn.widgets.TextAreaInput(name="Response JSON", value=str(form["response_json"]), height=90, sizing_mode="stretch_width")
        provenance_json = pn.widgets.TextAreaInput(name="Provenance JSON", value=str(form["provenance_json"]), height=90, sizing_mode="stretch_width")
        capabilities_json = pn.widgets.TextAreaInput(name="Capabilities JSON", value=str(form["capabilities_json"]), height=140, sizing_mode="stretch_width")
        credential_schema_json = pn.widgets.TextAreaInput(
            name="Credential schema JSON (required field names/metadata; no secret values)",
            value=str(form["credential_schema_json"]),
            height=100,
            sizing_mode="stretch_width",
        )
        transform_json = pn.widgets.TextAreaInput(name="Transform JSON (type/mappings/input/identity/target/options)", value=str(form["transform_json"]), height=150, sizing_mode="stretch_width")
        metadata_json = pn.widgets.TextAreaInput(name="Metadata JSON (advanced; unknown keys preserved)", value=str(form["metadata_json"]), height=110, sizing_mode="stretch_width")

        widgets = {
            "config_id": config_id, "name": name, "enabled": enabled, "version": version,
            "api_name": api_name, "owner": owner, "protocol": protocol, "description": description,
            "tags_text": tags_text, "connector_json": connector_json, "auth_json": auth_json,
            "request_json": request_json, "response_json": response_json, "provenance_json": provenance_json,
            "capabilities_json": capabilities_json, "credential_schema_json": credential_schema_json,
            "transform_json": transform_json, "metadata_json": metadata_json,
        }
        self._ds_template_modal_widgets = widgets

        save_btn = pn.widgets.Button(name="Save template", description="Save template definition", button_type="primary", width=130)
        validate_btn = pn.widgets.Button(name="Validate definition", description="Validate template definition", width=150)
        clone_btn = pn.widgets.Button(name="Clone as new", description="Clone this template into a new draft", width=120)
        enable_btn = pn.widgets.Button(name=("Disable" if bool(form["enabled"]) else "Enable"), description="Enable or disable template", width=110)
        delete_btn = pn.widgets.Button(name="Delete", description="Delete template", button_type="danger", width=90)
        cancel_btn = pn.widgets.Button(name="Cancel", description="Close template modal", width=90)

        def _on_cancel(_e):
            self._ds_close_template_modal()
            self._render()

        def _on_validate(_e):
            with self._pending_button(validate_btn, busy_label="Validating...") as already:
                if already:
                    return
                if not self._require_active_session(action="validate template"):
                    return
                try:
                    body = self._ds_collect_template_modal_body()
                    self._ds_validate_template_definition_body(body)
                    status.object = ui.banner(f"Template definition looks valid for {body.get('config_id') or '(new template)'} (server validation occurs on save).", kind="info")
                except Exception as exc:
                    status.object = ui.banner(f"Template validation failed: {safe_error_text(exc, service='admin API')}", kind="error")

        def _on_save(_e):
            with self._pending_button(save_btn, busy_label="Saving...") as already:
                if already:
                    return
                if not self._require_active_session(action="save datasource template"):
                    return
                if not self._is_owner() or self.admin_client is None:
                    status.object = ui.banner("Not authorized.", kind="error")
                    return
                try:
                    body = self._ds_collect_template_modal_body()
                    if not body.get("config_id") or not body.get("name"):
                        raise ValueError("template ID and name are required")
                    if is_edit:
                        self.admin_client.update_datasource(body["config_id"], body)
                        self._audit("dashboard.datasource.template.update", config_id=body["config_id"])
                        verb = "Updated"
                    else:
                        self.admin_client.create_datasource(body)
                        self._audit("dashboard.datasource.template.create", config_id=body["config_id"])
                        verb = "Created"
                    self._ds_notice = f"{verb} template {body['config_id']}"
                    self._ds_close_template_modal()
                    self._render()
                except Exception as exc:
                    status.object = ui.banner(f"Template save failed: {safe_error_text(exc, service='admin API')}", kind="error")

        def _on_clone(_e):
            try:
                body = self._ds_collect_template_modal_body()
            except Exception:
                body = deepcopy(existing)
            self._ds_close_template_modal()
            self._ds_open_template_modal(body, clone=True)

        def _on_enable(_e):
            if not is_edit:
                enabled.value = not bool(enabled.value)
                return
            self._ds_toggle_enabled(str(existing.get("config_id") or ""))
            self._ds_close_template_modal()

        def _on_delete(_e):
            if not is_edit:
                status.object = ui.banner("Save the template before deleting.", kind="error")
                return
            cid = str(existing.get("config_id") or "")
            self._ds_close_template_modal()
            self._ds_delete(cid)

        validate_btn.on_click(_on_validate)
        save_btn.on_click(_on_save)
        clone_btn.on_click(_on_clone)
        enable_btn.on_click(_on_enable)
        delete_btn.on_click(_on_delete)
        cancel_btn.on_click(_on_cancel)

        title = f"Edit template {existing.get('config_id')}" if is_edit else "Add template"
        modal = pn.Modal(
            pn.pane.HTML(f"<h3>{html.escape(title)}</h3>"),
            pn.pane.HTML(
                "<p class='td-muted'>Templates declare connector/transform contracts and credential field names only. "
                "Runtime secret refs belong on instances. Unknown keys are preserved on edit/save.</p>"
            ),
            status,
            pn.Row(config_id, name, enabled, version, css_classes=["td-form-row"], stylesheets=[RESPONSIVE_CSS], sizing_mode="stretch_width"),
            pn.Row(api_name, owner, protocol, css_classes=["td-form-row"], stylesheets=[RESPONSIVE_CSS], sizing_mode="stretch_width"),
            description,
            tags_text,
            pn.Accordion(
                ("Advanced JSON (connector/auth/request/response/provenance/capabilities/schema/transform/metadata)",
                 pn.Column(
                    connector_json,
                    auth_json,
                    pn.Row(request_json, response_json, sizing_mode="stretch_width"),
                    provenance_json,
                    capabilities_json,
                    credential_schema_json,
                    transform_json,
                    metadata_json,
                    sizing_mode="stretch_width",
                 )),
                active=[],
                sizing_mode="stretch_width",
            ),
            pn.Row(
                cancel_btn,
                clone_btn,
                validate_btn,
                enable_btn,
                delete_btn,
                save_btn,
                sizing_mode="stretch_width",
                css_classes=["td-form-row", "td-modal-actions"],
            ),
            width=760,
            css_classes=["td-modal"],
            stylesheets=[MODAL_CSS],
            scroll=True,
            show_close_button=True,
            background_close=True,
        )
        return bind_modal_escape(modal)
    def _ds_template_load(self, config_id: str) -> None:
        if not self._is_owner() or self.admin_client is None:
            return
        try:
            rec = self.admin_client.get_datasource(config_id)
            if str(rec.get("kind") or "instance") != "template":
                raise ValueError(f"{config_id} is not a template")
            self._ds_template_loaded_raw = rec
            self._ds_template_selected_id = config_id
            self._ds_notice = f"Loaded template {config_id}"
        except Exception as exc:
            self._ds_notice = f"Template load failed: {safe_error_text(exc, service='admin API')}"
        self._render()


    def _ds_template_clone(self, tpl: dict[str, Any]) -> None:
        if not self._is_owner():
            return
        clone = deepcopy(tpl)
        clone["config_id"] = ""
        clone["name"] = f"{tpl.get('name') or tpl.get('config_id')} copy"
        clone["kind"] = "template"
        clone["template_id"] = None
        clone.pop("status", None)
        clone.pop("runnable", None)
        self._ds_template_loaded_raw = clone
        self._ds_template_selected_id = None
        self._ds_notice = "Cloned template definition into the editor (save with a new ID)."
        self._render()


    def _ds_template_save(self, update: bool, body_or_builder) -> None:
        if not self._require_active_session(action="save datasource template"):
            return
        if not self._is_owner() or self.admin_client is None:
            self._ds_notice = "Not authorized."
            self._render()
            return
        try:
            body = body_or_builder() if callable(body_or_builder) else body_or_builder
            if not body.get("config_id") or not body.get("name"):
                raise ValueError("template ID and name are required")
            body["kind"] = "template"
            body["template_id"] = None
            body["instance_bindings"] = {}
            body["instance_overrides"] = {}
            body["endpoint_config"]["auth"] = self._ds_template_auth_definition(body["endpoint_config"].get("auth"))
            if update:
                self.admin_client.update_datasource(body["config_id"], body)
                self._audit("dashboard.datasource.template.update", config_id=body["config_id"])
                self._ds_notice = f"Updated template {body['config_id']}"
            else:
                self.admin_client.create_datasource(body)
                self._audit("dashboard.datasource.template.create", config_id=body["config_id"])
                self._ds_notice = f"Created template {body['config_id']}"
            self._ds_template_selected_id = body["config_id"]
            self._ds_template_loaded_raw = body
        except Exception as exc:
            self._ds_notice = f"Template save failed: {safe_error_text(exc, service='admin API')}"
        self._render()


    def _ds_validate_template_definition_body(self, body: dict[str, Any]) -> None:
        schema = (body.get("endpoint_config") or {}).get("credential_schema")
        if not isinstance(schema, dict) or not self._ds_required_credential_fields({"endpoint_config": body.get("endpoint_config")}):
            raise ValueError("credential_schema with required_fields metadata is required")
        auth = (body.get("endpoint_config") or {}).get("auth") or {}
        if any(k in auth for k in ("username", "password", "token", "credential")):
            raise ValueError("templates must not contain runtime secret refs; declare credential_schema fields instead")

    def _ds_template_validate_definition(self, body_or_builder) -> None:
        if not self._is_owner() or self.admin_client is None:
            return
        try:
            body = body_or_builder() if callable(body_or_builder) else body_or_builder
            self._ds_validate_template_definition_body(body)
            self._ds_notice = f"Template definition looks valid for {body.get('config_id')} (server validation occurs on save)."
            self._audit("dashboard.datasource.template.validate", config_id=str(body.get("config_id") or ""))
        except Exception as exc:
            self._ds_notice = f"Template validation failed: {safe_error_text(exc, service='admin API')}"
        self._render()
    def _ds_toggle_enabled(self, config_id: str) -> None:
        if not self._require_active_session(action="toggle datasource"):
            return
        if not self._is_owner() or self.admin_client is None: return
        try:
            rec = self.admin_client.get_datasource(config_id)
            rec["enabled"] = not bool(rec.get("enabled", True))
            self.admin_client.update_datasource(config_id, rec)
            self._audit("dashboard.datasource.toggle", config_id=config_id, enabled=rec["enabled"])
            self._ds_notice = f"{'Enabled' if rec['enabled'] else 'Disabled'} {config_id}"
        except Exception as exc:
            self._ds_notice = f"Enable/disable failed: {safe_error_text(exc, service='admin API')}"
        self._render()


    def _ds_validate(self, config_id: str) -> None:
        if not self._require_active_session(action="validate datasource"):
            return
        if not self._is_owner() or self.admin_client is None: return
        try:
            res = self.admin_client.validate_datasource(config_id)
            self._ds_notice = f"Validate {config_id}: ok={res.get('ok', True)} {res}"
        except Exception as exc:
            self._ds_notice = f"Validate failed: {safe_error_text(exc, service='admin API')}"
        self._audit("dashboard.datasource.validate", config_id=config_id)
        self._render()


    def _ds_validate_unsaved(self, body_or_builder) -> None:
        if not self._is_owner() or self.admin_client is None: return
        try:
            body = body_or_builder() if callable(body_or_builder) else body_or_builder
            if not str(body.get("config_id", "")).strip():
                raise ValueError("config_id is required")
            if not str(body.get("name", "")).strip():
                raise ValueError("name is required")
            if not isinstance(body.get("endpoint_config"), dict):
                raise ValueError("endpoint_config must be an object")
            if not isinstance(body.get("transform_config"), dict):
                raise ValueError("transform_config must be an object")
            if not isinstance(body.get("metadata"), dict):
                raise ValueError("metadata must be an object")
            self._ds_notice = f"Unsaved config looks structurally valid for {body.get('config_id')} (server-side validation occurs on save/test)."
        except Exception as exc:
            self._ds_notice = f"Validate failed: {safe_error_text(exc, service='admin API')}"
        self._render()


    def _ds_test(self, config_id: str) -> None:
        if not self._require_active_session(action="test datasource connection"):
            return
        if not self._is_owner() or self.admin_client is None: return
        try:
            res = self.admin_client.test_connection(config_id)
            self._ds_notice = f"Test {config_id}: ok={res.get('ok')} {res}"
        except Exception as exc:
            self._ds_notice = f"Test failed: {safe_error_text(exc, service='admin API')}"
        self._audit("dashboard.datasource.test", config_id=config_id)
        self._render()


    def _ds_test_unsaved(self, config_id, name, enabled, endpoint, transform, metadata, version, secrets_raw) -> None:
        # Back-compat signature.
        if not self._require_active_session(action="test datasource connection"):
            return
        if not self._is_owner() or self.admin_client is None: return
        try:
            body = self._ds_body(config_id, name, enabled, endpoint, transform, metadata, version)
            secrets = self._ds_parse_json("Test secrets", secrets_raw, {})
            res = self.admin_client.test_connection_unsaved(config=body, secrets=secrets)
            self._ds_notice = f"Unsaved test {body['config_id']}: ok={res.get('ok')} {res}"
        except Exception as exc:
            self._ds_notice = f"Unsaved test failed: {safe_error_text(exc, service='admin API')}"
        self._audit("dashboard.datasource.test_unsaved", config_id=(config_id or "").strip())
        self._render()


    def _ds_test_unsaved_body(self, body_or_builder, secrets_raw: str) -> None:
        if not self._require_active_session(action="test datasource connection"):
            return
        if not self._is_owner() or self.admin_client is None: return
        try:
            body = body_or_builder() if callable(body_or_builder) else body_or_builder
            secrets = self._ds_parse_json("Test secrets", secrets_raw, {})
            if not isinstance(secrets, dict):
                raise ValueError("Test secrets JSON must be an object")
            res = self.admin_client.test_connection_unsaved(config=body, secrets=secrets)
            self._ds_notice = f"Unsaved test {body.get('config_id')}: ok={res.get('ok')} {res}"
        except Exception as exc:
            self._ds_notice = f"Unsaved test failed: {safe_error_text(exc, service='admin API')}"
        self._audit("dashboard.datasource.test_unsaved", config_id=str(body.get('config_id','')).strip())
        self._render()


    def _ds_status(self, config_id: str) -> None:
        if not self._is_owner() or self.admin_client is None: return
        try:
            st = self.admin_client.datasource_status(config_id)
            runs = self.admin_client.datasource_runs(config_id, limit=5)
            run_summary = [
                {
                    "status": r.get("status"),
                    "trigger_source": r.get("trigger_source") or r.get("trigger"),
                    "started_at": r.get("started_at"),
                    "finished_at": r.get("finished_at"),
                    "rows_fetched": r.get("rows_fetched"),
                    "records_loaded": r.get("records_loaded"),
                    "error_summary": str(r.get("error") or "")[:300],
                }
                for r in runs[:3]
            ]
            # New admin API shape is a flat `status` object; older fakes/tests may
            # still return nested `state`/`config` payloads.
            state = st.get("status") if isinstance(st.get("status"), dict) else st.get("state") or {}
            if not isinstance(state, dict):
                state = {}
            cfg = st.get("config") if isinstance(st.get("config"), dict) else {}
            enabled = st.get("enabled", cfg.get("enabled"))
            self._ds_notice = (
                f"Status {config_id}: kind={st.get('kind') or 'instance'} runnable={st.get('runnable', True)} "
                f"enabled={enabled} "
                f"last_test_ok={state.get('last_test_ok')} last_test_at={state.get('last_test_at')} "
                f"last_test_summary={str(state.get('last_test_summary') or '')[:300]} "
                f"last_run={state.get('last_run_at')} "
                f"last_error={str(state.get('last_error') or '')[:300]} "
                f"runs={run_summary}"
            )
        except Exception as exc:
            self._ds_notice = f"Status failed: {safe_error_text(exc, service='admin API')}"
        self._render()


    def _ds_delete(self, config_id: str) -> None:
        if not self._require_active_session(action="delete datasource"):
            return
        if not self._is_owner() or self.admin_client is None: return
        try:
            self.admin_client.delete_datasource(config_id)
            self._audit("dashboard.datasource.delete", config_id=config_id)
            self._ds_notice = f"Deleted {config_id}"
        except Exception as exc:
            self._ds_notice = f"Delete failed: {safe_error_text(exc, service='admin API')}"
        self._render()


    def _ds_save_credential(self, cred_id: str, name: str, kind: str, payload_raw: str) -> None:
        if self._credential_action_pending:
            return
        if not self._require_active_session(action="save credential"):
            return
        if not self._is_owner() or self.admin_client is None: return
        self._credential_action_pending = True
        try:
            payload = self._ds_parse_json("Credential payload", payload_raw, {})
            body = {"credential_id": cred_id.strip(), "name": name.strip() or cred_id.strip(), "kind": kind.strip() or "generic", "provider": "manual", "scope": None, "payload": payload}
            # create or rotate via PUT by id
            try:
                self.admin_client.create_credential(body)
            except Exception:
                self.admin_client.rotate_credential(body["credential_id"], body)
            self._audit("dashboard.credential.upsert", credential_id=body["credential_id"], kind=body["kind"])
            self._ds_notice = f"Saved credential {body['credential_id']} (value not shown)."
        except ValueError as exc:
            self._ds_notice = f"Credential save failed: {safe_error_text(exc, service='admin API')}"
        except Exception:
            # Admin errors may echo the credential payload; redact the summary.
            self._ds_notice = "Credential save failed; details were redacted."
        finally:
            self._credential_action_pending = False
        self._render()
