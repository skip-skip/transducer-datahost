-- 10_dataset_demand.sql
\set ON_ERROR_STOP on
BEGIN;

CREATE TABLE IF NOT EXISTS ingest.dataset_demand (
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
    window_days             integer NOT NULL DEFAULT 1,
    window_end_mode         text NOT NULL DEFAULT 'today',
    window_end_date         date,
    frame                   jsonb NOT NULL DEFAULT '{"size":1,"unit":"hour"}'::jsonb,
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
    CONSTRAINT dataset_demand_frame_is_object CHECK (jsonb_typeof(frame) = 'object'),
    CONSTRAINT dataset_demand_window_days_positive CHECK (window_days >= 1),
    CONSTRAINT dataset_demand_window_end_mode_valid CHECK (window_end_mode IN ('today','fixed_date')),
    CONSTRAINT dataset_demand_window_end_date_valid CHECK (
        (window_end_mode = 'fixed_date' AND window_end_date IS NOT NULL)
        OR (window_end_mode = 'today' AND window_end_date IS NULL)
    ),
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

REVOKE ALL ON TABLE ingest.dataset_demand FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON ingest.dataset_demand TO transducer_ingest;

COMMIT;
