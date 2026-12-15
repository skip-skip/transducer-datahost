-- 0005_dashboard_auth.sql
--
-- Dashboard local auth (email/password) with admin-created users.
-- Passwords are Argon2id hashes stored by the application.

CREATE SCHEMA IF NOT EXISTS dashboard_auth;

CREATE TABLE IF NOT EXISTS dashboard_auth.user_account (
    user_id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    email            text NOT NULL,
    email_normalized text NOT NULL UNIQUE,
    password_hash    text NOT NULL,
    role             text NOT NULL,
    is_active        boolean NOT NULL DEFAULT true,
    must_change_password boolean NOT NULL DEFAULT false,
    session_version  integer NOT NULL DEFAULT 1,
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now(),
    last_login_at    timestamptz,
    created_by       text,
    CONSTRAINT dashboard_user_email_not_blank CHECK (btrim(email) <> ''),
    CONSTRAINT dashboard_user_email_norm_not_blank CHECK (btrim(email_normalized) <> ''),
    CONSTRAINT dashboard_user_role_valid CHECK (role IN ('owner', 'editor')),
    CONSTRAINT dashboard_user_session_version_positive CHECK (session_version >= 1)
);

CREATE INDEX IF NOT EXISTS dashboard_user_role_idx
    ON dashboard_auth.user_account (role, is_active);

REVOKE ALL ON SCHEMA dashboard_auth FROM PUBLIC;
REVOKE ALL ON TABLE dashboard_auth.user_account FROM PUBLIC;
GRANT USAGE ON SCHEMA dashboard_auth TO transducer_dashboard;
GRANT SELECT, INSERT, UPDATE, DELETE ON dashboard_auth.user_account TO transducer_dashboard;
GRANT USAGE, SELECT ON SEQUENCE dashboard_auth.user_account_user_id_seq TO transducer_dashboard;
