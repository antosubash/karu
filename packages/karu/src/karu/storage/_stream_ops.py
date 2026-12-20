"""Cancellation-safe shielded fd acquisition and cleanup helpers for LocalDisk."""

from __future__ import annotations

import asyncio
import contextlib
import os
from pathlib import Path

from karu.storage.path_safety import (
    open_read_fd_safe,
    open_temp_write_safe,
    unlink_temp_safe,
)

__all__ = [
    "cleanup_temp_fds",
    "close_fd_safe",
    "open_read_shielded",
    "open_temp_shielded",
    "write_all_fd",
]


def close_fd_safe(fd: int) -> None:
    with contextlib.suppress(OSError):
        os.close(fd)


def write_all_fd(fd: int, data: bytes) -> None:
    view = memoryview(data)
    written = 0
    while written < len(view):
        written += os.write(fd, view[written:])


def cleanup_temp_fds(
    parent_fd: int,
    tmp_name: str,
    tmp_fd: int | None,
    *,
    unlink: bool,
) -> None:
    if tmp_fd is not None:
        close_fd_safe(tmp_fd)
    if unlink:
        unlink_temp_safe(parent_fd, tmp_name)
    close_fd_safe(parent_fd)


async def open_read_shielded(root: Path, norm: str) -> int:
    task = asyncio.create_task(asyncio.to_thread(open_read_fd_safe, root, norm))
    try:
        return await asyncio.shield(task)
    except BaseException:

        def _cleanup(done: asyncio.Task[int]) -> None:
            if not done.cancelled() and done.exception() is None:
                close_fd_safe(done.result())

        if task.done():
            _cleanup(task)
        else:
            task.add_done_callback(_cleanup)
        raise


async def open_temp_shielded(root: Path, norm: str) -> tuple[int, str, int, str]:
    task = asyncio.create_task(asyncio.to_thread(open_temp_write_safe, root, norm))
    try:
        return await asyncio.shield(task)
    except BaseException:

        def _cleanup(done: asyncio.Task[tuple[int, str, int, str]]) -> None:
            if not done.cancelled() and done.exception() is None:
                parent_fd, _leaf, tmp_fd, tmp_name = done.result()
                cleanup_temp_fds(parent_fd, tmp_name, tmp_fd, unlink=True)

        if task.done():
            _cleanup(task)
        else:
            task.add_done_callback(_cleanup)
        raise
