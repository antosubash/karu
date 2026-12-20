"""High-level symlink-safe file operations built on ``dir_fd`` + ``O_NOFOLLOW`` primitives."""

from __future__ import annotations

import errno
import os
import shutil
import stat
from pathlib import Path

from karu.storage.contracts import FileNotFoundOnDiskError, PathTraversalError

__all__ = [
    "copy_file_safe",
    "delete_file_safe",
    "list_files_safe",
    "move_file_safe",
    "read_bytes_safe",
    "read_range_safe",
    "stat_file_safe",
    "write_bytes_atomic_safe",
]


def read_bytes_safe(root: Path, rel_path: str) -> bytes:
    """Read all bytes of a regular file without following any symlink hop."""
    from karu.storage.path_safety import open_read_fd_safe

    fd = open_read_fd_safe(root, rel_path)
    with os.fdopen(fd, "rb") as handle:
        return handle.read()


def read_range_safe(root: Path, rel_path: str, start: int, end: int) -> bytes:
    """Read half-open byte range ``[start, end)`` without following any symlink hop."""
    from karu.storage.path_safety import open_read_fd_safe

    if start < 0 or end < start:
        raise ValueError(f"Invalid byte range [{start}, {end}): expected 0 <= start <= end.")
    fd = open_read_fd_safe(root, rel_path)
    with os.fdopen(fd, "rb") as handle:
        if end == start:
            return b""
        handle.seek(start)
        return handle.read(end - start)


def write_bytes_atomic_safe(root: Path, rel_path: str, data: bytes) -> None:
    """Atomically write bytes via a sibling temp file and ``os.replace(..., dir_fd=...)``."""
    from karu.storage.path_safety import (
        open_temp_write_safe,
        replace_temp_safe,
        unlink_temp_safe,
    )

    parent_fd, leaf, tmp_fd, tmp_name = open_temp_write_safe(root, rel_path)
    try:
        try:
            view = memoryview(data)
            written = 0
            while written < len(view):
                written += os.write(tmp_fd, view[written:])
        finally:
            os.close(tmp_fd)
        replace_temp_safe(parent_fd, leaf, tmp_name, rel_path)
    except BaseException:
        unlink_temp_safe(parent_fd, tmp_name)
        raise
    finally:
        os.close(parent_fd)


def stat_file_safe(root: Path, rel_path: str) -> os.stat_result:
    """Stat a regular file via ``dir_fd`` + ``lstat``, rejecting symlinks."""
    from karu.storage.path_safety import (
        normalize_storage_path,
        root_and_parent,
        translate_oserror,
    )

    norm = normalize_storage_path(rel_path)
    with root_and_parent(root, norm, create=False) as (parent_fd, leaf):
        try:
            st = os.lstat(leaf, dir_fd=parent_fd)
        except OSError as exc:
            raise translate_oserror(exc, norm) from exc
        if stat.S_ISLNK(st.st_mode):
            raise PathTraversalError(f"Symlink traversal rejected: {norm!r}.")
        if not stat.S_ISREG(st.st_mode):
            raise FileNotFoundOnDiskError(f"Not a regular file: {norm!r}.")
        return st


def delete_file_safe(root: Path, rel_path: str) -> None:
    """Unlink a regular file safely; reject symlinks and ignore missing files."""
    from karu.storage.path_safety import normalize_storage_path, root_and_parent

    norm = normalize_storage_path(rel_path)
    if not root.exists():
        return
    try:
        with root_and_parent(root, norm, create=False) as (parent_fd, leaf):
            try:
                st = os.lstat(leaf, dir_fd=parent_fd)
            except FileNotFoundError:
                return
            if stat.S_ISLNK(st.st_mode):
                raise PathTraversalError(f"Refusing to delete symlink: {norm!r}.")
            if not stat.S_ISREG(st.st_mode):
                raise PathTraversalError(f"Refusing to delete non-regular file: {norm!r}.")
            os.unlink(leaf, dir_fd=parent_fd)
    except FileNotFoundOnDiskError:
        return


def copy_file_safe(root: Path, src: str, dst: str) -> None:
    """Copy a regular file safely inside root without following symlinks."""
    from karu.storage.path_safety import (
        normalize_storage_path,
        open_read_fd_safe,
        open_temp_write_safe,
        replace_temp_safe,
        unlink_temp_safe,
    )

    src_norm = normalize_storage_path(src)
    dst_norm = normalize_storage_path(dst)
    src_fd = open_read_fd_safe(root, src_norm)
    try:
        parent_fd, leaf, tmp_fd, tmp_name = open_temp_write_safe(root, dst_norm)
    except BaseException:
        os.close(src_fd)
        raise
    try:
        with os.fdopen(src_fd, "rb") as reader:
            src_fd = -1
            with os.fdopen(tmp_fd, "wb") as writer:
                tmp_fd = -1
                shutil.copyfileobj(reader, writer, length=65536)
        replace_temp_safe(parent_fd, leaf, tmp_name, dst_norm)
    except BaseException:
        if src_fd >= 0:
            os.close(src_fd)
        if tmp_fd >= 0:
            os.close(tmp_fd)
        unlink_temp_safe(parent_fd, tmp_name)
        raise
    finally:
        os.close(parent_fd)


def move_file_safe(root: Path, src: str, dst: str) -> None:
    """Atomically move a regular file inside root without following symlinks."""
    from karu.storage.path_safety import (
        assert_not_symlink_or_dir,
        normalize_storage_path,
        open_root_fd,
        translate_oserror,
        walk_parent_dir_fd,
    )

    src_norm = normalize_storage_path(src)
    dst_norm = normalize_storage_path(dst)
    root_fd = open_root_fd(root, create=True)
    src_pfd = dst_pfd = -1
    try:
        src_pfd, src_leaf = walk_parent_dir_fd(root_fd, src_norm, create=False)
        try:
            st = os.lstat(src_leaf, dir_fd=src_pfd)
        except OSError as exc:
            raise translate_oserror(exc, src_norm) from exc
        if stat.S_ISLNK(st.st_mode):
            raise PathTraversalError(f"Symlink traversal rejected: {src_norm!r}.")
        if not stat.S_ISREG(st.st_mode):
            raise FileNotFoundOnDiskError(f"Not a regular file: {src_norm!r}.")
        dst_pfd, dst_leaf = walk_parent_dir_fd(root_fd, dst_norm, create=True)
        assert_not_symlink_or_dir(dst_pfd, dst_leaf, dst_norm)
        os.replace(src_leaf, dst_leaf, src_dir_fd=src_pfd, dst_dir_fd=dst_pfd)
    finally:
        if src_pfd >= 0:
            os.close(src_pfd)
        if dst_pfd >= 0:
            os.close(dst_pfd)
        os.close(root_fd)


def _walk_dir_files(dir_fd: int, rel_base: str, out: list[str]) -> None:
    from karu.storage.path_safety import DIR_FLAGS

    with os.scandir(dir_fd) as entries:
        for entry in entries:
            name = entry.name
            if name.startswith(".karu-tmp-"):
                continue
            try:
                st = os.lstat(name, dir_fd=dir_fd)
            except FileNotFoundError:
                continue
            if stat.S_ISLNK(st.st_mode):
                continue
            child_key = f"{rel_base}/{name}" if rel_base else name
            if stat.S_ISDIR(st.st_mode):
                try:
                    sub_fd = os.open(name, DIR_FLAGS, dir_fd=dir_fd)
                except OSError as exc:
                    if exc.errno == errno.ELOOP:
                        continue
                    raise
                try:
                    _walk_dir_files(sub_fd, child_key, out)
                finally:
                    os.close(sub_fd)
            elif stat.S_ISREG(st.st_mode):
                out.append(child_key)


def list_files_safe(root: Path, prefix: str = "") -> list[str]:
    """List regular files matching prefix without following symlinks."""
    from karu.storage.path_safety import (
        filter_listed_keys,
        normalize_prefix,
        open_root_fd,
        step_dir_fd,
        walk_parent_dir_fd,
    )

    norm_prefix = normalize_prefix(prefix)
    if not root.exists():
        return []
    root_fd = open_root_fd(root, create=False)
    try:
        if not norm_prefix:
            out: list[str] = []
            _walk_dir_files(root_fd, "", out)
            out.sort()
            return out
        parts = norm_prefix.split("/")
        parent_fd, leaf = walk_parent_dir_fd(root_fd, norm_prefix, create=False)
        try:
            try:
                st = os.lstat(leaf, dir_fd=parent_fd)
            except FileNotFoundError:
                st = None
            if st is not None and stat.S_ISLNK(st.st_mode):
                raise PathTraversalError(f"Symlink traversal rejected: {norm_prefix!r}.")
            out = []
            if st is not None and stat.S_ISDIR(st.st_mode):
                sub_fd = step_dir_fd(parent_fd, leaf, norm_prefix, create=False)
                try:
                    _walk_dir_files(sub_fd, norm_prefix, out)
                finally:
                    os.close(sub_fd)
                out.sort()
                return out
            if prefix.endswith("/"):
                return []
            if st is not None and stat.S_ISREG(st.st_mode):
                return [norm_prefix]
            parent_rel = "/".join(parts[:-1])
            _walk_dir_files(parent_fd, parent_rel, out)
            return filter_listed_keys(out, prefix)
        finally:
            os.close(parent_fd)
    except FileNotFoundOnDiskError:
        return []
    finally:
        os.close(root_fd)
