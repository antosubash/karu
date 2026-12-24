"""OS-enforced symlink-safe LocalDisk backed by POSIX ``dir_fd`` + ``O_NOFOLLOW``."""

from __future__ import annotations

import asyncio
import builtins
import os
from collections.abc import AsyncIterable, AsyncIterator, Sequence
from datetime import UTC, datetime
from pathlib import Path

from karu._internal.protocols import Clock, EncrypterProtocol
from karu.storage._fs_ops import (
    copy_file_safe,
    delete_file_safe,
    list_files_safe,
    move_file_safe,
    read_bytes_safe,
    read_range_safe,
    stat_file_safe,
    write_all_fd,
    write_bytes_atomic_safe,
)
from karu.storage._served_disk import ServedDisk
from karu.storage._stream_ops import (
    cleanup_temp_fds,
    close_fd_safe,
    open_read_shielded,
    open_temp_shielded,
)
from karu.storage.contracts import (
    FileNotFoundOnDiskError,
    Metadata,
    PathConflictError,
    guess_content_type,
    validate_byte_range,
)
from karu.storage.path_safety import normalize_storage_path, replace_temp_safe

__all__ = ["LocalDisk"]


class LocalDisk(ServedDisk):
    """Local filesystem disk strictly confined to ``root`` via ``dir_fd`` + ``O_NOFOLLOW``.

    ``nested_roots`` are the roots of other disks inside this one, whose folders must stay.
    """

    def __init__(
        self,
        root: str | Path,
        *,
        name: str = "",
        public: bool = False,
        url_prefix: str = "/storage",
        base_url: str = "",
        encrypter: EncrypterProtocol | None = None,
        clock: Clock | None = None,
        nested_roots: Sequence[Path] = (),
    ) -> None:
        super().__init__(
            name=name,
            public=public,
            url_prefix=url_prefix,
            base_url=base_url,
            encrypter=encrypter,
            clock=clock,
        )
        self._root = Path(root)
        self._nested_roots = tuple(Path(nested).absolute() for nested in nested_roots)

    @property
    def root(self) -> Path:
        return self._root

    def path(self, rel_path: str) -> Path:
        """Return the normalized filesystem path under root (does not follow symlinks)."""
        norm = normalize_storage_path(rel_path)
        return self._root / norm

    def _write_key(self, path: str) -> str:
        """Normalize a key to write, refusing one that needs a file where another root is."""
        norm = normalize_storage_path(path)
        target = self._root.absolute() / norm
        if any(target == nested or target in nested.parents for nested in self._nested_roots):
            raise PathConflictError(f"The folder of another disk is in the way of {norm!r}.")
        return norm

    async def get(self, path: str) -> bytes:
        norm = normalize_storage_path(path)
        return await asyncio.to_thread(read_bytes_safe, self._root, norm)

    async def get_range(self, path: str, start: int, end: int) -> bytes:
        norm = normalize_storage_path(path)
        return await asyncio.to_thread(read_range_safe, self._root, norm, start, end)

    async def get_stream(
        self,
        path: str,
        *,
        start: int = 0,
        end: int | None = None,
        chunk_size: int = 65536,
    ) -> AsyncIterator[bytes]:
        norm = normalize_storage_path(path)
        validate_byte_range(start, end)
        if chunk_size <= 0:
            raise ValueError("chunk_size must be positive.")
        fd = await open_read_shielded(self._root, norm)
        io_task: asyncio.Task[bytes] | None = None
        pos = start
        try:
            while end is None or pos < end:
                size = chunk_size if end is None else min(chunk_size, end - pos)
                io_task = asyncio.create_task(asyncio.to_thread(os.pread, fd, size, pos))
                chunk = await asyncio.shield(io_task)
                if not chunk:
                    break
                pos += len(chunk)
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
        norm = self._write_key(path)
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
        norm = self._write_key(path)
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
        return True

    async def delete(self, path: str) -> None:
        norm = normalize_storage_path(path)
        await asyncio.to_thread(delete_file_safe, self._root, norm)

    async def copy(self, src: str, dst: str) -> None:
        src_norm = normalize_storage_path(src)
        dst_norm = self._write_key(dst)
        await asyncio.to_thread(copy_file_safe, self._root, src_norm, dst_norm)

    async def move(self, src: str, dst: str) -> None:
        src_norm = normalize_storage_path(src)
        dst_norm = self._write_key(dst)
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
