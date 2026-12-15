from __future__ import annotations

import csv
import hashlib
import io
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from ..models import SourceConfig
from ..runtime import CanonicalBatch, CanonicalRecord, RawBatch


class MaceWebcommTransform:
    type = "mace_webcomm_csv"

    def apply(
        self, source: SourceConfig, batch: RawBatch, *, runtime: dict[str, Any] | None = None
    ) -> CanonicalBatch:
        runtime = runtime or {}
        warnings: list[str] = []
        records: list[CanonicalRecord] = []
        notes: list[dict[str, Any]] = []

        text = batch.text
        if not text.strip():
            return CanonicalBatch(
                source_id=source.id,
                transform_type=self.type,
                records=[],
                warnings=[],
                metadata={"rows_seen": 0, "note_rows": 0, "empty": True},
            )

        # Parse metadata/header lines prefixed with '!' and normal CSV rows.
        lines = text.splitlines()
        meta: dict[str, str] = {}
        data_lines: list[str] = []
        header: list[str] | None = None
        for idx, line in enumerate(lines, start=1):
            stripped = line.strip()
            if not stripped:
                continue
            if stripped.startswith("!"):
                # format like: !Site, Foo  OR !Logger Serial, 123
                body = stripped[1:]
                if "," in body:
                    k, v = body.split(",", 1)
                    meta[k.strip()] = v.strip()
                else:
                    meta[f"meta_{idx}"] = body.strip()
                continue
            if stripped.lower().startswith("*note"):
                notes.append({"line": idx, "text": stripped})
                continue
            # first non-meta/non-note CSV-looking line is header if it contains
            # DateTime or non-numeric names
            if header is None:
                # detect header
                try:
                    row = next(csv.reader([line]))
                except Exception:
                    warnings.append(f"line {idx}: could not parse CSV header/row")
                    continue
                if any(
                    h.strip().lower() in {"datetime", "date time", "timestamp"} for h in row
                ) or any(not _looks_numeric(c) for c in row[1:] if c.strip()):
                    header = [c.strip() for c in row]
                    continue
                # no explicit header; synthesize
                header = ["DateTime"] + [f"col_{i}" for i in range(1, len(row))]
                data_lines.append(line)
            else:
                data_lines.append(line)

        if header is None:
            # could be only metadata/notes
            return CanonicalBatch(
                source_id=source.id,
                transform_type=self.type,
                records=[],
                warnings=warnings,
                metadata={"rows_seen": 0, "note_rows": len(notes), "meta": meta, "notes": notes},
            )

        tz_name = source.endpoint.provenance.default_timezone or "UTC"
        tz = ZoneInfo(tz_name)
        ts_cfg = (
            source.transform.input.get("timestamp", {})
            if isinstance(source.transform.input, dict)
            else {}
        )
        ts_cols = ts_cfg.get("columns") or ["DateTime"]
        ts_fmt = ts_cfg.get("format") or "%Y/%m/%d %H:%M:%S"

        # mapping: determine per-column parameter mapping
        field_specs = source.transform.fields or []
        # build direct constants
        consts: dict[str, Any] = {}
        for spec in field_specs:
            if "const" in spec and "target" in spec:
                consts[str(spec["target"])] = spec["const"]

        location_code = (
            consts.get("location_code")
            or source.endpoint.provenance.location_code
            or meta.get("Site")
            or meta.get("Site Name")
        )
        parameter_default = consts.get("parameter")
        unit_default = consts.get("unit")

        # find value columns (columns other than timestamp columns)
        ts_col_set = {c.strip() for c in ts_cols}
        value_columns = [c for c in header if c not in ts_col_set]
        if not value_columns:
            warnings.append("no value columns found in CSV header")

        reader = csv.DictReader(io.StringIO("\n".join(data_lines)), fieldnames=header)
        row_index = 0
        for row in reader:
            row_index += 1
            # skip completely empty rows
            if not row or all((v is None or str(v).strip() == "") for v in row.values()):
                continue
            # note rows sometimes appear as data lines
            first = str(next(iter(row.values()), "") or "").strip()
            if first.lower().startswith("*note"):
                notes.append({"line": row_index, "text": first})
                continue

            try:
                observed_at_local, observed_at_utc = _parse_ts(
                    row, ts_cols=ts_cols, ts_fmt=ts_fmt, tz=tz
                )
            except Exception as exc:
                warnings.append(f"row {row_index}: invalid timestamp ({exc})")
                continue

            for col in value_columns:
                raw = row.get(col)
                if raw is None or str(raw).strip() == "":
                    continue
                raw_str = str(raw).strip()
                # status markers may appear in value columns
                if raw_str.lower().startswith("*note"):
                    notes.append({"line": row_index, "column": col, "text": raw_str})
                    continue
                try:
                    value = float(raw_str)
                except Exception:
                    warnings.append(
                        f"row {row_index} col {col!r}: invalid numeric value {raw_str!r}"
                    )
                    continue

                parameter = parameter_default or _normalize_parameter(col)
                unit = unit_default or _infer_unit(col, parameter)
                source_record_key = f"{source.id}:{observed_at_utc}:{parameter}:{col}"
                observation_key = f"mace:{location_code}:{parameter}:{observed_at_utc}"
                source_event_key = _render_template(
                    source.transform.identity.get(
                        "source_event_key", "mace:{source.id}:{batch.sha256}"
                    ),
                    source=source,
                    batch=batch,
                    runtime=runtime,
                    row={"timestamp_utc": observed_at_utc, "channel": col},
                )

                records.append(
                    CanonicalRecord(
                        observed_at=observed_at_utc,
                        location_code=str(location_code) if location_code is not None else None,
                        parameter=str(parameter) if parameter is not None else None,
                        unit=str(unit) if unit is not None else None,
                        value=value,
                        source_record_key=source_record_key,
                        observation_key=observation_key,
                        source_event_key=source_event_key,
                        extra={
                            "source_column": col,
                            "observed_at_local": observed_at_local,
                            "timezone": tz_name,
                            "site_meta": {
                                k: v
                                for k, v in meta.items()
                                if k.lower()
                                in {"site", "site name", "logger serial", "device", "location"}
                            },
                        },
                    )
                )

        return CanonicalBatch(
            source_id=source.id,
            transform_type=self.type,
            records=records,
            warnings=warnings,
            metadata={
                "rows_seen": row_index,
                "record_count": len(records),
                "note_rows": len(notes),
                "notes": notes,
                "header": header,
                "meta": meta,
                "empty": False,
            },
        )


def _parse_ts(
    row: dict[str, Any], *, ts_cols: list[str], ts_fmt: str, tz: ZoneInfo
) -> tuple[str, str]:
    parts = [str(row.get(c, "")).strip() for c in ts_cols]
    raw = " ".join(p for p in parts if p)
    if not raw:
        raise ValueError("missing timestamp")
    # support common MACE format and ISO fallback
    dt: datetime | None = None
    for fmt in (ts_fmt, "%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S", "%m/%d/%Y %H:%M:%S"):
        try:
            dt = datetime.strptime(raw, fmt)
            break
        except Exception:
            continue
    if dt is None:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=tz)
        return dt.isoformat(), dt.astimezone(ZoneInfo("UTC")).isoformat()
    local = dt.replace(tzinfo=tz)
    return local.isoformat(), local.astimezone(ZoneInfo("UTC")).isoformat()


def _looks_numeric(value: str) -> bool:
    try:
        float(value)
        return True
    except Exception:
        return False


def _normalize_parameter(column: str) -> str:
    c = column.strip().lower()
    if "level" in c:
        return "LEVEL"
    if "temp" in c:
        return "TEMPERATURE"
    if "batt" in c or "volt" in c:
        return "BATTERY_VOLTAGE"
    if "flow" in c:
        return "FLOW"
    return column.strip().upper().replace(" ", "_")


def _infer_unit(column: str, parameter: str) -> str | None:
    c = column.strip().lower()
    p = (parameter or "").upper()
    if "(m)" in c or p == "LEVEL":
        return "m"
    if "(ft)" in c:
        return "ft"
    if "degc" in c or "°c" in c or p == "TEMPERATURE":
        return "degC"
    if "v" == c or "(v)" in c or p == "BATTERY_VOLTAGE":
        return "V"
    return None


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
        "{location_code}": str(source.endpoint.provenance.location_code or ""),
    }
    for k, v in replacements.items():
        out = out.replace(k, v)
    for k, v in row.items():
        out = out.replace(f"{{row.{k}}}", str(v))
    # if unresolved, make deterministic fallback
    if "{" in out and "}" in out:
        basis = (
            f"{source.id}|{batch.metadata.get('sha256')}"
            f"|{row.get('timestamp_utc')}|{row.get('channel')}"
        )
        out = "mace:" + hashlib.sha256(basis.encode("utf-8")).hexdigest()[:16]
    return out
