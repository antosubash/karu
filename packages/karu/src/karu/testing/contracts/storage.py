"""Reusable backend-agnostic contract test suite for Karu storage disks."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import suppress

from karu.storage.contracts import Disk, FileNotFoundOnDiskError

__all__ = ["contract_disk_operations"]


def _require(cond: bool, message: str) -> None:
    if not cond:
        raise AssertionError(message)


async def _chunk_gen(parts: list[bytes]) -> AsyncIterator[bytes]:
    for part in parts:
        yield part


async def contract_disk_operations(disk: Disk, *, prefix: str = "") -> None:
    """Exercise full ``Disk`` contract: CRUD, streaming, metadata, listing, and errors."""
    base = prefix.strip("/")

    def _key(name: str) -> str:
        return f"{base}/{name}" if base else name

    k_txt = _key("docs/hello.txt")
    k_str = _key("docs/note.md")
    k_stream = _key("bin/stream.bin")
    k_copy = _key("docs/hello-copy.txt")
    k_moved = _key("archive/hello-moved.txt")
    k_missing = _key("missing/nope.txt")

    created = [k_txt, k_str, k_stream, k_copy, k_moved]
    try:
        # Missing object checks
        _require(not await disk.exists(k_missing), "missing file reported as existing")
        try:
            await disk.get(k_missing)
            raise AssertionError("get() on missing file must raise FileNotFoundOnDiskError")
        except FileNotFoundOnDiskError:
            pass
        try:
            await disk.stat(k_missing)
            raise AssertionError("stat() on missing file must raise FileNotFoundOnDiskError")
        except FileNotFoundOnDiskError:
            pass
        try:
            async for _ in disk.get_stream(k_missing):
                pass
            raise AssertionError("get_stream() on missing file must raise FileNotFoundOnDiskError")
        except FileNotFoundOnDiskError:
            pass
        try:
            await disk.copy(k_missing, k_copy)
            raise AssertionError("copy() on missing src must raise FileNotFoundOnDiskError")
        except FileNotFoundOnDiskError:
            pass
        try:
            await disk.move(k_missing, k_moved)
            raise AssertionError("move() on missing src must raise FileNotFoundOnDiskError")
        except FileNotFoundOnDiskError:
            pass

        # Put/get bytes & str
        await disk.put(k_txt, b"hello storage", content_type="text/plain")
        await disk.put(k_str, "markdown body", content_type="text/markdown")
        _require(await disk.exists(k_txt), "put() file not reported by exists()")
        _require(await disk.get(k_txt) == b"hello storage", "get() bytes mismatch")
        _require(await disk.get(k_str) == b"markdown body", "get() str mismatch")

        # Stat metadata
        meta = await disk.stat(k_txt)
        _require(meta.path == k_txt, f"stat().path mismatch: {meta.path!r} != {k_txt!r}")
        _require(meta.size == len(b"hello storage"), f"stat().size mismatch: {meta.size}")
        _require(meta.last_modified.tzinfo is not None, "stat().last_modified must be tz-aware")
        _require(bool(meta.content_type), "stat().content_type must be non-empty")

        # Streaming write & read
        payload_parts = [b"chunk-1-", b"chunk-2-", b"chunk-3"]
        await disk.put_stream(
            k_stream,
            _chunk_gen(payload_parts),
            content_type="application/octet-stream",
        )
        streamed = bytearray()
        async for piece in disk.get_stream(k_stream, chunk_size=5):
            streamed.extend(piece)
        _require(bytes(streamed) == b"".join(payload_parts), "stream round-trip mismatch")

        # List with prefix
        docs_prefix = _key("docs/")
        listed = await disk.list(docs_prefix)
        _require(
            k_txt in listed and k_str in listed,
            f"list({docs_prefix!r}) missing keys: {listed}",
        )
        _require(k_stream not in listed, f"list({docs_prefix!r}) leaked unrelated key: {listed}")

        # Copy & move
        await disk.copy(k_txt, k_copy)
        _require(await disk.get(k_copy) == b"hello storage", "copy() content mismatch")
        _require(await disk.exists(k_txt), "copy() removed source file")

        await disk.move(k_copy, k_moved)
        _require(await disk.get(k_moved) == b"hello storage", "move() content mismatch")
        _require(not await disk.exists(k_copy), "move() left source file behind")

        # Delete & idempotent missing delete
        await disk.delete(k_moved)
        _require(not await disk.exists(k_moved), "delete() did not remove file")
        await disk.delete(k_moved)
        await disk.delete(k_missing)
    finally:
        for key in created:
            with suppress(Exception):
                await disk.delete(key)
