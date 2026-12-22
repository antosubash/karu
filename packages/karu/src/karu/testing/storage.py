"""In-memory StorageFake helper wrapping MemoryDisk with rich assertions."""

from __future__ import annotations

import builtins
from collections.abc import AsyncIterable, AsyncIterator
from datetime import timedelta

from karu._internal.protocols import Clock, EncrypterProtocol
from karu.storage.contracts import Metadata, SignedRequest
from karu.storage.memory import MemoryDisk
from karu.storage.path_safety import filter_listed_keys, normalize_prefix, normalize_storage_path
from karu.storage.signing import VerifiedStorageSignature

__all__ = ["StorageFake"]


class StorageFake:
    """Test double wrapping ``MemoryDisk`` with synchronous state assertions."""

    def __init__(
        self,
        disk: MemoryDisk | None = None,
        *,
        public: bool = False,
        url_prefix: str = "/storage",
        base_url: str = "",
        encrypter: EncrypterProtocol | None = None,
        clock: Clock | None = None,
    ) -> None:
        self._disk = (
            disk
            if disk is not None
            else MemoryDisk(
                public=public,
                url_prefix=url_prefix,
                base_url=base_url,
                encrypter=encrypter,
                clock=clock,
            )
        )

    @property
    def disk(self) -> MemoryDisk:
        return self._disk

    @property
    def public(self) -> bool:
        return self._disk.public

    @public.setter
    def public(self, value: bool) -> None:
        self._disk.public = value

    def assert_exists(self, path: str) -> None:
        norm = normalize_storage_path(path)
        if norm not in self._disk._files:
            raise AssertionError(f"Expected file {norm!r} to exist on fake disk.")

    def assert_missing(self, path: str) -> None:
        norm = normalize_storage_path(path)
        if norm in self._disk._files:
            raise AssertionError(f"Expected file {norm!r} to be missing on fake disk.")

    def assert_content(self, path: str, expected: bytes | str) -> None:
        norm = normalize_storage_path(path)
        entry = self._disk._files.get(norm)
        if entry is None:
            raise AssertionError(f"Expected file {norm!r} to exist on fake disk.")
        expected_bytes = expected.encode("utf-8") if isinstance(expected, str) else expected
        if entry[0] != expected_bytes:
            raise AssertionError(
                f"Content mismatch for {norm!r}: expected {expected_bytes!r}, got {entry[0]!r}."
            )

    def assert_size(self, path: str, expected: int) -> None:
        norm = normalize_storage_path(path)
        entry = self._disk._files.get(norm)
        if entry is None:
            raise AssertionError(f"Expected file {norm!r} to exist on fake disk.")
        actual = len(entry[0])
        if actual != expected:
            raise AssertionError(f"Size mismatch for {norm!r}: expected {expected}, got {actual}.")

    def assert_count(self, expected: int, prefix: str = "") -> None:
        actual = len(filter_listed_keys(self._disk._files, prefix))
        if actual != expected:
            norm_prefix = normalize_prefix(prefix)
            raise AssertionError(
                f"Count mismatch for prefix {norm_prefix!r}: expected {expected}, got {actual}."
            )

    async def get(self, path: str) -> bytes:
        return await self._disk.get(path)

    async def get_range(self, path: str, start: int, end: int) -> bytes:
        return await self._disk.get_range(path, start, end)

    def get_stream(self, path: str, *, chunk_size: int = 65536) -> AsyncIterator[bytes]:
        return self._disk.get_stream(path, chunk_size=chunk_size)

    async def put(
        self,
        path: str,
        data: bytes | str,
        *,
        content_type: str | None = None,
    ) -> None:
        await self._disk.put(path, data, content_type=content_type)

    async def put_stream(
        self,
        path: str,
        chunks: AsyncIterable[bytes],
        *,
        content_type: str | None = None,
    ) -> None:
        await self._disk.put_stream(path, chunks, content_type=content_type)

    async def exists(self, path: str) -> bool:
        return await self._disk.exists(path)

    async def delete(self, path: str) -> None:
        await self._disk.delete(path)

    async def copy(self, src: str, dst: str) -> None:
        await self._disk.copy(src, dst)

    async def move(self, src: str, dst: str) -> None:
        await self._disk.move(src, dst)

    async def stat(self, path: str) -> Metadata:
        return await self._disk.stat(path)

    async def list(self, prefix: str = "") -> builtins.list[str]:
        return await self._disk.list(prefix)

    def url(self, path: str) -> str:
        return self._disk.url(path)

    def temporary_url(
        self,
        path: str,
        expires_in: timedelta,
        *,
        filename: str | None = None,
    ) -> SignedRequest:
        return self._disk.temporary_url(path, expires_in, filename=filename)

    def temporary_upload_url(
        self,
        path: str,
        expires_in: timedelta,
        *,
        content_type: str | None = None,
    ) -> SignedRequest:
        return self._disk.temporary_upload_url(path, expires_in, content_type=content_type)

    def verify_signed_request(
        self,
        method: str,
        path: str,
        raw_query: str | bytes,
        *,
        content_type: str | None = None,
        url_prefix: str | None = None,
    ) -> VerifiedStorageSignature:
        return self._disk.verify_signed_request(
            method, path, raw_query, content_type=content_type, url_prefix=url_prefix
        )
