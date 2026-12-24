"""Path normalization and POSIX ``dir_fd`` + ``O_NOFOLLOW`` traversal primitives."""

from __future__ import annotations

import errno
import os
import secrets
import stat
from collections.abc import Generator, Iterable
from contextlib import contextmanager, suppress
from pathlib import Path

from karu.storage.contracts import (
    FileNotFoundOnDiskError,
    PathConflictError,
    PathTraversalError,
)

__all__ = [
    "DIR_FLAGS",
    "TMP_PREFIX",
    "filter_listed_keys",
    "normalize_prefix",
    "normalize_storage_path",
    "open_read_fd_safe",
    "open_root_fd",
    "open_temp_write_safe",
    "prepare_target",
    "replace_temp_safe",
    "root_and_parent",
    "step_dir_fd",
    "translate_oserror",
    "unlink_temp_safe",
    "walk_parent_dir_fd",
]

_O_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | _O_CLOEXEC
FILE_READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | _O_CLOEXEC
TMP_PREFIX = ".karu-tmp-"
TMP_WRITE_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | _O_CLOEXEC


def _validate_segment(segment: str, raw: str) -> None:
    if not segment:
        raise PathTraversalError(f"Empty path segment in {raw!r}.")
    if segment in (".", ".."):
        raise PathTraversalError(f"Relative path segment {segment!r} is forbidden in {raw!r}.")


def _check_illegal_chars(raw: str) -> None:
    if "\x00" in raw:
        raise PathTraversalError("Null byte in storage path.")
    if "\\" in raw:
        raise PathTraversalError("Backslash in storage path.")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
        raise PathTraversalError("Control character in storage path.")


def normalize_storage_path(raw: str) -> str:
    """Validate and normalize a relative POSIX object key; fail closed on traversal."""
    if not isinstance(raw, str) or not raw:
        raise PathTraversalError("Storage path must be a non-empty string.")
    _check_illegal_chars(raw)
    if raw.startswith("/"):
        raise PathTraversalError(f"Absolute storage path is forbidden: {raw!r}.")
    if raw.endswith("/"):
        raise PathTraversalError(f"Trailing slash in storage path is forbidden: {raw!r}.")
    parts = raw.split("/")
    for part in parts:
        _validate_segment(part, raw)
    return "/".join(parts)


def normalize_prefix(prefix: str) -> str:
    """Validate a listing prefix; empty string lists the entire disk root."""
    if not prefix:
        return ""
    _check_illegal_chars(prefix)
    if prefix.startswith("/"):
        raise PathTraversalError(f"Absolute storage prefix is forbidden: {prefix!r}.")
    trimmed = prefix[:-1] if prefix.endswith("/") else prefix
    if not trimmed:
        raise PathTraversalError(f"Invalid storage prefix: {prefix!r}.")
    parts = trimmed.split("/")
    for part in parts:
        _validate_segment(part, prefix)
    return "/".join(parts)


def filter_listed_keys(keys: Iterable[str], prefix: str) -> list[str]:
    """Filter object keys with harmonized directory-boundary and leaf-prefix semantics."""
    norm_prefix = normalize_prefix(prefix)
    if not norm_prefix:
        return sorted(keys)
    dir_prefix = f"{norm_prefix}/"
    if prefix.endswith("/"):
        return sorted(k for k in keys if k.startswith(dir_prefix))
    tail_offset = len(norm_prefix)
    exact_or_dir: list[str] = []
    leaf: list[str] = []
    for key in keys:
        if key == norm_prefix or key.startswith(dir_prefix):
            exact_or_dir.append(key)
        elif key.startswith(norm_prefix) and "/" not in key[tail_offset:]:
            leaf.append(key)
    return sorted(exact_or_dir if exact_or_dir else leaf)


def translate_oserror(exc: OSError, path: str, *, writing: bool = False) -> Exception:
    """Map an ``OSError`` for ``path`` to a storage error, or return it unchanged."""
    if exc.errno == errno.ELOOP:
        return PathTraversalError(f"Symlink traversal rejected: {path!r}.")
    if exc.errno == errno.ENAMETOOLONG and writing:
        return PathTraversalError(f"Storage path is too long: {path!r}.")
    if exc.errno == errno.EISDIR or (exc.errno == errno.ENOENT and writing):
        # Another write took the name, or removed the folder this one was about to use.
        return PathConflictError(f"Another write got in the way of {path!r}.")
    if exc.errno in (errno.ENOENT, errno.ENAMETOOLONG):
        return FileNotFoundOnDiskError(f"File not found: {path!r}.")
    if exc.errno == errno.ENOTDIR:
        return PathTraversalError(f"Non-directory encountered while traversing {path!r}.")
    return exc


def open_root_fd(root: Path, *, create: bool = True) -> int:
    """Open the storage root directory strictly without following symlinks."""
    if create:
        root.mkdir(parents=True, exist_ok=True)
    try:
        return os.open(root, DIR_FLAGS)
    except OSError as exc:
        raise translate_oserror(exc, str(root)) from exc


def step_dir_fd(dir_fd: int, name: str, rel_path: str, *, create: bool) -> int:
    """Open the folder ``name`` below ``dir_fd`` without following a symlink."""
    try:
        try:
            return os.open(name, DIR_FLAGS, dir_fd=dir_fd)
        except FileNotFoundError:
            if not create:
                raise
            with suppress(FileExistsError):
                os.mkdir(name, mode=0o755, dir_fd=dir_fd)
            return os.open(name, DIR_FLAGS, dir_fd=dir_fd)
    except NotADirectoryError as exc:
        # Linux reports a symlink opened with O_DIRECTORY | O_NOFOLLOW as ENOTDIR as well.
        if _is_regular_file(dir_fd, name):
            if create:
                raise PathConflictError(f"A file is in the way of {rel_path!r}.") from exc
            raise FileNotFoundOnDiskError(f"File not found: {rel_path!r}.") from exc
        raise translate_oserror(exc, rel_path) from exc
    except OSError as exc:
        raise translate_oserror(exc, rel_path, writing=create) from exc


def _is_regular_file(dir_fd: int, name: str) -> bool:
    try:
        return stat.S_ISREG(os.lstat(name, dir_fd=dir_fd).st_mode)
    except OSError:
        return False


def walk_parent_dir_fd(root_fd: int, rel_path: str, *, create: bool = False) -> tuple[int, str]:
    """Walk every parent segment using ``O_DIRECTORY | O_NOFOLLOW`` (caller owns returned fd)."""
    norm = normalize_storage_path(rel_path)
    parts = norm.split("/")
    leaf = parts[-1]
    current_fd = os.dup(root_fd)
    try:
        for part in parts[:-1]:
            next_fd = step_dir_fd(current_fd, part, norm, create=create)
            os.close(current_fd)
            current_fd = next_fd
    except BaseException:
        os.close(current_fd)
        raise
    return current_fd, leaf


@contextmanager
def root_and_parent(
    root: Path,
    rel_path: str,
    *,
    create: bool = False,
) -> Generator[tuple[int, str]]:
    root_fd = open_root_fd(root, create=create)
    try:
        parent_fd, leaf = walk_parent_dir_fd(root_fd, rel_path, create=create)
    finally:
        os.close(root_fd)
    try:
        yield parent_fd, leaf
    finally:
        os.close(parent_fd)


def prepare_target(parent_fd: int, leaf: str, rel_path: str) -> None:
    """Make sure a write may create or replace ``leaf``: no symlink, and no folder with files.

    Deleting or moving files leaves their folders behind. Those are removed here when a key
    needs the name, so that a disk behaves the same as one without folders.
    """
    try:
        st = os.lstat(leaf, dir_fd=parent_fd)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise translate_oserror(exc, rel_path, writing=True) from exc
    if stat.S_ISLNK(st.st_mode):
        raise PathTraversalError(f"Refusing to operate on symlink: {rel_path!r}.")
    if stat.S_ISDIR(st.st_mode) and not _remove_empty_dir(parent_fd, leaf):
        raise PathConflictError(f"A folder with files is in the way of {rel_path!r}.")


def _remove_empty_dir(parent_fd: int, name: str) -> bool:
    """Remove a folder that holds nothing but empty folders; return whether it is gone."""
    try:
        dir_fd = os.open(name, DIR_FLAGS, dir_fd=parent_fd)
        try:
            with os.scandir(dir_fd) as entries:
                children = [(entry.name, entry.is_dir(follow_symlinks=False)) for entry in entries]
            if not all(is_dir and _remove_empty_dir(dir_fd, child) for child, is_dir in children):
                return False
        finally:
            os.close(dir_fd)
        os.rmdir(name, dir_fd=parent_fd)
    except FileNotFoundError:
        return True
    except OSError as exc:
        if exc.errno in (errno.ENOTEMPTY, errno.EEXIST, errno.ENOTDIR, errno.ELOOP):
            return False
        raise
    return True


def open_read_fd_safe(root: Path, rel_path: str) -> int:
    """Open a regular file for reading strictly via ``dir_fd`` + ``O_NOFOLLOW``."""
    norm = normalize_storage_path(rel_path)
    with root_and_parent(root, norm, create=False) as (parent_fd, leaf):
        try:
            fd = os.open(leaf, FILE_READ_FLAGS, dir_fd=parent_fd)
        except OSError as exc:
            raise translate_oserror(exc, norm) from exc
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            os.close(fd)
            raise FileNotFoundOnDiskError(f"Not a regular file: {norm!r}.")
        return fd


def open_temp_write_safe(root: Path, rel_path: str) -> tuple[int, str, int, str]:
    """Open a sibling temp file for atomic writes; caller closes/replaces via helpers."""
    norm = normalize_storage_path(rel_path)
    root_fd = open_root_fd(root, create=True)
    try:
        parent_fd, leaf = walk_parent_dir_fd(root_fd, norm, create=True)
    finally:
        os.close(root_fd)
    try:
        prepare_target(parent_fd, leaf, norm)
        tmp_name = f"{TMP_PREFIX}{secrets.token_hex(12)}"
        try:
            tmp_fd = os.open(tmp_name, TMP_WRITE_FLAGS, mode=0o644, dir_fd=parent_fd)
        except OSError as exc:
            raise translate_oserror(exc, norm, writing=True) from exc
    except BaseException:
        os.close(parent_fd)
        raise
    return parent_fd, leaf, tmp_fd, tmp_name


def replace_temp_safe(parent_fd: int, leaf: str, tmp_name: str, rel_path: str) -> None:
    """Atomically replace target leaf with sibling temp file if leaf is not a symlink."""
    try:
        prepare_target(parent_fd, leaf, rel_path)
        try:
            os.replace(tmp_name, leaf, src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
        except OSError as exc:
            raise translate_oserror(exc, rel_path, writing=True) from exc
    except BaseException:
        unlink_temp_safe(parent_fd, tmp_name)
        raise


def unlink_temp_safe(parent_fd: int, tmp_name: str) -> None:
    with suppress(OSError):
        os.unlink(tmp_name, dir_fd=parent_fd)
