-- 08_datasource_config.sql
\set ON_ERROR_STOP on
BEGIN;

CREATE TABLE IF NOT EXISTS ingest.datasource_config (
    config_id         text PRIMARY KEY,
    name              text NOT NULL,
    enabled           boolean NOT NULL DEFAULT true,
    kind              text NOT NULL DEFAULT 'instance',
    template_id       text REFERENCES ingest.datasource_config (config_id) ON DELETE RESTRICT,
    endpoint_config   jsonb NOT NULL,
    transform_config  jsonb NOT NULL,
    metadata          jsonb NOT NULL DEFAULT '{}'::jsonb,
    instance_bindings jsonb NOT NULL DEFAULT '{}'::jsonb,
    instance_overrides jsonb NOT NULL DEFAULT '{}'::jsonb,
    version           integer NOT NULL DEFAULT 1,
    created_at        timestamptz NOT NULL DEFAULT now(),
    updated_at        timestamptz NOT NULL DEFAULT now(),
    updated_by        text,
    CONSTRAINT datasource_config_id_not_blank CHECK (btrim(config_id) <> ''),
    CONSTRAINT datasource_config_name_not_blank CHECK (btrim(name) <> ''),
    CONSTRAINT datasource_config_version_positive CHECK (version >= 1),
    CONSTRAINT datasource_config_kind_valid CHECK (kind IN ('template', 'instance')),
    CONSTRAINT datasource_config_template_shape_valid CHECK ((kind = 'template' AND template_id IS NULL) OR (kind = 'instance')),
    CONSTRAINT datasource_config_instance_bindings_object CHECK (jsonb_typeof(instance_bindings) = 'object'),
    CONSTRAINT datasource_config_instance_overrides_object CHECK (jsonb_typeof(instance_overrides) = 'object'),
    CONSTRAINT datasource_config_template_id_not_self CHECK (template_id IS NULL OR template_id <> config_id)
);

CREATE TABLE IF NOT EXISTS ingest.datasource_state (
    config_id           text PRIMARY KEY REFERENCES ingest.datasource_config (config_id) ON DELETE CASCADE,
    cursor_state        jsonb NOT NULL DEFAULT '{}'::jsonb,
    last_run_at         timestamptz,
    last_success_at     timestamptz,
    last_error_at       timestamptz,
    last_error          text,
    last_test_at        timestamptz,
    last_test_ok        boolean,
    last_test_summary   jsonb NOT NULL DEFAULT '{}'::jsonb,
    last_payload_sha256 text,
    last_rows_fetched   integer,
    last_records_loaded integer,
    last_duration_ms    integer,
    updated_at          timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS ingest.datasource_run (
    run_id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    config_id           text NOT NULL REFERENCES ingest.datasource_config (config_id) ON DELETE CASCADE,
    status              text NOT NULL,
    trigger_source      text NOT NULL DEFAULT 'manual',
    started_at          timestamptz NOT NULL DEFAULT now(),
    finished_at         timestamptz,
    duration_ms         integer,
    payload_sha256      text,
    artifact_path       text,
    rows_fetched        integer,
    records_loaded      integer,
    warnings_count      integer,
    cursor_state        jsonb NOT NULL DEFAULT '{}'::jsonb,
    summary             jsonb NOT NULL DEFAULT '{}'::jsonb,
    error               text,
    CONSTRAINT datasource_run_status_valid CHECK (status IN ('running','success','failed','skipped'))
);

CREATE INDEX IF NOT EXISTS datasource_run_config_idx
    ON ingest.datasource_run (config_id, started_at DESC);

CREATE INDEX IF NOT EXISTS datasource_config_kind_idx
    ON ingest.datasource_config (kind, config_id);
CREATE INDEX IF NOT EXISTS datasource_config_template_id_idx
    ON ingest.datasource_config (template_id)
    WHERE template_id IS NOT NULL;

REVOKE ALL ON TABLE ingest.datasource_config FROM PUBLIC;
REVOKE ALL ON TABLE ingest.datasource_state FROM PUBLIC;
REVOKE ALL ON TABLE ingest.datasource_run FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON ingest.datasource_config TO transducer_ingest;
GRANT SELECT, INSERT, UPDATE, DELETE ON ingest.datasource_state TO transducer_ingest;
GRANT SELECT, INSERT, UPDATE, DELETE ON ingest.datasource_run TO transducer_ingest;
GRANT USAGE, SELECT ON SEQUENCE ingest.datasource_run_run_id_seq TO transducer_ingest;

COMMIT;
