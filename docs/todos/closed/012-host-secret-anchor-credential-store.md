# 012 - Host secret anchor and encrypted credential store

- Status: closed
- Priority: high
- Owner: unassigned
- Related: `docs/todos/open/006-datasource-module-foundation.md`, `docs/todos/open/010-datasource-config-admin-api.md`, `docs/todos/open/011-dashboard-datasource-config-page.md`, `docker-compose.yml`, `docs/operations.md`

## Goal

Provide a secure, UI-writable credential storage path for datasource API access by using a host secure-system master key plus an encrypted app-managed credential store.

## Scope

- **Confirmed design (#1):** use a host secure system on the VM as the master-key anchor (Docker secret / root-only host-mounted file), and store datasource credentials in an encrypted app-managed store.
- Define bootstrap/provisioning flow for the master key (create, mount into services, permissions, rotation/replace procedure).
- Implement encrypted credential-store abstraction:
  - encrypt/decrypt secret payloads in memory using the host-anchored master key;
  - persist only encrypted blobs + metadata (DB table preferred for audit/transactionality, or protected volume record if explicitly chosen).
- Define credential metadata schema (id/name/kind/provider/scope/created/updated/last_rotated/status/version) and secret payload handling rules.
- Integrate secret-provider resolution for runtime services (connector runner/worker/admin API) using `credential_ref` lookups.
- Add audit/logging rules: metadata-only logs/events, no plaintext secrets, redacted errors.
- Document backup/restore implications (encrypted records + master-key backup/recovery procedure; re-entry required if key is lost).

## Non-goals

- No external vault product integration required in v1 (keep provider interface extensible).
- No browser access to secrets or master key material.
- No plaintext secrets in git, config templates, logs, or API responses.
- No Windows Credential Manager dependency for VM runtime services (Windows host tooling may remain separate).

## Design questions / assumptions

- **Assumption:** DB-backed encrypted credential store is preferred over volume-only files because it supports metadata queries/status UI and transactional updates.
- **Assumption:** Docker secret / host-mounted file is the VM anchor for the master key in production; local dev may use an equivalent file-based key path.
- **Assumption:** secret values are write-only through admin API/CLI; reads return metadata/presence only.
- **Question:** choose encrypted store backing for v1: Postgres table vs protected volume file (recommended: Postgres table).
- **Question:** should credential records be scoped globally reusable or bound to a single datasource?
- **Question:** what key-rotation policy is required for v1 (manual rotate with re-encrypt job vs deferred)?

## Acceptance criteria

- [x] Master-key bootstrap is documented and wired for VM services via host secure-system anchor (Docker secret / host file).
- [x] Credential store persists encrypted secret blobs and metadata; plaintext secrets are never stored.
- [x] Runtime services can resolve `credential_ref` -> secret material in memory only.
- [x] Missing/invalid master key or undecryptable records fail with actionable, redacted errors.
- [x] Backup/restore docs cover encrypted-store + master-key recovery behavior.
- [x] Tests cover encrypt/decrypt round trip, metadata-only serialization/redaction, and missing-key/error handling.

## Files likely touched

- `ingest/transducer_ingest/datasources/secrets*.py` (new)
- `db/migrations/*_datasource_credentials*.sql` (if DB-backed)
- `docker-compose.yml`
- `.env.example`
- `docs/operations.md`
- `docs/architecture.md`
- `docs/data-model.md`

## Notes

This ticket is the security prerequisite for UI-driven API configuration; tickets 010/011 depend on it.
