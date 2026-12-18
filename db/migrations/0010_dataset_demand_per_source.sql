-- 0010_dataset_demand_per_source.sql
--
-- Rebuild dataset demand as inferred per-dataset-source declarations.
-- Destructive migration: existing manual demand rows are discarded.

DROP TABLE IF EXISTS ingest.dataset_demand CASCADE;

CREATE TABLE ingest.dataset_demand (
    dataset_id              text NOT NULL,
    target_source_id        text NOT NULL REFERENCES ingest.datasource_config (config_id) ON DELETE RESTRICT,
    name                    text NOT NULL,
    enabled                 boolean NOT NULL DEFAULT true,
    owner                   text,
    description             text,
    tags                    jsonb NOT NULL DEFAULT '{}'::jsonb,
    target_capability_id    text NOT NULL,
    refresh_interval_hours  integer NOT NULL,
    aggregation_method      text NOT NULL,
    aggregation_window      jsonb NOT NULL,
    filter_definition       jsonb NOT NULL DEFAULT '[]'::jsonb,
    freshness_policy        jsonb NOT NULL DEFAULT '{}'::jsonb,
    retention_policy        jsonb NOT NULL DEFAULT '{}'::jsonb,
    metadata                jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at              timestamptz NOT NULL DEFAULT now(),
    updated_at              timestamptz NOT NULL DEFAULT now(),
    created_by              text,
    updated_by              text,
    PRIMARY KEY (dataset_id, target_source_id),
    CONSTRAINT dataset_demand_id_not_blank CHECK (btrim(dataset_id) <> ''),
    CONSTRAINT dataset_demand_name_not_blank CHECK (btrim(name) <> ''),
    CONSTRAINT dataset_demand_target_source_not_blank CHECK (btrim(target_source_id) <> ''),
    CONSTRAINT dataset_demand_target_capability_not_blank CHECK (btrim(target_capability_id) <> ''),
    CONSTRAINT dataset_demand_refresh_hours_positive CHECK (refresh_interval_hours >= 1),
    CONSTRAINT dataset_demand_agg_method_not_blank CHECK (btrim(aggregation_method) <> ''),
    CONSTRAINT dataset_demand_filter_is_array CHECK (jsonb_typeof(filter_definition) = 'array'),
    CONSTRAINT dataset_demand_agg_window_is_object CHECK (jsonb_typeof(aggregation_window) = 'object'),
    CONSTRAINT dataset_demand_freshness_is_object CHECK (jsonb_typeof(freshness_policy) = 'object'),
    CONSTRAINT dataset_demand_retention_is_object CHECK (jsonb_typeof(retention_policy) = 'object'),
    CONSTRAINT dataset_demand_tags_is_object CHECK (jsonb_typeof(tags) = 'object')
);

CREATE INDEX IF NOT EXISTS dataset_demand_enabled_idx
    ON ingest.dataset_demand (enabled, target_source_id);
CREATE INDEX IF NOT EXISTS dataset_demand_target_idx
    ON ingest.dataset_demand (target_source_id, target_capability_id);
CREATE INDEX IF NOT EXISTS dataset_demand_dataset_idx
    ON ingest.dataset_demand (dataset_id);

-- Cache metadata previously FK'd to dataset_demand(dataset_id); recreate without FK.
ALTER TABLE cache.dataset_window DROP CONSTRAINT IF EXISTS dataset_window_dataset_id_fkey;

REVOKE ALL ON TABLE ingest.dataset_demand FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON ingest.dataset_demand TO transducer_ingest;
