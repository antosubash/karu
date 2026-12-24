"""Core protocols, value types, and exceptions for Karu storage disks."""

from __future__ import annotations

import builtins
import mimetypes
from collections.abc import AsyncIterable, AsyncIterator, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol, runtime_checkable

from karu._internal.errors import (
    ExpiredSignatureError as CoreExpiredSignatureError,
)
from karu._internal.errors import (
    InvalidSignatureError as CoreInvalidSignatureError,
)
from karu._internal.errors import KaruError

__all__ = [
    "Disk",
    "ExpiredSignatureError",
    "FileNotFoundOnDiskError",
    "InvalidSignatureError",
    "Metadata",
    "PathConflictError",
    "PathTraversalError",
    "SignedRequest",
    "SignedRequestVerifier",
    "StorageError",
    "StorageForbiddenError",
    "VerifiedStorageSignature",
    "guess_content_type",
    "validate_byte_range",
]


class StorageError(KaruError):
    """Base exception for storage errors carrying an HTTP-compatible status code."""

    status_code: int = 500


class FileNotFoundOnDiskError(StorageError):
    """Raised when the requested object does not exist on the disk."""

    status_code: int = 404


class PathTraversalError(StorageError):
    """Raised when a path escapes the disk root, contains illegal syntax, or hits a symlink."""

    status_code: int = 400


class PathConflictError(StorageError):
    """Raised on a write whose key needs a file where a folder is, or the other way around."""

    status_code: int = 409


class StorageForbiddenError(StorageError):
    """Raised when access to a storage object or upload endpoint is denied."""

    status_code: int = 403


class InvalidSignatureError(StorageForbiddenError, CoreInvalidSignatureError):
    """Raised when a signed storage URL is missing, malformed, or tampered."""

    status_code: int = 403


class ExpiredSignatureError(StorageForbiddenError, CoreExpiredSignatureError):
    """Raised when a signed storage URL signature has expired."""

    status_code: int = 403


@dataclass(frozen=True, slots=True)
class Metadata:
    """Object metadata returned by ``Disk.stat``."""

    path: str
    size: int
    last_modified: datetime
    content_type: str
    etag: str | None = None


@dataclass(frozen=True, slots=True)
class SignedRequest:
    """Signed HTTP download or upload request descriptor."""

    method: str
    url: str
    headers: Mapping[str, str]
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class VerifiedStorageSignature:
    """Validated metadata extracted from a signed storage URL."""

    path: str
    method: str
    expires_at: datetime
    filename: str | None = None
    content_type: str | None = None


def validate_byte_range(start: int, end: int | None) -> None:
    """Validate a half-open byte range ``[start, end)``; ``end=None`` means end of file."""
    if start < 0 or (end is not None and end < start):
        raise ValueError(f"Invalid byte range [{start}, {end}): expected 0 <= start <= end.")


_DEFAULT_CONTENT_TYPE = "application/octet-stream"
_COMPRESSED_CONTENT_TYPES = {
    "gzip": "application/gzip",
    "bzip2": "application/x-bzip2",
    "xz": "application/x-xz",
}


def guess_content_type(path: str) -> str:
    """Infer MIME type from a storage key, defaulting to ``application/octet-stream``."""
    guessed, encoding = mimetypes.guess_type(path)
    if encoding is not None:
        # ``guess_type("a.csv.gz")`` is ``("text/csv", "gzip")``, but the stored bytes are gzip.
        return _COMPRESSED_CONTENT_TYPES.get(encoding, _DEFAULT_CONTENT_TYPE)
    return guessed or _DEFAULT_CONTENT_TYPE


@runtime_checkable
class Disk(Protocol):
    """Unified async storage contract implemented by local, memory, and S3 disks."""

    async def get(self, path: str) -> bytes: ...

    async def get_range(self, path: str, start: int, end: int) -> bytes: ...

    def get_stream(
        self,
        path: str,
        *,
        start: int = 0,
        end: int | None = None,
        chunk_size: int = 65536,
    ) -> AsyncIterator[bytes]:
        """Stream the bytes ``[start, end)`` of one version of the object (all by default)."""
        ...

    async def put(
        self,
        path: str,
        data: bytes | str,
        *,
        content_type: str | None = None,
    ) -> None: ...

    async def put_stream(
        self,
        path: str,
        chunks: AsyncIterable[bytes],
        *,
        content_type: str | None = None,
    ) -> None: ...

    async def exists(self, path: str) -> bool: ...

    async def delete(self, path: str) -> None: ...

    async def copy(self, src: str, dst: str) -> None: ...

    async def move(self, src: str, dst: str) -> None: ...

    async def stat(self, path: str) -> Metadata: ...

    async def list(self, prefix: str = "") -> builtins.list[str]: ...

    def url(self, path: str) -> str: ...

    def temporary_url(
        self,
        path: str,
        expires_in: timedelta,
        *,
        filename: str | None = None,
    ) -> SignedRequest:
        """Return a signed GET request. ``S3Disk`` ignores ``filename`` via ``obstore.sign``."""
        ...

    def temporary_upload_url(
        self,
        path: str,
        expires_in: timedelta,
        *,
        content_type: str | None = None,
    ) -> SignedRequest:
        """Return a signed PUT request.

        ``S3Disk`` can't enforce ``content_type``: ``obstore.sign`` doesn't sign headers.
        """
        ...


@runtime_checkable
class SignedRequestVerifier(Protocol):
    """A disk whose signed URLs Karu verifies itself, as ``mount_storage_routes`` needs."""

    def verify_signed_request(
        self,
        method: str,
        path: str,
        raw_query: str | bytes,
        *,
        content_type: str | None = None,
        url_prefix: str | None = None,
    ) -> VerifiedStorageSignature: ...
