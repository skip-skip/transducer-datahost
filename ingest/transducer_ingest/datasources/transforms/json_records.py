from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

from ..errors import DatasourceError
from ..models import SchemaMapping, SourceConfig
from ..runtime import CanonicalBatch, CanonicalRecord, RawBatch


class DatasourceTransformError(DatasourceError):
    pass


class JsonRecordsTransform:
    """Generic JSON record extractor/mapping transform.

    Supports nested dot-path record extraction and SchemaMapping-based mapping to
    canonical observation fields. Intended for GraphQL/JSON APIs.
    """

    type = "json_records"

    def apply(self, source: SourceConfig, batch: RawBatch, *, runtime: dict[str, Any] | None = None) -> CanonicalBatch:
        runtime = runtime or {}
        warnings: list[str] = []
        records: list[CanonicalRecord] = []

        payload_obj = self._parse_payload(source, batch)
        errors = self._extract_graphql_errors(payload_obj)
        rows = self._extract_rows(source, payload_obj)
        if errors and not rows:
            # GraphQL can return HTTP 200 with errors; do not silently treat as success.
            raise DatasourceTransformError(
                f"GraphQL/JSON response contained errors and no usable records for source '{source.id}': "
                + "; ".join(errors[:3])
            )
        if errors and rows:
            warnings.extend([f"GraphQL error (partial response): {msg}" for msg in errors[:5]])

        if not rows:
            return CanonicalBatch(
                source_id=source.id,
                transform_type=source.transform.type,
                records=[],
                warnings=warnings,
                metadata={"record_count": 0, "empty": True, "json_errors": errors[:10]},
            )

        mappings = list(source.transform.mappings)
        if not mappings:
            raise DatasourceTransformError("json_records transform requires transform.mappings")

        row_count = 0
        for idx, row in enumerate(rows, start=1):
            if not isinstance(row, dict):
                warnings.append(f"row {idx}: expected object record, got {type(row).__name__}")
                continue
            row_count += 1
            mapped = self._map_row(source, row=row, index=idx)
            missing = [name for name in ("observed_at", "location_code", "parameter", "unit", "value") if mapped.get(name) in (None, "")]
            if missing:
                warnings.append(f"row {idx}: missing required mapped fields: {missing}")
                continue
            observed_at = self._coerce_observed_at(mapped.get("observed_at"), source=source, row=row)
            if observed_at is None:
                warnings.append(f"row {idx}: invalid observed_at")
                continue
            value = self._coerce_number(mapped.get("value"))
            if value is None:
                warnings.append(f"row {idx}: invalid numeric value {mapped.get('value')!r}")
                continue

            template_ctx = {
                "observed_at": observed_at,
                "observed_at_utc": observed_at,
                "location_code": mapped.get("location_code"),
                "parameter": mapped.get("parameter"),
                "unit": mapped.get("unit"),
                "value": value,
                "row_index": idx,
            }
            # expose row fields for templates/keys
            for k, v in row.items():
                if isinstance(k, str) and k:
                    template_ctx.setdefault(k, v)

            source_event_key = self._render_key(
                source.transform.identity.get("source_event_key") or "{source.id}:{batch.sha256}",
                source=source, batch=batch, runtime=runtime, row=template_ctx,
                default=f"{source.id}:{batch.metadata.get('sha256')}",
            )
            source_record_key = self._render_key(
                source.transform.identity.get("source_record_key")
                or "{source.id}:{row.location_code}:{row.parameter}:{row.observed_at_utc}:{row.row_index}",
                source=source, batch=batch, runtime=runtime, row=template_ctx,
                default=f"{source.id}:{mapped.get('location_code')}:{mapped.get('parameter')}:{observed_at}:{idx}",
            )
            observation_key = self._render_key(
                source.transform.identity.get("observation_key")
                or "{source.id}:{row.location_code}:{row.parameter}:{row.observed_at_utc}",
                source=source, batch=batch, runtime=runtime, row=template_ctx,
                default=f"{source.id}:{mapped.get('location_code')}:{mapped.get('parameter')}:{observed_at}",
            )

            extra = {
                "source_row_index": idx,
                "source_fields": {k: row.get(k) for k in self._source_field_names(mappings) if k in row},
            }
            # include selected mapped non-core fields in extra for traceability
            for name in ("quality_flag", "method_code", "source_record", "entity_id", "unit_id", "project_id"):
                if name in row and name not in extra["source_fields"]:
                    extra.setdefault("raw", {})[name] = row.get(name)
            if mapped.get("quality_flag") is not None:
                extra["quality_flag"] = mapped.get("quality_flag")
            if mapped.get("method_code") is not None:
                extra["method_code"] = mapped.get("method_code")

            records.append(
                CanonicalRecord(
                    observed_at=observed_at,
                    location_code=str(mapped.get("location_code")),
                    parameter=str(mapped.get("parameter")),
                    unit=str(mapped.get("unit")),
                    value=value,
                    source_record_key=source_record_key,
                    observation_key=observation_key,
                    source_event_key=source_event_key,
                    extra=extra,
                )
            )

        return CanonicalBatch(
            source_id=source.id,
            transform_type=source.transform.type,
            records=records,
            warnings=warnings,
            metadata={
                "record_count": len(records),
                "row_count": row_count,
                "empty": len(records) == 0,
                "json_errors": errors[:10],
                "record_path": self._record_path(source),
            },
        )

    def _parse_payload(self, source: SourceConfig, batch: RawBatch) -> Any:
        text = batch.text
        if not text.strip():
            return None
        try:
            return json.loads(text)
        except Exception as exc:
            raise DatasourceTransformError(f"invalid JSON payload for source '{source.id}': {exc}") from exc

    def _record_path(self, source: SourceConfig) -> str | None:
        inp = source.transform.input if isinstance(source.transform.input, dict) else {}
        raw = inp.get("record_path") or inp.get("records_path") or inp.get("data_path")
        if raw is None:
            return None
        if not isinstance(raw, str) or not raw.strip():
            raise DatasourceTransformError("transform.input.record_path must be a non-empty string when provided")
        return raw.strip()

    def _extract_rows(self, source: SourceConfig, payload: Any) -> list[Any]:
        if payload is None:
            return []
        path = self._record_path(source)
        node = _extract_path(payload, path) if path else payload
        if node is None:
            return []
        if isinstance(node, list):
            return node
        if isinstance(node, dict):
            # common single-record case
            return [node]
        raise DatasourceTransformError(
            f"JSON record path {path!r} resolved to {type(node).__name__}, expected list/object"
        )

    def _extract_graphql_errors(self, payload: Any) -> list[str]:
        if not isinstance(payload, dict):
            return []
        errs = payload.get("errors")
        if not isinstance(errs, list):
            return []
        out: list[str] = []
        for item in errs:
            if isinstance(item, dict):
                msg = item.get("message")
                if isinstance(msg, str) and msg.strip():
                    # keep message but avoid dumping full extensions/stack structures
                    out.append(msg.strip())
                else:
                    out.append("GraphQL error")
            elif isinstance(item, str) and item.strip():
                out.append(item.strip())
        return out

    def _map_row(self, source: SourceConfig, *, row: dict[str, Any], index: int) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for mapping in source.transform.mappings:
            value = self._mapping_value(mapping, row=row)
            if value is None and "default" in mapping.source:
                value = mapping.source.get("default")
            if value is None and mapping.const is None and mapping.required:
                # leave missing; caller warns
                pass
            coerced = self._coerce_mapped_value(mapping, value, source=source)
            out[mapping.target] = coerced
        # common convenience: allow identity/location fallback from provenance
        if not out.get("location_code") and source.endpoint.provenance.location_code:
            out["location_code"] = source.endpoint.provenance.location_code
        return out

    def _mapping_value(self, mapping: SchemaMapping, *, row: dict[str, Any]) -> Any:
        if mapping.const is not None:
            return mapping.const
        src = mapping.source or {}
        if "field" in src:
            return _extract_path(row, str(src["field"]))
        if "path" in src:
            return _extract_path(row, str(src["path"]))
        if "column" in src:
            # allow reuse of tabular-style mapping shape for JSON objects
            return row.get(str(src["column"]))
        if "value" in src:
            return src.get("value")
        return None

    def _coerce_mapped_value(self, mapping: SchemaMapping, value: Any, *, source: SourceConfig) -> Any:
        if value is None:
            return None
        t = (mapping.type or "").lower().strip()
        transform = (mapping.transform or "").lower().strip()
        if transform in {"datetime", "timestamp", "timestamptz"} or t in {"datetime", "timestamp", "timestamptz"}:
            return self._coerce_observed_at(value, source=source, row=None, tz_name=mapping.timezone)
        if transform in {"float", "number", "numeric"} or t in {"float", "number", "numeric"}:
            return self._coerce_number(value)
        if transform in {"int", "integer"} or t in {"int", "integer"}:
            n = self._coerce_number(value)
            return int(n) if n is not None else None
        if transform in {"string", "str", "text"} or t in {"string", "str", "text"}:
            return str(value)
        if transform in {"bool", "boolean"} or t in {"bool", "boolean"}:
            if isinstance(value, bool):
                return value
            s = str(value).strip().lower()
            if s in {"true", "1", "yes", "y"}:
                return True
            if s in {"false", "0", "no", "n"}:
                return False
            return None
        return value

    def _coerce_number(self, value: Any) -> float | None:
        if value is None or isinstance(value, bool):
            return None
        if isinstance(value, (int, float)):
            return float(value)
        s = str(value).strip()
        if not s:
            return None
        try:
            return float(s)
        except Exception:
            return None

    def _coerce_observed_at(self, value: Any, *, source: SourceConfig, row: dict[str, Any] | None, tz_name: str | None = None) -> str | None:
        if value is None:
            return None
        if isinstance(value, datetime):
            dt = value
        else:
            s = str(value).strip()
            if not s:
                return None
            dt = None
            # Try ISO first (also handles trailing Z)
            try:
                dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
            except Exception:
                dt = None
            if dt is None:
                for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
                    try:
                        dt = datetime.strptime(s, fmt)
                        break
                    except Exception:
                        continue
            if dt is None:
                return None
        if dt.tzinfo is None:
            zone = tz_name or source.endpoint.provenance.default_timezone or "UTC"
            try:
                tz = ZoneInfo(zone)
            except Exception:
                tz = UTC
            dt = dt.replace(tzinfo=tz)
        return dt.astimezone(UTC).isoformat()

    def _source_field_names(self, mappings: list[SchemaMapping]) -> list[str]:
        names: list[str] = []
        for m in mappings:
            src = m.source or {}
            for key in ("field", "path", "column"):
                if key in src and isinstance(src[key], str):
                    root = src[key].split(".", 1)[0].split("[", 1)[0]
                    if root and root not in names:
                        names.append(root)
        return names

    def _render_key(self, template: str, *, source: SourceConfig, batch: RawBatch, runtime: dict[str, Any], row: dict[str, Any], default: str) -> str:
        out = str(template)
        window = runtime.get("window") or {}
        replacements = {
            "{source.id}": source.id,
            "{batch.sha256}": str(batch.metadata.get("sha256") or ""),
            "{window.start}": str(window.get("start", "")),
            "{window.end}": str(window.get("end", "")),
            "{location_code}": str(source.endpoint.provenance.location_code or ""),
        }
        for k, v in replacements.items():
            out = out.replace(k, v)
        for k, v in row.items():
            out = out.replace("{" + f"row.{k}" + "}", "" if v is None else str(v))
        if "{" in out and "}" in out:
            # deterministic fallback when template references unknown fields
            return default
        return out


def _extract_path(obj: Any, path: str | None) -> Any:
    if path is None or path == "":
        return obj
    cur = obj
    for part in path.split("."):
        if part == "":
            continue
        # support simple [index]
        name = part
        idx = None
        if "[" in part and part.endswith("]"):
            name, raw_idx = part[:-1].split("[", 1)
            try:
                idx = int(raw_idx)
            except Exception:
                idx = None
        if name:
            if not isinstance(cur, dict) or name not in cur:
                return None
            cur = cur[name]
        if idx is not None:
            if not isinstance(cur, list) or idx >= len(cur):
                return None
            cur = cur[idx]
    return cur
