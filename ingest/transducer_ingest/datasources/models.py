from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

AuthType = Literal["none", "basic", "bearer", "header_api_key", "query_api_key", "soap_args"]
ConnectorType = Literal["http_pull", "soap_wsdl", "local_file"]
TransformType = Literal["mace_webcomm_csv", "soap_datatable", "tabular_mapping"]
SecretProvider = Literal["env", "file", "docker_secret", "cred"]


@dataclass(frozen=True)
class SecretRef:
    """Reference to a secret value.

    Raw secret values are never stored in config objects; only the reference is.
    """

    provider: str
    name: str
    raw: str

    def __str__(self) -> str:  # pragma: no cover - trivial
        return f"{self.provider}:***"

    def describe(self) -> dict[str, str]:
        return {"provider": self.provider, "name": self.name, "ref": f"{self.provider}:{self.name}"}


@dataclass(frozen=True)
class CredentialRef:
    """Credential reference used by endpoint auth configuration."""

    kind: str
    ref: SecretRef | None = None
    refs: dict[str, SecretRef] = field(default_factory=dict)

    def describe(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"kind": self.kind}
        if self.ref is not None:
            payload["ref"] = self.ref.describe()
        if self.refs:
            payload["refs"] = {k: v.describe() for k, v in self.refs.items()}
        return payload


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 3
    backoff_s: float = 5.0
    retry_on: tuple[int, ...] = (429, 500, 502, 503, 504)


@dataclass(frozen=True)
class ConnectorConfig:
    type: str
    engine: str
    base_url: str | None = None
    path: str | None = None
    method: str = "GET"
    timeout_s: float = 60.0
    retry: RetryPolicy = field(default_factory=RetryPolicy)
    options: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AuthConfig:
    type: str
    credential: CredentialRef | None = None
    username: SecretRef | None = None
    password: SecretRef | None = None
    token: SecretRef | None = None
    args: dict[str, SecretRef] = field(default_factory=dict)
    params: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class CursorConfig:
    type: str = "none"
    key: str | None = None
    params: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class RequestConfig:
    params: dict[str, Any] = field(default_factory=dict)
    headers: dict[str, Any] = field(default_factory=dict)
    body: dict[str, Any] = field(default_factory=dict)
    operation: str | None = None
    args: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ResponseConfig:
    format: str
    expect: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ProvenanceConfig:
    source_type: str
    location_code: str | None = None
    default_timezone: str = "America/New_York"
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class EndpointCapability:
    """Cataloged API capability/operation that dataset demand can target."""

    id: str
    kind: str
    description: str | None = None
    operation: str | None = None
    method: str | None = None
    path: str | None = None
    params_schema: dict[str, Any] = field(default_factory=dict)
    request_defaults: dict[str, Any] = field(default_factory=dict)
    response_schema: str | None = None
    cadence: dict[str, Any] = field(default_factory=dict)
    constraints: dict[str, Any] = field(default_factory=dict)
    side_effects: bool = False
    replayable: bool = True
    enabled: bool = True


@dataclass(frozen=True)
class CredentialSchema:
    """Required credential fields/shape for an auth mode (values stored separately)."""

    type: str
    required_fields: tuple[str, ...] = ()
    allow_secret_refs: bool = True
    notes: str | None = None


@dataclass(frozen=True)
class EndpointConfig:
    connector: ConnectorConfig
    auth: AuthConfig
    request: RequestConfig = field(default_factory=RequestConfig)
    response: ResponseConfig = field(default_factory=lambda: ResponseConfig(format="json"))
    cursor: CursorConfig = field(default_factory=CursorConfig)
    provenance: ProvenanceConfig = field(
        default_factory=lambda: ProvenanceConfig(source_type="instrument_continuous")
    )
    api_name: str | None = None
    protocol: str | None = None
    capabilities: tuple[EndpointCapability, ...] = ()
    credential_schema: CredentialSchema | None = None


@dataclass(frozen=True)
class SchemaMapping:
    """Explicit source-field to canonical-schema mapping metadata."""

    target: str
    source: dict[str, Any] = field(default_factory=dict)
    const: Any = None
    transform: str | None = None
    type: str | None = None
    unit: str | None = None
    parameter: str | None = None
    timezone: str | None = None
    required: bool = False
    description: str | None = None


@dataclass(frozen=True)
class TransformConfig:
    type: str
    input: dict[str, Any] = field(default_factory=dict)
    identity: dict[str, Any] = field(default_factory=dict)
    target: dict[str, Any] = field(default_factory=dict)
    fields: list[dict[str, Any]] = field(default_factory=list)
    options: dict[str, Any] = field(default_factory=dict)
    input_schema: str | None = None
    mappings: tuple[SchemaMapping, ...] = ()


@dataclass(frozen=True)
class SourceConfig:
    id: str
    name: str
    enabled: bool
    endpoint: EndpointConfig
    transform: TransformConfig
    version: int = 1
    description: str | None = None
    path: str | None = None
    api_name: str | None = None
    owner: str | None = None
    tags: dict[str, str] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)
    kind: str = "instance"
    template_id: str | None = None
    instance_bindings: dict[str, Any] = field(default_factory=dict)
    instance_overrides: dict[str, Any] = field(default_factory=dict)

    def summary(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "enabled": self.enabled,
            "kind": self.kind,
            "template_id": self.template_id,
            "connector": self.endpoint.connector.type,
            "engine": self.endpoint.connector.engine,
            "auth": self.endpoint.auth.type,
            "transform": self.transform.type,
            "source_type": self.endpoint.provenance.source_type,
            "api_name": self.api_name or self.endpoint.api_name,
            "protocol": self.endpoint.protocol,
            "capabilities": [c.id for c in self.endpoint.capabilities],
            "path": self.path,
        }
