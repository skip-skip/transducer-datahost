from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from .crypto import CredentialStoreError, decrypt_payload, encrypt_payload, load_master_key


@dataclass(frozen=True)
class CredentialMetadata:
    credential_id: str
    name: str
    kind: str
    provider: str
    scope: str | None
    created_at: str | None
    updated_at: str | None
    last_rotated_at: str | None
    status: str
    version: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "credential_id": self.credential_id,
            "name": self.name,
            "kind": self.kind,
            "provider": self.provider,
            "scope": self.scope,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "last_rotated_at": self.last_rotated_at,
            "status": self.status,
            "version": self.version,
        }


class DatasourceCredentialStore:
    """DB-backed encrypted credential store.

    Plaintext secret values are only returned by `resolve_secret()` for in-memory use.
    All list/get helpers return metadata only.
    """

    def __init__(self, conn: Any, *, master_key: bytes | None = None):
        self.conn = conn
        self._master_key = master_key

    @property
    def master_key(self) -> bytes:
        if self._master_key is None:
            self._master_key = load_master_key()
        return self._master_key

    def put_secret(
        self,
        *,
        credential_id: str,
        name: str,
        payload: dict[str, Any],
        kind: str = "generic",
        provider: str = "manual",
        scope: str | None = None,
        actor: str | None = None,
    ) -> CredentialMetadata:
        blob = encrypt_payload(payload, master_key=self.master_key)
        now = datetime.now(UTC)
        with self.conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO ingest.datasource_credential (
                    credential_id, name, kind, provider, scope, status, version,
                    secret_blob, created_at, updated_at, last_rotated_at, created_by, updated_by
                )
                VALUES (%s, %s, %s, %s, %s, 'active', 1, %s::jsonb, %s, %s, %s, %s, %s)
                ON CONFLICT (credential_id) DO UPDATE SET
                    name = EXCLUDED.name,
                    kind = EXCLUDED.kind,
                    provider = EXCLUDED.provider,
                    scope = EXCLUDED.scope,
                    status = 'active',
                    version = ingest.datasource_credential.version + 1,
                    secret_blob = EXCLUDED.secret_blob,
                    updated_at = EXCLUDED.updated_at,
                    last_rotated_at = EXCLUDED.last_rotated_at,
                    updated_by = EXCLUDED.updated_by
                RETURNING credential_id, name, kind, provider, scope, created_at, updated_at,
                          last_rotated_at, status, version
                """,
                (
                    credential_id,
                    name,
                    kind,
                    provider,
                    scope,
                    json.dumps(blob),
                    now,
                    now,
                    now,
                    actor,
                    actor,
                ),
            )
            row = cur.fetchone()
        if row is None:
            raise CredentialStoreError(
                "credential_store", credential_id, "failed to store credential"
            )
        return self._row_to_meta(row)

    def get_metadata(self, credential_id: str) -> CredentialMetadata | None:
        with self.conn.cursor() as cur:
            cur.execute(
                """
                SELECT credential_id, name, kind, provider, scope, created_at, updated_at,
                       last_rotated_at, status, version
                  FROM ingest.datasource_credential
                 WHERE credential_id = %s
                """,
                (credential_id,),
            )
            row = cur.fetchone()
        return self._row_to_meta(row) if row else None

    def list_metadata(self) -> list[CredentialMetadata]:
        with self.conn.cursor() as cur:
            cur.execute(
                """
                SELECT credential_id, name, kind, provider, scope, created_at, updated_at,
                       last_rotated_at, status, version
                  FROM ingest.datasource_credential
                 ORDER BY credential_id
                """
            )
            rows = cur.fetchall()
        return [self._row_to_meta(r) for r in rows]

    def resolve_secret(self, credential_id: str) -> dict[str, Any]:
        """Return decrypted payload in memory only."""
        with self.conn.cursor() as cur:
            cur.execute(
                """
                SELECT secret_blob, status
                  FROM ingest.datasource_credential
                 WHERE credential_id = %s
                """,
                (credential_id,),
            )
            row = cur.fetchone()
        if row is None:
            raise CredentialStoreError(
                "cred",
                credential_id,
                "credential reference was not found",
            )
        blob, status = row
        if status != "active":
            raise CredentialStoreError(
                "cred",
                credential_id,
                f"credential is not active (status={status})",
            )
        if isinstance(blob, str):
            blob = json.loads(blob)
        return decrypt_payload(blob, master_key=self.master_key)

    def delete(self, credential_id: str) -> bool:
        with self.conn.cursor() as cur:
            cur.execute(
                "DELETE FROM ingest.datasource_credential WHERE credential_id = %s",
                (credential_id,),
            )
            return cur.rowcount > 0

    @staticmethod
    def _row_to_meta(row: tuple[Any, ...]) -> CredentialMetadata:
        return CredentialMetadata(
            credential_id=str(row[0]),
            name=str(row[1]),
            kind=str(row[2]),
            provider=str(row[3]),
            scope=row[4],
            created_at=row[5].isoformat() if row[5] else None,
            updated_at=row[6].isoformat() if row[6] else None,
            last_rotated_at=row[7].isoformat() if row[7] else None,
            status=str(row[8]),
            version=int(row[9]),
        )
