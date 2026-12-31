from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from .models import SourceConfig

CONNECTOR_TYPES = frozenset({"http_pull", "soap_wsdl", "local_file"})
CONNECTOR_ENGINES = {
    "http_pull": frozenset({"python_httpx"}),
    "soap_wsdl": frozenset({"python_zeep"}),
    "local_file": frozenset({"local_scan"}),
}
AUTH_TYPES = frozenset({"none", "basic", "bearer", "header_api_key", "query_api_key", "soap_args"})
TRANSFORM_TYPES = frozenset({"mace_webcomm_csv", "soap_datatable", "tabular_mapping", "json_records"})
CURSOR_TYPES = frozenset({"none", "timestamp", "queue_ack", "opaque_token"})
RESPONSE_FORMATS = frozenset({"csv", "json", "xml", "soap_datatable"})
SECRET_PROVIDERS = frozenset({"env", "file", "docker_secret", "cred"})
GENERIC_PULL_KINDS = frozenset(
    {"pull_window", "get_latest", "get_record", "list_entities", "queue_ack_pull", "push_receive"}
)
CANONICAL_TARGET_FIELDS = frozenset(
    {
        "observed_at",
        "location_code",
        "parameter",
        "unit",
        "value",
        "value_text",
        "detection_flag",
        "reporting_limit",
        "quality_flag",
        "method_code",
        "source_event_key",
        "source_record_key",
        "observation_key",
        "latitude",
        "longitude",
    }
)


class Connector(Protocol):
    type: str

    def fetch(self, source: SourceConfig, **kwargs: Any) -> Any: ...

    def test_connection(self, source: SourceConfig, **kwargs: Any) -> Any: ...


class Transform(Protocol):
    type: str

    def apply(self, source: SourceConfig, batch: Any, **kwargs: Any) -> Any: ...


class Loader(Protocol):
    type: str

    def load(self, source: SourceConfig, batch: Any, **kwargs: Any) -> Any: ...


@dataclass(frozen=True)
class Registry:
    connectors: dict[str, type]
    transforms: dict[str, type]
    loaders: dict[str, type]


def default_registry() -> Registry:
    # Runtime implementations are added by follow-on tickets; the registry still
    # provides an allowlist and extension point for validation/CLI.
    return Registry(connectors={}, transforms={}, loaders={})
