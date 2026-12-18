-- 11_cache_demand.sql
-- Demand-controlled cache/materialization metadata (ticket 018, extended by ticket 035).
\set ON_ERROR_STOP on
BEGIN;

CREATE SCHEMA IF NOT EXISTS cache AUTHORIZATION CURRENT_USER;

CREATE TABLE IF NOT EXISTS cache.dataset_window (
    dataset_window_id     bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    dataset_id            text NOT NULL,
    source_id             text NOT NULL REFERENCES ingest.datasource_config (config_id) ON DELETE RESTRICT,
    capability_id         text NOT NULL,
    window_start          timestamptz NOT NULL,
    window_end            timestamptz NOT NULL,
    aggregation_method    text NOT NULL,
    frame                 jsonb NOT NULL DEFAULT '{}'::jsonb,
    window_spec           jsonb NOT NULL DEFAULT '{"window_days":1,"window_end_mode":"today","window_end_date":null}'::jsonb,
    job_key               text NOT NULL,
    active_ref            boolean NOT NULL DEFAULT true,
    stale                 boolean NOT NULL DEFAULT false,
    last_planned_at       timestamptz,
    last_refreshed_at     timestamptz,
    last_accessed_at      timestamptz,
    stale_after           timestamptz,
    retire_after          timestamptz,
    retired_at            timestamptz,
    replayable            boolean NOT NULL DEFAULT true,
    last_payload_sha256   text,
    last_source_file_id   bigint,
    rows_materialized     integer NOT NULL DEFAULT 0,
    bytes_materialized    bigint NOT NULL DEFAULT 0,
    metadata              jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at            timestamptz NOT NULL DEFAULT now(),
    updated_at            timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT dataset_window_bounds_valid CHECK (window_end > window_start),
    CONSTRAINT dataset_window_job_key_not_blank CHECK (btrim(job_key) <> ''),
    CONSTRAINT dataset_window_frame_is_object CHECK (jsonb_typeof(frame) = 'object'),
    CONSTRAINT dataset_window_spec_is_object CHECK (jsonb_typeof(window_spec) = 'object'),
    CONSTRAINT dataset_window_unique UNIQUE (dataset_id, job_key)
);

CREATE INDEX IF NOT EXISTS dataset_window_active_idx
    ON cache.dataset_window (active_ref, stale, retire_after);
CREATE INDEX IF NOT EXISTS dataset_window_source_idx
    ON cache.dataset_window (source_id, capability_id, window_start DESC);
CREATE INDEX IF NOT EXISTS dataset_window_dataset_idx
    ON cache.dataset_window (dataset_id, updated_at DESC);

-- Materialization provenance link. GC may delete retired link rows; it must not
-- delete observation.* source/result rows.
CREATE TABLE IF NOT EXISTS cache.dataset_window_payload (
    dataset_window_id bigint NOT NULL REFERENCES cache.dataset_window (dataset_window_id) ON DELETE CASCADE,
    source_file_id    bigint NOT NULL REFERENCES observation.source_file (source_file_id) ON DELETE RESTRICT,
    payload_sha256    text,
    rows_loaded       integer NOT NULL DEFAULT 0,
    recorded_at       timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (dataset_window_id, source_file_id)
);

CREATE TABLE IF NOT EXISTS cache.gc_run (
    gc_run_id        bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    started_at       timestamptz NOT NULL DEFAULT now(),
    finished_at      timestamptz,
    status           text NOT NULL DEFAULT 'running',
    dry_run          boolean NOT NULL DEFAULT false,
    stale_marked     integer NOT NULL DEFAULT 0,
    windows_retired  integer NOT NULL DEFAULT 0,
    links_deleted    bigint NOT NULL DEFAULT 0,
    bytes_reclaimed  bigint NOT NULL DEFAULT 0,
    summary          jsonb NOT NULL DEFAULT '{}'::jsonb,
    error            text,
    CONSTRAINT cache_gc_status_valid CHECK (status IN ('running','success','failed'))
);

CREATE OR REPLACE VIEW cache.v_materialized_window AS
SELECT
    w.dataset_window_id,
    w.dataset_id,
    w.source_id,
    w.capability_id,
    w.window_start,
    w.window_end,
    w.aggregation_method,
    w.frame,
    w.window_spec,
    w.job_key,
    w.active_ref,
    w.stale,
    w.last_planned_at,
    w.last_refreshed_at,
    w.last_accessed_at,
    w.stale_after,
    w.retire_after,
    w.retired_at,
    w.replayable,
    w.last_payload_sha256,
    w.last_source_file_id,
    w.rows_materialized,
    w.bytes_materialized,
    w.updated_at
FROM cache.dataset_window w;

REVOKE ALL ON SCHEMA cache FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA cache FROM PUBLIC;
GRANT USAGE ON SCHEMA cache TO transducer_ingest, transducer_read;
GRANT SELECT, INSERT, UPDATE, DELETE ON cache.dataset_window TO transducer_ingest;
GRANT SELECT, INSERT, UPDATE, DELETE ON cache.dataset_window_payload TO transducer_ingest;
GRANT SELECT, INSERT, UPDATE ON cache.gc_run TO transducer_ingest;
GRANT USAGE, SELECT ON SEQUENCE cache.dataset_window_dataset_window_id_seq TO transducer_ingest;
GRANT USAGE, SELECT ON SEQUENCE cache.gc_run_gc_run_id_seq TO transducer_ingest;
GRANT SELECT ON cache.dataset_window, cache.dataset_window_payload, cache.gc_run, cache.v_materialized_window TO transducer_read;

COMMIT;
