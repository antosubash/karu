"""Safe model artifact staging with streaming SHA-256 verification and O_NOFOLLOW."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import os
import re
import shutil
import tempfile
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Self

from karu.storage import Disk, PathTraversalError, normalize_storage_path

from karu_ml.errors import ArtifactVerificationError

__all__ = [
    "DEFAULT_MAX_ARTIFACT_BYTES",
    "StagedArtifact",
    "stage_artifact",
    "verify_onnx_external_data_paths",
]

DEFAULT_MAX_ARTIFACT_BYTES = 512 * 1024 * 1024  # 512 MiB
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_O_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_WRITE_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_NOFOLLOW | _O_CLOEXEC


@dataclass(frozen=True, slots=True)
class StagedArtifact:
    """Verified local file staged inside a private ``0o700`` temporary directory."""

    path: Path
    directory: Path
    sha256: str
    size: int

    def __fspath__(self) -> str:
        return str(self.path)

    def cleanup(self) -> None:
        """Remove the staged artifact and its private temporary directory."""
        shutil.rmtree(self.directory, ignore_errors=True)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.cleanup()


def _validate_sha256(expected_sha256: str) -> str:
    if not isinstance(expected_sha256, str):
        raise ArtifactVerificationError("expected_sha256 must be a 64-character hex string.")
    normalized = expected_sha256.strip().lower()
    if not _SHA256_RE.match(normalized):
        raise ArtifactVerificationError(
            f"Invalid expected_sha256 {expected_sha256!r}: must be 64 hexadecimal characters."
        )
    return normalized


def _open_staging_target(filename: str) -> tuple[Path, Path, int]:
    staging_dir = Path(tempfile.mkdtemp(prefix="karu-ml-"))
    os.chmod(staging_dir, 0o700)
    target_path = staging_dir / filename
    try:
        fd = os.open(target_path, _WRITE_FLAGS, 0o600)
        os.fchmod(fd, 0o600)
    except BaseException:
        shutil.rmtree(staging_dir, ignore_errors=True)
        raise
    return staging_dir, target_path, fd


def _write_all(fd: int, chunk: bytes) -> None:
    view = memoryview(chunk)
    written = 0
    while written < len(view):
        written += os.write(fd, view[written:])


def _sync_and_close(fd: int) -> None:
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _cleanup_staging(fd: int | None, staging_dir: Path | None) -> None:
    if fd is not None:
        with contextlib.suppress(OSError):
            os.close(fd)
    if staging_dir is not None:
        shutil.rmtree(staging_dir, ignore_errors=True)


async def stage_artifact(
    disk: Disk,
    path: str,
    *,
    expected_sha256: str,
    max_bytes: int | None = DEFAULT_MAX_ARTIFACT_BYTES,
    allowed_disks: Collection[str] | None = None,
    disk_name: str | None = None,
    chunk_size: int = 65536,
) -> StagedArtifact:
    """Stream an artifact from ``disk`` to a private ``0o600`` file and verify its SHA-256.

    Hashes the exact bytes written to the staging file descriptor in one pass, eliminating
    TOCTOU races between verification and model loading.
    """
    if max_bytes is not None and max_bytes <= 0:
        raise ValueError(f"max_bytes must be > 0, got {max_bytes}.")
    if chunk_size <= 0:
        raise ValueError(f"chunk_size must be > 0, got {chunk_size}.")

    expected = _validate_sha256(expected_sha256)

    resolved_disk_name = disk_name if disk_name is not None else getattr(disk, "name", None)
    if allowed_disks is not None and (
        not isinstance(resolved_disk_name, str) or resolved_disk_name not in allowed_disks
    ):
        raise ArtifactVerificationError(
            f"Disk {resolved_disk_name!r} is not allowed for artifact staging."
        )

    try:
        normalized_path = normalize_storage_path(path)
    except PathTraversalError as exc:
        raise ArtifactVerificationError(f"Unsafe artifact path {path!r}: {exc}") from exc

    filename = Path(normalized_path).name
    staging_dir: Path | None = None
    fd: int | None = None
    try:
        staging_dir, target_path, fd = await asyncio.to_thread(_open_staging_target, filename)

        hasher = hashlib.sha256()
        total_bytes = 0
        async for chunk in disk.get_stream(normalized_path, chunk_size=chunk_size):
            if not chunk:
                continue
            total_bytes += len(chunk)
            if max_bytes is not None and total_bytes > max_bytes:
                raise ArtifactVerificationError(
                    f"Artifact {normalized_path!r} exceeded max_bytes limit ({max_bytes} bytes)."
                )
            hasher.update(chunk)
            await asyncio.to_thread(_write_all, fd, chunk)

        close_fd = fd
        fd = None
        await asyncio.to_thread(_sync_and_close, close_fd)

        digest = hasher.hexdigest()
        if not hmac.compare_digest(digest, expected):
            raise ArtifactVerificationError(
                f"SHA-256 mismatch for artifact {normalized_path!r}: "
                f"expected {expected}, got {digest}."
            )

        return StagedArtifact(
            path=target_path,
            directory=staging_dir,
            sha256=digest,
            size=total_bytes,
        )
    except BaseException:
        await asyncio.to_thread(_cleanup_staging, fd, staging_dir)
        raise


def verify_onnx_external_data_paths(
    staged_dir: Path,
    external_paths: Sequence[str],
) -> tuple[Path, ...]:
    """Validate that ONNX external data paths stay inside ``staged_dir`` with no symlinks."""
    if not staged_dir.is_dir():
        raise ArtifactVerificationError(f"Staged directory does not exist: {staged_dir}.")
    root = staged_dir.resolve()
    verified: list[Path] = []

    for raw_rel in external_paths:
        try:
            normalized = normalize_storage_path(raw_rel)
        except PathTraversalError as exc:
            raise ArtifactVerificationError(
                f"Unsafe ONNX external data path {raw_rel!r}: {exc}"
            ) from exc

        cursor = staged_dir
        for segment in normalized.split("/"):
            cursor = cursor / segment
            if cursor.is_symlink():
                raise ArtifactVerificationError(
                    f"Symlink rejected in ONNX external data path: {raw_rel!r}."
                )

        resolved = cursor.resolve()
        if not resolved.is_relative_to(root):
            raise ArtifactVerificationError(
                f"ONNX external data path escapes staging directory: {raw_rel!r}."
            )
        if not resolved.is_file():
            raise ArtifactVerificationError(f"ONNX external data file does not exist: {raw_rel!r}.")
        verified.append(resolved)

    return tuple(verified)
