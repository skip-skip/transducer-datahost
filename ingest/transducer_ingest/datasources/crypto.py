from __future__ import annotations

import base64
import json
import os
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .errors import SecretResolutionError

MASTER_KEY_ENV = "DATASOURCE_MASTER_KEY_FILE"
MASTER_KEY_INLINE_ENV = "DATASOURCE_MASTER_KEY_B64"  # dev/test only
DEFAULT_MASTER_KEY_DOCKER_SECRET = "/run/secrets/datasource_master_key"


class CredentialStoreError(SecretResolutionError):
    pass


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii")


def _b64d(raw: str) -> bytes:
    try:
        return base64.urlsafe_b64decode(raw.encode("ascii"))
    except Exception as exc:
        raise CredentialStoreError("master_key", "invalid", "invalid base64 encoding") from exc


def load_master_key(*, key_file: str | Path | None = None, allow_inline_env: bool = True) -> bytes:
    """Load a 32-byte master key from host anchor.

    Preferred: file path (Docker secret / root-only host-mounted file).
    Dev fallback: DATASOURCE_MASTER_KEY_B64.
    """
    path = key_file or os.environ.get(MASTER_KEY_ENV)
    if path:
        p = Path(path)
        try:
            raw = p.read_bytes()
        except FileNotFoundError as exc:
            raise CredentialStoreError(
                "master_key", str(p), "master key file was not found"
            ) from exc
        except OSError as exc:
            raise CredentialStoreError(
                "master_key", str(p), f"master key file could not be read: {exc.__class__.__name__}"
            ) from exc
        key = _parse_key_bytes(raw)
        _validate_key_len(key, source=str(p))
        return key

    # conventional docker secret path
    default_path = Path(DEFAULT_MASTER_KEY_DOCKER_SECRET)
    if default_path.exists():
        key = _parse_key_bytes(default_path.read_bytes())
        _validate_key_len(key, source=str(default_path))
        return key

    if allow_inline_env:
        inline = os.environ.get(MASTER_KEY_INLINE_ENV)
        if inline:
            key = _b64d(inline.strip())
            _validate_key_len(key, source=MASTER_KEY_INLINE_ENV)
            return key

    raise CredentialStoreError(
        "master_key",
        MASTER_KEY_ENV,
        "master key is not configured; set DATASOURCE_MASTER_KEY_FILE to a host-mounted key file",
    )


def _parse_key_bytes(raw: bytes) -> bytes:
    # Accept raw 32 bytes, hex, or base64url text.
    if len(raw) == 32:
        return raw
    text = raw.strip()
    if not text:
        raise CredentialStoreError("master_key", "file", "master key is empty")
    # hex
    if len(text) == 64:
        try:
            return bytes.fromhex(text.decode("ascii"))
        except Exception:
            pass
    # base64url/base64
    try:
        padded = text + b"=" * ((4 - len(text) % 4) % 4)
        decoded = base64.urlsafe_b64decode(padded)
        if len(decoded) == 32:
            return decoded
    except Exception:
        pass
    try:
        decoded = base64.b64decode(text, validate=False)
        if len(decoded) == 32:
            return decoded
    except Exception:
        pass
    raise CredentialStoreError(
        "master_key",
        "file",
        "master key must be 32 raw bytes, 64-char hex, or base64-encoded 32 bytes",
    )


def _validate_key_len(key: bytes, *, source: str) -> None:
    if len(key) != 32:
        raise CredentialStoreError(
            "master_key", source, "master key must decode to exactly 32 bytes"
        )


def generate_master_key() -> bytes:
    return AESGCM.generate_key(bit_length=256)


def encrypt_payload(payload: dict[str, Any], *, master_key: bytes) -> dict[str, str]:
    if not isinstance(payload, dict):
        raise CredentialStoreError("credential_store", "payload", "payload must be an object")
    plaintext = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    nonce = os.urandom(12)
    aad = b"transducer.datasource.credential.v1"
    ct = AESGCM(master_key).encrypt(nonce, plaintext, aad)
    return {
        "version": "v1",
        "alg": "AES-256-GCM",
        "nonce_b64": _b64e(nonce),
        "ciphertext_b64": _b64e(ct),
    }


def decrypt_payload(blob: dict[str, Any], *, master_key: bytes) -> dict[str, Any]:
    if not isinstance(blob, dict):
        raise CredentialStoreError("credential_store", "blob", "encrypted blob must be an object")
    if blob.get("version") != "v1" or blob.get("alg") != "AES-256-GCM":
        raise CredentialStoreError(
            "credential_store",
            str(blob.get("version")),
            "unsupported credential blob version/algorithm",
        )
    try:
        nonce = _b64d(str(blob["nonce_b64"]))
        ct = _b64d(str(blob["ciphertext_b64"]))
    except KeyError as exc:
        raise CredentialStoreError(
            "credential_store", "blob", f"encrypted blob is missing field {exc.args[0]!r}"
        ) from exc
    aad = b"transducer.datasource.credential.v1"
    try:
        plaintext = AESGCM(master_key).decrypt(nonce, ct, aad)
    except Exception as exc:
        raise CredentialStoreError(
            "credential_store",
            "blob",
            "credential could not be decrypted (wrong master key or corrupted blob)",
        ) from exc
    try:
        obj = json.loads(plaintext.decode("utf-8"))
    except Exception as exc:
        raise CredentialStoreError(
            "credential_store", "blob", "decrypted credential payload is invalid JSON"
        ) from exc
    if not isinstance(obj, dict):
        raise CredentialStoreError(
            "credential_store", "blob", "decrypted credential payload must be an object"
        )
    return obj
