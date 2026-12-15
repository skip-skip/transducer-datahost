"""Environment-backed settings for the dashboard service."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

DEFAULT_SITE_TIMEZONE = "America/New_York"
DEFAULT_STATE_DIR = "/var/lib/transducer-dashboard"
MIN_SECRET_LENGTH = 16


class SettingsError(RuntimeError):
    pass


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise SettingsError(f"{name} must be an integer") from exc


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_secret(name: str, *, file_env: str | None = None) -> str:
    """Read secret from env var or file path env var (file wins if both set)."""
    if file_env:
        path = os.environ.get(file_env, "").strip()
        if path:
            try:
                return Path(path).read_text(encoding="utf-8").strip()
            except OSError as exc:
                raise SettingsError(f"{file_env} could not be read: {exc}") from exc
    return os.environ.get(name, "").strip()


@dataclass(frozen=True)
class DashboardSettings:
    read_api_url: str
    read_api_token: str
    secret_key: str
    state_dir: Path
    admin_api_url: str = ""
    admin_api_token: str = ""
    db_host: str = "127.0.0.1"
    db_port: int = 5432
    db_name: str = "transducer"
    db_user: str = "transducer_dashboard"
    db_password: str = ""
    owner_email: str = ""
    owner_password: str = ""
    session_max_age: int = 28_800
    default_window_days: int = 7
    max_points: int = 2_000
    max_range_days: int = 430
    site_timezone: str = DEFAULT_SITE_TIMEZONE
    cookie_secure: bool = True
    request_timeout: float = 15.0
    login_rate_limit_window_seconds: int = 300
    login_rate_limit_max_attempts: int = 10

    @property
    def state_path(self) -> Path:
        return self.state_dir / "state.json"

    def db_dsn(self) -> str:
        from urllib.parse import quote

        user = quote(self.db_user, safe="")
        password = quote(self.db_password, safe="")
        return f"postgresql://{user}:{password}@{self.db_host}:{self.db_port}/{self.db_name}"

    @classmethod
    def from_env(cls) -> DashboardSettings:
        secret_key = os.environ.get("DASHBOARD_SECRET_KEY", "").strip()
        if not secret_key:
            raise SettingsError("DASHBOARD_SECRET_KEY must be set")
        if len(secret_key) < MIN_SECRET_LENGTH:
            raise SettingsError(
                f"DASHBOARD_SECRET_KEY must be at least {MIN_SECRET_LENGTH} characters"
            )
        max_range_days = _env_int("DASHBOARD_MAX_RANGE_DAYS", 430)
        if max_range_days < 1:
            raise SettingsError("DASHBOARD_MAX_RANGE_DAYS must be positive")

        read_api_token = _env_secret("DASHBOARD_READ_API_TOKEN")
        if not read_api_token:
            # Back-compat name
            read_api_token = _env_secret("READ_API_TOKEN")
        if not read_api_token:
            raise SettingsError(
                "DASHBOARD_READ_API_TOKEN (or READ_API_TOKEN) must be set "
                "for service read API access"
            )

        db_password = _env_secret("DASHBOARD_DB_PASSWORD", file_env="DASHBOARD_DB_PASSWORD_FILE")
        if not db_password:
            raise SettingsError("DASHBOARD_DB_PASSWORD must be set")

        owner_password = _env_secret(
            "DASHBOARD_OWNER_PASSWORD", file_env="DASHBOARD_OWNER_PASSWORD_FILE"
        )
        owner_email = os.environ.get("DASHBOARD_OWNER_EMAIL", "").strip().lower()
        admin_api_token = _env_secret("DASHBOARD_ADMIN_API_TOKEN")
        admin_api_url = os.environ.get("DASHBOARD_ADMIN_API_URL", "").rstrip("/")

        return cls(
            read_api_url=os.environ.get("READ_API_URL", "http://read-api:8080").rstrip("/"),
            read_api_token=read_api_token,
            secret_key=secret_key,
            state_dir=Path(os.environ.get("DASHBOARD_STATE_DIR", DEFAULT_STATE_DIR)),
            db_host=os.environ.get("POSTGRES_HOST", "127.0.0.1"),
            db_port=_env_int("POSTGRES_PORT", 5432),
            db_name=os.environ.get("POSTGRES_DB", "transducer"),
            db_user=os.environ.get("DASHBOARD_DB_USER", "transducer_dashboard"),
            db_password=db_password,
            owner_email=owner_email,
            owner_password=owner_password,
            session_max_age=_env_int("DASHBOARD_SESSION_MAX_AGE", 28_800),
            default_window_days=_env_int("DASHBOARD_DEFAULT_WINDOW_DAYS", 7),
            max_points=_env_int("DASHBOARD_MAX_POINTS", 2_000),
            max_range_days=max_range_days,
            site_timezone=os.environ.get("SITE_TIMEZONE", DEFAULT_SITE_TIMEZONE),
            cookie_secure=_env_bool("DASHBOARD_COOKIE_SECURE", True),
            request_timeout=float(os.environ.get("DASHBOARD_REQUEST_TIMEOUT", "15")),
            login_rate_limit_window_seconds=_env_int("DASHBOARD_LOGIN_RATE_WINDOW_SECONDS", 300),
            login_rate_limit_max_attempts=_env_int("DASHBOARD_LOGIN_RATE_MAX_ATTEMPTS", 10),
            admin_api_url=admin_api_url,
            admin_api_token=admin_api_token,
        )
