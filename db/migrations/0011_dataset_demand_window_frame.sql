-- 0011_dataset_demand_window_frame.sql
-- Destructive reset acceptable: replace aggregation_window with explicit window spec + frame.
-- Applied by transducer_ingest.service.migrate inside its own transaction.

-- dataset demand: add explicit window/frame fields
ALTER TABLE ingest.dataset_demand
  ADD COLUMN IF NOT EXISTS window_days integer,
  ADD COLUMN IF NOT EXISTS window_end_mode text,
  ADD COLUMN IF NOT EXISTS window_end_date date,
  ADD COLUMN IF NOT EXISTS frame jsonb;

-- backfill from legacy aggregation_window (treated as frame) with default 1-day sliding window
UPDATE ingest.dataset_demand
SET
  window_days = COALESCE(window_days, 1),
  window_end_mode = COALESCE(window_end_mode, 'today'),
  window_end_date = NULL,
  frame = COALESCE(frame, aggregation_window, '{"size":1,"unit":"hour"}'::jsonb)
WHERE frame IS NULL OR window_days IS NULL OR window_end_mode IS NULL;

ALTER TABLE ingest.dataset_demand
  ALTER COLUMN window_days SET NOT NULL,
  ALTER COLUMN window_end_mode SET NOT NULL,
  ALTER COLUMN frame SET NOT NULL;

ALTER TABLE ingest.dataset_demand
  DROP CONSTRAINT IF EXISTS dataset_demand_agg_window_is_object,
  DROP CONSTRAINT IF EXISTS dataset_demand_window_days_positive,
  DROP CONSTRAINT IF EXISTS dataset_demand_window_end_mode_valid,
  DROP CONSTRAINT IF EXISTS dataset_demand_window_end_date_valid,
  DROP CONSTRAINT IF EXISTS dataset_demand_frame_is_object;

ALTER TABLE ingest.dataset_demand
  ADD CONSTRAINT dataset_demand_window_days_positive CHECK (window_days >= 1),
  ADD CONSTRAINT dataset_demand_window_end_mode_valid CHECK (window_end_mode IN ('today','fixed_date')),
  ADD CONSTRAINT dataset_demand_window_end_date_valid CHECK (
    (window_end_mode = 'fixed_date' AND window_end_date IS NOT NULL)
    OR (window_end_mode = 'today' AND window_end_date IS NULL)
  ),
  ADD CONSTRAINT dataset_demand_frame_is_object CHECK (jsonb_typeof(frame) = 'object');

-- drop legacy column
ALTER TABLE ingest.dataset_demand DROP COLUMN IF EXISTS aggregation_window;

-- cache metadata: align naming to frame and add window spec metadata
ALTER TABLE cache.dataset_window
  ADD COLUMN IF NOT EXISTS frame jsonb,
  ADD COLUMN IF NOT EXISTS window_spec jsonb;

UPDATE cache.dataset_window
SET frame = COALESCE(frame, aggregation_window, '{"size":1,"unit":"hour"}'::jsonb),
    window_spec = COALESCE(window_spec, '{"window_days":1,"window_end_mode":"today","window_end_date":null}'::jsonb)
WHERE frame IS NULL OR window_spec IS NULL;

ALTER TABLE cache.dataset_window
  ALTER COLUMN frame SET NOT NULL,
  ALTER COLUMN window_spec SET NOT NULL;

ALTER TABLE cache.dataset_window
  DROP CONSTRAINT IF EXISTS dataset_window_frame_is_object,
  DROP CONSTRAINT IF EXISTS dataset_window_spec_is_object;
ALTER TABLE cache.dataset_window
  ADD CONSTRAINT dataset_window_frame_is_object CHECK (jsonb_typeof(frame) = 'object'),
  ADD CONSTRAINT dataset_window_spec_is_object CHECK (jsonb_typeof(window_spec) = 'object');

-- The existing view depends on aggregation_window; recreate it below after the drop.
DROP VIEW IF EXISTS cache.v_materialized_window;
ALTER TABLE cache.dataset_window DROP COLUMN IF EXISTS aggregation_window;

-- refresh view
CREATE VIEW cache.v_materialized_window AS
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

REVOKE ALL ON cache.v_materialized_window FROM PUBLIC;
GRANT SELECT ON cache.v_materialized_window TO transducer_read;
