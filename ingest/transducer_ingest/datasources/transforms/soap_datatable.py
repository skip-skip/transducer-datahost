from __future__ import annotations

import hashlib
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

from ..models import SourceConfig
from ..runtime import CanonicalBatch, CanonicalRecord, RawBatch


class SoapDataTableTransform:
    type = "soap_datatable"

    def apply(
        self, source: SourceConfig, batch: RawBatch, *, runtime: dict[str, Any] | None = None
    ) -> CanonicalBatch:
        runtime = runtime or {}
        warnings: list[str] = []
        records: list[CanonicalRecord] = []

        text = batch.text
        if not text.strip():
            return CanonicalBatch(
                source_id=source.id,
                transform_type=self.type,
                records=[],
                warnings=[],
                metadata={"empty": True, "record_count": 0},
            )

        try:
            root = ET.fromstring(text)
        except Exception as exc:
            return CanonicalBatch(
                source_id=source.id,
                transform_type=self.type,
                records=[],
                warnings=[f"XML parse error: {exc}"],
                metadata={"empty": False, "record_count": 0, "parse_error": True},
            )

        rows = _extract_rows(root)
        tz_name = source.endpoint.provenance.default_timezone or "UTC"
        tz = ZoneInfo(tz_name)
        ts_cfg = (
            (source.transform.input.get("timestamp") or {})
            if isinstance(source.transform.input, dict)
            else {}
        )
        ts_field = str(ts_cfg.get("field") or "UTC_Date")
        ts_fmt = ts_cfg.get("format")

        for idx, row in enumerate(rows, start=1):
            if not row:
                continue
            raw_ts = row.get(ts_field) or row.get("DateTime") or row.get("TimeStamp")
            try:
                observed_utc = _parse_ts(raw_ts, tz=tz, fmt=ts_fmt)
            except Exception as exc:
                warnings.append(f"row {idx}: invalid timestamp {raw_ts!r} ({exc})")
                continue

            location = row.get("UnitIdent") or source.endpoint.provenance.location_code
            # Emit one canonical record per numeric measurement field by default.
            # v1 fields: latitude/longitude/velocity/heading when present.
            numeric_fields = [
                ("latitude", row.get("lat"), "deg"),
                ("longitude", row.get("long"), "deg"),
                ("velocity", row.get("velocity"), "m/s"),
                ("heading", row.get("heading"), "deg"),
            ]
            emitted_any = False
            for parameter, raw_val, unit in numeric_fields:
                if raw_val is None or str(raw_val).strip() == "":
                    continue
                try:
                    value = float(str(raw_val).strip())
                except Exception:
                    warnings.append(
                        f"row {idx} field {parameter}: invalid numeric value {raw_val!r}"
                    )
                    continue
                emitted_any = True
                source_record_key = f"solsat:{location}:{parameter}:{observed_utc}"
                observation_key = f"solsat:{location}:{parameter}:{observed_utc}"
                source_event_key = _render_template(
                    source.transform.identity.get(
                        "source_event_key", "solsat:{source.id}:{row.UTC_Date}"
                    ),
                    source=source,
                    batch=batch,
                    runtime=runtime,
                    row=row,
                )
                records.append(
                    CanonicalRecord(
                        observed_at=observed_utc,
                        location_code=str(location) if location is not None else None,
                        parameter=parameter.upper(),
                        unit=unit,
                        value=value,
                        source_record_key=source_record_key,
                        observation_key=observation_key,
                        source_event_key=source_event_key,
                        extra={
                            "unit_ident": row.get("UnitIdent"),
                            "source_operation": batch.metadata.get("operation"),
                            "raw": row,
                        },
                    )
                )

            if not emitted_any:
                warnings.append(f"row {idx}: no mapped numeric fields found")

        return CanonicalBatch(
            source_id=source.id,
            transform_type=self.type,
            records=records,
            warnings=warnings,
            metadata={
                "record_count": len(records),
                "row_count": len(rows),
                "empty": len(rows) == 0,
                "operation": batch.metadata.get("operation"),
            },
        )


def _localname(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _extract_rows(root: ET.Element) -> list[dict[str, str]]:
    # Handle embedded escaped XML inside Result text
    for el in root.iter():
        if _localname(el.tag).endswith("Result"):
            text = (el.text or "").strip()
            if text.startswith("<") and (
                "<DocumentElement" in text or "<DataTable" in text or "diffgr:" in text
            ):
                try:
                    inner = ET.fromstring(text)
                    return _extract_rows(inner)
                except Exception:
                    pass

    # Find DocumentElement rows (<Data> or <CurrentData>)
    for el in root.iter():
        if _localname(el.tag) == "DocumentElement":
            rows = []
            for child in list(el):
                if not isinstance(child.tag, str):
                    continue
                rows.append(
                    {
                        _localname(c.tag): (c.text or "").strip()
                        for c in list(child)
                        if isinstance(c.tag, str)
                    }
                )
            if rows:
                return rows

    # Fallback: any Data/CurrentData elements not in diffgram before block
    rows = []
    for el in root.iter():
        if _localname(el.tag) in {"Data", "CurrentData"}:
            rows.append(
                {
                    _localname(c.tag): (c.text or "").strip()
                    for c in list(el)
                    if isinstance(c.tag, str)
                }
            )
    # de-dupe by content while preserving order
    seen = set()
    out = []
    for row in rows:
        key = tuple(sorted(row.items()))
        if key in seen:
            continue
        seen.add(key)
        out.append(row)
    return out


def _parse_ts(raw: Any, *, tz: ZoneInfo, fmt: str | None) -> str:
    if raw is None or str(raw).strip() == "":
        raise ValueError("missing timestamp")
    s = str(raw).strip()
    if fmt:
        dt = datetime.strptime(s, fmt)
    else:
        # RDIws sample: 2011-07-26 13:28:03 (UTC per docs)
        for candidate in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%S%z"):
            try:
                dt = datetime.strptime(s, candidate)
                break
            except Exception:
                dt = None
        if dt is None:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return dt.astimezone(UTC).isoformat()


def _render_template(
    template: str,
    *,
    source: SourceConfig,
    batch: RawBatch,
    runtime: dict[str, Any],
    row: dict[str, Any],
) -> str:
    out = str(template)
    window = runtime.get("window") or {}
    replacements = {
        "{source.id}": source.id,
        "{batch.sha256}": str(batch.metadata.get("sha256") or ""),
        "{window.start}": str(window.get("start", "")),
        "{window.end}": str(window.get("end", "")),
        "{request.operation}": str(batch.metadata.get("operation") or ""),
    }
    for k, v in replacements.items():
        out = out.replace(k, v)
    for k, v in row.items():
        out = out.replace(f"{{row.{k}}}", str(v))
    if "{" in out and "}" in out:
        basis = (
            f"{source.id}|{batch.metadata.get('sha256')}"
            f"|{row.get('UTC_Date')}|{row.get('UnitIdent')}"
        )
        out = "solsat:" + hashlib.sha256(basis.encode("utf-8")).hexdigest()[:16]
    return out
