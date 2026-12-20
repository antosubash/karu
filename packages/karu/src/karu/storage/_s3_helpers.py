"""Error translation, store construction, and response helpers for ``S3Disk``."""

from __future__ import annotations

import contextlib
import re
from collections.abc import Generator
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from karu.storage.contracts import FileNotFoundOnDiskError, StorageError

if TYPE_CHECKING:
    from karu.storage.s3 import S3Config

__all__ = [
    "build_s3_store",
    "extract_s3_content_type",
    "is_range_out_of_bounds",
    "s3_errors",
    "s3_not_found",
]

_RANGE_416_RE = re.compile(r"StartTooLarge|InvalidRange|\bstatus[:\s]+416\b|\b416\s+Range")


def is_range_out_of_bounds(exc: BaseException) -> bool:
    """Return True when an obstore error indicates a 416 / StartTooLarge range fault."""
    return _RANGE_416_RE.search(str(exc)) is not None


@contextlib.contextmanager
def s3_errors(obstore: Any, operation: str, path: str) -> Generator[None]:
    """Wrap ``obstore.exceptions.BaseError`` (except ``FileNotFoundError``) as ``StorageError``."""
    try:
        yield
    except FileNotFoundError:
        raise
    except Exception as exc:
        base_err = getattr(getattr(obstore, "exceptions", None), "BaseError", None)
        if isinstance(base_err, type) and isinstance(exc, base_err):
            raise StorageError(f"S3 {operation} failed for {path!r}: {exc}") from exc
        raise


@contextlib.contextmanager
def s3_not_found(obstore: Any, operation: str, path: str) -> Generator[None]:
    """Wrap ``obstore`` errors as ``StorageError`` and ``FileNotFoundError`` as disk error."""
    with s3_errors(obstore, operation, path):
        try:
            yield
        except FileNotFoundError as exc:
            raise FileNotFoundOnDiskError(f"File not found: {path!r}.") from exc


def build_s3_store(obstore: Any, cfg: S3Config) -> Any:
    """Construct an ``obstore.store.S3Store`` from ``S3Config``, wrapping errors."""
    s3_cfg: dict[str, Any] = {"region": cfg.region}
    if cfg.endpoint:
        s3_cfg["endpoint"] = cfg.endpoint
    if cfg.access_key_id:
        s3_cfg["aws_access_key_id"] = cfg.access_key_id
    secret = cfg.secret_access_key.get_secret_value()
    if secret:
        s3_cfg["aws_secret_access_key"] = secret
    if cfg.force_path_style is not None:
        s3_cfg["virtual_hosted_style_request"] = not cfg.force_path_style
    client_opts: dict[str, Any] = {
        "allow_http": cfg.allow_http,
        "connect_timeout": timedelta(seconds=cfg.connect_timeout),
        "timeout": timedelta(seconds=cfg.timeout),
    }
    with s3_errors(obstore, "init", cfg.bucket):
        return obstore.store.S3Store(
            bucket=cfg.bucket,
            config=s3_cfg,
            client_options=client_opts,
        )


def extract_s3_content_type(res: Any) -> str | None:
    """Extract Content-Type from an ``obstore`` HEAD response attributes mapping."""
    attrs = getattr(res, "attributes", None)
    if isinstance(attrs, dict):
        for key, val in attrs.items():
            if str(key).lower() == "content-type" and val:
                return str(val).strip()
    return None
