"""Configuration dataclass for Karu's per-App Prometheus metrics endpoint."""

from __future__ import annotations

from dataclasses import dataclass, field

from karu._internal.json import SecretStr

__all__ = ["MetricsConfig"]


@dataclass(frozen=True, slots=True)
class MetricsConfig:
    """Opt-in configuration for per-App Prometheus metrics exposition."""

    path: str = "/metrics"
    enabled: bool = True
    include_http: bool = True
    include_db: bool = True
    include_queue: bool = True
    auth_token: SecretStr | str | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if self.enabled and not self.path.strip():
            raise ValueError("MetricsConfig.path must be non-empty when enabled=True.")
        if self.auth_token is not None:
            raw = (
                self.auth_token.get_secret_value()
                if isinstance(self.auth_token, SecretStr)
                else self.auth_token
            )
            if not raw.strip():
                raise ValueError("MetricsConfig.auth_token must be None or a non-empty string.")
            if not isinstance(self.auth_token, SecretStr):
                object.__setattr__(self, "auth_token", SecretStr(raw))
