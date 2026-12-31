from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .errors import ConfigError, SecretResolutionError
from .models import (
    AuthConfig,
    ConnectorConfig,
    CredentialRef,
    CredentialSchema,
    CursorConfig,
    EndpointCapability,
    EndpointConfig,
    ProvenanceConfig,
    RequestConfig,
    ResponseConfig,
    RetryPolicy,
    SchemaMapping,
    SecretRef,
    SourceConfig,
    TransformConfig,
)
from .registry import (
    AUTH_TYPES,
    CANONICAL_TARGET_FIELDS,
    CONNECTOR_ENGINES,
    CONNECTOR_TYPES,
    CURSOR_TYPES,
    GENERIC_PULL_KINDS,
    RESPONSE_FORMATS,
    SECRET_PROVIDERS,
    TRANSFORM_TYPES,
)
from .secrets import parse_secret_ref

SUPPORTED_SUFFIXES = {".json", ".yaml", ".yml"}
PROTOCOLS = frozenset({"http", "https", "soap"})


def _load_raw(path: Path) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(
            f"could not read config file: {exc.__class__.__name__}", path=str(path)
        ) from exc

    suffix = path.suffix.lower()
    if suffix == ".json":
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ConfigError(f"invalid JSON: {exc.msg}", path=str(path)) from exc
    elif suffix in {".yaml", ".yml"}:
        try:
            import yaml  # type: ignore
        except Exception as exc:  # pragma: no cover - depends on optional dep
            raise ConfigError(
                "YAML config requires PyYAML to be installed (or use .json)",
                path=str(path),
            ) from exc
        try:
            data = yaml.safe_load(text)
        except Exception as exc:
            raise ConfigError(f"invalid YAML: {exc}", path=str(path)) from exc
    else:
        raise ConfigError(f"unsupported config extension {suffix!r}", path=str(path))

    if not isinstance(data, dict):
        raise ConfigError("config root must be an object/mapping", path=str(path))
    return data


def _expect_dict(value: Any, *, path: str, field: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ConfigError("must be an object/mapping", path=path, field=field)
    return value


def _expect_list(value: Any, *, path: str, field: str) -> list[Any]:
    if not isinstance(value, list):
        raise ConfigError("must be a list", path=path, field=field)
    return value


def _expect_str(value: Any, *, path: str, field: str, allow_empty: bool = False) -> str:
    if not isinstance(value, str) or (not allow_empty and not value.strip()):
        raise ConfigError("must be a non-empty string", path=path, field=field)
    return value.strip()


def _expect_bool(value: Any, *, path: str, field: str) -> bool:
    if not isinstance(value, bool):
        raise ConfigError("must be a boolean", path=path, field=field)
    return value


def _expect_int(value: Any, *, path: str, field: str, min_value: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError("must be an integer", path=path, field=field)
    if min_value is not None and value < min_value:
        raise ConfigError(f"must be >= {min_value}", path=path, field=field)
    return value


def _expect_number(value: Any, *, path: str, field: str, min_value: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError("must be a number", path=path, field=field)
    num = float(value)
    if min_value is not None and num < min_value:
        raise ConfigError(f"must be >= {min_value}", path=path, field=field)
    return num


def _optional_str(value: Any, *, path: str, field: str) -> str | None:
    if value is None:
        return None
    return _expect_str(value, path=path, field=field)


def _parse_string_map(value: Any, *, path: str, field: str) -> dict[str, str]:
    raw = _expect_dict(value, path=path, field=field)
    out: dict[str, str] = {}
    for k, v in raw.items():
        if not isinstance(k, str) or not k.strip():
            raise ConfigError("keys must be non-empty strings", path=path, field=field)
        out[k.strip()] = _expect_str(v, path=path, field=f"{field}.{k}")
    return out


def _parse_secret_ref(value: Any, *, path: str, field: str) -> SecretRef:
    try:
        ref = parse_secret_ref(value, field=field)
    except SecretResolutionError as exc:
        raise ConfigError(str(exc), path=path, field=field) from exc
    if ref.provider not in SECRET_PROVIDERS:
        raise ConfigError(
            f"unknown secret provider {ref.provider!r}; expected one of {sorted(SECRET_PROVIDERS)}",
            path=path,
            field=field,
        )
    # cred: refs are allowed as references to future encrypted credential store records.
    # They are validated structurally here but not resolved by read-only providers.
    return ref


def _parse_secret_map(value: Any, *, path: str, field: str) -> dict[str, SecretRef]:
    raw = _expect_dict(value, path=path, field=field)
    refs: dict[str, SecretRef] = {}
    for key, item in raw.items():
        if not isinstance(key, str) or not key.strip():
            raise ConfigError("keys must be non-empty strings", path=path, field=field)
        refs[key.strip()] = _parse_secret_ref(item, path=path, field=f"{field}.{key}")
    return refs


def _parse_retry(value: Any, *, path: str) -> RetryPolicy:
    if value is None:
        return RetryPolicy()
    raw = _expect_dict(value, path=path, field="endpoint.connector.retry")
    max_attempts = _expect_int(
        raw.get("max_attempts", 3),
        path=path,
        field="endpoint.connector.retry.max_attempts",
        min_value=0,
    )
    backoff_s = _expect_number(
        raw.get("backoff_s", 5.0),
        path=path,
        field="endpoint.connector.retry.backoff_s",
        min_value=0,
    )
    retry_on_raw = raw.get("retry_on", [429, 500, 502, 503, 504])
    retry_on_list = _expect_list(retry_on_raw, path=path, field="endpoint.connector.retry.retry_on")
    retry_on: list[int] = []
    for i, item in enumerate(retry_on_list):
        retry_on.append(
            _expect_int(
                item, path=path, field=f"endpoint.connector.retry.retry_on[{i}]", min_value=100
            )
        )
    return RetryPolicy(max_attempts=max_attempts, backoff_s=backoff_s, retry_on=tuple(retry_on))


def _parse_connector(raw: dict[str, Any], *, path: str) -> ConnectorConfig:
    conn = _expect_dict(raw.get("connector"), path=path, field="endpoint.connector")
    ctype = _expect_str(conn.get("type"), path=path, field="endpoint.connector.type")
    if ctype not in CONNECTOR_TYPES:
        raise ConfigError(
            f"unknown connector type {ctype!r}; expected one of {sorted(CONNECTOR_TYPES)}",
            path=path,
            field="endpoint.connector.type",
        )
    engine = _expect_str(conn.get("engine"), path=path, field="endpoint.connector.engine")
    allowed_engines = CONNECTOR_ENGINES.get(ctype, frozenset())
    if engine not in allowed_engines:
        raise ConfigError(
            "unsupported engine "
            f"{engine!r} for connector {ctype!r}; expected one of {sorted(allowed_engines)}",
            path=path,
            field="endpoint.connector.engine",
        )
    base_url = _optional_str(conn.get("base_url"), path=path, field="endpoint.connector.base_url")
    cpath = _optional_str(conn.get("path"), path=path, field="endpoint.connector.path")
    method = _expect_str(
        conn.get("method", "GET"), path=path, field="endpoint.connector.method"
    ).upper()
    timeout_s = _expect_number(
        conn.get("timeout_s", 60.0),
        path=path,
        field="endpoint.connector.timeout_s",
        min_value=0.001,
    )
    retry = _parse_retry(conn.get("retry"), path=path)
    options = conn.get("options", {})
    options = _expect_dict(options, path=path, field="endpoint.connector.options")
    if ctype in {"http_pull", "soap_wsdl"} and not base_url:
        raise ConfigError(
            "base_url is required for this connector type",
            path=path,
            field="endpoint.connector.base_url",
        )
    return ConnectorConfig(
        type=ctype,
        engine=engine,
        base_url=base_url,
        path=cpath,
        method=method,
        timeout_s=timeout_s,
        retry=retry,
        options=options,
    )


def _parse_credential_ref(value: Any, *, path: str, field: str) -> CredentialRef:
    raw = _expect_dict(value, path=path, field=field)
    kind = _expect_str(raw.get("kind"), path=path, field=f"{field}.kind")
    single = raw.get("ref")
    refs_raw = raw.get("refs", {})
    refs = _parse_secret_map(refs_raw, path=path, field=f"{field}.refs") if refs_raw else {}
    single_ref = (
        _parse_secret_ref(single, path=path, field=f"{field}.ref") if single is not None else None
    )
    if single_ref is None and not refs:
        raise ConfigError(
            "credential reference must include 'ref' or 'refs'", path=path, field=field
        )
    return CredentialRef(kind=kind, ref=single_ref, refs=refs)


def _parse_credential_schema(value: Any, *, path: str, require_non_empty: bool = False) -> CredentialSchema | None:
    if value is None:
        return None
    raw = _expect_dict(value, path=path, field="endpoint.credential_schema")
    ctype = _expect_str(raw.get("type"), path=path, field="endpoint.credential_schema.type")
    required_raw = raw.get("required_fields", [])
    required_list = _expect_list(required_raw, path=path, field="endpoint.credential_schema.required_fields")
    required: list[str] = []
    for i, item in enumerate(required_list):
        name = _expect_str(item, path=path, field=f"endpoint.credential_schema.required_fields[{i}]")
        if name in required:
            raise ConfigError(f"duplicate required field {name!r}", path=path, field="endpoint.credential_schema.required_fields")
        required.append(name)
    if require_non_empty and not required:
        raise ConfigError("must declare at least one required field", path=path, field="endpoint.credential_schema.required_fields")
    allow_secret_refs = _expect_bool(
        raw.get("allow_secret_refs", True),
        path=path,
        field="endpoint.credential_schema.allow_secret_refs",
    )
    notes = _optional_str(raw.get("notes"), path=path, field="endpoint.credential_schema.notes")
    return CredentialSchema(
        type=ctype,
        required_fields=tuple(required),
        allow_secret_refs=allow_secret_refs,
        notes=notes,
    )


def _parse_auth(raw: dict[str, Any], *, path: str, credential_schema: CredentialSchema | None, require_runtime: bool = True) -> AuthConfig:
    auth = _expect_dict(raw.get("auth"), path=path, field="endpoint.auth")
    atype = _expect_str(auth.get("type"), path=path, field="endpoint.auth.type")
    if atype not in AUTH_TYPES:
        raise ConfigError(
            f"unknown auth type {atype!r}; expected one of {sorted(AUTH_TYPES)}",
            path=path,
            field="endpoint.auth.type",
        )

    credential = None
    if "credential_ref" in auth and auth["credential_ref"] is not None:
        credential = _parse_credential_ref(
            auth["credential_ref"], path=path, field="endpoint.auth.credential_ref"
        )

    def maybe_ref(key: str) -> SecretRef | None:
        if key not in auth or auth[key] is None:
            return None
        return _parse_secret_ref(auth[key], path=path, field=f"endpoint.auth.{key}")

    username = maybe_ref("username")
    password = maybe_ref("password")
    token = maybe_ref("token")
    args = (
        _parse_secret_map(auth.get("args", {}), path=path, field="endpoint.auth.args")
        if auth.get("args")
        else {}
    )
    params = _expect_dict(auth.get("params", {}), path=path, field="endpoint.auth.params")

    if credential_schema is not None and credential_schema.type != atype:
        raise ConfigError(
            f"credential_schema.type {credential_schema.type!r} must match endpoint.auth.type {atype!r}",
            path=path,
            field="endpoint.credential_schema.type",
        )

    if require_runtime:
        if atype == "basic":
            has_parts = username is not None and password is not None
            has_cred = credential is not None
            if not (has_parts or has_cred):
                raise ConfigError(
                    "basic auth requires username+password secret refs or credential_ref",
                    path=path,
                    field="endpoint.auth",
                )
        elif atype in {"bearer", "header_api_key", "query_api_key"}:
            if token is None and credential is None:
                raise ConfigError(
                    f"{atype} auth requires token secret ref or credential_ref",
                    path=path,
                    field="endpoint.auth.token",
                )
        elif atype == "soap_args":
            if not args and credential is None:
                raise ConfigError(
                    "soap_args auth requires endpoint.auth.args secret refs or credential_ref",
                    path=path,
                    field="endpoint.auth.args",
                )
        elif atype == "none":
            pass

        if credential_schema is not None:
            for field_name in credential_schema.required_fields:
                if field_name == "username" and username is None and not (credential and (credential.ref or "username" in credential.refs)):
                    raise ConfigError(f"credential_schema requires {field_name!r}", path=path, field="endpoint.auth.username")
                if field_name == "password" and password is None and not (credential and (credential.ref or "password" in credential.refs)):
                    raise ConfigError(f"credential_schema requires {field_name!r}", path=path, field="endpoint.auth.password")
                if field_name == "token" and token is None and not (credential and (credential.ref or "token" in credential.refs)):
                    raise ConfigError(f"credential_schema requires {field_name!r}", path=path, field="endpoint.auth.token")
                if field_name not in {"username", "password", "token"}:
                    if field_name not in args and not (credential and (credential.ref or field_name in credential.refs)):
                        raise ConfigError(f"credential_schema requires {field_name!r}", path=path, field=f"endpoint.auth.args.{field_name}")
    else:
        # Template mode: define auth shape/requirements, but do not require secret refs/bindings.
        if credential_schema is None and atype != "none":
            raise ConfigError(
                "template datasource requires endpoint.credential_schema for non-none auth (or use auth.type='none')",
                path=path,
                field="endpoint.credential_schema",
            )
        if credential_schema is not None and atype != "none" and not credential_schema.required_fields:
            raise ConfigError(
                "template datasource credential_schema.required_fields must declare at least one field for non-none auth",
                path=path,
                field="endpoint.credential_schema.required_fields",
            )

    return AuthConfig(
        type=atype,
        credential=credential,
        username=username,
        password=password,
        token=token,
        args=args,
        params=params,
    )


def _parse_cursor(raw: dict[str, Any], *, path: str) -> CursorConfig:
    cursor = raw.get("cursor", {})
    if cursor is None:
        return CursorConfig()
    cursor = _expect_dict(cursor, path=path, field="endpoint.cursor")
    ctype = _expect_str(cursor.get("type", "none"), path=path, field="endpoint.cursor.type")
    if ctype not in CURSOR_TYPES:
        raise ConfigError(
            f"unknown cursor type {ctype!r}; expected one of {sorted(CURSOR_TYPES)}",
            path=path,
            field="endpoint.cursor.type",
        )
    key = _optional_str(cursor.get("key"), path=path, field="endpoint.cursor.key")
    params = {k: v for k, v in cursor.items() if k not in {"type", "key"}}
    return CursorConfig(type=ctype, key=key, params=params)


def _parse_jsonish(value: Any, *, path: str, field: str) -> Any:
    """Validate a JSON-serializable config value (dict/list/scalar/null)."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            if not isinstance(k, str):
                raise ConfigError("object keys must be strings", path=path, field=field)
            out[k] = _parse_jsonish(v, path=path, field=f"{field}.{k}")
        return out
    if isinstance(value, list):
        return [_parse_jsonish(v, path=path, field=f"{field}[{i}]") for i, v in enumerate(value)]
    # YAML may produce dates/timestamps; allow them as strings only when explicitly represented? No - keep strict.
    raise ConfigError("must be a JSON-compatible value (object/list/string/number/bool/null)", path=path, field=field)


def _parse_request(raw: dict[str, Any], *, path: str) -> RequestConfig:
    req = raw.get("request", {})
    if req is None:
        return RequestConfig()
    req = _expect_dict(req, path=path, field="endpoint.request")
    params = _expect_dict(req.get("params", {}), path=path, field="endpoint.request.params")
    headers = _expect_dict(req.get("headers", {}), path=path, field="endpoint.request.headers")
    body_raw = req.get("body", {})
    if body_raw is None:
        body: Any = {}
    elif isinstance(body_raw, (dict, list)):
        body = _parse_jsonish(body_raw, path=path, field="endpoint.request.body")
    else:
        raise ConfigError("must be an object/mapping or list", path=path, field="endpoint.request.body")
    operation = _optional_str(req.get("operation"), path=path, field="endpoint.request.operation")
    args = _expect_dict(req.get("args", {}), path=path, field="endpoint.request.args")
    return RequestConfig(params=params, headers=headers, body=body, operation=operation, args=args)


def _parse_response(raw: dict[str, Any], *, path: str) -> ResponseConfig:
    resp = raw.get("response", {})
    if resp is None:
        return ResponseConfig(format="json")
    resp = _expect_dict(resp, path=path, field="endpoint.response")
    fmt = _expect_str(resp.get("format", "json"), path=path, field="endpoint.response.format")
    if fmt not in RESPONSE_FORMATS:
        raise ConfigError(
            f"unknown response format {fmt!r}; expected one of {sorted(RESPONSE_FORMATS)}",
            path=path,
            field="endpoint.response.format",
        )
    expect = _expect_dict(resp.get("expect", {}), path=path, field="endpoint.response.expect")
    return ResponseConfig(format=fmt, expect=expect)


def _parse_capabilities(raw: dict[str, Any], *, path: str) -> tuple[EndpointCapability, ...]:
    caps_raw = raw.get("capabilities", [])
    if caps_raw is None:
        return ()
    caps_list = _expect_list(caps_raw, path=path, field="endpoint.capabilities")
    caps: list[EndpointCapability] = []
    seen: set[str] = set()
    for i, item in enumerate(caps_list):
        item_raw = _expect_dict(item, path=path, field=f"endpoint.capabilities[{i}]")
        field = f"endpoint.capabilities[{i}]"
        cid = _expect_str(item_raw.get("id"), path=path, field=f"{field}.id")
        if cid in seen:
            raise ConfigError(f"duplicate capability id {cid!r}", path=path, field=f"{field}.id")
        seen.add(cid)
        kind = _expect_str(item_raw.get("kind"), path=path, field=f"{field}.kind")
        if kind not in GENERIC_PULL_KINDS:
            raise ConfigError(
                f"unknown capability kind {kind!r}; expected one of {sorted(GENERIC_PULL_KINDS)}",
                path=path,
                field=f"{field}.kind",
            )
        method = _optional_str(item_raw.get("method"), path=path, field=f"{field}.method")
        if method is not None:
            method = method.upper()
        caps.append(
            EndpointCapability(
                id=cid,
                kind=kind,
                description=_optional_str(item_raw.get("description"), path=path, field=f"{field}.description"),
                operation=_optional_str(item_raw.get("operation"), path=path, field=f"{field}.operation"),
                method=method,
                path=_optional_str(item_raw.get("path"), path=path, field=f"{field}.path"),
                params_schema=_expect_dict(item_raw.get("params_schema", {}), path=path, field=f"{field}.params_schema"),
                request_defaults=_expect_dict(item_raw.get("request_defaults", {}), path=path, field=f"{field}.request_defaults"),
                response_schema=_optional_str(item_raw.get("response_schema"), path=path, field=f"{field}.response_schema"),
                cadence=_expect_dict(item_raw.get("cadence", {}), path=path, field=f"{field}.cadence"),
                constraints=_expect_dict(item_raw.get("constraints", {}), path=path, field=f"{field}.constraints"),
                side_effects=_expect_bool(item_raw.get("side_effects", False), path=path, field=f"{field}.side_effects"),
                replayable=_expect_bool(item_raw.get("replayable", True), path=path, field=f"{field}.replayable"),
                enabled=_expect_bool(item_raw.get("enabled", True), path=path, field=f"{field}.enabled"),
            )
        )
    return tuple(caps)


def _parse_provenance(raw: dict[str, Any], *, path: str) -> ProvenanceConfig:
    prov = _expect_dict(raw.get("provenance"), path=path, field="endpoint.provenance")
    source_type = _expect_str(
        prov.get("source_type"), path=path, field="endpoint.provenance.source_type"
    )
    allowed = {
        "instrument_continuous",
        "instrument_discrete",
        "direct_observation",
        "automated_sampler",
        "lab_order",
        "vendor_cloud",
    }
    if source_type not in allowed:
        raise ConfigError(
            f"unknown source_type {source_type!r}; expected one of {sorted(allowed)}",
            path=path,
            field="endpoint.provenance.source_type",
        )
    location_code = _optional_str(
        prov.get("location_code"), path=path, field="endpoint.provenance.location_code"
    )
    default_timezone = _expect_str(
        prov.get("default_timezone", "America/New_York"),
        path=path,
        field="endpoint.provenance.default_timezone",
    )
    extra = {
        k: v
        for k, v in prov.items()
        if k not in {"source_type", "location_code", "default_timezone"}
    }
    return ProvenanceConfig(
        source_type=source_type,
        location_code=location_code,
        default_timezone=default_timezone,
        extra=extra,
    )



INSTANCE_FORM_FIELD_TYPES = frozenset({"text", "textarea", "select", "boolean", "tags", "secret_ref", "integer", "number"})
INSTANCE_FORM_TARGET_KINDS = frozenset({"source", "binding", "override", "metadata"})


def _parse_instance_form(raw: Any, *, path: str, kind: str, auth: AuthConfig | None, credential_schema: CredentialSchema | None, require_for_template: bool = False) -> dict[str, Any] | None:
    """Validate machine-readable template instance-form schema.

    Stored under source.metadata.instance_form (or top-level metadata.instance_form)
    so it is carried by existing config store/API without schema migration.
    """
    if raw is None:
        if kind == "template" and require_for_template:
            raise ConfigError(
                "template datasource must declare metadata.instance_form required fields for instance creation",
                path=path,
                field="source.metadata.instance_form",
            )
        return None
    form = _expect_dict(raw, path=path, field="source.metadata.instance_form")
    fields_raw = _expect_list(form.get("fields"), path=path, field="source.metadata.instance_form.fields")
    if not fields_raw:
        raise ConfigError("must declare at least one field", path=path, field="source.metadata.instance_form.fields")
    seen: set[str] = set()
    binding_fields: set[str] = set()
    required_targets: set[tuple[str, str]] = set()
    for i, item in enumerate(fields_raw):
        fpath = f"source.metadata.instance_form.fields[{i}]"
        item_raw = _expect_dict(item, path=path, field=fpath)
        key = _expect_str(item_raw.get("key"), path=path, field=f"{fpath}.key")
        if key in seen:
            raise ConfigError(f"duplicate instance form field key {key!r}", path=path, field=f"{fpath}.key")
        seen.add(key)
        _expect_str(item_raw.get("label", key), path=path, field=f"{fpath}.label")
        required = _expect_bool(item_raw.get("required", True), path=path, field=f"{fpath}.required")
        ftype = _expect_str(item_raw.get("type", "text"), path=path, field=f"{fpath}.type")
        if ftype not in INSTANCE_FORM_FIELD_TYPES:
            raise ConfigError(
                f"unknown instance form field type {ftype!r}; expected one of {sorted(INSTANCE_FORM_FIELD_TYPES)}",
                path=path,
                field=f"{fpath}.type",
            )
        target = _expect_dict(item_raw.get("target"), path=path, field=f"{fpath}.target")
        tkind = _expect_str(target.get("kind"), path=path, field=f"{fpath}.target.kind")
        if tkind not in INSTANCE_FORM_TARGET_KINDS:
            raise ConfigError(
                f"unknown instance form target kind {tkind!r}; expected one of {sorted(INSTANCE_FORM_TARGET_KINDS)}",
                path=path,
                field=f"{fpath}.target.kind",
            )
        tpath = _expect_str(target.get("path"), path=path, field=f"{fpath}.target.path")
        if tkind == "binding":
            if not tpath.strip():
                raise ConfigError("binding target.path must not be empty", path=path, field=f"{fpath}.target.path")
            binding_fields.add(tpath)
            if ftype != "secret_ref":
                raise ConfigError("credential binding fields must use type 'secret_ref'", path=path, field=f"{fpath}.type")
        if tkind == "override":
            # Keep overrides scoped to safe mutable areas; prevents template replacement via form.
            allowed_prefixes = ("endpoint.connector.base_url", "endpoint.connector.path", "endpoint.request.", "endpoint.provenance.", "endpoint.cursor.", "transform.options.", "metadata.")
            if not any(tpath == pfx.rstrip('.') or tpath.startswith(pfx) for pfx in allowed_prefixes):
                raise ConfigError(
                    "override target.path must be within endpoint.connector.base_url/path, endpoint.request/provenance/cursor, transform.options, or metadata",
                    path=path,
                    field=f"{fpath}.target.path",
                )
        if tkind == "source":
            allowed_source = {"config_id", "name", "enabled", "tags", "description", "owner"}
            if tpath not in allowed_source:
                raise ConfigError(
                    f"unsupported source target.path {tpath!r}; expected one of {sorted(allowed_source)}",
                    path=path,
                    field=f"{fpath}.target.path",
                )
        if required:
            required_targets.add((tkind, tpath))

    # Credential schema coverage.
    if credential_schema is not None and auth is not None and auth.type != "none":
        for req in credential_schema.required_fields:
            if req not in binding_fields:
                raise ConfigError(
                    f"instance_form must include required credential binding field for credential_schema.required_fields[{req!r}]",
                    path=path,
                    field="source.metadata.instance_form.fields",
                )
        # no extra required undeclared credential fields; extras allowed only if not marked as schema-required.
    # Ensure core identity fields are present for templates.
    for required_key, aliases in (("config_id", {"config_id", "id"}), ("name", {"name"})):
        if not any(
            (f.get("target") or {}).get("kind") == "source"
            and (f.get("target") or {}).get("path") in aliases
            and f.get("required", True)
            for f in form.get("fields", [])
            if isinstance(f, dict)
        ):
            raise ConfigError(
                f"instance_form must include required source field {required_key!r}",
                path=path,
                field="source.metadata.instance_form.fields",
            )
    return form


def _validate_instance_required_fields(resolved_raw: dict[str, Any], *, path: str, template_raw: dict[str, Any]) -> None:
    """Enforce template-declared required instance fields on resolved instance config."""
    tpl_source = ((template_raw or {}).get("source") or {})
    tpl_meta = tpl_source.get("metadata") if isinstance(tpl_source.get("metadata"), dict) else {}
    form = tpl_meta.get("instance_form")
    if not isinstance(form, dict):
        return
    fields = form.get("fields")
    if not isinstance(fields, list):
        return
    src = (resolved_raw.get("source") or {}) if isinstance(resolved_raw.get("source"), dict) else {}
    endpoint = (resolved_raw.get("endpoint") or {}) if isinstance(resolved_raw.get("endpoint"), dict) else {}
    bindings = src.get("instance_bindings") if isinstance(src.get("instance_bindings"), dict) else {}
    overrides = src.get("instance_overrides") if isinstance(src.get("instance_overrides"), dict) else {}

    def has_override_path(root: dict[str, Any], dotted: str) -> bool:
        cur: Any = root
        for part in dotted.split('.'):
            if not isinstance(cur, dict) or part not in cur:
                return False
            cur = cur[part]
        if cur is None:
            return False
        if isinstance(cur, str) and not cur.strip():
            return False
        return True

    for i, item in enumerate(fields):
        if not isinstance(item, dict) or not item.get("required", True):
            continue
        key = str(item.get("key") or f"fields[{i}]")
        target = item.get("target") if isinstance(item.get("target"), dict) else {}
        tkind = str(target.get("kind") or "")
        tpath = str(target.get("path") or "")
        ok = True
        if tkind == "source":
            # Accept config_id as alias for source.id (API naming vs internal config naming).
            lookup = "id" if tpath == "config_id" else tpath
            val = src.get(lookup)
            if val is None and tpath == "id":
                val = src.get("config_id")
            ok = val is not None and (not isinstance(val, str) or bool(val.strip()))
            if tpath == "tags" and isinstance(val, dict):
                ok = True  # tags may be empty only if not required; required handled by value check below
        elif tkind == "binding":
            val = bindings.get(tpath)
            ok = isinstance(val, str) and bool(val.strip())
        elif tkind == "override":
            # check merged endpoint/transform/metadata depending on path root
            root_name = tpath.split('.', 1)[0]
            if root_name == 'endpoint':
                ok = has_override_path({"endpoint": endpoint}, tpath)
            elif root_name == 'transform':
                ok = has_override_path({"transform": resolved_raw.get("transform") or {}}, tpath)
            elif root_name == 'metadata':
                ok = has_override_path({"metadata": resolved_raw.get("metadata") or {}}, tpath)
            else:
                ok = has_override_path(overrides, tpath)
        elif tkind == "metadata":
            meta = resolved_raw.get("metadata") if isinstance(resolved_raw.get("metadata"), dict) else {}
            ok = has_override_path(meta, tpath)
        else:
            ok = False
        if not ok:
            raise ConfigError(
                f"missing required instance field {key!r} (target {tkind}:{tpath}) declared by template",
                path=path,
                field=f"instance.{key}",
            )
def _parse_endpoint(raw: dict[str, Any], *, path: str, version: int, require_runtime_auth: bool = True) -> EndpointConfig:
    endpoint = _expect_dict(raw.get("endpoint"), path=path, field="endpoint")
    connector = _parse_connector(endpoint, path=path)
    is_template = not require_runtime_auth
    credential_schema = _parse_credential_schema(
        endpoint.get("credential_schema"), path=path, require_non_empty=(is_template and str(endpoint.get("auth", {}).get("type", "none")) != "none")
    )
    auth = _parse_auth(endpoint, path=path, credential_schema=credential_schema, require_runtime=require_runtime_auth)
    request = _parse_request(endpoint, path=path)
    response = _parse_response(endpoint, path=path)
    cursor = _parse_cursor(endpoint, path=path)
    provenance = _parse_provenance(endpoint, path=path)
    api_name = _optional_str(endpoint.get("api_name"), path=path, field="endpoint.api_name")
    protocol = _optional_str(endpoint.get("protocol"), path=path, field="endpoint.protocol")
    if protocol is not None:
        protocol = protocol.lower()
        if protocol not in PROTOCOLS:
            raise ConfigError(
                f"unknown protocol {protocol!r}; expected one of {sorted(PROTOCOLS)}",
                path=path,
                field="endpoint.protocol",
            )
    capabilities = _parse_capabilities(endpoint, path=path)

    # Cross-field validation.
    if connector.type == "http_pull" and response.format not in {"csv", "json", "xml"}:
        raise ConfigError(
            "http_pull connector expects csv/json/xml response format",
            path=path,
            field="endpoint.response.format",
        )
    if connector.type == "soap_wsdl":
        if response.format not in {"xml", "soap_datatable"}:
            raise ConfigError(
                "soap_wsdl connector expects xml/soap_datatable response format",
                path=path,
                field="endpoint.response.format",
            )
        if not request.operation and not any(c.operation for c in capabilities):
            raise ConfigError(
                "soap_wsdl request.operation is required (or declare capability.operation)",
                path=path,
                field="endpoint.request.operation",
            )

    body_non_empty = not (
        request.body is None
        or (isinstance(request.body, dict) and len(request.body) == 0)
        or (isinstance(request.body, list) and len(request.body) == 0)
    )
    if body_non_empty and connector.type != "http_pull":
        raise ConfigError(
            "endpoint.request.body is currently supported only for http_pull connectors",
            path=path,
            field="endpoint.request.body",
        )
    if body_non_empty and connector.type == "http_pull" and connector.method.upper() not in {"POST", "PUT", "PATCH", "DELETE"}:
        raise ConfigError(
            "endpoint.request.body requires an HTTP method that supports a request body (POST/PUT/PATCH/DELETE)",
            path=path,
            field="endpoint.connector.method",
        )

    if version >= 2:
        if not api_name:
            raise ConfigError("endpoint.api_name is required for v2 configs", path=path, field="endpoint.api_name")
        if not protocol:
            raise ConfigError("endpoint.protocol is required for v2 configs", path=path, field="endpoint.protocol")

    return EndpointConfig(
        connector=connector,
        auth=auth,
        request=request,
        response=response,
        cursor=cursor,
        provenance=provenance,
        api_name=api_name,
        protocol=protocol,
        capabilities=capabilities,
        credential_schema=credential_schema,
    )


def _parse_mappings(raw: dict[str, Any], *, path: str, version: int) -> tuple[SchemaMapping, ...]:
    mappings_raw = raw.get("mappings", [])
    if mappings_raw is None:
        mappings_raw = []
    if not isinstance(mappings_raw, list):
        raise ConfigError("must be a list", path=path, field="transform.mappings")
    mappings: list[SchemaMapping] = []
    for i, item in enumerate(mappings_raw):
        field = f"transform.mappings[{i}]"
        item_raw = _expect_dict(item, path=path, field=field)
        target = _expect_str(item_raw.get("target"), path=path, field=f"{field}.target")
        if target not in CANONICAL_TARGET_FIELDS:
            raise ConfigError(
                f"unknown canonical target {target!r}; expected one of {sorted(CANONICAL_TARGET_FIELDS)}",
                path=path,
                field=f"{field}.target",
            )
        source_raw = item_raw.get("source", {})
        if source_raw is None:
            source_raw = {}
        if isinstance(source_raw, str):
            source = {"field": source_raw}
        else:
            source = _expect_dict(source_raw, path=path, field=f"{field}.source")
        has_source = bool(source)
        has_const = "const" in item_raw
        if not has_source and not has_const:
            raise ConfigError("mapping must define source or const", path=path, field=field)
        mappings.append(
            SchemaMapping(
                target=target,
                source=source,
                const=item_raw.get("const"),
                transform=_optional_str(item_raw.get("transform"), path=path, field=f"{field}.transform"),
                type=_optional_str(item_raw.get("type"), path=path, field=f"{field}.type"),
                unit=_optional_str(item_raw.get("unit"), path=path, field=f"{field}.unit"),
                parameter=_optional_str(item_raw.get("parameter"), path=path, field=f"{field}.parameter"),
                timezone=_optional_str(item_raw.get("timezone"), path=path, field=f"{field}.timezone"),
                required=_expect_bool(item_raw.get("required", False), path=path, field=f"{field}.required"),
                description=_optional_str(item_raw.get("description"), path=path, field=f"{field}.description"),
            )
        )
    if version >= 2 and not mappings:
        raise ConfigError("transform.mappings is required for v2 configs", path=path, field="transform.mappings")
    return tuple(mappings)


def _parse_transform(raw: dict[str, Any], *, path: str, version: int, require_runtime: bool = True) -> TransformConfig:
    transform = _expect_dict(raw.get("transform"), path=path, field="transform")
    ttype = _expect_str(transform.get("type"), path=path, field="transform.type")
    if ttype not in TRANSFORM_TYPES:
        raise ConfigError(
            f"unknown transform type {ttype!r}; expected one of {sorted(TRANSFORM_TYPES)}",
            path=path,
            field="transform.type",
        )
    input_cfg = _expect_dict(transform.get("input", {}), path=path, field="transform.input")
    identity = _expect_dict(transform.get("identity", {}), path=path, field="transform.identity")
    target = _expect_dict(transform.get("target", {}), path=path, field="transform.target")
    fields = transform.get("fields", [])
    fields = _expect_list(fields, path=path, field="transform.fields")
    normalized_fields: list[dict[str, Any]] = []
    for i, item in enumerate(fields):
        normalized_fields.append(_expect_dict(item, path=path, field=f"transform.fields[{i}]"))
    options = _expect_dict(transform.get("options", {}), path=path, field="transform.options")
    input_schema = _optional_str(transform.get("input_schema"), path=path, field="transform.input_schema")
    mappings = _parse_mappings(transform, path=path, version=version)

    if not target.get("kind"):
        raise ConfigError(
            "transform.target.kind is required", path=path, field="transform.target.kind"
        )
    if require_runtime and not identity:
        raise ConfigError(
            "transform.identity must define key templates", path=path, field="transform.identity"
        )
    if require_runtime and version >= 2 and not input_schema:
        raise ConfigError("transform.input_schema is required for v2 configs", path=path, field="transform.input_schema")

    # v2 mapping sanity: require core observation fields when target is observation_result
    if version >= 2 and str(target.get("kind")) == "observation_result":
        mapped = {m.target for m in mappings}
        required = {"observed_at", "location_code", "parameter", "unit", "value"}
        missing = sorted(required - mapped)
        if missing:
            raise ConfigError(
                f"observation_result mappings missing required targets: {missing}",
                path=path,
                field="transform.mappings",
            )

    return TransformConfig(
        type=ttype,
        input=input_cfg,
        identity=identity,
        target=target,
        fields=normalized_fields,
        options=options,
        input_schema=input_schema,
        mappings=mappings,
    )


def _deep_merge(base: Any, overlay: Any) -> Any:
    if isinstance(base, dict) and isinstance(overlay, dict):
        out = dict(base)
        for k, v in overlay.items():
            out[k] = _deep_merge(out[k], v) if k in out else v
        return out
    return overlay


def _normalize_source_dict(raw: dict[str, Any], *, path: str) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ConfigError("config root must be an object/mapping", path=path)
    normalized = dict(raw)
    source = dict(_expect_dict(normalized.get("source"), path=path, field="source"))
    kind = _expect_str(source.get("kind", "instance"), path=path, field="source.kind")
    if kind not in {"template", "instance"}:
        raise ConfigError("source.kind must be 'template' or 'instance'", path=path, field="source.kind")
    template_id = _optional_str(source.get("template_id"), path=path, field="source.template_id")
    if kind == "template" and template_id is not None:
        raise ConfigError("template config must not define source.template_id", path=path, field="source.template_id")
    source["kind"] = kind
    source["template_id"] = template_id
    # Accept bindings/overrides either under source.* or top-level (DB/API shapes).
    bindings = source.get("instance_bindings", normalized.get("instance_bindings", {}))
    overrides = source.get("instance_overrides", normalized.get("instance_overrides", {}))
    source["instance_bindings"] = _expect_dict(bindings, path=path, field="source.instance_bindings")
    source["instance_overrides"] = _expect_dict(overrides, path=path, field="source.instance_overrides")
    normalized["source"] = source
    # keep top-level copies normalized too (harmless; helps callers)
    normalized["instance_bindings"] = source["instance_bindings"]
    normalized["instance_overrides"] = source["instance_overrides"]
    return normalized


def resolve_source_config(raw: dict[str, Any], *, path: str = "<memory>", template: dict[str, Any] | None = None) -> dict[str, Any]:
    """Resolve a template/instance config into an effective runnable config dict.

    Templates are returned normalized (not runnable). Instances are merged as:
    template base + instance overrides + instance explicit endpoint/transform/metadata + instance bindings.
    """
    normalized = _normalize_source_dict(raw, path=path)
    source = dict(_expect_dict(normalized.get("source"), path=path, field="source"))
    kind = source.get("kind", "instance")
    template_id = source.get("template_id")
    if kind == "template":
        return normalized
    if not template_id:
        return normalized
    if template is None:
        raise ConfigError(
            f"instance references template_id {template_id!r} but no template was provided for resolution",
            path=path,
            field="source.template_id",
        )
    tpl = _normalize_source_dict(template, path=f"db:{template_id}")
    tpl_source = dict(_expect_dict(tpl.get("source"), path=path, field="template.source"))
    if tpl_source.get("kind") != "template":
        raise ConfigError("referenced config is not a template", path=path, field="source.template_id")
    if not bool(tpl_source.get("enabled", True)):
        raise ConfigError("referenced datasource template is disabled", path=path, field="source.template_id")
    tpl_id = str(tpl_source.get("id"))
    if tpl_id != template_id:
        raise ConfigError(
            f"template_id {template_id!r} does not match resolved template {tpl_id!r}",
            path=path,
            field="source.template_id",
        )

    merged = dict(tpl)
    overrides = source.get("instance_overrides") if isinstance(source.get("instance_overrides"), dict) else {}
    for key in ("endpoint", "transform", "metadata"):
        base_val = merged.get(key, {}) if isinstance(merged.get(key), dict) else {}
        ov = overrides.get(key)
        if isinstance(ov, dict):
            base_val = _deep_merge(base_val, ov)
        inst_val = normalized.get(key)
        if isinstance(inst_val, dict) and inst_val:
            # explicit instance config wins over template defaults/overrides for same keys
            base_val = _deep_merge(base_val, inst_val)
        merged[key] = base_val

    merged_source = dict(tpl_source)
    for k in ("id", "name", "enabled", "description", "api_name", "owner"):
        if source.get(k) is not None:
            merged_source[k] = source[k]
    # merge maps
    if isinstance(tpl_source.get("tags"), dict) or isinstance(source.get("tags"), dict):
        merged_source["tags"] = {**(tpl_source.get("tags") or {}), **(source.get("tags") or {})}
    if isinstance(tpl_source.get("metadata"), dict) or isinstance(source.get("metadata"), dict):
        merged_source["metadata"] = _deep_merge(tpl_source.get("metadata") or {}, source.get("metadata") or {})
    merged_source["kind"] = "instance"
    merged_source["template_id"] = template_id
    merged_source["instance_bindings"] = source.get("instance_bindings") or {}
    merged_source["instance_overrides"] = source.get("instance_overrides") or {}
    merged["source"] = merged_source

    # Apply instance credential bindings into endpoint.auth.
    bindings = source.get("instance_bindings") if isinstance(source.get("instance_bindings"), dict) else {}
    endpoint = dict(_expect_dict(merged.get("endpoint"), path=path, field="endpoint"))
    auth = dict(_expect_dict(endpoint.get("auth"), path=path, field="endpoint.auth"))
    if isinstance(bindings.get("auth"), dict):
        auth = _deep_merge(auth, bindings["auth"])
    for k in ("credential_ref", "username", "password", "token"):
        if k in bindings and bindings[k] is not None:
            auth[k] = bindings[k]
    # Explicit args map.
    args0 = auth.get("args") if isinstance(auth.get("args"), dict) else {}
    if isinstance(bindings.get("args"), dict):
        args0 = _deep_merge(args0, bindings["args"])
    # Convenience: top-level binding keys other than reserved names are treated as auth args
    # (supports soap_args credential fields declared by credential_schema/instance_form).
    reserved = {"auth", "args", "credential_ref", "username", "password", "token"}
    for k, v in bindings.items():
        if k in reserved or v is None:
            continue
        if isinstance(k, str) and k:
            args0[k] = v
    if args0:
        auth["args"] = args0
    endpoint["auth"] = auth
    merged["endpoint"] = endpoint
    return _normalize_source_dict(merged, path=path)


def parse_source_config(raw: dict[str, Any], *, path: str = "<memory>", template: dict[str, Any] | None = None, require_runnable: bool = False) -> SourceConfig:
    resolved = resolve_source_config(raw, path=path, template=template)
    raw = resolved
    version = raw.get("version", 1)
    version = _expect_int(version, path=path, field="version", min_value=1)
    if version not in {1, 2}:
        raise ConfigError("unsupported config version (expected 1 or 2)", path=path, field="version")

    source_raw = raw.get("source")
    source = _expect_dict(source_raw, path=path, field="source")
    kind = _expect_str(source.get("kind", "instance"), path=path, field="source.kind")
    if require_runnable and kind != "instance":
        raise ConfigError("datasource template is not runnable; create an instance from the template", path=path, field="source.kind")
    template_id = _optional_str(source.get("template_id"), path=path, field="source.template_id")
    instance_bindings = _expect_dict(source.get("instance_bindings", {}), path=path, field="source.instance_bindings")
    instance_overrides = _expect_dict(source.get("instance_overrides", {}), path=path, field="source.instance_overrides")
    source_id = _expect_str(source.get("id"), path=path, field="source.id")
    name = _expect_str(source.get("name", source_id), path=path, field="source.name")
    enabled = _expect_bool(source.get("enabled", True), path=path, field="source.enabled")
    description = _optional_str(source.get("description"), path=path, field="source.description")
    api_name = _optional_str(source.get("api_name"), path=path, field="source.api_name")
    owner = _optional_str(source.get("owner"), path=path, field="source.owner")
    tags = _parse_string_map(source.get("tags", {}), path=path, field="source.tags") if source.get("tags") is not None else {}
    metadata = _expect_dict(source.get("metadata", {}), path=path, field="source.metadata")

    endpoint = _parse_endpoint(raw, path=path, version=version, require_runtime_auth=(kind == "instance"))
    transform = _parse_transform(raw, path=path, version=version, require_runtime=(kind == "instance"))

    # Template-driven required field schema for instance creation/binding UX.
    require_instance_form = kind == "template" and (
        bool((source.get("metadata") or {}).get("require_instance_form")) if isinstance(source.get("metadata"), dict) else False
        or str(source.get("id") or "").startswith("tpl-")
    )
    instance_form = _parse_instance_form(
        (source.get("metadata") or {}).get("instance_form") if isinstance(source.get("metadata"), dict) else None,
        path=path,
        kind=kind,
        auth=endpoint.auth,
        credential_schema=endpoint.credential_schema,
        require_for_template=require_instance_form,
    )
    if instance_form is not None and isinstance(source.get("metadata"), dict):
        source["metadata"]["instance_form"] = instance_form
        metadata["instance_form"] = instance_form

    # Enforce required fields for instances created from a template.
    if kind == "instance" and template_id and template is not None:
        _validate_instance_required_fields(resolved, path=path, template_raw=template)

    # Light cross-checks between endpoint and transform.
    if (
        endpoint.connector.type == "http_pull"
        and endpoint.response.format == "csv"
        and transform.type not in {"mace_webcomm_csv", "tabular_mapping"}
    ):
        raise ConfigError(
            "csv http_pull sources currently require transform.type "
            "'mace_webcomm_csv' or 'tabular_mapping'",
            path=path,
            field="transform.type",
        )
    if endpoint.connector.type == "http_pull" and endpoint.response.format == "json":
        if transform.type not in {"json_records", "tabular_mapping"}:
            raise ConfigError(
                "json http_pull sources currently require transform.type 'json_records' or 'tabular_mapping'",
                path=path,
                field="transform.type",
            )
        if kind == "instance" and not (transform.mappings or transform.fields):
            raise ConfigError(
                "json http_pull sources require transform.mappings (or explicit field mappings)",
                path=path,
                field="transform.mappings",
            )
        record_path = (transform.input or {}).get("record_path") if isinstance(transform.input, dict) else None
        if record_path is not None and (not isinstance(record_path, str) or not record_path.strip()):
            raise ConfigError("transform.input.record_path must be a non-empty string", path=path, field="transform.input.record_path")
    if endpoint.connector.type == "soap_wsdl" and transform.type not in {"soap_datatable"}:
        raise ConfigError(
            "soap_wsdl sources currently require transform.type 'soap_datatable'",
            path=path,
            field="transform.type",
        )

    if version >= 2 and not (api_name or endpoint.api_name):
        raise ConfigError("source.api_name or endpoint.api_name is required for v2 configs", path=path, field="source.api_name")

    if kind == "template" and enabled:
        # templates are definition-only; allow enabled flag but never treat as runnable.
        pass

    return SourceConfig(
        id=source_id,
        name=name,
        enabled=enabled,
        description=description,
        endpoint=endpoint,
        transform=transform,
        version=version,
        path=Path(path)
        if path not in {"<memory>", ""} and not str(path).startswith("db:")
        else None,
        api_name=api_name or endpoint.api_name,
        owner=owner,
        tags=tags,
        metadata=metadata,
        kind=kind,
        template_id=template_id,
        instance_bindings=instance_bindings,
        instance_overrides=instance_overrides,
    )


def load_source_config(path: str | Path) -> SourceConfig:
    p = Path(path)
    raw = _load_raw(p)
    cfg = parse_source_config(raw, path=str(p))
    return SourceConfig(
        id=cfg.id,
        name=cfg.name,
        enabled=cfg.enabled,
        description=cfg.description,
        endpoint=cfg.endpoint,
        transform=cfg.transform,
        version=cfg.version,
        path=str(p),
        api_name=cfg.api_name,
        owner=cfg.owner,
        tags=cfg.tags,
        metadata=cfg.metadata,
    )


def discover_source_configs(config_path: str | Path) -> list[Path]:
    p = Path(config_path)
    if p.is_file():
        return [p]
    if not p.is_dir():
        raise ConfigError(f"config path not found: {p}")
    files = [
        child
        for child in sorted(p.iterdir())
        if child.is_file() and child.suffix.lower() in SUPPORTED_SUFFIXES
    ]
    return files


def load_source_configs(config_path: str | Path) -> list[SourceConfig]:
    configs: list[SourceConfig] = []
    for path in discover_source_configs(config_path):
        configs.append(load_source_config(path))
    return configs


def redact_config(raw: dict[str, Any]) -> dict[str, Any]:
    """Return a deep-copied config with secret ref values redacted for display."""

    def walk(value: Any, key: str | None = None) -> Any:
        if isinstance(value, dict):
            out: dict[str, Any] = {}
            for k, v in value.items():
                if (
                    k in {"password", "token", "secret", "api_key"}
                    and isinstance(v, str)
                    and ":" in v
                ):
                    provider, _name = v.split(":", 1)
                    out[k] = f"{provider.strip().lower()}:***"
                elif k in {"username"} and isinstance(v, str) and ":" in v and key != "identity":
                    provider, _name = v.split(":", 1)
                    out[k] = f"{provider.strip().lower()}:***"
                else:
                    out[k] = walk(v, k)
            return out
        if isinstance(value, list):
            return [walk(v, key) for v in value]
        return value

    return walk(raw)
