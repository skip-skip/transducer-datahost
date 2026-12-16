-- 0009_seed_datasource_templates.sql
--
-- Seed canonical datasource templates for MACE WebComm and SolSat RDIws.
-- Idempotent: inserts only when config_id does not exist.

INSERT INTO ingest.datasource_config (
    config_id, name, enabled, kind, template_id,
    endpoint_config, transform_config, metadata,
    instance_bindings, instance_overrides, version, created_at, updated_at, updated_by
)
VALUES
(
    'tpl-mace-webcomm',
    'MACE WebComm',
    true,
    'template',
    NULL,
    $json$
    {
      "api_name": "mace_webcomm",
      "protocol": "https",
      "connector": {
        "type": "http_pull",
        "engine": "python_httpx",
        "base_url": "https://data.macemeters.com",
        "path": "/download",
        "method": "GET",
        "timeout_s": 60,
        "retry": {"max_attempts": 3, "backoff_s": 5, "retry_on": [429, 500, 502, 503, 504]}
      },
      "auth": {"type": "basic"},
      "credential_schema": {
        "type": "basic",
        "required_fields": ["username", "password"],
        "allow_secret_refs": true,
        "notes": "Use write-only credential bindings (cred:* refs). No plaintext secrets in templates/instances."
      },
      "capabilities": [
        {
          "id": "download_window",
          "kind": "pull_window",
          "description": "Pull CSV readings for a bounded time window.",
          "method": "GET",
          "path": "/download",
          "params_schema": {
            "start-date": {"type": "datetime", "required": true, "format": "YYYY-MM-DD HH:MM:SS"},
            "end-date": {"type": "datetime", "required": true, "format": "YYYY-MM-DD HH:MM:SS"},
            "step": {"type": "integer", "required": false, "default": 5},
            "log-type": {"type": "integer", "required": false, "default": 1}
          },
          "request_defaults": {"params": {"log-type": 1, "step": 5}},
          "response_schema": "mace_webcomm_csv_v1",
          "cadence": {"mode": "poll_window", "default_interval_hours": 1, "min_interval_minutes": 5},
          "side_effects": false,
          "replayable": true,
          "enabled": true
        }
      ],
      "request": {
        "params": {"start-date": "{window.start}", "end-date": "{window.end}", "log-type": 1, "step": 5}
      },
      "response": {
        "format": "csv",
        "expect": {"success_status": [200, 204], "no_data_status": 204, "content_types": ["text/csv", "application/octet-stream"]}
      },
      "cursor": {"type": "timestamp", "key": "mace_webcomm:last_timestamp"},
      "provenance": {"source_type": "vendor_cloud", "default_timezone": "America/New_York"}
    }
    $json$::jsonb,
    $json$
    {
      "type": "mace_webcomm_csv",
      "input_schema": "mace_webcomm_csv_v1",
      "input": {"format": "csv", "timestamp": {"columns": ["DateTime"], "format": "%Y/%m/%d %H:%M:%S"}},
      "target": {"kind": "observation_result"},
      "identity": {
        "source_event_key_template": "{source.id}:{window.start}:{window.end}:{batch.sha256}",
        "source_record_key_template": "{source.id}:{row.timestamp_utc}:{row.parameter}",
        "observation_key_template": "mace:{location_code}:{row.parameter}:{row.timestamp_utc}"
      },
      "mappings": [
        {"target": "observed_at", "source": {"column": "DateTime"}, "transform": "datetime", "type": "timestamptz", "required": true},
        {"target": "location_code", "source": {"provenance": "location_code"}, "required": true},
        {"target": "parameter", "const": "LEVEL", "required": true},
        {"target": "unit", "const": "m", "required": true},
        {"target": "value", "source": {"column": "Level"}, "transform": "float", "type": "numeric", "required": true}
      ],
      "options": {"timezone_default": "America/New_York"}
    }
    $json$::jsonb,
    $json$
    {
      "source": {
        "api_name": "mace_webcomm",
        "owner": null,
        "description": "Built-in template for MACE WebComm CSV download endpoint. Create an instance and bind credentials/site fields.",
        "tags": {"vendor": "mace", "protocol": "https", "builtin": "true"}
      },
      "require_instance_form": true,
      "instance_form": {
        "fields": [
          {"key": "config_id", "label": "Instance ID", "type": "text", "required": true, "target": {"kind": "source", "path": "config_id"}},
          {"key": "name", "label": "Instance name", "type": "text", "required": true, "target": {"kind": "source", "path": "name"}},
          {"key": "enabled", "label": "Enabled", "type": "boolean", "required": false, "target": {"kind": "source", "path": "enabled"}},
          {"key": "tags", "label": "Tags", "type": "tags", "required": false, "target": {"kind": "source", "path": "tags"}},
          {"key": "username", "label": "Username", "type": "secret_ref", "required": true, "target": {"kind": "binding", "path": "username"}},
          {"key": "password", "label": "Download key / password", "type": "secret_ref", "required": true, "target": {"kind": "binding", "path": "password"}},
          {"key": "location_code", "label": "Location code", "type": "text", "required": true, "target": {"kind": "override", "path": "endpoint.provenance.location_code"}},
          {"key": "default_timezone", "label": "Default timezone", "type": "text", "required": true, "target": {"kind": "override", "path": "endpoint.provenance.default_timezone"}}
        ]
      }
    }
    $json$::jsonb,
    '{}'::jsonb,
    '{}'::jsonb,
    1,
    now(),
    now(),
    'system:seed'
),
(
    'tpl-solsat-rdiws',
    'SolSat 5 / ROM RDIws',
    true,
    'template',
    NULL,
    $json$
    {
      "api_name": "solsat_rdiws",
      "protocol": "https",
      "connector": {
        "type": "soap_wsdl",
        "engine": "python_zeep",
        "base_url": "https://www.romcomm.net/romrdi/ROMws.asmx",
        "timeout_s": 60,
        "retry": {"max_attempts": 2, "backoff_s": 10, "retry_on": [500, 502, 503, 504]}
      },
      "auth": {"type": "soap_args"},
      "credential_schema": {
        "type": "soap_args",
        "required_fields": ["UserID", "Password"],
        "allow_secret_refs": true,
        "notes": "Use write-only credential bindings (cred:* refs). No plaintext secrets in templates/instances."
      },
      "capabilities": [
        {
          "id": "get_unit_data_window",
          "kind": "pull_window",
          "description": "Pull unit data for a bounded time window (idempotent).",
          "operation": "GetUnitData",
          "params_schema": {
            "UnitIdent": {"type": "string", "required": true},
            "StartDate": {"type": "datetime", "required": true},
            "EndDate": {"type": "datetime", "required": true}
          },
          "response_schema": "solsat_rdiws_datatable_v1",
          "cadence": {"mode": "poll_window", "default_interval_hours": 1},
          "side_effects": false,
          "replayable": true,
          "enabled": true
        },
        {
          "id": "get_last_record",
          "kind": "get_latest",
          "description": "Fetch latest record for a unit (idempotent).",
          "operation": "GetLastRecord",
          "params_schema": {"UnitIdent": {"type": "string", "required": true}},
          "response_schema": "solsat_rdiws_datatable_v1",
          "cadence": {"mode": "poll_latest", "default_interval_hours": 1},
          "side_effects": false,
          "replayable": true,
          "enabled": true
        },
        {
          "id": "get_queued_data",
          "kind": "queue_ack_pull",
          "description": "Dequeue data (side effects). Disabled by default; use only with explicit ack handling.",
          "operation": "GetQueuedData",
          "params_schema": {"UnitIdent": {"type": "string", "required": true}, "RecordLimit": {"type": "integer", "required": true, "default": 500}},
          "response_schema": "solsat_rdiws_datatable_v1",
          "cadence": {"mode": "manual_or_controlled"},
          "side_effects": true,
          "replayable": false,
          "enabled": false
        }
      ],
      "request": {"operation": "GetUnitData", "args": {"UnitIdent": ""}},
      "response": {"format": "soap_datatable", "expect": {"root": "DocumentElement"}},
      "cursor": {"type": "timestamp", "key": "solsat_rdiws:last_timestamp", "field": "UTC_Date"},
      "provenance": {"source_type": "vendor_cloud", "default_timezone": "UTC"}
    }
    $json$::jsonb,
    $json$
    {
      "type": "soap_datatable",
      "input_schema": "solsat_rdiws_datatable_v1",
      "input": {"format": "xml_datatable", "timestamp": {"field": "UTC_Date", "format": "auto"}},
      "target": {"kind": "observation_result"},
      "identity": {
        "source_event_key_template": "solsat:{source.id}:{request.operation}:{row.UTC_Date}",
        "source_record_key_template": "solsat:{row.UnitIdent}:{row.UTC_Date}",
        "observation_key_template": "solsat:{row.UnitIdent}:position:{row.UTC_Date}"
      },
      "mappings": [
        {"target": "observed_at", "source": {"field": "UTC_Date"}, "transform": "datetime", "type": "timestamptz", "required": true},
        {"target": "location_code", "source": {"field": "UnitIdent"}, "required": true},
        {"target": "parameter", "const": "LATITUDE", "required": true},
        {"target": "unit", "const": "deg", "required": true},
        {"target": "value", "source": {"field": "lat"}, "transform": "float", "type": "numeric", "required": true}
      ],
      "options": {"timezone_default": "UTC", "emit_rows": "selected_fields"}
    }
    $json$::jsonb,
    $json$
    {
      "source": {
        "api_name": "solsat_rdiws",
        "owner": null,
        "description": "Built-in template for SolSat 5 / ROM RDIws SOAP endpoint. Create an instance and bind credentials/site fields.",
        "tags": {"vendor": "solinst", "protocol": "soap", "product": "solsat5", "builtin": "true"}
      },
      "require_instance_form": true,
      "instance_form": {
        "fields": [
          {"key": "config_id", "label": "Instance ID", "type": "text", "required": true, "target": {"kind": "source", "path": "config_id"}},
          {"key": "name", "label": "Instance name", "type": "text", "required": true, "target": {"kind": "source", "path": "name"}},
          {"key": "enabled", "label": "Enabled", "type": "boolean", "required": false, "target": {"kind": "source", "path": "enabled"}},
          {"key": "tags", "label": "Tags", "type": "tags", "required": false, "target": {"kind": "source", "path": "tags"}},
          {"key": "UserID", "label": "SolSat UserID", "type": "secret_ref", "required": true, "target": {"kind": "binding", "path": "UserID"}},
          {"key": "Password", "label": "SolSat Password", "type": "secret_ref", "required": true, "target": {"kind": "binding", "path": "Password"}},
          {"key": "UnitIdent", "label": "UnitIdent", "type": "text", "required": true, "target": {"kind": "override", "path": "endpoint.request.args.UnitIdent"}}
        ]
      }
    }
    $json$::jsonb,
    '{}'::jsonb,
    '{}'::jsonb,
    1,
    now(),
    now(),
    'system:seed'
)
ON CONFLICT (config_id) DO NOTHING;
