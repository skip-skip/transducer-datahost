from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class RawBatch:
    source_id: str
    connector_type: str
    request: dict[str, Any]
    payload_bytes: bytes
    content_type: str | None = None
    status_code: int | None = None
    headers: dict[str, str] = field(default_factory=dict)
    cursor: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def text(self) -> str:
        return self.payload_bytes.decode("utf-8", errors="replace")


@dataclass
class CanonicalRecord:
    observed_at: str | None
    location_code: str | None
    parameter: str | None
    unit: str | None
    value: Any
    source_record_key: str
    observation_key: str
    source_event_key: str
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class CanonicalBatch:
    source_id: str
    transform_type: str
    records: list[CanonicalRecord] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
