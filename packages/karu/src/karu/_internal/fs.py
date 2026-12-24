"""Safe atomic filesystem I/O and application directory resolution helpers."""

from __future__ import annotations

import errno
import os
import stat
import tempfile
from pathlib import Path
from typing import Any

__all__ = ["atomic_write", "read_nofollow", "resolve_app_dir", "resolve_app_root"]

_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)


def atomic_write(
    directory: Path,
    target: Path,
    data: bytes,
    *,
    prefix: str = ".tmp_",
    suffix: str = ".karu",
    mode: int | None = 0o600,
) -> None:
    """Write bytes to a temp file in ``directory`` and atomically replace ``target``."""
    fd, tmp_name = tempfile.mkstemp(dir=directory, prefix=prefix, suffix=suffix)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            if mode is not None and hasattr(os, "fchmod"):  # Windows has it from Python 3.13
                os.fchmod(handle.fileno(), mode)
            handle.write(data)
        tmp_path.replace(target)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def read_nofollow(path: Path) -> bytes | None:
    """Read a regular file without following symlinks; return None if missing/symlink/dir."""
    try:
        fd = os.open(path, os.O_RDONLY | _O_NOFOLLOW)
    except OSError as exc:
        if exc.errno in (errno.ENOENT, errno.ELOOP, errno.EISDIR):
            return None
        raise
    try:
        st = os.fstat(fd)
    except BaseException:
        os.close(fd)
        raise
    if not stat.S_ISREG(st.st_mode):
        os.close(fd)
        return None
    with os.fdopen(fd, "rb") as handle:
        return handle.read()


def _configured_root(app: Any) -> Any:
    """Return the folder of the app's ``.env``, or else ``Options.base_path``."""
    return getattr(getattr(app, "env", None), "root", None) or getattr(
        getattr(app, "options", None), "base_path", None
    )


def resolve_app_root(app: Any) -> Path:
    """Resolve the app root path checking root_path, app_root, env.root, base_path, then cwd."""
    root = (
        getattr(app, "root_path", None) or getattr(app, "app_root", None) or _configured_root(app)
    )
    return Path(root) if root is not None else Path.cwd()


def resolve_app_dir(app: Any, raw_path: str, *, fallback_cwd: bool = False) -> Path:
    """Resolve ``raw_path`` against the app's configured root when relative."""
    path = Path(raw_path)
    if path.is_absolute():
        return path
    root = _configured_root(app)
    if root is not None:
        return Path(root) / path
    return Path.cwd() / path if fallback_cwd else path
