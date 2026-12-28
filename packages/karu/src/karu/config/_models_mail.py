"""Mail configuration and its env loader (MAIL_*)."""

from __future__ import annotations

from dataclasses import dataclass, field

from karu._internal.json import SecretStr
from karu.config.env import Env

__all__ = ["MailConfig", "mail_from_env"]


@dataclass(frozen=True, slots=True)
class MailConfig:
    """Configuration for outbound mail transports and default sender identity."""

    mailer: str = "log"
    host: str = "127.0.0.1"
    port: int = 587
    username: str = ""
    password: SecretStr = field(default_factory=lambda: SecretStr(""))
    use_tls: bool = False
    start_tls: bool = True
    from_address: str = "noreply@example.com"
    #: ``None``: the name of the app's brand, which is ``APP_NAME`` unless the brand has its own.
    from_name: str | None = None


def mail_from_env(env: Env) -> MailConfig:
    """Load MailConfig transport settings from an Env snapshot.

    Sender identity (``from_address``, ``from_name``) is configured in code or via runtime settings.
    """
    base = MailConfig()
    return MailConfig(
        mailer=env.string("MAIL_MAILER", base.mailer),
        host=env.string("MAIL_HOST", base.host),
        port=env.int_("MAIL_PORT", base.port),
        username=env.string("MAIL_USERNAME", base.username),
        password=env.secret("MAIL_PASSWORD", ""),
        use_tls=env.bool_("MAIL_USE_TLS", base.use_tls),
        start_tls=env.bool_("MAIL_START_TLS", base.start_tls),
        from_address=base.from_address,
        from_name=base.from_name,
    )
