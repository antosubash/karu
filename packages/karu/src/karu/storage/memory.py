"""In-memory storage disk with full contract and URL-signing parity."""

from __future__ import annotations

import builtins
import hashlib
from collections.abc import AsyncIterable, AsyncIterator
from datetime import datetime

from karu._internal.protocols import Clock, EncrypterProtocol
from karu.dates import now as date_now
from karu.storage._served_disk import ServedDisk
from karu.storage.contracts import (
    FileNotFoundOnDiskError,
    Metadata,
    guess_content_type,
    validate_byte_range,
)
from karu.storage.path_safety import filter_listed_keys, normalize_storage_path

__all__ = ["MemoryDisk"]


class MemoryDisk(ServedDisk):
    """Thread-safe-in-loop in-memory ``Disk`` for unit tests and ``StorageFake``."""

    def __init__(
        self,
        *,
        name: str = "",
        public: bool = False,
        url_prefix: str = "/storage",
        base_url: str = "",
        encrypter: EncrypterProtocol | None = None,
        clock: Clock | None = None,
        cache_control: str = "",
    ) -> None:
        super().__init__(
            name=name,
            public=public,
            url_prefix=url_prefix,
            base_url=base_url,
            encrypter=encrypter,
            clock=clock,
            cache_control=cache_control,
        )
        self._files: dict[str, tuple[bytes, str, datetime, str]] = {}

    def _now(self) -> datetime:
        return self._clock.now() if self._clock is not None else date_now()

    def _store(self, norm: str, data: bytes, content_type: str | None) -> None:
        ct = content_type.strip() if content_type else guess_content_type(norm)
        etag = hashlib.sha256(data).hexdigest()[:32]
        self._files[norm] = (data, ct, self._now(), etag)

    async def get(self, path: str) -> bytes:
        norm = normalize_storage_path(path)
        entry = self._files.get(norm)
        if entry is None:
            raise FileNotFoundOnDiskError(f"File not found: {norm!r}.")
        return entry[0]

    async def get_range(self, path: str, start: int, end: int) -> bytes:
        validate_byte_range(start, end)
        data = await self.get(path)
        return data[start:end]

    async def get_stream(
        self,
        path: str,
        *,
        start: int = 0,
        end: int | None = None,
        chunk_size: int = 65536,
    ) -> AsyncIterator[bytes]:
        validate_byte_range(start, end)
        if chunk_size <= 0:
            raise ValueError("chunk_size must be positive.")
        data = (await self.get(path))[start:end]
        for offset in range(0, len(data), chunk_size):
            yield data[offset : offset + chunk_size]

    async def put(
        self,
        path: str,
        data: bytes | str,
        *,
        content_type: str | None = None,
    ) -> None:
        norm = normalize_storage_path(path)
        payload = data.encode("utf-8") if isinstance(data, str) else bytes(data)
        self._store(norm, payload, content_type)

    async def put_stream(
        self,
        path: str,
        chunks: AsyncIterable[bytes],
        *,
        content_type: str | None = None,
    ) -> None:
        norm = normalize_storage_path(path)
        buf = bytearray()
        async for chunk in chunks:
            buf.extend(chunk)
        self._store(norm, bytes(buf), content_type)

    async def exists(self, path: str) -> bool:
        norm = normalize_storage_path(path)
        return norm in self._files

    async def delete(self, path: str) -> None:
        norm = normalize_storage_path(path)
        self._files.pop(norm, None)

    async def copy(self, src: str, dst: str) -> None:
        src_norm = normalize_storage_path(src)
        dst_norm = normalize_storage_path(dst)
        entry = self._files.get(src_norm)
        if entry is None:
            raise FileNotFoundOnDiskError(f"File not found: {src_norm!r}.")
        data, content_type, _, etag = entry
        self._files[dst_norm] = (data, content_type, self._now(), etag)

    async def move(self, src: str, dst: str) -> None:
        src_norm = normalize_storage_path(src)
        dst_norm = normalize_storage_path(dst)
        entry = self._files.get(src_norm)
        if entry is None:
            raise FileNotFoundOnDiskError(f"File not found: {src_norm!r}.")
        data, content_type, _, etag = entry
        self._files[dst_norm] = (data, content_type, self._now(), etag)
        if dst_norm != src_norm:
            del self._files[src_norm]

    async def stat(self, path: str) -> Metadata:
        norm = normalize_storage_path(path)
        entry = self._files.get(norm)
        if entry is None:
            raise FileNotFoundOnDiskError(f"File not found: {norm!r}.")
        data, content_type, last_modified, etag = entry
        return Metadata(
            path=norm,
            size=len(data),
            last_modified=last_modified,
            content_type=content_type,
            etag=etag,
        )

    async def list(self, prefix: str = "") -> builtins.list[str]:
        return filter_listed_keys(self._files, prefix)
