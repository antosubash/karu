"""Karu storage subsystem: local dir_fd+O_NOFOLLOW, memory, lazy obstore S3, and routes."""

from __future__ import annotations

from karu._internal.scope import require_app
from karu.storage.contracts import (
    Disk,
    ExpiredSignatureError,
    FileNotFoundOnDiskError,
    InvalidSignatureError,
    Metadata,
    PathConflictError,
    PathTraversalError,
    SignedRequest,
    StorageError,
    StorageForbiddenError,
    VerifiedStorageSignature,
    guess_content_type,
)
from karu.storage.local import LocalDisk
from karu.storage.manager import CustomDisk, StorageDriverFactory, StorageManager
from karu.storage.memory import MemoryDisk
from karu.storage.path_safety import normalize_prefix, normalize_storage_path
from karu.storage.routes import (
    DEFAULT_MAX_UPLOAD_BYTES,
    NOSNIFF_VALUE,
    SANDBOX_CSP,
    disk_download,
    disk_file,
    mount_storage_routes,
)
from karu.storage.s3 import S3Config, S3Disk
from karu.storage.signing import (
    STORAGE_URL_DOMAIN,
    safe_content_disposition,
)
from karu.storage.uploads import store_upload


def disk(name: str | None = None) -> Disk:
    """Return a named (or default) storage disk from the active ``UnitScope``'s ``App``."""
    return require_app("karu.storage.disk").storage.disk(name)


__all__ = [
    "DEFAULT_MAX_UPLOAD_BYTES",
    "NOSNIFF_VALUE",
    "SANDBOX_CSP",
    "STORAGE_URL_DOMAIN",
    "CustomDisk",
    "Disk",
    "ExpiredSignatureError",
    "FileNotFoundOnDiskError",
    "InvalidSignatureError",
    "LocalDisk",
    "MemoryDisk",
    "Metadata",
    "PathConflictError",
    "PathTraversalError",
    "S3Config",
    "S3Disk",
    "SignedRequest",
    "StorageDriverFactory",
    "StorageError",
    "StorageForbiddenError",
    "StorageManager",
    "VerifiedStorageSignature",
    "disk",
    "disk_download",
    "disk_file",
    "guess_content_type",
    "mount_storage_routes",
    "normalize_prefix",
    "normalize_storage_path",
    "safe_content_disposition",
    "store_upload",
]
