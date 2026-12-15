from __future__ import annotations

import os
from dataclasses import dataclass


class AdminSettingsError(RuntimeError):
    pass


def _parse_token_list(raw: str | None) -> dict[str, str]:
    tokens: dict[str, str] = {}
    if raw is None or not raw.strip():
        return tokens
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        label, sep, token = item.partition(":")
        if not sep:
            label, token = "default", label
        label = label.strip()
        token = token.strip()
        if not label or not token:
            raise AdminSettingsError("token entries must be non-empty 'label:token' pairs")
        if label in tokens:
            raise AdminSettingsError(f"duplicate token label {label!r}")
        if token in tokens.values():
            raise AdminSettingsError(f"duplicate token value for label {label!r}")
        tokens[label] = token
    return tokens


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise AdminSettingsError(f"{name} must be an integer") from exc


@dataclass(frozen=True)
class AdminApiSettings:
    host: str = "127.0.0.1"
    port: int = 5432
    dbname: str = "transducer"
    user: str = "transducer_ingest"
    password: str = ""
    tokens: dict[str, str] = None  # type: ignore[assignment]
    docs_enabled: bool = False

    @classmethod
    def from_env(cls) -> AdminApiSettings:
        tokens = _parse_token_list(os.environ.get("ADMIN_API_TOKENS"))
        if not tokens:
            raise AdminSettingsError("ADMIN_API_TOKENS must contain at least one label:token entry")
        password = os.environ.get("INGEST_PASSWORD", "")
        if not password:
            raise AdminSettingsError("INGEST_PASSWORD must be set for admin datasource API")
        return cls(
            host=os.environ.get("POSTGRES_HOST", "127.0.0.1"),
            port=_env_int("POSTGRES_PORT", 5432),
            dbname=os.environ.get("POSTGRES_DB", "transducer"),
            user=os.environ.get("INGEST_USER", "transducer_ingest"),
            password=password,
            tokens=tokens,
            docs_enabled=_env_bool("ADMIN_API_DOCS_ENABLED", False),
        )

    def dsn(self) -> str:
        from urllib.parse import quote

        user = quote(self.user, safe="")
        password = quote(self.password, safe="")
        return f"postgresql://{user}:{password}@{self.host}:{self.port}/{self.dbname}"
