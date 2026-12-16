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


def _parse_credential_schema(value: Any, *, path: str) -> CredentialSchema | None:
    if value is None:
        return None
    raw = _expect_dict(value, path=path, field="endpoint.credential_schema")
    ctype = _expect_str(raw.get("type"), path=path, field="endpoint.credential_schema.type")
    required_raw = raw.get("required_fields", [])
    required_list = _expect_list(required_raw, path=path, field="endpoint.credential_schema.required_fields")
    required: list[str] = []
    for i, item in enumerate(required_list):
        required.append(
            _expect_str(item, path=path, field=f"endpoint.credential_schema.required_fields[{i}]")
        )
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


def _parse_request(raw: dict[str, Any], *, path: str) -> RequestConfig:
    req = raw.get("request", {})
    if req is None:
        return RequestConfig()
    req = _expect_dict(req, path=path, field="endpoint.request")
    params = _expect_dict(req.get("params", {}), path=path, field="endpoint.request.params")
    headers = _expect_dict(req.get("headers", {}), path=path, field="endpoint.request.headers")
    body = _expect_dict(req.get("body", {}), path=path, field="endpoint.request.body")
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


def _parse_endpoint(raw: dict[str, Any], *, path: str, version: int, require_runtime_auth: bool = True) -> EndpointConfig:
    endpoint = _expect_dict(raw.get("endpoint"), path=path, field="endpoint")
    connector = _parse_connector(endpoint, path=path)
    credential_schema = _parse_credential_schema(endpoint.get("credential_schema"), path=path)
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
    if isinstance(bindings.get("args"), dict):
        args0 = auth.get("args") if isinstance(auth.get("args"), dict) else {}
        auth["args"] = _deep_merge(args0, bindings["args"])
    endpoint["auth"] = auth
    merged["endpoint"] = endpoint
    return _normalize_source_dict(merged, path=path)


def parse_source_config(raw: dict[str, Any], *, path: str = "<memory>", template: dict[str, Any] | None = None, require_runnable: bool = False) -> SourceConfig:
    raw = resolve_source_config(raw, path=path, template=template)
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
