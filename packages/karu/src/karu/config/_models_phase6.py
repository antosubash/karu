"""Phase 6 typed configuration dataclasses and env loaders (filesystems & mail)."""

from __future__ import annotations

from dataclasses import dataclass, field

from karu._internal.json import SecretStr
from karu.config.env import Env

__all__ = [
    "FilesystemsConfig",
    "MailConfig",
    "filesystems_from_env",
    "mail_from_env",
]


@dataclass(frozen=True, slots=True)
class FilesystemsConfig:
    """Configuration for local, public, and optional S3-compatible storage disks."""

    default: str = "local"
    local_root: str = "storage/app"
    public_root: str = "storage/app/public"
    s3_bucket: str = ""
    s3_region: str = "us-east-1"
    s3_endpoint: str = ""
    s3_access_key: str = ""
    s3_secret_key: SecretStr = field(default_factory=lambda: SecretStr(""))
    s3_allow_http: bool = False
    s3_connect_timeout: float = 10.0
    s3_timeout: float = 30.0
    s3_force_path_style: bool | None = None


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
    from_name: str = "Karu"
    resend_api_key: SecretStr = field(default_factory=lambda: SecretStr(""))
    ses_region: str = "us-east-1"
    ses_access_key_id: str = ""
    ses_secret_access_key: SecretStr = field(default_factory=lambda: SecretStr(""))
    ses_session_token: SecretStr = field(default_factory=lambda: SecretStr(""))
    ses_endpoint_url: str = ""
    ses_allow_http: bool = False


def _optional_bool(env: Env, key: str) -> bool | None:
    if not env.string(key, "").strip():
        return None
    return env.bool_(key, False)


def filesystems_from_env(env: Env) -> FilesystemsConfig:
    """Load FilesystemsConfig from an Env snapshot."""
    base = FilesystemsConfig()
    return FilesystemsConfig(
        default=env.string("FILESYSTEM_DISK", base.default),
        local_root=env.string("STORAGE_LOCAL_ROOT", base.local_root),
        public_root=env.string("STORAGE_PUBLIC_ROOT", base.public_root),
        s3_bucket=env.string("S3_BUCKET", base.s3_bucket),
        s3_region=env.string("S3_REGION", base.s3_region),
        s3_endpoint=env.string("S3_ENDPOINT", base.s3_endpoint),
        s3_access_key=env.string("S3_ACCESS_KEY_ID", base.s3_access_key),
        s3_secret_key=env.secret("S3_SECRET_ACCESS_KEY", ""),
        s3_allow_http=env.bool_("S3_ALLOW_HTTP", base.s3_allow_http),
        s3_force_path_style=_optional_bool(env, "S3_FORCE_PATH_STYLE"),
        s3_connect_timeout=env.duration("S3_CONNECT_TIMEOUT", base.s3_connect_timeout),
        s3_timeout=env.duration("S3_TIMEOUT", base.s3_timeout),
    )


def mail_from_env(env: Env) -> MailConfig:
    """Load MailConfig from an Env snapshot."""
    base = MailConfig()
    return MailConfig(
        mailer=env.string("MAIL_MAILER", base.mailer),
        host=env.string("MAIL_HOST", base.host),
        port=env.int_("MAIL_PORT", base.port),
        username=env.string("MAIL_USERNAME", base.username),
        password=env.secret("MAIL_PASSWORD", ""),
        use_tls=env.bool_("MAIL_USE_TLS", base.use_tls),
        start_tls=env.bool_("MAIL_START_TLS", base.start_tls),
        from_address=env.string("MAIL_FROM_ADDRESS", base.from_address),
        from_name=env.string("MAIL_FROM_NAME", base.from_name),
        resend_api_key=env.secret("RESEND_API_KEY", ""),
        ses_region=env.string("AWS_SES_REGION", env.string("AWS_REGION", base.ses_region)),
        ses_access_key_id=env.string("AWS_ACCESS_KEY_ID", base.ses_access_key_id),
        ses_secret_access_key=env.secret("AWS_SECRET_ACCESS_KEY", ""),
        ses_session_token=env.secret("AWS_SESSION_TOKEN", ""),
        ses_endpoint_url=env.string("AWS_SES_ENDPOINT", base.ses_endpoint_url),
        ses_allow_http=env.bool_("AWS_SES_ALLOW_HTTP", base.ses_allow_http),
    )
