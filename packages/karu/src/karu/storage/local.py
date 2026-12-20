"""OS-enforced symlink-safe LocalDisk backed by POSIX ``dir_fd`` + ``O_NOFOLLOW``."""

from __future__ import annotations

import asyncio
import builtins
import os
from collections.abc import AsyncIterable, AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

from karu._internal.protocols import Clock, EncrypterProtocol
from karu.storage._fs_ops import read_range_safe
from karu.storage._stream_ops import (
    cleanup_temp_fds,
    close_fd_safe,
    open_read_shielded,
    open_temp_shielded,
    write_all_fd,
)
from karu.storage.contracts import (
    FileNotFoundOnDiskError,
    Metadata,
    PathTraversalError,
    SignedRequest,
    guess_content_type,
)
from karu.storage.path_safety import (
    copy_file_safe,
    delete_file_safe,
    list_files_safe,
    move_file_safe,
    normalize_storage_path,
    read_bytes_safe,
    replace_temp_safe,
    stat_file_safe,
    write_bytes_atomic_safe,
)
from karu.storage.signing import (
    VerifiedStorageSignature,
    build_storage_url,
    sign_storage_request,
    verify_storage_request,
)

__all__ = ["LocalDisk"]


class LocalDisk:
    """Local filesystem disk strictly confined to ``root`` via ``dir_fd`` + ``O_NOFOLLOW``."""

    def __init__(
        self,
        root: str | Path,
        *,
        public: bool = False,
        url_prefix: str = "/storage",
        base_url: str = "",
        encrypter: EncrypterProtocol | None = None,
        clock: Clock | None = None,
    ) -> None:
        self._root = Path(root)
        self.public = public
        self._url_prefix = url_prefix
        self._base_url = base_url
        self._encrypter = encrypter
        self._clock = clock

    @property
    def root(self) -> Path:
        return self._root

    def path(self, rel_path: str) -> Path:
        """Return the normalized filesystem path under root (does not follow symlinks)."""
        norm = normalize_storage_path(rel_path)
        return self._root / norm

    async def get(self, path: str) -> bytes:
        norm = normalize_storage_path(path)
        return await asyncio.to_thread(read_bytes_safe, self._root, norm)

    async def get_range(self, path: str, start: int, end: int) -> bytes:
        norm = normalize_storage_path(path)
        if start < 0 or end < start:
            raise ValueError(f"Invalid byte range [{start}, {end}): expected 0 <= start <= end.")
        return await asyncio.to_thread(read_range_safe, self._root, norm, start, end)

    async def get_stream(self, path: str, *, chunk_size: int = 65536) -> AsyncIterator[bytes]:
        norm = normalize_storage_path(path)
        if chunk_size <= 0:
            raise ValueError("chunk_size must be positive.")
        fd = await open_read_shielded(self._root, norm)
        io_task: asyncio.Task[bytes] | None = None
        try:
            while True:
                io_task = asyncio.create_task(asyncio.to_thread(os.read, fd, chunk_size))
                chunk = await asyncio.shield(io_task)
                if not chunk:
                    break
                yield chunk
        finally:
            if io_task is not None and not io_task.done():
                io_task.add_done_callback(lambda _t: close_fd_safe(fd))
            else:
                close_fd_safe(fd)

    async def put(
        self,
        path: str,
        data: bytes | str,
        *,
        content_type: str | None = None,
    ) -> None:
        del content_type  # Local POSIX disk infers MIME type from key extension on stat/serve.
        norm = normalize_storage_path(path)
        payload = data.encode("utf-8") if isinstance(data, str) else bytes(data)
        await asyncio.to_thread(write_bytes_atomic_safe, self._root, norm, payload)

    async def put_stream(
        self,
        path: str,
        chunks: AsyncIterable[bytes],
        *,
        content_type: str | None = None,
    ) -> None:
        del content_type
        norm = normalize_storage_path(path)
        parent_fd, leaf, tmp_fd, tmp_name = await open_temp_shielded(self._root, norm)
        tmp_open = True
        replaced = False
        io_task: asyncio.Task[None] | None = None
        try:
            async for chunk in chunks:
                if chunk:
                    io_task = asyncio.create_task(
                        asyncio.to_thread(write_all_fd, tmp_fd, bytes(chunk))
                    )
                    await asyncio.shield(io_task)
            close_fd_safe(tmp_fd)
            tmp_open = False
            io_task = asyncio.create_task(
                asyncio.to_thread(replace_temp_safe, parent_fd, leaf, tmp_name, norm)
            )
            await asyncio.shield(io_task)
            replaced = True
        finally:
            pending_tmp = tmp_fd if tmp_open else None
            if io_task is not None and not io_task.done():
                io_task.add_done_callback(
                    lambda _t: cleanup_temp_fds(
                        parent_fd, tmp_name, pending_tmp, unlink=not replaced
                    )
                )
            else:
                cleanup_temp_fds(parent_fd, tmp_name, pending_tmp, unlink=not replaced)

    async def exists(self, path: str) -> bool:
        norm = normalize_storage_path(path)
        try:
            await asyncio.to_thread(stat_file_safe, self._root, norm)
        except FileNotFoundOnDiskError:
            return False
        except PathTraversalError:
            raise
        return True

    async def delete(self, path: str) -> None:
        norm = normalize_storage_path(path)
        await asyncio.to_thread(delete_file_safe, self._root, norm)

    async def copy(self, src: str, dst: str) -> None:
        src_norm = normalize_storage_path(src)
        dst_norm = normalize_storage_path(dst)
        await asyncio.to_thread(copy_file_safe, self._root, src_norm, dst_norm)

    async def move(self, src: str, dst: str) -> None:
        src_norm = normalize_storage_path(src)
        dst_norm = normalize_storage_path(dst)
        await asyncio.to_thread(move_file_safe, self._root, src_norm, dst_norm)

    async def stat(self, path: str) -> Metadata:
        norm = normalize_storage_path(path)
        st = await asyncio.to_thread(stat_file_safe, self._root, norm)
        return Metadata(
            path=norm,
            size=st.st_size,
            last_modified=datetime.fromtimestamp(st.st_mtime, tz=UTC),
            content_type=guess_content_type(norm),
            etag=f"{st.st_size}-{st.st_mtime_ns}",
        )

    async def list(self, prefix: str = "") -> builtins.list[str]:
        return await asyncio.to_thread(list_files_safe, self._root, prefix)

    def url(self, path: str) -> str:
        return build_storage_url(self._base_url, self._url_prefix, path)

    def temporary_url(
        self,
        path: str,
        expires_in: timedelta,
        *,
        filename: str | None = None,
    ) -> SignedRequest:
        return sign_storage_request(
            method="GET",
            path=path,
            expires_in=expires_in,
            encrypter=self._encrypter,
            clock=self._clock,
            url_prefix=self._url_prefix,
            base_url=self._base_url,
            filename=filename,
        )

    def temporary_upload_url(
        self,
        path: str,
        expires_in: timedelta,
        *,
        content_type: str | None = None,
    ) -> SignedRequest:
        return sign_storage_request(
            method="PUT",
            path=path,
            expires_in=expires_in,
            encrypter=self._encrypter,
            clock=self._clock,
            url_prefix=self._url_prefix,
            base_url=self._base_url,
            content_type=content_type,
        )

    def verify_signed_request(
        self,
        method: str,
        path: str,
        raw_query: str | bytes,
        *,
        content_type: str | None = None,
    ) -> VerifiedStorageSignature:
        return verify_storage_request(
            method=method,
            path=path,
            raw_query=raw_query,
            encrypter=self._encrypter,
            clock=self._clock,
            content_type=content_type,
        )
