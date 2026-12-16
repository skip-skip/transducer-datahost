-- 0008_datasource_template_instance.sql
--
-- Add datasource template/instance model fields.
-- Existing rows backfill as runnable instances (no template reference).

ALTER TABLE ingest.datasource_config
    ADD COLUMN IF NOT EXISTS kind text NOT NULL DEFAULT 'instance',
    ADD COLUMN IF NOT EXISTS template_id text REFERENCES ingest.datasource_config (config_id) ON DELETE RESTRICT,
    ADD COLUMN IF NOT EXISTS instance_bindings jsonb NOT NULL DEFAULT '{}'::jsonb,
    ADD COLUMN IF NOT EXISTS instance_overrides jsonb NOT NULL DEFAULT '{}'::jsonb;

-- Backfill/normalize existing rows defensively.
UPDATE ingest.datasource_config
   SET kind = 'instance'
 WHERE kind IS NULL OR btrim(kind) = '';

UPDATE ingest.datasource_config
   SET instance_bindings = '{}'::jsonb
 WHERE instance_bindings IS NULL;

UPDATE ingest.datasource_config
   SET instance_overrides = '{}'::jsonb
 WHERE instance_overrides IS NULL;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'datasource_config_kind_valid'
    ) THEN
        ALTER TABLE ingest.datasource_config
            ADD CONSTRAINT datasource_config_kind_valid
            CHECK (kind IN ('template', 'instance'));
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'datasource_config_template_shape_valid'
    ) THEN
        ALTER TABLE ingest.datasource_config
            ADD CONSTRAINT datasource_config_template_shape_valid
            CHECK (
                (kind = 'template' AND template_id IS NULL)
                OR
                (kind = 'instance')
            );
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'datasource_config_instance_bindings_object'
    ) THEN
        ALTER TABLE ingest.datasource_config
            ADD CONSTRAINT datasource_config_instance_bindings_object
            CHECK (jsonb_typeof(instance_bindings) = 'object');
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'datasource_config_instance_overrides_object'
    ) THEN
        ALTER TABLE ingest.datasource_config
            ADD CONSTRAINT datasource_config_instance_overrides_object
            CHECK (jsonb_typeof(instance_overrides) = 'object');
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'datasource_config_template_id_not_self'
    ) THEN
        ALTER TABLE ingest.datasource_config
            ADD CONSTRAINT datasource_config_template_id_not_self
            CHECK (template_id IS NULL OR template_id <> config_id);
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS datasource_config_kind_idx
    ON ingest.datasource_config (kind, config_id);
CREATE INDEX IF NOT EXISTS datasource_config_template_id_idx
    ON ingest.datasource_config (template_id)
    WHERE template_id IS NOT NULL;
