from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from .errors import SecretResolutionError
from .models import SecretRef


class SecretProvider(Protocol):
    name: str

    def resolve(self, ref: SecretRef) -> str: ...

    def describe(self, ref: SecretRef) -> dict[str, str]: ...

    def test_resolve(self, ref: SecretRef) -> None: ...


def _clean_name(ref: SecretRef) -> str:
    name = (ref.name or "").strip()
    if not name:
        raise SecretResolutionError(ref.provider, ref.name, "secret reference name is empty")
    return name


@dataclass(frozen=True)
class EnvSecretProvider:
    name: str = "env"

    def resolve(self, ref: SecretRef) -> str:
        key = _clean_name(ref)
        value = os.environ.get(key)
        if value is None or value == "":
            raise SecretResolutionError(ref.provider, key, "environment variable is not set")
        return value

    def describe(self, ref: SecretRef) -> dict[str, str]:
        key = _clean_name(ref)
        return {
            "provider": self.name,
            "name": key,
            "ref": f"{self.name}:{key}",
            "configured": str(bool(os.environ.get(key))),
        }

    def test_resolve(self, ref: SecretRef) -> None:
        self.resolve(ref)


@dataclass(frozen=True)
class FileSecretProvider:
    name: str = "file"
    base_dir: Path | None = None

    def _path(self, ref: SecretRef) -> Path:
        raw = _clean_name(ref)
        p = Path(raw)
        if not p.is_absolute() and self.base_dir is not None:
            p = (self.base_dir / p).resolve()
        return p

    def resolve(self, ref: SecretRef) -> str:
        path = self._path(ref)
        try:
            data = path.read_text(encoding="utf-8")
        except FileNotFoundError as exc:
            raise SecretResolutionError(
                ref.provider, ref.name, "secret file was not found"
            ) from exc
        except OSError as exc:
            raise SecretResolutionError(
                ref.provider, ref.name, f"secret file could not be read: {exc.__class__.__name__}"
            ) from exc
        value = data.rstrip("\r\n")
        if value == "":
            raise SecretResolutionError(ref.provider, ref.name, "secret file is empty")
        return value

    def describe(self, ref: SecretRef) -> dict[str, str]:
        path = self._path(ref)
        return {
            "provider": self.name,
            "name": str(path),
            "ref": f"{self.name}:{ref.name}",
            "configured": str(path.exists()),
        }

    def test_resolve(self, ref: SecretRef) -> None:
        self.resolve(ref)


@dataclass(frozen=True)
class DockerSecretProvider:
    name: str = "docker_secret"
    secrets_dir: Path = Path("/run/secrets")

    def _path(self, ref: SecretRef) -> Path:
        return self.secrets_dir / _clean_name(ref)

    def resolve(self, ref: SecretRef) -> str:
        path = self._path(ref)
        try:
            data = path.read_text(encoding="utf-8")
        except FileNotFoundError as exc:
            raise SecretResolutionError(
                ref.provider, ref.name, "docker secret was not found"
            ) from exc
        except OSError as exc:
            raise SecretResolutionError(
                ref.provider, ref.name, f"docker secret could not be read: {exc.__class__.__name__}"
            ) from exc
        value = data.rstrip("\r\n")
        if value == "":
            raise SecretResolutionError(ref.provider, ref.name, "docker secret is empty")
        return value

    def describe(self, ref: SecretRef) -> dict[str, str]:
        path = self._path(ref)
        return {
            "provider": self.name,
            "name": _clean_name(ref),
            "ref": f"{self.name}:{_clean_name(ref)}",
            "configured": str(path.exists()),
        }

    def test_resolve(self, ref: SecretRef) -> None:
        self.resolve(ref)


class SecretResolver:
    """Resolve secret references using registered read-only providers.

    This intentionally never returns secret values from `describe()` and never
    includes secret values in errors.
    """

    def __init__(
        self, providers: dict[str, SecretProvider] | None = None, *, base_dir: Path | None = None
    ):
        base = base_dir or Path.cwd()
        self.providers = providers or {
            "env": EnvSecretProvider(),
            "file": FileSecretProvider(base_dir=base),
            "docker_secret": DockerSecretProvider(),
        }

    def provider_for(self, ref: SecretRef) -> SecretProvider:
        provider = self.providers.get(ref.provider)
        if provider is None:
            raise SecretResolutionError(ref.provider, ref.name, "unknown secret provider")
        return provider

    def resolve(self, ref: SecretRef) -> str:
        return self.provider_for(ref).resolve(ref)

    def describe(self, ref: SecretRef) -> dict[str, str]:
        # Unknown providers still return redacted metadata; do not echo unknown values.
        provider = self.providers.get(ref.provider)
        if provider is None:
            return {
                "provider": ref.provider,
                "name": ref.name,
                "ref": f"{ref.provider}:{ref.name}",
                "configured": "unknown",
            }
        return provider.describe(ref)

    def test_resolve(self, ref: SecretRef) -> None:
        self.provider_for(ref).test_resolve(ref)


def parse_secret_ref(value: Any, *, field: str) -> SecretRef:
    if not isinstance(value, str) or ":" not in value:
        raise SecretResolutionError(
            "invalid",
            field,
            "secret reference must be a string like 'env:NAME'",
        )
    provider, name = value.split(":", 1)
    provider = provider.strip().lower()
    name = name.strip()
    if not provider or not name:
        raise SecretResolutionError(
            provider or "invalid",
            name or field,
            "secret reference must include provider and name",
        )
    return SecretRef(provider=provider, name=name, raw=f"{provider}:{name}")
