"""File storage configuration and its env loader (FILESYSTEM_DISK, STORAGE_*, S3_*)."""

from __future__ import annotations

from dataclasses import dataclass, field
from urllib.parse import urlsplit

from karu._internal.json import SecretStr
from karu.config.env import Env

__all__ = [
    "FilesystemsConfig",
    "filesystems_from_env",
]


@dataclass(frozen=True, slots=True)
class FilesystemsConfig:
    """Configuration for local, public, and optional S3-compatible storage disks."""

    default: str = "local"
    local_root: str = "storage/app"
    public_root: str = "storage/app/public"
    local_url: str = "/storage"
    public_url: str = "/storage"
    s3_bucket: str = ""
    s3_region: str = "us-east-1"
    s3_endpoint: str = ""
    s3_access_key: str = ""
    s3_secret_key: SecretStr = field(default_factory=lambda: SecretStr(""))
    s3_session_token: SecretStr = field(default_factory=lambda: SecretStr(""))
    s3_allow_http: bool = False
    s3_connect_timeout: float = 10.0
    s3_timeout: float = 30.0
    s3_force_path_style: bool | None = None
    public_driver: str = "local"
    s3_public_prefix: str = "public"
    public_cache_control: str = "public, max-age=3600"


def _optional_bool(env: Env, key: str) -> bool | None:
    if not env.string(key, "").strip():
        return None
    return env.bool_(key, False)


def _storage_url(env: Env, key: str, default: str) -> str:
    """Read a path (``/files``) or a full URL, and report anything else as a config error."""
    url = env.string(key, default).strip()
    parts = urlsplit(url)
    is_path = url.startswith("/") and not parts.netloc
    is_full_url = parts.scheme in ("http", "https") and bool(parts.netloc)
    if not (is_path or is_full_url) or parts.query or parts.fragment:
        env.report(f"{key} must be a path like '/storage' or a full http(s) URL, got {url!r}.")
        return default
    return url


def filesystems_from_env(env: Env) -> FilesystemsConfig:
    """Load FilesystemsConfig from an Env snapshot."""
    base = FilesystemsConfig()
    public_driver = env.string("STORAGE_PUBLIC_DRIVER", base.public_driver).strip().lower()
    public_url = _storage_url(env, "STORAGE_PUBLIC_URL", base.public_url)
    if public_driver not in ("local", "s3"):
        env.report(f"STORAGE_PUBLIC_DRIVER must be 'local' or 's3', got {public_driver!r}.")
    elif public_driver == "s3" and public_url != base.public_url and "://" not in public_url:
        env.report(
            "STORAGE_PUBLIC_URL must be a full http(s) URL, such as that of a CDN, "
            f"when STORAGE_PUBLIC_DRIVER is 's3', got {public_url!r}."
        )
    return FilesystemsConfig(
        public_driver=public_driver,
        s3_public_prefix=env.string("S3_PUBLIC_PREFIX", base.s3_public_prefix),
        public_cache_control=env.string("STORAGE_PUBLIC_CACHE_CONTROL", base.public_cache_control),
        default=env.string("FILESYSTEM_DISK", base.default),
        local_root=env.string("STORAGE_LOCAL_ROOT", base.local_root),
        public_root=env.string("STORAGE_PUBLIC_ROOT", base.public_root),
        local_url=_storage_url(env, "STORAGE_LOCAL_URL", base.local_url),
        public_url=public_url,
        s3_bucket=env.string("S3_BUCKET", base.s3_bucket),
        s3_region=env.string("S3_REGION", base.s3_region),
        s3_endpoint=env.string("S3_ENDPOINT", base.s3_endpoint),
        s3_access_key=env.string("S3_ACCESS_KEY_ID", base.s3_access_key),
        s3_secret_key=env.secret("S3_SECRET_ACCESS_KEY", ""),
        s3_session_token=env.secret("S3_SESSION_TOKEN", ""),
        s3_allow_http=env.bool_("S3_ALLOW_HTTP", base.s3_allow_http),
        s3_force_path_style=_optional_bool(env, "S3_FORCE_PATH_STYLE"),
        s3_connect_timeout=env.duration("S3_CONNECT_TIMEOUT", base.s3_connect_timeout),
        s3_timeout=env.duration("S3_TIMEOUT", base.s3_timeout),
    )
