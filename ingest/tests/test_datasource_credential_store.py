from __future__ import annotations

import json

import pytest

from transducer_ingest.datasources.crypto import (
    CredentialStoreError,
    decrypt_payload,
    encrypt_payload,
    generate_master_key,
    load_master_key,
)
from transducer_ingest.datasources.models import SecretRef
from transducer_ingest.datasources.secrets import CredentialStoreSecretProvider, SecretResolver


def test_encrypt_decrypt_round_trip():
    key = generate_master_key()
    blob = encrypt_payload({"username": "u1", "password": "p-secret"}, master_key=key)
    assert "p-secret" not in json.dumps(blob)
    assert blob["version"] == "v1"
    out = decrypt_payload(blob, master_key=key)
    assert out == {"username": "u1", "password": "p-secret"}


def test_decrypt_wrong_key_is_redacted():
    blob = encrypt_payload({"password": "p-secret"}, master_key=generate_master_key())
    with pytest.raises(CredentialStoreError) as exc:
        decrypt_payload(blob, master_key=generate_master_key())
    msg = str(exc)
    assert "p-secret" not in msg
    assert "could not be decrypted" in msg.lower()


def test_load_master_key_missing_file(tmp_path):
    missing = tmp_path / "nope.key"
    with pytest.raises(CredentialStoreError) as exc:
        load_master_key(key_file=missing, allow_inline_env=False)
    assert "not found" in str(exc).lower()


def test_load_master_key_bad_length(tmp_path):
    p = tmp_path / "k.key"
    p.write_bytes(b"short")
    with pytest.raises(CredentialStoreError) as exc:
        load_master_key(key_file=p, allow_inline_env=False)
    assert "32" in str(exc)


class FakeStore:
    def __init__(self, payload):
        self.payload = payload

    def resolve_secret(self, credential_id):
        assert credential_id == "mace-creds"
        return self.payload

    def get_metadata(self, credential_id):
        class M:
            status = "active"

        return M() if credential_id == "mace-creds" else None


def test_cred_provider_resolves_field_without_leaking():
    provider = CredentialStoreSecretProvider(
        store=FakeStore({"username": "u1", "password": "p-secret"})
    )
    ref = SecretRef(provider="cred", name="mace-creds:password", raw="cred:mace-creds:password")
    assert provider.resolve(ref) == "p-secret"
    desc = provider.describe(ref)
    assert desc["provider"] == "cred"
    assert desc["configured"] == "True"
    assert "p-secret" not in json.dumps(desc)


def test_cred_provider_missing_store_redacted():
    resolver = SecretResolver(credential_store=None)
    ref = SecretRef(provider="cred", name="missing:value", raw="cred:missing:value")
    with pytest.raises(Exception) as exc:
        resolver.resolve(ref)
    assert "credential store is not configured" in str(exc)
