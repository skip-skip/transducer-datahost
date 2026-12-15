from __future__ import annotations


class DatasourceError(ValueError):
    """Base error for datasource config/runtime issues."""


class ConfigError(DatasourceError):
    """Raised when a datasource config is invalid."""

    def __init__(self, message: str, *, path: str | None = None, field: str | None = None):
        self.path = path
        self.field = field
        prefix = ""
        if path:
            prefix += path
        if field:
            prefix += f": {field}" if prefix else field
        super().__init__(f"{prefix}: {message}" if prefix else message)


class SecretResolutionError(DatasourceError):
    """Raised when a secret reference cannot be resolved."""

    def __init__(self, provider: str, name: str, message: str):
        self.provider = provider
        self.name = name
        # Never include secret values; include only ref metadata.
        super().__init__(f"{provider}:{name}: {message}")
