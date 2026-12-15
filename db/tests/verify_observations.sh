#!/usr/bin/env bash
#
# verify_observations.sh -- Phase 10 acceptance checks for observation schema.
#
# Verifies the canonical result table, deferred provenance rules, curated view,
# source-file checks, and role boundaries. Safe to run repeatedly: all test
# rows use reserved names and are removed on exit.
#
# Connection settings are the same as db/tests/verify_phase1.sh.

set -euo pipefail

PSQL_BIN=${PSQL_BIN:-psql}
POSTGRES_HOST=${POSTGRES_HOST:-${PGHOST:-127.0.0.1}}
POSTGRES_PORT=${POSTGRES_PORT:-${PGPORT:-5432}}
POSTGRES_DB=${POSTGRES_DB:-${PGDATABASE:-transducer}}
POSTGRES_USER=${POSTGRES_USER:-${PGUSER:-transducer_admin}}
ADMIN_PASSWORD=${POSTGRES_PASSWORD:-${PGPASSWORD:-}}
UPLOAD_USER=${UPLOAD_USER:-transducer_upload}
UPLOAD_PASSWORD=${UPLOAD_PASSWORD:-}
INGEST_USER=${INGEST_USER:-transducer_ingest}
INGEST_PASSWORD=${INGEST_PASSWORD:-}
READ_USER=${READ_USER:-transducer_read}
READ_PASSWORD=${READ_PASSWORD:-}

PASSED=0
FAILED=0

pass() { PASSED=$((PASSED + 1)); printf 'ok   %s\n' "$1"; }
fail() { FAILED=$((FAILED + 1)); printf 'FAIL %s\n' "$1" >&2; }

admin_psql() {
    PGPASSWORD="$ADMIN_PASSWORD" "$PSQL_BIN" -X -q -w -v ON_ERROR_STOP=1 \
        -h "$POSTGRES_HOST" -p "$POSTGRES_PORT" -U "$POSTGRES_USER" -d "$POSTGRES_DB" "$@"
}

role_psql() {
    local role=$1 password=$2
    shift 2
    PGPASSWORD="$password" "$PSQL_BIN" -X -q -w -v ON_ERROR_STOP=1 \
        -h "$POSTGRES_HOST" -p "$POSTGRES_PORT" -U "$role" -d "$POSTGRES_DB" "$@"
}

query_admin() { admin_psql -Atc "$1"; }

check_bool() {
    local desc=$1 expected=$2 sql=$3 actual
    if ! actual=$(query_admin "$sql"); then
        fail "$desc (query failed)"
    elif [ "$actual" = "$expected" ]; then
        pass "$desc"
    else
        fail "$desc (expected $expected, got $actual)"
    fi
}

check_equal() {
    local desc=$1 expected=$2 actual=$3
    if [ "$actual" = "$expected" ]; then
        pass "$desc"
    else
        fail "$desc (expected '$expected', got '$actual')"
    fi
}

expect_success() {
    local desc=$1 role=$2 password=$3 sql=$4 output
    if output=$(role_psql "$role" "$password" -Atc "$sql" 2>&1); then
        pass "$desc"
    else
        fail "$desc ($output)"
    fi
}

expect_failure() {
    local desc=$1 pattern=$2 sql=$3 output status
    set +e
    output=$(admin_psql -Atc "$sql" 2>&1)
    status=$?
    set -e
    if [ "$status" -eq 0 ]; then
        fail "$desc (unexpectedly succeeded)"
    elif [ -n "$pattern" ] && ! printf '%s\n' "$output" | grep -Eiq -- "$pattern"; then
        fail "$desc (unexpected error: $output)"
    else
        pass "$desc"
    fi
}

expect_role_failure() {
    local desc=$1 role=$2 password=$3 pattern=$4 sql=$5 output status
    set +e
    output=$(role_psql "$role" "$password" -Atc "$sql" 2>&1)
    status=$?
    set -e
    if [ "$status" -eq 0 ]; then
        fail "$desc (unexpectedly succeeded)"
    elif [ -n "$pattern" ] && ! printf '%s\n' "$output" | grep -Eiq -- "$pattern"; then
        fail "$desc (unexpected error: $output)"
    else
        pass "$desc"
    fi
}

# ---------------------------------------------------------------------------
# Configuration and connectivity
# ---------------------------------------------------------------------------
if ! command -v "$PSQL_BIN" >/dev/null 2>&1; then
    printf 'psql not found: %s\n' "$PSQL_BIN" >&2
    exit 2
fi
if [ -z "$ADMIN_PASSWORD" ] || [ -z "$UPLOAD_PASSWORD" ] || \
   [ -z "$INGEST_PASSWORD" ] || [ -z "$READ_PASSWORD" ]; then
    printf 'POSTGRES_PASSWORD, UPLOAD_PASSWORD, INGEST_PASSWORD, and READ_PASSWORD must be set\n' >&2
    exit 2
fi
case "$POSTGRES_DB" in
    *_test|*_test_*) ;;
    *)
        if [ "${ALLOW_NON_TEST_DB:-0}" != "1" ]; then
            printf "refusing to run against non-test database '%s' (set ALLOW_NON_TEST_DB=1)\n" \
                "$POSTGRES_DB" >&2
            exit 2
        fi
        ;;
esac
if ! admin_psql -Atc "SELECT 1" >/dev/null 2>&1; then
    printf 'cannot connect as %s to %s at %s:%s\n' \
        "$POSTGRES_USER" "$POSTGRES_DB" "$POSTGRES_HOST" "$POSTGRES_PORT" >&2
    exit 2
fi

TEST_LOCATION='__verify_observation__'
TEST_WRONG_LOCATION='__verify_observation_wrong__'
TEST_SERIAL='__verify_observation__'
TEST_FILENAME='__verify_observation.json'
TEST_SHA='1111111111111111111111111111111111111111111111111111111111111111'
TEST_MISSING_KEY='__verify_observation_missing_subtype__'

cleanup() {
    admin_psql -Atc "
        BEGIN;
        DELETE FROM observation.result
         WHERE source_record_key LIKE '__verify_observation%';
        DELETE FROM observation.source_instrument
         WHERE source_event_id IN (
             SELECT source_event_id FROM observation.source_event
              WHERE source_key LIKE '__verify_observation%'
         );
        DELETE FROM observation.source_field
         WHERE source_event_id IN (
             SELECT source_event_id FROM observation.source_event
              WHERE source_key LIKE '__verify_observation%'
         );
        DELETE FROM observation.source_sampler
         WHERE source_event_id IN (
             SELECT source_event_id FROM observation.source_event
              WHERE source_key LIKE '__verify_observation%'
         );
        DELETE FROM observation.source_lab
         WHERE source_event_id IN (
             SELECT source_event_id FROM observation.source_event
              WHERE source_key LIKE '__verify_observation%'
         );
        DELETE FROM observation.lab_sample
         WHERE sample_reference LIKE '__verify_observation%';
        DELETE FROM observation.source_event
         WHERE source_key LIKE '__verify_observation%';
        DELETE FROM observation.source_file
         WHERE sha256 IN ('$TEST_SHA');
        DELETE FROM observation.lab_order
         WHERE order_number LIKE '__verify_observation%';
        DELETE FROM observation.person
         WHERE code LIKE '__verify_observation%';
        DELETE FROM observation.laboratory
         WHERE code LIKE '__verify_observation%';
        DELETE FROM observation.instrument_channel
         WHERE serial_number = '$TEST_SERIAL';
        DELETE FROM observation.instrument
         WHERE serial_number = '$TEST_SERIAL';
        DELETE FROM observation.location
         WHERE name IN ('$TEST_LOCATION', '$TEST_WRONG_LOCATION');
        DELETE FROM ingest.job WHERE sha256 = '$TEST_SHA';
        COMMIT;
    " >/dev/null 2>&1 || true
}
trap cleanup EXIT
cleanup

printf 'Verifying observation schema on %s:%s as %s\n\n' \
    "$POSTGRES_HOST" "$POSTGRES_PORT" "$POSTGRES_USER"

# ---------------------------------------------------------------------------
# Structure and reference data
# ---------------------------------------------------------------------------
check_bool 'observation.result exists as a partitioned table' 't' \
    "SELECT relkind = 'p' FROM pg_class WHERE oid = 'observation.result'::regclass;"
check_bool 'observation.v_result exists' 't' \
    "SELECT to_regclass('observation.v_result') IS NOT NULL;"
check_bool 'v_result exposes only current rows' 't' \
    "SELECT pg_get_viewdef('observation.v_result', true) LIKE '%r.is_current%';"
check_equal 'five source types are seeded' '5' \
    "SELECT count(*) FROM observation.source_type;"
check_bool 'parameter/unit compatibility is enforced' 't' \
    "SELECT EXISTS (
         SELECT 1 FROM pg_constraint
          WHERE conname = 'result_unit_allowed'
            AND conrelid = 'observation.result'::regclass
     );"
check_bool 'ingest job file ids reference observation.source_file' 't' \
    "SELECT confrelid = 'observation.source_file'::regclass
       FROM pg_constraint
      WHERE conname = 'job_source_file_id_fkey';"
check_equal 'no legacy placeholder source files were created' '0' \
    "SELECT count(*) FROM observation.source_file
      WHERE extra ? 'legacy_import_file_id';"


# ---------------------------------------------------------------------------
# Role boundaries
# ---------------------------------------------------------------------------
check_bool 'upload has no USAGE on observation' 'f' \
    "SELECT has_schema_privilege('$UPLOAD_USER', 'observation', 'USAGE');"
check_bool 'ingest can write observation.result' 't' \
    "SELECT has_table_privilege('$INGEST_USER', 'observation.result', 'INSERT');"
check_bool 'read has no SELECT on observation.result' 'f' \
    "SELECT has_table_privilege('$READ_USER', 'observation.result', 'SELECT');"
check_bool 'read can SELECT observation.v_result' 't' \
    "SELECT has_table_privilege('$READ_USER', 'observation.v_result', 'SELECT');"
check_bool 'ingest can write observation dimension rows' 't' \
    "SELECT has_table_privilege('$INGEST_USER', 'observation.location', 'INSERT')
       AND has_table_privilege('$INGEST_USER', 'observation.instrument', 'INSERT')
       AND has_table_privilege('$INGEST_USER', 'observation.person', 'INSERT');"
check_bool 'ingest can execute observation trigger helpers' 't' \
    "SELECT has_function_privilege('$INGEST_USER',
        'observation.check_source_subtype(bigint)', 'EXECUTE');"
check_equal 'current results are unique on every partition' '17' \
    "SELECT count(*) FROM pg_indexes
      WHERE schemaname = 'observation'
        AND tablename LIKE 'result_%'
        AND indexname LIKE '%_current_unique_idx';"
expect_success 'read can query the curated view' "$READ_USER" "$READ_PASSWORD" \
    "SELECT count(*) FROM observation.v_result;"
expect_role_failure 'read cannot write observation.result' \
    "$READ_USER" "$READ_PASSWORD" 'permission denied' \
    "INSERT INTO observation.result (observed_at, location_id, parameter_id, unit_id,
        observation_key, source_event_id, source_record_key)
     VALUES (now(), 1, 1, 1, '__verify_observation_read__', 1, '__verify_observation_read__');"

# ---------------------------------------------------------------------------
# Database-enforced typing and provenance
# ---------------------------------------------------------------------------
admin_psql -Atc "
DO \$\$
DECLARE
    v_location integer;
    v_source_file bigint;
    v_source_event bigint;
    v_detection bigint;
BEGIN
    INSERT INTO observation.location (code, name, base_location, timezone)
    VALUES ('$TEST_LOCATION', '$TEST_LOCATION', '$TEST_LOCATION', 'America/New_York')
    RETURNING location_id INTO v_location;

    INSERT INTO observation.source_file
        (source_type_id, filename, sha256, byte_size, status)
    SELECT source_type_id, '$TEST_FILENAME', '$TEST_SHA', 10, 'imported'
      FROM observation.source_type WHERE code = 'instrument_continuous'
    RETURNING source_file_id INTO v_source_file;

    INSERT INTO observation.source_event
        (source_type_id, source_key, source_file_id, location_id, event_at)
    SELECT source_type_id, '$TEST_LOCATION', v_source_file, v_location,
           '2026-01-15 17:00:00+00'::timestamptz
      FROM observation.source_type WHERE code = 'instrument_continuous'
    RETURNING source_event_id INTO v_source_event;

    INSERT INTO observation.source_instrument
        (source_event_id, acquisition_mode)
    VALUES (v_source_event, 'continuous');

    SELECT detection_flag_id INTO v_detection
      FROM observation.detection_flag WHERE code = 'not_detected';

    INSERT INTO observation.result (
        observed_at, location_id, parameter_id, unit_id, observation_key,
        source_event_id, source_file_id, value_kind, value_num, detection_flag_id,
        reporting_limit, source_record_key
    )
    SELECT '2026-01-15 17:00:00+00'::timestamptz, v_location, p.parameter_id, u.unit_id,
           '$TEST_LOCATION:valid', v_source_event, v_source_file, 'numeric', 1.25,
           NULL, NULL, '$TEST_LOCATION:valid'
      FROM observation.parameter p
      JOIN observation.unit u ON u.code = 'm'
     WHERE p.code = 'LEVEL';

    BEGIN
        INSERT INTO observation.result (
            observed_at, location_id, parameter_id, unit_id, observation_key,
            source_event_id, source_file_id, value_kind, value_num,
            detection_flag_id, reporting_limit, source_record_key
        )
        SELECT '2026-01-15 17:00:00+00'::timestamptz, v_location, p.parameter_id, u.unit_id,
               '$TEST_LOCATION:bad-shape', v_source_event, v_source_file, 'nondetect', 1.25,
               v_detection, 1.0, '$TEST_LOCATION:bad-shape'
          FROM observation.parameter p
          JOIN observation.unit u ON u.code = 'm'
         WHERE p.code = 'LEVEL';
        RAISE EXCEPTION 'value-shape CHECK did not fire';
    EXCEPTION WHEN check_violation THEN
        NULL;
    END;
END \$\$;
"
pass 'typed value CHECK rejects a nondetect with a numeric value'

expect_failure 'composite parameter/unit FK rejects an incompatible unit' 'foreign key' \
    "DO \$\$
     DECLARE
         v_location integer;
         v_source_event bigint;
     BEGIN
         SELECT location_id INTO v_location FROM observation.location
          WHERE code = '$TEST_LOCATION';
         SELECT source_event_id INTO v_source_event FROM observation.source_event
          WHERE source_key = '$TEST_LOCATION';
         INSERT INTO observation.result (
             observed_at, location_id, parameter_id, unit_id, observation_key,
             source_event_id, source_record_key, value_kind, value_num
         )
         SELECT '2026-01-15 17:00:00+00'::timestamptz, v_location, p.parameter_id, u.unit_id,
                '$TEST_LOCATION:bad-unit', v_source_event, '$TEST_LOCATION:bad-unit',
                'numeric', 1.25
           FROM observation.parameter p
           JOIN observation.unit u ON u.code = '°C'
          WHERE p.code = 'LEVEL';
     END \$\$;"

expect_failure 'source event requires a matching subtype' 'missing its matching subtype' \
    "INSERT INTO observation.source_event (source_type_id, source_key)
     SELECT source_type_id, '$TEST_MISSING_KEY'
       FROM observation.source_type WHERE code = 'direct_observation';"

expect_failure 'lab result location/time must match its sample' 'lab result must use sample' \
    "DO \$\$
     DECLARE
         v_location integer;
         v_wrong_location integer;
         v_collection bigint;
         v_person bigint;
         v_order bigint;
         v_sample bigint;
         v_lab_source bigint;
         v_lab bigint;
     BEGIN
         INSERT INTO observation.location (code, name, base_location, timezone)
         VALUES ('$TEST_WRONG_LOCATION', '$TEST_WRONG_LOCATION', '$TEST_WRONG_LOCATION', 'America/New_York')
         RETURNING location_id INTO v_wrong_location;

         SELECT location_id INTO v_location FROM observation.location
          WHERE code = '$TEST_LOCATION';

         INSERT INTO observation.person (code, full_name)
         VALUES ('$TEST_LOCATION', 'Verify Observer')
         RETURNING person_id INTO v_person;

         INSERT INTO observation.source_event
             (source_type_id, source_key, location_id, event_at)
         SELECT source_type_id, '$TEST_LOCATION:collection', v_location,
                '2026-01-15 09:00:00+00'::timestamptz
           FROM observation.source_type WHERE code = 'direct_observation'
         RETURNING source_event_id INTO v_collection;

         INSERT INTO observation.source_field (source_event_id, observer_id)
         VALUES (v_collection, v_person);

         INSERT INTO observation.laboratory (code, name)
         VALUES ('$TEST_LOCATION', 'Verify Lab')
         RETURNING laboratory_id INTO v_lab;

         INSERT INTO observation.lab_order (order_number, laboratory_id)
         VALUES ('$TEST_LOCATION:order', v_lab)
         RETURNING lab_order_id INTO v_order;

         INSERT INTO observation.lab_sample
             (lab_order_id, sample_reference, location_id, collected_at, collection_source_id)
         VALUES (v_order, '$TEST_LOCATION:sample', v_location,
                 '2026-01-15 09:00:00+00'::timestamptz, v_collection)
         RETURNING sample_id INTO v_sample;

         INSERT INTO observation.source_event
             (source_type_id, source_key, location_id, event_at)
         SELECT source_type_id, '$TEST_LOCATION:lab-result', v_location,
                '2026-01-15 09:00:00+00'::timestamptz
           FROM observation.source_type WHERE code = 'lab_order'
         RETURNING source_event_id INTO v_lab_source;

         INSERT INTO observation.source_lab (source_event_id, sample_id)
         VALUES (v_lab_source, v_sample);

         INSERT INTO observation.result (
             observed_at, location_id, parameter_id, unit_id, observation_key,
             source_event_id, source_record_key, value_kind, value_num
         )
         SELECT '2026-01-15 09:00:00+00'::timestamptz, v_wrong_location, p.parameter_id,
                u.unit_id, '$TEST_LOCATION:bad-lab', v_lab_source,
                '$TEST_LOCATION:bad-lab', 'numeric', 1.0
           FROM observation.parameter p
           JOIN observation.unit u ON u.code = 'µg/L'
          WHERE p.code = 'ARSENIC';
     END \$\$;"

# ---------------------------------------------------------------------------
# Hash-aware duplicate detection
# ---------------------------------------------------------------------------
check_equal 'file_known finds an observation source file hash' 't' \
    "SELECT ingest.file_known('$TEST_SHA');"
check_equal 'file_known rejects an unknown hash' 'f' \
    "SELECT ingest.file_known('ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff');"

printf '\n%d passed, %d failed\n' "$PASSED" "$FAILED"
[ "$FAILED" -eq 0 ]
