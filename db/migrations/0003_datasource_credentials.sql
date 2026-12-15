-- 0003_datasource_credentials.sql
--
-- Encrypted datasource credential metadata/blob store for API datasource configs.
-- Secret values are encrypted application-side (AES-256-GCM) using a host-anchored
-- master key; this table stores only encrypted blobs and non-secret metadata.

CREATE TABLE IF NOT EXISTS ingest.datasource_credential (
    credential_id    text PRIMARY KEY,
    name             text NOT NULL,
    kind             text NOT NULL DEFAULT 'generic',
    provider         text NOT NULL DEFAULT 'manual',
    scope            text,
    status           text NOT NULL DEFAULT 'active',
    version          integer NOT NULL DEFAULT 1,
    secret_blob      jsonb NOT NULL,
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now(),
    last_rotated_at  timestamptz,
    created_by       text,
    updated_by       text,
    CONSTRAINT datasource_credential_id_not_blank CHECK (btrim(credential_id) <> ''),
    CONSTRAINT datasource_credential_name_not_blank CHECK (btrim(name) <> ''),
    CONSTRAINT datasource_credential_status_valid CHECK (
        status IN ('active', 'disabled', 'revoked')
    ),
    CONSTRAINT datasource_credential_version_positive CHECK (version >= 1)
);

CREATE INDEX IF NOT EXISTS datasource_credential_status_idx
    ON ingest.datasource_credential (status, updated_at DESC);

REVOKE ALL ON TABLE ingest.datasource_credential FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON ingest.datasource_credential TO transducer_ingest;
-- upload role intentionally has no access.
