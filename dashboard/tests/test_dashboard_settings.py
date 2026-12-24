import pytest

from transducer_dashboard.settings import DashboardSettings, SettingsError

ENV_VARS = (
    "READ_API_URL",
    "READ_API_TOKEN",
    "DASHBOARD_READ_API_TOKEN",
    "DASHBOARD_SECRET_KEY",
    "DASHBOARD_STATE_DIR",
    "DASHBOARD_SESSION_MAX_AGE",
    "DASHBOARD_LIVE_SESSION_REVALIDATE_SECONDS",
    "DASHBOARD_DEFAULT_WINDOW_DAYS",
    "DASHBOARD_MAX_POINTS",
    "DASHBOARD_MAX_RANGE_DAYS",
    "READ_MAX_WINDOW_DAYS",
    "SITE_TIMEZONE",
    "DASHBOARD_COOKIE_SECURE",
    "DASHBOARD_REQUEST_TIMEOUT",
    "DASHBOARD_LOGIN_RATE_WINDOW_SECONDS",
    "DASHBOARD_LOGIN_RATE_MAX_ATTEMPTS",
    "DASHBOARD_DB_PASSWORD",
    "DASHBOARD_DB_PASSWORD_FILE",
    "DASHBOARD_OWNER_EMAIL",
    "DASHBOARD_OWNER_PASSWORD",
    "DASHBOARD_OWNER_PASSWORD_FILE",
    "DASHBOARD_ADMIN_API_URL",
    "DASHBOARD_ADMIN_API_TOKEN",
    "DASHBOARD_CHART_DATA_SOURCE",
    "POSTGRES_HOST",
    "POSTGRES_PORT",
    "POSTGRES_DB",
    "DASHBOARD_DB_USER",
)


def clear_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ENV_VARS:
        monkeypatch.delenv(name, raising=False)


def test_secret_is_required(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    clear_env(monkeypatch)
    monkeypatch.setenv("DASHBOARD_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("DASHBOARD_READ_API_TOKEN", "dashboard:read-token")
    monkeypatch.setenv("DASHBOARD_DB_PASSWORD", "db-pass")

    with pytest.raises(SettingsError, match="DASHBOARD_SECRET_KEY"):
        DashboardSettings.from_env()


def test_secret_must_be_long_enough(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    clear_env(monkeypatch)
    monkeypatch.setenv("DASHBOARD_SECRET_KEY", "short")
    monkeypatch.setenv("DASHBOARD_READ_API_TOKEN", "dashboard:read-token")
    monkeypatch.setenv("DASHBOARD_DB_PASSWORD", "db-pass")
    monkeypatch.setenv("DASHBOARD_STATE_DIR", str(tmp_path))

    with pytest.raises(SettingsError, match="at least"):
        DashboardSettings.from_env()


def test_defaults(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    clear_env(monkeypatch)
    monkeypatch.setenv("DASHBOARD_SECRET_KEY", "x" * 24)
    monkeypatch.setenv("DASHBOARD_READ_API_TOKEN", "dashboard:read-token")
    monkeypatch.setenv("DASHBOARD_DB_PASSWORD", "db-pass")
    monkeypatch.setenv("DASHBOARD_STATE_DIR", str(tmp_path))

    settings = DashboardSettings.from_env()

    assert settings.read_api_url == "http://read-api:8080"
    assert settings.state_dir == tmp_path
    assert settings.state_path == tmp_path / "state.json"
    assert settings.session_max_age == 28_800
    assert settings.live_session_revalidate_seconds == 30
    assert settings.default_window_days == 7
    assert settings.max_points == 2_000
    assert settings.max_range_days == 430
    assert settings.cookie_secure is True


def test_parses_overrides(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    clear_env(monkeypatch)
    monkeypatch.setenv("DASHBOARD_SECRET_KEY", "x" * 24)
    monkeypatch.setenv("DASHBOARD_READ_API_TOKEN", "dashboard:read-token")
    monkeypatch.setenv("DASHBOARD_DB_PASSWORD", "db-pass")
    monkeypatch.setenv("DASHBOARD_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("READ_API_URL", "http://read-api:9000/")
    monkeypatch.setenv("DASHBOARD_SESSION_MAX_AGE", "60")
    monkeypatch.setenv("DASHBOARD_LIVE_SESSION_REVALIDATE_SECONDS", "45")
    monkeypatch.setenv("DASHBOARD_DEFAULT_WINDOW_DAYS", "30")
    monkeypatch.setenv("DASHBOARD_MAX_POINTS", "500")
    monkeypatch.setenv("DASHBOARD_MAX_RANGE_DAYS", "60")
    monkeypatch.setenv("DASHBOARD_COOKIE_SECURE", "false")
    monkeypatch.setenv("DASHBOARD_REQUEST_TIMEOUT", "5")

    settings = DashboardSettings.from_env()

    assert settings.read_api_url == "http://read-api:9000"
    assert settings.session_max_age == 60
    assert settings.live_session_revalidate_seconds == 45
    assert settings.default_window_days == 30
    assert settings.max_points == 500
    assert settings.max_range_days == 60
    assert settings.cookie_secure is False
    assert settings.request_timeout == 5.0


def test_max_range_days_must_be_positive(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    clear_env(monkeypatch)
    monkeypatch.setenv("DASHBOARD_SECRET_KEY", "x" * 24)
    monkeypatch.setenv("DASHBOARD_READ_API_TOKEN", "dashboard:read-token")
    monkeypatch.setenv("DASHBOARD_DB_PASSWORD", "db-pass")
    monkeypatch.setenv("DASHBOARD_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("DASHBOARD_MAX_RANGE_DAYS", "0")

    with pytest.raises(SettingsError, match="DASHBOARD_MAX_RANGE_DAYS must be a positive integer"):
        DashboardSettings.from_env()


@pytest.mark.parametrize(
    ("name", "value", "match"),
    [
        ("DASHBOARD_SESSION_MAX_AGE", "0", "DASHBOARD_SESSION_MAX_AGE must be a positive integer"),
        ("DASHBOARD_SESSION_MAX_AGE", "nope", "DASHBOARD_SESSION_MAX_AGE must be an integer"),
        (
            "DASHBOARD_LIVE_SESSION_REVALIDATE_SECONDS",
            "0",
            "DASHBOARD_LIVE_SESSION_REVALIDATE_SECONDS must be a positive integer",
        ),
        (
            "DASHBOARD_LIVE_SESSION_REVALIDATE_SECONDS",
            "301",
            "DASHBOARD_LIVE_SESSION_REVALIDATE_SECONDS must be <= 300",
        ),
        ("DASHBOARD_DEFAULT_WINDOW_DAYS", "-1", "DASHBOARD_DEFAULT_WINDOW_DAYS must be a positive integer"),
        ("DASHBOARD_MAX_POINTS", "0", "DASHBOARD_MAX_POINTS must be a positive integer"),
        ("DASHBOARD_MAX_RANGE_DAYS", "NaN-ish", "DASHBOARD_MAX_RANGE_DAYS must be an integer"),
        ("POSTGRES_PORT", "70000", "POSTGRES_PORT must be <= 65535"),
        ("DASHBOARD_REQUEST_TIMEOUT", "nan", "DASHBOARD_REQUEST_TIMEOUT must be a finite number"),
        ("DASHBOARD_REQUEST_TIMEOUT", "0", "DASHBOARD_REQUEST_TIMEOUT must be > 0 and <= 600 seconds"),
        ("DASHBOARD_REQUEST_TIMEOUT", "601", "DASHBOARD_REQUEST_TIMEOUT must be > 0 and <= 600 seconds"),
        ("DASHBOARD_LOGIN_RATE_WINDOW_SECONDS", "0", "DASHBOARD_LOGIN_RATE_WINDOW_SECONDS must be a positive integer"),
        ("DASHBOARD_LOGIN_RATE_MAX_ATTEMPTS", "-2", "DASHBOARD_LOGIN_RATE_MAX_ATTEMPTS must be a positive integer"),
    ],
)
def test_invalid_numeric_settings_fail_fast(
    monkeypatch: pytest.MonkeyPatch, tmp_path, name: str, value: str, match: str
) -> None:
    clear_env(monkeypatch)
    monkeypatch.setenv("DASHBOARD_SECRET_KEY", "x" * 24)
    monkeypatch.setenv("DASHBOARD_READ_API_TOKEN", "dashboard:read-token")
    monkeypatch.setenv("DASHBOARD_DB_PASSWORD", "db-pass")
    monkeypatch.setenv("DASHBOARD_STATE_DIR", str(tmp_path))
    monkeypatch.setenv(name, value)

    with pytest.raises(SettingsError, match=match):
        DashboardSettings.from_env()


def test_default_window_cannot_exceed_max_range(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    clear_env(monkeypatch)
    monkeypatch.setenv("DASHBOARD_SECRET_KEY", "x" * 24)
    monkeypatch.setenv("DASHBOARD_READ_API_TOKEN", "dashboard:read-token")
    monkeypatch.setenv("DASHBOARD_DB_PASSWORD", "db-pass")
    monkeypatch.setenv("DASHBOARD_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("DASHBOARD_DEFAULT_WINDOW_DAYS", "31")
    monkeypatch.setenv("DASHBOARD_MAX_RANGE_DAYS", "30")

    with pytest.raises(SettingsError, match="DASHBOARD_DEFAULT_WINDOW_DAYS must be <= DASHBOARD_MAX_RANGE_DAYS"):
        DashboardSettings.from_env()


def test_dashboard_window_cannot_exceed_read_api_window(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    clear_env(monkeypatch)
    monkeypatch.setenv("DASHBOARD_SECRET_KEY", "x" * 24)
    monkeypatch.setenv("DASHBOARD_READ_API_TOKEN", "dashboard:read-token")
    monkeypatch.setenv("DASHBOARD_DB_PASSWORD", "db-pass")
    monkeypatch.setenv("DASHBOARD_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("DASHBOARD_MAX_RANGE_DAYS", "500")
    monkeypatch.setenv("READ_MAX_WINDOW_DAYS", "430")

    with pytest.raises(SettingsError, match="DASHBOARD_MAX_RANGE_DAYS must be <= READ_MAX_WINDOW_DAYS"):
        DashboardSettings.from_env()


def test_default_window_cannot_exceed_read_api_window(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    clear_env(monkeypatch)
    monkeypatch.setenv("DASHBOARD_SECRET_KEY", "x" * 24)
    monkeypatch.setenv("DASHBOARD_READ_API_TOKEN", "dashboard:read-token")
    monkeypatch.setenv("DASHBOARD_DB_PASSWORD", "db-pass")
    monkeypatch.setenv("DASHBOARD_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("DASHBOARD_DEFAULT_WINDOW_DAYS", "45")
    monkeypatch.setenv("DASHBOARD_MAX_RANGE_DAYS", "90")
    monkeypatch.setenv("READ_MAX_WINDOW_DAYS", "30")

    with pytest.raises(SettingsError, match="DASHBOARD_DEFAULT_WINDOW_DAYS must be <= READ_MAX_WINDOW_DAYS"):
        DashboardSettings.from_env()


def test_invalid_read_max_window_days_fails_clearly(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    clear_env(monkeypatch)
    monkeypatch.setenv("DASHBOARD_SECRET_KEY", "x" * 24)
    monkeypatch.setenv("DASHBOARD_READ_API_TOKEN", "dashboard:read-token")
    monkeypatch.setenv("DASHBOARD_DB_PASSWORD", "db-pass")
    monkeypatch.setenv("DASHBOARD_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("READ_MAX_WINDOW_DAYS", "oops")

    with pytest.raises(SettingsError, match="READ_MAX_WINDOW_DAYS must be an integer"):
        DashboardSettings.from_env()


def test_admin_api_url_and_token_must_be_set_together(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    clear_env(monkeypatch)
    monkeypatch.setenv("DASHBOARD_SECRET_KEY", "x" * 24)
    monkeypatch.setenv("DASHBOARD_READ_API_TOKEN", "dashboard:read-token")
    monkeypatch.setenv("DASHBOARD_DB_PASSWORD", "db-pass")
    monkeypatch.setenv("DASHBOARD_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("DASHBOARD_ADMIN_API_URL", "http://datasource-admin:8080")

    with pytest.raises(SettingsError, match="DASHBOARD_ADMIN_API_URL and DASHBOARD_ADMIN_API_TOKEN must be set together"):
        DashboardSettings.from_env()


def test_admin_token_without_url_is_rejected(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    clear_env(monkeypatch)
    monkeypatch.setenv("DASHBOARD_SECRET_KEY", "x" * 24)
    monkeypatch.setenv("DASHBOARD_READ_API_TOKEN", "dashboard:read-token")
    monkeypatch.setenv("DASHBOARD_DB_PASSWORD", "db-pass")
    monkeypatch.setenv("DASHBOARD_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("DASHBOARD_ADMIN_API_TOKEN", "dashboard-admin:token")

    with pytest.raises(SettingsError, match="DASHBOARD_ADMIN_API_URL and DASHBOARD_ADMIN_API_TOKEN must be set together"):
        DashboardSettings.from_env()


def test_numeric_validation_does_not_echo_secret_values(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    clear_env(monkeypatch)
    secret = "super-secret-dashboard-token"
    monkeypatch.setenv("DASHBOARD_SECRET_KEY", "x" * 24)
    monkeypatch.setenv("DASHBOARD_READ_API_TOKEN", secret)
    monkeypatch.setenv("DASHBOARD_DB_PASSWORD", "db-pass")
    monkeypatch.setenv("DASHBOARD_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("DASHBOARD_REQUEST_TIMEOUT", "nan")

    with pytest.raises(SettingsError) as excinfo:
        DashboardSettings.from_env()

    message = str(excinfo.value)
    assert "DASHBOARD_REQUEST_TIMEOUT" in message
    assert secret not in message


def test_chart_data_source_defaults_to_legacy_and_validates_flag(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    clear_env(monkeypatch)
    monkeypatch.setenv("DASHBOARD_SECRET_KEY", "x" * 24)
    monkeypatch.setenv("DASHBOARD_READ_API_TOKEN", "dashboard:read-token")
    monkeypatch.setenv("DASHBOARD_DB_PASSWORD", "db-pass")
    monkeypatch.setenv("DASHBOARD_STATE_DIR", str(tmp_path))

    settings = DashboardSettings.from_env()
    assert settings.chart_data_source == "legacy"

    monkeypatch.setenv("DASHBOARD_CHART_DATA_SOURCE", "observation_results")
    assert DashboardSettings.from_env().chart_data_source == "observation_results"

    monkeypatch.setenv("DASHBOARD_CHART_DATA_SOURCE", "unknown")
    with pytest.raises(SettingsError, match="DASHBOARD_CHART_DATA_SOURCE must be one of"):
        DashboardSettings.from_env()
