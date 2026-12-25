"""Error translation, store construction, and response helpers for ``S3Disk``."""

from __future__ import annotations

import contextlib
import re
from collections.abc import Callable, Generator
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from karu.storage.contracts import FileNotFoundOnDiskError, StorageError

if TYPE_CHECKING:
    from karu.storage.s3 import S3Config

__all__ = [
    "build_s3_store",
    "extract_s3_content_type",
    "is_missing_bucket",
    "is_range_out_of_bounds",
    "s3_errors",
    "s3_not_found",
]

_RANGE_416_RE = re.compile(r"StartTooLarge|InvalidRange|\bstatus[:\s]+416\b|\b416\s+Range")


def is_range_out_of_bounds(exc: BaseException) -> bool:
    """Return True when an obstore error indicates a 416 / StartTooLarge range fault."""
    return _RANGE_416_RE.search(str(exc)) is not None


def is_missing_bucket(exc: BaseException) -> bool:
    """Return True when S3 answered that the bucket, not the object, doesn't exist."""
    return "NoSuchBucket" in str(exc)


@contextlib.contextmanager
def s3_errors(obstore: Any, operation: str, path: str) -> Generator[None]:
    """Wrap ``obstore.exceptions.BaseError`` (except ``FileNotFoundError``) as ``StorageError``."""
    try:
        yield
    except Exception as exc:
        base_err = getattr(getattr(obstore, "exceptions", None), "BaseError", None)
        wrapped = isinstance(base_err, type) and isinstance(exc, base_err)
        if is_missing_bucket(exc) and (wrapped or isinstance(exc, FileNotFoundError)):
            raise StorageError(
                f"S3 {operation} failed for {path!r}: the bucket doesn't exist. Check S3_BUCKET "
                "and the endpoint."
            ) from exc
        if wrapped and not isinstance(exc, FileNotFoundError):
            raise StorageError(f"S3 {operation} failed for {path!r}: {exc}") from exc
        raise


@contextlib.contextmanager
def s3_not_found(obstore: Any, operation: str, path: str) -> Generator[None]:
    """Wrap ``obstore`` errors as ``StorageError`` and ``FileNotFoundError`` as disk error."""
    with s3_errors(obstore, operation, path):
        try:
            yield
        except FileNotFoundError as exc:
            if is_missing_bucket(exc):
                raise
            raise FileNotFoundOnDiskError(f"File not found: {path!r}.") from exc


def build_s3_store(obstore: Any, cfg: S3Config) -> Any:
    """Construct an ``obstore.store.S3Store`` from ``S3Config``, wrapping errors."""
    s3_cfg: dict[str, Any] = {"region": cfg.region}
    if cfg.endpoint:
        s3_cfg["endpoint"] = cfg.endpoint
    if cfg.force_path_style is not None:
        s3_cfg["virtual_hosted_style_request"] = not cfg.force_path_style
    client_opts: dict[str, Any] = {
        "allow_http": cfg.allow_http,
        "connect_timeout": timedelta(seconds=cfg.connect_timeout),
        "timeout": timedelta(seconds=cfg.timeout),
    }
    extra: dict[str, Any] = {}
    if cfg.access_key_id:
        extra["credential_provider"] = _static_credentials(cfg)
    with s3_errors(obstore, "init", cfg.bucket):
        return obstore.store.S3Store(
            bucket=cfg.bucket,
            config=s3_cfg,
            client_options=client_opts,
            **extra,
        )


def _static_credentials(cfg: S3Config) -> Callable[[], dict[str, Any]]:
    """Provide exactly the configured keys.

    ``obstore`` fills settings that are left out from ``AWS_*`` variables, so keys passed as
    settings could be sent together with an unrelated ``AWS_SESSION_TOKEN``.
    """
    credentials = {
        "access_key_id": cfg.access_key_id,
        "secret_access_key": cfg.secret_access_key.get_secret_value(),
        "token": cfg.session_token.get_secret_value() or None,
        "expires_at": None,
    }
    return lambda: credentials


def extract_s3_content_type(res: Any) -> str | None:
    """Extract Content-Type from an ``obstore`` HEAD response attributes mapping."""
    attrs = getattr(res, "attributes", None)
    if isinstance(attrs, dict):
        for key, val in attrs.items():
            if str(key).lower() == "content-type" and val:
                return str(val).strip()
    return None
